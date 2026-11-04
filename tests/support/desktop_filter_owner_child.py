"""使用实际桌面显示模块运行独立进程，供异常退出检查。"""

import json
import sys
from pathlib import Path

from PyQt6.QtWidgets import QApplication
from win32com.shell import shellcon

from core.desktop.shell.background_menu import DesktopBackgroundMenu
from core.desktop.shell.native_filter import NativeDesktopFilter

app = QApplication([])
app.setQuitOnLastWindowClosed(False)
native = NativeDesktopFilter()
native.install_background_menu(DesktopBackgroundMenu.commands())
items = native.read_items()
native.exclude(tuple(item for item in items if not item.attributes & shellcon.SFGAO_FOLDER
                     or not item.attributes & shellcon.SFGAO_FILESYSTEM))
Path(sys.argv[1]).write_text(json.dumps({"all": len(items), "excluded": len(native._names)}), encoding="utf-8")
app.exec()
