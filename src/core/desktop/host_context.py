"""状态栏和桌面组件共用的逻辑坐标上下文。"""

from dataclasses import dataclass, field
from typing import Literal

from PyQt6.QtCore import QPoint, QRect, QThread
from PyQt6.QtGui import QScreen
from PyQt6.QtWidgets import QWidget


@dataclass(frozen=True)
class PopupAnchor:
    point: QPoint
    direction: Literal["down", "up"]
    bounds: QRect


@dataclass
class HostContext:
    host_id: str
    host_kind: Literal["bar", "desktop"]
    instance_id: str
    screen: QScreen
    monitor_hwnd: int
    services: object
    host_rect: QRect = field(default_factory=QRect)
    work_area: QRect = field(default_factory=QRect)
    anchor_rect: QRect = field(default_factory=QRect)
    _visible: bool = True
    owner: QWidget | None = None

    def update_anchor(self, owner: QWidget) -> None:
        if QThread.currentThread() != owner.thread():
            raise RuntimeError("组件锚点只能在 UI 线程更新。")
        screen = owner.window().screen()
        if screen is None:
            raise RuntimeError("弹窗锚点缺少所属屏幕。")
        self.owner = owner
        self.screen = screen
        self.host_rect = QRect(owner.window().mapToGlobal(QPoint()), owner.window().size())
        self.work_area = screen.availableGeometry()
        self.anchor_rect = QRect(owner.mapToGlobal(QPoint()), owner.size())

    def popup_anchor(self) -> PopupAnchor:
        if self.owner is None:
            raise RuntimeError("组件还没有可用的定位对象。")
        self.update_anchor(self.owner)
        below = self.anchor_rect.center().y() < self.work_area.center().y()
        return PopupAnchor(QPoint(self.anchor_rect.center().x(),
                                  self.anchor_rect.bottom() if below else self.anchor_rect.top()),
                           "down" if below else "up", QRect(self.work_area))
