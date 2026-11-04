"""桌面视图发现、窗口链与公开虚拟桌面查询。"""

import ctypes as ct
from dataclasses import dataclass
from enum import Enum, auto

import comtypes

from core.desktop.shell.com_interfaces import CLSID_VirtualDesktopManager, IVirtualDesktopManager
from core.utils.win32.bindings.dwmapi import dwmapi
from core.utils.win32.bindings.user32 import GetClassName, user32
from core.utils.win32.structs import WNDENUMPROC


@dataclass(frozen=True)
class DesktopView:
    owner: int
    view: int


class DesktopScope(Enum):
    CURRENT = auto()
    OTHER = auto()
    UNKNOWN = auto()


def is_desktop_class(hwnd: int) -> bool:
    return GetClassName(hwnd) in {"Progman", "WorkerW"}


def find_desktop_view() -> DesktopView | None:
    progman = user32.FindWindowW("Progman", None)
    if progman:
        view = user32.FindWindowExW(progman, 0, "SHELLDLL_DefView", None)
        if view:
            return DesktopView(progman, view)
    found = []

    @WNDENUMPROC
    def visit(hwnd, _context):
        if GetClassName(hwnd) == "WorkerW":
            view = user32.FindWindowExW(hwnd, 0, "SHELLDLL_DefView", None)
            if view:
                found.append(DesktopView(hwnd, view))
                return False
        return True

    user32.EnumWindows(visit, 0)
    return found[0] if found else None


def z_order() -> tuple[int, ...]:
    result = []

    @WNDENUMPROC
    def visit(hwnd, _context):
        result.append(hwnd)
        return True

    if not user32.EnumWindows(visit, 0):
        raise ct.WinError(ct.get_last_error())
    return tuple(result)


def virtual_desktop_manager() -> tuple[object | None, str]:
    try:
        return comtypes.CoCreateInstance(CLSID_VirtualDesktopManager, interface=IVirtualDesktopManager, clsctx=1), ""
    except (comtypes.COMError, OSError) as error:
        code = error.hresult if isinstance(error, comtypes.COMError) else error.winerror
        if code is None:
            raise
        return None, f"IVirtualDesktopManager 创建失败：{code & 0xFFFFFFFF:#x}"


def scope_of(hwnd: int) -> tuple[DesktopScope, str]:
    manager, reason = virtual_desktop_manager()
    if manager is None:
        return DesktopScope.UNKNOWN, reason
    try:
        current = bool(manager.IsWindowOnCurrentVirtualDesktop(hwnd))
    except (comtypes.COMError, OSError) as error:
        code = error.hresult if isinstance(error, comtypes.COMError) else error.winerror
        if code is None:
            raise
        return DesktopScope.UNKNOWN, f"虚拟桌面查询失败：{code & 0xFFFFFFFF:#x}"
    cloaked = ct.c_ulong()
    code = dwmapi.DwmGetWindowAttribute(hwnd, 14, ct.byref(cloaked), ct.sizeof(cloaked))
    if code:
        return DesktopScope.UNKNOWN, f"DWM 查询失败：{code & 0xFFFFFFFF:#x}"
    return (DesktopScope.CURRENT, "") if current and not cloaked.value else (DesktopScope.OTHER, "其他桌面或隐藏")
