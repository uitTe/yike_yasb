"""在透明窗口上绘制抗锯齿盒子外轮廓。"""

import ctypes as ct
from ctypes.wintypes import MSG

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QWidget

from core.desktop.style import BOX_BACKGROUND, BOX_CORNER_RADIUS


def paint_backdrop(painter, rectangle):
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor(BOX_BACKGROUND))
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
            self.band.preserve_position(ct.cast(int(message), ct.POINTER(MSG)).contents)
        return False, 0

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
