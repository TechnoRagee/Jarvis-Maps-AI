"""
server/license_server.py
------------------------
Production-ready Cloud License & Security Gateway for Jarvis Maps AI.
Backed by persistent SQLite storage, transactional ACID integrity,
Ed25519 signed license certificates, validated proxy IP extraction,
dual IP+HWID brute-force rate-limiting, and concurrent ThreadingHTTPServer.
"""

import os
import sys

# Ensure repository root and server dir are in sys.path
_CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_CURRENT_DIR)
for _p in (_REPO_ROOT, _CURRENT_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import json
import time
import hashlib
import secrets
import logging
import ipaddress
import threading
import urllib.parse
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

try:
    from server.db import (
        get_db_connection,
        init_schema,
        migrate_from_json_if_needed,
        backup_sqlite_database,
        redact_audit_details,
    )
    from server.config import (
        get_db_file,
        get_backups_dir,
        get_legacy_json_file,
        get_admin_secret_key,
        get_master_passcode_override,
        get_signing_private_key,
        get_signing_public_key_b64,
        hash_secret,
        verify_secret,
        is_leaked_passcode,
        is_proxy_trusted,
        sign_license_payload,
    )
except ImportError:
    from db import (
        get_db_connection,
        init_schema,
        migrate_from_json_if_needed,
        backup_sqlite_database,
        redact_audit_details,
    )
    from config import (
        get_db_file,
        get_backups_dir,
        get_legacy_json_file,
        get_admin_secret_key,
        get_master_passcode_override,
        get_signing_private_key,
        get_signing_public_key_b64,
        hash_secret,
        verify_secret,
        is_leaked_passcode,
        is_proxy_trusted,
        sign_license_payload,
    )

# Logging Configuration
logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("JarvisLicenseServer")

SERVER_DIR = os.path.dirname(os.path.abspath(__file__))
WEBSITE_DIR = os.path.join(_REPO_ROOT, "Website")

# Synchronization locks
db_lock = threading.Lock()
admin_rate_lock = threading.Lock()

# Rate limiting storage: { ip: [timestamp, timestamp, ...] }
admin_failed_attempts: dict[str, list[float]] = {}
ADMIN_MAX_FAILURES = 5
ADMIN_LOCKOUT_MINUTES = 15

MAX_BODY_BYTES = 65_536
REQUEST_TIMEOUT_SECONDS = 15.0
AUTH_LOCKOUT_MINUTES = 15
AUTH_MAX_FAILURES = 3
DEFAULT_OFFLINE_LEASE_DAYS = 14


def get_offline_lease_days() -> int:
    """Returns bounded offline certificate lease duration (1..30 days, default 14)."""
    raw = os.getenv("JARVIS_OFFLINE_LEASE_DAYS", str(DEFAULT_OFFLINE_LEASE_DAYS)).strip()
    try:
        days = int(raw)
    except ValueError:
        days = DEFAULT_OFFLINE_LEASE_DAYS
    return max(1, min(days, 30))


def build_signed_auth_payload(
    *,
    key_id: str,
    hwid: str,
    tier: str,
    expires_at: str | None,
    nonce: str,
    client_ip: str,
) -> dict:
    """Builds a signed license authorization response with a bounded offline lease."""
    now_dt = datetime.utcnow()
    now_iso = now_dt.isoformat()
    lease_dt = now_dt + timedelta(days=get_offline_lease_days())
    if expires_at:
        try:
            lic_exp_dt = datetime.fromisoformat(expires_at)
            if lic_exp_dt < lease_dt:
                lease_dt = lic_exp_dt
        except ValueError:
            pass
    cert = {
        "key_id": key_id,
        "hwid": hwid,
        "tier": tier,
        "expires_at": expires_at,
        "issued_at": now_iso,
        "offline_valid_until": lease_dt.isoformat(),
        "nonce": nonce,
    }
    return {
        "status": "authorized",
        "ip": client_ip,
        "hwid": hwid,
        "tier": tier,
        "expires_at": expires_at,
        "offline_valid_until": cert["offline_valid_until"],
        "token": secrets.token_hex(24),
        "server_time": now_iso,
        "certificate": cert,
        "signature": sign_license_payload(cert),
    }

# Explicit allowlist of public static assets (never serve server/ internals)
_PUBLIC_STATIC_ALLOWLIST = {
    "/": ("admin.html", "text/html; charset=utf-8"),
    "/admin": ("admin.html", "text/html; charset=utf-8"),
    "/admin.html": ("admin.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/Jarvis Map AI.png": ("Jarvis Map AI.png", "image/png"),
}


def get_db():
    """Returns a connection to the server's SQLite database."""
    return get_db_connection(get_db_file())


def init_database():
    """Initializes schema, signing keys, and runs restart-safe migration if needed."""
    get_signing_private_key()
    conn = get_db()
    try:
        init_schema(conn)
        migrate_from_json_if_needed(conn, get_legacy_json_file())
        backup_sqlite_database(conn, get_backups_dir())
    finally:
        conn.close()


def get_master_passcode_status(conn) -> tuple[str, str]:
    """
    Returns (source, secret_or_hash) for the master passcode.
    source is 'env', 'database', or 'none'.
    """
    override = get_master_passcode_override()
    if override:
        return "env", override
    row = conn.execute("SELECT value FROM app_config WHERE key = 'master_passcode_hash'").fetchone()
    if row and str(row["value"]).strip():
        return "database", str(row["value"]).strip()
    return "none", ""


def verify_server_master_passcode(conn, candidate: str) -> bool:
    """Verifies candidate against env override or PBKDF2-hashed DB passcode."""
    if not candidate:
        return False
    source, stored = get_master_passcode_status(conn)
    if source == "env":
        return secure_equals(candidate, stored)
    if source == "database":
        return verify_secret(candidate, stored)
    return False


def secure_equals(a: str, b: str) -> bool:
    """Constant-time string comparison."""
    return secrets.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def _validate_ip(raw: str) -> str | None:
    """Returns normalized IP string if valid IPv4/IPv6, else None."""
    if not raw:
        return None
    candidate = raw.strip()
    if not candidate or len(candidate) > 64:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def add_audit_log(event_type: str, ip: str, hwid: str, details: str, conn):
    """Appends an event to the security audit trail."""
    try:
        conn.execute(
            """
            INSERT INTO audit_logs (timestamp, event, ip, hwid, details)
            VALUES (?, ?, ?, ?, ?)
            """,
            (datetime.utcnow().isoformat(), event_type, ip, hwid, redact_audit_details(details)),
        )
    except Exception as e:
        logger.error("Failed to write audit log: %s", e)


def is_admin_rate_limited(ip: str) -> tuple[bool, int]:
    """Thread-safe check if an IP is temporarily locked out from admin endpoints."""
    now = time.time()
    cutoff = now - (ADMIN_LOCKOUT_MINUTES * 60)
    with admin_rate_lock:
        attempts = admin_failed_attempts.get(ip, [])
        valid_attempts = [t for t in attempts if t > cutoff]
        admin_failed_attempts[ip] = valid_attempts
        if len(valid_attempts) >= ADMIN_MAX_FAILURES:
            oldest = min(valid_attempts)
            remaining = int((oldest + (ADMIN_LOCKOUT_MINUTES * 60)) - now)
            return True, max(remaining, 1)
        return False, 0


def record_admin_failure(ip: str):
    """Thread-safe tracking of a failed admin login attempt."""
    now = time.time()
    with admin_rate_lock:
        admin_failed_attempts.setdefault(ip, []).append(now)


def clear_admin_failures(ip: str):
    """Thread-safe reset of failed attempts upon successful authentication."""
    with admin_rate_lock:
        admin_failed_attempts.pop(ip, None)


def _resolve_safe_static_file(filename: str) -> str | None:
    """Resolves an allowlisted static asset strictly inside SERVER_DIR or WEBSITE_DIR."""
    for base in (SERVER_DIR, WEBSITE_DIR):
        base_real = os.path.realpath(base)
        target_real = os.path.realpath(os.path.join(base_real, filename))
        try:
            if os.path.commonpath([base_real, target_real]) == base_real and os.path.isfile(target_real):
                return target_real
        except ValueError:
            continue
    return None


class JarvisHTTPServer(ThreadingHTTPServer):
    """Concurrent HTTP server with daemon worker threads so idle sockets never block others."""
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64


class LicenseRequestHandler(BaseHTTPRequestHandler):
    """Concurrent, hardened request dispatcher for license verification and administration."""

    def setup(self):
        super().setup()
        try:
            self.connection.settimeout(REQUEST_TIMEOUT_SECONDS)
        except Exception:
            pass

    def log_message(self, format, *args):
        logger.info("%s - - [%s] %s", self.get_client_ip(), self.log_date_time_string(), format % args)

    def get_client_ip(self) -> str:
        """
        Extracts real client IP address safely.
        Only inspects proxy headers when JARVIS_TRUST_PROXY is active (or on Render),
        and strictly validates every candidate with ipaddress.ip_address().
        """
        peer_ip = _validate_ip(self.client_address[0]) or "0.0.0.0"
        if not is_proxy_trusted():
            return peer_ip

        cf_ip = _validate_ip(self.headers.get("CF-Connecting-IP", ""))
        if cf_ip:
            return cf_ip

        x_real_ip = _validate_ip(self.headers.get("X-Real-IP", ""))
        if x_real_ip:
            return x_real_ip

        xff = self.headers.get("X-Forwarded-For", "")
        if xff:
            for part in xff.split(","):
                validated = _validate_ip(part)
                if validated:
                    return validated
                # Reject malformed/spoofed chains immediately
                return peer_ip

        return peer_ip

    def _send_security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")

    def _send_json(self, status_code: int, data: dict):
        """Transmits JSON payload with standard CORS, security, and cache prevention headers."""
        payload = json.dumps(data, indent=2).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Admin-Key, Authorization")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self._send_security_headers()
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, OSError):
            pass

    def _extract_admin_key(self) -> str:
        """Reads admin key from headers only (never query strings or URL logs)."""
        header_key = self.headers.get("X-Admin-Key", "").strip()
        if header_key:
            return header_key
        auth_header = self.headers.get("Authorization", "").strip()
        if auth_header.startswith("Bearer "):
            return auth_header[7:].strip()
        return ""

    def do_OPTIONS(self):
        """Pre-flight CORS handler."""
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Admin-Key, Authorization")
        self.send_header("Content-Length", "0")
        self._send_security_headers()
        self.end_headers()

    def do_GET(self):
        """Handles health checks, admin dashboard data, and allowlisted admin UI assets."""
        client_ip = self.get_client_ip()
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)

        # 1. Public Health Check
        if path == "/api/health":
            self._send_json(200, {
                "status": "online",
                "service": "Jarvis Maps AI Security & License Gateway",
                "client_ip": client_ip,
                "timestamp": datetime.utcnow().isoformat(),
            })
            return

        # 2. Authenticated Admin Dashboard
        if path == "/api/admin/dashboard":
            is_limited, cooldown = is_admin_rate_limited(client_ip)
            if is_limited:
                self._send_json(429, {
                    "error": f"Too many failed login attempts. Locked out for {cooldown} seconds.",
                    "cooldown_seconds": cooldown,
                })
                return

            candidate_key = self._extract_admin_key()
            expected_admin_key = get_admin_secret_key()
            if not candidate_key or not secure_equals(candidate_key, expected_admin_key):
                record_admin_failure(client_ip)
                self._send_json(401, {"error": "Unauthorized: Invalid Admin Secret Key"})
                return

            clear_admin_failures(client_ip)

            with db_lock:
                conn = get_db()
                try:
                    cur = conn.cursor()
                    lic_rows = cur.execute("SELECT * FROM licenses ORDER BY created_at DESC").fetchall()
                    blocked_ip_rows = cur.execute("SELECT * FROM blocked_ips ORDER BY blocked_at DESC").fetchall()
                    blocked_hwid_rows = cur.execute("SELECT * FROM blocked_hwids ORDER BY blocked_at DESC").fetchall()
                    log_rows = cur.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT 100").fetchall()
                    passcode_source, _ = get_master_passcode_status(conn)

                    lic_list = []
                    active_count = 0
                    for row in lic_rows:
                        d = dict(row)
                        d["bound_hwids"] = json.loads(d["bound_hwids"])
                        if d["status"] == "ACTIVE":
                            active_count += 1
                        lic_list.append(d)

                    blocked_ips = {r["ip"]: dict(r) for r in blocked_ip_rows}
                    blocked_hwids = {r["hwid"]: dict(r) for r in blocked_hwid_rows}
                    audit_logs = [dict(r) for r in log_rows]
                    for entry in audit_logs:
                        entry["details"] = redact_audit_details(entry.get("details", ""))

                    self._send_json(200, {
                        "master_passcode_set": passcode_source != "none",
                        "master_passcode_source": passcode_source,
                        "signing_public_key": get_signing_public_key_b64(),
                        "total_licenses": len(lic_list),
                        "active_licenses": active_count,
                        "total_blocked_ips": len(blocked_ips),
                        "total_blocked_hwids": len(blocked_hwids),
                        "licenses": lic_list,
                        "blocked_ips": blocked_ips,
                        "blocked_hwids": blocked_hwids,
                        "audit_logs": audit_logs,
                    })
                finally:
                    conn.close()
            return

        # 3. Strictly Allowlisted Admin Portal Static Assets Only
        allow_entry = _PUBLIC_STATIC_ALLOWLIST.get(path)
        if allow_entry:
            filename, content_type = allow_entry
            static_file = _resolve_safe_static_file(filename)
            if static_file:
                try:
                    with open(static_file, "rb") as f:
                        content = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(content)))
                    self.send_header("Cache-Control", "no-cache")
                    self._send_security_headers()
                    if content_type.startswith("text/html"):
                        self.send_header(
                            "Content-Security-Policy",
                            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                            "font-src 'self' https://fonts.gstatic.com; "
                            "img-src 'self' data:; connect-src 'self' https: http://localhost:* http://127.0.0.1:*",
                        )
                    self.end_headers()
                    self.wfile.write(content)
                    return
                except Exception as e:
                    logger.error("Error serving static asset %s: %s", filename, e)

        self._send_json(404, {"error": "Not Found"})

    def do_POST(self):
        """Handles license validation and administrative mutation actions."""
        client_ip = self.get_client_ip()
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)

        raw_cl = self.headers.get("Content-Length", "0").strip()
        try:
            content_length = int(raw_cl) if raw_cl else 0
        except ValueError:
            self._send_json(400, {"error": "Invalid Content-Length header"})
            return

        if content_length < 0:
            self._send_json(400, {"error": "Negative Content-Length header"})
            return
        if content_length > MAX_BODY_BYTES:
            self._send_json(413, {"error": "Payload too large"})
            return

        body = {}
        if content_length > 0:
            try:
                raw_bytes = self.rfile.read(content_length)
            except (TimeoutError, OSError):
                self._send_json(408, {"error": "Request body read timed out"})
                return
            if len(raw_bytes) != content_length:
                self._send_json(400, {"error": "Incomplete request body"})
                return
            try:
                loaded = json.loads(raw_bytes.decode("utf-8"))
            except Exception:
                self._send_json(400, {"error": "Malformed JSON payload"})
                return
            if not isinstance(loaded, dict):
                self._send_json(400, {"error": "JSON payload must be an object"})
                return
            body = loaded

        # =========================================================================
        # 1. PUBLIC ENDPOINT: License & HWID Verification Engine
        # =========================================================================
        if path == "/api/license/verify":
            candidate_key = str(body.get("key", "")).strip()
            hwid = str(body.get("hwid", "")).strip()
            nonce = str(body.get("nonce", "")).strip()

            if not candidate_key:
                self._send_json(400, {"status": "failed", "message": "Missing license key or passcode."})
                return

            if not hwid or len(hwid) < 8 or len(hwid) > 128:
                self._send_json(400, {"status": "failed", "message": "Valid device Hardware ID (hwid) is required."})
                return

            with db_lock:
                conn = get_db()
                try:
                    cur = conn.cursor()

                    # 1. Check permanent HWID blacklist first
                    hwid_ban = cur.execute("SELECT * FROM blocked_hwids WHERE hwid = ?", (hwid,)).fetchone()
                    if hwid_ban:
                        add_audit_log("BLOCKED_ACCESS", client_ip, hwid, "Blocked HWID rejected", conn)
                        conn.commit()
                        self._send_json(403, {
                            "status": "blocked",
                            "ban_type": "permanent",
                            "message": "Your device Hardware ID (HWID) is permanently blacklisted.",
                        })
                        return

                    # 2. Check IP blacklist / temporary cooldown (evaluated BEFORE credential check)
                    ip_ban = cur.execute("SELECT * FROM blocked_ips WHERE ip = ?", (client_ip,)).fetchone()
                    if ip_ban:
                        expires_at = ip_ban["expires_at"]
                        cooldown_remaining = None
                        if expires_at:
                            try:
                                exp_dt = datetime.fromisoformat(expires_at)
                                now_dt = datetime.utcnow()
                                if now_dt > exp_dt:
                                    cur.execute("DELETE FROM blocked_ips WHERE ip = ?", (client_ip,))
                                    cur.execute("DELETE FROM failed_attempts WHERE identifier = ?", (f"ip:{client_ip}",))
                                    conn.commit()
                                    ip_ban = None
                                else:
                                    cooldown_remaining = max(1, int((exp_dt - now_dt).total_seconds()))
                            except Exception:
                                pass
                        if ip_ban:
                            add_audit_log("BLOCKED_ACCESS", client_ip, hwid, "Blocked IP rejected", conn)
                            conn.commit()
                            resp_payload = {
                                "status": "blocked",
                                "ban_type": "temporary" if expires_at else "permanent",
                                "message": (
                                    f"Too many failed attempts. Temporary cooldown active ({cooldown_remaining}s remaining)."
                                    if cooldown_remaining
                                    else "Your IP address is blacklisted on this server."
                                ),
                            }
                            if cooldown_remaining:
                                resp_payload["cooldown_seconds"] = cooldown_remaining
                            self._send_json(403, resp_payload)
                            return

                    # 3. Check Master Passcode (owner override)
                    if verify_server_master_passcode(conn, candidate_key):
                        cur.execute(
                            "DELETE FROM failed_attempts WHERE identifier IN (?, ?, ?, ?)",
                            (f"ip:{client_ip}", f"hwid:{hwid}", client_ip, hwid),
                        )
                        add_audit_log("AUTH_SUCCESS", client_ip, hwid, "Valid master passcode authorization", conn)
                        conn.commit()
                        self._send_json(200, build_signed_auth_payload(
                            key_id="MASTER",
                            hwid=hwid,
                            tier="Master Passcode Enterprise",
                            expires_at=None,
                            nonce=nonce,
                            client_ip=client_ip,
                        ))
                        return

                    # 4. Check License Key
                    lic_row = cur.execute("SELECT * FROM licenses WHERE key = ?", (candidate_key,)).fetchone()
                    if lic_row:
                        lic = dict(lic_row)
                        bound_hwids = json.loads(lic["bound_hwids"])

                        if lic["status"] != "ACTIVE":
                            add_audit_log("AUTH_FAILED", client_ip, hwid, f"Inactive key status: {lic['status']}", conn)
                            conn.commit()
                            self._send_json(200, {
                                "status": "failed",
                                "message": f"License key is {lic['status'].lower()}.",
                            })
                            return

                        if lic["expires_at"]:
                            try:
                                exp = datetime.fromisoformat(lic["expires_at"])
                                if datetime.utcnow() > exp:
                                    conn.execute("UPDATE licenses SET status = 'EXPIRED' WHERE key = ?", (candidate_key,))
                                    add_audit_log("AUTH_FAILED", client_ip, hwid, "License key expired", conn)
                                    conn.commit()
                                    self._send_json(200, {
                                        "status": "failed",
                                        "message": "License key has expired.",
                                    })
                                    return
                            except Exception:
                                pass

                        # Strict HWID binding (always required)
                        if hwid not in bound_hwids:
                            if len(bound_hwids) >= lic["max_devices"]:
                                add_audit_log("AUTH_FAILED", client_ip, hwid, "Max device activations exceeded", conn)
                                conn.commit()
                                self._send_json(200, {
                                    "status": "failed",
                                    "message": f"License activation limit reached ({lic['max_devices']} devices bound).",
                                })
                                return
                            bound_hwids.append(hwid)
                            conn.execute(
                                "UPDATE licenses SET bound_hwids = ? WHERE key = ?",
                                (json.dumps(bound_hwids), candidate_key),
                            )

                        cur.execute(
                            "DELETE FROM failed_attempts WHERE identifier IN (?, ?, ?, ?)",
                            (f"ip:{client_ip}", f"hwid:{hwid}", client_ip, hwid),
                        )
                        add_audit_log("AUTH_SUCCESS", client_ip, hwid, f"Valid license authorization ({lic['tier']})", conn)
                        conn.commit()
                        self._send_json(200, build_signed_auth_payload(
                            key_id=hashlib.sha256(candidate_key.encode("utf-8")).hexdigest()[:16],
                            hwid=hwid,
                            tier=lic["tier"],
                            expires_at=lic["expires_at"],
                            nonce=nonce,
                            client_ip=client_ip,
                        ))
                        return

                    # 5. Credential Failed — track BOTH IP and HWID independently
                    now_iso = datetime.utcnow().isoformat()
                    ip_id = f"ip:{client_ip}"
                    hwid_id = f"hwid:{hwid}"

                    ip_row = cur.execute("SELECT count FROM failed_attempts WHERE identifier = ?", (ip_id,)).fetchone()
                    ip_fails = (ip_row["count"] + 1) if ip_row else 1
                    cur.execute(
                        "INSERT OR REPLACE INTO failed_attempts (identifier, count, last_attempt) VALUES (?, ?, ?)",
                        (ip_id, ip_fails, now_iso),
                    )

                    hw_row = cur.execute("SELECT count FROM failed_attempts WHERE identifier = ?", (hwid_id,)).fetchone()
                    hw_fails = (hw_row["count"] + 1) if hw_row else 1
                    cur.execute(
                        "INSERT OR REPLACE INTO failed_attempts (identifier, count, last_attempt) VALUES (?, ?, ?)",
                        (hwid_id, hw_fails, now_iso),
                    )

                    worst_fails = max(ip_fails, hw_fails)
                    remaining = max(0, AUTH_MAX_FAILURES - worst_fails)

                    if worst_fails >= AUTH_MAX_FAILURES:
                        cooldown_seconds = AUTH_LOCKOUT_MINUTES * 60
                        cooldown_exp = (datetime.utcnow() + timedelta(minutes=AUTH_LOCKOUT_MINUTES)).isoformat()
                        cur.execute(
                            """
                            INSERT OR REPLACE INTO blocked_ips (ip, blocked_at, reason, attempts, expires_at)
                            VALUES (?, ?, ?, ?, ?)
                            """,
                            (client_ip, now_iso, "Exceeded 3 failed attempts", worst_fails, cooldown_exp),
                        )
                        add_audit_log("IP_COOLDOWN", client_ip, hwid, "15-minute temporary lockout applied", conn)
                        conn.commit()
                        self._send_json(403, {
                            "status": "blocked",
                            "ban_type": "temporary",
                            "cooldown_seconds": cooldown_seconds,
                            "message": "Security lockout: 3 consecutive failed attempts. Temporary 15-minute cooldown active.",
                        })
                        return

                    add_audit_log("AUTH_FAILED", client_ip, hwid, f"Failed attempt #{worst_fails}", conn)
                    conn.commit()
                    self._send_json(200, {
                        "status": "failed",
                        "message": "Invalid license key or master passcode.",
                        "remaining_attempts": remaining,
                    })
                finally:
                    conn.close()
            return

        # =========================================================================
        # 2. ADMINISTRATIVE ENDPOINTS (Protected with Header Admin Key & Rate-Limiting)
        # =========================================================================
        is_limited, cooldown = is_admin_rate_limited(client_ip)
        if is_limited:
            self._send_json(429, {
                "error": f"Too many failed admin requests. Locked out for {cooldown} seconds.",
                "cooldown_seconds": cooldown,
            })
            return

        candidate_admin_key = self._extract_admin_key()
        expected_admin_key = get_admin_secret_key()
        if not candidate_admin_key or not secure_equals(candidate_admin_key, expected_admin_key):
            record_admin_failure(client_ip)
            self._send_json(401, {"error": "Unauthorized: Invalid Admin Secret Key"})
            return

        clear_admin_failures(client_ip)

        with db_lock:
            conn = get_db()
            try:
                # Update Master Passcode
                if path == "/api/admin/update-passcode":
                    new_passcode = str(body.get("new_passcode", "")).strip()
                    if not new_passcode or len(new_passcode) < 8:
                        self._send_json(400, {"error": "New passcode must be at least 8 characters."})
                        return
                    if is_leaked_passcode(new_passcode):
                        self._send_json(400, {"error": "Cannot reuse a previously compromised passcode."})
                        return

                    if get_master_passcode_override():
                        self._send_json(409, {
                            "error": "Master passcode is pinned by the JARVIS_MASTER_PASSCODE environment variable. "
                                     "Change it in your hosting dashboard instead.",
                        })
                        return

                    conn.execute(
                        "INSERT OR REPLACE INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
                        ("master_passcode_hash", hash_secret(new_passcode), datetime.utcnow().isoformat()),
                    )
                    conn.execute("DELETE FROM app_config WHERE key = 'master_passcode'")
                    add_audit_log("PASSCODE_CHANGED", client_ip, "", "Master passcode updated securely", conn)
                    conn.commit()
                    backup_sqlite_database(conn, get_backups_dir())

                    self._send_json(200, {
                        "success": True,
                        "status": "success",
                        "message": "Master passcode updated successfully.",
                    })
                    return

                # Generate Customer License Key
                if path == "/api/admin/generate-key":
                    preset = str(body.get("preset", "")).lower().strip()
                    if preset == "1_month":
                        duration_days = 30
                        tier = str(body.get("tier") or "Pro 1-Month")
                    elif preset == "3_months":
                        duration_days = 90
                        tier = str(body.get("tier") or "Pro 3-Month")
                    elif preset == "6_months":
                        duration_days = 180
                        tier = str(body.get("tier") or "Pro 6-Month")
                    elif preset == "12_months":
                        duration_days = 365
                        tier = str(body.get("tier") or "Enterprise 12-Month")
                    elif preset == "lifetime":
                        duration_days = 0
                        tier = str(body.get("tier") or "Enterprise Lifetime")
                    else:
                        try:
                            duration_days = max(0, int(body.get("duration_days", 365)))
                        except (TypeError, ValueError):
                            self._send_json(400, {"error": "Invalid duration_days"})
                            return
                        tier = str(body.get("tier") or "Professional Studio")

                    try:
                        max_devices = int(body.get("max_devices") or body.get("device_limit") or 1)
                    except (TypeError, ValueError):
                        self._send_json(400, {"error": "Invalid max_devices"})
                        return
                    if max_devices < 1:
                        self._send_json(400, {"error": "max_devices must be at least 1"})
                        return

                    notes = str(body.get("notes") or body.get("client_name") or "").strip()

                    entropy = secrets.token_hex(8).upper()
                    new_key = f"JM-{entropy[:4]}-{entropy[4:8]}-{entropy[8:12]}-{entropy[12:16]}"

                    expires_at = None
                    if duration_days > 0:
                        expires_at = (datetime.utcnow() + timedelta(days=duration_days)).isoformat()

                    created_at = datetime.utcnow().isoformat()
                    duration_display = "Lifetime" if duration_days == 0 else f"{duration_days} Days"

                    conn.execute(
                        """
                        INSERT INTO licenses (
                            key, tier, status, max_devices, bound_hwids, created_at,
                            expires_at, notes, client_name, preset, duration_display
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (new_key, tier, "ACTIVE", max_devices, "[]", created_at, expires_at, notes, notes, preset, duration_display),
                    )

                    add_audit_log("KEY_GENERATED", client_ip, "", f"Created key {new_key} ({tier})", conn)
                    conn.commit()
                    backup_sqlite_database(conn, get_backups_dir())

                    self._send_json(200, {
                        "success": True,
                        "status": "created",
                        "license_key": new_key,
                        "key": new_key,
                        "tier": tier,
                        "preset": preset,
                        "duration_display": duration_display,
                        "expires_at": expires_at,
                        "max_devices": max_devices,
                        "device_limit": max_devices,
                        "notes": notes,
                        "client_name": notes,
                    })
                    return

                # Key Mutation Endpoints (accept both "key" and "license_key")
                if path in (
                    "/api/admin/revoke-key",
                    "/api/admin/reactivate-key",
                    "/api/admin/delete-key",
                    "/api/admin/reset-hwid",
                ):
                    target_key = str(body.get("key") or body.get("license_key") or "").strip()
                    if not target_key:
                        self._send_json(400, {"error": "Missing license key."})
                        return

                    if path == "/api/admin/revoke-key":
                        cur = conn.execute("UPDATE licenses SET status = 'REVOKED' WHERE key = ?", (target_key,))
                        event, status_str, log_msg = "KEY_REVOKED", "revoked", f"Revoked key {target_key}"
                    elif path == "/api/admin/reactivate-key":
                        cur = conn.execute("UPDATE licenses SET status = 'ACTIVE' WHERE key = ?", (target_key,))
                        event, status_str, log_msg = "KEY_REACTIVATED", "active", f"Reactivated key {target_key}"
                    elif path == "/api/admin/delete-key":
                        cur = conn.execute("DELETE FROM licenses WHERE key = ?", (target_key,))
                        event, status_str, log_msg = "KEY_DELETED", "deleted", f"Deleted key {target_key}"
                    else:
                        cur = conn.execute("UPDATE licenses SET bound_hwids = '[]' WHERE key = ?", (target_key,))
                        event, status_str, log_msg = "HWID_RESET", "reset", f"Reset devices for key {target_key}"

                    if cur.rowcount == 0:
                        self._send_json(404, {"error": f"License key '{target_key}' not found."})
                        return

                    add_audit_log(event, client_ip, "", log_msg, conn)
                    conn.commit()
                    self._send_json(200, {"success": True, "status": status_str, "key": target_key})
                    return

                # Unblock IP
                if path == "/api/admin/unblock-ip":
                    ip_to_unblock = str(body.get("ip", "")).strip()
                    if not ip_to_unblock:
                        self._send_json(400, {"error": "Missing IP address."})
                        return
                    conn.execute("DELETE FROM blocked_ips WHERE ip = ?", (ip_to_unblock,))
                    conn.execute("DELETE FROM failed_attempts WHERE identifier IN (?, ?)", (f"ip:{ip_to_unblock}", ip_to_unblock))
                    add_audit_log("IP_UNBLOCKED", client_ip, "", f"Unblocked IP {ip_to_unblock}", conn)
                    conn.commit()
                    self._send_json(200, {"success": True, "status": "unblocked", "ip": ip_to_unblock})
                    return

                # Unblock HWID
                if path == "/api/admin/unblock-hwid":
                    hwid_to_unblock = str(body.get("hwid", "")).strip()
                    if not hwid_to_unblock:
                        self._send_json(400, {"error": "Missing HWID."})
                        return
                    conn.execute("DELETE FROM blocked_hwids WHERE hwid = ?", (hwid_to_unblock,))
                    conn.execute("DELETE FROM failed_attempts WHERE identifier IN (?, ?)", (f"hwid:{hwid_to_unblock}", hwid_to_unblock))
                    add_audit_log("HWID_UNBLOCKED", client_ip, "", f"Unblocked HWID {hwid_to_unblock}", conn)
                    conn.commit()
                    self._send_json(200, {"success": True, "status": "unblocked", "hwid": hwid_to_unblock})
                    return

                self._send_json(404, {"error": "Not Found"})
            finally:
                conn.close()


def run_server(port=8081):
    """Starts the concurrent HTTP server daemon on all interfaces."""
    init_database()
    server_address = ("0.0.0.0", port)
    httpd = JarvisHTTPServer(server_address, LicenseRequestHandler)
    logger.info("Jarvis Maps AI Security & License Gateway active on 0.0.0.0:%d", port)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down License Server...")
        httpd.server_close()


if __name__ == "__main__":
    env_port = os.getenv("PORT")
    if env_port and env_port.isdigit():
        port = int(env_port)
    elif len(sys.argv) > 1 and sys.argv[1].isdigit():
        port = int(sys.argv[1])
    else:
        port = 8081
    run_server(port)
