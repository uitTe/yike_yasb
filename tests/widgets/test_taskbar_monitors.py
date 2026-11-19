"""使用独立进程窗口和真实双屏验证应用栏归属。"""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
import win32api
import win32con
import win32gui
from PyQt6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QWidget

from core.utils.win32.bindings.user32 import MonitorFromWindow, SendInput, user32
from core.utils.win32.structs import INPUT, KEYBDINPUT, MOUSEINPUT
from core.utils.win32.win_key import WIN_KEY_INPUT_MARKER
from core.validation.widgets.yasb.taskbar import TaskbarConfig
from core.widgets.services.taskbar.window_manager import get_shared_task_manager
from core.widgets.yasb.taskbar import TaskbarWidget


def wait_for(predicate, message: str, timeout: float = 3) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        QTest.qWait(10)
    raise AssertionError(message)


def move_window(hwnd: int, screen, offset: int = 220) -> None:
    rect = screen["work"]
    win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, rect[0] + offset, rect[1] + 250, 520, 320, 0)


def mouse_button(flags: int) -> None:
    events = (INPUT * 1)(INPUT(type=0, mi=MOUSEINPUT(dwFlags=flags)))
    assert SendInput(events) == 1


def key_press(key: int, up: bool = False) -> None:
    flags = (2 if up else 0) | (1 if key in (win32con.VK_LWIN, win32con.VK_LEFT, win32con.VK_RIGHT) else 0)
    events = (INPUT * 1)(INPUT(type=1, ki=KEYBDINPUT(wVk=key, wScan=win32api.MapVirtualKey(key, 0), dwFlags=flags,
                                                 dwExtraInfo=WIN_KEY_INPUT_MARKER)))
    assert SendInput(events) == 1


