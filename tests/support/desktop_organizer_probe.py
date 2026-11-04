"""直接运行正式桌面整理入口并核对真实 Shell 视图与退出清理。"""

import asyncio
import ctypes as ct
import faulthandler
import json
import sys
from collections import Counter
from ctypes.wintypes import BOOL, HANDLE, HDC, HMENU, HWND, LPWSTR, UINT
from pathlib import Path

import qasync
import win32gui
import yaml
from desktop_background_probe import sample_background, verify_background
from desktop_window_events import WindowEvents
from explorer_desktop import ExplorerDesktop
from PyQt6.QtCore import QPoint, QRect, Qt, QTimer
from PyQt6.QtGui import QColor, QContextMenuEvent, QImage, QPainter
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QInputDialog, QMenu, QWidget
from win32com.shell import shell

from core.desktop.cards.backdrop import paint_backdrop
from core.desktop.layout.engine import drag_rectangle
from core.desktop.manager import DesktopManager
from core.desktop.services import SharedServices
from core.desktop.shell.com_interfaces import IShellItem
from core.desktop.style import BOX_BACKGROUND, BOX_FOREGROUND
from core.utils.win32.bindings.gdi32 import gdi32
from core.utils.win32.bindings.ole32 import ole32
from core.utils.win32.bindings.shell32 import shell32
from core.utils.win32.bindings.user32 import user32
from core.validation.config import YasbConfig
from core.validation.desktop import DesktopConfig


def verify_projected_desktop(manager, explorer, original):
    current = explorer.snapshot()
    assert {key: value for key, value in current.items() if key != "positions"} == {
        key: value for key, value in original.items() if key != "positions"}
    expected = {item.parsing_name.casefold() for item in manager.organizer.items_for("")}
    assert current["positions"] == {name: position for name, position in original["positions"].items() if name in expected}
    assert len(manager.projection.read_items()) == len(manager.organizer.snapshot.items)

user32.GetWindowRgn.argtypes, user32.GetWindowRgn.restype = [HWND, HANDLE], ct.c_int
gdi32.PtInRegion.argtypes, gdi32.PtInRegion.restype = [HANDLE, ct.c_int, ct.c_int], BOOL
user32.GetMenuStringW.argtypes = [HMENU, UINT, LPWSTR, ct.c_int, UINT]
user32.GetMenuStringW.restype = ct.c_int
user32.PrintWindow.argtypes, user32.PrintWindow.restype = [HWND, HDC, UINT], BOOL


