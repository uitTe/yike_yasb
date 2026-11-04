"""Windows SDK 的原生文件视图、浏览器宿主及分类回调接口。"""

import ctypes as ct
from ctypes.wintypes import BOOL, DWORD, HMENU, HWND, LPARAM, LPCSTR, LPCWSTR, MSG, POINT, RECT, UINT, WORD, WPARAM

from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

from core.utils.win32.structs import PROPERTYKEY, PROPVARIANT


class FOLDERSETTINGS(ct.Structure):
    _fields_ = [("ViewMode", UINT), ("fFlags", UINT)]


class SORTCOLUMN(ct.Structure):
    _fields_ = [("propkey", PROPERTYKEY), ("direction", ct.c_int)]


class CM_COLUMNINFO(ct.Structure):
    _fields_ = [("cbSize", DWORD), ("dwMask", DWORD), ("dwState", DWORD), ("uWidth", UINT),
                ("uDefaultWidth", UINT), ("uIdealWidth", UINT), ("wszName", ct.c_wchar * 80)]


class IColumnManager(IUnknown):
    _iid_ = GUID("{d8ec27bb-3f3b-4042-b10a-4acfd924d453}")
    _methods_ = [
        COMMETHOD([], HRESULT, "SetColumnInfo", (["in"], ct.POINTER(PROPERTYKEY), "key"),
                  (["in"], ct.POINTER(CM_COLUMNINFO), "info")),
        COMMETHOD([], HRESULT, "GetColumnInfo", (["in"], ct.POINTER(PROPERTYKEY), "key"),
                  (["in", "out"], ct.POINTER(CM_COLUMNINFO), "info")),
        COMMETHOD([], HRESULT, "GetColumnCount", (["in"], DWORD, "flags"), (["out"], ct.POINTER(UINT), "count")),
        COMMETHOD([], HRESULT, "GetColumns", (["in"], DWORD, "flags"),
                  (["out"], ct.POINTER(PROPERTYKEY), "keys"), (["in"], UINT, "count")),
        COMMETHOD([], HRESULT, "SetColumns", (["in"], ct.POINTER(PROPERTYKEY), "keys"), (["in"], UINT, "count")),
    ]


class IOleWindow(IUnknown):
    _iid_ = GUID("{00000114-0000-0000-C000-000000000046}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetWindow", (["out"], ct.POINTER(HWND), "window")),
        COMMETHOD([], HRESULT, "ContextSensitiveHelp", (["in"], BOOL, "enter")),
    ]


class IServiceProvider(IUnknown):
    _iid_ = GUID("{6D5140C1-7436-11CE-8034-00AA006009FA}")
    _methods_ = [
        COMMETHOD([], HRESULT, "QueryService", (["in"], ct.POINTER(GUID), "service"),
                  (["in"], ct.POINTER(GUID), "iid"),
                  (["out"], ct.POINTER(ct.POINTER(IUnknown)), "result")),
    ]


class IShellBrowser(IOleWindow):
    _iid_ = GUID("{000214E2-0000-0000-C000-000000000046}")


class IShellView(IOleWindow):
    _iid_ = GUID("{000214E3-0000-0000-C000-000000000046}")


IShellView._methods_ = [
    # 原始 HRESULT 保留 S_FALSE，以区分键盘消息是否被原生视图处理。
    COMMETHOD([], ct.c_long, "TranslateAccelerator", (["in"], ct.POINTER(MSG), "message")),
    COMMETHOD([], HRESULT, "EnableModeless", (["in"], BOOL, "enable")),
    COMMETHOD([], HRESULT, "UIActivate", (["in"], UINT, "state")),
    COMMETHOD([], HRESULT, "Refresh"),
    COMMETHOD([], HRESULT, "CreateViewWindow", (["in"], ct.POINTER(IShellView), "previous"),
              (["in"], ct.POINTER(FOLDERSETTINGS), "settings"),
              (["in"], ct.POINTER(IShellBrowser), "browser"), (["in"], ct.POINTER(RECT), "bounds"),
              (["out"], ct.POINTER(HWND), "window")),
    COMMETHOD([], HRESULT, "DestroyViewWindow"),
    COMMETHOD([], HRESULT, "GetCurrentInfo", (["out"], ct.POINTER(FOLDERSETTINGS), "settings")),
    COMMETHOD([], HRESULT, "AddPropertySheetPages", (["in"], DWORD, "reserved"),
              (["in"], ct.c_void_p, "callback"), (["in"], LPARAM, "parameter")),
    COMMETHOD([], HRESULT, "SaveViewState"),
    COMMETHOD([], HRESULT, "SelectItem", (["in"], ct.c_void_p, "pidl"), (["in"], UINT, "flags")),
    COMMETHOD([], HRESULT, "GetItemObject", (["in"], UINT, "selection"),
              (["in"], ct.POINTER(GUID), "iid"), (["out"], ct.POINTER(ct.POINTER(IUnknown)), "result")),
]


