"""通过 Explorer 当前桌面核对真实窗口、项目位置及鼠标操作。"""

import ctypes as ct
import time
from ctypes.wintypes import POINT, RECT

import comtypes.client
import win32api
import win32gui
import win32process
from comtypes import GUID
from win32com.shell import shell, shellcon

from core.desktop.shell.view_interfaces import IFolderView2, IServiceProvider, IShellBrowser
from core.utils.win32.bindings.ole32 import ole32
from core.utils.win32.bindings.user32 import user32
from core.utils.win32.desktop import find_desktop_view


class ExplorerDesktop:
    def __init__(self):
        self.dispatch = comtypes.client.CreateObject("Shell.Application", dynamic=True).Windows().FindWindowSW(0, 0, 8, 0, 1)
        self.browser = self.dispatch._comobj.QueryInterface(IServiceProvider).QueryService(
            ct.byref(GUID(str(shell.SID_STopLevelBrowser))), ct.byref(IShellBrowser._iid_)).QueryInterface(IShellBrowser)
        self.view = self.browser.QueryActiveShellView().QueryInterface(IFolderView2)
        self.folder = shell.SHGetDesktopFolder()
        self.desktop = find_desktop_view()
        self.listing = win32gui.FindWindowEx(self.desktop.view, 0, "SysListView32", None)
        assert self.listing

    def positions(self):
        result = {}
        for index in range(self.view.ItemCount(2)):
            pidl = self.view.Item(index)
            try:
                name = self.folder.GetDisplayNameOf(shell.AddressAsPIDL(pidl), shellcon.SHGDN_FORPARSING).casefold()
                point = self.view.GetItemPosition(pidl)
                result[name] = (point.x, point.y)
            finally:
                ole32.CoTaskMemFree(pidl)
        return result

    def snapshot(self):
        descendants = []
        win32gui.EnumChildWindows(self.desktop.view, lambda window, _: descendants.append(window), None)
        assert not any(win32gui.GetClassName(window).startswith("YASB.") for window in descendants)
        return {"listing": self.listing, "pid": win32process.GetWindowThreadProcessId(self.listing)[1],
                "visible": bool(win32gui.IsWindowVisible(self.listing)),
                "enabled": bool(win32gui.IsWindowEnabled(self.listing)),
                "style": win32gui.GetWindowLong(self.listing, -16),
                "extended": win32gui.GetWindowLong(self.listing, -20),
                "list_style": win32gui.SendMessage(self.listing, 0x1037),
                "folder_flags": self.view.GetCurrentFolderFlags(),
                "mode": tuple(self.view.GetViewModeAndIconSize()),
                "drop_target": user32.GetPropW(self.listing, "OleDropTargetInterface"),
                "positions": self.positions()}

    def place(self, name, position):
        for index in range(self.view.ItemCount(2)):
            pidl = self.view.Item(index)
            try:
                current = self.folder.GetDisplayNameOf(shell.AddressAsPIDL(pidl), shellcon.SHGDN_FORPARSING).casefold()
                if current == name:
                    self.view.SelectAndPositionItems(1, (ct.c_void_p * 1)(pidl), (POINT * 1)(POINT(*position)), 0x80)
                    return index
            finally:
                ole32.CoTaskMemFree(pidl)
        raise ValueError(f"Explorer 桌面中没有项目：{name}")

    def item_rect(self, index):
        pid = win32process.GetWindowThreadProcessId(self.listing)[1]
        process = win32api.OpenProcess(0x8 | 0x10 | 0x20, False, pid)
        address = win32process.VirtualAllocEx(process, 0, ct.sizeof(RECT), 0x1000 | 0x2000, 0x4)
        try:
            rectangle = RECT(left=1)
            win32process.WriteProcessMemory(process, address, bytes(rectangle))
            assert win32gui.SendMessage(self.listing, 0x100E, index, address)
            return RECT.from_buffer_copy(win32process.ReadProcessMemory(process, address, ct.sizeof(RECT)))
        finally:
            win32process.VirtualFreeEx(process, address, 0, 0x8000)
            process.Close()


def mouse_drag(start, end):
    cursor = win32gui.GetCursorPos()
    try:
        win32api.SetCursorPos(start)
        win32api.mouse_event(0x2, 0, 0)
        time.sleep(0.1)
        for step in range(1, 21):
            win32api.SetCursorPos((start[0] + (end[0] - start[0]) * step // 20,
                                   start[1] + (end[1] - start[1]) * step // 20))
            time.sleep(0.025)
    finally:
        win32api.mouse_event(0x4, 0, 0)
        win32api.SetCursorPos(cursor)
