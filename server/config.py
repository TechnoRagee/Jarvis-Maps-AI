"""
server/config.py
----------------
Safe configuration, hashing, and cryptographic signing loader for Jarvis Maps AI Licensing Server.
Ensures zero secrets are hardcoded in the codebase.
"""

import os
import hmac
import base64
import hashlib
import json
import secrets
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

SERVER_DIR = os.path.dirname(os.path.abspath(__file__))

PBKDF2_PREFIX = "pbkdf2_sha256"
PBKDF2_ITERATIONS = 600_000

# Known leaked passcodes from historical git commits that must never remain active.
_LEAKED_PASSCODES = frozenset({
    "Jarvis2026!",
    "Vareen2608",
    "Vareen2004",
    "JarvisOwner2026Secure!",
})


def get_data_dir() -> str:
    """
    Returns the persistent data directory for licenses.db, backups, and config.
    Honors JARVIS_DATA_DIR (e.g. /var/data on Render persistent disk) and defaults to server/.
    """
    env_dir = os.getenv("JARVIS_DATA_DIR", "").strip()
    return os.path.abspath(env_dir) if env_dir else SERVER_DIR


def get_config_dir() -> str:
    return os.path.join(get_data_dir(), "config")


def get_db_file() -> str:
    return os.path.join(get_data_dir(), "licenses.db")


def get_backups_dir() -> str:
    return os.path.join(get_data_dir(), "backups")


def get_legacy_json_file() -> str:
    candidate = os.path.join(get_data_dir(), "license_db.json")
    if os.path.isfile(candidate):
        return candidate
    return os.path.join(SERVER_DIR, "license_db.json")


def is_proxy_trusted() -> bool:
    """
    Whether reverse-proxy headers (CF-Connecting-IP, X-Forwarded-For, X-Real-IP) should be trusted.
    Defaults to True on Render (RENDER env var set), False otherwise unless JARVIS_TRUST_PROXY=1.
    """
    raw = os.getenv("JARVIS_TRUST_PROXY", "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return bool(os.getenv("RENDER", "").strip())


def is_leaked_passcode(value: str) -> bool:
    return (value or "").strip() in _LEAKED_PASSCODES


def hash_secret(secret_value: str) -> str:
    """Hashes a passcode or secret using PBKDF2-HMAC-SHA256."""
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        secret_value.encode("utf-8"),
        salt.encode("utf-8"),
        PBKDF2_ITERATIONS,
    )
    return f"{PBKDF2_PREFIX}${PBKDF2_ITERATIONS}${salt}${dk.hex()}"


def verify_secret(candidate: str, stored: str) -> bool:
    """Verifies a candidate secret against a stored PBKDF2 hash in constant time."""
    if not candidate or not stored:
        return False
    if stored.startswith(f"{PBKDF2_PREFIX}$"):
        parts = stored.split("$")
        if len(parts) != 4:
            return False
        _, iter_str, salt, expected_hex = parts
        try:
            iterations = int(iter_str)
        except ValueError:
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256",
            candidate.encode("utf-8"),
            salt.encode("utf-8"),
            iterations,
        )
        return hmac.compare_digest(dk.hex(), expected_hex)
    return False


def get_master_passcode_override() -> str:
    """
    Returns the master passcode pinned via the JARVIS_MASTER_PASSCODE environment
    variable, or "" if not set. When set it takes priority over the database value.
    """
    return os.getenv("JARVIS_MASTER_PASSCODE", "").strip()


def get_admin_secret_key() -> str:
    """
    Retrieves the administrator secret key from:
    1. JARVIS_ADMIN_KEY environment variable
    2. <data_dir>/config/admin_secret.key file
    3. Auto-generates a secure 32-byte random key if not present.
    """
    env_key = os.getenv("JARVIS_ADMIN_KEY", "").strip()
    if env_key:
        return env_key

    config_dir = get_config_dir()
    secret_key_file = os.path.join(config_dir, "admin_secret.key")
    os.makedirs(config_dir, exist_ok=True)
    if os.path.isfile(secret_key_file):
        try:
            with open(secret_key_file, "r", encoding="utf-8") as f:
                saved = f.read().strip()
                if saved:
                    return saved
        except Exception:
            pass

    new_key = f"JARVIS-ADMIN-{secrets.token_hex(24).upper()}"
    try:
        with open(secret_key_file, "w", encoding="utf-8") as f:
            f.write(new_key + "\n")
        if hasattr(os, "chmod"):
            os.chmod(secret_key_file, 0o600)
    except Exception:
        pass

    return new_key


def _load_or_create_ed25519_key(env_var: str, filename: str) -> Ed25519PrivateKey:
    """Loads an Ed25519 private key from env var or disk, generating one if absent."""
    env_raw = os.getenv(env_var, "").strip()
    if env_raw:
        if "BEGIN PRIVATE KEY" in env_raw:
            loaded = serialization.load_pem_private_key(env_raw.encode("utf-8"), password=None)
            if isinstance(loaded, Ed25519PrivateKey):
                return loaded
            raise ValueError(f"{env_var} PEM is not an Ed25519 key")
        raw_bytes = base64.b64decode(env_raw)
        return Ed25519PrivateKey.from_private_bytes(raw_bytes)

    config_dir = get_config_dir()
    key_file = os.path.join(config_dir, filename)
    os.makedirs(config_dir, exist_ok=True)

    if os.path.isfile(key_file):
        with open(key_file, "r", encoding="utf-8") as f:
            saved = f.read().strip()
        if saved:
            return Ed25519PrivateKey.from_private_bytes(base64.b64decode(saved))

    priv = Ed25519PrivateKey.generate()
    raw_priv = priv.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    b64_priv = base64.b64encode(raw_priv).decode("ascii")
    try:
        with open(key_file, "w", encoding="utf-8") as f:
            f.write(b64_priv + "\n")
        if hasattr(os, "chmod"):
            os.chmod(key_file, 0o600)
    except Exception:
        pass
    return priv


def _public_key_b64(priv: Ed25519PrivateKey) -> str:
    raw_pub = priv.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return base64.b64encode(raw_pub).decode("ascii")


def _sign_json(priv: Ed25519PrivateKey, payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return base64.b64encode(priv.sign(canonical)).decode("ascii")


def get_signing_private_key() -> Ed25519PrivateKey:
    """Loads the license server's Ed25519 private signing key."""
    return _load_or_create_ed25519_key("JARVIS_SIGNING_PRIVATE_KEY", "signing_private.key")


def get_signing_public_key_b64() -> str:
    """Returns the base64-encoded Ed25519 public key for license certificates."""
    return _public_key_b64(get_signing_private_key())


def sign_license_payload(payload: dict) -> str:
    """Signs a canonical license certificate using the license server key."""
    return _sign_json(get_signing_private_key(), payload)


def get_release_signing_private_key() -> Ed25519PrivateKey:
    """Loads the offline release-only Ed25519 key (never deployed to the license server)."""
    return _load_or_create_ed25519_key("JARVIS_RELEASE_SIGNING_PRIVATE_KEY", "release_signing_private.key")


def get_release_signing_public_key_b64() -> str:
    """Returns the base64-encoded Ed25519 public key for signed app update manifests."""
    return _public_key_b64(get_release_signing_private_key())


def sign_release_payload(payload: dict) -> str:
    """Signs a canonical app update manifest using the dedicated offline release key."""
    return _sign_json(get_release_signing_private_key(), payload)
