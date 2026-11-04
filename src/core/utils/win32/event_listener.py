import ctypes
import logging
import threading
from ctypes import wintypes

from PyQt6.QtCore import QThread

from core.events.service import EventService
from core.events.win32 import WinEvent
from core.utils.win32.bindings.kernel32 import GetCurrentThreadId
from core.utils.win32.bindings.ole32 import ole32
from core.utils.win32.bindings.user32 import GetForegroundWindow, user32
from core.utils.win32.structs import WINEVENTPROC


class SystemEventListener(QThread):
    def __init__(self):
        super().__init__()
        self._hooks: list[int] = []
        self._event_service = EventService()
        self._win_event_process = WINEVENTPROC(self._event_handler)
        self._stopping = threading.Event()
        self._thread_id = None

    def __str__(self):
        return "Win32 System Event Listener"

    def _event_handler(
        self,
        _win_event_hook: int | None,
        event: int,
        hwnd: int | None,
        _id_object: int,
        _id_child: int,
        _event_thread: int,
        _event_time: int,
    ) -> None:
        if event in WinEvent:
            event_type = WinEvent(event)
            try:
                self._event_service.emit_event(event_type, hwnd, event_type)
            except Exception:
                logging.exception("Failed to emit event %s for %s", event_type, hwnd)

    def _hook_range(self, event_min: int, event_max: int) -> int:
        return user32.SetWinEventHook(
            event_min,
            event_max,
            0,
            self._win_event_process,
            0,
            0,
            WinEvent.WinEventOutOfContext.value,
        )

    def _build_event_hooks(self) -> list[int]:
        skipped = WinEvent.EventObjectLocationChange.value
        for first, last in ((WinEvent.EventMin.value, skipped - 1), (skipped + 1, WinEvent.EventObjectEnd.value)):
            hook = self._hook_range(first, last)
            if not hook:
                raise ctypes.WinError(ctypes.get_last_error())
            self._hooks.append(hook)
        return self._hooks

    def _emit_foreground_window_event(self):
        foreground_event = WinEvent.EventSystemForeground
        foreground_window_hwnd = GetForegroundWindow()

        if foreground_window_hwnd:
            self._event_service.emit_event(foreground_event, foreground_window_hwnd, foreground_event)

    def run(self):
        ole32.CoInitialize(0)
        try:
            msg = wintypes.MSG()
            user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
            self._thread_id = GetCurrentThreadId()
            if self._stopping.is_set():
                return
            self._build_event_hooks()
            self._emit_foreground_window_event()
            while not self._stopping.is_set():
                result = user32.GetMessageW(ctypes.byref(msg), 0, 0, 0)
                if result == -1:
                    raise ctypes.WinError(ctypes.get_last_error())
                if result == 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            for hook in self._hooks:
                if not user32.UnhookWinEvent(hook):
                    raise ctypes.WinError(ctypes.get_last_error())
            self._hooks.clear()
            self._thread_id = None
            ole32.CoUninitialize()

    def stop(self):
        self._stopping.set()
        identifier = self._thread_id
        if identifier is not None and self.isRunning():
            if not user32.PostThreadMessageW(identifier, 0x0012, 0, 0) and not self.wait(1000):
                raise ctypes.WinError(ctypes.get_last_error())
