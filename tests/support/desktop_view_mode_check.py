"""使用实际桌面项目与原生菜单验证盒子视图切换及重新创建。"""

import asyncio
import ctypes as ct
import faulthandler
import json
import sys
from ctypes.wintypes import RECT
from pathlib import Path

import qasync
import win32api
import win32gui
from desktop_background_menu import invoke_background
from desktop_icon_grid import icon_spacing, verify_icon_names, verify_scrollbars_hidden
from desktop_transparency_probe import verify_transparency
from desktop_window_events import WindowEvents
from explorer_desktop import ExplorerDesktop
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QContextMenuEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QInputDialog, QMenu, QToolTip
from win32com.client import Dispatch

from core.desktop.manager import DesktopManager
from core.desktop.models import BoxViewMode
from core.desktop.services import SharedServices
from core.desktop.shell.view import TILE_HEIGHT, TILE_WIDTH
from core.utils.controller import start_cli_server, stop_cli_server
from core.utils.win32.bindings.user32 import user32
from core.validation.config import YasbConfig
from core.validation.desktop import DesktopConfig


def choose_mode(card, mode):
    errors = []

    def select():
        try:
            menu = QApplication.activePopupWidget()
            assert isinstance(menu, QMenu)
            submenu = next(action.menu() for action in menu.actions() if action.text() == "视图")
            actions = submenu.actions()
            assert [action.text() for action in actions] == ["列表视图", "平铺视图"]
            assert all(action.isCheckable() for action in actions)
            assert [action.isChecked() for action in actions] == [
                card.box.view_mode == BoxViewMode.LIST, card.box.view_mode == BoxViewMode.TILES]
            assert actions[0].actionGroup() is actions[1].actionGroup()
            assert actions[0].actionGroup().isExclusive()
            menu.setActiveAction(next(action for action in menu.actions() if action.menu() is submenu))
            QTest.keyClick(menu, Qt.Key.Key_Right)
            assert submenu.isVisible()
            submenu.setActiveAction(actions[0 if mode == BoxViewMode.LIST else 1])
            QTest.keyClick(submenu, Qt.Key.Key_Return)
        except Exception as error:
            errors.append(error)
            for widget in QApplication.topLevelWidgets():
                if isinstance(widget, QMenu):
                    widget.close()

    QTimer.singleShot(100, select)
    point = card.header.rect().center()
    QApplication.sendEvent(card.header, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point,
                                                         card.header.mapToGlobal(point)))
    if errors:
        raise errors[0]
    assert card.box.view_mode == mode and card.view.view_mode == mode, (mode, card.box.view_mode, card.view.view_mode)


def verify_mode(card, mode, count):
    native = card.view
    native._raise_failure()
    assert tuple(native._folder_view.GetViewModeAndIconSize()) == ((1, 48) if mode == BoxViewMode.TILES else (4, 24))
    assert win32gui.SendMessage(native._list_hwnd, 0x108F) == (0 if mode == BoxViewMode.TILES else 1)
    assert native._folder_view.ItemCount(2) == count
    header = win32gui.SendMessage(native._list_hwnd, 0x101F)
    assert bool(win32gui.IsWindowVisible(header)) == native.details
    if mode == BoxViewMode.LIST:
        assert win32gui.SendMessage(header, 0x1200) == (3 if native.details else 1)
    else:
        width, height = icon_spacing(native._list_hwnd)
        assert round(64 * native.devicePixelRatioF()) <= width <= round(TILE_WIDTH * native.devicePixelRatioF())
        assert height == round(TILE_HEIGHT * native.devicePixelRatioF())
        verify_icon_names(native._list_hwnd)
        assert not win32gui.GetWindowLong(native._list_hwnd, -16) & 0x800
    verify_scrollbars_hidden(native._list_hwnd)
    assert native.drop_target is not None and native._drop_registered


async def verify_tooltip(card):
    native = card.view
    count = native._folder_view.ItemCount(2)
    index = max(range(count), key=lambda index: len(native.item_display_name(index)))
    assert user32.SendMessageW(native._list_hwnd, 0x1013, index, 0)
    rectangle = RECT(left=2)
    assert user32.SendMessageW(native._list_hwnd, 0x100E, index, ct.addressof(rectangle))
    name = ct.create_unicode_buffer(native.item_display_name(index))
    assert user32.SendMessageW(native._list_hwnd, 0x1057, 0, ct.addressof(name)) > rectangle.right - rectangle.left
    point = win32gui.ClientToScreen(native._list_hwnd, (rectangle.left + 3, rectangle.top + 5))
    tooltip = win32gui.SendMessage(native._list_hwnd, 0x104E)
    assert tooltip
    desktop_shell = Dispatch("Shell.Application")
    cursor = win32gui.GetCursorPos()
    desktop_shell.MinimizeAll()
    try:
        await asyncio.sleep(0.3)
        assert win32gui.WindowFromPoint(point) in (native._list_hwnd, native.input_proxy_hwnd)
        left, top, _right, _bottom = win32gui.GetWindowRect(int(card.winId()))
        win32api.SetCursorPos((left + 24, top + 16))
        await asyncio.sleep(0.2)
        win32api.SetCursorPos(point)
        for _ in range(100):
            if QToolTip.isVisible():
                break
            await asyncio.sleep(0.05)
        assert QToolTip.isVisible(), (index, native._tooltip_index, native._tooltip_timer.isActive(),
                                     point, win32gui.GetCursorPos(), win32gui.WindowFromPoint(win32gui.GetCursorPos()),
                                     native._list_hwnd, win32gui.GetClientRect(native._list_hwnd))
        assert QToolTip.text() == native.item_display_name(index)
    finally:
        win32api.SetCursorPos(cursor)
        desktop_shell.UndoMinimizeAll()


