"""Reusable live Elapsed / Total Expected / ETA pill widget for PySide6 tabs."""

from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QLabel, QSizePolicy


def fmt_duration(seconds: float) -> str:
    """Format seconds as M:SS or H:MM:SS."""
    s = max(0, int(round(seconds)))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{sec:02d}"
    return f"{m}:{sec:02d}"


class EtaBadge(QLabel):
    """Compact monospace badge showing live elapsed time, estimated total, and ETA."""

    def __init__(self, parent=None):
        super().__init__("", parent)
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.setWordWrap(False)
        self.setStyleSheet(
            "QLabel { color: #22D3EE; background-color: rgba(14, 165, 233, 0.12); "
            "border: 1px solid rgba(14, 165, 233, 0.35); border-radius: 6px; "
            "padding: 3px 9px; font-family: 'Cascadia Mono','Consolas'; font-size: 10px; font-weight: 600; }"
        )
        self._running = False
        self._started_at: float | None = None
        self._done = 0
        self._total = 0
        self._phase = ""
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self.hide()

    def start(self, total: int = 0, phase: str = "") -> None:
        self._running = True
        self._started_at = time.monotonic()
        self._done = 0
        self._total = max(0, int(total or 0))
        self._phase = phase
        self.setStyleSheet(
            "QLabel { color: #22D3EE; background-color: rgba(14, 165, 233, 0.12); "
            "border: 1px solid rgba(14, 165, 233, 0.35); border-radius: 6px; "
            "padding: 3px 9px; font-family: 'Cascadia Mono','Consolas'; font-size: 10px; font-weight: 600; }"
        )
        self._timer.start()
        self._tick()
        self.show()

    def update_progress(self, done: int, total: int | None = None, phase: str | None = None) -> None:
        self._done = max(0, int(done or 0))
        if total is not None:
            self._total = max(0, int(total or 0))
        if phase is not None:
            self._phase = phase
        if not self._running:
            self.start(self._total, self._phase)
        else:
            self._tick()

    def finish(self, note: str = "") -> None:
        elapsed = (time.monotonic() - self._started_at) if self._started_at is not None else 0.0
        self._running = False
        self._timer.stop()
        self._started_at = None
        label = f"Done in {fmt_duration(elapsed)}"
        if note:
            label = f"{note} • {fmt_duration(elapsed)}"
        self.setStyleSheet(
            "QLabel { color: #34D399; background-color: rgba(16, 185, 129, 0.12); "
            "border: 1px solid rgba(16, 185, 129, 0.35); border-radius: 6px; "
            "padding: 3px 9px; font-family: 'Cascadia Mono','Consolas'; font-size: 10px; font-weight: 600; }"
        )
        self.setText(label)
        self.show()

    def clear_badge(self) -> None:
        self._running = False
        self._timer.stop()
        self._started_at = None
        self.setText("")
        self.hide()

    def _tick(self) -> None:
        if not self._running or self._started_at is None:
            return
        elapsed = time.monotonic() - self._started_at
        prefix = f"{self._phase} " if self._phase else ""
        if self._total > 0:
            if self._done > 0 and self._done < self._total and elapsed >= 1.0:
                est_total = (elapsed / self._done) * self._total
                eta = max(0.0, est_total - elapsed)
                self.setText(
                    f"{prefix}{self._done}/{self._total} • "
                    f"{fmt_duration(elapsed)} / ~{fmt_duration(est_total)} total • "
                    f"~{fmt_duration(eta)} left"
                )
            elif self._done >= self._total:
                self.setText(f"{prefix}{self._done}/{self._total} • {fmt_duration(elapsed)}")
            else:
                self.setText(
                    f"{prefix}0/{self._total} • {fmt_duration(elapsed)} • Calculating ETA…"
                )
        else:
            self.setText(f"{prefix}{fmt_duration(elapsed)} • Estimating…")
