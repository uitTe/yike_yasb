"""通过 Windows Shell 读取桌面根项目并监听内容变化。"""

import ctypes as ct
import threading
import time

import pythoncom
from comtypes import GUID
from comtypes.client import CreateObject
from PyQt6.QtCore import QThread, pyqtSignal
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer
from win32com.shell import shell, shellcon

from core.desktop.models import DesktopSnapshot, ShellDesktopItem
from core.desktop.shell.known_folders import FOLDERID_Desktop, FOLDERID_PublicDesktop, known_folder
from core.desktop.shell.view_interfaces import IFolderView, IServiceProvider, IShellBrowser
from core.desktop.tidy.classify import group_items
from core.utils.win32.bindings.ole32 import ole32


def read_desktop_items() -> tuple[ShellDesktopItem, ...]:
    pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
    desktop = dispatch = browser = view = None
    try:
        desktop = shell.SHGetDesktopFolder()
        dispatch = CreateObject("Shell.Application", dynamic=True).Windows().FindWindowSW(0, 0, 8, 0, 1)
        browser = dispatch._comobj.QueryInterface(IServiceProvider).QueryService(
            ct.byref(GUID(str(shell.SID_STopLevelBrowser))), ct.byref(IShellBrowser._iid_)
        ).QueryInterface(IShellBrowser)
        view = browser.QueryActiveShellView().QueryInterface(IFolderView)
        mask = shellcon.SFGAO_FILESYSTEM | shellcon.SFGAO_FOLDER | shellcon.SFGAO_LINK
        items = []
        for index in range(view.ItemCount(2)):
            address = view.Item(index)
            try:
                pidl = shell.AddressAsPIDL(address)
            finally:
                ole32.CoTaskMemFree(address)
            items.append(ShellDesktopItem(
                pidl=tuple(pidl),
                name=desktop.GetDisplayNameOf(pidl, shellcon.SHGDN_NORMAL),
                parsing_name=desktop.GetDisplayNameOf(pidl, shellcon.SHGDN_FORPARSING),
                attributes=desktop.GetAttributesOf((pidl,), mask),
            ))
        return tuple(items)
    finally:
        view = browser = dispatch = desktop = None
        pythoncom.CoUninitialize()


class _Changed(FileSystemEventHandler):
    def __init__(self, owner):
        self.owner = owner

    def on_any_event(self, event):
        if event.event_type in ("created", "deleted", "moved"):
            self.owner.request_scan(delayed=True)


class DesktopIndex(QThread):
    changed = pyqtSignal(object)
    failed = pyqtSignal(object)

    def __init__(self, read_items=read_desktop_items):
        super().__init__()
        self._read_items = read_items
        self._condition = threading.Condition()
        self._requested = True
        self._event_due = None
        self._stopping = False
        self._version = 0
        self._request_id = 0
        self.observer = Observer()
        self._handler = _Changed(self)

    def request_scan(self, *, delayed=False) -> int:
        with self._condition:
            if delayed:
                if self._event_due is None:
                    self._event_due = time.monotonic() + 0.2
            else:
                self._request_id += 1
                self._requested = True
            self._condition.notify()
            return self._request_id

    def scan(self) -> DesktopSnapshot:
        if self.isRunning() and QThread.currentThread() != self:
            raise RuntimeError("运行中的桌面索引只能由所属线程读取。")
        with self._condition:
            request_id = self._request_id
        items = self._read_items()
        groups = group_items(items)
        self._version += 1
        return DesktopSnapshot(self._version, items, groups, request_id)

    def run(self) -> None:
        try:
            roots = {known_folder(FOLDERID_Desktop), known_folder(FOLDERID_PublicDesktop)}
            for root in roots:
                self.observer.schedule(self._handler, str(root), recursive=False)
            self.observer.start()
            next_reconcile = time.monotonic() + 30
            while True:
                with self._condition:
                    while not self._stopping:
                        now = time.monotonic()
                        if self._requested or now >= next_reconcile or (self._event_due is not None and now >= self._event_due):
                            break
                        deadline = min(next_reconcile, self._event_due) if self._event_due is not None else next_reconcile
                        self._condition.wait(max(0, deadline - now))
                    if self._stopping:
                        return
                    self._requested = False
                    self._event_due = None
                    if time.monotonic() >= next_reconcile:
                        next_reconcile = time.monotonic() + 30
                self.changed.emit(self.scan())
        except BaseException as error:
            self.failed.emit(error)
        finally:
            self.observer.stop()
            if self.observer.ident is not None:
                self.observer.join(timeout=5)
                if self.observer.is_alive():
                    self.failed.emit(TimeoutError("桌面内容监听线程尚未结束。"))

    def stop(self) -> None:
        if QThread.currentThread() == self:
            raise RuntimeError("桌面索引不能在所属线程等待自身退出。")
        with self._condition:
            self._stopping = True
            self._condition.notify()
        if not self.wait(5000):
            raise TimeoutError("桌面根项目读取线程尚未结束。")
