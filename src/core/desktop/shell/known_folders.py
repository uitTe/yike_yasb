"""通过系统接口读取桌面目录。"""

import ctypes as ct
from pathlib import Path

from comtypes import GUID

from core.utils.win32.bindings.ole32 import ole32
from core.utils.win32.bindings.shell32 import shell32

FOLDERID_Desktop = GUID("{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}")
FOLDERID_PublicDesktop = GUID("{C4AA340D-F20F-4863-AFEF-F87EF2E6BA25}")
shell32.SHGetKnownFolderPath.argtypes = [ct.POINTER(GUID), ct.c_ulong, ct.c_void_p, ct.POINTER(ct.c_void_p)]
shell32.SHGetKnownFolderPath.restype = ct.HRESULT


def known_folder(folder: GUID) -> Path:
    address = ct.c_void_p()
    shell32.SHGetKnownFolderPath(ct.byref(folder), 0, None, ct.byref(address))
    try:
        return Path(ct.wstring_at(address))
    finally:
        ole32.CoTaskMemFree(address)
