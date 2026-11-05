"""在 Qt 内容窗口中承载 Windows Shell 原生文件视图。"""

import ctypes as ct
import threading
import weakref
from ctypes.wintypes import MSG, RECT
from functools import wraps

import pythoncom
import win32gui
from comtypes import GUID, HRESULT, COMObject
from comtypes.hresult import E_FAIL, E_NOTIMPL, E_POINTER, S_FALSE, S_OK
from PyQt6.QtCore import QAbstractNativeEventFilter, QEvent, QPoint, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QCursor
from PyQt6.QtWidgets import QApplication, QToolTip, QWidget
from win32com.shell import shellcon

from core.desktop.models import BoxCategory, BoxViewMode
from core.desktop.shell.appearance import ShellAppearance
from core.desktop.shell.com_interfaces import IShellItem
from core.desktop.shell.identity import checked
from core.desktop.shell.layout_drop import LayoutDropTarget
from core.desktop.shell.view_interfaces import (
    FOLDERSETTINGS,
    SORTCOLUMN,
    IColumnManager,
    ICommDlgBrowser2,
    IFolderView2,
    IShellBrowser,
    IShellFolder,
    IShellView,
)
from core.desktop.style import BOX_BACKGROUND, BOX_FOREGROUND
from core.desktop.tidy.rules import category_for
from core.utils.win32.bindings.ole32 import ole32
from core.utils.win32.bindings.shell32 import shell32
from core.utils.win32.bindings.user32 import user32 as u
from core.utils.win32.bindings.uxtheme import uxtheme
from core.utils.win32.structs import GUID as WinGUID
from core.utils.win32.structs import PROPERTYKEY, SHELLEXECUTEINFO

ole32.OleInitialize.argtypes = [ct.c_void_p]
ole32.OleInitialize.restype = HRESULT
ole32.OleUninitialize.argtypes = []
ole32.OleUninitialize.restype = None
shell32.SHGetDesktopFolder.argtypes = [ct.POINTER(ct.POINTER(IShellFolder))]
shell32.SHGetDesktopFolder.restype = HRESULT
shell32.SHCreateItemWithParent.argtypes = [ct.c_void_p, ct.POINTER(IShellFolder), ct.c_void_p,
                                          ct.POINTER(GUID), ct.POINTER(ct.POINTER(IShellItem))]
shell32.SHCreateItemWithParent.restype = HRESULT

VIEW_FLAGS = 0x1 | 0x200 | 0x800 | 0x10000 | 0x100000 | 0x10000000
HEADER_FLAGS = 0x800000 | 0x1000000
ITEM_NAME = PROPERTYKEY(WinGUID.from_string("B725F130-47EF-101A-A5F1-02608C9EEBAC"), 10)
ITEM_SIZE = PROPERTYKEY(WinGUID.from_string("B725F130-47EF-101A-A5F1-02608C9EEBAC"), 12)
ITEM_TYPE = PROPERTYKEY(WinGUID.from_string("B725F130-47EF-101A-A5F1-02608C9EEBAC"), 4)
TILE_WIDTH = 88
TILE_HEIGHT = 92


def _shell_callback(method):
    @wraps(method)
    def invoke(self, this, *arguments):
        owner = self.owner()
        if owner is None:
            return E_FAIL
        try:
            owner._check_thread()
            return method(self, this, *arguments)
        except Exception as error:
            # COM 边界返回实际失败，并在 Qt 线程报告，停止显示该视图。
            owner._report_callback_failure(error)
            return E_FAIL

    return invoke


