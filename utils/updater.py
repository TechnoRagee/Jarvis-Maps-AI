"""
updater.py
----------
Jarvis Maps AI — In-App Update Checker & 1-Click Installer Engine.
Checks the live Vercel manifest (version.json), enforces HTTPS + trusted hosts,
verifies mandatory SHA-256 checksums (and optional Ed25519 manifest signatures),
and upgrades the installed app cleanly.
"""

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from tkinter import messagebox, ttk
import urllib.parse
import webbrowser

import certifi
import requests
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.exceptions import InvalidSignature

CURRENT_VERSION = "1.1.1"
DEFAULT_UPDATE_URL = os.getenv(
    "JARVIS_UPDATE_URL",
    "https://jarvis-maps-ai.vercel.app/version.json",
)
FALLBACK_DOWNLOAD_PAGE = "https://jarvis-maps-ai.vercel.app/#download"

TRUSTED_UPDATE_HOSTS = frozenset({
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "jarvis-maps-ai.vercel.app",
})

# Dedicated offline release signing public key (separate from license server key)
RELEASE_PUBLIC_KEY_B64 = "hQk1FtFQ13CmFHPDeW+rDZ3IW3P9vttHUWqa8kTNCu0="

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _is_trusted_https_url(url: str, *, allow_any_host: bool = False) -> bool:
    """Validates that a URL uses HTTPS and (unless disabled) targets an allowlisted release host."""
    if not url:
        return False
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except Exception:
        return False
    if parsed.scheme.lower() != "https":
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    if allow_any_host:
        return True
    extra = {
        h.strip().lower()
        for h in os.getenv("JARVIS_TRUSTED_UPDATE_HOSTS", "").split(",")
        if h.strip()
    }
    return host in (TRUSTED_UPDATE_HOSTS | extra)


