"""在真实 Explorer 中验证项目排除、刷新和恢复。"""

import json

import win32gui
from explorer_desktop import ExplorerDesktop
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from core.desktop.shell.native_filter import NativeDesktopFilter

app = QApplication([])
desktop = ExplorerDesktop()
before = desktop.snapshot()
native = NativeDesktopFilter()
try:
    items = native.read_items()
    item = next(item for item in items if item.parsing_name.casefold().endswith("新建文件夹"))
    for _ in range(20):
        native.exclude((item,))
        assert desktop.view.ItemCount(2) == len(items) - 1
        assert item.parsing_name.casefold() not in desktop.positions()
        assert len(native.read_items()) == len(items)
        desktop.browser.QueryActiveShellView().Refresh()
        QTest.qWait(100)
        win32gui.RedrawWindow(desktop.listing, None, None, 0x1 | 0x4 | 0x100)
        assert desktop.view.ItemCount(2) == len(items) - 1
        native.exclude(())
        assert desktop.snapshot() == before
    print(json.dumps({"cycles": 20, "desktop_count": len(items), "filtered_count": len(items) - 1,
                      "full_index_count": len(items), "refresh_excluded": True, "positions_restored": True}))
finally:
    native.close()
    assert desktop.snapshot() == before
