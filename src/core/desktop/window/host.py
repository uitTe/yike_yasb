"""每屏承载文件盒子的普通原生窗口。"""

import ctypes as ct
from ctypes.wintypes import MSG

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtWidgets import QWidget

from core.desktop.shell.identity import checked
from core.desktop.window.region import apply_region
from core.utils.win32.bindings.user32 import user32


class DesktopHost(QWidget):
    def __init__(self, monitor, band, manager):
        super().__init__()
        self.monitor, self.band, self.manager = monitor, band, manager
        self.cards = []
        self._ready = False
        self.setScreen(monitor.screen)
        self.setWindowTitle(f"YASB 桌面整理 · {monitor.screen.name()}")
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setProperty("cssEngineDisableShadow", True)
        self.setGeometry(monitor.screen.geometry())
        self._native = int(self.winId())
        self._ready = True
        self._apply_native()
        self.band.join(self._native)
        self.apply_input_region()

    def _apply_native(self):
        style = user32.GetWindowLongPtrW(self._native, -20)
        ct.set_last_error(0)
        previous = user32.SetWindowLongPtrW(self._native, -20, (style | 0x80) & ~0x080C0008)
        if not previous and ct.get_last_error():
            raise ct.WinError(ct.get_last_error())
        checked(user32.SetWindowPos(self._native, -2, 0, 0, 0, 0, 0x1 | 0x2 | 0x10 | 0x20))

    def apply_input_region(self):
        apply_region(self._native, [(card.geometry().adjusted(2, 2, -2, -2), card.corner_radius - 2)
                                   for card in self.cards if not card.isHidden()],
                     self.devicePixelRatioF())

    def event(self, event):
        result = super().event(event)
        if getattr(self, "_ready", False):
            if event.type() == QEvent.Type.WinIdChange:
                previous, self._native = self._native, int(self.winId())
                self._apply_native()
                self.band.replace(previous, self._native)
            if event.type() in (QEvent.Type.WinIdChange, QEvent.Type.DevicePixelRatioChange):
                self.apply_input_region()
        return result

    def nativeEvent(self, event_type, message):
        native = ct.cast(int(message), ct.POINTER(MSG)).contents
        if native.message == 0x46:
            self.band.preserve_position(native)
            self.band.schedule()
        return False, 0

    def closeEvent(self, event):
        if self._ready:
            from core.utils.controller import exit_application

            event.ignore()
            exit_application("桌面整理窗口请求退出。")
            return
        super().closeEvent(event)

    def shutdown(self):
        self._ready = False
        self.band.leave(self._native)
        self.hide()
        self.close()
        self.destroy()
        self.deleteLater()
