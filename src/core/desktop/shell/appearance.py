"""为真实 Shell 列表及表头提供统一的深色绘制。"""

import ctypes as ct
from ctypes.wintypes import DWORD, HDC, HWND, LPARAM, POINT, RECT, UINT, WPARAM

import win32con
import win32gui
from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QColor

from core.desktop.shell.identity import checked
from core.desktop.style import BOX_BACKGROUND, BOX_FOREGROUND
from core.utils.win32.bindings.user32 import user32


class NMHDR(ct.Structure):
    _fields_ = [("hwndFrom", HWND), ("idFrom", ct.c_size_t), ("code", UINT)]


class NMCUSTOMDRAW(ct.Structure):
    _fields_ = [("hdr", NMHDR), ("stage", DWORD), ("hdc", HDC), ("rect", RECT),
                ("item", ct.c_size_t), ("state", UINT), ("param", LPARAM)]


class NMLVCUSTOMDRAW(ct.Structure):
    _fields_ = [("draw", NMCUSTOMDRAW), ("text", DWORD), ("background", DWORD), ("subitem", ct.c_int),
                ("item_type", DWORD), ("face", DWORD), ("effect", ct.c_int), ("phase", ct.c_int),
                ("part", ct.c_int), ("state", ct.c_int), ("text_rect", RECT), ("align", UINT)]


class LVHITTESTINFO(ct.Structure):
    _fields_ = [("point", POINT), ("flags", UINT), ("item", ct.c_int), ("subitem", ct.c_int), ("group", ct.c_int)]


class TRACKMOUSEEVENT(ct.Structure):
    _fields_ = [("size", DWORD), ("flags", DWORD), ("window", HWND), ("hover", DWORD)]


user32.TrackMouseEvent.argtypes = [ct.POINTER(TRACKMOUSEEVENT)]
user32.TrackMouseEvent.restype = ct.c_int


class HDITEM(ct.Structure):
    _fields_ = [("mask", UINT), ("width", ct.c_int), ("text", ct.c_void_p), ("bitmap", ct.c_void_p),
                ("capacity", ct.c_int), ("format", ct.c_int), ("param", LPARAM), ("image", ct.c_int),
                ("order", ct.c_int), ("type", UINT), ("filter", ct.c_void_p), ("state", UINT)]


class WINDOWPOS(ct.Structure):
    _fields_ = [("window", HWND), ("after", HWND), ("x", ct.c_int), ("y", ct.c_int),
                ("width", ct.c_int), ("height", ct.c_int), ("flags", UINT)]


SUBCLASSPROC = ct.WINFUNCTYPE(ct.c_ssize_t, HWND, UINT, WPARAM, LPARAM, ct.c_size_t, ct.c_size_t)
comctl = ct.WinDLL("comctl32", use_last_error=True)
comctl.SetWindowSubclass.argtypes = [HWND, SUBCLASSPROC, ct.c_size_t, ct.c_size_t]
comctl.SetWindowSubclass.restype = ct.c_int
comctl.RemoveWindowSubclass.argtypes = [HWND, SUBCLASSPROC, ct.c_size_t]
comctl.RemoveWindowSubclass.restype = ct.c_int
comctl.DefSubclassProc.argtypes = [HWND, UINT, WPARAM, LPARAM]
comctl.DefSubclassProc.restype = ct.c_ssize_t


def colorref(value):
    color = QColor(value)
    return color.red() | color.green() << 8 | color.blue() << 16


