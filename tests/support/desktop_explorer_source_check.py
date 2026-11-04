"""运行盒子并核对 Explorer 原生桌面的真实操作及位置保持。"""

import asyncio
import json
import sys
from pathlib import Path

import qasync
import win32api
import win32gui
import yaml
from desktop_background_probe import sample_background, verify_background
from explorer_desktop import ExplorerDesktop, mouse_drag
from PyQt6.QtCore import QPoint
from PyQt6.QtWidgets import QApplication
from win32com.client import Dispatch

from core.desktop.manager import DesktopManager
from core.desktop.services import SharedServices
from core.validation.config import YasbConfig
from core.validation.desktop import DesktopConfig


async def verify(root):
    explorer = ExplorerDesktop()
    before = explorer.snapshot()
    desktop_shell = Dispatch("Shell.Application")
    desktop_shell.MinimizeAll()
    await asyncio.sleep(0.3)
    wallpaper = sample_background()
    config = YasbConfig.model_validate(yaml.safe_load(Path("src/defaults/config.yaml").read_bytes()))
    manager = DesktopManager(config, DesktopConfig(enabled=True), SharedServices(), "", data_root=root / "data")
    moved_name = None
    try:
        await manager.prepare()
        await manager.initialize()
        await asyncio.sleep(0.5)
        manager.organizer.dissolve_box("folders")
        await asyncio.sleep(0.2)
        current = explorer.snapshot()
        expected = {item.parsing_name.casefold() for item in manager.organizer.items_for("")}
        assert set(current["positions"]) == expected
        assert current["positions"] == {name: value for name, value in before["positions"].items() if name in expected}
        assert len(manager.projection.read_items()) == len(before["positions"])
        assert {key: value for key, value in current.items() if key != "positions"} == {
            key: value for key, value in before.items() if key != "positions"}
        visible_before = current
        explorer.browser.QueryActiveShellView().Refresh()
        await asyncio.sleep(0.2)
        assert explorer.snapshot() == visible_before
        assert before["visible"] and before["enabled"]
        for card in manager.cards.values():
            assert card.geometry() == card.backdrop.geometry()
        assert not before["folder_flags"] & 1, "当前原生桌面启用了自动排列。"
        moved_name = next(name for name in before["positions"] if name.endswith("新建文件夹"))
        primary = next(monitor for monitor in manager.space.monitors if monitor.screen is QApplication.primaryScreen())
        secondary = next(monitor for monitor in manager.space.monitors if monitor is not primary)
        start_screen = primary.native.topLeft() + QPoint(primary.native.width() * 3 // 4,
                                                          primary.native.height() * 3 // 4)
        end_screen = secondary.native.topLeft() + QPoint(secondary.native.width() * 3 // 4,
                                                          secondary.native.height() * 3 // 4)
        start_position = win32gui.ScreenToClient(explorer.listing, (start_screen.x(), start_screen.y()))
        index = explorer.place(moved_name, start_position)
        await asyncio.sleep(0.2)
        icon = explorer.item_rect(index)
        start = win32gui.ClientToScreen(explorer.listing, ((icon.left + icon.right) // 2,
                                                           (icon.top + icon.bottom) // 2))
        end = end_screen.x(), end_screen.y()
        assert win32gui.WindowFromPoint(start) == explorer.listing
        assert win32gui.WindowFromPoint(end) == explorer.listing
        await asyncio.to_thread(mouse_drag, start, end)
        await asyncio.sleep(0.2)
        moved = explorer.positions()[moved_name]
        assert moved != start_position
        actual = win32gui.ClientToScreen(explorer.listing, moved)
        assert secondary.native.contains(QPoint(*actual)), actual
        version = manager.organizer.snapshot.version
        manager.index.request_scan()
        for _ in range(50):
            if manager.organizer.snapshot.version > version:
                break
            await asyncio.sleep(0.1)
        assert manager.organizer.snapshot.version > version
        assert explorer.positions()[moved_name] == moved
        for cycle in range(3):
            box = manager.organizer.create_box(f"桌面检查 {cycle}")
            card = manager.cards[box.category]
            handles = int(card.winId()), int(card.backdrop.winId()), card.view._view_hwnd
            manager.organizer.dissolve_box(box.category)
            await asyncio.sleep(0.1)
            assert all(not win32gui.IsWindow(window) for window in handles)
            assert explorer.positions()[moved_name] == moved
        await asyncio.to_thread(mouse_drag, (actual[0] - 5, actual[1] - 5), (actual[0] + 140, actual[1] + 150))
        await asyncio.sleep(0.2)
        assert win32gui.SendMessage(explorer.listing, 0x1032) >= 1
        for key in (0x11, 0x41):
            win32api.keybd_event(key, 0, 0, 0)
        for key in (0x41, 0x11):
            win32api.keybd_event(key, 0, 0x2, 0)
        await asyncio.sleep(0.1)
        assert win32gui.SendMessage(explorer.listing, 0x1032) == len(expected)
        explorer.place(moved_name, before["positions"][moved_name])
        moved_name = None
        assert explorer.snapshot() == visible_before
        matches = verify_background(wallpaper, sample_background())
        result = {"native_desktop_preserved": True, "original_item_count": len(before["positions"]),
                  "native_visible_items": len(expected), "boxed_items_excluded": len(before["positions"]) - len(expected),
                  "native_select_all_excludes_boxed_items": True,
                  "cross_monitor_mouse_drag": True, "marquee_selection": True,
                  "position_preserved_after_refresh": True, "create_dissolve_cycles": 3,
                  "wallpaper_matches": matches}
        (root / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False), flush=True)
    finally:
        if moved_name is not None:
            explorer.place(moved_name, before["positions"][moved_name])
        await manager.shutdown()
        assert explorer.snapshot() == before
        desktop_shell.UndoMinimizeAll()


if __name__ == "__main__":
    target = Path(sys.argv[1]).absolute()
    target.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with qasync.QEventLoop(app) as loop:
        loop.run_until_complete(verify(target))
