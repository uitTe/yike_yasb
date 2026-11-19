"""在 Explorer 原生项目列表中排除盒子项目，并读取完整桌面内容。"""

import asyncio
import base64
import ctypes as ct
import json
import logging
import mmap
import os
import sys
import threading
import time
from ctypes.wintypes import HHOOK, HMODULE
from pathlib import Path

import win32process
from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from win32com.shell import shell

from core.desktop.models import ShellDesktopItem
from core.desktop.shell.background_menu import DesktopBackgroundMenu
from core.desktop.shell.identity import OwnedHandle
from core.utils.win32.bindings.kernel32 import kernel32 as k
from core.utils.win32.bindings.user32 import PostMessage
from core.utils.win32.constants import SYNCHRONIZE, WAIT_OBJECT_0, WAIT_TIMEOUT
from core.utils.win32.desktop import find_desktop_view

MAGIC = 0x59444631
MAPPING_SIZE = 4 * 1024 * 1024


class Header(ct.Structure):
    _fields_ = [("magic", ct.c_ulong), ("command", ct.c_ulong), ("sequence", ct.c_ulong),
                ("bytes", ct.c_ulong), ("result", ct.c_long), ("done", ct.c_long),
                ("failure", ct.c_long), ("reserved", ct.c_ulong)]


user = ct.WinDLL("user32", use_last_error=True)
user.SetWindowsHookExW.argtypes = [ct.c_int, ct.c_void_p, HMODULE, ct.c_ulong]
user.SetWindowsHookExW.restype = HHOOK
user.UnhookWindowsHookEx.argtypes = [HHOOK]
user.UnhookWindowsHookEx.restype = ct.c_int
user.RegisterWindowMessageW.argtypes = [ct.c_wchar_p]
user.RegisterWindowMessageW.restype = ct.c_uint
kernel = ct.WinDLL("kernel32", use_last_error=True)
kernel.FreeLibrary.argtypes = [HMODULE]
kernel.FreeLibrary.restype = ct.c_int


def check_hresult(result):
    if result & 0xFFFFFFFF in (0x80070015, 0x80010108, 0x80010007, 0x800401FD, 0x800706BA):
        raise ExplorerUnavailableError(f"Explorer 桌面连接尚未就绪：{result & 0xFFFFFFFF:#x}")
    if result < 0:
        raise OSError(f"Explorer 项目显示处理失败：{result & 0xFFFFFFFF:#x}")


class ExplorerUnavailableError(RuntimeError):
    """原 Explorer 进程结束，需要等待新桌面重新建立。"""