async def verify_background_commands(manager, explorer):
    existing = set(manager.cards)
    invoke_background(explorer, "新建盒子")
    for _ in range(150):
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, QInputDialog):
            break
        await asyncio.sleep(0.05)
    assert isinstance(dialog, QInputDialog)
    dialog.setTextValue("桌面菜单检查")
    dialog.accept()
    await asyncio.sleep(0.2)
    added = set(manager.cards) - existing
    assert len(added) == 1
    manager.organizer.dissolve_box(added.pop())
    version = manager.organizer.snapshot.version
    invoke_background(explorer, "整理桌面")
    for _ in range(150):
        if manager.organizer.snapshot.version > version:
            break
        await asyncio.sleep(0.05)
    assert manager.organizer.snapshot.version > version
    assert manager._startup_error is None


async def verify(root):
    print("stage: initialize", flush=True)
    root.mkdir(parents=True, exist_ok=True)
    data = root / "data"
    data.mkdir()
    data.joinpath("boxes.json").write_bytes(Path("D:/AI_GUI/YASB/desktop/boxes.json").read_bytes())
    explorer = ExplorerDesktop()
    original = explorer.snapshot()
    config = YasbConfig(bars={}, widgets={}, watch_config=False, watch_stylesheet=False,
                        show_systray=False, system_colors=False, window_animations=False)
    result = {"switches": 0}
    manager = None
    events = None
    start_cli_server()
    try:
        manager = DesktopManager(config, DesktopConfig(enabled=True), SharedServices(), "", data_root=data)
        await manager.prepare()
        await manager.initialize()
        print("stage: switch menus", flush=True)
        await asyncio.sleep(0.5)
        result.update(await verify_transparency(manager))
        windows = {key: (int(card.winId()), card.view._view_hwnd, card.view._list_hwnd)
                   for key, card in manager.cards.items()}
        events = WindowEvents(window for group in windows.values() for window in group)
        counts = {key: card.view._folder_view.ItemCount(2) for key, card in manager.cards.items()}
        original_modes = {key: card.box.view_mode for key, card in manager.cards.items()}
        for position, (key, card) in enumerate(tuple(manager.cards.items())):
            selected = min(counts[key], 1)
            if selected:
                card.view._folder_view.SelectItem(0, 0x1 | 0x4 | 0x8)
            for mode in (BoxViewMode.TILES, BoxViewMode.LIST, BoxViewMode.TILES):
                print(f"stage: {key} {mode}", flush=True)
                choose_mode(card, mode)
                await asyncio.sleep(0.2)
                verify_mode(card, mode, counts[key])
                assert win32gui.SendMessage(card.view._list_hwnd, 0x1032) == selected
                assert manager.store.read(manager._work_areas, card.editor.minimum_size).state == card.editor.state
                result["switches"] += 1
            assert all(other.box.view_mode == original_modes[other.category]
                       for other in tuple(manager.cards.values())[position + 1:])
        card = next(iter(manager.cards.values()))
        geometry = card.geometry()
        card.resize(900, card.height())
        await asyncio.sleep(0.2)
        verify_mode(card, BoxViewMode.TILES, counts[card.category])
        card.setGeometry(geometry)
        await asyncio.sleep(0.2)
        await verify_tooltip(card)
        version = manager.organizer.snapshot.version
        manager.index.request_scan()
        for _ in range(100):
            if manager.organizer.snapshot.version > version:
                break
            await asyncio.sleep(0.05)
        assert manager.organizer.snapshot.version > version
        for key, card in manager.cards.items():
            verify_mode(card, BoxViewMode.TILES, counts[key])
        await verify_background_commands(manager, explorer)
        assert windows == {key: (int(card.winId()), card.view._view_hwnd, card.view._list_hwnd)
                           for key, card in manager.cards.items()}
        assert not events.events, events.events
        events.close()
        events = None
        empty = manager.organizer.create_box("视图切换检查")
        custom = manager.cards[empty.category]
        await asyncio.sleep(0.2)
        choose_mode(custom, BoxViewMode.TILES)
        verify_mode(custom, BoxViewMode.TILES, 0)
        manager.organizer.dissolve_box(empty.category)
        await manager.shutdown()
        assert explorer.snapshot() == original
        manager = DesktopManager(config, DesktopConfig(enabled=True), SharedServices(), "", data_root=data)
        await manager.prepare()
        await manager.initialize()
        await asyncio.sleep(0.5)
        for key, card in manager.cards.items():
            verify_mode(card, BoxViewMode.TILES, counts[key])
        result.update(menu_checked=True, selection_preserved=True, windows_preserved=True,
                      refresh_preserved=True, restart_preserved=True, native_drop_registered=True,
                      empty_box_switch=True, resize_preserved=True,
                      compact_tiles=True, full_name_tooltip=True,
                      desktop_menu_create=True, desktop_menu_arrange=True,
                      boxes=len(manager.cards), items=sum(counts.values()))
    finally:
        if events is not None:
            events.close()
        if manager is not None:
            await manager.shutdown()
        stop_cli_server()
        assert explorer.snapshot() == original
    result["desktop_restored"] = True
    (root / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    faulthandler.enable()
    faulthandler.dump_traceback_later(30)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with qasync.QEventLoop(app) as loop:
        loop.run_until_complete(verify(Path(sys.argv[1]).resolve()))
