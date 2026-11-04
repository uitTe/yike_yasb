"""在同一个 UI 线程安装和注销桌面事件钩子。"""

import ctypes as ct
import weakref
from ctypes.wintypes import DWORD, HANDLE, HWND, LONG, MSG

from PyQt6.QtCore import QAbstractNativeEventFilter, QObject, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtWidgets import QApplication

from core.desktop.shell.identity import checked
from core.utils.win32.bindings.user32 import user32


class _ExplorerEvents(QAbstractNativeEventFilter):
    def __init__(self, owner):
        super().__init__()
        self.owner = weakref.ref(owner)

    def nativeEventFilter(self, event_type, message):
        owner = self.owner()
        native = ct.cast(int(message), ct.POINTER(MSG)).contents
        if owner is not None and native.message == owner._taskbar_created:
            owner.explorer_restarted.emit()
            owner.band.schedule()
        return False, 0


class DesktopHook(QObject):
    foreground_changed = pyqtSignal()
    explorer_restarted = pyqtSignal()
    def __init__(self, band):
        super().__init__(QApplication.instance())
        self.band = band
        self._app = QApplication.instance()
        self._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
        checked(self._taskbar_created)
        self._delay = QTimer(self)
        self._delay.setSingleShot(True)
        self._delay.setInterval(120)
        self._delay.timeout.connect(band.tick)
        self.foreground_changed.connect(self._queue_foreground, Qt.ConnectionType.QueuedConnection)

        @ct.WINFUNCTYPE(None, HANDLE, DWORD, HWND, LONG, LONG, DWORD, DWORD)
        def callback(_hook, _event, _hwnd, _object, _child, _thread, _time):
            self.foreground_changed.emit()

        self._callback = callback
        self._hook = user32.SetWinEventHook(3, 3, None, callback, 0, 0, 0)
        checked(self._hook)
        self._native_filter = _ExplorerEvents(self)
        self._app.installNativeEventFilter(self._native_filter)

    def _queue_foreground(self):
        if self._hook is not None:
            self._delay.start()

    def stop(self) -> None:
        if QThread.currentThread() != self.thread():
            raise RuntimeError("原生钩子必须在安装线程注销。")
        self._delay.stop()
        if self._hook:
            checked(user32.UnhookWinEvent(self._hook))
            self._hook = None
            self._app.removeNativeEventFilter(self._native_filter)
            self._native_filter = None
            self.deleteLater()
