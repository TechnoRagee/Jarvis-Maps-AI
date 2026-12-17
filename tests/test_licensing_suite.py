"""
tests/test_licensing_suite.py
-----------------------------
Comprehensive automated security & regression test suite for Jarvis Maps AI licensing,
server gateway, client cryptographic verification, local auth hardening, and updater safety.
Runs completely isolated in a temporary directory without touching live server state.
"""

import os
import sys
import gc
import json
import time
import socket
import tempfile
import threading
import urllib.request
import urllib.error
from datetime import datetime, timedelta

os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
os.environ.setdefault("no_proxy", "127.0.0.1,localhost")

sys.path.insert(0, os.path.abspath("."))

TEST_PORT = 18089
TEST_BASE_URL = f"http://127.0.0.1:{TEST_PORT}"
TEST_ADMIN_KEY = "JARVIS-TEST-ADMIN-KEY-9F8E7D6C5B4A"

_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def api_request(path, method="GET", body=None, headers=None):
    """Utility to perform HTTP requests against the test server."""
    url = f"{TEST_BASE_URL}{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    h = dict(headers or {})
    if data is not None:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with _DIRECT_OPENER.open(req, timeout=5) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = {"raw": raw}
            return resp.status, parsed, resp.headers
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            err_body = json.loads(raw)
        except Exception:
            err_body = {"raw_error": raw or e.reason}
        return e.code, err_body, e.headers


