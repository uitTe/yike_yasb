"""验证原生显示模块正常关闭和 Explorer 结束后的重复关闭。"""

import argparse
import json
import os
import subprocess
import time
from pathlib import Path

import psutil
import win32process
from PyQt6.QtWidgets import QApplication

from core.desktop.shell.background_menu import DesktopBackgroundMenu
from core.desktop.shell.native_filter import NativeDesktopFilter
from core.utils.win32.desktop import find_desktop_view

parser = argparse.ArgumentParser()
parser.add_argument("output", type=Path)
parser.add_argument("--restart-explorer", action="store_true")
args = parser.parse_args()
app = QApplication([])
app.setQuitOnLastWindowClosed(False)
result = {}
native = NativeDesktopFilter()
try:
    native.install_background_menu(DesktopBackgroundMenu.commands())
    items = native.read_items()
    assert items
    native.exclude(items[:1])
    assert len(native.read_items()) == len(items)
finally:
    native.close()
native.close()
assert native.mapping.closed
result["normal_close_and_repeat"] = True

if args.restart_explorer:
    native = NativeDesktopFilter()
    try:
        native.install_background_menu(DesktopBackgroundMenu.commands())
        items = native.read_items()
        native.exclude(items[:1])
        _thread, pid = win32process.GetWindowThreadProcessId(native.window)
        process = psutil.Process(pid)
        assert Path(process.exe()).name.casefold() == "explorer.exe"
        process.terminate()
        process.wait(timeout=15)
        assert native._explorer_exited()
        started = time.monotonic()
        native.close()
        native.close()
        result["close_after_explorer_exit_seconds"] = time.monotonic() - started
        assert native.mapping.closed
        result["explorer_exit_and_repeat"] = True
    finally:
        native.close()
        deadline = time.monotonic() + 5
        while find_desktop_view() is None and time.monotonic() < deadline:
            time.sleep(0.1)
        if find_desktop_view() is None:
            subprocess.Popen([str(Path(os.environ["WINDIR"]) / "explorer.exe")],
                             creationflags=subprocess.CREATE_NO_WINDOW)
    deadline = time.monotonic() + 20
    while find_desktop_view() is None:
        assert time.monotonic() < deadline, "Explorer 桌面尚未恢复。"
        time.sleep(0.1)
    result["new_explorer_window"] = find_desktop_view().view

args.output.parent.mkdir(parents=True, exist_ok=True)
args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
print(json.dumps(result))