IShellBrowser._methods_ = [
    COMMETHOD([], HRESULT, "InsertMenusSB", (["in"], HMENU, "menu"),
              (["in", "out"], ct.POINTER(ct.c_long * 6), "widths")),
    COMMETHOD([], HRESULT, "SetMenuSB", (["in"], HMENU, "menu"), (["in"], ct.c_void_p, "descriptor"),
              (["in"], HWND, "active")),
    COMMETHOD([], HRESULT, "RemoveMenusSB", (["in"], HMENU, "menu")),
    COMMETHOD([], HRESULT, "SetStatusTextSB", (["in"], LPCWSTR, "text")),
    COMMETHOD([], HRESULT, "EnableModelessSB", (["in"], BOOL, "enable")),
    COMMETHOD([], HRESULT, "TranslateAcceleratorSB", (["in"], ct.POINTER(MSG), "message"), (["in"], WORD, "id")),
    COMMETHOD([], HRESULT, "BrowseObject", (["in"], ct.c_void_p, "pidl"), (["in"], UINT, "flags")),
    COMMETHOD([], HRESULT, "GetViewStateStream", (["in"], DWORD, "mode"),
              (["out"], ct.POINTER(ct.c_void_p), "stream")),
    COMMETHOD([], HRESULT, "GetControlWindow", (["in"], UINT, "id"), (["out"], ct.POINTER(HWND), "window")),
    COMMETHOD([], HRESULT, "SendControlMsg", (["in"], UINT, "id"), (["in"], UINT, "message"),
              (["in"], WPARAM, "wparam"), (["in"], LPARAM, "lparam"),
              (["out"], ct.POINTER(ct.c_ssize_t), "result")),
    COMMETHOD([], HRESULT, "QueryActiveShellView", (["out"], ct.POINTER(ct.POINTER(IShellView)), "view")),
    COMMETHOD([], HRESULT, "OnViewWindowActive", (["in"], ct.POINTER(IShellView), "view")),
    COMMETHOD([], HRESULT, "SetToolbarItems", (["in"], ct.c_void_p, "buttons"),
              (["in"], UINT, "count"), (["in"], UINT, "flags")),
]


class ICommDlgBrowser(IUnknown):
    _iid_ = GUID("{000214F1-0000-0000-C000-000000000046}")
    _methods_ = [
        COMMETHOD([], HRESULT, "OnDefaultCommand", (["in"], ct.POINTER(IShellView), "view")),
        COMMETHOD([], HRESULT, "OnStateChange", (["in"], ct.POINTER(IShellView), "view"), (["in"], DWORD, "change")),
        COMMETHOD([], HRESULT, "IncludeObject", (["in"], ct.POINTER(IShellView), "view"),
                  (["in"], ct.c_void_p, "pidl")),
    ]


class ICommDlgBrowser2(ICommDlgBrowser):
    _iid_ = GUID("{10339516-2894-11D2-9039-00C04F8EEB3E}")
    _methods_ = [
        COMMETHOD([], HRESULT, "Notify", (["in"], ct.POINTER(IShellView), "view"), (["in"], DWORD, "kind")),
        COMMETHOD([], HRESULT, "GetDefaultMenuText", (["in"], ct.POINTER(IShellView), "view"),
                  (["out"], ct.POINTER(ct.c_wchar), "text"), (["in"], ct.c_int, "capacity")),
        COMMETHOD([], HRESULT, "GetViewFlags", (["out"], ct.POINTER(DWORD), "flags")),
    ]


