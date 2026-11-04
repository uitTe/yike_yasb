"""在实际安装中核对移动、八方向缩放及释放的窗口连续性。"""

import ctypes as ct
import json
import sys
import time
from pathlib import Path

import pythoncom
import win32api
import win32gui
import win32process
from desktop_native_windows import desktop_windows
from desktop_window_events import WindowEvents

ct.windll.user32.SetThreadDpiAwarenessContext.argtypes = [ct.c_void_p]
ct.windll.user32.SetThreadDpiAwarenessContext(ct.c_void_p(-4))
hosts, cards, views = desktop_windows()
assert hosts and cards and len(cards) == len(views)
pid = win32process.GetWindowThreadProcessId(cards[0])[1]
layout = Path("D:/AI_GUI/YASB/desktop/boxes.json")
before = layout.read_bytes()
contents = [win32gui.GetParent(view) for view in views]
listings = [win32gui.FindWindowEx(view, 0, "SysListView32", None) for view in views]
monitor = WindowEvents([*cards, *views, *contents, *listings], pid=pid)


def pump(seconds=0.1):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        pythoncom.PumpWaitingMessages()
        time.sleep(0.01)


def point(x, y):
    return (x & 0xFFFF) | (y & 0xFFFF) << 16


def wait_for_rectangle(card, rectangle):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if win32gui.GetWindowRect(card) == rectangle:
            return
        pump(0.02)
    raise AssertionError((card, rectangle, win32gui.GetWindowRect(card)))


def gesture(card, x, y, dx, dy, expected):
    origin = win32gui.GetWindowRect(card)
    win32gui.PostMessage(card, 0x201, 1, point(x, y))
    pump(0.05)
    try:
        win32gui.PostMessage(card, 0x200, 1, point(x + dx, y + dy))
        deadline = time.monotonic() + 3
        while win32gui.GetWindowRect(card) == origin and time.monotonic() < deadline:
            pump(0.02)
        assert win32gui.GetWindowRect(card) != origin, (card, "拖动尚未发生")
    finally:
        current = win32gui.GetWindowRect(card)
        win32gui.PostMessage(card, 0x202, 0,
                             point(origin[0] + x + dx - current[0], origin[1] + y + dy - current[1]))
        pump(0.1)
    wait_for_rectangle(card, expected)


gestures = 0
try:
    for card in cards:
        left, top, right, bottom = win32gui.GetWindowRect(card)
        width, height = right - left, bottom - top
        content = next(win32gui.GetParent(view) for view in views
                       if win32gui.GetParent(win32gui.GetParent(view)) == card)
        children = []
        win32gui.EnumChildWindows(card, lambda child, _: children.append(child)
                                 if win32gui.GetParent(child) == card and child != content else None, None)
        header = next(child for child in children if win32gui.IsWindowVisible(child)
                      and win32gui.GetWindowRect(child)[3] <= win32gui.GetWindowRect(content)[1])
        title_x, title_y = win32gui.ScreenToClient(card, win32gui.ClientToScreen(header, (16, 10)))
        area = win32api.GetMonitorInfo(win32api.MonitorFromWindow(card))["Monitor"]
        gesture(card, title_x, title_y, area[0] - 12 - left, 0, (left, top, right, bottom))
        gestures += 1
        for edges in ((0,), (2,), (1,), (3,), (0, 1), (2, 1), (0, 3), (2, 3)):
            origin = win32gui.GetWindowRect(card)
            expected = list(origin)
            for edge in edges:
                expected[edge] += 8 if edge < 2 else -8
            dx = 8 if 0 in edges else -8 if 2 in edges else 0
            dy = 8 if 1 in edges else -8 if 3 in edges else 0
            x = 4 if 0 in edges else width - 5 if 2 in edges else width // 2
            y = 4 if 1 in edges else height - 5 if 3 in edges else height // 2
            gesture(card, x, y, dx, dy, tuple(expected))
            current = win32gui.GetWindowRect(card)
            width, height = current[2] - current[0], current[3] - current[1]
            x = 4 if 0 in edges else width - 5 if 2 in edges else width // 2
            y = 4 if 1 in edges else height - 5 if 3 in edges else height // 2
            gesture(card, x, y, -dx, -dy, origin)
            width, height = origin[2] - origin[0], origin[3] - origin[1]
            gestures += 2
    pump()
    assert not monitor.events, monitor.events
    assert set(desktop_windows(pid)[1]) == set(cards)
    assert set(desktop_windows(pid)[2]) == set(views)
    assert layout.read_bytes() == before
    result = {"gestures": gestures, "cards": len(cards), "window_events": monitor.events,
              "shell_handles_preserved": True, "layout_preserved": True}
    Path(sys.argv[1]).write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result))
finally:
    monitor.close()
