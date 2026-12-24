"""Single collapsible GIS Studio sidebar rail with monochrome SVG icons."""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ui.theme import (
    ACCENT,
    SIDEBAR_COLLAPSED_W,
    SIDEBAR_EXPANDED_W,
    TEXT_MUTED,
    get_app_version,
    svg_icon,
)

NAV_SECTIONS: list[tuple[str, list[tuple[str, str, str]]]] = [
    (
        "DISCOVERY",
        [
            ("coordinates", "pin", "Coordinates Extractor"),
            ("boundary", "polygon", "Boundary Tracer"),
            ("amenity", "amenity", "Amenity Finder"),
            ("area_explorer", "globe", "Area Explorer"),
        ],
    ),
    (
        "AUTOMATION & QA",
        [
            ("bulk", "bolt", "Bulk Runner"),
            ("validator", "shield", "Boundary Validator"),
            ("route_distance", "route", "Route Distance"),
        ],
    ),
    (
        "DATA",
        [
            ("history", "database", "History"),
        ],
    ),
]


class SidebarWidget(QFrame):
    """Slim collapsible navigation rail (220px expanded / 60px icon-only collapsed)."""

    tab_selected = Signal(str)

    def __init__(self, initial_key: str = "boundary", parent=None):
        super().__init__(parent)
        self.setObjectName("sidebar")
        self._expanded = True
        self._active_key = initial_key
        self._buttons: dict[str, tuple[QPushButton, str, str]] = {}
        self._section_labels: list[QLabel] = []

        self.setMinimumWidth(SIDEBAR_EXPANDED_W)
        self.setMaximumWidth(SIDEBAR_EXPANDED_W)

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 12, 8, 10)
        root.setSpacing(4)

        # Compact brand header
        brand_row = QWidget(self)
        b_lay = QHBoxLayout(brand_row)
        b_lay.setContentsMargins(4, 2, 4, 8)
        b_lay.setSpacing(9)

        badge = QFrame(brand_row)
        badge.setObjectName("brandBadge")
        badge.setFixedSize(30, 30)
        bl = QHBoxLayout(badge)
        bl.setContentsMargins(0, 0, 0, 0)
        bi = QLabel("J", badge)
        bi.setAlignment(Qt.AlignCenter)
        bi.setStyleSheet("color:#FFFFFF; font-size:15px; font-weight:800; background:transparent;")
        bl.addWidget(bi)

        self._brand_text = QWidget(brand_row)
        bt = QVBoxLayout(self._brand_text)
        bt.setContentsMargins(0, 0, 0, 0)
        bt.setSpacing(1)
        t_lbl = QLabel("Jarvis Maps AI", self._brand_text)
        t_lbl.setObjectName("brandTitle")
        v_lbl = QLabel(f"v{get_app_version()} • Studio", self._brand_text)
        v_lbl.setObjectName("versionPill")
        v_lbl.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        bt.addWidget(t_lbl)
        bt.addWidget(v_lbl)

        b_lay.addWidget(badge)
        b_lay.addWidget(self._brand_text, 1)
        root.addWidget(brand_row)

        # Navigation groups
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)

        for section_name, items in NAV_SECTIONS:
            sec_lbl = QLabel(section_name, self)
            sec_lbl.setObjectName("navSectionLabel")
            self._section_labels.append(sec_lbl)
            root.addWidget(sec_lbl)

            for key, icon_name, label in items:
                btn = QPushButton(f"  {label}", self)
                btn.setObjectName("navItem")
                btn.setIcon(svg_icon(icon_name, TEXT_MUTED, 15))
                btn.setIconSize(QSize(15, 15))
                btn.setCheckable(True)
                btn.setCursor(Qt.PointingHandCursor)
                btn.setToolTip("")
                btn.clicked.connect(lambda _c=False, k=key: self.tab_selected.emit(k))
                self._group.addButton(btn)
                self._buttons[key] = (btn, icon_name, label)
                root.addWidget(btn)

        root.addStretch(1)

        # Single collapse toggle at the bottom of the rail
        self._toggle_btn = QPushButton("  Collapse", self)
        self._toggle_btn.setObjectName("sidebarToggle")
        self._toggle_btn.setIcon(svg_icon("collapse", TEXT_MUTED, 14))
        self._toggle_btn.setIconSize(QSize(14, 14))
        self._toggle_btn.setCursor(Qt.PointingHandCursor)
        self._toggle_btn.clicked.connect(self.toggle)
        root.addWidget(self._toggle_btn)

        self._anim_min = QPropertyAnimation(self, b"minimumWidth", self)
        self._anim_min.setDuration(180)
        self._anim_min.setEasingCurve(QEasingCurve.OutCubic)
        self._anim_max = QPropertyAnimation(self, b"maximumWidth", self)
        self._anim_max.setDuration(180)
        self._anim_max.setEasingCurve(QEasingCurve.OutCubic)

        self.set_active(initial_key)

    @property
    def is_expanded(self) -> bool:
        return self._expanded

    def set_active(self, key: str) -> None:
        self._active_key = key
        for k, (btn, icon_name, _label) in self._buttons.items():
            is_sel = k == key
            btn.setChecked(is_sel)
            btn.setIcon(svg_icon(icon_name, ACCENT if is_sel else TEXT_MUTED, 15))

    def toggle(self) -> None:
        self._expanded = not self._expanded
        start_w = self.width()
        target_w = SIDEBAR_EXPANDED_W if self._expanded else SIDEBAR_COLLAPSED_W

        self._brand_text.setVisible(self._expanded)
        for lbl in self._section_labels:
            lbl.setVisible(self._expanded)

        for btn, _icon_name, label in self._buttons.values():
            btn.setText(f"  {label}" if self._expanded else "")
            btn.setToolTip("" if self._expanded else label)

        self._toggle_btn.setText("  Collapse" if self._expanded else "")
        self._toggle_btn.setIcon(svg_icon("collapse" if self._expanded else "expand", TEXT_MUTED, 14))

        for anim in (self._anim_min, self._anim_max):
            anim.stop()
            anim.setStartValue(start_w)
            anim.setEndValue(target_w)
            anim.start()
