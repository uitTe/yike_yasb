"""核对真实背景合成，以及透明区域中的鼠标和键盘操作。"""

import asyncio
import ctypes as ct
from ctypes.wintypes import POINT

import win32api
import win32con
import win32gui
from desktop_icon_grid import verify_scrollbars_hidden
from win32com.client import Dispatch

from core.desktop.models import BoxViewMode
from core.desktop.shell.appearance import LVHITTESTINFO, colorref
from core.desktop.style import BOX_BACKGROUND, BOX_BACKGROUND_OPACITY
from core.utils.win32.bindings.user32 import user32


def blank_point(card):
    listing = card.view._list_hwnd
    width, height = win32gui.GetClientRect(listing)[2:]
    for y in (height - 6, height * 3 // 4, height // 2):
        for x in (width - 6, width * 3 // 4, width // 2):
            hit = LVHITTESTINFO(point=POINT(x, y))
            point = win32gui.ClientToScreen(listing, (x, y))
            if user32.SendMessageW(listing, 0x1012, 0, ct.addressof(hit)) == -1:
                if win32gui.WindowFromPoint(point) == card.view.input_proxy_hwnd:
                    return point
    raise AssertionError("没有找到透明且可以操作的内容空白区域。")


def rgb(color):
    return tuple((color >> shift) & 0xFF for shift in (0, 8, 16))


async def click(point):
    win32api.SetCursorPos(point)
    await asyncio.sleep(0.05)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0)
    await asyncio.sleep(0.04)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0)
    await asyncio.sleep(0.1)


async def verify_transparency(manager):
    desktop = Dispatch("Shell.Application")
    cursor = win32gui.GetCursorPos()
    desktop.MinimizeAll()
    dc = win32gui.GetDC(0)
    card = None
    geometry = mode = None
    try:
        await asyncio.sleep(0.3)
        samples = 0
        alpha = round(255 * BOX_BACKGROUND_OPACITY) / 255
        tint = rgb(colorref(BOX_BACKGROUND))
        for displayed in manager.cards.values():
            key, _, flags = win32gui.GetLayeredWindowAttributes(int(displayed.winId()))
            assert key == colorref(BOX_BACKGROUND) and flags == 1
            point = blank_point(displayed)
            displayed.backdrop.hide()
            await asyncio.sleep(0.08)
            baseline = rgb(win32gui.GetPixel(dc, *point))
            displayed.backdrop.show()
            await asyncio.sleep(0.08)
            current = rgb(win32gui.GetPixel(dc, *point))
            expected = tuple(round(foreground * alpha + background * (1 - alpha))
                             for foreground, background in zip(tint, baseline))
            assert all(abs(actual - wanted) <= 3 for actual, wanted in zip(current, expected)), (
                baseline, current, expected)
            verify_scrollbars_hidden(displayed.view._list_hwnd)
            samples += 1
        card = manager.cards["apps"]
        geometry, mode = card.geometry(), card.view.view_mode
        card.view.set_view_mode(BoxViewMode.TILES)
        card.resize(card.width(), 240)
        await asyncio.sleep(0.2)
        listing = card.view._list_hwnd
        assert win32gui.SendMessage(listing, 0x1013, 0, 0)
        await asyncio.sleep(0.1)
        point = blank_point(card)
        await click(point)
        assert win32gui.SendMessage(listing, 0x1032) == 0
        user32.SetFocus(listing)
        win32api.keybd_event(win32con.VK_NEXT, 0, 0, 0)
        win32api.keybd_event(win32con.VK_NEXT, 0, win32con.KEYEVENTF_KEYUP, 0)
        await asyncio.sleep(0.15)
        assert win32gui.GetScrollInfo(listing, 1)[4] > 0
        win32gui.SendMessage(listing, 0x115, 6, 0)
        win32api.SetCursorPos(blank_point(card))
        win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, 0, 0, -120)
        await asyncio.sleep(0.15)
        assert win32gui.GetScrollInfo(listing, 1)[4] > 0
        win32gui.SendMessage(listing, 0x115, 6, 0)
        start = blank_point(card)
        end = win32gui.ClientToScreen(listing, (24, 24))
        win32api.SetCursorPos(start)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0)
        for step in range(1, 7):
            win32api.SetCursorPos((start[0] + (end[0] - start[0]) * step // 6,
                                   start[1] + (end[1] - start[1]) * step // 6))
            await asyncio.sleep(0.04)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0)
        await asyncio.sleep(0.15)
        assert win32gui.SendMessage(listing, 0x1032) > 0
        return {"background_opacity": BOX_BACKGROUND_OPACITY, "real_composition_samples": samples,
                "opaque_foreground": True, "hidden_scrollbars": True, "background_selection": True,
                "proxy_mouse_wheel": True, "proxy_keyboard_page": True}
    finally:
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0)
        if card is not None:
            card.setGeometry(geometry)
            card.view.set_view_mode(mode)
        win32gui.ReleaseDC(0, dc)
        win32api.SetCursorPos(cursor)
        desktop.UndoMinimizeAll()
