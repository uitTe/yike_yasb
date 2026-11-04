"""对实际窗口逐个核对 Dock 定位调用及窗口分组。"""

import ctypes as ct
import json
import sys
from ctypes.wintypes import BOOL, DWORD, HWND
from pathlib import Path

import win32gui
import win32process

from core.utils.win32.bindings.user32 import user32

user32.GetWindowBand.argtypes, user32.GetWindowBand.restype = [HWND, ct.POINTER(DWORD)], BOOL
window = win32gui.CreateWindowEx(0x80, "STATIC", "YASB Dock 定位检查", 0x80000000,
                                0, 0, 1, 1, 0, 0, 0, None)
assert window
results = []
windows = []
win32gui.EnumWindows(lambda hwnd, _: windows.append(hwnd), None)
try:
    for anchor in windows:
        if anchor == window or not win32gui.IsWindowVisible(anchor) or win32gui.IsIconic(anchor):
            continue
        band = DWORD()
        band_read = user32.GetWindowBand(anchor, ct.byref(band))
        ct.set_last_error(0)
        success = user32.SetWindowPos(window, anchor, 0, 0, 0, 0, 0x13)
        error = ct.get_last_error()
        results.append({"anchor": anchor, "class": win32gui.GetClassName(anchor),
                        "pid": win32process.GetWindowThreadProcessId(anchor)[1],
                        "band": band.value if band_read else None,
                        "topmost": bool(win32gui.GetWindowLong(anchor, -20) & 8),
                        "success": bool(success), "error": error if not success else 0})
finally:
    win32gui.DestroyWindow(window)
Path(sys.argv[1]).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(results, ensure_ascii=False))
