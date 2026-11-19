"""用原生模块实际返回的错误验证桌面组件停止与主程序隔离。"""

import asyncio
import json
import sys
from pathlib import Path

import qasync
import win32gui

from core.application import YASBApplication
from core.bar_manager import BarManager
from core.desktop.manager import DesktopManager
from core.desktop.shutdown import ControlAction, ShutdownCoordinator
from core.validation.bar import BarAnimation, BarConfig, BarDimensions
from core.validation.config import YasbConfig
from core.validation.desktop import DesktopConfig

output = Path(sys.argv[1]).resolve()
output.mkdir(parents=True, exist_ok=True)
app = YASBApplication([])
app.setQuitOnLastWindowClosed(False)
loop = qasync.QEventLoop(app)


async def check():
    app.loop = asyncio.get_running_loop()
    app.close_event = asyncio.Event()
    config = YasbConfig(
        watch_config=False, watch_stylesheet=False, show_systray=False,
        bars={"isolation-check": BarConfig(dimensions=BarDimensions(width=180, height=20),
                                         animation=BarAnimation(enabled=False))},
    )
    enabled = DesktopConfig(enabled=True)
    style = ".yasb-bar { background: #202020; }"
    bars = BarManager(config, style, desktop_config=enabled)
    desktop = DesktopManager(config, enabled, bars.services, style, data_root=output / "data")
    bars.desktop_manager = desktop
    coordinator = ShutdownCoordinator(app, bars, desktop, lambda: None)
    app.shutdown_coordinator = coordinator
    await desktop.prepare()
    bars.initialize_bars(init=True, start_services=False)
    await desktop.initialize()
    bars.start_services()
    try:
        # 原生协议明确拒绝不支持的命令，由真实模块返回 E_INVALIDARG。
        try:
            desktop.projection._request(255)
        except OSError as error:
            assert "0x80070057" in str(error)
            desktop.projection.failed.emit(error)
        else:
            raise AssertionError("原生模块没有拒绝无效命令")
        assert desktop._failure_task is not None
        await asyncio.wait_for(desktop._failure_task, 20)
        assert coordinator.state == "RUNNING" and not app.close_event.is_set() and app.exit_code == 0
        assert desktop.stopping and desktop.projection is None and desktop.index is None
        assert not desktop.hosts and not desktop.cards
        responses = 0
        for _ in range(20):
            for bar in bars.bars:
                hwnd = int(bar.winId())
                assert win32gui.IsWindow(hwnd) and bar.isVisible()
                win32gui.SendMessageTimeout(hwnd, 0, 0, 0, 2, 1000)
                responses += 1
            await asyncio.sleep(0.05)
        result = {"native_error": "E_INVALIDARG", "desktop_resources_released": True,
                  "main_running": True, "bars": len(bars.bars), "window_responses": responses}
        (output / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result), flush=True)
    finally:
        await coordinator.request(ControlAction.EXIT)
        assert coordinator.state == "STOPPED"


try:
    loop.run_until_complete(check())
finally:
    loop.close()
