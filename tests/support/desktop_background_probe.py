"""读取 Explorer 原生桌面空白区域的壁纸像素并比较前后结果。"""

import ctypes as ct
import json
import sys
from pathlib import Path

import win32api
import win32gui
from explorer_desktop import ExplorerDesktop


def sample_background():
    ct.windll.user32.SetThreadDpiAwarenessContext.argtypes = [ct.c_void_p]
    ct.windll.user32.SetThreadDpiAwarenessContext.restype = ct.c_void_p
    ct.windll.user32.SetThreadDpiAwarenessContext(ct.c_void_p(-4))
    desktop = ExplorerDesktop()
    assert win32gui.IsWindowVisible(desktop.listing)
    positions = [win32gui.ClientToScreen(desktop.listing, position) for position in desktop.positions().values()]
    spacing = win32gui.SendMessage(desktop.listing, 0x1033)
    width, height = spacing & 0xFFFF, spacing >> 16 & 0xFFFF
    dc = win32gui.GetDC(0)
    try:
        result = []
        for monitor, _, (left, top, right, bottom) in win32api.EnumDisplayMonitors():
            points = [(left + (right - left) * column // 8, top + (bottom - top) * row // 8)
                      for row in range(1, 8) for column in range(1, 8)]
            covering = {window: {"class": win32gui.GetClassName(window), "title": win32gui.GetWindowText(window)}
                        for window in {win32gui.WindowFromPoint(point) for point in points}}
            points = [point for point in points if win32gui.WindowFromPoint(point) == desktop.listing
                      and not any(x - 8 <= point[0] <= x + width and y - 8 <= point[1] <= y + height
                                  for x, y in positions)]
            assert points, (monitor, "没有可核对的原生桌面空白区域", covering)
            result.append({"monitor": int(monitor), "primary": bool(win32api.GetMonitorInfo(monitor)["Flags"] & 1),
                           "pixels": {f"{x},{y}": win32gui.GetPixel(dc, x, y) for x, y in points}})
        return result
    finally:
        win32gui.ReleaseDC(0, dc)


def verify_background(before, after):
    assert {sample["monitor"] for sample in before} == {sample["monitor"] for sample in after}
    compared = []
    for baseline, current in zip(before, after):
        assert baseline["monitor"] == current["monitor"]
        points = baseline["pixels"].keys() & current["pixels"].keys()
        assert len(points) >= 5
        assert all(baseline["pixels"][point] == current["pixels"][point] for point in points)
        compared.append({"primary": baseline["primary"], "matching": len(points)})
    return compared


if __name__ == "__main__":
    report = sample_background()
    Path(sys.argv[1]).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
