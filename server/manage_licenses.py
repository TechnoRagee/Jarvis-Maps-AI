"""
Jarvis Maps AI — Administrator License & IP Blacklist CLI Manager
Interacts directly with the SQLite license database via server.db & server.config.
"""
import os
import sys
import json
import secrets
from datetime import datetime, timedelta

_SERVER_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_SERVER_DIR)
for _p in (_REPO_ROOT, _SERVER_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    from server.db import get_db_connection, init_schema, redact_audit_details
    from server.config import (
        get_db_file,
        get_admin_secret_key,
        get_signing_public_key_b64,
    )
except ImportError:
    from db import get_db_connection, init_schema, redact_audit_details
    from config import (
        get_db_file,
        get_admin_secret_key,
        get_signing_public_key_b64,
    )

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def show_menu():
    print("\n" + "=" * 60)
    print("      JARVIS MAPS AI - SECURITY & LICENSE MANAGER")
    print("=" * 60)
    print(" [1] View All Issued Licenses")
    print(" [2] Generate New Customer License Key")
    print(" [3] View Blacklisted IPs")
    print(" [4] Unblock an IP Address")
    print(" [5] View & Unblock Banned Hardware IDs (HWIDs)")
    print(" [6] View Recent Security Audit Logs")
    print(" [7] Show Server Admin Key & Ed25519 Public Key")
    print(" [8] Exit")
    print("=" * 60)


def main():
    db_path = get_db_file()
    conn = get_db_connection(db_path)
    init_schema(conn)
    conn.close()

    while True:
        show_menu()
        choice = input("Enter choice [1-8]: ").strip()
        conn = get_db_connection(db_path)
        try:
            if choice == "1":
                rows = conn.execute("SELECT * FROM licenses ORDER BY created_at DESC").fetchall()
                print(f"\n--- ISSUED LICENSES ({len(rows)}) ---")
                for r in rows:
                    devices = len(json.loads(r["bound_hwids"] or "[]"))
                    exp = r["expires_at"] or "LIFETIME"
                    print(f"Key: {r['key']}")
                    print(f"  Tier: {r['tier']} | Status: {r['status']} | Devices: {devices}/{r['max_devices']}")
                    print(f"  Expires: {exp} | Notes: {r['notes'] or 'N/A'}\n")

            elif choice == "2":
                print("\n--- GENERATE NEW LICENSE KEY ---")
                tier = input("Enter tier name [e.g. Pro Studio / Enterprise]: ").strip() or "Pro Studio"
                days_str = input("Validity in days (0 for Lifetime) [default 365]: ").strip() or "365"
                try:
                    days = int(days_str)
                except ValueError:
                    days = 365
                devices_str = input("Max Allowed Computers [default 1]: ").strip() or "1"
                try:
                    devices = int(devices_str)
                except ValueError:
                    devices = 1
                notes = input("Customer Name / Order ID: ").strip()

                entropy = secrets.token_hex(8).upper()
                new_key = f"JM-{entropy[:4]}-{entropy[4:8]}-{entropy[8:12]}-{entropy[12:16]}"
                created_at = datetime.utcnow().isoformat()
                expires_at = (datetime.utcnow() + timedelta(days=days)).isoformat() if days > 0 else None
                duration_display = "Lifetime" if days == 0 else f"{days} Days"

                with conn:
                    conn.execute("""
                        INSERT INTO licenses (
                            key, tier, status, max_devices, bound_hwids, created_at,
                            expires_at, notes, client_name, preset, duration_display
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (new_key, tier, "ACTIVE", devices, "[]", created_at, expires_at, notes, notes, "", duration_display))
                    conn.execute("""
                        INSERT INTO audit_logs (timestamp, event, ip, hwid, details)
                        VALUES (?, ?, ?, ?, ?)
                    """, (created_at, "KEY_GENERATED", "CLI", "", f"Created key {new_key} ({tier})"))

                print("\n[+] LICENSE KEY CREATED SUCCESSFULLY:")
                print(f"    Key: {new_key}")
                print(f"    Tier: {tier} | Max PCs: {devices}")
                print(f"    Expires: {expires_at or 'LIFETIME'}")

            elif choice == "3":
                rows = conn.execute("SELECT * FROM blocked_ips ORDER BY blocked_at DESC").fetchall()
                print(f"\n--- BLACKLISTED IP ADDRESSES ({len(rows)}) ---")
                if not rows:
                    print("No IP addresses are currently blocked.")
                for r in rows:
                    print(f"IP: {r['ip']} | Blocked: {r['blocked_at']} | Expires: {r['expires_at'] or 'Permanent'}")
                    print(f"  Reason: {r['reason']}\n")

            elif choice == "4":
                target_ip = input("Enter IP Address to unblock: ").strip()
                with conn:
                    cur = conn.execute("DELETE FROM blocked_ips WHERE ip = ?", (target_ip,))
                    conn.execute("DELETE FROM failed_attempts WHERE identifier = ?", (f"ip:{target_ip}",))
                    conn.execute("DELETE FROM failed_attempts WHERE identifier = ?", (target_ip,))
                if cur.rowcount > 0:
                    print(f"[+] IP {target_ip} has been UNBLOCKED.")
                else:
                    print(f"[!] IP {target_ip} is not currently blocked.")

            elif choice == "5":
                rows = conn.execute("SELECT * FROM blocked_hwids ORDER BY blocked_at DESC").fetchall()
                print(f"\n--- BANNED HARDWARE IDS ({len(rows)}) ---")
                if not rows:
                    print("No hardware devices are currently banned.")
                for r in rows:
                    print(f"HWID: {r['hwid']} | Blocked: {r['blocked_at']} | Reason: {r['reason']}")
                unblock_target = input("\nEnter HWID to unban (or leave blank to return): ").strip()
                if unblock_target:
                    with conn:
                        cur = conn.execute("DELETE FROM blocked_hwids WHERE hwid = ?", (unblock_target,))
                        conn.execute("DELETE FROM failed_attempts WHERE identifier = ?", (f"hwid:{unblock_target}",))
                        conn.execute("DELETE FROM failed_attempts WHERE identifier = ?", (unblock_target,))
                    if cur.rowcount > 0:
                        print(f"[+] HWID {unblock_target} unbanned!")
                    else:
                        print(f"[!] HWID {unblock_target} not found.")

            elif choice == "6":
                rows = conn.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT 25").fetchall()
                print(f"\n--- RECENT SECURITY AUDIT LOGS ({len(rows)}) ---")
                for entry in reversed(rows):
                    ts = (entry["timestamp"] or "")[:19]
                    details = redact_audit_details(entry["details"] or "")
                    print(f"[{ts}] {entry['event']} | IP: {entry['ip']} | {details}")

            elif choice == "7":
                admin_key = get_admin_secret_key()
                pub_b64 = get_signing_public_key_b64()
                print(f"\nDatabase path: {db_path}")
                print(f"Admin Secret Key: {admin_key}")
                print(f"Ed25519 Public Key (Base64): {pub_b64}")

            elif choice == "8":
                print("Exiting manager.")
                break
        finally:
            conn.close()


if __name__ == "__main__":
    main()