class _BrowserSite(COMObject):
    _com_interfaces_ = [IShellBrowser, ICommDlgBrowser2]

    def __init__(self, owner):
        super().__init__()
        self.owner = weakref.ref(owner)

    @_shell_callback
    def GetWindow(self, this, window):
        if not window:
            return E_POINTER
        window[0] = self.owner()._parent_hwnd
        return S_OK if u.IsWindow(window[0]) else E_FAIL

    def ContextSensitiveHelp(self, this, enter):
        return E_NOTIMPL

    def InsertMenusSB(self, this, menu, widths):
        return E_NOTIMPL

    def SetMenuSB(self, this, menu, descriptor, active):
        return E_NOTIMPL

    def RemoveMenusSB(self, this, menu):
        return E_NOTIMPL

    def SetStatusTextSB(self, this, text):
        return E_NOTIMPL

    @_shell_callback
    def EnableModelessSB(self, this, enable):
        self.owner().setEnabled(bool(enable))
        return S_OK

    @_shell_callback
    def TranslateAcceleratorSB(self, this, message, identifier):
        if message and message.contents.message == 0x100 and message.contents.wParam == 0x09:
            return S_OK if self.owner().focusNextPrevChild(not u.GetKeyState(0x10) & 0x8000) else S_FALSE
        return S_FALSE

    @_shell_callback
    def BrowseObject(self, this, pidl, flags):
        if not pidl or flags & 0x2000:
            return E_NOTIMPL
        request = SHELLEXECUTEINFO()
        request.cbSize, request.fMask = ct.sizeof(request), 0x104
        request.hwnd, request.lpIDList, request.nShow = self.owner()._parent_hwnd, pidl, 1
        checked(shell32.ShellExecuteExW(ct.byref(request)))
        return S_OK

    def GetViewStateStream(self, this, mode, stream):
        if stream:
            stream[0] = None
        return E_NOTIMPL

    def GetControlWindow(self, this, identifier, window):
        if window:
            window[0] = None
        return E_NOTIMPL

    def SendControlMsg(self, this, identifier, message, wparam, lparam, result):
        if result:
            result[0] = 0
        return E_NOTIMPL

    @_shell_callback
    def QueryActiveShellView(self, this, view):
        if not view:
            return E_POINTER
        view[0] = self.owner()._view
        return S_OK

    @_shell_callback
    def OnViewWindowActive(self, this, view):
        if not self.owner()._disposing:
            self.owner().activated.emit()
        return S_OK

    def SetToolbarItems(self, this, buttons, count, flags):
        return E_NOTIMPL

    def OnDefaultCommand(self, this, view):
        return S_FALSE

    @_shell_callback
    def OnStateChange(self, this, view, change):
        if change == 0 and not self.owner()._disposing:
            self.owner().activated.emit()
        return S_OK

    @_shell_callback
    def IncludeObject(self, this, view, pidl):
        return S_OK if self.owner()._includes(pidl) else S_FALSE

    def Notify(self, this, view, kind):
        return S_OK

    def GetDefaultMenuText(self, this, view, text, capacity):
        return E_NOTIMPL

    def GetViewFlags(self, this, flags):
        if not flags:
            return E_POINTER
        flags[0] = 0x8
        return S_OK


class _ViewMessages(QAbstractNativeEventFilter):
    def __init__(self, owner):
        super().__init__()
        self.owner = weakref.ref(owner)

    def nativeEventFilter(self, event_type, message):
        owner = self.owner()
        native = ct.cast(int(message), ct.POINTER(MSG))
        if owner is not None and owner.translate_message(native):
            return True, 0
        return False, 0


