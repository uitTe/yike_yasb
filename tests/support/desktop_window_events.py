"""记录实际窗口的显示、隐藏与销毁事件。"""

import ctypes as ct
import os
from ctypes.wintypes import DWORD, HANDLE, HWND, LONG

PROC = ct.WINFUNCTYPE(None, HANDLE, DWORD, HWND, LONG, LONG, DWORD, DWORD)
user32 = ct.WinDLL("user32", use_last_error=True)
user32.SetWinEventHook.argtypes = [DWORD, DWORD, HANDLE, PROC, DWORD, DWORD, DWORD]
user32.SetWinEventHook.restype = HANDLE
user32.UnhookWinEvent.argtypes, user32.UnhookWinEvent.restype = [HANDLE], ct.c_int


class WindowEvents:
    def __init__(self, windows, *, pid=None):
        self.windows = set(windows)
        self.events = []
        self.callback = PROC(self._event)
        self.hook = user32.SetWinEventHook(0x8001, 0x8003, None, self.callback, pid or os.getpid(), 0, 0)
        if not self.hook:
            raise ct.WinError(ct.get_last_error())

    def _event(self, hook, event, window, object_id, child, thread, timestamp):
        if window in self.windows and object_id == 0:
            self.events.append((event, window, timestamp))

    def close(self):
        if self.hook:
            if not user32.UnhookWinEvent(self.hook):
                raise ct.WinError(ct.get_last_error())
            self.hook = None
