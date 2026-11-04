"""使用实际桌面、状态栏窗口及 Windows 桌面对象核对 Dock 定位。"""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import win32api
import win32con
import win32gui
import win32service

from core.bar import Bar
from core.desktop.services import SharedServices
from core.desktop.window.band import HostBand
from core.desktop.window.host import DesktopHost
from core.desktop.window.screenspace import ScreenSpace
from core.utils.win32.bindings.user32 import user32
from core.utils.win32.dock import DockWindowController, input_desktop_active
from core.validation.bar import BarConfig


def test_dock_uses_own_desktop_anchor_and_preserves_order(qapp):
    services = SharedServices()
    band = HostBand()
    host = DesktopHost(ScreenSpace().monitors[0], band, None)
    config = BarConfig(window_flags={"windows_app_bar": False, "always_on_top": False})
    bars = [Bar("dock-native", "dock-native", screen, "", {"left": [], "center": [], "right": []},
                config, services=services) for screen in qapp.screens()]
    controller = DockWindowController(bars, desktop_band=band)
    try:
        host.show()
        for bar in bars:
            bar.show()
        qapp.processEvents()
        band.tick()
        assert controller._lower()
        windows = [int(bar.winId()) for bar in bars]
        expected = [*windows[1:], int(host.winId())]
        assert all(user32.GetWindow(window, 2) == after for window, after in zip(windows, expected, strict=True)), (
            windows, expected, [(window, user32.GetWindow(window, 2), user32.GetWindow(window, 3)) for window in windows])
        assert band.state_correct()
        assert controller._position(bars[0], -1)
        assert win32gui.GetWindowLong(windows[0], -20) & 8
        assert controller._lower()
        assert all(not win32gui.GetWindowLong(window, -20) & 8 for window in windows)
        for _ in range(100):
            assert controller._lower()
            assert all(user32.GetWindow(window, 2) == after for window, after in zip(windows, expected, strict=True))
        assert band.state_correct()
    finally:
        controller.stop()
        for bar in bars:
            bar._shutdown_approved = True
            bar.close()
        host.shutdown()


def test_position_waits_on_noninteractive_desktop(qapp):
    assert input_desktop_active()

    def verify_other_desktop():
        original = win32service.GetThreadDesktop(win32api.GetCurrentThreadId())
        desktop = win32service.CreateDesktop(f"YASB.Dock.{uuid4().hex}", 0, win32con.MAXIMUM_ALLOWED, None)
        window = None
        try:
            desktop.SetThreadDesktop()
            window = win32gui.CreateWindowEx(0x80, "STATIC", "Dock 桌面切换检查", 0x80000000,
                                             0, 0, 1, 1, 0, 0, 0, None)
            assert not input_desktop_active()
            assert not DockWindowController._position_window(window, -1)
            assert not win32gui.GetWindowLong(window, -20) & 8
        finally:
            if window is not None:
                win32gui.DestroyWindow(window)
            original.SetThreadDesktop()
            desktop.CloseDesktop()
        assert input_desktop_active()

    with ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(verify_other_desktop).result(timeout=10)
