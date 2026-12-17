"""
Jarvis Maps AI — Hardware ID (HWID) & Licensing Client Engine
Provides hardware fingerprinting, Ed25519 certificate verification,
local tamper detection, and cloud license verification.
"""
import os
import sys
import json
import uuid
import base64
import hashlib
import secrets
import platform
import subprocess
import urllib.request
import urllib.error
from datetime import datetime, timedelta
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.exceptions import InvalidSignature

# Local license storage path in AppData or workspace
LICENSE_VAULT_FILE = os.path.join(
    os.getenv("LOCALAPPDATA", os.path.expanduser("~")),
    "JarvisMapsAI",
    ".jarvis_license.vault",
)

# Cache path for last known verified server
SERVER_CACHE_FILE = os.path.join(
    os.getenv("LOCALAPPDATA", os.path.expanduser("~")),
    "JarvisMapsAI",
    ".server_cache",
)

# Optional dynamic discovery endpoint (must be HTTPS)
DISCOVERY_ENDPOINT = os.getenv("JARVIS_DISCOVERY_URL", "")

# Pinned Ed25519 public key matching the license server's signing key
PRODUCTION_PUBLIC_KEY_B64 = "u5a9mI+K6AYgiQKlwkkdnE7p65clhoVL+5DubiAi1iY="


def get_public_verify_key() -> Ed25519PublicKey:
    """
    Returns the Ed25519 public key used to verify server responses and offline vault certificates.
    In frozen production builds, the pinned key is strictly enforced.
    """
    b64_key = PRODUCTION_PUBLIC_KEY_B64
    if not getattr(sys, "frozen", False):
        override = os.getenv("JARVIS_SIGNING_PUBLIC_KEY", "").strip()
        if override:
            b64_key = override
    raw_bytes = base64.b64decode(b64_key)
    return Ed25519PublicKey.from_public_bytes(raw_bytes)


def verify_certificate_signature(
    certificate: dict,
    signature_b64: str,
    *,
    expected_nonce: str | None = None,
    expected_hwid: str | None = None,
    require_offline_lease: bool = False,
) -> bool:
    """
    Verifies an Ed25519-signed license certificate against the pinned public key,
    local HWID, optional request nonce, license expiration, and bounded offline lease.
    """
    if not isinstance(certificate, dict) or not signature_b64:
        return False
    try:
        target_hwid = expected_hwid or get_machine_hwid()
        if certificate.get("hwid") != target_hwid:
            return False
        if expected_nonce is not None and certificate.get("nonce") != expected_nonce:
            return False

        now_dt = datetime.utcnow()
        expiry_str = certificate.get("expires_at")
        if expiry_str:
            if now_dt > datetime.fromisoformat(expiry_str):
                return False

        lease_str = certificate.get("offline_valid_until")
        if require_offline_lease and not lease_str:
            return False
        if lease_str:
            lease_dt = datetime.fromisoformat(lease_str)
            if now_dt > lease_dt:
                return False
            issued_str = certificate.get("issued_at")
            if issued_str:
                issued_dt = datetime.fromisoformat(issued_str)
                if (lease_dt - issued_dt) > timedelta(days=31):
                    return False

        canonical = json.dumps(certificate, sort_keys=True, separators=(",", ":")).encode("utf-8")
        sig_bytes = base64.b64decode(signature_b64)
        get_public_verify_key().verify(sig_bytes, canonical)
        return True
    except (InvalidSignature, ValueError, TypeError, Exception):
        return False


