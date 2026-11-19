"""用实际配置和 Windows 进程验证桌面恢复、退出及重载。"""

import argparse
import ctypes as ct
import json
import os
import shutil
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

import psutil
import pythoncom
import win32api
import win32event
import win32gui
import win32process
from comtypes import GUID
from desktop_background_menu import invoke_background
from desktop_native_windows import desktop_windows
from explorer_desktop import ExplorerDesktop
from win32com.client import Dispatch
from win32com.shell import shell

from cli import CLIHandler
from core.desktop.restart_supervisor import RestartRecord
from core.utils.win32.desktop import find_desktop_view


def wait_for(condition, timeout=35):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = condition()
        if result:
            return result
        time.sleep(0.05)
    raise TimeoutError(f"实际程序尚未满足检查条件。\n{log.read_text(encoding='utf-8')[-6000:]}")


def bars(pid):
    result = []
    win32gui.EnumWindows(lambda hwnd, _: result.append(hwnd)
                         if win32process.GetWindowThreadProcessId(hwnd)[1] == pid
                         and win32gui.GetWindowText(hwnd) == "YasbBar" else None, None)
    return frozenset(result)


def open_process(pid):
    return win32api.OpenProcess(0x100000 | 0x1000, False, pid)


def background_menu_labels():
    explorer = ExplorerDesktop()
    unknown = explorer.browser.QueryActiveShellView().GetItemObject(0, ct.byref(GUID(str(shell.IID_IContextMenu))))
    context = pythoncom.ObjectFromAddress(ct.cast(unknown, ct.c_void_p).value, shell.IID_IContextMenu)
    menu = win32gui.CreatePopupMenu()
    api = ct.WinDLL("user32", use_last_error=True)
    api.GetMenuStringW.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.LPWSTR, ct.c_int, wintypes.UINT]
    api.GetMenuStringW.restype = ct.c_int
    try:
        context.QueryContextMenu(menu, 0, 1, 32767, 0)
        labels = set()
        for index in range(win32gui.GetMenuItemCount(menu)):
            count = api.GetMenuStringW(menu, index, None, 0, 0x400)
            text = ct.create_unicode_buffer(count + 1)
            api.GetMenuStringW(menu, index, text, len(text), 0x400)
            labels.add(text.value.replace("&", ""))
        return labels
    finally:
        win32gui.DestroyMenu(menu)


def assert_alive(handle, original_bars):
    assert win32event.WaitForSingleObject(handle, 0) == 258
    for hwnd in original_bars:
        assert win32gui.IsWindow(hwnd)
        win32gui.SendMessageTimeout(hwnd, 0, 0, 0, 2, 5000)


