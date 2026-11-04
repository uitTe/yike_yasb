import json
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future

from core.cli.pipe import (
    BUFSIZE,
    CLI_SERVER_PIPE_NAME,
    LOG_SERVER_PIPE_NAME,
    connect_pipe,
    read_message,
    read_pipe,
    write_message,
    write_pipe,
)
from core.log import CLI_LOG_DATETIME, CLI_LOG_FORMAT, ColoredFormatter
from core.utils.win32.bindings.kernel32 import (
    CloseHandle,
    CreateNamedPipe,
    DisconnectNamedPipe,
    GetLastError,
)
from core.utils.win32.constants import (
    FILE_FLAG_OVERLAPPED,
    INVALID_HANDLE_VALUE,
    PIPE_ACCESS_DUPLEX,
    PIPE_READMODE_MESSAGE,
    PIPE_TYPE_MESSAGE,
    PIPE_WAIT,
)
from settings import CLI_VERSION

logger = logging.getLogger("cli_server")


class PipeLogHandler(logging.Handler):
    """Custom logging handler to write log messages to a pipe"""

    def __init__(self, pipe_handle: int, stop_event):
        super().__init__()
        self.pipe_handle = pipe_handle
        self.stop_event = stop_event

    def emit(self, record: logging.LogRecord):
        """Emit a log record to the pipe"""
        # NOTE: Do not use logging prints here as it will create an infinite loop
        try:
            fmt = self.format(record)
            msg = json.dumps({"type": "DATA", "data": fmt}).encode("utf-8") + b"\0"
            success = write_pipe(self.pipe_handle, msg, self.stop_event)
            if not success:
                print(f"PipeLogHandler emit failed. Err: {GetLastError()}")
        except OSError as e:
            print(f"PipeLogHandler emit failed: {e}")


class LogPipeServer:
    """
    Dedicated server for handling logging connections.
    This runs in its own thread to avoid blocking the main command pipe.
    """

    def __init__(self):
        self.stop_event = threading.Event()
        self.log_pipe_handle: int | None = None
        self.server_thread = None
        self.error = None
        self._handle = None
        self._ready = threading.Event()

    def start(self):
        """Start the logging pipe server"""
        self.stop_event.clear()
        self.server_thread = threading.Thread(target=self._run_server, daemon=True)
        self.server_thread.name = "LogPipeServer"
        self.server_thread.start()
        if not self._ready.wait(5):
            raise TimeoutError("日志管道尚未完成启动。")
        if self.error is not None:
            raise RuntimeError("日志管道启动失败。") from self.error
        logger.info("Log pipe server started")

    def stop(self):
        """Stop the logging pipe server"""
        self.stop_event.set()
        if self.server_thread and self.server_thread.is_alive():
            self.server_thread.join(timeout=5)
            if self.server_thread.is_alive():
                raise TimeoutError("日志管道线程尚未结束。")
        logger.info("Log pipe server stopped")
        if self.error is not None:
            raise RuntimeError("日志管道线程异常结束。") from self.error

    def _run_server(self):
        try:
            self._serve()
        except BaseException as error:
            self.error = error
            self._ready.set()
            raise
        finally:
            if self._handle is not None:
                DisconnectNamedPipe(self._handle)
                CloseHandle(self._handle)
                self._handle = None

    def _serve(self):
        """Run the logging pipe server loop"""
        while not self.stop_event.is_set():
            # Create a new pipe
            handle = CreateNamedPipe(
                LOG_SERVER_PIPE_NAME,
                PIPE_ACCESS_DUPLEX | FILE_FLAG_OVERLAPPED,
                PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_WAIT,
                10,
                BUFSIZE,
                BUFSIZE,
                0,
                None,
            )

            # Check the handle
            if handle == INVALID_HANDLE_VALUE:
                raise OSError(GetLastError(), "日志管道创建失败。")
            self._handle = handle
            self._ready.set()

            # Wait for a client to connect
            if not connect_pipe(handle, self.stop_event):
                DisconnectNamedPipe(handle)
                CloseHandle(handle)
                self._handle = None
                break

            logger.debug("Log pipe server client connected")

            root_logger = logging.getLogger()
            handler = PipeLogHandler(handle, self.stop_event)
            handler.setLevel(root_logger.handlers[0].level if root_logger.handlers else logging.INFO)
            formatter = ColoredFormatter(CLI_LOG_FORMAT, datefmt=CLI_LOG_DATETIME)
            handler.setFormatter(formatter)
            root_logger.addHandler(handler)

            while True:
                msg = read_message(handle, stop_event=self.stop_event)
                if msg is None:
                    logger.info("Client disconnected or read error. Err: %s", GetLastError())
                    time.sleep(0.1)
                    break

                if msg and msg.get("type") == "PING":
                    if not write_message(handle, {"type": "PONG"}, stop_event=self.stop_event):
                        logger.error("Write pong failed. Err: %s", GetLastError())
                        time.sleep(0.1)
                        break
                    time.sleep(1)

            DisconnectNamedPipe(handle)
            CloseHandle(handle)
            self._handle = None
            root_logger.removeHandler(handler)
            logger.debug("Log pipe server client disconnected")


