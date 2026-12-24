"""Side-by-side PySide6 Studio launcher for Jarvis Maps AI (Milestones 0 & 1).

Run alongside the existing Tkinter app without modifying frontend.py or jarvis_maps.db:
    python app_qt.py
"""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from ui.dialogs.startup_lock_dialog import StartupLockDialog
from ui.main_window import MainWindow
from ui.theme import apply_theme


def main() -> int:
    # Crisp HiDPI scaling on Windows 10/11
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)

    app = QApplication(sys.argv)
    app.setApplicationName("Jarvis Maps AI")
    app.setOrganizationName("JarvisMapsAI")

    icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "app_icon.ico")
    if os.path.isfile(icon_path):
        app.setWindowIcon(QIcon(icon_path))

    apply_theme(app)

    lock = StartupLockDialog()
    lock.exec()
    if not lock.authenticated:
        return 0

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
