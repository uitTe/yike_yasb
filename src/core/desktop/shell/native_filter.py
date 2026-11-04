"""在 Explorer 原生项目列表中排除盒子项目，并读取完整桌面内容。"""

import base64
import ctypes as ct
import json
import mmap
import os
import sys
import threading
import time
from ctypes.wintypes import HHOOK, HMODULE
from pathlib import Path

import win32gui
import win32process
from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from win32com.shell import shell

from core.desktop.models import ShellDesktopItem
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
    if result < 0:
        raise OSError(f"Explorer 项目显示处理失败：{result & 0xFFFFFFFF:#x}")


class NativeDesktopFilter(QObject):
    failed = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        desktop = find_desktop_view()
        if desktop is None:
            raise RuntimeError("Explorer 桌面视图不可用。")
        self.window = desktop.view
        self._lock = threading.Lock()
        self._sequence = 0
        self._closed = False
        self._names = frozenset()
        self.mapping = mmap.mmap(-1, MAPPING_SIZE, tagname=f"Local\\YASB.DesktopFilter.{os.getpid()}")
        self.message = user.RegisterWindowMessageW("YASB.DesktopFilter.Control.v1")
        if not self.message:
            raise ct.WinError(ct.get_last_error())
        library = (Path(sys.executable).parent / "YASBDesktopFilter.dll" if getattr(sys, "frozen", False) else
                   Path(__file__).resolve().parents[4] / "work/desktop-organizer/native-bin/YASBDesktopFilter.dll")
        self.library = ct.WinDLL(str(library.resolve(strict=True)))
        hook = user.SetWindowsHookExW(3, ct.cast(self.library.DesktopFilterProc, ct.c_void_p), self.library._handle,
                                     win32process.GetWindowThreadProcessId(self.window)[0])
        if not hook:
            raise ct.WinError(ct.get_last_error())
        try:
            self._request(1)
        finally:
            if not user.UnhookWindowsHookEx(hook):
                raise ct.WinError(ct.get_last_error())
        self._poll = QTimer(self)
        self._poll.setInterval(250)
        self._poll.timeout.connect(self._check_failure)
        self._poll.start()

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
            win32gui.PostMessage(self.window, self.message, os.getpid(), self._sequence << 8 | command)
            deadline = time.monotonic() + 3
            while True:
                response = Header.from_buffer_copy(self.mapping[:ct.sizeof(Header)])
                if response.done:
                    if response.sequence != self._sequence or response.magic != MAGIC:
                        raise ValueError("Explorer 返回的桌面显示消息身份无效。")
                    check_hresult(response.result)
                    if response.bytes > MAPPING_SIZE - ct.sizeof(Header) or response.bytes % 2:
                        raise ValueError("Explorer 返回的桌面显示消息长度无效。")
                    raw = self.mapping[ct.sizeof(Header):ct.sizeof(Header) + response.bytes]
                    return json.loads(raw.decode("utf-16-le")) if raw else None
                if time.monotonic() >= deadline:
                    raise TimeoutError("Explorer 尚未完成桌面项目显示处理。")
                time.sleep(0.005)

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
        self._request(6, commands)

    def _check_failure(self):
        failure = Header.from_buffer_copy(self.mapping[:ct.sizeof(Header)]).failure
        if failure < 0:
            self._poll.stop()
            self.failed.emit(OSError(f"Explorer 项目显示处理失败：{failure & 0xFFFFFFFF:#x}"))

    def close(self):
        if self._closed:
            return
        self._poll.stop()
        self._request(4)
        self._closed = True
        self.mapping.close()
        if not kernel.FreeLibrary(self.library._handle):
            raise ct.WinError(ct.get_last_error())