def verify_native_outline(window, x, y, width, inset):
    region = gdi32.CreateRectRgn(0, 0, 0, 0)
    assert region
    try:
        assert user32.GetWindowRgn(window, region) > 0
        assert not gdi32.PtInRegion(region, x, y)
        assert gdi32.PtInRegion(region, x + width // 2, y + inset)
    finally:
        assert gdi32.DeleteObject(region)


async def drag(card, widget, point, delta, preview=None):
    state = card.editor.state
    windows = (int(card.winId()), card.view._view_hwnd, card.view._list_hwnd, int(card.backdrop.winId()))
    start = widget.mapToGlobal(point)
    QTest.mousePress(widget, Qt.MouseButton.LeftButton, pos=point)
    assert QWidget.mouseGrabber() is card
    end = start + delta
    QTest.mouseMove(card, card.mapFromGlobal(end))
    await asyncio.sleep(0.05)
    assert card.isWindow() and card.editor.state == state
    assert windows == (int(card.winId()), card.view._view_hwnd, card.view._list_hwnd, int(card.backdrop.winId()))
    verify_appearance(card)
    if preview is not None:
        preview(card)
    QTest.mouseRelease(card, Qt.MouseButton.LeftButton, pos=card.mapFromGlobal(end))
    assert QWidget.mouseGrabber() is None
    await asyncio.sleep(0.1)
    assert windows == (int(card.winId()), card.view._view_hwnd, card.view._list_hwnd, int(card.backdrop.winId()))
    assert all(win32gui.IsWindowVisible(window) for window in windows)
    verify_appearance(card)


def verify_appearance(card):
    assert not card.mask().contains(QPoint(0, 0))
    assert card.mask().contains(QPoint(card.width() // 2, 2))
    assert not card.mask().contains(QPoint(4, 4))
    window = int(card.winId())
    width = win32gui.GetClientRect(window)[2]
    inset = round(2 * card.devicePixelRatioF())
    verify_native_outline(window, 0, 0, width, inset)
    assert win32gui.GetWindowLong(int(card.backdrop.winId()), -20) & 0x80000
    if not card.isWindow():
        host = int(card.parentWidget().winId())
        x, y = win32gui.ScreenToClient(host, win32gui.GetWindowRect(window)[:2])
        verify_native_outline(host, x, y, width, inset)
    native = card.view
    for message, value in ((0x1000, BOX_BACKGROUND), (0x1025, BOX_BACKGROUND), (0x1023, BOX_FOREGROUND)):
        color = QColor(value)
        expected = color.red() | color.green() << 8 | color.blue() << 16
        assert win32gui.SendMessage(native._list_hwnd, message, 0, 0) == expected
    header = win32gui.FindWindowEx(native._list_hwnd, 0, "SysHeader32", None)
    details = native.details
    assert bool(header and win32gui.IsWindowVisible(header)) == details, (
        native.category, details, hex(win32gui.GetWindowLong(native._list_hwnd, -16)),
        native._folder_view.GetViewModeAndIconSize(), bool(header and win32gui.IsWindowVisible(header)))
    assert bool(native._folder_view.GetCurrentFolderFlags() & 0x1000000) != details


def verify_painted_colors(listing, details, label):
    win32gui.RedrawWindow(listing, None, None, 0x1 | 0x4 | 0x80 | 0x100)
    ct.windll.dwmapi.DwmFlush()
    width, height = win32gui.GetClientRect(listing)[2:]
    dc = win32gui.CreateCompatibleDC(0)
    screen = win32gui.GetDC(0)
    bitmap = win32gui.CreateCompatibleBitmap(screen, width, height)
    win32gui.ReleaseDC(0, screen)
    previous = win32gui.SelectObject(dc, bitmap)
    try:
        assert user32.PrintWindow(listing, dc, 3)
        colors = [win32gui.GetPixel(dc, x, y) for y in range(3, min(height, 180), 3)
                  for x in range(3, width - 3, 3)]
        white = sum(all((color >> shift & 255) > 220 for shift in (0, 8, 16)) for color in colors)
        dark = sum(all((color >> shift & 255) < 100 for shift in (0, 8, 16)) for color in colors)
        assert dark > len(colors) * 0.7, (label, dark, len(colors), Counter(colors).most_common(8))
        assert white < len(colors) * 0.08, (label, white, len(colors))
        if details:
            header = win32gui.SendMessage(listing, 0x101F)
            header_height = win32gui.GetClientRect(header)[3]
            assert user32.PrintWindow(header, dc, 3)
            text = [win32gui.GetPixel(dc, x, y) for y in range(3, header_height - 3)
                    for x in range(8, min(width - 8, 100))]
            assert sum(all((color >> shift & 255) > 140 for shift in (0, 8, 16)) for color in text) > 8, (
                label, header_height, Counter(text).most_common(6))
        assert not win32gui.GetWindowLong(listing, -16) & 0x100000, (
            label, width, [win32gui.SendMessage(listing, 0x101D, index) for index in range(3)],
            hex(win32gui.SendMessage(listing, 0x1037)))
        return {"sampled": len(colors), "dark": dark, "white": white}
    finally:
        win32gui.SelectObject(dc, previous)
        win32gui.DeleteObject(bitmap)
        win32gui.DeleteDC(dc)


async def verify(root):
    config = YasbConfig.model_validate(yaml.safe_load(Path("src/defaults/config.yaml").read_bytes()))
    services = SharedServices()
    manager = DesktopManager(config, DesktopConfig(enabled=True), services, "", data_root=root / "data")
    results = {}
    window_events = None
    explorer = ExplorerDesktop()
    original_desktop = explorer.snapshot()
    try:
        await manager.prepare()
        await manager.initialize()
        await asyncio.sleep(2)
        if manager._startup_error is not None:
            raise manager._startup_error
        expected = {category: len(items) for category, items in manager.organizer.snapshot.groups}
        actual = {category: card.view._folder_view.ItemCount(2) for category, card in manager.cards.items()}
        if actual != expected:
            names = set()
            for card in manager.cards.values():
                for index in range(card.view._folder_view.ItemCount(2)):
                    pidl = card.view._folder_view.Item(index)
                    try:
                        item = ct.POINTER(IShellItem)()
                        shell32.SHCreateItemWithParent(None, card.view._folder, pidl,
                                                      ct.byref(IShellItem._iid_), ct.byref(item))
                        address = item.GetDisplayName(0x80028000)
                        try:
                            names.add(ct.wstring_at(address))
                        finally:
                            ole32.CoTaskMemFree(address)
                    finally:
                        ole32.CoTaskMemFree(pidl)
            print("missing", [(item.name, item.parsing_name, hex(item.attributes))
                              for item in manager.organizer.snapshot.items if item.parsing_name not in names])
        assert actual == expected, (actual, expected)
        original_windows = {category: (int(card.winId()), card.view._view_hwnd, card.view._list_hwnd,
                                        int(card.backdrop.winId())) for category, card in manager.cards.items()}
        window_events = WindowEvents(window for windows in original_windows.values() for window in windows)
        recycle = next(item for item in manager.organizer.snapshot.items
                       if item.parsing_name.casefold() == "::{645ff040-5081-101b-9f08-00aa002f954e}")
        assert manager.organizer.destination(recycle, manager.organizer.editor.state) == "apps"
        image = QImage(80, 80, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        paint_backdrop(painter, image.rect())
        painter.end()
        assert any(0 < image.pixelColor(x, y).alpha() < 255 for y in range(12) for x in range(12))
        for displayed in manager.cards.values():
            verify_appearance(displayed)
        verify_projected_desktop(manager, explorer, original_desktop)
        assert all(not user32.GetWindowLongW(int(host.winId()), -20) & (0x80000 | 8 | 0x8000000)
                   for host in manager.hosts)
        initial = manager.organizer.editor.state
        card = next(iter(manager.cards.values()))
        print("stage: native focus", flush=True)
        card.view.setFocus(Qt.FocusReason.TabFocusReason)
        for key in (0x27, 0x25, 0x09, 0x1B):
            win32gui.PostMessage(card.view._view_hwnd, 0x100, key, 0)
            win32gui.PostMessage(card.view._view_hwnd, 0x101, key, 0)
            await asyncio.sleep(0.1)
        assert manager._startup_error is None
        from win32com.client import Dispatch
        desktop_shell = Dispatch("Shell.Application")
        desktop_shell.MinimizeAll()
        await asyncio.sleep(0.5)
        try:
            results["painted_colors"] = {
                card.category: verify_painted_colors(card.view._list_hwnd, card.view.details, card.category)
                for card in manager.cards.values()}
            wallpaper = sample_background()
        finally:
            desktop_shell.UndoMinimizeAll()
        (root / "wallpaper.json").write_text(json.dumps(wallpaper, indent=2), encoding="utf-8")
        assert wallpaper and any(any(color != 0 for color in result["pixels"].values()) for result in wallpaper)
        wallpaper_baseline = wallpaper
        await asyncio.sleep(0.2)
        manager.band.tick()
        before_clicks = manager.band.position_calls
        for index in range(12):
            host = manager.hosts[index % len(manager.hosts)]
            user32.SetActiveWindow(int(host.winId()))
            current = tuple(manager.cards.values())[index % len(manager.cards)]
            before = int(current.winId()), current.view._view_hwnd, current.parentWidget()
            QTest.mouseClick(current.header, Qt.MouseButton.LeftButton, pos=QPoint(15, 12))
            assert not current._previewing
            assert (int(current.winId()), current.view._view_hwnd, current.parentWidget()) == before
            win32gui.PostMessage(current.view._list_hwnd, 0x201, 1, 40 | 60 << 16)
            win32gui.PostMessage(current.view._list_hwnd, 0x202, 0, 40 | 60 << 16)
            win32gui.PostMessage(card.view._view_hwnd, 0x100, 0x27, 0)
            win32gui.PostMessage(card.view._view_hwnd, 0x101, 0x27, 0)
            await asyncio.sleep(0.03)
        assert manager.band.position_calls == before_clicks
        listing = card.view._list_hwnd
        top_index = win32gui.SendMessage(listing, 0x1027)
        assert win32gui.SendMessage(listing, 0x1014, 0, 100)
        await asyncio.sleep(0.05)
        assert win32gui.SendMessage(listing, 0x1027) > top_index
        assert win32gui.SendMessage(listing, 0x1014, 0, -100)

        def close_file_menu():
            menus = []
            win32gui.EnumWindows(lambda window, _: menus.append(window)
                                 if win32gui.GetClassName(window) == "#32768" else None, None)
            assert menus
            assert user32.EndMenu()

        icon = ct.wintypes.RECT(1, 0, 0, 0)
        assert win32gui.SendMessage(listing, 0x100E, 0, ct.addressof(icon))
        point = ((icon.left + icon.right) // 2 & 0xFFFF) | ((icon.top + icon.bottom) // 2 & 0xFFFF) << 16
        QTimer.singleShot(100, close_file_menu)
        win32gui.PostMessage(listing, 0x204, 2, point)
        win32gui.PostMessage(listing, 0x205, 0, point)
        await asyncio.sleep(0.3)
        results["native_scroll_and_file_menu"] = True
        before = card.box
        print("stage: title move", flush=True)
        await drag(card, card.header, QPoint(15, 12), QPoint(20, 300))
        assert (card.box.x, card.box.y) == (before.x + 20, before.y + 300)
        left, right, top, bottom = Qt.Edge.LeftEdge, Qt.Edge.RightEdge, Qt.Edge.TopEdge, Qt.Edge.BottomEdge
        for edges in (left, right, top, bottom, left | top, right | top, left | bottom, right | bottom):
            print(f"stage: resize {edges}", flush=True)
            x = 4 if edges & left else card.width() - 5 if edges & right else card.width() // 2
            y = 4 if edges & top else card.height() - 5 if edges & bottom else card.height() // 2
            delta = QPoint(4 if edges & (left | right) else 0, 4 if edges & (top | bottom) else 0)
            box = card.box
            expected_rectangle = drag_rectangle(QRect(box.x, box.y, box.width, box.height), delta, edges)
            await drag(card, card.backdrop if edges in (left | top, right | top, left | bottom, right | bottom)
                       else card, QPoint(x, y), delta)
            assert QRect(card.box.x, card.box.y, card.box.width, card.box.height) == expected_rectangle

        box = card.box
        other = next(value.box for value in manager.cards.values() if value is not card)

        def overlaps(candidate):
            assert candidate.geometry().intersects(QRect(other.x, other.y, other.width, other.height))

        await drag(card, card.header, QPoint(15, 12), QPoint(other.x - box.x, other.y - box.y), overlaps)
        print("stage: invalid move", flush=True)
        assert card.box == box

        def outside(candidate):
            assert not any(area.contains(candidate.geometry()) for area in manager._work_areas.values())

        area = manager._work_areas[box.screen]
        await drag(card, card.header, QPoint(15, 12), QPoint(area.x() - 10 - box.x, 0), outside)
        assert card.box == box
        delta = QPoint(other.x + other.width - 1 - (box.x + box.width - 1), other.y - box.y)
        await drag(card, card, QPoint(card.width() - 5, 4), delta, overlaps)
        assert card.box == box
        target_screen, target_area = next((key, area) for key, area in manager._work_areas.items() if key != box.screen)
        target = target_area.topLeft() + QPoint(20, 60)
        print("stage: cross screen", flush=True)
        await drag(card, card.header, QPoint(15, 12), target - QPoint(box.x, box.y))
        assert card.box.screen == target_screen and (card.box.x, card.box.y) == (target.x(), target.y())
        for cycle in range(3):
            print(f"stage: repeated focus and cross screen {cycle}", flush=True)
            for destination in (QPoint(box.x, box.y), target):
                current = card.box
                await drag(card, card.header, QPoint(15, 12), destination - QPoint(current.x, current.y))
                assert (card.box.x, card.box.y) == (destination.x(), destination.y())
                assert card.view.is_ready and card.view._folder_view.ItemCount(2) == actual[card.category]
                card.view.setFocus(Qt.FocusReason.TabFocusReason)
                win32gui.PostMessage(card.view._view_hwnd, 0x100, 0x27, 0)
                win32gui.PostMessage(card.view._view_hwnd, 0x101, 0x27, 0)
                await asyncio.sleep(0.05)

        def enter_name():
            dialog = QApplication.activeModalWidget()
            assert isinstance(dialog, QInputDialog)
            dialog.setTextValue("常用程序验收")
            dialog.accept()

        def choose_action(label):
            menu = QApplication.activePopupWidget()
            assert isinstance(menu, QMenu)
            menu.setActiveAction(next(action for action in menu.actions() if action.text() == label))
            QTest.keyClick(menu, Qt.Key.Key_Return)

        QTimer.singleShot(100, enter_name)
        print("stage: rename", flush=True)
        card._rename()
        assert card.box.name == "常用程序验收" and card.title.text() == card.box.name
        assert all(manager.organizer.editor.state.box(box.category) == box for box in initial.boxes
                   if box.category != card.category)
        initial = manager.organizer.editor.state
        version = manager.organizer.snapshot.version
        manager.arrange()
        print("stage: arrange", flush=True)
        for _ in range(100):
            if manager.organizer.snapshot.version > version:
                break
            await asyncio.sleep(0.1)
        assert manager.organizer.snapshot.version > version
        if manager._startup_error is not None:
            raise manager._startup_error
        assert [(box.category, box.name, box.width, box.height) for box in manager.organizer.editor.state.boxes] == [
            (box.category, box.name, box.width, box.height) for box in initial.boxes]
        print("stage: create empty box", flush=True)
        old_categories = set(manager.cards)
        QTimer.singleShot(100, enter_name)
        manager.create_box()
        await asyncio.sleep(0.2)
        custom = next(value for key, value in manager.cards.items() if key not in old_categories)
        assert custom.view._folder_view.ItemCount(2) == 0 and custom.view.drop_target is not None
        item = next(item for item in manager.organizer.snapshot.items if item.parsing_name.casefold().endswith(".lnk"))
        original_content = Path(item.parsing_name).read_bytes()
        data_object = shell.SHCreateDataObject([], [list(item.pidl)], None)
        print("stage: real Shell drop into empty box", flush=True)
        target = custom.view.drop_target.interface
        assert target.DragEnter(data_object, 0, (0, 0), 7) == 4
        assert target.DragOver(0, (0, 0), 7) == 4
        assert target.Drop(data_object, 0, (0, 0), 7) == 4
        await asyncio.sleep(0.3)
        assert custom.view._folder_view.ItemCount(2) == 1
        assert manager.organizer.destination(item, manager.organizer.editor.state) == custom.category
        saved = manager.store.read(manager._work_areas, custom.editor.minimum_size).state
        assert saved.memberships[item.parsing_name.casefold()] == custom.category
        print("stage: dissolve returns item to desktop", flush=True)
        QTimer.singleShot(100, lambda: choose_action("解散盒子"))
        menu_point = custom.header.rect().center()
        QApplication.sendEvent(custom.header, QContextMenuEvent(QContextMenuEvent.Reason.Mouse,
                               menu_point, custom.header.mapToGlobal(menu_point)))
        await asyncio.sleep(0.3)
        assert custom.category not in manager.cards
        assert manager.organizer.destination(item, manager.organizer.editor.state) == ""
        verify_projected_desktop(manager, explorer, original_desktop)
        assert Path(item.parsing_name).read_bytes() == original_content
        manager.organizer.create_box("保留的空盒子")
        assert any(box.category.startswith("custom:") for box in manager.organizer.editor.state.boxes)
        await asyncio.sleep(0.3)
        desktop_shell.MinimizeAll()
        try:
            await asyncio.sleep(0.5)
            wallpaper_after = sample_background()
            results["wallpaper_matches"] = verify_background(wallpaper_baseline, wallpaper_after)
            results["wallpaper_after_shell_refresh"] = wallpaper_after
        finally:
            desktop_shell.UndoMinimizeAll()
        results.update({"screens": len(manager.hosts), "categories": actual, "arrange": True,
                   "native_views": all(card.view.is_ready for card in manager.cards.values()),
                   "title_drag": True, "eight_resize_directions": True, "rename": True, "native_keyboard": True,
                   "free_preview": True, "invalid_release_restored": True, "cross_screen": True})
        results["repeated_cross_screen_focus"] = 6
        results.update(dark_content=True, file_columns_visible=True, program_columns_hidden=True, rounded_corners=True)
        results.update(antialiased_corners=True, manual_box_create_drop_dissolve=True)
        results.update(wallpaper_display_verified=True, focus_does_not_reorder_boxes=True)
        results["click_keeps_shell_window"] = True
        await asyncio.sleep(0.1)
        assert original_windows == {
            category: (int(card.winId()), card.view._view_hwnd, card.view._list_hwnd, int(card.backdrop.winId()))
            for category, card in manager.cards.items() if category in original_windows}
        assert not window_events.events, window_events.events
        results["interaction_window_events"] = window_events.events
        results["interaction_windows_preserved"] = True
    finally:
        print("stage: shutdown", flush=True)
        if window_events is not None:
            window_events.close()
        await manager.shutdown()
        await asyncio.sleep(0.1)
        assert not manager.cards and not manager.hosts and manager.index is None and manager.hook is None
        assert explorer.snapshot() == original_desktop
        results["desktop_restored"] = True
        (root / "native.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        ct.windll.ole32.CoFreeUnusedLibraries()
    print(json.dumps(results, ensure_ascii=False))


if __name__ == "__main__":
    faulthandler.dump_traceback_later(24)
    target = Path(sys.argv[1]).absolute()
    target.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with qasync.QEventLoop(app) as loop:
        loop.run_until_complete(verify(target))
    faulthandler.cancel_dump_traceback_later()