def resolve_dynamic_discovery_url(discovery_url: str) -> str | None:
    """
    Safely queries an HTTPS dynamic discovery endpoint for the current server URL.
    Validates payload format strictly: {"version": "1.0", "server_url": "https://..."}.
    Rejects any insecure HTTP addresses in production.
    """
    if not discovery_url or not discovery_url.lower().startswith("https://"):
        return None

    try:
        req = urllib.request.Request(
            discovery_url,
            headers={"User-Agent": "JarvisMapsAI-Discovery/1.1", "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            candidate = str(data.get("server_url", "")).strip()

            # Enforce HTTPS strictly (prevent downgrade attacks)
            if candidate and candidate.lower().startswith("https://"):
                try:
                    os.makedirs(os.path.dirname(SERVER_CACHE_FILE), exist_ok=True)
                    with open(SERVER_CACHE_FILE, "w", encoding="utf-8") as f:
                        json.dump({"server_url": candidate, "updated_at": datetime.utcnow().isoformat()}, f)
                except Exception:
                    pass
                return candidate
    except Exception:
        pass
    return None


def get_cached_server_url() -> str | None:
    """Retrieves last known valid HTTPS server URL from local cache."""
    if os.path.isfile(SERVER_CACHE_FILE):
        try:
            with open(SERVER_CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                cached = str(data.get("server_url", "")).strip()
                if cached.lower().startswith("https://"):
                    return cached
        except Exception:
            pass
    return None


def get_license_server_urls() -> list[str]:
    """
    Returns prioritized list of candidate license server URLs.
    In frozen production builds, untrusted local overrides and plain HTTP fallbacks are disabled.
    In dev mode, server_url.txt and JARVIS_LICENSE_SERVER are supported (all responses still require Ed25519 signature).
    """
    urls: list[str] = []
    is_frozen = getattr(sys, "frozen", False)

    if not is_frozen:
        env_server = os.getenv("JARVIS_LICENSE_SERVER", "").strip()
        if env_server:
            urls.append(env_server)

        app_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
        config_paths = [
            os.path.join(app_dir, "server_url.txt"),
            os.path.join(os.getenv("LOCALAPPDATA", ""), "JarvisMapsAI", "server_url.txt"),
        ]
        for p in config_paths:
            if os.path.isfile(p):
                try:
                    with open(p, "r", encoding="utf-8") as f:
                        u = f.read().strip()
                        if u and u not in urls:
                            urls.append(u)
                except Exception:
                    pass

    if DISCOVERY_ENDPOINT:
        discovered = resolve_dynamic_discovery_url(DISCOVERY_ENDPOINT)
        if discovered and discovered not in urls:
            urls.append(discovered)

    cached_server = get_cached_server_url()
    if cached_server and cached_server not in urls:
        urls.append(cached_server)

    production_url = "https://jarvis-maps-ai.onrender.com"
    if production_url not in urls:
        urls.append(production_url)

    if not is_frozen:
        for dev_fallback in ("http://192.168.1.244:8081", "http://localhost:8081"):
            if dev_fallback not in urls:
                urls.append(dev_fallback)

    return urls


_CACHED_HWID = None


def get_machine_hwid() -> str:
    """
    Computes a deterministic, tamper-resistant Hardware ID (HWID)
    from Motherboard UUID, Windows MachineGuid, and CPU Identifier.
    """
    global _CACHED_HWID
    if _CACHED_HWID:
        return _CACHED_HWID

    raw_identifiers = []

    if sys.platform == "win32":
        try:
            import winreg
            reg_key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
                0,
                winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
            )
            guid, _ = winreg.QueryValueEx(reg_key, "MachineGuid")
            winreg.CloseKey(reg_key)
            if guid:
                raw_identifiers.append(f"GUID:{guid.strip()}")
        except Exception:
            pass

    try:
        if sys.platform == "win32":
            output = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_BaseBoard).SerialNumber"],
                stderr=subprocess.DEVNULL,
                timeout=3,
            ).decode().strip()
            if output:
                raw_identifiers.append(f"BOARD:{output}")
    except Exception:
        pass

    try:
        if sys.platform == "win32":
            output = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Processor).ProcessorId"],
                stderr=subprocess.DEVNULL,
                timeout=3,
            ).decode().strip()
            if output:
                raw_identifiers.append(f"CPU:{output}")
    except Exception:
        pass

    mac = uuid.getnode()
    raw_identifiers.append(f"MAC:{mac}")
    raw_identifiers.append(f"NODE:{platform.node()}:{platform.machine()}")

    combined = "|".join(raw_identifiers)
    digest = hashlib.sha256(combined.encode("utf-8")).hexdigest().upper()

    _CACHED_HWID = f"JM-HWID-{digest[:4]}-{digest[4:8]}-{digest[8:12]}-{digest[12:16]}"
    return _CACHED_HWID


