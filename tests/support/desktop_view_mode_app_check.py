"""通过实际程序的标题菜单核对视图保存、原生窗口和重载。"""

import ctypes as ct
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import comtypes.client
import psutil
import win32api
import win32con
import win32gui
import win32process
from desktop_background_menu import invoke_background
from desktop_icon_grid import icon_spacing, verify_icon_names, verify_scrollbars_hidden
from desktop_native_windows import desktop_windows
from explorer_desktop import ExplorerDesktop
from win32com.client import Dispatch

from core.desktop.layout.state import BoxLayoutState
from core.desktop.models import BoxCategory, BoxViewMode
from core.desktop.shell.view import TILE_HEIGHT, TILE_WIDTH
from core.desktop.style import BOX_BACKGROUND

ct.windll.user32.SetThreadDpiAwarenessContext.argtypes = [ct.c_void_p]
ct.windll.user32.SetThreadDpiAwarenessContext(ct.c_void_p(-4))
ct.windll.user32.GetDpiForWindow.argtypes = [ct.c_void_p]


def wait_for(predicate, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise TimeoutError("程序未达到视图检查要求的状态。")


def click(element):
    rectangle = element.CurrentBoundingRectangle
    win32api.SetCursorPos(((rectangle.left + rectangle.right) // 2, (rectangle.top + rectangle.bottom) // 2))
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0)
    time.sleep(0.1)


def current_cards(pid):
    hosts, cards, views = desktop_windows(pid)
    assert hosts and cards and len(cards) == len(views)
    return {win32gui.GetWindowText(card).split(" · ", 1)[1]: card for card in cards}


def list_for(card):
    views = []
    win32gui.EnumChildWindows(card, lambda window, _: views.append(window)
                             if win32gui.GetClassName(window) == "SHELLDLL_DefView" else None, None)
    assert len(views) == 1
    return views[0], win32gui.FindWindowEx(views[0], 0, "SysListView32", None)


def choose_mode(card, mode, pid, automation):
    content = win32gui.GetParent(list_for(card)[0])
    children = []
    win32gui.EnumChildWindows(card, lambda child, _: children.append(child)
                             if win32gui.GetParent(child) == card and child != content else None, None)
    header = next(child for child in children if win32gui.IsWindowVisible(child)
                  and win32gui.GetWindowRect(child)[3] <= win32gui.GetWindowRect(content)[1])
    x, y = win32gui.ClientToScreen(header, (16, 10))
    win32api.SetCursorPos((x, y))
    target = win32gui.WindowFromPoint((x, y))
    assert target in (header, card) or win32gui.IsChild(header, target) or (
        win32process.GetWindowThreadProcessId(target)[1] == pid
        and win32gui.GetWindowRect(target) == win32gui.GetWindowRect(card))
    win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTDOWN, 0, 0)
    win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTUP, 0, 0)

    def menu_with(label):
        matches = []

        def inspect(window, _):
            if not win32gui.IsWindowVisible(window):
                return
            if win32process.GetWindowThreadProcessId(window)[1] != pid:
                return
            element = automation.ElementFromHandle(window)
            nodes = element.FindAll(4, automation.CreateTrueCondition())
            matches.extend(nodes.GetElement(index) for index in range(nodes.Length)
                           if nodes.GetElement(index).CurrentName == label)

        win32gui.EnumWindows(inspect, None)
        return matches[-1] if matches else None

    click(wait_for(lambda: menu_with("视图"), 5))
    label = "平铺视图" if mode == BoxViewMode.TILES else "列表视图"
    click(wait_for(lambda: menu_with(label), 5))
    wait_for(lambda: win32gui.SendMessage(list_for(card)[1], 0x108F) == (0 if mode == BoxViewMode.TILES else 1))


