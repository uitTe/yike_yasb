"""核对实际安装的原生桌面菜单及内容绘制。"""

import ctypes as ct
import json
import sys
import threading
import time
from ctypes.wintypes import HMENU, LPWSTR, UINT
from pathlib import Path

import comtypes.client
import psutil
import pythoncom
import win32api
import win32gui
import win32process
from desktop_background_probe import sample_background, verify_background
from desktop_native_windows import desktop_windows
from desktop_organizer_probe import verify_painted_colors
from explorer_desktop import ExplorerDesktop
from win32com.client import Dispatch

get_menu_string = ct.windll.user32.GetMenuStringW
get_menu_string.argtypes = [HMENU, UINT, LPWSTR, ct.c_int, UINT]
get_menu_string.restype = ct.c_int
installed = Path("D:/tools/YASB_yike/yasb.exe")
processes = [process for process in psutil.process_iter(["pid", "exe"])
             if process.info["exe"] and Path(process.info["exe"]) == installed
             and "--desktop-restart_supervisor" not in process.cmdline()]
assert len(processes) == 1
pid = processes[0].pid
hosts, cards, views = desktop_windows(pid)
assert hosts
assert views
result = {"pid": pid, "painted_colors": {}}
for view in views:
    listing = win32gui.FindWindowEx(view, 0, "SysListView32", None)
    details = not bool(win32gui.GetWindowLong(listing, -16) & 0x4000)
    result["painted_colors"][listing] = verify_painted_colors(listing, details, listing)


def read_wallpaper():
    desktop_shell = Dispatch("Shell.Application")
    desktop_shell.MinimizeAll()
    try:
        time.sleep(1)
        background = sample_background()
        return background
    finally:
        desktop_shell.UndoMinimizeAll()


wallpaper_before = read_wallpaper()

explorer = ExplorerDesktop()
original = explorer.snapshot()
listing = explorer.listing


def inspect_menu():
    pythoncom.CoInitialize()
    try:
        inspect_native_menu()
    finally:
        pythoncom.CoUninitialize()


def inspect_native_menu():
    interfaces = comtypes.client.GetModule("UIAutomationCore.dll")
    automation = comtypes.client.CreateObject(interfaces.CUIAutomation, interface=interfaces.IUIAutomation)
    until = time.monotonic() + 5
    while time.monotonic() < until:
        menus = []
        win32gui.EnumWindows(lambda window, _: menus.append(window)
                             if win32gui.GetClassName(window) in ("#32768", "Microsoft.UI.Content.PopupWindowSiteBridge")
                             and win32gui.IsWindowVisible(window)
                             and win32process.GetWindowThreadProcessId(window)[1] == original["pid"] else None, None)
        if menus:
            labels = []
            for window in menus:
                if win32gui.GetClassName(window) == "#32768":
                    menu = win32gui.SendMessage(window, 0x1E1, 0, 0)
                    for index in range(win32gui.GetMenuItemCount(menu)):
                        text = ct.create_unicode_buffer(512)
                        get_menu_string(menu, index, text, len(text), 0x400)
                        labels.append(text.value)
                else:
                    element = automation.ElementFromHandle(window)
                    children = element.FindAll(4, automation.CreateTrueCondition())
                    labels.extend(children.GetElement(index).CurrentName for index in range(children.Length))
            if not any("个性化" in label for label in labels):
                time.sleep(0.05)
                continue
            result["desktop_menu"] = labels
            result["menu_process"] = psutil.Process(original["pid"]).name()
            win32api.keybd_event(0x1B, 0, 0, 0)
            win32api.keybd_event(0x1B, 0, 0x2, 0)
            return
        time.sleep(0.02)


inspector = threading.Thread(target=inspect_menu)
desktop_shell = Dispatch("Shell.Application")
desktop_shell.MinimizeAll()
cursor = win32gui.GetCursorPos()
try:
    time.sleep(1)
    pixels = next(sample for sample in sample_background() if sample["primary"])["pixels"]
    point = tuple(map(int, next(iter(pixels)).split(",")))
    assert win32gui.WindowFromPoint(point) == listing
    inspector.start()
    win32api.SetCursorPos(point)
    win32api.mouse_event(0x8, 0, 0)
    win32api.mouse_event(0x10, 0, 0)
    inspector.join(6)
finally:
    win32api.keybd_event(0x1B, 0, 0, 0)
    win32api.keybd_event(0x1B, 0, 0x2, 0)
    win32api.SetCursorPos(cursor)
    desktop_shell.UndoMinimizeAll()
assert not inspector.is_alive()
labels = result["desktop_menu"]
assert all(any(required in label for label in labels)
           for required in ("查看", "排序", "刷新", "新建", "显示设置", "个性化")), labels
assert all("新建盒子" not in label and "整理桌面" not in label for label in labels)
assert explorer.snapshot() == original
time.sleep(0.2)
result["wallpaper_matches"] = verify_background(wallpaper_before, read_wallpaper())
Path(sys.argv[1]).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(result, ensure_ascii=False))
