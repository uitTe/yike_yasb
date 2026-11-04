"""原生 Shell 项目与公开虚拟桌面 COM 接口。"""

import ctypes as ct
from ctypes.wintypes import BOOL, DWORD, HWND, UINT

from comtypes import COMMETHOD, GUID, HRESULT, IUnknown


class IShellItem(IUnknown):
    _iid_ = GUID("{43826D1E-E718-42EE-BC55-A1E261C37BFE}")
    _methods_ = [
        COMMETHOD([], HRESULT, "BindToHandler", (["in"], ct.c_void_p, "binding"),
                  (["in"], ct.POINTER(GUID), "handler"), (["in"], ct.POINTER(GUID), "interface"),
                  (["out"], ct.POINTER(ct.c_void_p), "result")),
        COMMETHOD([], HRESULT, "GetParent", (["out"], ct.POINTER(ct.c_void_p), "parent")),
        COMMETHOD([], HRESULT, "GetDisplayName", (["in"], UINT, "kind"),
                  (["out"], ct.POINTER(ct.c_void_p), "name")),
        COMMETHOD([], HRESULT, "GetAttributes", (["in"], DWORD, "mask"),
                  (["out"], ct.POINTER(DWORD), "attributes")),
        COMMETHOD([], HRESULT, "Compare", (["in"], ct.c_void_p, "other"), (["in"], DWORD, "hint"),
                  (["out"], ct.POINTER(ct.c_int), "order")),
    ]


class IVirtualDesktopManager(IUnknown):
    _iid_ = GUID("{A5CD92FF-29BE-454C-8D04-D82879FB3F1B}")
    _methods_ = [
        COMMETHOD([], HRESULT, "IsWindowOnCurrentVirtualDesktop", (["in"], HWND, "window"),
                  (["out"], ct.POINTER(BOOL), "current")),
        COMMETHOD([], HRESULT, "GetWindowDesktopId", (["in"], HWND, "window"),
                  (["out"], ct.POINTER(GUID), "desktop")),
        COMMETHOD([], HRESULT, "MoveWindowToDesktop", (["in"], HWND, "window"),
                  (["in"], ct.POINTER(GUID), "desktop")),
    ]


CLSID_VirtualDesktopManager = GUID("{AA509086-5CA9-4C25-8F95-589D3C07B48A}")
