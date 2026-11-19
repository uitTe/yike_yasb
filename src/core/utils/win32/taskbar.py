"""Dock 接管系统任务栏及进程退出后的状态恢复。"""

import ctypes
import logging
import os
import subprocess
import sys
import time
import uuid
from ctypes.wintypes import HANDLE
from pathlib import Path

import pywintypes
from PyQt6.QtCore import QCoreApplication, QObject, QTimer, pyqtSignal

from core.utils.win32.bindings.kernel32 import (
    CloseHandle,
    CreateEvent,
    GetLastError,
    OpenProcess,
    SetEvent,
    WaitForMultipleObjects,
    WaitForSingleObject,
)
from core.utils.win32.bindings.shell32 import SHAppBarMessage
from core.utils.win32.bindings.user32 import (
    FindWindowEx,
    GetClassName,
    GetShellWindow,
    IsWindowVisible,
    ShowWindow,
    get_window_thread_process_id,
    user32,
)
from core.utils.win32.constants import SYNCHRONIZE, WAIT_TIMEOUT
from core.utils.win32.dock import input_desktop_active
from core.utils.win32.structs import APPBARDATA, WINEVENTPROC
from settings import IS_FROZEN, SCRIPT_PATH

TASKBAR_CLASSES = {"Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
TRANSIENT_SHELL_ERRORS = {5, 6, 1400}


def _is_transient_shell_error(error: OSError | pywintypes.error) -> bool:
    return getattr(error, "winerror", None) in TRANSIENT_SHELL_ERRORS


def taskbar_windows() -> list[int]:
    shell = GetShellWindow()
    if not shell:
        return []
    _, shell_pid = get_window_thread_process_id(shell)
    windows: list[int] = []

    for class_name in TASKBAR_CLASSES:
        hwnd = 0
        while hwnd := FindWindowEx(0, hwnd, class_name, None):
            _, pid = get_window_thread_process_id(hwnd)
            if pid == shell_pid:
                windows.append(hwnd)
    return windows


def taskbar_state(state: int | None = None) -> int:
    primary = next((hwnd for hwnd in taskbar_windows() if GetClassName(hwnd) == "Shell_TrayWnd"), 0)
    data = APPBARDATA()
    data.cbSize = ctypes.sizeof(data)
    data.hWnd = primary
    if state is not None and primary:
        data.lParam = state
        SHAppBarMessage(10, data)
    return int(SHAppBarMessage(4, data))


def _event(name: str) -> int:
    handle = CreateEvent(None, True, False, name)
    if not handle:
        raise ctypes.WinError(GetLastError())
    return handle


class WindowsTaskbarController(QObject):
    failed = pyqtSignal(str)

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._process: subprocess.Popen | None = None
        self._ready = 0
        self._stop = 0
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._check_process)

    def start(self) -> bool:
        try:
            name = f"Local\\YASB.Taskbar.{uuid.uuid4()}"
            self._ready = _event(name + ".ready")
            self._stop = _event(name + ".stop")
            command = (
                [str(Path(SCRIPT_PATH) / "yasb_taskbar.exe")]
                if IS_FROZEN
                else [sys.executable, str(Path(SCRIPT_PATH) / "taskbar_guard.py")]
            )
            self._process = subprocess.Popen(
                [*command, str(os.getpid()), name, "--restart-wait"],
                cwd=SCRIPT_PATH,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            process_handle = OpenProcess(SYNCHRONIZE, False, self._process.pid)
            if not process_handle:
                raise ctypes.WinError(GetLastError())
            try:
                result = WaitForMultipleObjects(2, (HANDLE * 2)(self._ready, process_handle), False, 15000)
            finally:
                CloseHandle(process_handle)
            if result != 0:
                raise RuntimeError(f"系统任务栏接管进程未能就绪，等待结果：{result}")
        except (OSError, pywintypes.error, RuntimeError, subprocess.TimeoutExpired) as error:
            logging.exception("系统任务栏接管进程启动失败")
            if self._process is not None and self._process.poll() is None:
                if self._stop and SetEvent(self._stop):
                    try:
                        self._process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        self._process.terminate()
                        self._process.wait(timeout=5)
                else:
                    self._process.terminate()
                    self._process.wait(timeout=5)
            self._process = None
            self._close_handles()
            self.failed.emit(str(error))
            return False
        self._timer.start()
        logging.info("Dock 已接管全部显示器的系统任务栏，恢复进程 PID：%s", self._process.pid)
        return True

    def _check_process(self) -> None:
        if self._process is None:
            return
        code = self._process.poll()
        if code is None:
            return
        message = f"系统任务栏接管进程异常退出：{code}"
        self._timer.stop()
        logging.error(message)
        self._process = None
        self._close_handles()
        self.failed.emit(message)

    def _close_handles(self) -> None:
        for handle in (self._ready, self._stop):
            if handle:
                CloseHandle(handle)
        self._ready = self._stop = 0

    def stop(self) -> None:
        self._timer.stop()
        try:
            if self._process is not None:
                if not SetEvent(self._stop):
                    raise ctypes.WinError(GetLastError())
                code = self._process.wait(timeout=5)
                self._process = None
                if code:
                    logging.error("系统任务栏恢复进程异常退出：%s", code)
                else:
                    logging.info("系统任务栏已恢复接管前的状态")
        finally:
            self._close_handles()


def watch_taskbars(parent_pid: int, name: str) -> int:
    app = QCoreApplication([])
    parent_handle = OpenProcess(SYNCHRONIZE, False, parent_pid)
    if not parent_handle:
        raise ctypes.WinError(GetLastError())
    ready = _event(name + ".ready")
    stop = _event(name + ".stop")
    original_state = taskbar_state()
    visibility: dict[tuple[int, int], bool] = {}
    for hwnd in taskbar_windows():
        _, pid = get_window_thread_process_id(hwnd)
        visibility[hwnd, pid] = IsWindowVisible(hwnd)
    hook = None
    ready_sent = False
    ready_deadline = time.monotonic() + 3

    def sync() -> None:
        windows = taskbar_windows()
        if taskbar_state() & 1 == 0:
            taskbar_state(original_state | 1)
        for hwnd in windows:
            if IsWindowVisible(hwnd):
                ShowWindow(hwnd, 0)

    def tick() -> None:
        nonlocal ready_sent
        result = WaitForMultipleObjects(2, (HANDLE * 2)(parent_handle, stop), False, 0)
        if result in (0, 1):
            app.quit()
        elif result == WAIT_TIMEOUT:
            if not input_desktop_active():
                return
            try:
                sync()
                if not ready_sent:
                    if all(not IsWindowVisible(hwnd) for hwnd in taskbar_windows()):
                        if not SetEvent(ready):
                            raise ctypes.WinError(GetLastError())
                        ready_sent = True
                    elif time.monotonic() >= ready_deadline:
                        raise RuntimeError("系统任务栏窗口隐藏失败")
            except (OSError, pywintypes.error) as error:
                if not _is_transient_shell_error(error):
                    raise
                logging.debug("Explorer 正在切换窗口，稍后重新检查系统任务栏：%s", error)
        else:
            raise ctypes.WinError(GetLastError())

    @WINEVENTPROC
    def on_show(_hook, _event, hwnd, _object_id, _child_id, _thread, _time):
        if not hwnd:
            return
        try:
            if input_desktop_active() and GetClassName(hwnd) in TASKBAR_CLASSES:
                _, pid = get_window_thread_process_id(hwnd)
                _, shell_pid = get_window_thread_process_id(GetShellWindow())
                if pid == shell_pid:
                    ShowWindow(hwnd, 0)
        except (OSError, pywintypes.error) as error:
            if not _is_transient_shell_error(error):
                logging.exception("Explorer 重建期间无法更新系统任务栏窗口")

    def exception_hook(_kind, value, traceback) -> None:
        logging.error("系统任务栏接管失败", exc_info=(type(value), value, traceback))
        app.exit(1)

    sys.excepthook = exception_hook
    timer = QTimer()
    timer.setInterval(100)
    timer.timeout.connect(tick)
    try:
        if not taskbar_windows():
            raise RuntimeError("没有找到 Explorer 的系统任务栏窗口")
        hook = user32.SetWinEventHook(0x8002, 0x8002, 0, on_show, 0, 0, 0)
        if not hook:
            raise ctypes.WinError(GetLastError())
        if input_desktop_active():
            sync()
        if WaitForSingleObject(parent_handle, 0) != WAIT_TIMEOUT:
            return 0
        timer.start()
        return app.exec()
    finally:
        timer.stop()
        if hook:
            user32.UnhookWinEvent(hook)
        # 恢复进程独立存活，父进程被强制结束时仍然执行此处。
        for hwnd in taskbar_windows():
            _, pid = get_window_thread_process_id(hwnd)
            ShowWindow(hwnd, 8 if visibility.get((hwnd, pid), True) else 0)
        taskbar_state(original_state)
        for handle in (parent_handle, ready, stop):
            CloseHandle(handle)
