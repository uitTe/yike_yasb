"""枚举实际桌面宿主、盒子与原生 Shell 内容窗口。"""

import win32gui
import win32process


def desktop_windows(pid=None):
    hosts, cards, views = [], [], []

    def visit(window, _data):
        if pid is not None and win32process.GetWindowThreadProcessId(window)[1] != pid:
            return
        title = win32gui.GetWindowText(window)
        if title.startswith("YASB 桌面整理"):
            hosts.append(window)
        elif title.startswith("YASB 桌面盒子 · "):
            cards.append(window)

    win32gui.EnumWindows(visit, None)
    for card in cards:
        win32gui.EnumChildWindows(card, lambda window, _: views.append(window)
                                 if win32gui.GetClassName(window) == "SHELLDLL_DefView" else None, None)
    return hosts, cards, views
