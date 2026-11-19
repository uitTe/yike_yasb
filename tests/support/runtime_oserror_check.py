"""验证真实 Qt 回调中的无效窗口操作保留运行服务及信号订阅。"""

import asyncio
import ctypes
import sys

import qasync
from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtWidgets import QWidget

from core.application import YASBApplication
from core.bar_manager import BarManager
from core.desktop.shutdown import ControlAction, ShutdownCoordinator
from core.events.service import EventService
from core.utils.win32.bindings.user32 import user32
from core.utils.win32.structs import WINDOWPLACEMENT
from core.validation.bar import BarConfig, BarDimensions
from core.validation.config import YasbConfig
from core.validation.desktop import DesktopConfig
from main import exception_hook


class Heartbeat(QObject):
    received = pyqtSignal()


app = YASBApplication([])
app.setQuitOnLastWindowClosed(False)
loop = qasync.QEventLoop(app)
sys.excepthook = exception_hook


async def check():
    app.loop = asyncio.get_running_loop()
    app.close_event = asyncio.Event()
    config = YasbConfig(
        show_systray=False, watch_config=False, watch_stylesheet=False,
        bars={"recovery-check": BarConfig(dimensions=BarDimensions(width=180, height=20))},
    )
    bars = BarManager(config, ".yasb-bar { background: #202020; }", desktop_config=DesktopConfig(enabled=False))
    app.shutdown_coordinator = ShutdownCoordinator(app, bars, None, lambda: None)
    bars.initialize_bars(init=True, start_services=False)
    bars.start_services()
    receiver = Heartbeat()
    received = []
    receiver.received.connect(lambda: received.append(True))
    events = EventService()
    events.register_event("window-operation-check", receiver.received)
    window = QWidget()
    hwnd = int(window.winId())
    window.destroy()
    assert not user32.IsWindow(hwnd)
    attempts = []

    def stale_window_callback():
        attempts.append(True)
        if len(attempts) % 2:
            placement = WINDOWPLACEMENT(length=ctypes.sizeof(WINDOWPLACEMENT))
            if not user32.GetWindowPlacement(hwnd, ctypes.byref(placement)):
                raise ctypes.WinError(ctypes.get_last_error())
            raise AssertionError("已经销毁的窗口仍能读取位置")
        import win32gui

        win32gui.GetWindowRect(hwnd)
        raise AssertionError("已经销毁的窗口仍能读取位置")

    timer = QTimer()
    timer.timeout.connect(stale_window_callback)
    timer.start(50)
    try:
        await asyncio.sleep(0.3)
        timer.stop()
        assert len(attempts) >= 3
        assert app.shutdown_coordinator.state == "RUNNING" and app.exit_code == 0
        assert bars.bars and all(bar.isVisible() for bar in bars.bars)
        events.emit_event("window-operation-check")
        assert received == [True]
        print(f"runtime_survived={len(attempts)} subscriptions_preserved", flush=True)
    finally:
        timer.stop()
        events.unregister_event("window-operation-check", receiver.received)
        await app.shutdown_coordinator.request(ControlAction.EXIT)


try:
    loop.run_until_complete(check())
finally:
    loop.close()