class ShellAppearance:
    def __init__(self, owner):
        self.owner = owner
        self.background = colorref(BOX_BACKGROUND)
        self.foreground = colorref(BOX_FOREGROUND)
        self.header_background = self.background
        self.brush = win32gui.CreateSolidBrush(self.header_background)
        self.content_brush = win32gui.CreateSolidBrush(self.background)
        self._scrollbar_timer = QTimer(owner)
        self._scrollbar_timer.setSingleShot(True)
        self._scrollbar_timer.timeout.connect(self._erase_scrollbars)
        self.callback = SUBCLASSPROC(self._message)
        self.header = win32gui.SendMessage(owner._list_hwnd, 0x101F)
        self.windows = (owner._view_hwnd, owner._list_hwnd, self.header)
        for window in self.windows:
            checked(comctl.SetWindowSubclass(window, self.callback, id(self), 0))

    def _message(self, window, message, wparam, lparam, identifier, reference):
        if window == self.owner._list_hwnd:
            if message == 0x1035 and self.owner.view_mode == "tiles":
                lparam = self.owner.tile_spacing
            elif message in (0x1001, 0x1026):
                lparam = self.background
            elif message == 0x108C:
                wparam = ct.c_size_t(-1).value
            elif message == 0x1036:
                mask = 0xD0C00000
                if self.owner.view_mode == "tiles":
                    mask |= 0x4400
                wparam |= mask
                lparam &= ~mask
        if window == self.header and message == 0xB:
            # 表头绘制随当前内容更新，避免 Shell 恢复创建时的显示状态。
            result = self._default_message(window, message, int(self.owner.details), lparam)
            user32.ShowWindow(window, 5 if self.owner.details else 0)
            return result
        if window == self.header and message == 0x46 and not self.owner.details:
            position = ct.cast(lparam, ct.POINTER(WINDOWPOS)).contents
            position.flags = (position.flags | 0x80) & ~0x40
        try:
            if window == self.owner._list_hwnd and message == 0x85:
                self._schedule_scrollbars()
                return 0
            if window == self.owner._list_hwnd and message == 0x84:
                result = self._default_message(window, message, wparam, lparam)
                return 1 if result in (6, 7) else result
            if window == self.owner._list_hwnd and self.owner.view_mode == "tiles":
                if message == 0x200:
                    hit = LVHITTESTINFO(point=POINT(ct.c_short(lparam).value, ct.c_short(lparam >> 16).value))
                    index = win32gui.SendMessage(window, 0x1012, 0, ct.addressof(hit))
                    self.owner.hover_item(index if hit.flags & 0xE else -1)
                    tracking = (self.owner.input_proxy_hwnd if self.owner.input_proxy_hwnd
                                and win32gui.WindowFromPoint(win32gui.GetCursorPos()) == self.owner.input_proxy_hwnd
                                else window)
                    track = TRACKMOUSEEVENT(size=ct.sizeof(TRACKMOUSEEVENT), flags=0x2, window=tracking)
                    checked(user32.TrackMouseEvent(ct.byref(track)))
                elif message in (0x2A3, 0x201, 0x204, 0x20A):
                    self.owner.hover_item(-1)
            if message != 0x4E or not lparam:
                return self._default_message(window, message, wparam, lparam)
            header = ct.cast(lparam, ct.POINTER(NMHDR)).contents
            if header.code != 0xFFFFFFF4:
                return self._default_message(window, message, wparam, lparam)
            draw = ct.cast(lparam, ct.POINTER(NMCUSTOMDRAW)).contents
            if header.hwndFrom == self.owner._list_hwnd:
                if draw.stage == 1:
                    self._ensure_background()
                    self.owner._resize_columns()
                    win32gui.FillRect(draw.hdc, (draw.rect.left, draw.rect.top, draw.rect.right, draw.rect.bottom),
                                      self.content_brush)
                    return 0x20
                if draw.stage in (0x10001, 0x30001):
                    item = ct.cast(lparam, ct.POINTER(NMLVCUSTOMDRAW)).contents
                    item.text = self.foreground
                    item.background = self.background
                    item.face = self.background
                    return 0x22 if draw.stage == 0x10001 else 0x2
            elif header.hwndFrom == win32gui.SendMessage(self.owner._list_hwnd, 0x101F):
                if draw.stage == 1:
                    rect = draw.rect
                    win32gui.FillRect(draw.hdc, (rect.left, rect.top, rect.right, rect.bottom), self.brush)
                    return 0x20
                if draw.stage == 0x10001:
                    self._header_item(draw)
                    return 0x4
            return self._default_message(window, message, wparam, lparam)
        except Exception as error:
            self.owner._report_callback_failure(error)
            return 0

    def _default_message(self, window, message, wparam, lparam):
        result = comctl.DefSubclassProc(window, message, wparam, lparam)
        if window == self.owner._list_hwnd and message in (
                0xF, 0x5, 0x114, 0x115, 0x20A, 0x20E, 0x4E, 0x7D, 0x102F, 0x101E, 0x104D, 0x1008, 0x1009):
            self._schedule_scrollbars()
        return result

    def _schedule_scrollbars(self):
        if not self._scrollbar_timer.isActive():
            self._scrollbar_timer.start(0)

    def _erase_scrollbars(self):
        window = self.owner._list_hwnd
        style = win32gui.GetWindowLong(window, -16)
        if not style & 0x300000:
            return
        left, top, right, bottom = win32gui.GetWindowRect(window)
        x, y = win32gui.ClientToScreen(window, (0, 0))
        width, height = win32gui.GetClientRect(window)[2:]
        dc = win32gui.GetWindowDC(window)
        checked(dc)
        try:
            if style & 0x200000:
                win32gui.FillRect(dc, (x - left + width, 0, right - left, bottom - top), self.content_brush)
            if style & 0x100000:
                win32gui.FillRect(dc, (0, y - top + height, right - left, bottom - top), self.content_brush)
        finally:
            win32gui.ReleaseDC(window, dc)

    def _ensure_background(self):
        window = self.owner._list_hwnd
        self._schedule_scrollbars()
        for read, write in ((0x1000, 0x1001), (0x1025, 0x1026)):
            if win32gui.SendMessage(window, read) != self.background:
                checked(win32gui.SendMessage(window, write, 0, self.background))
        if win32gui.SendMessage(window, 0x1037) & 0x00C00000:
            win32gui.SendMessage(window, 0x1036, 0x00C00000, 0)

    def _header_item(self, draw):
        rect = draw.rect
        win32gui.FillRect(draw.hdc, (rect.left, rect.top, rect.right, rect.bottom), self.brush)
        buffer = ct.create_unicode_buffer(256)
        item = HDITEM(mask=0x2 | 0x4, text=ct.addressof(buffer), capacity=len(buffer))
        checked(win32gui.SendMessage(draw.hdr.hwndFrom, 0x120B, draw.item, ct.addressof(item)))
        text, flags = buffer.value, item.format
        previous = win32gui.SetTextColor(draw.hdc, self.foreground)
        mode = win32gui.SetBkMode(draw.hdc, win32con.TRANSPARENT)
        try:
            dpi = self.owner.devicePixelRatioF()
            padding = round(9 * dpi)
            align = win32con.DT_RIGHT if flags & 1 else win32con.DT_LEFT
            arrow = "  ▴" if flags & 0x400 else "  ▾" if flags & 0x200 else ""
            win32gui.DrawText(draw.hdc, text + arrow, -1,
                              (rect.left + padding, rect.top, rect.right - padding, rect.bottom),
                              align | win32con.DT_SINGLELINE | win32con.DT_VCENTER | win32con.DT_END_ELLIPSIS)
        finally:
            win32gui.SetTextColor(draw.hdc, previous)
            win32gui.SetBkMode(draw.hdc, mode)

    def close(self):
        self._scrollbar_timer.stop()
        self._scrollbar_timer.deleteLater()
        for window in self.windows:
            if win32gui.IsWindow(window):
                checked(comctl.RemoveWindowSubclass(window, self.callback, id(self)))
        win32gui.DeleteObject(self.brush)
        win32gui.DeleteObject(self.content_brush)
