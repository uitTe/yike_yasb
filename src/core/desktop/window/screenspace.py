"""Qt 逻辑坐标与原生显示器像素的一对一关联。"""

from dataclasses import dataclass

import comtypes.client
import win32api
from PyQt6.QtCore import QPoint, QRect
from PyQt6.QtGui import QScreen
from PyQt6.QtWidgets import QApplication

from core.desktop.models import MonitorEvidence
from core.utils.win32.bindings.display import active_paths


@dataclass(frozen=True)
class MonitorRects:
    screen: QScreen
    native: QRect
    handle: int
    evidence: MonitorEvidence


def _text(values) -> str:
    return "".join(chr(value) for value in values if value)


def native_evidence() -> dict[str, MonitorEvidence]:
    service = comtypes.client.CoGetObject(r"winmgmts:{impersonationLevel=impersonate}!\\.\root\wmi", dynamic=True)
    serials = {}
    for item in service.ExecQuery("SELECT * FROM WmiMonitorID"):
        properties = item.Properties_
        key = str(properties.Item("InstanceName").Value).rsplit("_", 1)[0].casefold()
        serials[key] = (_text(properties.Item("ManufacturerName").Value),
                        _text(properties.Item("SerialNumberID").Value) or None)
    result = {}
    for name, path, model, _manufacturer, product in active_paths():
        key = path.removeprefix("\\\\?\\").split("#{", 1)[0].replace("#", "\\").casefold()
        manufacturer, serial = serials.get(key, ("", None))
        if name in result:
            raise RuntimeError(f"显示路径没有唯一的物理设备：{name}")
        result[name] = MonitorEvidence(name, path, manufacturer, product, serial, model)
    return result


class ScreenSpace:
    def __init__(self):
        evidence = native_evidence()
        native = [(int(handle), win32api.GetMonitorInfo(handle)) for handle, _, _ in win32api.EnumDisplayMonitors()]
        self.monitors: tuple[MonitorRects, ...] = self._associate(QApplication.screens(), native, evidence)

    @staticmethod
    def _associate(screens, native, evidence) -> tuple[MonitorRects, ...]:
        result, used = [], set()
        for screen in screens:
            geometry, ratio = screen.geometry(), screen.devicePixelRatio()
            hits = [(handle, info) for handle, info in native
                    if info["Monitor"][:2] == (geometry.x(), geometry.y())
                    and abs(info["Monitor"][2] - info["Monitor"][0] - round(geometry.width() * ratio)) <= 1
                    and abs(info["Monitor"][3] - info["Monitor"][1] - round(geometry.height() * ratio)) <= 1]
            if len(hits) != 1 or hits[0][0] in used:
                raise RuntimeError(f"Qt 屏幕与原生设备关联不唯一：{screen.name()}")
            handle, info = hits[0]
            if info["Device"] not in evidence:
                raise RuntimeError(f"活动路径缺少显示器证据：{info['Device']}")
            left, top, right, bottom = info["Monitor"]
            result.append(MonitorRects(screen, QRect(left, top, right - left, bottom - top), handle,
                                       evidence[info["Device"]]))
            used.add(handle)
        return tuple(result)

    def for_screen(self, screen: QScreen) -> MonitorRects:
        return next(item for item in self.monitors if item.screen is screen)

    def logical_to_physical(self, point: QPoint) -> QPoint | None:
        screen = QApplication.screenAt(point)
        if screen is None:
            return None
        item = self.for_screen(screen)
        local = point - screen.geometry().topLeft()
        ratio = screen.devicePixelRatio()
        return item.native.topLeft() + QPoint(round(local.x() * ratio), round(local.y() * ratio))

    def physical_to_logical(self, point: QPoint) -> QPoint | None:
        hits = [item for item in self.monitors if item.native.contains(point)]
        if not hits:
            return None
        if len(hits) != 1:
            raise RuntimeError("物理坐标对应多个显示器。")
        item = hits[0]
        local, ratio = point - item.native.topLeft(), item.screen.devicePixelRatio()
        geometry = item.screen.geometry()
        result = geometry.topLeft() + QPoint(round(local.x() / ratio), round(local.y() / ratio))
        return QPoint(max(geometry.left(), min(result.x(), geometry.right())),
                      max(geometry.top(), min(result.y(), geometry.bottom())))
