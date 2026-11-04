"""核对正式安装的原生桌面拖动、跨屏、重载和位置保持。"""

import ctypes as ct
import json
import subprocess
import sys
import time
from pathlib import Path

import psutil
import win32api
import win32gui
from desktop_background_probe import sample_background, verify_background
from desktop_native_windows import desktop_windows
from explorer_desktop import ExplorerDesktop, mouse_drag
from win32com.client import Dispatch

ct.windll.user32.SetThreadDpiAwarenessContext.argtypes = [ct.c_void_p]
ct.windll.user32.SetThreadDpiAwarenessContext(ct.c_void_p(-4))
explorer = ExplorerDesktop()
before = explorer.snapshot()
assert before["visible"] and before["enabled"]
assert psutil.Process(before["pid"]).name().lower() == "explorer.exe"
installed = Path("D:/tools/YASB_yike/yasb.exe")
processes = [process for process in psutil.process_iter(["exe"])
             if process.info["exe"] and Path(process.info["exe"]) == installed
             and "--desktop-restart_supervisor" not in process.cmdline()]
assert len(processes) == 1
pid = processes[0].pid
hosts, cards, _ = desktop_windows(pid)
assert len(hosts) == 2 and cards
boxed = sum(win32gui.SendMessage(win32gui.FindWindowEx(view, 0, "SysListView32", None), 0x1004)
            for view in desktop_windows(pid)[2])
assert boxed > 0
shell = Dispatch("Shell.Application")
name = next(name for name in before["positions"] if name.endswith("新建文件夹"))
try:
    shell.MinimizeAll()
    time.sleep(0.4)
    wallpaper = sample_background()
    monitors = [(win32api.GetMonitorInfo(monitor), rectangle)
                for monitor, _, rectangle in win32api.EnumDisplayMonitors()]
    primary = next(rectangle for info, rectangle in monitors if info["Flags"] & 1)
    secondary = next(rectangle for info, rectangle in monitors if not info["Flags"] & 1)
    source = (primary[0] + (primary[2] - primary[0]) * 3 // 4,
              primary[1] + (primary[3] - primary[1]) * 3 // 4)
    target = (secondary[0] + (secondary[2] - secondary[0]) * 3 // 4,
              secondary[1] + (secondary[3] - secondary[1]) * 3 // 4)
    index = explorer.place(name, win32gui.ScreenToClient(explorer.listing, source))
    time.sleep(0.1)
    icon = explorer.item_rect(index)
    start = win32gui.ClientToScreen(explorer.listing, ((icon.left + icon.right) // 2,
                                                     (icon.top + icon.bottom) // 2))
    assert win32gui.WindowFromPoint(start) == explorer.listing
    assert win32gui.WindowFromPoint(target) == explorer.listing
    mouse_drag(start, target)
    time.sleep(0.2)
    position = explorer.positions()[name]
    point = win32gui.ClientToScreen(explorer.listing, position)
    assert secondary[0] <= point[0] < secondary[2] and secondary[1] <= point[1] < secondary[3]
    moved = explorer.snapshot()
    reload = subprocess.run(["D:/tools/YASB_yike/yasbc.exe", "reload", "--wait"],
                            capture_output=True, text=True, encoding="utf-8", timeout=55,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    assert reload.returncode == 0, (reload.stdout, reload.stderr)
    assert '"phase": "ready"' in reload.stdout
    assert explorer.snapshot() == moved
    for _ in range(32):
        time.sleep(1)
        assert explorer.snapshot() == moved
    mouse_drag((point[0] - 5, point[1] - 5), (point[0] + 140, point[1] + 150))
    time.sleep(0.2)
    assert win32gui.SendMessage(explorer.listing, 0x1032) >= 1
    explorer.place(name, before["positions"][name])
    assert explorer.snapshot() == before
    shell.MinimizeAll()
    time.sleep(0.3)
    matches = verify_background(wallpaper, sample_background())
    result = {"native_pid": before["pid"], "native_desktop_items": len(before["positions"]),
              "boxed_items_excluded": boxed, "full_desktop_total": boxed + len(before["positions"]),
              "cross_monitor_mouse_drag": True, "marquee_selection": True, "reload_ready": True,
              "position_preserved_after_reload_and_refresh": True, "native_settings_preserved": True,
              "wallpaper_matches": matches}
    Path(sys.argv[1]).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
finally:
    explorer.place(name, before["positions"][name])
    shell.UndoMinimizeAll()