class CliPipeHandler:
    """
    Handles named pipe communication for CLI commands.
    Creates a server that listens for commands and executes them via the provided callback.
    """

    def __init__(self, cli_command: Callable[..., object]):
        """
        Initialize the pipe handler.

        Args:
            cli_command: Callback function to execute received commands
        """
        self.cli_command = cli_command
        self.server_thread = None
        self.error = None
        self._handle = None
        self._ready = threading.Event()
        self.stop_event = threading.Event()
        self.log_server = LogPipeServer()

    def start_cli_pipe_server(self):
        """
        Start the Named Pipe server to listen for incoming commands.
        """
        self.stop_event.clear()
        self.server_thread = threading.Thread(target=self._run_server, daemon=True)
        self.server_thread.name = "CLIPipeServer"
        self.server_thread.start()
        self.log_server.start()
        if not self._ready.wait(5):
            raise TimeoutError("CLI 管道尚未完成启动。")
        if self.error is not None:
            raise RuntimeError("CLI 管道启动失败。") from self.error

    def stop_cli_pipe_server(self):
        """等待管道及日志线程退出，并核对实际线程结果。"""
        self.stop_event.set()
        self.log_server.stop()
        if self.server_thread is not None:
            self.server_thread.join(timeout=5)
            if self.server_thread.is_alive():
                raise TimeoutError("CLI 管道线程尚未结束。")
        logger.debug("CLI server stopped")
        if self.error is not None:
            raise RuntimeError("CLI 管道线程异常结束。") from self.error

    def _run_server(self):
        try:
            self._serve()
        except BaseException as error:
            self.error = error
            self._ready.set()
            raise
        finally:
            if self._handle is not None:
                DisconnectNamedPipe(self._handle)
                CloseHandle(self._handle)
                self._handle = None

    def _serve(self):
        """Internal method to run the server loop"""
        logger.info("CLI server started v%s", CLI_VERSION)

        while not self.stop_event.is_set():
            handle = CreateNamedPipe(
                CLI_SERVER_PIPE_NAME,
                PIPE_ACCESS_DUPLEX | FILE_FLAG_OVERLAPPED,
                PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_WAIT,
                10,
                BUFSIZE,
                BUFSIZE,
                0,
                None,
            )
            if handle == INVALID_HANDLE_VALUE:
                raise OSError(GetLastError(), "CLI 管道创建失败。")
            self._handle = handle
            self._ready.set()

            # Wait for a client to connect
            if not connect_pipe(handle, self.stop_event):
                DisconnectNamedPipe(handle)
                CloseHandle(handle)
                self._handle = None
                break

            self._handle_client_connection(handle)
            DisconnectNamedPipe(handle)
            CloseHandle(handle)
            self._handle = None

    def _handle_client_connection(self, pipe: int):
        """Handle a client connection and process commands"""
        success, data = read_pipe(pipe, self.stop_event)
        if not success or len(data) == 0:
            logger.info("CLI client disconnected or read error. Err: %s", GetLastError())
            return None

        full_command = data.decode("utf-8").strip()
        # Get just the base command for comparison
        command = full_command.split()[0].lower() if full_command else ""

        logger.info("CLI server received command: %s", full_command)

        if command in ("stop", "reload"):
            reply, delivered = Future(), threading.Event()
            self.cli_command(full_command, reply=(reply, delivered))
            try:
                response = reply.result()
                if not write_pipe(pipe, json.dumps(response).encode(), self.stop_event):
                    raise OSError("CLI 控制结果发送失败。")
                if response.get("error") is None:
                    self.stop_event.set()
            finally:
                delivered.set()
        elif command in ["show-bar", "hide-bar", "toggle-bar", "desktop-new-box", "desktop-arrange"]:
            success = write_pipe(pipe, b"ACK", self.stop_event)
            if not success:
                logger.error("Write ACK failed. Err: %s", GetLastError())
                return None

            # Execute command
            self.cli_command(full_command)
        else:
            write_pipe(pipe, b"CLI Unknown Command", self.stop_event)
