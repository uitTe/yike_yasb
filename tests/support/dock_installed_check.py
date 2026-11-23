"""核对安装版本的双屏 Dock 遮挡、恢复和持续窗口响应。"""

import ctypes as ct
import json
import sys
import time
from pathlib import Path

import psutil
import pythoncom
import win32gui
import win32process
import yaml
from desktop_native_windows import desktop_windows

from core.utils.win32.bindings.user32 import SendInput, user32
from core.utils.win32.structs import INPUT, KEYBDINPUT
from core.utils.win32.win_key import WIN_KEY_INPUT_MARKER

user32.SetThreadDpiAwarenessContext.argtypes = [ct.c_void_p]
user32.SetThreadDpiAwarenessContext(ct.c_void_p(-4))
installation = Path("D:/tools/YASB_yike/yasb.exe")
processes = [process for process in psutil.process_iter(["pid", "exe"])
             if process.info["exe"] and Path(process.info["exe"]) == installation
             and "--desktop-restart_supervisor" not in process.cmdline()]
assert len(processes) == 1
process = processes[0]
config = yaml.safe_load(Path("D:/tools/YASB_yike/defaults/config.yaml").read_bytes())
heights = {bar["dimensions"]["height"] for bar in config["bars"].values()
           if bar.get("window_flags", {}).get("hide_windows_taskbar")}
assert heights
docks = []


def collect(window, _data):
    if win32process.GetWindowThreadProcessId(window)[1] == process.pid and win32gui.GetWindowText(window) == "YasbBar":
        rect = win32gui.GetWindowRect(window)
        if any(abs(rect[3] - rect[1] - height * user32.GetDpiForWindow(window) / 96) <= 1 for height in heights):
            docks.append(window)


win32gui.EnumWindows(collect, None)
assert len(docks) == 2, docks
definition = win32gui.WNDCLASS()
definition.lpszClassName = "YASB.Dock.CoverCheck"
definition.lpfnWndProc = win32gui.DefWindowProc
definition.hbrBackground = 2
cover_class = win32gui.RegisterClass(definition)


def wait_for(predicate):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        pythoncom.PumpWaitingMessages()
        if predicate():
            return
        assert process.is_running(), "安装程序已经退出。"
        time.sleep(0.03)
    raise AssertionError("Dock 没有完成预期的窗口顺序调整。")


def toggle_desktop():
    keys = ((0x5B, 1), (0x44, 0), (0x44, 2), (0x5B, 3))
    inputs = (INPUT * len(keys))(*(INPUT(type=1, ki=KEYBDINPUT(key, 0, flags, 0, WIN_KEY_INPUT_MARKER))
                                   for key, flags in keys))
    assert SendInput(inputs) == len(inputs)


covers, transitions = [], []
toggled = win32gui.GetClassName(win32gui.GetForegroundWindow()) not in ("Progman", "WorkerW")
if toggled:
    toggle_desktop()
try:
    wait_for(lambda: win32gui.GetClassName(win32gui.GetForegroundWindow()) in ("Progman", "WorkerW"))
    hosts, cards, views = desktop_windows(process.pid)
    organized_windows = [*hosts, *cards, *views]
    wait_for(lambda: all(win32gui.IsWindowVisible(window) and not win32gui.IsIconic(window)
                         for window in organized_windows))
    for cycle in range(3):
        for dock in docks:
            wait_for(lambda: bool(win32gui.GetWindowLong(dock, -20) & 8))
            left, top, right, bottom = win32gui.GetWindowRect(dock)
            cover = win32gui.CreateWindowEx(0x08000080, cover_class, "Dock 覆盖检查", 0x90000000,
                                            left, top - 16, right - left, bottom - top + 32, 0, 0, 0, None)
            covers.append(cover)
            assert user32.SetWindowPos(cover, -1, 0, 0, 0, 0, 0x13)
            wait_for(lambda: not win32gui.GetWindowLong(dock, -20) & 8)
            assert win32gui.IsWindowVisible(dock)
            assert win32gui.WindowFromPoint(((left + right) // 2, (top + bottom) // 2)) == cover
            win32gui.DestroyWindow(cover)
            covers.remove(cover)
            wait_for(lambda: bool(win32gui.GetWindowLong(dock, -20) & 8))
            transitions.append({"dock": dock, "cycle": cycle, "covered_and_restored": True})
finally:
    for cover in covers:
        win32gui.DestroyWindow(cover)
    if toggled:
        toggle_desktop()

hosts, cards, views = desktop_windows(process.pid)
responses = 0
started = time.monotonic()
while time.monotonic() - started < 120:
    assert process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    assert all(win32gui.IsWindow(window) for window in [*docks, *hosts, *cards, *views])
    for window in [*docks, *hosts, *cards]:
        win32gui.SendMessageTimeout(window, 0, 0, 0, 0x2, 1000)
        responses += 1
    time.sleep(0.2)
result = {"pid": process.pid, "docks": len(docks), "transitions": transitions,
          "stable_seconds": round(time.monotonic() - started), "responsive_window_checks": responses}
Path(sys.argv[1]).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(result, ensure_ascii=False))