class DesktopShellView(QWidget):
    items_dropped = pyqtSignal(tuple)
    activated = pyqtSignal()
    failed = pyqtSignal(object)
    _native_failure = pyqtSignal(object)

    def __init__(self, category: str, items, parent=None, *, view_mode=BoxViewMode.LIST):
        super().__init__(parent)
        self.category = str(category)
        self.view_mode = BoxViewMode(view_mode)
        self._has_details = self._file_details(items)
        self._visible_names = frozenset(item.parsing_name.casefold() for item in items)
        self.desktop_names = self._visible_names
        self.drop_target = None
        self._drop_registered = False
        self.input_proxy_hwnd = 0
        self._proxy_drop_registered = False
        self._owner_thread = threading.get_ident()
        self._folder = self._view = self._folder_view = self._browser = self._site = None
        self._view_hwnd = 0
        self._list_hwnd = 0
        self._appearance = None
        self._column_keys = ()
        self._parent_hwnd = 0
        self._disposing = False
        self._ole_ready = False
        self._filter_installed = False
        self._translating = False
        self._activating = False
        self._failure = None
        self._tooltip_index = -1
        self._tooltip_timer = QTimer(self)
        self._tooltip_timer.setSingleShot(True)
        self._tooltip_timer.setInterval(500)
        self._tooltip_timer.timeout.connect(self._show_item_tooltip)
        self._messages = _ViewMessages(self)
        self._native_failure.connect(self._finish_failure, Qt.ConnectionType.QueuedConnection)
        self.destroyed.connect(lambda: self._release_resources())
        self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def _check_thread(self):
        if threading.get_ident() != self._owner_thread:
            raise RuntimeError("原生文件视图只能由所属 Qt 线程操作。")

    def _file_details(self, items):
        return any(item.attributes & shellcon.SFGAO_FILESYSTEM
                   and category_for(item) != BoxCategory.APPS for item in items)

    @property
    def details(self):
        return self.view_mode == BoxViewMode.LIST and self._has_details

    @property
    def tile_spacing(self):
        dpi = self.devicePixelRatioF()
        bounds = RECT()
        checked(u.GetClientRect(self._list_hwnd, ct.byref(bounds)))
        maximum = round(TILE_WIDTH * dpi)
        columns = max(1, bounds.right // maximum)
        width = max(round(64 * dpi), min(maximum, (bounds.right - round(16 * dpi)) // columns))
        return width | (round(TILE_HEIGHT * dpi) << 16)

    def _apply_view_mode(self):
        flags = VIEW_FLAGS | (0 if self.details else HEADER_FLAGS)
        if self.view_mode == BoxViewMode.TILES:
            flags &= ~0x800
        self._folder_view.SetCurrentFolderFlags(VIEW_FLAGS | HEADER_FLAGS, flags)
        mode, size = (1, 48) if self.view_mode == BoxViewMode.TILES else (4, 24)
        self._folder_view.SetViewModeAndIconSize(mode, size)

    def set_view_mode(self, mode: BoxViewMode):
        self._check_thread()
        self._raise_failure()
        mode = BoxViewMode(mode)
        if mode == self.view_mode:
            return
        self.hover_item(-1)
        self.view_mode = mode
        if self._folder_view is not None:
            if self._appearance is not None:
                self._appearance.close()
                self._appearance = None
            self._apply_view_mode()
            self._style_native()
            self._raise_failure()

    def _raise_failure(self):
        if self._failure is not None:
            raise self._failure

    def _report_callback_failure(self, error):
        if self._failure is None:
            self._failure = error
            self._native_failure.emit(error)

    def _finish_failure(self, error):
        self.hide()
        self.failed.emit(error)

    def _bounds(self):
        bounds = RECT()
        checked(u.GetClientRect(self._content_handle(), ct.byref(bounds)))
        return bounds

    def _content_handle(self):
        return int(self.winId())

    def _create(self):
        self._check_thread()
        self._raise_failure()
        completed = False
        try:
            ole32.OleInitialize(None)
            self._ole_ready = True
            self._parent_hwnd = self._content_handle()
            self._folder = ct.POINTER(IShellFolder)()
            shell32.SHGetDesktopFolder(ct.byref(self._folder))
            self._site = _BrowserSite(self)
            self._browser = self._site.QueryInterface(IShellBrowser)
            self._view = self._folder.CreateViewObject(self._parent_hwnd, ct.byref(IShellView._iid_)).QueryInterface(IShellView)
            details = self.details
            flags = VIEW_FLAGS | (0 if details else HEADER_FLAGS)
            settings, bounds = FOLDERSETTINGS(1 if self.view_mode == BoxViewMode.TILES else 4, flags), self._bounds()
            self._view_hwnd = self._view.CreateViewWindow(None, ct.byref(settings), self._browser, ct.byref(bounds))
            self._raise_failure()
            if not self._view_hwnd or not u.IsChild(self._parent_hwnd, self._view_hwnd):
                raise RuntimeError("Shell 未创建属于当前内容窗口的原生文件视图。")
            self._folder_view = self._view.QueryInterface(IFolderView2)
            self._apply_view_mode()
            column = SORTCOLUMN(ITEM_NAME, 1)
            self._folder_view.SetSortColumns(ct.byref(column), 1)
            self._view.UIActivate(1)
            self._style_native()
            native_drop = self._folder.CreateViewObject(self._parent_hwnd, ct.byref(GUID(str(pythoncom.IID_IDropTarget))))
            native_drop = pythoncom.ObjectFromAddress(ct.cast(native_drop, ct.c_void_p).value, pythoncom.IID_IDropTarget)
            self.drop_target = LayoutDropTarget(self, native_drop)
            if u.GetPropW(self._list_hwnd, "OleDropTargetInterface"):
                pythoncom.RevokeDragDrop(self._list_hwnd)
            pythoncom.RegisterDragDrop(self._list_hwnd, self.drop_target.interface)
            self._drop_registered = True
            if self.input_proxy_hwnd:
                if u.GetPropW(self.input_proxy_hwnd, "OleDropTargetInterface"):
                    pythoncom.RevokeDragDrop(self.input_proxy_hwnd)
                pythoncom.RegisterDragDrop(self.input_proxy_hwnd, self.drop_target.interface)
                self._proxy_drop_registered = True
            QApplication.instance().installNativeEventFilter(self._messages)
            self._filter_installed = True
            self._resize_native()
            self._raise_failure()
            completed = True
        finally:
            if not completed:
                self.dispose()

    def _style_native(self):
        self._list_hwnd = u.FindWindowExW(self._view_hwnd, None, "SysListView32", None)
        if not self._list_hwnd:
            raise RuntimeError("Shell 内容列表尚未建立，无法设置盒子样式。")
        uxtheme.SetWindowTheme(self._list_hwnd, "DarkMode_Explorer", None)
        header = u.FindWindowExW(self._list_hwnd, None, "SysHeader32", None)
        if header:
            uxtheme.SetWindowTheme(header, "DarkMode_ItemsView", None)
        for message, value in ((0x1001, BOX_BACKGROUND), (0x1026, BOX_BACKGROUND), (0x1024, BOX_FOREGROUND)):
            color = QColor(value)
            colorref = color.red() | color.green() << 8 | color.blue() << 16
            checked(u.SendMessageW(self._list_hwnd, message, 0, colorref))
        u.SendMessageW(self._list_hwnd, 0x1036, 0xD0C10000, 0x00010000)
        if self.view_mode == BoxViewMode.TILES:
            u.SendMessageW(self._list_hwnd, 0x1036, 0x4400, 0)
        style = u.GetWindowLongW(self._list_hwnd, -16)
        if self.view_mode == BoxViewMode.TILES:
            style &= ~(0x80 | 0x800)
        u.SetWindowLongW(self._list_hwnd, -16, style & ~0x4000 if self.details else style | 0x4000)
        checked(u.SetWindowPos(self._list_hwnd, None, 0, 0, 0, 0, 0x1 | 0x2 | 0x4 | 0x10 | 0x20))
        u.SendMessageW(self._list_hwnd, 0x108C, -1, 0)
        self._resize_columns()
        if self._appearance is None:
            self._appearance = ShellAppearance(self)

    def _resize_columns(self):
        if not self._list_hwnd:
            return
        if self.view_mode == BoxViewMode.TILES:
            self._resize_tiles()
            return
        bounds = RECT()
        checked(u.GetClientRect(self._list_hwnd, ct.byref(bounds)))
        width = max(1, bounds.right - round(4 * self.devicePixelRatioF()))
        keys = (ITEM_NAME, ITEM_SIZE, ITEM_TYPE) if self.details else (ITEM_NAME,)
        signature = (self.details,)
        if signature != self._column_keys:
            manager = self._view.QueryInterface(IColumnManager)
            columns = (PROPERTYKEY * len(keys))(*keys)
            manager.SetColumns(columns, len(keys))
            self._column_keys = signature
        if self.details:
            size = min(round(78 * self.devicePixelRatioF()), width // 4)
            kind = min(round(132 * self.devicePixelRatioF()), width // 3)
            widths = (width - size - kind, size, kind)
        else:
            widths = (width,)
        for index, value in enumerate(widths):
            if u.SendMessageW(self._list_hwnd, 0x101D, index, 0) != value:
                checked(u.SendMessageW(self._list_hwnd, 0x101E, index, value))
        if u.SendMessageW(self._list_hwnd, 0x10AE, 0, 0) != -1:
            u.SendMessageW(self._list_hwnd, 0x108C, -1, 0)
        header = u.SendMessageW(self._list_hwnd, 0x101F, 0, 0)
        if header:
            u.ShowWindow(header, 5 if self.details else 0)

    def _resize_tiles(self):
        spacing = self.tile_spacing
        if u.SendMessageW(self._list_hwnd, 0x1033, 0, 0) != spacing:
            u.SendMessageW(self._list_hwnd, 0x1035, 0, spacing)

    def item_display_name(self, index):
        item = self._folder_view.GetItem(index, ct.byref(IShellItem._iid_)).QueryInterface(IShellItem)
        address = item.GetDisplayName(0)
        try:
            return ct.wstring_at(address)
        finally:
            ole32.CoTaskMemFree(address)

    def hover_item(self, index):
        if index == self._tooltip_index:
            return
        self._tooltip_index = index
        self._tooltip_timer.stop()
        QToolTip.hideText()
        if index >= 0:
            self._tooltip_timer.start()

    def _show_item_tooltip(self):
        self._raise_failure()
        if self._tooltip_index >= 0 and win32gui.WindowFromPoint(win32gui.GetCursorPos()) in (
                self._list_hwnd, self.input_proxy_hwnd):
            QToolTip.showText(QCursor.pos() + QPoint(12, 16), self.item_display_name(self._tooltip_index), self)

    def _includes(self, pidl):
        if not pidl:
            raise ValueError("Shell 分类回调缺少实际项目标识。")
        item = ct.POINTER(IShellItem)()
        shell32.SHCreateItemWithParent(None, self._folder, pidl, ct.byref(IShellItem._iid_), ct.byref(item))
        address = item.GetDisplayName(0x80028000)
        try:
            name = ct.wstring_at(address)
        finally:
            ole32.CoTaskMemFree(address)
        return name.casefold() in self._visible_names

    def _resize_native(self):
        if self._view_hwnd:
            ratio = self.devicePixelRatioF()
            bounds = RECT(0, 0, round(self.width() * ratio), round(self.height() * ratio))
            checked(u.SetWindowPos(self._view_hwnd, None, 0, 0, bounds.right, bounds.bottom, 0x4 | 0x10))
            self._resize_columns()

    def translate_message(self, message):
        self._check_thread()
        if not self._view_hwnd or self._translating:
            return False
        current = message.contents
        if not (0x100 <= current.message <= 0x109):
            return False
        if current.hWnd != self._view_hwnd and not u.IsChild(self._view_hwnd, current.hWnd):
            return False
        self._raise_failure()
        self._translating = True
        try:
            result = self._view.TranslateAccelerator(message)
            if result < 0:
                raise OSError(f"原生文件视图键盘处理失败：{result & 0xFFFFFFFF:#x}")
            return result == S_OK
        finally:
            self._translating = False

    def refresh(self, items):
        self._check_thread()
        self._raise_failure()
        self.hover_item(-1)
        visible_names = frozenset(item.parsing_name.casefold() for item in items)
        details = self._file_details(items)
        if details != self._has_details:
            self._has_details = details
            if self._folder_view is not None:
                self._apply_view_mode()
                self._style_native()
        if visible_names == self._visible_names:
            return
        self._visible_names = visible_names
        if self._view is not None:
            self._view.Refresh()
            self._raise_failure()

    def dispose(self):
        self._check_thread()
        self._release_resources()

    def _release_resources(self):
        self._check_thread()
        self.hover_item(-1)
        if self._disposing:
            return
        self._disposing = True
        if self._filter_installed:
            app = QApplication.instance()
            if app is not None:
                app.removeNativeEventFilter(self._messages)
            self._filter_installed = False
        if self._view_hwnd:
            if self._appearance is not None:
                self._appearance.close()
                self._appearance = None
            self._column_keys = ()
            if self._proxy_drop_registered and u.IsWindow(self.input_proxy_hwnd):
                pythoncom.RevokeDragDrop(self.input_proxy_hwnd)
            self._proxy_drop_registered = False
            if self._drop_registered and u.IsWindow(self._list_hwnd):
                pythoncom.RevokeDragDrop(self._list_hwnd)
            self._drop_registered = False
            if self.drop_target is not None:
                self.drop_target.interface = self.drop_target.native = None
            self.drop_target = None
            if u.IsWindow(self._view_hwnd):
                self._view.UIActivate(0)
                self._view.DestroyViewWindow()
            self._view_hwnd = 0
        self._list_hwnd = 0
        self._folder_view = self._view = self._browser = self._site = self._folder = None
        if self._ole_ready:
            ole32.OleUninitialize()
            self._ole_ready = False
        self._parent_hwnd = 0
        self._disposing = False

    def showEvent(self, event):
        super().showEvent(event)
        if self._view is not None and (int(self.winId()) != self._parent_hwnd or not u.IsWindow(self._view_hwnd)):
            self.dispose()
        if self._view is None:
            try:
                self._create()
            except Exception as error:
                self._report_callback_failure(error)

    @property
    def is_ready(self):
        return self._failure is None and bool(self._view_hwnd and u.IsWindow(self._view_hwnd))

    def hideEvent(self, event):
        self.dispose()
        super().hideEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._resize_native()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._raise_failure()
        focused = u.GetFocus()
        if (self._view_hwnd and not self._activating
                and event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
                                       Qt.FocusReason.ShortcutFocusReason)
                and focused != self._view_hwnd and not u.IsChild(self._view_hwnd, focused)
                and not getattr(self.parentWidget(), "_drag_origin", None)):
            self._activating = True
            try:
                u.SetFocus(self._view_hwnd)
            finally:
                self._activating = False

    def closeEvent(self, event):
        self.dispose()
        super().closeEvent(event)

    def event(self, event):
        if event.type() == QEvent.Type.DeferredDelete:
            self.dispose()
        elif event.type() == QEvent.Type.DevicePixelRatioChange:
            self._resize_native()
        return super().event(event)
