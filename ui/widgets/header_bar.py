"""Compact GIS Studio top header bar with inline KPIs, global Headless toggle, and worker badge."""

from __future__ import annotations

import re
import time

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QCheckBox, QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ui.theme import HEADER_HEIGHT
from ui.widgets.spinner import SpinnerWidget

_PROGRESS_RE = re.compile(r"\b(\d+)\s*/\s*(\d+)\b")


def _fmt_duration(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{sec:02d}"
    return f"{m}:{sec:02d}"


class HeaderBar(QFrame):
    """Unified header: title/subtitle on left; KPI pills, global Headless toggle & status on right."""

    headless_changed = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("headerBar")
        self.setFixedHeight(HEADER_HEIGHT)
        self._busy = False
        self._busy_text = ""
        self._busy_started_at: float | None = None
        self._last_elapsed: float | None = None
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(1000)
        self._tick_timer.timeout.connect(self._refresh_busy_label)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 6, 16, 6)
        layout.setSpacing(12)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(0)
        self._title = QLabel("Boundary Tracer", self)
        self._title.setObjectName("headerTitle")
        self._subtitle = QLabel("Trace official Google Maps polygon boundaries on an interactive map", self)
        self._subtitle.setObjectName("headerSubtitle")
        text_col.addWidget(self._title)
        text_col.addWidget(self._subtitle)
        layout.addLayout(text_col, 1)

        # Inline dynamic KPI pills container
        self._kpi_wrap = QWidget(self)
        self._kpi_lay = QHBoxLayout(self._kpi_wrap)
        self._kpi_lay.setContentsMargins(0, 0, 0, 0)
        self._kpi_lay.setSpacing(6)
        layout.addWidget(self._kpi_wrap)

        # Divider
        div = QFrame(self)
        div.setFrameShape(QFrame.VLine)
        div.setStyleSheet("color: #243044; background-color: #243044; max-width: 1px;")
        layout.addWidget(div)

        # Single global Headless toggle synced across all browser-backed modules
        self._headless_cb = QCheckBox("Headless", self)
        self._headless_cb.setChecked(True)
        self._headless_cb.setToolTip("Global headless browser toggle for all scraper modules")
        self._headless_cb.setCursor(Qt.PointingHandCursor)
        self._headless_cb.toggled.connect(self.headless_changed.emit)
        layout.addWidget(self._headless_cb)

        # Active worker badge
        self._busy_box = QFrame(self)
        self._busy_box.setStyleSheet(
            "QFrame { background-color: #141B27; border: 1px solid #243044; border-radius: 11px; }"
        )
        busy_lay = QHBoxLayout(self._busy_box)
        busy_lay.setContentsMargins(9, 3, 10, 3)
        busy_lay.setSpacing(6)
        self._spinner = SpinnerWidget(12, self._busy_box)
        self._spinner.hide()
        self._busy_dot = QLabel("●", self._busy_box)
        self._busy_dot.setStyleSheet("color: #10B981; font-size: 9px; border: none; background: transparent;")
        self._busy_label = QLabel("Idle", self._busy_box)
        self._busy_label.setStyleSheet("color: #94A3B8; font-size: 10px; font-weight: 600; border: none; background: transparent;")
        busy_lay.addWidget(self._busy_dot)
        busy_lay.addWidget(self._spinner)
        busy_lay.addWidget(self._busy_label)
        layout.addWidget(self._busy_box)

    def is_headless(self) -> bool:
        return self._headless_cb.isChecked()

    def set_page(self, title: str, subtitle: str) -> None:
        self._title.setText(title)
        self._subtitle.setText(subtitle)

    def set_kpis(self, items: list[tuple[str, str, str]]) -> None:
        """Replaces inline KPI pills with list of (label, value, color)."""
        while self._kpi_lay.count():
            child = self._kpi_lay.takeAt(0)
            w = child.widget()
            if w is not None:
                w.deleteLater()
        for label, value, color in items:
            pill = QFrame(self._kpi_wrap)
            pill.setStyleSheet(
                "QFrame { background-color: #141B27; border: 1px solid #243044; border-radius: 7px; }"
            )
            pl = QHBoxLayout(pill)
            pl.setContentsMargins(8, 3, 8, 3)
            pl.setSpacing(5)
            l1 = QLabel(label.upper(), pill)
            l1.setStyleSheet("color: #64748B; font-size: 9px; font-weight: 700; border: none; background: transparent;")
            l2 = QLabel(str(value), pill)
            l2.setStyleSheet(
                f"color: {color}; font-family: 'Cascadia Mono','Consolas'; "
                "font-size: 11px; font-weight: 700; border: none; background: transparent;"
            )
            pl.addWidget(l1)
            pl.addWidget(l2)
            self._kpi_lay.addWidget(pill)

    def _refresh_busy_label(self) -> None:
        if not self._busy:
            return
        base = self._busy_text or "Working..."
        elapsed = (time.monotonic() - self._busy_started_at) if self._busy_started_at is not None else 0.0
        parts = [base.rstrip("."), _fmt_duration(elapsed)]
        # Compute total expected time + ETA automatically from any "done/total" token
        if "left" not in base.lower() and "eta" not in base.lower() and not ("(" in base and ("s)" in base or "m)" in base or "h)" in base)):
            m = _PROGRESS_RE.search(base)
            if m:
                done, total = int(m.group(1)), int(m.group(2))
                if 0 < done < total and elapsed >= 1.0:
                    est_total = (elapsed / done) * total
                    eta = max(0.0, est_total - elapsed)
                    parts = [
                        base.rstrip("."),
                        f"{_fmt_duration(elapsed)} / ~{_fmt_duration(est_total)} total",
                        f"~{_fmt_duration(eta)} left",
                    ]
                elif done == 0 and total > 0:
                    parts = [base.rstrip("."), _fmt_duration(elapsed), "Calculating ETA…"]
        self._busy_label.setText(" • ".join(parts))

    def set_busy(self, busy: bool, text: str = "Working...") -> None:
        if busy:
            if not self._busy:
                self._busy_started_at = time.monotonic()
                self._tick_timer.start()
            self._busy = True
            self._busy_text = text or "Working..."
            self._busy_dot.hide()
            self._spinner.start()
            self._refresh_busy_label()
            self._busy_label.setStyleSheet("color: #22D3EE; font-size: 10px; font-weight: 600; border: none; background: transparent;")
            self._busy_box.setStyleSheet(
                "QFrame { background-color: rgba(14, 165, 233, 0.14); border: 1px solid #0EA5E9; border-radius: 11px; }"
            )
            self._busy_box.setToolTip("Live elapsed time and estimated time remaining")
        else:
            if self._busy and self._busy_started_at is not None:
                self._last_elapsed = time.monotonic() - self._busy_started_at
            self._busy = False
            self._busy_text = ""
            self._busy_started_at = None
            self._tick_timer.stop()
            self._spinner.stop()
            self._busy_dot.show()
            self._busy_label.setText("Idle")
            self._busy_label.setStyleSheet("color: #94A3B8; font-size: 10px; font-weight: 600; border: none; background: transparent;")
            self._busy_box.setStyleSheet(
                "QFrame { background-color: #141B27; border: 1px solid #243044; border-radius: 11px; }"
            )
            if self._last_elapsed is not None:
                self._busy_box.setToolTip(f"Last task finished in {_fmt_duration(self._last_elapsed)}")
