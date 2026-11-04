"""在实际 Win32 弹出菜单中核对中英文桌面和重载入口。"""

import ctypes as ct
import json
import os
import threading
import time
from ctypes.wintypes import HMENU, LPWSTR, UINT
from pathlib import Path

import win32gui
import win32process
from PyQt6.QtWidgets import QApplication

from core.bar import Bar
from core.bar_manager import BarManager
from core.desktop.manager import DesktopManager
from core.i18n import set_language
from core.tray import SystemTrayManager
from core.validation.bar import BarConfig
from core.validation.config import YasbConfig
from core.validation.desktop import DesktopConfig

app = QApplication([])
app.setQuitOnLastWindowClosed(False)
get_menu_string = ct.WinDLL("user32").GetMenuStringW
get_menu_string.argtypes = [HMENU, UINT, LPWSTR, ct.c_int, UINT]
get_menu_string.restype = ct.c_int
bar_config = BarConfig(window_flags={"windows_app_bar": False})
config = YasbConfig(bars={"tray-check": bar_config}, widgets={})
desktop_config = DesktopConfig(enabled=True)
bars = BarManager(config, "", desktop_config)
bar = Bar("tray-check", "tray-check", app.primaryScreen(), "", {"left": [], "center": [], "right": []},
          bar_config, services=bars.services)
bars.bars.append(bar)
bars.desktop_manager = DesktopManager(config, desktop_config, bars.services, "",
                                     data_root=Path("work/desktop-organizer/tray-data"))
tray = SystemTrayManager(bars)
results = {}
for language, organize, reload_label in (("en", "Organize desktop", "Reload YASB"),
                                         ("zh_CN", "整理桌面", "重新加载 YASB")):
    set_language(language)
    labels = []

    def inspect_menu():
        until = time.monotonic() + 5
        while time.monotonic() < until:
            found = []

            def visit(window, _data):
                if (win32gui.GetClassName(window) == "#32768"
                        and win32process.GetWindowThreadProcessId(window)[1] == os.getpid()):
                    found.append(window)

            win32gui.EnumWindows(visit, None)
            if found:
                menu = win32gui.SendMessage(found[0], 0x1E1, 0, 0)
                if menu:
                    for index in range(win32gui.GetMenuItemCount(menu)):
                        text = ct.create_unicode_buffer(512)
                        get_menu_string(menu, index, text, len(text), 0x400)
                        labels.append(text.value)
                    break
            time.sleep(0.02)
        win32gui.PostMessage(int(bar.winId()), 0x1F, 0, 0)

    inspector = threading.Thread(target=inspect_menu)
    inspector.start()
    tray._show_context_menu()
    inspector.join(6)
    assert not inspector.is_alive()
    assert organize in labels and reload_label in labels, labels
    results[language] = labels
bar._shutdown_approved = True
bar.close()
print(json.dumps(results, ensure_ascii=False))
