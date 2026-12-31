"""Native desktop shell: a Qt window that hosts the HTML/JS user interface."""

from __future__ import annotations

import ctypes
import secrets
import sys
import threading
from pathlib import Path

from PySide6.QtCore import Q_ARG, QMetaObject, QObject, QPoint, QRectF, Qt, QUrl, Slot
from PySide6.QtGui import (
    QColor,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QApplication, QFileDialog, QMainWindow, QMessageBox
from PySide6.QtWebEngineWidgets import QWebEngineView

from . import capture
from .api import create_app, start_server
from .config import Config
from .hotkey import HotkeyListener
from .logbus import LogBus
from .manager import DownloadManager


def _set_dark_title_bar(widget) -> None:
    try:
        hwnd = int(widget.winId())
        enabled = ctypes.c_int(1)
        for attribute in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (new/old)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attribute, ctypes.byref(enabled), ctypes.sizeof(enabled)
            )
    except Exception:
        pass


def _make_icon() -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor("#1d4ed8"))
    painter.drawRoundedRect(QRectF(2, 2, 60, 60), 16, 16)

    pen = QPen(QColor("#ffffff"), 6)
    pen.setCapStyle(Qt.RoundCap)
    painter.setPen(pen)
    painter.drawLine(QPoint(32, 14), QPoint(32, 38))
    arrow = QPainterPath()
    arrow.moveTo(21, 29)
    arrow.lineTo(32, 41)
    arrow.lineTo(43, 29)
    painter.setBrush(Qt.NoBrush)
    painter.drawPath(arrow)
    painter.drawLine(QPoint(19, 48), QPoint(45, 48))
    painter.end()
    return QIcon(pixmap)


class FolderPicker:
    """Bridges blocking Flask requests to Qt file/folder dialogs on the main thread."""

    def __init__(self) -> None:
        self._folder_event = threading.Event()
        self._folder_result: str | None = None
        self._file_event = threading.Event()
        self._file_result: str | None = None
        self._helper = _DialogHelper(self)

    def pick_folder(self, initial: str, timeout: float = 300.0) -> str | None:
        self._folder_event.clear()
        self._folder_result = None
        QMetaObject.invokeMethod(
            self._helper, "_show_folder", Qt.QueuedConnection, Q_ARG(str, initial)
        )
        if self._folder_event.wait(timeout):
            return self._folder_result
        return None

    def pick_file(self, initial: str, timeout: float = 300.0) -> str | None:
        self._file_event.clear()
        self._file_result = None
        QMetaObject.invokeMethod(
            self._helper, "_show_file", Qt.QueuedConnection, Q_ARG(str, initial)
        )
        if self._file_event.wait(timeout):
            return self._file_result
        return None


class _DialogHelper(QObject):
    def __init__(self, parent: FolderPicker) -> None:
        super().__init__(None)
        self._parent = parent

    @Slot(str)
    def _show_folder(self, initial: str) -> None:
        start = initial or str(Path.home())
        if not Path(start).is_dir():
            start = str(Path.home())
        picked = QFileDialog.getExistingDirectory(None, "Select download folder", start)
        self._parent._folder_result = picked or None
        self._parent._folder_event.set()

    @Slot(str)
    def _show_file(self, initial: str) -> None:
        start = initial or str(Path.home())
        if Path(start).is_file():
            start = str(Path(start).parent)
        if not Path(start).is_dir():
            start = str(Path.home())
        picked, _ = QFileDialog.getOpenFileName(
            None,
            "Select cookies.txt",
            start,
            "Cookies file (*.txt);;All files (*.*)",
        )
        self._parent._file_result = picked or None
        self._parent._file_event.set()


class MainWindow(QMainWindow):
    def __init__(
        self,
        manager: DownloadManager,
        cfg: Config,
        log: LogBus,
        url: str,
    ) -> None:
        super().__init__()
        self.manager = manager
        self.cfg = cfg
        self.log = log
        self._server = None
        self._closing = False

        self.setWindowTitle("UniversalDL")
        self.setMinimumSize(960, 660)
        self.resize(1180, 820)
        self.setWindowIcon(_make_icon())

        self.view = QWebEngineView(self)
        self.view.setContextMenuPolicy(Qt.NoContextMenu)
        settings = self.view.settings()
        settings.setAttribute(settings.WebAttribute.JavascriptEnabled, True)
        settings.setAttribute(settings.WebAttribute.LocalContentCanAccessRemoteUrls, True)
        settings.setAttribute(settings.WebAttribute.ScrollAnimatorEnabled, False)
        settings.setAttribute(settings.WebAttribute.PluginsEnabled, False)
        self.setCentralWidget(self.view)
        self.view.load(QUrl(url))

        _set_dark_title_bar(self)

        from PySide6.QtGui import QKeySequence, QShortcut

        for seq in ("F5", "Ctrl+R"):
            shortcut = QShortcut(QKeySequence(seq), self)
            shortcut.activated.connect(self.view.reload)

    def attach_server(self, server) -> None:
        self._server = server

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self._closing:
            event.accept()
            return
        snapshot = self.manager.snapshot()
        active = snapshot.get("stats", {}).get("active", 0)
        if active:
            answer = QMessageBox.question(
                self,
                "Quit UniversalDL?",
                f"{active} download(s) are still running.\n\n"
                "Cancel them and quit?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                event.ignore()
                return
        self._closing = True
        self.log.info("Closing application...")
        # Only signal cancellation here; run_app()'s finally block stops the
        # workers and the HTTP server after the window has disappeared.  Doing
        # the blocking joins/shutdown inside closeEvent froze the GUI thread.
        try:
            self.manager.cancel_all()
        except Exception as exc:
            self.log.debug(f"Manager cancel failed: {exc}")
        event.accept()
        QApplication.instance().quit()


def run_app(manager: DownloadManager, cfg: Config, log: LogBus) -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("UniversalDL")
    app.setStyle("Fusion")
    app.setWindowIcon(_make_icon())

    picker = FolderPicker()
    token = secrets.token_urlsafe(24)
    flask_app = create_app(manager, cfg, log, bridge=picker, token=token)
    server = start_server(flask_app)

    window = MainWindow(manager, cfg, log, f"{server.url}?token={token}")
    window.attach_server(server)
    window.show()

    hotkey = HotkeyListener(
        cfg, lambda: capture.capture_and_queue(manager, log), log
    )
    hotkey.start()
    flask_app.extensions["universaldl_hotkey"] = hotkey
    app.aboutToQuit.connect(hotkey.stop)

    log.info(f"UI available at {server.url}")
    try:
        return app.exec()
    finally:
        try:
            hotkey.stop()
        except Exception:
            pass
        try:
            manager.stop()
        except Exception:
            pass
        try:
            server.shutdown()
        except Exception:
            pass
