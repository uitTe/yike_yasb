import asyncio
import logging
import os
import signal
import sys
from pathlib import Path
from sys import argv
from types import FrameType, TracebackType

import pywintypes
import qasync  # pyright: ignore[reportMissingTypeStubs]

from core.application import YASBApplication
from core.bar_manager import BarManager
from core.config import get_config_dir, get_runtime_config_async, get_stylesheet
from core.desktop.manager import DesktopManager
from core.desktop.restart_supervisor import notify_ready, register_startup, unfinished_restarts
from core.desktop.shutdown import ControlAction, ShutdownCoordinator
from core.events.service import EventService
from core.log import enable_debug_logging, init_logger
from core.tray import SystemTrayManager
from core.utils.controller import start_cli_server
from core.utils.process import start_independent_process
from core.utils.single_instance import single_instance_lock
from core.utils.system_colors import SystemColorsService
from core.utils.win32.bindings.user32 import GetShellWindow, get_window_thread_process_id
from core.watcher import create_observer
from env import load_env, set_font_engine
from settings import DEFAULT_DESKTOP_DATA_DIRECTORY, IS_FROZEN


def exception_hook(_exctype: type, value: BaseException, _traceback: TracebackType | None):
    """运行期间隔离系统操作异常，保留事件订阅和其他组件。"""
    logging.error("Unhandled exception", exc_info=(_exctype, value, _traceback))
    app = YASBApplication.instance()
    if isinstance(app, YASBApplication) and app.loop is not None and app.shutdown_coordinator is not None:
        coordinator = app.shutdown_coordinator
        if isinstance(value, (OSError, pywintypes.error)) and coordinator.state == "RUNNING" and coordinator.startup_done.is_set():
            logging.warning("系统操作失败，当前回调已终止，YASB 继续运行。")
            return
        if coordinator.state != "STOPPED":
            EventService().clear()
            app.exit_code = 1
            from core.utils.controller import exit_application

            exit_application("未处理异常触发统一停止。")
            return
    EventService().clear()
    sys.exit(1)


def main():
    """Main entry point"""
    app = YASBApplication(argv)

    loop = qasync.QEventLoop(app)
    try:
        loop.run_until_complete(main_async(app))  # pyright: ignore[reportUnknownMemberType]
    finally:
        loop.close()
    return app.exit_code


