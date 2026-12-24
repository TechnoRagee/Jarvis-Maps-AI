"""Centralized GIS Studio theme tokens, QSS loader, and monochrome SVG icon helper."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Final

# ── Exact GIS Studio Design Tokens ───────────────────────────────────────────
BG_ROOT: Final = "#0B0F17"          # Sidebar rail / deepest base
BG_SIDEBAR: Final = "#0B0F17"
BG_SURFACE: Final = "#0F1623"       # Main workspace surface
BG_CARD: Final = "#141B27"          # Floating cards / elevated panels
BG_CARD_GLASS: Final = "rgba(20, 27, 39, 0.94)"
BG_INPUT: Final = "#0E1420"
BG_HOVER: Final = "#1B2434"
BG_SELECTED: Final = "rgba(14, 165, 233, 0.18)"

BORDER: Final = "#243044"
BORDER_STRONG: Final = "#334155"
BORDER_FOCUS: Final = "#0EA5E9"

# ── Brand Accents & Semantic Status ──────────────────────────────────────────
ACCENT: Final = "#0EA5E9"           # Primary accent (actions / active nav)
ACCENT_HOVER: Final = "#0284C7"
ACCENT_HIGHLIGHT: Final = "#22D3EE"
ACCENT_CYAN: Final = "#22D3EE"
ACCENT_CYAN_LIGHT: Final = "#22D3EE"
ACCENT_INDIGO: Final = "#0EA5E9"    # Back-compat alias

POLYGON_COLOR: Final = "#EA4335"    # Google Maps red perimeter style

SUCCESS: Final = "#10B981"
WARNING: Final = "#F59E0B"
DANGER: Final = "#EF4444"
INFO: Final = "#0EA5E9"

TEXT_PRIMARY: Final = "#F1F5F9"
TEXT_SECONDARY: Final = "#CBD5E1"
TEXT_MUTED: Final = "#94A3B8"
TEXT_DIM: Final = "#64748B"

FONT_FAMILY: Final = "Segoe UI"
FONT_MONO: Final = "Cascadia Mono"

SIDEBAR_EXPANDED_W: Final = 220
SIDEBAR_COLLAPSED_W: Final = 60
HEADER_HEIGHT: Final = 54
STATUS_BAR_HEIGHT: Final = 28

AREA_TYPES: Final[list[str]] = [
    "Locality", "Suburb", "Sector", "Colony", "Nagar / Vihar",
    "Neighbourhood", "Block", "Phase", "Society", "Township",
    "Village", "Ward", "Industrial Area", "Commercial / Market",
    "Tehsil / Taluk", "Zone / Circle", "Town", "Hamlet / Basti",
    "Institutional Area", "Pincode Area",
]

QSS_PATH: Final = Path(__file__).with_name("styles.qss")

# ── Monochrome Lucide-style inline SVG paths (24x24 viewBox) ─────────────────
_SVG_PATHS: Final[dict[str, str]] = {
    "pin": '<path d="M20 10c0 6-8 12-8 12s-8-6-8-12a8 8 0 0 1 16 0Z"/><circle cx="12" cy="10" r="3"/>',
    "polygon": '<polygon points="12 2 22 8.5 22 15.5 12 22 2 15.5 2 8.5 12 2"/><path d="M12 22V15.5"/><path d="m22 8.5-10 7-10-7"/>',
    "amenity": '<path d="M3 21h18"/><path d="M5 21V7l8-4v18"/><path d="M19 21V11l-6-4"/><path d="M9 9h1"/><path d="M9 13h1"/><path d="M9 17h1"/>',
    "globe": '<circle cx="12" cy="12" r="10"/><path d="M2 12h20"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/>',
    "bolt": '<polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/>',
    "shield": '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/>',
    "route": '<circle cx="6" cy="19" r="3"/><path d="M9 19h8.5a3.5 3.5 0 0 0 0-7h-11a3.5 3.5 0 0 1 0-7H15"/><circle cx="18" cy="5" r="3"/>',
    "database": '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14a9 3 0 0 0 18 0V5"/><path d="M3 12a9 3 0 0 0 18 0"/>',
    "search": '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
    "play": '<polygon points="6 3 20 12 6 21 6 3"/>',
    "stop": '<rect x="5" y="5" width="14" height="14" rx="2"/>',
    "folder": '<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>',
    "copy": '<rect width="14" height="14" x="8" y="8" rx="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>',
    "download": '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" x2="12" y1="15" y2="3"/>',
    "send": '<line x1="22" x2="11" y1="2" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/>',
    "collapse": '<polyline points="11 17 6 12 11 7"/><polyline points="18 17 13 12 18 7"/>',
    "expand": '<polyline points="13 17 18 12 13 7"/><polyline points="6 17 11 12 6 7"/>',
    "chevron_up": '<polyline points="18 15 12 9 6 15"/>',
    "chevron_down": '<polyline points="6 9 12 15 18 9"/>',
    "filter": '<polygon points="22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3"/>',
    "layers": '<polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/>',
    "map": '<polygon points="3 6 9 3 15 6 21 3 21 18 15 21 9 18 3 21"/><line x1="9" x2="9" y1="3" y2="18"/><line x1="15" x2="15" y1="6" y2="21"/>',
    "table": '<rect width="18" height="18" x="3" y="3" rx="2"/><line x1="3" x2="21" y1="9" y2="9"/><line x1="3" x2="21" y1="15" y2="15"/><line x1="9" x2="9" y1="9" y2="21"/>',
    "refresh": '<path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M16 16h5v5"/>',
    "trash": '<polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>',
    "eye": '<path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/>',
}

_ICON_CACHE: dict[tuple[str, str, int], object] = {}


def svg_icon(name: str, color: str = TEXT_MUTED, size: int = 16):
    """Renders a crisp flat monochrome inline SVG into a cached QIcon."""
    from PySide6.QtCore import QByteArray, Qt
    from PySide6.QtGui import QIcon, QPainter, QPixmap
    from PySide6.QtSvg import QSvgRenderer

    key = (name, color, size)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached

    body = _SVG_PATHS.get(name, _SVG_PATHS["globe"])
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
        f'viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" '
        f'stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
    )
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    px = QPixmap(size * 2, size * 2)
    px.fill(Qt.transparent)
    painter = QPainter(px)
    renderer.render(painter)
    painter.end()
    px.setDevicePixelRatio(2.0)
    icon = QIcon(px)
    _ICON_CACHE[key] = icon
    return icon


def load_stylesheet() -> str:
    try:
        return QSS_PATH.read_text(encoding="utf-8")
    except OSError:
        return ""


def apply_theme(app) -> None:
    """Applies the global GIS Studio dark QSS theme and typography."""
    from PySide6.QtGui import QColor, QFont, QPalette

    app.setStyle("Fusion")
    app.setFont(QFont(FONT_FAMILY, 9))

    palette = QPalette()
    palette.setColor(QPalette.Window, QColor(BG_SURFACE))
    palette.setColor(QPalette.WindowText, QColor(TEXT_PRIMARY))
    palette.setColor(QPalette.Base, QColor(BG_INPUT))
    palette.setColor(QPalette.AlternateBase, QColor("#111927"))
    palette.setColor(QPalette.ToolTipBase, QColor(BG_CARD))
    palette.setColor(QPalette.ToolTipText, QColor(TEXT_PRIMARY))
    palette.setColor(QPalette.Text, QColor(TEXT_PRIMARY))
    palette.setColor(QPalette.Button, QColor(BG_CARD))
    palette.setColor(QPalette.ButtonText, QColor(TEXT_PRIMARY))
    palette.setColor(QPalette.Highlight, QColor(ACCENT))
    palette.setColor(QPalette.HighlightedText, QColor("#FFFFFF"))
    app.setPalette(palette)

    qss = load_stylesheet()
    if qss:
        app.setStyleSheet(qss)


def enable_windows_dark_titlebar(widget) -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        hwnd = int(widget.winId())
        value = ctypes.c_int(1)
        for attr in (20, 19):
            rc = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd), attr, ctypes.byref(value), ctypes.sizeof(value)
            )
            if rc == 0:
                break
    except Exception:
        pass


def get_app_version() -> str:
    return os.getenv("JARVIS_APP_VERSION", "").strip() or "1.2.0"