def verify_manifest_signature(manifest: dict) -> tuple[bool, str]:
    """
    Strictly verifies the mandatory Ed25519 signature of a version manifest.
    Signed canonical object: {"latest_version", "download_url", "sha256"}.
    """
    sig_b64 = str(manifest.get("signature") or "").strip()
    if not sig_b64:
        return False, "Update manifest is missing a cryptographic signature."

    b64_key = RELEASE_PUBLIC_KEY_B64
    if not getattr(sys, "frozen", False):
        override = os.getenv("JARVIS_RELEASE_PUBLIC_KEY", "").strip()
        if override:
            b64_key = override

    try:
        pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(b64_key))
        signed_payload = {
            "latest_version": str(manifest.get("latest_version") or "").strip(),
            "download_url": str(manifest.get("download_url") or "").strip(),
            "sha256": str(manifest.get("sha256") or "").strip().lower(),
        }
        canonical = json.dumps(signed_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        pub.verify(base64.b64decode(sig_b64), canonical)
        return True, ""
    except (InvalidSignature, ValueError, Exception):
        return False, "Update manifest signature verification failed."


def parse_version_tuple(version_str: str) -> tuple:
    """Parse a version string into a comparable tuple of integers (e.g. '1.2.3' -> (1, 2, 3))."""
    if not version_str:
        return (0, 0, 0)
    nums = re.findall(r"\d+", str(version_str))
    return tuple(int(n) for n in nums) if nums else (0, 0, 0)


def is_version_newer(latest_version: str, current_version: str = CURRENT_VERSION) -> bool:
    """Return True if latest_version is strictly higher than current_version."""
    return parse_version_tuple(latest_version) > parse_version_tuple(current_version)


def fetch_version_manifest(manifest_url: str = None, timeout: float = 6.0) -> dict | None:
    """Synchronously fetch the online version manifest JSON over HTTPS."""
    url = manifest_url or DEFAULT_UPDATE_URL
    if not _is_trusted_https_url(url, allow_any_host=not getattr(sys, "frozen", False)):
        return None
    try:
        resp = requests.get(
            url,
            timeout=timeout,
            verify=certifi.where(),
            headers={
                "User-Agent": f"JarvisMapsAI-Updater/{CURRENT_VERSION}",
                "Accept": "application/json",
                "Cache-Control": "no-cache",
            },
        )
        if resp.status_code == 200:
            return resp.json()
    except Exception:
        pass
    return None


def check_for_updates_async(root: tk.Tk, on_result, manifest_url: str = None, silent_if_latest: bool = True):
    """
    Check for updates in a background thread to avoid UI freezing.
    Calls on_result(result_dict) on the Tkinter main thread via root.after.
    """
    def _worker():
        manifest = fetch_version_manifest(manifest_url)
        if not manifest:
            res = {
                "success": False,
                "update_available": False,
                "current_version": CURRENT_VERSION,
                "message": "Could not connect to update server.",
                "silent": silent_if_latest,
            }
        else:
            sig_ok, sig_err = verify_manifest_signature(manifest)
            if not sig_ok:
                res = {
                    "success": False,
                    "update_available": False,
                    "current_version": CURRENT_VERSION,
                    "message": sig_err,
                    "silent": silent_if_latest,
                }
            else:
                latest_ver = manifest.get("latest_version", CURRENT_VERSION)
                update_avail = is_version_newer(latest_ver, CURRENT_VERSION)
                res = {
                    "success": True,
                    "update_available": update_avail,
                    "current_version": CURRENT_VERSION,
                    "latest_version": latest_ver,
                    "release_name": manifest.get("release_name", f"Jarvis Maps AI v{latest_ver}"),
                    "release_date": manifest.get("release_date", ""),
                    "download_url": manifest.get("download_url", FALLBACK_DOWNLOAD_PAGE),
                    "sha256": str(manifest.get("sha256") or "").strip().lower(),
                    "changelog": manifest.get("changelog", []),
                    "critical": manifest.get("critical", False),
                    "silent": silent_if_latest,
                }

        try:
            if root and root.winfo_exists():
                root.after(0, lambda: on_result(res))
        except Exception:
            pass

    threading.Thread(target=_worker, daemon=True).start()


def open_website_download(url: str = None):
    """Launch the user's default web browser to a safe HTTPS download URL/portal."""
    target_url = url if _is_trusted_https_url(url or "") else FALLBACK_DOWNLOAD_PAGE
    try:
        webbrowser.open_new_tab(target_url)
    except Exception:
        pass


def download_installer(
    download_url: str,
    dest_path: str,
    *,
    expected_sha256: str = "",
    progress_callback=None,
    cancel_event: threading.Event | None = None,
) -> tuple[bool, str]:
    """
    Stream the installer EXE to `dest_path`, enforcing HTTPS, trusted host,
    PE magic bytes, and a mandatory valid SHA-256 checksum.
    Returns (success, error_message).
    """
    clean_sha = str(expected_sha256 or "").strip().lower()
    if not _SHA256_RE.match(clean_sha):
        return False, "Missing or invalid SHA-256 checksum — update aborted for safety."

    if not _is_trusted_https_url(download_url):
        return False, "Untrusted or non-HTTPS download URL — update aborted for safety."

    try:
        with requests.get(
            download_url,
            stream=True,
            allow_redirects=True,
            timeout=30,
            verify=certifi.where(),
            headers={"User-Agent": f"JarvisMapsAI-Updater/{CURRENT_VERSION}"},
        ) as resp:
            if resp.status_code != 200:
                return False, f"Download failed (HTTP {resp.status_code})."

            if not _is_trusted_https_url(resp.url):
                return False, "Redirected to untrusted or non-HTTPS host — update aborted."

            total_bytes = int(resp.headers.get("Content-Length", 0) or 0)
            downloaded = 0
            sha = hashlib.sha256()

            with open(dest_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=1024 * 256):
                    if cancel_event and cancel_event.is_set():
                        return False, "Download cancelled."
                    if not chunk:
                        continue
                    f.write(chunk)
                    sha.update(chunk)
                    downloaded += len(chunk)
                    if progress_callback:
                        progress_callback(downloaded, total_bytes)

        if downloaded < 1024 * 100:
            _safe_remove(dest_path)
            return False, "Downloaded file is unexpectedly small — check the release URL."

        with open(dest_path, "rb") as f:
            if f.read(2) != b"MZ":
                _safe_remove(dest_path)
                return False, "Downloaded file is not a valid Windows executable (.exe)."

        actual_sha = sha.hexdigest().lower()
        if actual_sha != clean_sha:
            _safe_remove(dest_path)
            return False, "Checksum mismatch — update aborted for safety."

        return True, ""
    except Exception as exc:
        _safe_remove(dest_path)
        return False, str(exc)[:140]


def _safe_remove(path: str):
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except Exception:
        pass


def launch_silent_upgrade(installer_path: str, app_root: tk.Tk | None = None):
    """
    Launch the Inno Setup installer cleanly, close the running app so files
    can be overwritten, and relaunch JarvisMapsAI.exe once the upgrade completes.
    """
    is_frozen = getattr(sys, "frozen", False)
    if is_frozen:
        exe_path = os.path.abspath(sys.executable)
        cmd = (
            f'ping 127.0.0.1 -n 3 >nul & '
            f'"{installer_path}" /SILENT /CLOSEAPPLICATIONS /NOCANCEL & '
            f'start "" "{exe_path}"'
        )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        subprocess.Popen(["cmd.exe", "/c", cmd], creationflags=creationflags)
        if app_root:
            try:
                app_root.destroy()
            except Exception:
                pass
        os._exit(0)
    else:
        subprocess.Popen([installer_path])


class UpdateNotificationDialog:
    """Modern dark theme modal window with 1-click in-app download & install."""

    def __init__(self, parent: tk.Tk, update_info: dict):
        self.parent = parent
        self.dialog = tk.Toplevel(parent)
        self.dialog.title("🚀 Update Available — Jarvis Maps AI")
        self.dialog.configure(bg="#0b0f19")
        self.dialog.resizable(False, False)

        w, h = 550, 520
        sw = self.dialog.winfo_screenwidth()
        sh = self.dialog.winfo_screenheight()
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2 - 30)
        self.dialog.geometry(f"{w}x{h}+{x}+{y}")
        self.dialog.transient(parent)
        self.dialog.grab_set()

        self.update_info = update_info
        self.cancel_event = threading.Event()
        self._downloading = False
        self.dialog.protocol("WM_DELETE_WINDOW", self._on_close)
        self._build_ui()

    def _on_close(self):
        if self._downloading:
            self.cancel_event.set()
        self.dialog.destroy()

    def _build_ui(self):
        card = tk.Frame(self.dialog, bg="#111827", highlightthickness=1, highlightbackground="#374151", padx=24, pady=20)
        card.pack(fill="both", expand=True, padx=14, pady=14)

        header_row = tk.Frame(card, bg="#111827")
        header_row.pack(fill="x", pady=(0, 12))

        tk.Label(header_row, text="🚀", font=("Segoe UI", 26), bg="#111827").pack(side="left", padx=(0, 12))

        title_col = tk.Frame(header_row, bg="#111827")
        title_col.pack(side="left", fill="x", expand=True)

        latest_v = self.update_info.get("latest_version", "New Version")
        tk.Label(title_col, text=f"Update Available: v{latest_v}", font=("Segoe UI", 15, "bold"), bg="#111827", fg="#f9fafb").pack(anchor="w")
        rel_name = self.update_info.get("release_name", "A new version of Jarvis Maps AI is ready.")
        tk.Label(title_col, text=rel_name, font=("Segoe UI", 9), bg="#111827", fg="#9ca3af").pack(anchor="w", pady=(2, 0))

        badge_box = tk.Frame(card, bg="#1f2937", highlightthickness=1, highlightbackground="#374151", padx=12, pady=8)
        badge_box.pack(fill="x", pady=(0, 12))

        curr_v = self.update_info.get("current_version", CURRENT_VERSION)
        rel_date = self.update_info.get("release_date", "Recently Released")

        tk.Label(
            badge_box,
            text=f"Current: v{curr_v}   ➜   Latest: v{latest_v}   •   Released: {rel_date}",
            font=("Consolas", 10, "bold"), bg="#1f2937", fg="#38bdf8",
        ).pack(anchor="w")

        tk.Label(card, text="What's New in this Release:", font=("Segoe UI", 10, "bold"), bg="#111827", fg="#e5e7eb").pack(anchor="w", pady=(0, 6))

        changelog_frame = tk.Frame(card, bg="#0d1117", highlightthickness=1, highlightbackground="#21262d", padx=12, pady=10)
        changelog_frame.pack(fill="both", expand=True, pady=(0, 12))

        items = self.update_info.get("changelog", [])
        if not items:
            items = ["New UI improvements and enhancements", "Faster geospatial processing", "Bug fixes and stability updates"]

        for item in items[:5]:
            row = tk.Frame(changelog_frame, bg="#0d1117")
            row.pack(fill="x", pady=2)
            tk.Label(row, text="•", font=("Segoe UI", 10, "bold"), bg="#0d1117", fg="#34d399").pack(side="left", padx=(0, 6), anchor="n")
            tk.Label(row, text=item, font=("Segoe UI", 9), bg="#0d1117", fg="#d1d5db", wraplength=430, justify="left").pack(side="left", fill="x", expand=True)

        self.progress_lbl = tk.Label(card, text="", font=("Segoe UI", 9), bg="#111827", fg="#38bdf8", anchor="w")
        self.progress_lbl.pack(fill="x", pady=(0, 4))

        self.progress_bar = ttk.Progressbar(card, mode="determinate", maximum=100)
        self.progress_bar.pack(fill="x", pady=(0, 12))

        btn_row = tk.Frame(card, bg="#111827")
        btn_row.pack(fill="x")

        download_url = self.update_info.get("download_url", FALLBACK_DOWNLOAD_PAGE)
        expected_sha = self.update_info.get("sha256", "")

        self.install_btn = tk.Button(
            btn_row,
            text="⬇️ Download & Install Update",
            font=("Segoe UI", 10, "bold"),
            bg="#2563eb", fg="#ffffff", activebackground="#1d4ed8", activeforeground="#ffffff",
            relief="flat", cursor="hand2", padx=14, pady=8,
            command=lambda: self._start_in_app_update(download_url, latest_v, expected_sha),
        )
        self.install_btn.pack(side="left", fill="x", expand=True, padx=(0, 8))

        tk.Button(
            btn_row,
            text="🌐 Website",
            font=("Segoe UI", 9),
            bg="#1f2937", fg="#d1d5db", activebackground="#374151", activeforeground="#ffffff",
            relief="flat", cursor="hand2", padx=10, pady=8,
            command=lambda: open_website_download(download_url),
        ).pack(side="left", padx=(0, 8))

        self.later_btn = tk.Button(
            btn_row,
            text="Later",
            font=("Segoe UI", 9),
            bg="#1f2937", fg="#9ca3af", activebackground="#374151", activeforeground="#f3f4f6",
            relief="flat", cursor="hand2", padx=12, pady=8,
            command=self._on_close,
        )
        self.later_btn.pack(side="right")

    def _start_in_app_update(self, download_url: str, latest_v: str, expected_sha: str):
        if self._downloading:
            return
        if not str(download_url).lower().endswith(".exe"):
            open_website_download(download_url)
            self.dialog.destroy()
            return
        if not _SHA256_RE.match(str(expected_sha or "").strip()):
            self.progress_lbl.config(
                text="❌ Update manifest missing valid SHA-256 checksum — aborted for safety.",
                fg="#fb7185",
            )
            return

        self._downloading = True
        self.cancel_event.clear()
        self.install_btn.config(state="disabled", text="⏳ Downloading...")
        self.later_btn.config(text="Cancel")
        self.progress_lbl.config(text="Connecting to release server...", fg="#38bdf8")

        safe_ver = re.sub(r"[^0-9A-Za-z._-]", "_", str(latest_v))
        dest_path = os.path.join(tempfile.gettempdir(), f"JarvisMapsAI_Setup_v{safe_ver}.exe")

        def _on_progress(done: int, total: int):
            def _ui():
                if not self.dialog.winfo_exists():
                    return
                done_mb = done / (1024 * 1024)
                if total > 0:
                    pct = min(100, int(done * 100 / total))
                    total_mb = total / (1024 * 1024)
                    self.progress_bar["value"] = pct
                    self.progress_lbl.config(text=f"Downloading update: {done_mb:.1f} / {total_mb:.1f} MB ({pct}%)")
                else:
                    self.progress_lbl.config(text=f"Downloading update: {done_mb:.1f} MB...")
            try:
                self.dialog.after(0, _ui)
            except Exception:
                pass

        def _worker():
            ok, err = download_installer(
                download_url,
                dest_path,
                expected_sha256=expected_sha,
                progress_callback=_on_progress,
                cancel_event=self.cancel_event,
            )

            def _done():
                self._downloading = False
                if not self.dialog.winfo_exists():
                    return
                if ok:
                    self.progress_bar["value"] = 100
                    self.progress_lbl.config(text="✅ Download complete! Launching installer...", fg="#34d399")
                    self.dialog.update_idletasks()
                    launch_silent_upgrade(dest_path, self.parent)
                    if not getattr(sys, "frozen", False):
                        messagebox.showinfo(
                            "Installer Launched",
                            f"Downloaded and started:\n{dest_path}",
                            parent=self.dialog,
                        )
                        self.dialog.destroy()
                else:
                    self.install_btn.config(state="normal", text="⬇️ Retry Download")
                    self.later_btn.config(text="Later")
                    self.progress_lbl.config(text=f"❌ {err}", fg="#fb7185")

            try:
                self.dialog.after(0, _done)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()