def drag_title(hwnd: int, target, *, cancel: bool = False) -> None:
    left, top, right, _bottom = win32gui.GetWindowRect(hwnd)
    start = (left + min(100, (right - left) // 3), top + 15)
    hit = win32gui.SendMessage(hwnd, win32con.WM_NCHITTEST, 0, (start[0] & 65535) | ((start[1] & 65535) << 16))
    assert hit == win32con.HTCAPTION, (start, hit, win32gui.GetWindowRect(hwnd))
    end = (target["work"][0] + 300, target["work"][1] + 300)
    win32api.SetCursorPos(start)
    mouse_button(2)
    QTest.qWait(80)
    try:
        for step in range(1, 31):
            win32api.SetCursorPos((start[0] + (end[0] - start[0]) * step // 30,
                                  start[1] + (end[1] - start[1]) * step // 30))
            QTest.qWait(15)
        if cancel:
            key_press(win32con.VK_ESCAPE)
            key_press(win32con.VK_ESCAPE, True)
    finally:
        mouse_button(4)
    QTest.qWait(100)


@pytest.fixture
def monitors(qapp: QApplication):
    assert qapp.platformName() == "windows", "需要 Windows 原生 Qt 平台"
    manager = get_shared_task_manager()
    assert not manager._widgets, "检查开始时仍有其他测试组件订阅"
    screens = []
    for screen in qapp.screens():
        geometry = screen.geometry()
        host = QWidget()
        host.setScreen(screen)
        host.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.WindowStaysOnTopHint)
        host.move(geometry.x() + 40, geometry.y() + 90)
        host.setFixedSize(800, 34)
        layout = QHBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        tabs = TaskbarWidget(TaskbarConfig(show_pinned=False, tab_mode=True, monitor_exclusive=True,
                                         hide_empty=True, animation={"enabled": False},
                                         title_label={"enabled": True, "show": "always"}))
        layout.addWidget(tabs)
        host.show()
        monitor = MonitorFromWindow(int(host.winId()), 2)
        info = win32api.GetMonitorInfo(monitor)
        screens.append({"host": host, "tabs": tabs, "monitor": monitor, "work": info["Work"],
                        "scale": screen.devicePixelRatio()})
    assert len(screens) >= 2, "需要至少两个真实屏幕"
    assert len({screen["monitor"] for screen in screens}) == len(screens)
    existing = [window.title for window in manager.get_windows().values()]
    for screen in screens:
        screen["tabs"].config.ignore_apps.titles = existing
        screen["tabs"].reconcile_windows()
    processes = []
    windows = []
    cursor = win32api.GetCursorPos()
    try:
        for index in range(2):
            process = subprocess.Popen(
                [sys.executable, "-B", str(Path(__file__).parents[1] / "support/native_task_window.py"),
                 f"YASB 分屏真实窗口 {index}"], stdout=subprocess.PIPE, text=True,
            )
            processes.append(process)
            assert process.stdout is not None
            hwnd = int(process.stdout.readline().strip())
            windows.append(hwnd)
            move_window(hwnd, screens[index])
        wait_for(lambda: all(hwnd in manager.get_windows() for hwnd in windows), "真实窗口没有被服务跟踪")
        yield screens, windows, manager
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=5)
            if process.stdout is not None:
                process.stdout.close()
        for screen in screens:
            screen["tabs"].close()
            screen["host"].close()
            screen["host"].deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        manager.stop()
        win32api.SetCursorPos(cursor)


def assert_membership(screens, windows) -> None:
    for hwnd in windows:
        actual = MonitorFromWindow(hwnd, 2)
        for screen in screens:
            assert (hwnd in screen["tabs"].window_buttons) == (actual == screen["monitor"])


def test_initial_population_and_same_application(monitors):
    screens, windows, manager = monitors
    wait_for(lambda: all(hwnd in screens[index]["tabs"].window_buttons for index, hwnd in enumerate(windows)),
             "初始窗口没有显示在所属屏幕")
    assert_membership(screens, windows)
    assert manager.get_window(windows[0]).process_path == manager.get_window(windows[1]).process_path


def test_real_title_drag_round_trip(monitors):
    screens, windows, manager = monitors
    hwnd = windows[0]
    revision = manager.get_window(hwnd).monitor_revision
    for target in (screens[1], screens[0]):
        drag_title(hwnd, target)
        assert MonitorFromWindow(hwnd, 2) == target["monitor"], (
            win32gui.GetWindowRect(hwnd), target["work"], win32gui.GetForegroundWindow(), win32api.GetCursorPos()
        )
        wait_for(lambda: hwnd in target["tabs"].window_buttons, "标题栏拖动后页签没有跨屏")
        assert MonitorFromWindow(hwnd, 2) == target["monitor"]
        assert_membership(screens, windows)
    assert manager.get_window(hwnd).monitor_revision >= revision + 2


def test_location_events_preserve_geometry_and_deduplicate(monitors):
    screens, windows, manager = monitors
    hwnd = windows[0]
    for target in (screens[1], screens[0], screens[1]):
        move_window(hwnd, target)
        expected = win32gui.GetWindowRect(hwnd)
        wait_for(lambda: hwnd in target["tabs"].window_buttons, "位置事件没有更新归属")
        assert win32gui.GetWindowRect(hwnd) == expected
        assert_membership(screens, windows)
    window = manager.get_window(hwnd)
    revision = window.monitor_revision
    move_window(hwnd, screens[1], 350)
    QTest.qWait(150)
    assert window.monitor_revision == revision
    assert len([tab for tab in screens[1]["tabs"].hwnd_to_widget if tab == hwnd]) == 1


def test_empty_bar_overflow_and_minimize_restore(monitors):
    screens, windows, manager = monitors
    hwnd = windows[0]
    move_window(hwnd, screens[1])
    wait_for(lambda: hwnd not in screens[0]["tabs"].window_buttons, "原屏幕窗口没有移除")
    wait_for(lambda: screens[0]["tabs"].isHidden(), "空列表没有隐藏")
    target = screens[1]["tabs"]
    target.setFixedWidth(50)
    wait_for(lambda: bool(target._hidden_tabs), "溢出列表没有生成")
    win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
    wait_for(lambda: hwnd in target._minimized_hwnds, "最小化状态没有同步")
    assert_membership(screens, windows)
    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    wait_for(lambda: hwnd not in target._minimized_hwnds, "恢复状态没有同步")
    win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
    QTest.qWait(150)
    assert user32.IsZoomed(hwnd)
    assert_membership(screens, windows)
    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    move_window(hwnd, screens[0])
    wait_for(lambda: not screens[0]["tabs"].isHidden(), "窗口返回后空栏没有显示")


def test_stale_click_does_not_move_window(monitors):
    screens, windows, _manager = monitors
    hwnd = windows[0]
    move_window(hwnd, screens[1])
    expected = win32gui.GetWindowRect(hwnd)
    screens[0]["tabs"].bring_to_foreground(hwnd)
    assert win32gui.GetWindowRect(hwnd) == expected
    assert MonitorFromWindow(hwnd, 2) == screens[1]["monitor"]
    assert_membership(screens, windows)


def test_updates_during_local_sort_are_reconciled(monitors):
    screens, windows, _manager = monitors
    source = screens[0]["tabs"]
    source.set_dragging(True)
    move_window(windows[0], screens[1])
    QTest.qWait(150)
    source.set_dragging(False)
    assert_membership(screens, windows)


def test_cancel_title_drag_and_close_pending_window(monitors):
    screens, windows, manager = monitors
    hwnd = windows[0]
    before = win32gui.GetWindowRect(hwnd)
    drag_title(hwnd, screens[1], cancel=True)
    wait_for(lambda: manager.get_window(hwnd).monitor_handle == MonitorFromWindow(hwnd, 2),
             "取消移动后的最终归属没有同步")
    assert win32gui.GetWindowRect(hwnd) == before
    assert_membership(screens, windows)
    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    wait_for(lambda: hwnd not in manager.get_windows(), "关闭窗口仍被服务跟踪")
    wait_for(lambda: all(hwnd not in screen["tabs"].window_buttons for screen in screens), "关闭后页签仍存在")


def test_detach_one_bar_keeps_shared_events(monitors):
    screens, windows, manager = monitors
    screens[0]["tabs"].close()
    assert manager.is_initialized()
    move_window(windows[0], screens[1])
    wait_for(lambda: windows[0] in screens[1]["tabs"].window_buttons, "关闭单个组件后其他屏幕失去事件")


def test_windows_monitor_shortcut(monitors):
    screens, windows, _manager = monitors
    hwnd = windows[0]
    rect = win32gui.GetWindowRect(hwnd)
    win32api.SetCursorPos((rect[0] + 80, rect[1] + 15))
    mouse_button(2)
    mouse_button(4)
    wait_for(lambda: win32gui.GetForegroundWindow() == hwnd, "真实点击没有激活检查窗口")
    before = MonitorFromWindow(hwnd, 2)
    for key in (win32con.VK_LWIN, win32con.VK_LSHIFT, win32con.VK_LEFT):
        key_press(key)
        QTest.qWait(40)
    for key in (win32con.VK_LEFT, win32con.VK_LSHIFT, win32con.VK_LWIN):
        key_press(key, True)
    wait_for(lambda: MonitorFromWindow(hwnd, 2) != before, "系统跨屏快捷键没有移动真实窗口")
    wait_for(lambda: all((hwnd in screen["tabs"].window_buttons) ==
                        (MonitorFromWindow(hwnd, 2) == screen["monitor"]) for screen in screens),
             "系统跨屏快捷键后页签未同步")


def test_monitor_snapshot_is_cached(monitors, tmp_path):
    screens, windows, manager = monitors
    window = manager.get_window(windows[0])
    old_data = window.as_dict()
    move_window(windows[0], screens[1])
    assert window.as_dict()["monitor_handle"] == old_data["monitor_handle"]
    wait_for(lambda: window.monitor_handle == screens[1]["monitor"], "缓存没有由原生事件刷新")
    assert window.monitor_revision > old_data["monitor_revision"]
    result = {"screens": [{"monitor": s["monitor"], "work": s["work"], "scale": s["scale"]}
                          for s in screens], "window": window.as_dict()}
    (tmp_path / "monitor-evidence.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")


def test_hide_show_and_minimized_service_restart(monitors):
    screens, windows, manager = monitors
    hwnd = windows[0]
    win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
    wait_for(lambda: hwnd not in manager.get_windows(), "隐藏窗口没有移除")
    win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
    wait_for(lambda: hwnd in manager.get_windows(), "重新显示窗口没有恢复记录")
    win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
    wait_for(lambda: hwnd in screens[0]["tabs"]._minimized_hwnds, "最小化状态没有同步")
    manager.stop()
    manager.start(int(screens[0]["host"].winId()))
    for screen in screens:
        screen["tabs"].reconcile_windows()
    assert user32.IsIconic(hwnd)
    assert_membership(screens, windows)
    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    wait_for(lambda: hwnd not in screens[0]["tabs"]._minimized_hwnds, "重新枚举后恢复状态未同步")


def test_host_outside_connected_monitors_does_not_raise(monitors):
    screens, windows, manager = monitors
    tabs = screens[0]["tabs"]
    host = screens[0]["host"]
    hwnd = int(host.winId())
    win32gui.SetWindowPos(hwnd, 0, 50000, 50000, 0, 0, 0x15)
    assert tabs._get_widget_monitor_handle() is None
    assert not tabs._should_show_window(windows[0], manager.get_window(windows[0]).as_dict())
    manager.refresh_window_monitor(windows[0])


def test_stopped_manager_discards_pending_window_updates(monitors):
    _screens, windows, manager = monitors
    manager._debounce_update(windows[0], 50)
    manager._schedule_window_update(windows[0])
    manager._try_add_window_delayed(windows[1], 50)
    manager.stop()
    QTest.qWait(150)
    manager._update_window(windows[0])
    assert not manager.is_initialized()
    assert not manager.get_windows()
    assert not manager._pending_updates and not manager._pending_monitors


def test_window_move_closes_source_context_menu(monitors):
    screens, windows, _manager = monitors
    hwnd = windows[0]
    source = screens[0]["tabs"]
    source._show_context_menu(hwnd, source.mapToGlobal(QPoint(20, 20)))
    menu = source._window_context_menu
    assert menu is not None and menu.isVisible()
    move_window(hwnd, screens[1])
    wait_for(lambda: hwnd not in source.window_buttons, "跨屏后原页签没有移除")
    assert not menu.isVisible()
