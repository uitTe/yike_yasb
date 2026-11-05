"""使用真实 FlashWindowEx 请求核对页签闪烁、颜色和分屏归属。"""

from pathlib import Path

import win32api
import win32con
import win32gui
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QPushButton

from core.utils.css_processor import CSSProcessor
from tests.widgets.test_taskbar_monitors import (
    monitors as monitors,
)
from tests.widgets.test_taskbar_monitors import mouse_button, move_window, wait_for


def activate_window(hwnd: int) -> None:
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    win32api.SetCursorPos(((left + right) // 2, (top + bottom) // 2))
    mouse_button(2)
    mouse_button(4)
    wait_for(lambda: win32gui.GetForegroundWindow() == hwnd, "真实鼠标输入没有激活窗口")


def request_attention(hwnd: int) -> None:
    win32gui.FlashWindowEx(hwnd, 2 | 12, 0, 1000)


def stop_attention(hwnd: int) -> None:
    win32gui.FlashWindowEx(hwnd, 0, 0, 0)


def apply_style(screens) -> None:
    stylesheet = CSSProcessor(str(Path(__file__).parents[2] / "src/defaults/styles.css")).process()
    for screen in screens:
        screen["tabs"].setStyleSheet(stylesheet)
    QTest.qWait(80)


def test_native_attention_blinks_with_matching_style_and_clears_on_focus(monitors):
    screens, windows, manager = monitors
    apply_style(screens)
    hwnd = windows[0]
    tabs = screens[0]["tabs"]
    activate_window(windows[1])
    button = tabs.hwnd_to_widget[hwnd]
    wait_for(lambda: button.height() > 0, "页签布局没有完成")
    before = button.geometry()
    request_attention(hwnd)
    wait_for(lambda: manager.get_window(hwnd).is_flashing, "FlashWindowEx 没有产生窗口注意事件")
    wait_for(lambda: "flashing" in button.property("class"), "页签没有进入闪烁状态")
    assert hwnd in tabs._flash_timers
    assert hwnd not in screens[1]["tabs"].hwnd_to_widget
    image = button.grab().toImage()
    assert image.pixelColor(30, 7).getRgb() == (61, 53, 41, 255)
    assert image.pixelColor(button.width() // 2, 3).getRgb() == (215, 174, 100, 255)
    wait_for(lambda: "flashing" not in button.property("class"), "页签闪烁没有切换到普通状态", timeout=2)
    assert button.geometry() == before
    wait_for(lambda: "flashing" in button.property("class"), "页签闪烁没有再次亮起", timeout=2)
    activate_window(hwnd)
    wait_for(lambda: not manager.get_window(hwnd).is_flashing, "激活窗口后提醒没有解除")
    assert hwnd not in tabs._flash_timers
    assert "flashing" not in button.property("class")
    stop_attention(hwnd)


def test_hidden_attention_marks_overflow_and_keeps_menu_row_highlighted(monitors):
    screens, windows, manager = monitors
    apply_style(screens)
    hwnd = windows[0]
    tabs = screens[0]["tabs"]
    tabs.setFixedWidth(50)
    wait_for(lambda: tabs.hwnd_to_widget[hwnd] in tabs._hidden_tabs, "检查窗口没有进入溢出列表")
    activate_window(windows[1])
    request_attention(hwnd)
    wait_for(lambda: "flashing" in tabs._tab_overflow.property("class"), "隐藏窗口没有提示溢出入口")
    tabs._show_tab_overflow()
    assert tabs._tab_menu.isVisible()
    action = next(action for action in tabs._tab_menu.actions() if action.data() == hwnd)
    application = next(button for button in action.defaultWidget().findChildren(QPushButton)
                       if "tab-overflow-application" in button.property("class"))
    assert "flashing" in application.property("class")
    wait_for(lambda: "flashing" not in tabs._tab_overflow.property("class"), "溢出入口没有跟随闪烁", timeout=2)
    assert "flashing" in application.property("class")
    tabs._tab_menu.hide()
    activate_window(hwnd)
    wait_for(lambda: not manager.get_window(hwnd).is_flashing, "激活隐藏窗口后注意状态没有清除")
    assert "flashing" not in tabs._tab_overflow.property("class")
    stop_attention(hwnd)


def test_pending_attention_moves_between_screens_and_stops_when_window_closes(monitors):
    screens, windows, manager = monitors
    hwnd = windows[0]
    activate_window(windows[1])
    request_attention(hwnd)
    wait_for(lambda: hwnd in screens[0]["tabs"]._flash_timers, "原屏幕没有开始闪烁")
    move_window(hwnd, screens[1])
    wait_for(lambda: hwnd in screens[1]["tabs"]._flash_timers, "跨屏后目标页签没有继续提醒")
    assert manager.get_window(hwnd).is_flashing
    assert hwnd not in screens[0]["tabs"]._flash_timers
    stop_attention(hwnd)
    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    wait_for(lambda: hwnd not in manager.get_windows(), "窗口关闭后记录没有清理")
    assert all(hwnd not in screen["tabs"]._flash_timers for screen in screens)


def test_attention_settles_after_ten_seconds_and_does_not_restart(monitors):
    screens, windows, manager = monitors
    hwnd = windows[0]
    tabs = screens[0]["tabs"]
    activate_window(windows[1])
    request_attention(hwnd)
    wait_for(lambda: hwnd in tabs._flash_timers, "页签没有开始闪烁")
    stop_attention(hwnd)
    wait_for(lambda: hwnd not in tabs._flash_timers, "十秒后闪烁没有停止", timeout=12)
    button = tabs.hwnd_to_widget[hwnd]
    assert button.blinked
    assert "flashing" in button.property("class")
    win32gui.SetWindowText(hwnd, "YASB 待处理提醒")
    QTest.qWait(200)
    assert hwnd not in tabs._flash_timers
    assert manager.get_window(hwnd).is_flashing
    activate_window(hwnd)
    wait_for(lambda: not manager.get_window(hwnd).is_flashing, "处理窗口后提醒没有解除")
    assert not button.blinked