def _read_vault() -> dict:
    if not os.path.exists(LICENSE_VAULT_FILE):
        return {}
    try:
        with open(LICENSE_VAULT_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_vault(data: dict) -> bool:
    try:
        os.makedirs(os.path.dirname(LICENSE_VAULT_FILE), exist_ok=True)
        with open(LICENSE_VAULT_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        return True
    except Exception:
        return False


def check_local_cooldown() -> tuple[bool, int, str]:
    """
    Checks if a temporary local cooldown is currently active.
    Automatically clears expired cooldowns.
    Returns (is_cooling_down, remaining_seconds, reason).
    """
    data = _read_vault()
    until_str = data.get("cooldown_until")
    if not until_str:
        return False, 0, ""
    try:
        until_dt = datetime.fromisoformat(until_str)
        now_dt = datetime.utcnow()
        if now_dt < until_dt:
            remaining = max(1, int((until_dt - now_dt).total_seconds()))
            return True, remaining, data.get("cooldown_reason", "Temporary security cooldown active.")
        # Expired — clear cooldown automatically
        data.pop("cooldown_until", None)
        data.pop("cooldown_reason", None)
        _write_vault(data)
    except Exception:
        pass
    return False, 0, ""


def apply_local_cooldown(seconds: int = 900, reason: str = "Temporary security cooldown"):
    """Applies a timed local cooldown (never a permanent ban)."""
    data = _read_vault()
    seconds = max(30, min(int(seconds or 900), 86400))
    data["hwid"] = get_machine_hwid()
    data["cooldown_until"] = (datetime.utcnow() + timedelta(seconds=seconds)).isoformat()
    data["cooldown_reason"] = reason
    data.pop("is_banned", None)
    data.pop("ban_reason", None)
    _write_vault(data)


def check_local_hardware_ban() -> tuple[bool, str]:
    """Checks if this device has a permanent local hardware ban."""
    data = _read_vault()
    if data.get("is_banned"):
        reason = data.get("ban_reason", "Hardware banned due to unauthorized security violations.")
        return True, reason
    return False, ""


def apply_local_hardware_ban(reason: str = "Workstation permanently blacklisted"):
    """Marks this machine as permanently blacklisted locally (only for permanent server bans)."""
    data = {
        "hwid": get_machine_hwid(),
        "is_banned": True,
        "banned_at": datetime.utcnow().isoformat(),
        "ban_reason": reason,
    }
    _write_vault(data)


def clear_local_ban_state():
    """Clears local ban/cooldown markers after successful server authorization or unblock."""
    data = _read_vault()
    changed = False
    for key in ("is_banned", "banned_at", "ban_reason", "cooldown_until", "cooldown_reason"):
        if key in data:
            data.pop(key, None)
            changed = True
    if changed:
        _write_vault(data)


def save_active_license_token(token_data: dict) -> bool:
    """Stores an Ed25519-signed license certificate locally for offline access."""
    cert = token_data.get("certificate")
    sig = token_data.get("signature")
    if not verify_certificate_signature(cert, sig):
        return False

    payload = {
        "key": token_data.get("key", ""),
        "tier": cert.get("tier", token_data.get("tier", "Licensed")),
        "expires_at": cert.get("expires_at"),
        "cached_hwid": get_machine_hwid(),
        "cached_at": datetime.utcnow().isoformat(),
        "certificate": cert,
        "signature": sig,
    }
    return _write_vault(payload)


def get_cached_license() -> dict | None:
    """Retrieves and cryptographically verifies any locally stored license certificate."""
    data = _read_vault()
    if not data or data.get("is_banned"):
        return None

    if data.get("cached_hwid") != get_machine_hwid():
        return None

    cert = data.get("certificate")
    sig = data.get("signature")
    if not verify_certificate_signature(cert, sig, require_offline_lease=True):
        return None

    return data


def verify_online_license(key_or_password: str, server_url: str = None) -> dict:
    """
    Submits candidate license key or master passcode to central license server
    with a fresh per-request nonce and verifies the Ed25519 response signature.
    """
    candidate_urls = [server_url] if server_url else get_license_server_urls()
    hwid = get_machine_hwid()
    nonce = secrets.token_hex(16)
    payload = json.dumps({
        "key": key_or_password.strip(),
        "hwid": hwid,
        "nonce": nonce,
        "platform": platform.platform(),
        "hostname": platform.node(),
    }).encode("utf-8")

    for base_url in candidate_urls:
        if not base_url:
            continue
        endpoint = f"{base_url.rstrip('/')}/api/license/verify"
        req = urllib.request.Request(
            endpoint,
            data=payload,
            headers={"Content-Type": "application/json", "User-Agent": "JarvisMapsAI-Client/1.1"},
        )

        try:
            with urllib.request.urlopen(req, timeout=35) as response:
                result = json.loads(response.read().decode("utf-8"))
                result["connected_server"] = base_url
                if result.get("status") == "authorized":
                    cert = result.get("certificate")
                    sig = result.get("signature")
                    if not verify_certificate_signature(
                        cert, sig, expected_nonce=nonce, expected_hwid=hwid
                    ):
                        return {
                            "status": "failed",
                            "message": "License server response failed cryptographic signature verification.",
                        }
                return result
        except urllib.error.HTTPError as e:
            try:
                err_data = json.loads(e.read().decode("utf-8"))
                return err_data
            except Exception:
                return {"status": "error", "message": f"Server HTTP Error {e.code}"}
        except (urllib.error.URLError, TimeoutError, OSError):
            continue
        except Exception:
            continue

    return {
        "status": "offline",
        "message": f"License server unreachable. Tried: {', '.join(candidate_urls)}",
    }