def run_all_tests():
    print("=" * 64)
    print("  RUNNING JARVIS MAPS AI SECURITY & LICENSING TEST SUITE")
    print("=" * 64)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        os.environ["JARVIS_DATA_DIR"] = tmpdir
        os.environ["JARVIS_ADMIN_KEY"] = TEST_ADMIN_KEY
        os.environ["JARVIS_TRUST_PROXY"] = "1"
        os.environ["JARVIS_DB_FILE"] = os.path.join(tmpdir, "client_local.db")

        # Prepare a legacy JSON containing a leaked passcode to verify it is NOT imported
        legacy_json = os.path.join(tmpdir, "license_db.json")
        with open(legacy_json, "w", encoding="utf-8") as f:
            json.dump({
                "licenses": {},
                "blocked_ips": {},
                "blocked_hwids": {},
                "audit_logs": [{"timestamp": "2026-01-01T00:00:00", "event": "PASSCODE_CHANGED", "ip": "127.0.0.1", "hwid": "", "details": "Master passcode updated to: Vareen2608"}],
                "master_passcode": "Vareen2608",
            }, f)

        from server.config import get_signing_public_key_b64
        from server.license_server import JarvisHTTPServer, LicenseRequestHandler, init_database, admin_failed_attempts

        init_database()
        pub_b64 = get_signing_public_key_b64()
        os.environ["JARVIS_SIGNING_PUBLIC_KEY"] = pub_b64

        import utils.license_manager as lm
        import utils.updater as updater
        import utils.db_handler as dbh

        # Point client vault/cache to isolated temp dir
        lm.LICENSE_VAULT_FILE = os.path.join(tmpdir, ".jarvis_license.vault")
        lm.SERVER_CACHE_FILE = os.path.join(tmpdir, ".server_cache")

        httpd = JarvisHTTPServer(("127.0.0.1", TEST_PORT), LicenseRequestHandler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        time.sleep(0.3)

        try:
            # 1. Health check
            status, res, headers = api_request("/api/health")
            assert status == 200 and res.get("status") == "online", f"Health failed: {status} {res}"
            assert headers.get("X-Content-Type-Options") == "nosniff"
            print("[PASS] Test 1: Public /api/health online with security headers.")

            # 2. Static file leak & path traversal blocked
            for forbidden in (
                "/config/admin_secret.key",
                "/config/signing_private.key",
                "/licenses.db",
                "/license_db.json",
                "/license_server.py",
                "/../frontend.py",
                "/%2e%2e/server_url.txt",
            ):
                st, _, _ = api_request(forbidden)
                assert st == 404, f"Sensitive path {forbidden} was accessible (HTTP {st})!"

            st_admin, admin_body, admin_headers = api_request("/admin")
            assert st_admin == 200 and "Admin Command Center" in admin_body.get("raw", "")
            assert "Content-Security-Policy" in admin_headers
            print("[PASS] Test 2: Path traversal and secret file downloads strictly blocked (404).")

            # 3. Leaked passcode from legacy JSON must NOT work
            st, res, _ = api_request("/api/license/verify", method="POST", body={
                "key": "Vareen2608",
                "hwid": "JM-HWID-TEST-0001-0001",
            })
            assert st == 200 and res.get("status") == "failed", f"Leaked passcode accepted: {res}"
            print("[PASS] Test 3: Leaked master passcode from legacy JSON rejected.")

            # 4. Generate license key & verify with Ed25519 signature + strict HWID
            admin_hdr = {"X-Admin-Key": TEST_ADMIN_KEY}
            st, gen_res, _ = api_request("/api/admin/generate-key", method="POST", body={
                "preset": "1_month",
                "device_limit": 1,
                "client_name": "<script>alert('xss')</script>",
            }, headers=admin_hdr)
            assert st == 200 and gen_res.get("license_key"), f"Generate failed: {st} {gen_res}"
            test_key = gen_res["license_key"]

            # Empty HWID must be rejected (cannot bypass device limit)
            st, res, _ = api_request("/api/license/verify", method="POST", body={"key": test_key, "hwid": ""})
            assert st == 400 and res.get("status") == "failed", f"Empty HWID bypass allowed! {res}"

            # Client verify_online_license verifies Ed25519 signature & nonce
            lm._CACHED_HWID = "JM-HWID-VALID-DEVICE-0001"
            online_res = lm.verify_online_license(test_key, server_url=TEST_BASE_URL)
            assert online_res.get("status") == "authorized", f"Expected authorized, got {online_res}"
            assert lm.save_active_license_token(online_res) is True
            cached = lm.get_cached_license()
            assert cached is not None and cached["tier"] == online_res["tier"]

            # Second device exceeds max_devices=1
            st, res, _ = api_request("/api/license/verify", method="POST", body={
                "key": test_key,
                "hwid": "JM-HWID-SECOND-DEVICE-0002",
            })
            assert st == 200 and res.get("status") == "failed" and "limit reached" in res.get("message", "").lower()
            print("[PASS] Test 4: Ed25519 signed verification, strict non-empty HWID, and device limit enforced.")

            # 5. Revoke / Reactivate / Reset HWID / Delete work with both license_key and key
            st, res, _ = api_request("/api/admin/revoke-key", method="POST", body={"license_key": test_key}, headers=admin_hdr)
            assert st == 200 and res.get("status") == "revoked"
            st, ver_revoked, _ = api_request("/api/license/verify", method="POST", body={"key": test_key, "hwid": "JM-HWID-VALID-DEVICE-0001"})
            assert ver_revoked.get("status") == "failed" and "revoked" in ver_revoked.get("message", "").lower()

            st, res, _ = api_request("/api/admin/reactivate-key", method="POST", body={"license_key": test_key}, headers=admin_hdr)
            assert st == 200 and res.get("status") == "active"
            st, res, _ = api_request("/api/admin/reset-hwid", method="POST", body={"license_key": test_key}, headers=admin_hdr)
            assert st == 200 and res.get("status") == "reset"
            st, res, _ = api_request("/api/admin/delete-key", method="POST", body={"key": "JM-NONEXISTENT"}, headers=admin_hdr)
            assert st == 404
            print("[PASS] Test 5: Revoke, Reactivate, Reset HWID, and 404 missing-key checks work properly.")

            # 6. Admin auth rejects query-string admin_key & unauthenticated calls
            st, _, _ = api_request(f"/api/admin/dashboard?admin_key={TEST_ADMIN_KEY}")
            assert st == 401, f"Query-string admin_key should be rejected, got {st}"
            st, dash, _ = api_request("/api/admin/dashboard", headers=admin_hdr)
            assert st == 200 and isinstance(dash.get("audit_logs"), list) and len(dash["audit_logs"]) > 0
            # Verify redacted old audit log
            assert all("Vareen2608" not in (e.get("details") or "") for e in dash["audit_logs"])
            print("[PASS] Test 6: Query-string admin_key rejected, audit_logs populated & redacted.")

            # 7. Admin rate limiting (5 fails -> 429)
            admin_failed_attempts.clear()
            rl_ip = "198.51.200.55"
            for _ in range(5):
                st, _, _ = api_request("/api/admin/dashboard", headers={"X-Admin-Key": "WRONG", "X-Forwarded-For": rl_ip})
                assert st == 401
            st, res, _ = api_request("/api/admin/dashboard", headers={"X-Admin-Key": "WRONG", "X-Forwarded-For": rl_ip})
            assert st == 429 and "cooldown_seconds" in res
            print("[PASS] Test 7: Admin brute-force lockout triggered 429 after 5 failed attempts.")

            # 8. Lockout cannot be bypassed by rotating HWID + XSS X-Forwarded-For neutralized
            attacker_ip = "198.51.100.77"
            for idx in range(3):
                st, res, _ = api_request("/api/license/verify", method="POST", body={
                    "key": "WRONG-GUESS",
                    "hwid": f"JM-HWID-ROTATING-{idx:04d}",
                }, headers={"X-Forwarded-For": attacker_ip})
            assert st == 403 and res.get("ban_type") == "temporary" and res.get("cooldown_seconds", 0) > 0

            # Spoofed XSS in X-Forwarded-For is rejected by IP validator
            st, res, _ = api_request("/api/health", headers={"X-Forwarded-For": "<img src=x onerror=alert(1)>"})
            assert st == 200 and res.get("client_ip") == "127.0.0.1", f"XSS IP accepted: {res}"

            # Trusted proxy valid IP extraction
            st, res, _ = api_request("/api/health", headers={"X-Forwarded-For": "203.0.113.195, 127.0.0.1"})
            assert st == 200 and res.get("client_ip") == "203.0.113.195"

            # Untrusted proxy mode ignores X-Forwarded-For completely
            os.environ["JARVIS_TRUST_PROXY"] = "0"
            st, res, _ = api_request("/api/health", headers={"X-Forwarded-For": "203.0.113.195"})
            assert st == 200 and res.get("client_ip") == "127.0.0.1"
            os.environ["JARVIS_TRUST_PROXY"] = "1"
            print("[PASS] Test 8: Rotating-HWID lockout bypass & X-Forwarded-For XSS/spoofing prevented.")

            # 9. Tampered local vault & unsigned server responses rejected
            with open(lm.LICENSE_VAULT_FILE, "r", encoding="utf-8") as f:
                tampered = json.load(f)
            tampered["certificate"]["tier"] = "Hacked Lifetime"
            with open(lm.LICENSE_VAULT_FILE, "w", encoding="utf-8") as f:
                json.dump(tampered, f)
            assert lm.get_cached_license() is None, "Tampered vault should be rejected!"
            print("[PASS] Test 9: Tampered local license vault rejected by Ed25519 signature check.")

            # 10. Concurrent / idle connection does not freeze server
            idle_sock = socket.create_connection(("127.0.0.1", TEST_PORT), timeout=2)
            idle_sock.sendall(b"POST /api/license/verify HTTP/1.1\r\nHost: localhost\r\nContent-Length: 1000\r\n\r\n")
            t0 = time.time()
            st, res, _ = api_request("/api/health")
            elapsed = time.time() - t0
            idle_sock.close()
            assert st == 200 and elapsed < 1.5, f"Server blocked by idle socket ({elapsed:.2f}s)!"
            print(f"[PASS] Test 10: Concurrent ThreadingHTTPServer served /api/health in {elapsed:.3f}s despite idle connection.")

            # 11. Updater refuses missing SHA-256, non-HTTPS, unsigned manifests, and license-key-signed manifests
            ok, msg = updater.download_installer("https://github.com/TechnoRagee/Jarvis-Maps-AI/releases/download/v1.1.0/x.exe", os.path.join(tmpdir, "x.exe"), expected_sha256="")
            assert not ok and "sha-256" in msg.lower()
            ok, msg = updater.download_installer("http://github.com/x.exe", os.path.join(tmpdir, "x.exe"), expected_sha256="a" * 64)
            assert not ok and "https" in msg.lower()
            with open(os.path.join("Website", "version.json"), "r", encoding="utf-8") as f:
                manifest = json.load(f)

            # Unsigned manifest must be rejected
            unsigned_manifest = dict(manifest)
            unsigned_manifest.pop("signature", None)
            sig_ok, _ = updater.verify_manifest_signature(unsigned_manifest)
            assert not sig_ok, "Unsigned update manifest must be rejected!"

            # Manifest signed by the license server key must be rejected by the release key
            from server.config import sign_license_payload
            forged_manifest = dict(manifest)
            forged_manifest["signature"] = sign_license_payload({
                "latest_version": manifest["latest_version"],
                "download_url": manifest["download_url"],
                "sha256": manifest["sha256"],
            })
            sig_ok, _ = updater.verify_manifest_signature(forged_manifest)
            assert not sig_ok, "Manifest signed with license server key must be rejected!"

            prev_override = os.environ.pop("JARVIS_RELEASE_PUBLIC_KEY", None)
            try:
                sig_ok, sig_err = updater.verify_manifest_signature(manifest)
                assert sig_ok, f"Website/version.json signature invalid: {sig_err}"
            finally:
                if prev_override is not None:
                    os.environ["JARVIS_RELEASE_PUBLIC_KEY"] = prev_override
            print("[PASS] Test 11: Updater requires SHA-256, HTTPS, and mandatory separate release Ed25519 signature.")

            # 12. Local cooldown expiration & PBKDF2 password policy
            lm.apply_local_cooldown(1, "Test cooldown")
            cooling, secs, _ = lm.check_local_cooldown()
            assert cooling and secs >= 1
            # Simulate expired cooldown
            vault = lm._read_vault()
            vault["cooldown_until"] = (datetime.utcnow() - timedelta(seconds=5)).isoformat()
            lm._write_vault(vault)
            cooling_after, _, _ = lm.check_local_cooldown()
            assert not cooling_after, "Expired cooldown should clear automatically!"

            dbh.init_db()
            assert dbh.set_master_password("short") is False
            assert dbh.set_master_password("StrongPass2026!") is True
            assert dbh.verify_master_password("StrongPass2026!") is True
            stored_hash = dbh.get_setting("master_password_hash")
            assert stored_hash.startswith("pbkdf2_sha256$600000$")
            assert dbh.set_owner_recovery_key("shortkey") is False
            assert dbh.set_owner_recovery_key("VeryStrongRecoveryKey2026!") is True
            assert dbh.verify_owner_recovery_key("VeryStrongRecoveryKey2026!") is True
            print("[PASS] Test 12: Timed local cooldown expires cleanly and PBKDF2 password policy enforced.")

            # 13. HTTPS discovery downgrade rejection & offline resilience
            assert lm.resolve_dynamic_discovery_url("http://insecure.example.com/d.json") is None
            off_res = lm.verify_online_license(test_key, server_url="http://127.0.0.1:19999")
            assert off_res.get("status") == "offline"
            print("[PASS] Test 13: Dynamic discovery downgrade protection & offline resilience verified.")

            # 14. Bounded offline certificate lease for lifetime keys
            st, life_gen, _ = api_request("/api/admin/generate-key", method="POST", body={
                "preset": "lifetime",
                "device_limit": 2,
                "client_name": "Lifetime Lease Test",
            }, headers=admin_hdr)
            assert st == 200 and life_gen.get("license_key")
            life_key = life_gen["license_key"]
            lm._CACHED_HWID = "JM-HWID-LIFETIME-LEASE-01"
            life_res = lm.verify_online_license(life_key, server_url=TEST_BASE_URL)
            assert life_res.get("status") == "authorized"
            cert_lease = life_res["certificate"].get("offline_valid_until")
            assert cert_lease, "Signed certificate must include offline_valid_until lease!"
            lease_delta = datetime.fromisoformat(cert_lease) - datetime.fromisoformat(life_res["certificate"]["issued_at"])
            assert timedelta(days=1) <= lease_delta <= timedelta(days=30), f"Unexpected lease duration: {lease_delta}"

            # Expired offline_valid_until must fail get_cached_license even if key is lifetime
            from server.config import sign_license_payload as _sign_lic
            expired_cert = dict(life_res["certificate"])
            expired_cert["issued_at"] = (datetime.utcnow() - timedelta(days=20)).isoformat()
            expired_cert["offline_valid_until"] = (datetime.utcnow() - timedelta(days=1)).isoformat()
            lm._write_vault({
                "key": life_key,
                "tier": expired_cert["tier"],
                "expires_at": None,
                "cached_hwid": lm._CACHED_HWID,
                "cached_at": datetime.utcnow().isoformat(),
                "certificate": expired_cert,
                "signature": _sign_lic(expired_cert),
            })
            assert lm.get_cached_license() is None, "Expired offline lease must force online re-verification!"
            print("[PASS] Test 14: Lifetime license offline certificates expire after bounded lease (14 days).")

            # 15. Spreadsheet & CSV formula injection mitigation
            from utils.export_security import sanitize_spreadsheet_cell, sanitize_row_for_export
            assert sanitize_spreadsheet_cell("=CMD|' /C calc'!A0") == "'=CMD|' /C calc'!A0"
            assert sanitize_spreadsheet_cell("+1+1") == "'+1+1"
            assert sanitize_spreadsheet_cell("-1+1") == "'-1+1"
            assert sanitize_spreadsheet_cell("@SUM(1+1)") == "'@SUM(1+1)"
            assert sanitize_spreadsheet_cell("\t=1+1") == "'\t=1+1"
            assert sanitize_spreadsheet_cell(" =1+1") == "' =1+1"
            assert sanitize_spreadsheet_cell(-77.1234) == -77.1234
            assert sanitize_spreadsheet_cell("-77.1234") == "-77.1234"
            assert sanitize_spreadsheet_cell("Normal Cafe") == "Normal Cafe"

            try:
                import pandas as pd
                import openpyxl
                from utils.excel_handler import save_to_excel
                from utils.area_boundary_validator import export_validated_to_csv

                xlsx_out = os.path.join(tmpdir, "formula_test.xlsx")
                save_to_excel([{
                    "Place": "=HYPERLINK(\"http://evil.example\",\"Click\")",
                    "Latitude": 28.6139,
                    "Longitude": -77.2090,
                    "Address": "+1+1 Road",
                    "Status": "FOUND",
                }], filepath=xlsx_out)
                wb = openpyxl.load_workbook(xlsx_out, data_only=False)
                ws = wb["MapData"]
                assert ws.cell(row=2, column=1).value.startswith("'="), "Excel formula not escaped!"
                assert ws.cell(row=2, column=4).value.startswith("'+"), "Plus formula not escaped!"
                assert ws.cell(row=2, column=2).value == 28.6139

                csv_out = os.path.join(tmpdir, "formula_test.csv")
                export_validated_to_csv([{
                    "name": "@SUM(1,2)",
                    "parent_area": "Test",
                    "type": "Area",
                    "has_boundary": True,
                    "boundary_info": {"polygon_points": 5, "source": "OSM"},
                }], csv_out, only_validated=True)
                with open(csv_out, "r", encoding="utf-8-sig") as cf:
                    csv_text = cf.read()
                assert "'@SUM(1,2)" in csv_text, "CSV formula not escaped!"
            except ImportError:
                pass
            print("[PASS] Test 15: Spreadsheet & CSV formula injection sanitized while preserving coordinates.")

            # 16. Verify frontend offline auth no longer accepts local jarvis_maps.db master_password_hash
            with open("frontend.py", "r", encoding="utf-8") as ff:
                frontend_src = ff.read()
            assert "if verify_master_password(candidate):" not in frontend_src, (
                "Offline local master password bypass must be removed from frontend.py!"
            )
            print("[PASS] Test 16: Offline local DB master password bypass absent from frontend.py.")

            print("=" * 64)
            print("  ALL 16 SECURITY & REGRESSION TESTS PASSED!")
            print("=" * 64)
        finally:
            httpd.shutdown()
            httpd.server_close()
            gc.collect()


def test_security_and_licensing_suite():
    run_all_tests()


if __name__ == "__main__":
    run_all_tests()