def verify_views(pid, state):
    cards = current_cards(pid)
    assert set(cards) == {box.category for box in state.boxes}
    for box in state.boxes:
        key, _, flags = win32gui.GetLayeredWindowAttributes(cards[box.category])
        red, green, blue = bytes.fromhex(BOX_BACKGROUND[1:])
        assert key == red | green << 8 | blue << 16
        assert flags == 1
        view, listing = list_for(cards[box.category])
        assert listing and win32gui.IsWindowVisible(view)
        assert win32gui.SendMessage(listing, 0x108F) == (0 if box.view_mode == BoxViewMode.TILES else 1)
        for message in (0x1000, 0x1025):
            red, green, blue = bytes.fromhex(BOX_BACKGROUND[1:])
            assert win32gui.SendMessage(listing, message) == red | green << 8 | blue << 16
        if box.view_mode == BoxViewMode.TILES:
            assert not win32gui.IsWindowVisible(win32gui.SendMessage(listing, 0x101F))
            dpi = ct.windll.user32.GetDpiForWindow(listing) / 96
            width, height = icon_spacing(listing)
            assert round(64 * dpi) <= width <= round(TILE_WIDTH * dpi)
            assert height == round(TILE_HEIGHT * dpi)
            assert not win32gui.GetWindowLong(listing, -16) & 0x800
            verify_icon_names(listing)
        elif box.category in (BoxCategory.APPS, BoxCategory.FOLDERS, BoxCategory.DOCUMENTS, BoxCategory.MEDIA):
            details = box.category != BoxCategory.APPS
            header = win32gui.SendMessage(listing, 0x101F)
            assert win32gui.SendMessage(header, 0x1200) == (3 if details else 1)
            assert bool(win32gui.IsWindowVisible(header)) == details
        win32gui.SendMessageTimeout(cards[box.category], 0, 0, 0, 0x2, 1000)
        verify_scrollbars_hidden(listing)
    return cards