async def main_async(app: YASBApplication):
    """
    Async entry point
    Required for qasync to work properly
    """
    # Event to signal application shutdown
    app_close_event = asyncio.Event()

    # Assign the loop and close event to the app instance
    # This allows the controller to close the app gracefully from another thread
    app.loop = asyncio.get_running_loop()
    app.close_event = app_close_event
    if "--restart-ticket" in sys.argv:
        await asyncio.to_thread(register_startup, Path(sys.argv[sys.argv.index("--restart-ticket") + 1]))

    # Prevent the app from exiting when closing the dialogs
    app.setQuitOnLastWindowClosed(False)

    def handle_sigint(_signum: int, _frame: FrameType | None) -> None:
        logging.info("KeyboardInterrupt (Ctrl+C) detected. Initiating graceful shutdown...")
        if app.shutdown_coordinator is not None:
            app.loop.create_task(app.shutdown_coordinator.request(ControlAction.EXIT))

    try:
        signal.signal(signal.SIGINT, handle_sigint)
    except ValueError:
        pass

    # Initialize configuration early after the single instance check
    config, desktop_config = await get_runtime_config_async()
    stylesheet = get_stylesheet()
    if not stylesheet:
        raise RuntimeError("程序样式文件无法加载。")

    if config.debug:
        enable_debug_logging()
        logging.info("Debug mode enabled.")

    # Initialise bars and background event listeners
    manager = BarManager(config, stylesheet, desktop_config=desktop_config)
    desktop = DesktopManager(config, desktop_config, manager.services, manager.stylesheet) if desktop_config.enabled else None
    manager.desktop_manager = desktop
    observer = None
    tray_manager = None

    def stop_observer():
        if observer:
            observer.stop()
            observer.join(timeout=5)
            if observer.is_alive():
                raise TimeoutError("配置监听线程尚未结束。")

    app.shutdown_coordinator = ShutdownCoordinator(app, manager, desktop, stop_observer)

    app.shutdown_coordinator.startup_done.clear()

    async def start_runtime():
        nonlocal observer, tray_manager, desktop
        manager.initialize_bars(init=True, start_services=False)
        manager.start_services()
        if desktop is not None:
            try:
                await desktop.prepare()
                await desktop.initialize()
            except Exception:
                logging.exception("桌面整理初始化失败，顶部栏和 Dock 继续运行。")
                await desktop.shutdown()
                manager.desktop_manager = None
                app.shutdown_coordinator.desktop = None
                desktop.deleteLater()
                desktop = None
        # Initialise file watcher if needed
        observer = create_observer(manager) if config.watch_config or config.watch_stylesheet else None
        if observer:
            observer.start()

        # Initialize system colors service
        if config.system_colors:
            SystemColorsService.start_service()

        # Build system tray icon
        if config.show_systray:
            tray_manager = SystemTrayManager(manager)
            tray_manager.show()

        if "--restart-ticket" not in sys.argv:
            issues = await asyncio.to_thread(unfinished_restarts, Path(DEFAULT_DESKTOP_DATA_DIRECTORY))
            for issue in issues:
                logging.error("未完成重载：%s", issue)
            app.shutdown_coordinator.show_restart_issues(issues)

        if "--restart-ticket" in sys.argv:
            ticket = Path(sys.argv[sys.argv.index("--restart-ticket") + 1])
            windows = [int(bar.winId()) for bar in manager.bars]
            if desktop is not None:
                windows.extend(int(host.winId()) for host in desktop.hosts)
            await asyncio.to_thread(notify_ready, ticket,
                                    {"checks": {"transactions": config is not None, "services": manager.services.started,
                                                "hosts": bool(windows),
                                                "views": desktop is None or desktop.ready and all(
                                                    card.view.is_ready for card in desktop.cards.values()),
                                                "index": desktop is None or desktop.index.isRunning() and desktop._index_ready.is_set()},
                                     "desktop_enabled": desktop is not None,
                                     "windows": windows,
                                     "config_root": get_config_dir(),
                                     "data_root": str(desktop.root) if desktop is not None else str(Path(DEFAULT_DESKTOP_DATA_DIRECTORY))})

    try:
        try:
            await start_runtime()
        finally:
            app.shutdown_coordinator.startup_done.set()
        await app_close_event.wait()
    finally:
        if app.shutdown_coordinator.state != "STOPPED":
            await app.shutdown_coordinator.request(ControlAction.EXIT)
            await app_close_event.wait()
        # Cancel async tasks while loop is still running
        current = asyncio.current_task()
        tasks = [t for t in asyncio.all_tasks() if t is not current and not t.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        app.quit()


if __name__ == "__main__":
    if sys.argv[1:] == ["--notification-query"]:
        from notification_helper import main as notification_main

        notification_main()
        raise SystemExit(0)
    if len(sys.argv) == 3 and sys.argv[1] == "--desktop-action":
        from cli import CLIHandler

        command = {"new-box": "desktop-new-box", "arrange": "desktop-arrange"}[sys.argv[2]]
        if CLIHandler().send_command_to_application(command) is None:
            raise RuntimeError("桌面菜单无法连接正在运行的 YASB。")
        raise SystemExit(0)
    if '--desktop-settings' in sys.argv:
        from core.ui.views.preferences import main as preferences_main

        sys.argv = [sys.argv[0], '--desktop']
        raise SystemExit(preferences_main())
    if len(sys.argv) > 1 and sys.argv[1] == "--desktop-restart_supervisor":
        from desktop_helper import main as helper_main

        sys.argv[1] = sys.argv[1].removeprefix("--desktop-")
        raise SystemExit(helper_main())
    init_logger()
    load_env()
    set_font_engine()

    sys.excepthook = exception_hook

    try:
        if IS_FROZEN:
            _, shell_pid = get_window_thread_process_id(GetShellWindow())
            if os.getppid() != shell_pid and "--restart-ticket" not in sys.argv:
                pid = start_independent_process([sys.executable, *sys.argv[1:]])
                logging.info("YASB 已启动独立运行实例，进程编号：%s", pid)
                sys.exit(0)

        # Acquire the single instance lock before doing any heavy initialization
        with single_instance_lock():
            start_cli_server()
            raise SystemExit(main())
    except Exception:
        logging.exception("Exception during application startup")
        sys.exit(1)
