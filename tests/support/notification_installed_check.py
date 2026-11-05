"""通过正式通知面板验证读取进程异常、重新读取和完整重载。"""

import ctypes as ct
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import comtypes.client
import psutil
import win32api
import win32con
import win32gui
import win32process
from desktop_native_windows import desktop_windows

ct.windll.user32.SetThreadDpiAwarenessContext.argtypes = [ct.c_void_p]
ct.windll.user32.SetThreadDpiAwarenessContext(ct.c_void_p(-4))


def wait_for(predicate, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.03)
    raise TimeoutError("正式通知面板未达到检查状态。")


def application():
    executable = Path("D:/tools/YASB_yike/yasb.exe")
    return next((process for process in psutil.process_iter(["exe"])
                 if process.info["exe"] and Path(process.info["exe"]) == executable
                 and desktop_windows(process.pid)[0]), None)


def windows(pid, title):
    result = []
    win32gui.EnumWindows(lambda window, _: result.append(window)
                         if win32process.GetWindowThreadProcessId(window)[1] == pid
                         and win32gui.IsWindowVisible(window) and win32gui.GetWindowText(window) == title else None, None)
    return result


interfaces = comtypes.client.GetModule("UIAutomationCore.dll")
automation = comtypes.client.CreateObject(interfaces.CUIAutomation, interface=interfaces.IUIAutomation)


def named(window, name):
    return automation.ElementFromHandle(window).FindFirst(4, automation.CreatePropertyCondition(30005, name))


def click(element):
    rectangle = element.CurrentBoundingRectangle
    win32api.SetCursorPos(((rectangle.left + rectangle.right) // 2, (rectangle.top + rectangle.bottom) // 2))
    time.sleep(0.1)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0)
    time.sleep(0.05)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0)


def card_count(window):
    nodes = automation.ElementFromHandle(window).FindAll(4, automation.CreateTrueCondition())
    return sum(nodes.GetElement(index).CurrentName.endswith(" 通知") for index in range(nodes.Length))


def open_panel(process):
    for window in windows(process.pid, "通知和日历"):
        win32gui.PostMessage(window, 0x10, 0, 0)
    wait_for(lambda: not windows(process.pid, "通知和日历"))
    bell = next(element for bar in sorted(windows(process.pid, "YasbBar"),
                                         key=lambda window: abs(win32gui.GetWindowRect(window)[0]))
                if (element := named(bar, "通知铃铛")))
    click(bell)
    return wait_for(lambda: windows(process.pid, "通知和日历"))[0]


def interrupt_reader(pid, stopped):
    def reader():
        return next((process for process in psutil.process_iter(["ppid", "cmdline"])
                     if process.info["ppid"] == pid and "--notification-query" in process.info["cmdline"]), None)

    process = wait_for(reader)
    stopped.append(process.pid)
    process.kill()


process = wait_for(application)
baseline = desktop_windows(process.pid)
layout = Path("D:/AI_GUI/YASB/desktop/boxes.json").read_bytes()
stopped = []
watcher = threading.Thread(target=interrupt_reader, args=(process.pid, stopped))
watcher.start()
panel = open_panel(process)
watcher.join(20)
assert not watcher.is_alive() and len(stopped) == 1
retry = wait_for(lambda: named(panel, "重新读取通知"))
assert process.is_running() and desktop_windows(process.pid) == baseline
click(retry)
count = wait_for(lambda: card_count(panel))
assert not named(panel, "重新读取通知")
assert not psutil.pid_exists(stopped[0])
for _ in range(10):
    assert process.is_running() and card_count(panel) > 0
    for window in (*baseline[0], *baseline[1]):
        win32gui.SendMessageTimeout(window, 0, 0, 0, 0x2, 1000)
    time.sleep(1)
win32gui.PostMessage(panel, 0x10, 0, 0)
wait_for(lambda: not windows(process.pid, "通知和日历"))
assert Path("D:/AI_GUI/YASB/desktop/boxes.json").read_bytes() == layout
previous = process.pid
variables = {**os.environ, "YASB_CONFIG_DIRECTORY": "D:/tools/YASB_yike/defaults",
             "YASB_DESKTOP_DATA_DIRECTORY": "D:/AI_GUI/YASB/desktop"}
reloaded = subprocess.run(["D:/tools/YASB_yike/yasbc.exe", "reload", "--wait", "--timeout", "45"],
                          env=variables, capture_output=True, encoding="utf-8", timeout=55,
                          creationflags=subprocess.CREATE_NO_WINDOW)
assert reloaded.returncode == 0, (reloaded.stdout, reloaded.stderr)
process = wait_for(application)
assert process.pid != previous and not psutil.pid_exists(previous)
panel = open_panel(process)
assert wait_for(lambda: card_count(panel))
win32gui.PostMessage(panel, 0x10, 0, 0)
wait_for(lambda: not windows(process.pid, "通知和日历"))
assert Path("D:/AI_GUI/YASB/desktop/boxes.json").read_bytes() == layout
result = {"pid": process.pid, "notification_cards": count, "real_reader_termination": stopped[0],
          "application_survived_reader_failure": True, "error_panel_visible": True, "retry_loaded_real_records": True,
          "desktop_layout_preserved": True, "reload_ready": True, "old_process_exited": True}
Path(sys.argv[1]).write_text(json.dumps(result, indent=2), encoding="utf-8")
print(json.dumps(result))