class IShellFolder(IUnknown):
    _iid_ = GUID("{000214E6-0000-0000-C000-000000000046}")
    _methods_ = [
        COMMETHOD([], HRESULT, "ParseDisplayName", (["in"], HWND, "window"), (["in"], ct.c_void_p, "binding"),
                  (["in"], ct.POINTER(ct.c_wchar), "name"), (["in", "out"], ct.POINTER(DWORD), "eaten"),
                  (["out"], ct.POINTER(ct.c_void_p), "pidl"), (["in", "out"], ct.POINTER(DWORD), "attributes")),
        COMMETHOD([], HRESULT, "EnumObjects", (["in"], HWND, "window"), (["in"], DWORD, "flags"),
                  (["out"], ct.POINTER(ct.POINTER(IUnknown)), "enumerator")),
        COMMETHOD([], HRESULT, "BindToObject", (["in"], ct.c_void_p, "pidl"), (["in"], ct.c_void_p, "binding"),
                  (["in"], ct.POINTER(GUID), "iid"), (["out"], ct.POINTER(ct.POINTER(IUnknown)), "result")),
        COMMETHOD([], HRESULT, "BindToStorage", (["in"], ct.c_void_p, "pidl"), (["in"], ct.c_void_p, "binding"),
                  (["in"], ct.POINTER(GUID), "iid"), (["out"], ct.POINTER(ct.POINTER(IUnknown)), "result")),
        COMMETHOD([], HRESULT, "CompareIDs", (["in"], LPARAM, "parameter"),
                  (["in"], ct.c_void_p, "left"), (["in"], ct.c_void_p, "right")),
        COMMETHOD([], HRESULT, "CreateViewObject", (["in"], HWND, "window"), (["in"], ct.POINTER(GUID), "iid"),
                  (["out"], ct.POINTER(ct.POINTER(IUnknown)), "result")),
        COMMETHOD([], HRESULT, "GetAttributesOf", (["in"], UINT, "count"),
                  (["in"], ct.POINTER(ct.c_void_p), "pidls"), (["in", "out"], ct.POINTER(DWORD), "attributes")),
        COMMETHOD([], HRESULT, "GetUIObjectOf", (["in"], HWND, "window"), (["in"], UINT, "count"),
                  (["in"], ct.POINTER(ct.c_void_p), "pidls"), (["in"], ct.POINTER(GUID), "iid"),
                  (["in", "out"], ct.POINTER(UINT), "reserved"),
                  (["out"], ct.POINTER(ct.POINTER(IUnknown)), "result")),
        COMMETHOD([], HRESULT, "GetDisplayNameOf", (["in"], ct.c_void_p, "pidl"), (["in"], UINT, "flags"),
                  (["out"], ct.c_void_p, "strret")),
        COMMETHOD([], HRESULT, "SetNameOf", (["in"], HWND, "window"), (["in"], ct.c_void_p, "pidl"),
                  (["in"], LPCWSTR, "name"), (["in"], UINT, "flags"), (["out"], ct.POINTER(ct.c_void_p), "result")),
    ]


class IFolderView(IUnknown):
    _iid_ = GUID("{CDE725B0-CCC9-4519-917E-325D72FAB4CE}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetCurrentViewMode", (["out"], ct.POINTER(UINT), "mode")),
        COMMETHOD([], HRESULT, "SetCurrentViewMode", (["in"], UINT, "mode")),
        COMMETHOD([], HRESULT, "GetFolder", (["in"], ct.POINTER(GUID), "iid"),
                  (["out"], ct.POINTER(ct.POINTER(IUnknown)), "result")),
        COMMETHOD([], HRESULT, "Item", (["in"], ct.c_int, "index"), (["out"], ct.POINTER(ct.c_void_p), "pidl")),
        COMMETHOD([], HRESULT, "ItemCount", (["in"], UINT, "flags"), (["out"], ct.POINTER(ct.c_int), "count")),
        COMMETHOD([], HRESULT, "Items", (["in"], UINT, "flags"), (["in"], ct.POINTER(GUID), "iid"),
                  (["out"], ct.POINTER(ct.POINTER(IUnknown)), "result")),
        COMMETHOD([], HRESULT, "GetSelectionMarkedItem", (["out"], ct.POINTER(ct.c_int), "index")),
        COMMETHOD([], HRESULT, "GetFocusedItem", (["out"], ct.POINTER(ct.c_int), "index")),
        COMMETHOD([], HRESULT, "GetItemPosition", (["in"], ct.c_void_p, "pidl"), (["out"], ct.POINTER(POINT), "point")),
        COMMETHOD([], HRESULT, "GetSpacing", (["in", "out"], ct.POINTER(POINT), "point")),
        COMMETHOD([], HRESULT, "GetDefaultSpacing", (["out"], ct.POINTER(POINT), "point")),
        COMMETHOD([], HRESULT, "GetAutoArrange"),
        COMMETHOD([], HRESULT, "SelectItem", (["in"], ct.c_int, "index"), (["in"], DWORD, "flags")),
        COMMETHOD([], HRESULT, "SelectAndPositionItems", (["in"], UINT, "count"),
                  (["in"], ct.POINTER(ct.c_void_p), "pidls"), (["in"], ct.POINTER(POINT), "points"),
                  (["in"], DWORD, "flags")),
    ]


