"""通过真实 Shell 数据对象修改桌面项目的显示归属。"""

import weakref

import pythoncom
import win32clipboard
from win32com.server.util import wrap
from win32com.shell import shell, shellcon


class LayoutDropTarget:
    _com_interfaces_ = [pythoncom.IID_IDropTarget]
    _public_methods_ = ["DragEnter", "DragOver", "DragLeave", "Drop"]

    def __init__(self, owner, native):
        self.owner = weakref.ref(owner)
        self.native = native
        self.names = ()
        self.interface = wrap(self, pythoncom.IID_IDropTarget)

    def _names(self, data):
        formats = {entry[0] for entry in data.EnumFormatEtc(1)}
        if not formats.intersection({15, win32clipboard.RegisterClipboardFormat("Shell IDList Array")}):
            return ()
        array = shell.SHCreateShellItemArrayFromDataObject(data)
        return tuple(array.GetItemAt(index).GetDisplayName(shellcon.SIGDN_DESKTOPABSOLUTEPARSING).casefold()
                     for index in range(array.GetCount()))

    @staticmethod
    def _effect(allowed):
        return 4 if allowed & 4 else 1 if allowed & 1 else 0

    def DragEnter(self, data, keys, point, effect):
        names = self._names(data)
        owner = self.owner()
        self.names = names if names and set(names).issubset(owner.desktop_names) else ()
        if self.names:
            return self._effect(effect)
        return self.native.DragEnter(data, keys, point, effect)

    def DragOver(self, keys, point, effect):
        if self.names:
            return self._effect(effect)
        return self.native.DragOver(keys, point, effect)

    def DragLeave(self):
        if not self.names:
            self.native.DragLeave()
        self.names = ()

    def Drop(self, data, keys, point, effect):
        if not self.names:
            return self.native.Drop(data, keys, point, effect)
        names, self.names = self.names, ()
        if set(names) != set(self._names(data)):
            raise ValueError("拖放项目在释放前发生变化。")
        accepted = self._effect(effect)
        if accepted:
            self.owner().items_dropped.emit(names)
        return accepted
