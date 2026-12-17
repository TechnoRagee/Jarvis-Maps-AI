"""
tools/sign_release.py
---------------------
Signs Website/version.json with the dedicated offline Ed25519 release signing key
(JARVIS_RELEASE_SIGNING_PRIVATE_KEY or server/config/release_signing_private.key)
and computes the installer SHA-256 hash when an installer path is provided.
"""
import os
import sys
import json
import hashlib

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from server.config import sign_release_payload, get_release_signing_public_key_b64


def compute_sha256(file_path: str) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def main():
    manifest_path = os.path.join(_ROOT, "Website", "version.json")
    exe_sha = compute_sha256(sys.argv[1]) if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]) else None

    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    if exe_sha:
        manifest["sha256"] = exe_sha

    signed_fields = {
        "latest_version": str(manifest.get("latest_version") or "").strip(),
        "download_url": str(manifest.get("download_url") or "").strip(),
        "sha256": str(manifest.get("sha256") or "").strip().lower(),
    }
    manifest["signature"] = sign_release_payload(signed_fields)

    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
        f.write("\n")

    print("[+] Signed Website/version.json with dedicated release signing key.")
    print(f"    Release Public Key: {get_release_signing_public_key_b64()}")
    print(f"    SHA-256:            {signed_fields['sha256']}")


if __name__ == "__main__":
    main()