def run(artifact, root, installed):
    root.mkdir(parents=True, exist_ok=True)
    interfaces = comtypes.client.GetModule("UIAutomationCore.dll")
    automation = comtypes.client.CreateObject(interfaces.CUIAutomation, interface=interfaces.IUIAutomation)
    variables = dict(os.environ)
    if installed:
        layout = Path("D:/AI_GUI/YASB/desktop/boxes.json")
        variables["YASB_CONFIG_DIRECTORY"] = "D:/tools/YASB_yike/defaults"
        variables["YASB_DESKTOP_DATA_DIRECTORY"] = str(layout.parent)
    else:
        config, data = root / "config", root / "data"
        config.mkdir()
        data.mkdir()
        layout = data / "boxes.json"
        layout.write_bytes(Path("D:/AI_GUI/YASB/desktop/boxes.json").read_bytes())
        (config / "config.yaml").write_text("bars: {}\nwidgets: {}\nwatch_config: false\nwatch_stylesheet: false\n"
                                            "show_systray: false\nsystem_colors: false\nwindow_animations: false\n", encoding="utf-8")
        (config / "styles.css").write_text(".card { color: #dde8ff; }\n", encoding="utf-8")
        (config / "desktop.yaml").write_text("enabled: true\n", encoding="utf-8")
        variables.update(YASB_CONFIG_DIRECTORY=str(config), YASB_DESKTOP_DATA_DIRECTORY=str(data))
        subprocess.Popen([str(artifact / "yasb.exe")], env=variables, creationflags=subprocess.CREATE_NO_WINDOW)

    def find_process():
        return next((process for process in psutil.process_iter(["exe"])
                     if process.info["exe"] and Path(process.info["exe"]) == artifact / "yasb.exe"
                     and desktop_windows(process.pid)[1]), None)

    process = wait_for(find_process)
    original = BoxLayoutState.model_validate_json(layout.read_bytes())
    result = {}
    desktop_shell = Dispatch("Shell.Application")
    cursor = win32gui.GetCursorPos()
    desktop_shell.MinimizeAll()
    try:
        wait_for(lambda: len(desktop_windows(process.pid)[1]) == len(original.boxes))
        wait_for(lambda: len(desktop_windows(process.pid)[2]) == len(original.boxes)
                 and all(win32gui.IsWindowVisible(view)
                         and win32gui.FindWindowEx(view, 0, "SysListView32", None)
                         for view in desktop_windows(process.pid)[2]))
        time.sleep(0.5)
        cards = verify_views(process.pid, original)
        handles = {name: list_for(card) for name, card in cards.items()}
        counts = {name: win32gui.SendMessage(list_for(card)[1], 0x1004) for name, card in cards.items()}
        explorer = ExplorerDesktop()
        outside = explorer.snapshot()
        for name, card in cards.items():
            choose_mode(card, BoxViewMode.TILES, process.pid, automation)
            saved = BoxLayoutState.model_validate_json(layout.read_bytes())
            assert saved.box(name).view_mode == BoxViewMode.TILES
            assert list_for(card) == handles[name]
            assert win32gui.SendMessage(handles[name][1], 0x1004) == counts[name]
        both_tiles = BoxLayoutState.model_validate_json(layout.read_bytes())
        verify_views(process.pid, both_tiles)
        response = subprocess.run([str(artifact / "yasbc.exe"), "reload", "--wait", "--timeout", "45"],
                                  env=variables, capture_output=True, text=True, encoding="utf-8", timeout=55,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
        assert response.returncode == 0, (response.stdout, response.stderr)
        process = wait_for(find_process)
        cards = verify_views(process.pid, both_tiles)
        assert layout.read_bytes() == both_tiles.model_dump_json(indent=2).encode("utf-8")
        for name, card in cards.items():
            choose_mode(card, BoxViewMode.LIST, process.pid, automation)
        verify_views(process.pid, BoxLayoutState.model_validate_json(layout.read_bytes()))
        for box in original.boxes:
            if box.view_mode != BoxViewMode.LIST:
                choose_mode(cards[box.category], box.view_mode, process.pid, automation)
        assert BoxLayoutState.model_validate_json(layout.read_bytes()) == original
        assert explorer.snapshot() == outside
        invoke_background(explorer, "新建盒子")

        def input_dialog():
            dialogs = []
            win32gui.EnumWindows(lambda window, _: dialogs.append(window)
                                 if win32process.GetWindowThreadProcessId(window)[1] == process.pid
                                 and win32gui.IsWindowVisible(window)
                                 and win32gui.GetWindowText(window) == "新建盒子" else None, None)
            return dialogs[0] if dialogs else None

        dialog = wait_for(input_dialog)
        children = automation.ElementFromHandle(dialog).FindAll(4, automation.CreateTrueCondition())
        cancel = next(children.GetElement(index) for index in range(children.Length)
                      if children.GetElement(index).CurrentName in ("取消", "Cancel"))
        cancel.GetCurrentPattern(10000).QueryInterface(interfaces.IUIAutomationInvokePattern).Invoke()
        wait_for(lambda: not win32gui.IsWindow(dialog))
        if not installed:
            modified = layout.stat().st_mtime_ns
            invoke_background(explorer, "整理桌面")
            wait_for(lambda: layout.stat().st_mtime_ns != modified)
            arranged = BoxLayoutState.model_validate_json(layout.read_bytes())
            assert [(box.category, box.name, box.width, box.height, box.view_mode) for box in arranged.boxes] == [
                (box.category, box.name, box.width, box.height, box.view_mode) for box in original.boxes]
        result.update(installed=installed, pid=process.pid, boxes=len(cards), native_menu_switch=True,
                      opaque_foreground=True, hidden_scrollbars=True,
                      native_dark_colors=True, content_counts_preserved=True, shell_handles_preserved=True,
                      reload_tiles_preserved=True, layout_preserved=True, outside_desktop_preserved=True,
                      compact_tiles=True, desktop_menu_create=True, desktop_menu_arrange_checked=not installed)
    finally:
        win32api.keybd_event(win32con.VK_ESCAPE, 0, 0, 0)
        win32api.keybd_event(win32con.VK_ESCAPE, 0, win32con.KEYEVENTF_KEYUP, 0)
        win32api.SetCursorPos(cursor)
        desktop_shell.UndoMinimizeAll()
        if not installed:
            subprocess.run([str(artifact / "yasbc.exe"), "stop"], env=variables, check=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
            process.wait(timeout=20)
    (root / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), "--installed" in sys.argv)
