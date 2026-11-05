"""读取真实图标网格的间距与图标、名称矩形。"""

import ctypes as ct
from ctypes.wintypes import RECT

import win32api
import win32gui
import win32process

from core.desktop.shell.appearance import colorref
from core.desktop.style import BOX_BACKGROUND
from core.utils.win32.bindings.user32 import user32


def icon_spacing(listing):
    value = win32gui.SendMessage(listing, 0x1033, 0, 0)
    return value & 0xFFFF, (value >> 16) & 0xFFFF


def item_rectangles(listing, index):
    process = win32api.OpenProcess(0x8 | 0x10 | 0x20, False, win32process.GetWindowThreadProcessId(listing)[1])
    address = win32process.VirtualAllocEx(process, 0, ct.sizeof(RECT), 0x1000 | 0x2000, 0x4)
    try:
        result = []
        for kind in (0, 1, 2):
            rectangle = RECT(left=kind)
            win32process.WriteProcessMemory(process, address, bytes(rectangle))
            assert win32gui.SendMessage(listing, 0x100E, index, address)
            rectangle = RECT.from_buffer_copy(win32process.ReadProcessMemory(process, address, ct.sizeof(RECT)))
            result.append((rectangle.left, rectangle.top, rectangle.right, rectangle.bottom))
        return tuple(result)
    finally:
        win32process.VirtualFreeEx(process, address, 0, 0x8000)
        process.Close()


def verify_scrollbars_hidden(listing):
    left, top, right, bottom = win32gui.GetWindowRect(listing)
    x, y = win32gui.ClientToScreen(listing, (0, 0))
    width, height = win32gui.GetClientRect(listing)[2:]
    style = win32gui.GetWindowLong(listing, -16)
    points = []
    if style & 0x200000:
        points.append(((x + width + right) // 2, (top + bottom) // 2))
    if style & 0x100000:
        points.append(((left + right) // 2, (y + height + bottom) // 2))
    dc = win32gui.GetWindowDC(listing)
    try:
        for point in points:
            actual = win32gui.GetPixel(dc, point[0] - left, point[1] - top)
            assert actual == colorref(BOX_BACKGROUND), (hex(actual), hex(colorref(BOX_BACKGROUND)), point)
            hit = win32gui.SendMessage(listing, 0x84, 0, (point[0] & 0xFFFF) | ((point[1] & 0xFFFF) << 16))
            assert hit not in (6, 7)
    finally:
        win32gui.ReleaseDC(listing, dc)


def verify_icon_names(listing, *, reveal=False):
    assert win32gui.SendMessage(listing, 0x108F) == 0
    width, height = win32gui.GetClientRect(listing)[2:]
    position = user32.GetScrollPos(listing, 1)
    count = win32gui.SendMessage(listing, 0x1004)
    visible = 0
    try:
        for index in range(count):
            if reveal:
                assert win32gui.SendMessage(listing, 0x1013, index, 0)
                win32gui.RedrawWindow(listing, None, None, 0x1 | 0x80 | 0x100)
            bounds, icon, name = item_rectangles(listing, index)
            if not reveal and (name[3] <= 0 or name[1] >= height):
                continue
            assert icon[1] < icon[3] <= name[1] < name[3], (index, icon, name)
            assert abs((icon[0] + icon[2]) - (name[0] + name[2])) <= 4, (index, icon, name)
            assert name[2] - name[0] <= bounds[2] - bounds[0], (index, bounds, name)
            assert 0 <= bounds[0] < bounds[2] <= width, (index, bounds, width)
            visible += 1
        if count:
            assert visible > 0
    finally:
        if reveal:
            assert 0 <= position <= 0xFFFF
            win32gui.SendMessage(listing, 0x115, 4 | (position << 16), 0)
