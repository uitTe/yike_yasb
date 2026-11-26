"""全部显示器宿主共用的非置顶连续窗口集合。"""

import ctypes as ct
import logging
from contextlib import contextmanager

from PyQt6.QtCore import QObject, QThread, QTimer

from core.utils.win32.bindings.user32 import GetClassName, GetForegroundWindow, InternalGetWindowText, ShowWindow
from core.utils.win32.bindings.user32 import user32 as u
from core.utils.win32.constants import SW_SHOWNOACTIVATE
from core.utils.win32.desktop import DesktopScope, find_desktop_view, scope_of, z_order
from core.utils.win32.structs import WINDOWPOS

BAND_FLAGS = 0x0002 | 0x0001 | 0x0010 | 0x0200
SWP_NOZORDER = 0x0004


class HostBand(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._members: list[int] = []
        self._desktop = 0
        self._settling = False
        self._pending = False
        self._last_reason = ""
        self.position_calls = 0
        self.last_adjustment = ()
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.tick)

    @property
    def members(self) -> tuple[int, ...]:
        return tuple(self._members)

    def join(self, hwnd: int, *, bottom=False) -> None:
        if hwnd not in self._members:
            self._members.insert(0, hwnd) if bottom else self._members.append(hwnd)
            self.seat(hwnd)
        self.schedule()

    def leave(self, hwnd: int) -> None:
        if hwnd in self._members:
            self._members.remove(hwnd)

    def replace(self, previous: int, current: int) -> None:
        if previous in self._members:
            self._members[self._members.index(previous)] = current
        else:
            self.join(current)
        self.schedule()

    def schedule(self) -> None:
        if self._settling or self._pending:
            return
        self._pending = True
        QTimer.singleShot(0, self._scheduled_tick)

    @contextmanager
    def updating_order(self):
        if self._settling:
            raise RuntimeError("桌面窗口顺序正在调整，不能重复进入。")
        self._settling = True
        try:
            yield
        finally:
            self._settling = False

    def guard_position(self, message):
        """把成员窗口的每次位置变更都约束到桌面视图上方的锚点位置。"""
        if message.message != 0x46 or self._settling or message.hWnd not in self._members:
            return
        position = ct.cast(message.lParam, ct.POINTER(WINDOWPOS)).contents
        anchor = self._anchor(message.hWnd)
        if not anchor:
            position.flags |= SWP_NOZORDER
            return
        position.hwndInsertAfter = anchor
        position.flags &= ~SWP_NOZORDER

    def _anchor(self, hwnd: int) -> int:
        """返回成员窗口在窗口链中的下方邻居。"""
        index = self._members.index(hwnd) if hwnd in self._members else len(self._members)
        if index + 1 < len(self._members):
            return self._members[index + 1]
        return self._desktop_anchor()

    def _desktop_anchor(self) -> int:
        """返回桌面视图正上方的窗口，成员链的最后一个窗口停在它下面。"""
        if not self._desktop:
            view = find_desktop_view()
            if view is None:
                return 0
            self._desktop = view.owner
        if not u.IsWindow(self._desktop):
            return 0
        anchor = u.GetWindow(self._desktop, 3)
        while anchor and anchor in self._members:
            anchor = u.GetWindow(anchor, 3)
        return anchor if anchor else 0

    def _scheduled_tick(self) -> None:
        self._pending = False
        self.tick()

    def should_adjust(self) -> tuple[bool, str]:
        if not self._members:
            return False, "没有宿主成员"
        if any(not u.IsWindow(hwnd) for hwnd in self._members):
            return False, "宿主句柄正在改变"
        for hwnd in self._members:
            scope, reason = scope_of(hwnd)
            if scope is not DesktopScope.CURRENT:
                return False, reason
        chain = z_order()
        if self._desktop not in chain or any(hwnd not in chain for hwnd in self._members):
            return False, "桌面视图或宿主不在当前窗口链中"
        lower, upper = sorted((chain.index(self._members[0]), chain.index(self._desktop)))
        for hwnd in chain[lower + 1:upper]:
            if hwnd not in self._members and u.IsWindowVisible(hwnd) and not u.IsIconic(hwnd):
                scope, reason = scope_of(hwnd)
                if scope is DesktopScope.UNKNOWN:
                    return False, reason
        return True, ""

    def state_correct(self) -> bool:
        if not self._members:
            return True
        chain = z_order()
        if self._desktop not in chain or any(hwnd not in chain or not u.IsWindow(hwnd) for hwnd in self._members):
            return False
        if any(u.GetWindowLongW(hwnd, -20) & 8 for hwnd in self._members):
            return False
        if any(u.GetWindow(lower, 3) != upper for lower, upper in zip(self._members, self._members[1:])):
            return False
        desktop, bottom = chain.index(self._desktop), chain.index(self._members[0])
        if any(chain.index(hwnd) >= desktop for hwnd in self._members):
            return False
        for hwnd in chain[bottom + 1:desktop]:
            if hwnd not in self._members and u.IsWindowVisible(hwnd) and not u.IsIconic(hwnd):
                scope, _ = scope_of(hwnd)
                if scope is not DesktopScope.OTHER:
                    return False
        return True

    def _position(self, hwnd: int, anchor: int) -> bool:
        self.position_calls += 1
        if not u.SetWindowPos(hwnd, anchor, 0, 0, 0, 0, BAND_FLAGS):
            logging.warning("宿主重排失败，Win32 错误：%s", ct.get_last_error())
            return False
        return True

    def apply(self) -> bool:
        allowed, reason = self.should_adjust()
        if not allowed:
            self._diagnose(reason)
            return False
        if self.state_correct():
            return True
        chain = z_order()
        start = min(chain.index(hwnd) for hwnd in self._members)
        end = chain.index(self._desktop)
        self.last_adjustment = tuple((hwnd, GetClassName(hwnd), InternalGetWindowText(hwnd), hwnd in self._members,
                                      bool(u.IsWindowVisible(hwnd)), u.GetWindow(hwnd, 4))
                                     for hwnd in chain[max(0, start - 1):end + 1])
        self._settling = True
        try:
            for hwnd in self._members:
                if u.GetWindowLongW(hwnd, -20) & 8 and not self._position(hwnd, -2):
                    return False
            if not u.IsWindow(self._desktop) or u.GetWindowLongW(self._desktop, -20) & 8:
                return False
            anchor = u.GetWindow(self._desktop, 3)
            while anchor in self._members:
                anchor = u.GetWindow(anchor, 3)
            if not anchor or u.GetWindowLongW(anchor, -20) & 8:
                anchor = -2
            for hwnd in reversed(self._members):
                if anchor != -2 and (not u.IsWindow(anchor) or u.GetWindowLongW(anchor, -20) & 8):
                    return False
                if not self._position(hwnd, anchor):
                    return False
                if u.GetWindowLongW(hwnd, -20) & 8:
                    if not self._position(hwnd, -2):
                        raise ct.WinError(ct.get_last_error())
                    return False
                anchor = hwnd
            return self.state_correct()
        finally:
            self._settling = False

    def seat(self, hwnd: int) -> None:
        """把新成员预先放到桌面视图上方，首次显示时不会出现在窗口链顶端。"""
        if self._settling or hwnd not in self._members:
            return
        anchor = self._anchor(hwnd)
        if not anchor:
            return
        self._position(hwnd, anchor)

    def tick(self) -> None:
        if QThread.currentThread() != self.thread():
            raise RuntimeError("窗口集合只能在 UI 线程维护。")
        if GetClassName(GetForegroundWindow()) in {"Progman", "WorkerW"}:
            for hwnd in self._members:
                if u.IsWindowVisible(hwnd) and u.IsIconic(hwnd):
                    ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        view = find_desktop_view()
        if view is None:
            self._diagnose("Explorer 桌面视图尚未可用")
            return
        self._desktop = view.owner
        allowed, reason = self.should_adjust()
        if not allowed:
            self._diagnose(reason)
        elif not self.state_correct():
            self.apply()

    def _diagnose(self, reason: str) -> None:
        if reason != self._last_reason:
            logging.info("桌面宿主层级检查：%s", reason)
            self._last_reason = reason