parser = argparse.ArgumentParser()
parser.add_argument("output", type=Path)
parser.add_argument("--artifact", type=Path)
parser.add_argument("--mode", choices=("cycles", "stop", "reload"), default="cycles")
parser.add_argument("--interactive-menus", action="store_true")
parser.add_argument("--cycles", type=int, default=2)
parser.add_argument("--restart-during-recovery", action="store_true")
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
(data / "boxes.json").write_bytes(Path("D:/AI_GUI/YASB/desktop/boxes.json").read_bytes())
variables = {**os.environ, "YASB_CONFIG_DIRECTORY": str(config), "YASB_DESKTOP_DATA_DIRECTORY": str(data)}
command = [str(args.artifact.resolve(strict=True) / "yasb.exe")] if args.artifact else [sys.executable, "-B", "src/main.py"]
client = CLIHandler()
log = config / "yasb.log"
handle = None
launchers = []
result = {"frozen": args.artifact is not None, "mode": args.mode}
result["interactive_menu_checks"] = args.interactive_menus
with (root / "process.log").open("wb") as output:
    try:
        launcher = subprocess.Popen(command, env=variables, stdout=output, stderr=output,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
        launchers.append(launcher)
        wait_for(lambda: log.exists() and "桌面整理已就绪" in log.read_text(encoding="utf-8"))
        owners = set()
        win32gui.EnumWindows(lambda hwnd, _: owners.add(win32process.GetWindowThreadProcessId(hwnd)[1])
                             if win32gui.GetWindowText(hwnd) == "YasbBar" else None, None)
        assert len(owners) == 1, owners
        pid = owners.pop()
        if args.artifact:
            assert Path(psutil.Process(pid).exe()) == args.artifact.resolve() / "yasb.exe"
        else:
            assert pid == launcher.pid or launcher.pid in {parent.pid for parent in psutil.Process(pid).parents()}
        handle = open_process(pid)
        original_bars = bars(pid)
        original_hosts, original_cards, original_views = desktop_windows(pid)
        assert original_bars and original_hosts and original_cards and original_views, (
            pid, original_bars, original_hosts, original_cards, original_views)
        baseline = (data / "boxes.json").read_bytes()
        probes = 0
        for cycle in range(args.cycles if args.mode == "cycles" else 1):
            _thread, explorer_pid = win32process.GetWindowThreadProcessId(find_desktop_view().view)
            explorer = psutil.Process(explorer_pid)
            assert Path(explorer.exe()).name.casefold() == "explorer.exe"
            explorer.terminate()
            explorer.wait(timeout=15)
            wait_for(lambda: log.read_text(encoding="utf-8").count("桌面整理正在等待新桌面") > cycle)
            assert_alive(handle, original_bars)
            if args.restart_during_recovery:
                for _ in range(2):
                    next_view = wait_for(find_desktop_view)
                    next_pid = win32process.GetWindowThreadProcessId(next_view.view)[1]
                    assert next_pid != explorer_pid
                    explorer = psutil.Process(next_pid)
                    explorer.terminate()
                    explorer.wait(timeout=15)
                    explorer_pid = next_pid
                    assert_alive(handle, original_bars)
            if args.mode != "cycles":
                if args.mode == "reload" and args.artifact:
                    reloaded = subprocess.run([str(args.artifact.resolve() / "yasbc.exe"), "reload", "--wait",
                                                "--timeout", "45"], env=variables, capture_output=True,
                                               text=True, encoding="utf-8", timeout=55,
                                               creationflags=subprocess.CREATE_NO_WINDOW)
                    assert reloaded.returncode == 0, (reloaded.stdout, reloaded.stderr)
                else:
                    response = client.send_command_to_application("stop" if args.mode == "stop" else "reload")
                    assert response is not None and response["error"] is None, response
                assert win32event.WaitForSingleObject(handle, 20000) == 0
                assert win32process.GetExitCodeProcess(handle) == 0
                handle.Close()
                handle = None
                if args.mode == "reload":
                    if args.artifact:
                        latest = max((data / "restart").glob("*/record.json"), key=lambda path: path.stat().st_mtime)
                        record = RestartRecord.model_validate_json(latest.read_bytes())
                    else:
                        assert response["receipt"] is not None
                        ready = client.wait_for_reload(response["receipt"], 45)
                        assert ready["phase"] == "ready"
                        record = RestartRecord.model_validate_json(
                            Path(response["receipt"]["status_endpoint"]).with_name("record.json").read_bytes())
                    assert record.phase == "ready"
                    assert record.new is not None and all(record.cleanup.values())
                    handle = open_process(record.new.pid)
                    assert len(bars(record.new.pid)) == len(original_bars)
                    assert len(desktop_windows(record.new.pid)[2]) == len(original_views)
                    result["reload_cleanup"] = record.cleanup
                break
            deadline = time.monotonic() + 35
            while log.read_text(encoding="utf-8").count("Explorer 重启后桌面整理已恢复") <= cycle:
                assert_alive(handle, original_bars)
                probes += 1
                assert time.monotonic() < deadline, log.read_text(encoding="utf-8")[-6000:]
                time.sleep(0.05)
            assert bars(pid) == original_bars
            hosts, cards, views = desktop_windows(pid)
            assert (len(hosts), len(cards), len(views)) == (
                len(original_hosts), len(original_cards), len(original_views))
            assert (data / "boxes.json").read_bytes() == baseline
            assert {"新建盒子", "整理桌面"}.issubset(background_menu_labels())
        assert (data / "boxes.json").read_bytes() == baseline
        text = log.read_text(encoding="utf-8")
        assert "桌面整理恢复失败" not in text and "程序停止尚未确认" not in text
        assert "Unhandled exception" not in text and "无效的窗口句柄" not in text
        result.update({"pid": pid, "bars": len(original_bars), "views": len(original_views),
                       "restart_cycles": args.cycles if args.mode == "cycles" else 1,
                       "restarts_during_each_recovery": 2 if args.restart_during_recovery else 0,
                       "bar_response_probes": probes, "layout_preserved": True})
    finally:
        if handle is not None:
            if win32event.WaitForSingleObject(handle, 0) == 258:
                stopped = client.send_command_to_application("stop")
                assert stopped is not None and stopped["error"] is None, stopped
                assert win32event.WaitForSingleObject(handle, 15000) == 0
                assert win32process.GetExitCodeProcess(handle) == 0
            handle.Close()
        if find_desktop_view() is None:
            wait_for(find_desktop_view, 10)
        wait_for(lambda: Dispatch("Shell.Application").Windows().FindWindowSW(0, 0, 8, 0, 1) is not None)
        for launcher in launchers:
            assert launcher.wait(timeout=15) == 0
        if args.interactive_menus:
            assert not {"新建盒子", "整理桌面"}.intersection(invoke_background(ExplorerDesktop(), None))
(root / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
print(json.dumps(result))
