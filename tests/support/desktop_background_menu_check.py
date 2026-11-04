"""运行实际菜单命令并核对桌面状态及注册清理。"""

import json
import sys
import winreg
from pathlib import Path

import qasync
from desktop_background_menu import invoke_background
from desktop_view_mode_check import verify_background_commands
from explorer_desktop import ExplorerDesktop
from PyQt6.QtWidgets import QApplication

from core.desktop.manager import DesktopManager
from core.desktop.services import SharedServices
from core.desktop.shell.background_menu import DesktopBackgroundMenu
from core.utils.controller import start_cli_server, stop_cli_server
from core.validation.config import YasbConfig
from core.validation.desktop import DesktopConfig


async def verify(root):
    root.mkdir(parents=True, exist_ok=True)
    explorer = ExplorerDesktop()
    original = explorer.snapshot()
    config = YasbConfig(bars={}, widgets={}, watch_config=False, watch_stylesheet=False,
                        show_systray=False, system_colors=False, window_animations=False)
    manager = DesktopManager(config, DesktopConfig(enabled=True), SharedServices(), "", data_root=root / "data")
    start_cli_server()
    try:
        await manager.prepare()
        await manager.initialize()
        await verify_background_commands(manager, explorer)
    finally:
        await manager.shutdown()
        stop_cli_server()
        assert explorer.snapshot() == original
    for verb, _label, _action in DesktopBackgroundMenu.verbs:
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{DesktopBackgroundMenu.root}\\{verb}")
        except FileNotFoundError:
            continue
        key.Close()
        raise AssertionError("退出后仍存在菜单注册。")
    assert not {"新建盒子", "整理桌面"} & invoke_background(explorer, None)
    result = dict(desktop_menu_create=True, desktop_menu_arrange=True, desktop_restored=True, menu_cleanup=True)
    (root / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with qasync.QEventLoop(app) as loop:
        loop.run_until_complete(verify(Path(sys.argv[1]).resolve()))
