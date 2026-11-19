"""实际停用与恢复扩展显示器，检查完整程序重载和桌面启动失败隔离。"""

import argparse
import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import psutil
import win32api
import win32gui
import win32process
from desktop_native_windows import desktop_windows

from cli import CLIHandler

parser = argparse.ArgumentParser()
parser.add_argument("output", type=Path)
parser.add_argument("--topology-control", required=True, type=Path)
parser.add_argument("--artifact", type=Path)
args = parser.parse_args()
root = args.output.resolve()
root.mkdir(parents=True)
config, data = root / "config", root / "data"
config.mkdir()
data.mkdir()
installed = Path("D:/tools/YASB_yike")
for path in (installed / "defaults").iterdir():
    if path.suffix in (".yaml", ".css"):
        shutil.copy2(path, config / path.name)
layout = Path("D:/AI_GUI/YASB/desktop/boxes.json").read_bytes()
(data / "boxes.json").write_bytes(layout)
variables = {**os.environ, "YASB_CONFIG_DIRECTORY": str(config), "YASB_DESKTOP_DATA_DIRECTORY": str(data)}
ctypes.windll.user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
assert ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))


def monitor_state():
    return sorted((win32api.GetMonitorInfo(monitor)["Device"], list(rectangle))
                  for monitor, _, rectangle in win32api.EnumDisplayMonitors())


def bars():
    result = {}
    win32gui.EnumWindows(lambda hwnd, _: result.setdefault(win32process.GetWindowThreadProcessId(hwnd)[1], []).append(hwnd)
                         if win32gui.GetWindowText(hwnd) == "YasbBar" else None, None)
    return result


log = config / "yasb.log"


def wait_for(predicate, message, timeout=50):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError(f"{message}\n{log.read_text(encoding='utf-8')[-6000:] if log.exists() else ''}")


def ready_bars(count, previous_pid=None):
    owners = bars()
    if len(owners) != 1:
        return None
    pid, windows = next(iter(owners.items()))
    if len(windows) != count or pid == previous_pid:
        return None
    if not log.exists():
        return None
    text = log.read_text(encoding="utf-8")
    if text.rfind("Created file watcher") < text.rfind("YASB v1.0.0"):
        return None
    return pid, windows


original_monitors = monitor_state()
assert len(original_monitors) == 2, original_monitors
assert not bars(), "已有用户程序正在运行"
controller = subprocess.Popen([str(args.topology_control.resolve(strict=True))], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
assert controller.stdin is not None and controller.stdout is not None
assert controller.stdout.readline().strip() == "ready"


def topology(command):
    controller.stdin.write(command + "\n")
    controller.stdin.flush()
    response = controller.stdout.readline().strip()
    assert response == "0", (command, response, controller.poll())


command = [str(args.artifact.resolve() / "yasb.exe")] if args.artifact else [sys.executable, "-B", "src/main.py"]
client = CLIHandler()
checks = []
responses = 0
with (root / "process.log").open("wb") as output:
    launcher = subprocess.Popen(command, env=variables, stdout=output, stderr=output,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        pid, windows = wait_for(lambda: ready_bars(4), "双屏程序没有就绪")
        for cycle in range(2):
            for change, expected in (("single", 1), ("restore", 2)):
                previous_pid = pid
                topology(change)
                wait_for(lambda: len(monitor_state()) == expected, "Windows 显示路径数量没有改变")
                pid, windows = wait_for(lambda: ready_bars(expected * 2, previous_pid), "屏幕变化后的程序没有就绪")
                if change == "restore":
                    assert len(desktop_windows(pid)[2]) == 4, "恢复双屏后四个原生桌面视图没有恢复"
                elif "桌面整理初始化失败" in log.read_text(encoding="utf-8"):
                    assert not any(desktop_windows(pid)), "桌面启动失败后仍有未清理窗口"
                for _ in range(20):
                    assert psutil.Process(pid).is_running()
                    for window in windows:
                        assert win32gui.IsWindow(window)
                        win32gui.SendMessageTimeout(window, 0, 0, 0, 2, 1000)
                        responses += 1
                    time.sleep(0.1)
                checks.append({"cycle": cycle, "change": change, "pid": pid, "bars": len(windows)})
        assert monitor_state() == original_monitors
        text = log.read_text(encoding="utf-8")
        for forbidden in ("Unhandled exception", "Exception during application startup", "程序停止尚未确认"):
            assert forbidden not in text, forbidden
        result = {"frozen": args.artifact is not None, "changes": checks, "window_responses": responses,
                  "desktop_startup_failure_isolated": "桌面整理初始化失败，顶部栏和 Dock 继续运行。" in text,
                  "original_monitors_restored": True,
                  "copied_layout_preserved": hashlib.sha256((data / "boxes.json").read_bytes()).digest()
                  == hashlib.sha256(layout).digest()}
        (root / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result, indent=2), flush=True)
    finally:
        topology("restore")
        if bars():
            stopped = client.send_command_to_application("stop")
            assert stopped is not None and stopped["error"] is None, stopped
            wait_for(lambda: not bars(), "检查程序没有退出")
        controller.stdin.close()
        assert controller.wait(timeout=10) == 0
        controller.stdout.close()
        assert monitor_state() == original_monitors
        assert launcher.wait(timeout=10) == 0
