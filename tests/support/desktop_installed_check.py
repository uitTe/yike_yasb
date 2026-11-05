"""核对安装进程、原生视图按键和周期刷新期间的持续运行。"""

import ctypes as ct
import json
import sys
import time
from ctypes.wintypes import BOOL, HANDLE, HWND
from pathlib import Path

import psutil
import win32gui
import win32process
from desktop_icon_grid import icon_spacing, verify_icon_names, verify_scrollbars_hidden
from desktop_native_windows import desktop_windows

from core.desktop.shell.view import TILE_HEIGHT, TILE_WIDTH
from core.desktop.style import BOX_BACKGROUND, BOX_FOREGROUND
from core.utils.win32.bindings.gdi32 import gdi32
from core.utils.win32.bindings.user32 import user32

user32.GetWindowRgn.argtypes, user32.GetWindowRgn.restype = [HWND, HANDLE], ct.c_int
gdi32.PtInRegion.argtypes, gdi32.PtInRegion.restype = [HANDLE, ct.c_int, ct.c_int], BOOL


def verify_appearance(view):
    listing = win32gui.FindWindowEx(view, 0, "SysListView32", None)
    assert listing
    for message, value in ((0x1000, BOX_BACKGROUND), (0x1025, BOX_BACKGROUND), (0x1023, BOX_FOREGROUND)):
        red, green, blue = bytes.fromhex(value[1:])
        assert win32gui.SendMessage(listing, message, 0, 0) == red | green << 8 | blue << 16
    header = win32gui.FindWindowEx(listing, 0, "SysHeader32", None)
    tiles = win32gui.SendMessage(listing, 0x108F) == 0
    details = not tiles and not bool(win32gui.GetWindowLong(listing, -16) & 0x4000)
    assert bool(header and win32gui.IsWindowVisible(header)) == details
    if tiles:
        dpi = ct.windll.user32.GetDpiForWindow(listing) / 96
        width, height = icon_spacing(listing)
        assert round(64 * dpi) <= width <= round(TILE_WIDTH * dpi)
        assert height == round(TILE_HEIGHT * dpi)
        verify_icon_names(listing)
    else:
        assert win32gui.SendMessage(header, 0x1200, 0, 0) == (3 if details else 1)
    verify_scrollbars_hidden(listing)
    card = win32gui.GetParent(win32gui.GetParent(view))
    width = win32gui.GetClientRect(card)[2]
    region = gdi32.CreateRectRgn(0, 0, 0, 0)
    assert region
    try:
        for window, left, top in ((card, 0, 0),):
            assert user32.GetWindowRgn(window, region) > 0
            assert not gdi32.PtInRegion(region, left, top)
            assert gdi32.PtInRegion(region, left + width // 2, top + 4)
    finally:
        assert gdi32.DeleteObject(region)


def windows_for(pid):
    result = []

    def visit(window, _data):
        if win32process.GetWindowThreadProcessId(window)[1] == pid:
            if win32gui.GetWindowText(window).startswith("YASB 桌面整理"):
                result.append(window)

    win32gui.EnumWindows(visit, None)
    return result


installation = Path("D:/tools/YASB_yike/yasb.exe")
processes = [process for process in psutil.process_iter(["pid", "exe"])
             if process.info["exe"] and Path(process.info["exe"]) == installation
             and "--desktop-restart_supervisor" not in process.cmdline()]
assert len(processes) == 1
process = processes[0]
hosts, cards, views = desktop_windows(process.pid)
assert len(hosts) == 2
assert views
for view in views:
    verify_appearance(view)
    for key in (0x27, 0x25, 0x09, 0x1B):
        win32gui.PostMessage(view, 0x100, key, 0)
        win32gui.PostMessage(view, 0x101, key, 0)
        time.sleep(0.1)
for _ in range(65):
    assert process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    assert set(windows_for(process.pid)) == set(hosts)
    assert all(win32gui.IsWindow(view) for view in views)
    for view in views:
        verify_appearance(view)
    assert set(desktop_windows(process.pid)[1]) == set(cards)
    for host in hosts + cards:
        win32gui.SendMessageTimeout(host, 0, 0, 0, 0x2, 1000)
    time.sleep(1)
result = {"pid": process.pid, "installation": str(installation), "hosts": len(hosts),
          "shell_views": len(views), "native_keyboard": True, "stable_seconds": 65,
          "responsive_window_checks": 65 * (len(hosts) + len(cards)),
          "dark_content": True, "file_columns_visible": True, "program_columns_hidden": True,
          "rounded_corners": True}
Path(sys.argv[1]).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(result, ensure_ascii=False))