class NativeDesktopFilter(QObject):
    failed = pyqtSignal(object)

    def __init__(self, parent=None, *, defer_install=False):
        super().__init__(parent)
        desktop = find_desktop_view()
        if desktop is None:
            raise ExplorerUnavailableError("Explorer 桌面视图不可用。")
        self.window = desktop.view
        thread, process = win32process.GetWindowThreadProcessId(self.window)
        self._explorer = OwnedHandle(k.OpenProcess(SYNCHRONIZE, False, process))
        self._lock = threading.Lock()
        self._sequence = 0
        self._closed = False
        self._detached = False
        self._names = frozenset()
        self.mapping = mmap.mmap(-1, MAPPING_SIZE, tagname=f"Local\\YASB.DesktopFilter.{os.getpid()}")
        self.message = user.RegisterWindowMessageW("YASB.DesktopFilter.Control.v1")
        if not self.message:
            raise ct.WinError(ct.get_last_error())
        library = (Path(sys.executable).parent / "YASBDesktopFilter.dll" if getattr(sys, "frozen", False) else
                   Path(__file__).resolve().parents[4] / "work/desktop-organizer/native-bin/YASBDesktopFilter.dll")
        self.library = ct.WinDLL(str(library.resolve(strict=True)))
        self.library.DesktopFilterRemoveMenu.argtypes = [ct.c_ulong]
        self.library.DesktopFilterRemoveMenu.restype = ct.c_long
        self._thread = thread
        self._poll = QTimer(self)
        self._poll.setInterval(250)
        self._poll.timeout.connect(self._check_failure)
        if not defer_install:
            self._install()
            self._poll.start()

    def _install(self):
        hook = user.SetWindowsHookExW(3, ct.cast(self.library.DesktopFilterProc, ct.c_void_p), self.library._handle,
                                     self._thread)
        if not hook:
            raise ct.WinError(ct.get_last_error())
        try:
            self._request(1)
        finally:
            ct.set_last_error(0)
            unhooked = user.UnhookWindowsHookEx(hook)
            error_code = ct.get_last_error()
            if not unhooked and not self._explorer_exited():
                error = ct.WinError(error_code or 1404)
                if sys.exception() is None:
                    raise error
                logging.warning("原生桌面初始化失败后无法注销钩子：%s", error)

    @classmethod
    async def create(cls, parent=None):
        native = cls(parent, defer_install=True)
        try:
            await asyncio.to_thread(native._install)
        except Exception:
            try:
                native.close()
            except Exception:
                logging.exception("释放未完成初始化的桌面显示模块失败。")
            else:
                native.deleteLater()
            raise
        native._poll.start()
        return native

    def _explorer_exited(self):
        result = k.WaitForSingleObject(self._explorer.value, 0)
        if result not in (WAIT_OBJECT_0, WAIT_TIMEOUT):
            raise ct.WinError(ct.get_last_error())
        return result == WAIT_OBJECT_0

    def _request(self, command, value=None):
        payload = "" if value is None else json.dumps(value, ensure_ascii=False)
        data = payload.encode("utf-16-le")
        if len(data) > MAPPING_SIZE - ct.sizeof(Header):
            raise ValueError("桌面项目列表超出原生显示模块的消息容量。")
        with self._lock:
            if self._closed:
                raise RuntimeError("桌面显示模块已经关闭。")
            self._sequence += 1
            failure = Header.from_buffer_copy(self.mapping[:ct.sizeof(Header)]).failure
            if command != 4:
                check_hresult(failure)
            header = Header(magic=MAGIC, command=command, sequence=self._sequence, bytes=len(data))
            self.mapping[:ct.sizeof(Header)] = bytes(header)
            self.mapping[ct.sizeof(Header):ct.sizeof(Header) + len(data)] = data
            if not self._explorer_exited():
                if not PostMessage(self.window, self.message, os.getpid(), self._sequence << 8 | command):
                    error = ct.get_last_error()
                    if not self._explorer_exited():
                        raise ct.WinError(error)
            deadline = time.monotonic() + (15 if command == 1 else 3)
            while not self._explorer_exited():
                response = Header.from_buffer_copy(self.mapping[:ct.sizeof(Header)])
                if response.done:
                    if response.sequence != self._sequence or response.magic != MAGIC:
                        raise ValueError("Explorer 返回的桌面显示消息身份无效。")
                    if command == 1 and response.result < 0:
                        self._detached = True
                    check_hresult(response.result)
                    if response.bytes > MAPPING_SIZE - ct.sizeof(Header) or response.bytes % 2:
                        raise ValueError("Explorer 返回的桌面显示消息长度无效。")
                    raw = self.mapping[ct.sizeof(Header):ct.sizeof(Header) + response.bytes]
                    return json.loads(raw.decode("utf-16-le")) if raw else None
                if time.monotonic() >= deadline:
                    raise TimeoutError("Explorer 尚未完成桌面项目显示处理。")
                time.sleep(0.005)
            if command != 4:
                raise ExplorerUnavailableError("Explorer 进程已经结束，桌面显示模块不可用。")

    def read_items(self):
        return tuple(ShellDesktopItem(pidl=tuple(shell.StringAsPIDL(base64.b64decode(item["pidl"], validate=True))),
                                      name=item["name"], parsing_name=item["parsing_name"], attributes=item["attributes"])
                     for item in self._request(3))

    def exclude(self, items):
        names = frozenset(item.parsing_name for item in items)
        if names != self._names:
            self._request(2, sorted(names))
            self._names = names

    def install_background_menu(self, commands):
        registered = self._request(6, commands)
        expected = [{"owner": os.getpid(), "path": f"{DesktopBackgroundMenu.root}\\{verb}"}
                    for verb, _label, _action in DesktopBackgroundMenu.verbs]
        if registered != expected:
            raise ValueError(f"Explorer 返回的桌面菜单注册确认无效：{registered}")

    def _check_failure(self):
        if self._explorer_exited():
            self._poll.stop()
            self.failed.emit(ExplorerUnavailableError("Explorer 进程已经结束，正在等待桌面恢复。"))
            return
        failure = Header.from_buffer_copy(self.mapping[:ct.sizeof(Header)]).failure
        if failure < 0:
            self._poll.stop()
            self.failed.emit(OSError(f"Explorer 项目显示处理失败：{failure & 0xFFFFFFFF:#x}"))

    def close(self):
        if self._closed:
            return
        self._poll.stop()
        if not self._detached:
            self._request(4)
            self._detached = True
        check_hresult(self.library.DesktopFilterRemoveMenu(os.getpid()))
        self.mapping.close()
        self._explorer.close()
        if not kernel.FreeLibrary(self.library._handle):
            raise ct.WinError(ct.get_last_error())
        self._closed = True
