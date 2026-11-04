"""终止本次创建的显示进程，核对 Explorer 自动恢复及模块释放。"""

import json
import os
import subprocess
import sys
import time
import winreg
from pathlib import Path

import psutil
from desktop_background_menu import invoke_background
from explorer_desktop import ExplorerDesktop

from core.desktop.shell.background_menu import DesktopBackgroundMenu

root = Path(sys.argv[1]).absolute()
root.mkdir(parents=True, exist_ok=True)
ready = root / "ready.json"
desktop = ExplorerDesktop()
before = desktop.snapshot()
with (root / "child.log").open("wb") as log:
    process = subprocess.Popen([sys.executable, "-B", "tests/support/desktop_filter_owner_child.py", str(ready)],
                               env=os.environ, stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        deadline = time.monotonic() + 10
        while not ready.exists():
            assert process.poll() is None, (root / "child.log").read_text(encoding="utf-8")
            assert time.monotonic() < deadline
            time.sleep(0.05)
        state = json.loads(ready.read_text(encoding="utf-8"))
        assert desktop.view.ItemCount(2) == state["all"] - state["excluded"]
        process.kill()
        process.wait(timeout=5)
        deadline = time.monotonic() + 8
        while desktop.snapshot() != before:
            assert time.monotonic() < deadline, desktop.snapshot()
            time.sleep(0.05)
        while any(entry.path.endswith("YASBDesktopFilter.dll")
                  for entry in psutil.Process(before["pid"]).memory_maps()):
            assert time.monotonic() < deadline
            time.sleep(0.05)
        for verb, _label, _action in DesktopBackgroundMenu.verbs:
            try:
                key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{DesktopBackgroundMenu.root}\\{verb}")
            except FileNotFoundError:
                continue
            key.Close()
            raise AssertionError("宿主结束后桌面菜单注册仍然存在。")
        assert not {"新建盒子", "整理桌面"} & invoke_background(desktop, None)
        result = {"excluded": state["excluded"], "restored": len(before["positions"]),
                  "positions_restored_after_owner_termination": True, "native_module_unloaded": True,
                  "desktop_menu_removed_after_owner_termination": True}
        (root / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result))
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
