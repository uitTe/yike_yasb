"""使用真实桌面项目核对名称列、文件详情列及内容刷新。"""

import faulthandler
import json
import sys
import time
from pathlib import Path

import win32api
import win32con
import win32gui
from desktop_icon_grid import icon_spacing, verify_icon_names, verify_scrollbars_hidden
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget
from win32com.client import Dispatch
from win32com.shell import shellcon

from core.desktop.models import BoxCategory, BoxViewMode
from core.desktop.shell.view import TILE_HEIGHT, TILE_WIDTH, DesktopShellView
from core.desktop.tidy.index import read_desktop_items
from core.desktop.tidy.rules import category_for


def verify(view, items, details):
    QTest.qWait(200)
    deadline = time.monotonic() + 10
    while view._folder_view.ItemCount(2) != len(items):
        assert time.monotonic() < deadline, (len(items), view._folder_view.ItemCount(2))
        QTest.qWait(20)
        view._raise_failure()
    view._raise_failure()
    win32gui.RedrawWindow(view._view_hwnd, None, None, 0x1 | 0x80 | 0x100)
    assert view.details == details
    header = win32gui.SendMessage(view._list_hwnd, 0x101F)
    assert win32gui.SendMessage(header, 0x1200) == (3 if details else 1)
    assert bool(win32gui.IsWindowVisible(header)) == details, (len(items), details)


def verify_tiles(view, items):
    assert view._folder_view.ItemCount(2) == len(items)
    verify_icon_names(view._list_hwnd, reveal=True)
    QTest.qWait(30)
    verify_scrollbars_hidden(view._list_hwnd)
    width, height = icon_spacing(view._list_hwnd)
    assert round(64 * view.devicePixelRatioF()) <= width <= round(TILE_WIDTH * view.devicePixelRatioF())
    assert height == round(TILE_HEIGHT * view.devicePixelRatioF())


faulthandler.enable()
app = QApplication([])
items = read_desktop_items()
folders = tuple(item for item in items if category_for(item) == BoxCategory.FOLDERS)
apps = tuple(item for item in items if category_for(item) == BoxCategory.APPS)
files = tuple(item for item in items if category_for(item) == BoxCategory.DOCUMENTS)
virtual = tuple(item for item in items if not item.attributes & shellcon.SFGAO_FILESYSTEM)
assert folders and apps and files and virtual
desktop_shell = Dispatch("Shell.Application")
desktop_shell.MinimizeAll()
QTest.qWait(300)
host = QWidget()
layout = QVBoxLayout(host)
view = DesktopShellView("columns-check", folders, host)
layout.addWidget(view)
host.resize(600, 300)
host.show()
try:
    QTest.qWait(300)
    view._raise_failure()
    verify(view, folders, True)
    window = (view._view_hwnd, view._list_hwnd)
    for group, details in ((apps, False), (virtual, False), (files, True), (folders, True), (items, True)):
        view.refresh(group)
        verify(view, group, details)
        view.set_view_mode(BoxViewMode.TILES)
        QTest.qWait(100)
        assert not view.details
        verify_tiles(view, group)
        if len(group) > 10:
            win32gui.SendMessage(view._list_hwnd, 0x115, 3, 0)
            QTest.qWait(100)
            assert win32gui.GetScrollInfo(view._list_hwnd, 1)[4] > 0, (
                win32gui.GetScrollInfo(view._list_hwnd, 1), hex(win32gui.GetWindowLong(view._list_hwnd, -16)),
                view.isVisible())
            verify_scrollbars_hidden(view._list_hwnd)
            win32gui.SendMessage(view._list_hwnd, 0x115, 6, 0)
            win32api.SetCursorPos(win32gui.ClientToScreen(view._list_hwnd, (24, 24)))
            win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, 0, 0, -120)
            QTest.qWait(200)
            assert win32gui.GetScrollInfo(view._list_hwnd, 1)[4] > 0
            win32gui.SendMessage(view._list_hwnd, 0x115, 6, 0)
            win32gui.SetForegroundWindow(int(host.winId()))
            win32gui.SetFocus(view._list_hwnd)
            win32api.keybd_event(win32con.VK_NEXT, 0, 0, 0)
            win32api.keybd_event(win32con.VK_NEXT, 0, win32con.KEYEVENTF_KEYUP, 0)
            QTest.qWait(200)
            assert win32gui.GetScrollInfo(view._list_hwnd, 1)[4] > 0
            host.resize(host.width() + 32, host.height())
            QTest.qWait(200)
            verify_tiles(view, group)
        view._view.Refresh()
        QTest.qWait(200)
        assert view._folder_view.ItemCount(2) == len(group)
        verify_tiles(view, group)
        view.set_view_mode(BoxViewMode.LIST)
        verify(view, group, details)
        assert (view._view_hwnd, view._list_hwnd) == window
    view.set_view_mode(BoxViewMode.TILES)
    view.hide()
    view.show()
    QTest.qWait(300)
    assert view._folder_view.ItemCount(2) == len(items)
    verify_tiles(view, items)
    result = {"real_items": len(items), "folders_with_details": len(folders), "apps_name_only": len(apps),
              "virtual_items_name_only": len(virtual), "files_with_details": len(files),
              "refresh_verified": True, "view_switch_verified": True, "native_windows_preserved": True,
              "icons_above_names": True, "all_tiles_name_only": True,
              "mixed_content_verified": True, "recreate_tiles_verified": True, "scroll_resize_verified": True,
              "scrollbars_hidden": True, "real_mouse_wheel_verified": True, "keyboard_page_verified": True}
finally:
    view.close()
    view.dispose()
    host.close()
    desktop_shell.UndoMinimizeAll()
Path(sys.argv[1]).write_text(json.dumps(result, indent=2), encoding="utf-8")
print(json.dumps(result))