class IFolderView2(IFolderView):
    _iid_ = GUID("{1AF3A467-214F-4298-908E-06B03E0B39F9}")
    _methods_ = [
        COMMETHOD([], HRESULT, "SetGroupBy", (["in"], ct.POINTER(PROPERTYKEY), "key"), (["in"], BOOL, "ascending")),
        COMMETHOD([], HRESULT, "GetGroupBy", (["out"], ct.POINTER(PROPERTYKEY), "key"),
                  (["out"], ct.POINTER(BOOL), "ascending")),
        COMMETHOD([], HRESULT, "SetViewProperty", (["in"], ct.c_void_p, "pidl"),
                  (["in"], ct.POINTER(PROPERTYKEY), "key"), (["in"], ct.POINTER(PROPVARIANT), "value")),
        COMMETHOD([], HRESULT, "GetViewProperty", (["in"], ct.c_void_p, "pidl"),
                  (["in"], ct.POINTER(PROPERTYKEY), "key"), (["out"], ct.POINTER(PROPVARIANT), "value")),
        COMMETHOD([], HRESULT, "SetTileViewProperties", (["in"], ct.c_void_p, "pidl"), (["in"], LPCWSTR, "properties")),
        COMMETHOD([], HRESULT, "SetExtendedTileViewProperties", (["in"], ct.c_void_p, "pidl"),
                  (["in"], LPCWSTR, "properties")),
        COMMETHOD([], HRESULT, "SetText", (["in"], ct.c_int, "kind"), (["in"], LPCWSTR, "text")),
        COMMETHOD([], HRESULT, "SetCurrentFolderFlags", (["in"], DWORD, "mask"), (["in"], DWORD, "flags")),
        COMMETHOD([], HRESULT, "GetCurrentFolderFlags", (["out"], ct.POINTER(DWORD), "flags")),
        COMMETHOD([], HRESULT, "GetSortColumnCount", (["out"], ct.POINTER(ct.c_int), "count")),
        COMMETHOD([], HRESULT, "SetSortColumns", (["in"], ct.POINTER(SORTCOLUMN), "columns"),
                  (["in"], ct.c_int, "count")),
        COMMETHOD([], HRESULT, "GetSortColumns", (["out"], ct.POINTER(SORTCOLUMN), "columns"),
                  (["in"], ct.c_int, "count")),
        COMMETHOD([], HRESULT, "GetItem", (["in"], ct.c_int, "index"), (["in"], ct.POINTER(GUID), "iid"),
                  (["out"], ct.POINTER(ct.POINTER(IUnknown)), "result")),
        COMMETHOD([], HRESULT, "GetVisibleItem", (["in"], ct.c_int, "start"), (["in"], BOOL, "previous"),
                  (["out"], ct.POINTER(ct.c_int), "index")),
        COMMETHOD([], HRESULT, "GetSelectedItem", (["in"], ct.c_int, "start"), (["out"], ct.POINTER(ct.c_int), "index")),
        COMMETHOD([], HRESULT, "GetSelection", (["in"], BOOL, "folder_if_empty"),
                  (["out"], ct.POINTER(ct.POINTER(IUnknown)), "selection")),
        COMMETHOD([], HRESULT, "GetSelectionState", (["in"], ct.c_void_p, "pidl"),
                  (["out"], ct.POINTER(DWORD), "flags")),
        COMMETHOD([], HRESULT, "InvokeVerbOnSelection", (["in"], LPCSTR, "verb")),
        COMMETHOD([], HRESULT, "SetViewModeAndIconSize", (["in"], ct.c_int, "mode"), (["in"], ct.c_int, "size")),
        COMMETHOD([], HRESULT, "GetViewModeAndIconSize", (["out"], ct.POINTER(ct.c_int), "mode"),
                  (["out"], ct.POINTER(ct.c_int), "size")),
        COMMETHOD([], HRESULT, "SetGroupSubsetCount", (["in"], UINT, "rows")),
        COMMETHOD([], HRESULT, "GetGroupSubsetCount", (["out"], ct.POINTER(UINT), "rows")),
        COMMETHOD([], HRESULT, "SetRedraw", (["in"], BOOL, "enable")),
        COMMETHOD([], HRESULT, "IsMoveInSameFolder"),
        COMMETHOD([], HRESULT, "DoRename"),
    ]
