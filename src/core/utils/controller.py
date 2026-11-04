import asyncio
import logging

from PyQt6.QtWidgets import QApplication

from core.application import YASBApplication
from core.cli.server import CliPipeHandler
from core.events.service import EventService

_cli_pipe_handler: CliPipeHandler | None = None


def reload_application(msg: str = "Reloading Application..."):
    from core.desktop.shutdown import ControlAction

    logging.info(msg)
    return _request_control(ControlAction.RELOAD)


def exit_application(msg: str = "Exiting Application..."):
    from core.desktop.shutdown import ControlAction

    logging.info(msg)
    return _request_control(ControlAction.EXIT)


def _request_control(action, *, reply=None):
    app = QApplication.instance()
    if not isinstance(app, YASBApplication) or app.loop is None or app.shutdown_coordinator is None:
        raise RuntimeError("应用控制入口尚未就绪。")
    coroutine = app.shutdown_coordinator.request(action, reply=reply)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is app.loop:
        return app.loop.create_task(coroutine)
    return asyncio.run_coroutine_threadsafe(coroutine, app.loop)


def process_cli_command(command: str, *, reply=None):
    """
    Process CLI commands received from the Named Pipe server.
    Args:
        command (str): The command received from the CLI.
    """
    # Parse the command and options

    parts = command.strip().split()
    base_command = parts[0] if parts else ""

    # Extract screen parameter if present
    screen_name = None
    if "--screen" in command:
        screen_name = command.split("--screen", 1)[1].strip()
    elif "-s" in command:
        screen_name = command.split("-s", 1)[1].strip()

    if base_command == "reload":
        from core.desktop.shutdown import ControlAction

        return _request_control(ControlAction.RELOAD, reply=reply)

    elif base_command == "stop":
        from core.desktop.shutdown import ControlAction

        return _request_control(ControlAction.EXIT, reply=reply)

    elif base_command in ["show-bar", "hide-bar", "toggle-bar"]:
        action = base_command.split("-")[0]
        EventService().emit_event("handle_bar_cli", action, screen_name)

    elif base_command in ("desktop-new-box", "desktop-arrange"):
        EventService().emit_event("handle_desktop_cli", base_command)


def start_cli_server():
    handler = CliPipeHandler(process_cli_command)
    handler.start_cli_pipe_server()
    global _cli_pipe_handler
    _cli_pipe_handler = handler


def stop_cli_server():
    global _cli_pipe_handler
    if _cli_pipe_handler is not None:
        _cli_pipe_handler.stop_cli_pipe_server()
        _cli_pipe_handler = None
