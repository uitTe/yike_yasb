"""在透明窗口上绘制抗锯齿盒子外轮廓。"""

import ctypes as ct
from ctypes.wintypes import MSG

import win32gui
from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QWidget

from core.desktop.style import BOX_BACKGROUND, BOX_BACKGROUND_OPACITY, BOX_CORNER_RADIUS
from core.utils.win32.bindings.user32 import user32


def paint_backdrop(painter, rectangle):
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    background = QColor(BOX_BACKGROUND)
    background.setAlphaF(BOX_BACKGROUND_OPACITY)
    painter.setBrush(background)
    painter.setPen(QPen(QColor(166, 184, 212, 95), 1))
    painter.drawRoundedRect(QRectF(rectangle).adjusted(0.5, 0.5, -0.5, -0.5), BOX_CORNER_RADIUS, BOX_CORNER_RADIUS)


class BoxBackdrop(QWidget):
    def __init__(self, owner, band):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.owner, self.band = owner, band
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setProperty("cssEngineDisableShadow", True)
        self.setMouseTracking(True)
        self.band.join(int(self.winId()), bottom=True)

    def sync(self):
        self.setGeometry(self.owner.geometry())
        self.setVisible(self.owner.isVisible())

    def paintEvent(self, event):
        painter = QPainter(self)
        paint_backdrop(painter, self.rect())

    def nativeEvent(self, event_type, message):
        if hasattr(self, "band"):
            native = ct.cast(int(message), ct.POINTER(MSG)).contents
            self.band.preserve_position(native)
            result = self._forward_content(native)
            if result is not None:
                return True, result
        return False, 0

    def _forward_content(self, native):
        listing = self.owner.view._list_hwnd
        if not listing or native.message not in (*range(0x200, 0x20F), 0x7B, 0x20, 0x2A3):
            return None
        parameter = native.lParam
        if native.message in (0x20A, 0x20E, 0x7B):
            point = (ct.c_short(parameter).value, ct.c_short(parameter >> 16).value)
        elif 0x200 <= native.message <= 0x209:
            point = win32gui.ClientToScreen(int(self.winId()),
                                           (ct.c_short(parameter).value, ct.c_short(parameter >> 16).value))
        else:
            point = win32gui.GetCursorPos()
        x, y = point
        left, top, right, bottom = win32gui.GetWindowRect(self.owner.view._content_handle())
        if native.message == 0x2A3 or not left <= x < right or not top <= y < bottom:
            self.owner.view.hover_item(-1)
            return None
        target = listing
        while True:
            child = win32gui.ChildWindowFromPointEx(target, win32gui.ScreenToClient(target, point), 3)
            if not child or child == target:
                break
            target = child
        if native.message not in (0x20A, 0x20E, 0x7B, 0x20):
            x, y = win32gui.ScreenToClient(target, point)
            parameter = (x & 0xFFFF) | ((y & 0xFFFF) << 16)
        if native.message in (0x201, 0x204, 0x207):
            user32.SetForegroundWindow(int(self.owner.winId()))
            user32.SetFocus(listing)
        return user32.SendMessageW(target, native.message, target if native.message == 0x20 else native.wParam, parameter)

    def mousePressEvent(self, event):
        self.owner._mouse_event(event)

    def mouseMoveEvent(self, event):
        self.owner._mouse_event(event)
        self.setCursor(self.owner.cursor())

    def mouseReleaseEvent(self, event):
        self.owner._mouse_event(event)

    def contextMenuEvent(self, event):
        self.owner.eventFilter(self, event)

    def release(self):
        self.band.leave(int(self.winId()))
        self.close()
        self.deleteLater()
