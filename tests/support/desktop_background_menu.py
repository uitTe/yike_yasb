"""使用真实鼠标和 UI Automation 操作 Explorer 桌面菜单。"""

import time

import comtypes.client
import win32api
import win32con
import win32gui
import win32process
from win32com.client import Dispatch

from core.utils.win32.bindings.user32 import GetClassName


def invoke_background(explorer, label):
    interfaces = comtypes.client.GetModule("UIAutomationCore.dll")
    automation = comtypes.client.CreateObject(interfaces.CUIAutomation, interface=interfaces.IUIAutomation)
    desktop_shell = Dispatch("Shell.Application")
    cursor = win32gui.GetCursorPos()
    invoked = False
    pid = win32process.GetWindowThreadProcessId(explorer.listing)[1]
    desktop_shell.MinimizeAll()
    try:
        time.sleep(0.3)
        icons = [explorer.item_rect(index) for index in range(explorer.view.ItemCount(2))]
        points = [(x, y) for _monitor, _dc, area in win32api.EnumDisplayMonitors()
                  for y in range(area[3] - 64, area[1] + 64, -96)
                  for x in range(area[0] + 64, area[2] - 64, 96)]
        deadline = time.monotonic() + 5
        while True:
            point = next((point for point in points if win32gui.WindowFromPoint(point) == explorer.listing
                          and not any(rect.left <= win32gui.ScreenToClient(explorer.listing, point)[0] < rect.right
                                      and rect.top <= win32gui.ScreenToClient(explorer.listing, point)[1] < rect.bottom
                                      for rect in icons)), None)
            if point is not None:
                break
            if time.monotonic() >= deadline:
                raise TimeoutError("Explorer 桌面空白区域尚未可以接收鼠标操作。")
            time.sleep(0.1)
        win32api.SetCursorPos(point)
        win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTDOWN, 0, 0)
        win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTUP, 0, 0)
        deadline = time.monotonic() + 5
        labels = set()
        expanded = False
        while time.monotonic() < deadline:
            matches = []
            more = []
            classic = []

            def inspect(window, _):
                if not win32gui.IsWindowVisible(window):
                    return
                if win32process.GetWindowThreadProcessId(window)[1] != pid:
                    return
                kind = GetClassName(window)
                if kind not in ("#32768", "Microsoft.UI.Content.PopupWindowSiteBridge"):
                    return
                if kind == "#32768":
                    classic.append(window)
                nodes = automation.ElementFromHandle(window).FindAll(4, automation.CreateTrueCondition())
                labels.update(nodes.GetElement(index).CurrentName for index in range(nodes.Length))
                matches.extend(nodes.GetElement(index) for index in range(nodes.Length)
                               if nodes.GetElement(index).CurrentName.replace("&", "") == label)
                more.extend(nodes.GetElement(index) for index in range(nodes.Length)
                            if nodes.GetElement(index).CurrentName == "显示更多选项")

            win32gui.EnumWindows(inspect, None)
            if label is None and classic:
                return labels
            if matches:
                matches[0].GetCurrentPattern(10000).QueryInterface(interfaces.IUIAutomationInvokePattern).Invoke()
                invoked = True
                return
            if more and not expanded:
                more[0].GetCurrentPattern(10000).QueryInterface(interfaces.IUIAutomationInvokePattern).Invoke()
                expanded = True
            time.sleep(0.05)
        raise TimeoutError(f"Explorer 桌面菜单没有显示：{label}；实际菜单：{sorted(labels)}")
    finally:
        if not invoked:
            win32api.keybd_event(win32con.VK_ESCAPE, 0, 0, 0)
            win32api.keybd_event(win32con.VK_ESCAPE, 0, win32con.KEYEVENTF_KEYUP, 0)
        win32api.SetCursorPos(cursor)
        desktop_shell.UndoMinimizeAll()
