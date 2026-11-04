"""向实际安装窗口发送连续单击，核对原生视图及布局保持。"""

import ctypes as ct
import json
import sys
import time
from pathlib import Path

import win32gui
from desktop_native_windows import desktop_windows

ct.windll.user32.SetThreadDpiAwarenessContext.argtypes = [ct.c_void_p]
ct.windll.user32.SetThreadDpiAwarenessContext.restype = ct.c_void_p
ct.windll.user32.SetThreadDpiAwarenessContext(ct.c_void_p(-4))
hosts, cards, views = desktop_windows()
assert views
headers = []
for view in views:
    content = win32gui.GetParent(view)
    card = win32gui.GetParent(content)
    candidates = []
    win32gui.EnumChildWindows(card, lambda window, _: candidates.append(window)
                             if win32gui.GetParent(window) == card and window != content else None, None)
    headers.append(next(window for window in candidates if win32gui.GetWindowRect(window)[3]
                        <= win32gui.GetWindowRect(content)[1] and win32gui.IsWindowVisible(window)))
layout = Path("D:/AI_GUI/YASB/desktop/boxes.json")
before = layout.read_bytes()
for _ in range(4):
    for header in headers:
        _, _, width, height = win32gui.GetClientRect(header)
        point = min(16, width // 2) | (height // 2) << 16
        win32gui.PostMessage(header, 0x201, 1, point)
        win32gui.PostMessage(header, 0x202, 0, point)
    time.sleep(0.1)
    assert all(win32gui.IsWindow(view) for view in views)
for host in hosts:
    win32gui.SendMessageTimeout(host, 0, 0, 0, 0x2, 1000)
assert layout.read_bytes() == before
result = {"clicks": len(headers) * 4, "shell_handles_preserved": True, "layout_preserved": True}
Path(sys.argv[1]).write_text(json.dumps(result, indent=2), encoding="utf-8")
print(json.dumps(result))
