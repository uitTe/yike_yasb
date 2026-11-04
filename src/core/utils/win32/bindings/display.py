"""活动显示路径的公开 Windows 接口。"""

import ctypes as ct
from ctypes.wintypes import BOOL, DWORD, LONG, WCHAR, WORD

from core.utils.win32.bindings.user32 import user32
from core.utils.win32.structs import LUID


class DISPLAYCONFIG_RATIONAL(ct.Structure):
    _fields_ = [("Numerator", DWORD), ("Denominator", DWORD)]


class DISPLAYCONFIG_PATH_SOURCE_INFO(ct.Structure):
    _fields_ = [("adapterId", LUID), ("id", DWORD), ("modeInfoIdx", DWORD), ("statusFlags", DWORD)]


class DISPLAYCONFIG_PATH_TARGET_INFO(ct.Structure):
    _fields_ = [("adapterId", LUID), ("id", DWORD), ("modeInfoIdx", DWORD), ("outputTechnology", DWORD),
                ("rotation", DWORD), ("scaling", DWORD), ("refreshRate", DISPLAYCONFIG_RATIONAL),
                ("scanLineOrdering", DWORD), ("targetAvailable", BOOL), ("statusFlags", DWORD)]


class DISPLAYCONFIG_PATH_INFO(ct.Structure):
    _fields_ = [("sourceInfo", DISPLAYCONFIG_PATH_SOURCE_INFO),
                ("targetInfo", DISPLAYCONFIG_PATH_TARGET_INFO), ("flags", DWORD)]


class DISPLAYCONFIG_DEVICE_INFO_HEADER(ct.Structure):
    _fields_ = [("type", DWORD), ("size", DWORD), ("adapterId", LUID), ("id", DWORD)]


class DISPLAYCONFIG_SOURCE_DEVICE_NAME(ct.Structure):
    _fields_ = [("header", DISPLAYCONFIG_DEVICE_INFO_HEADER), ("viewGdiDeviceName", WCHAR * 32)]


class DISPLAYCONFIG_TARGET_DEVICE_NAME_FLAGS(ct.Structure):
    _fields_ = [("value", DWORD)]


class DISPLAYCONFIG_TARGET_DEVICE_NAME(ct.Structure):
    _fields_ = [("header", DISPLAYCONFIG_DEVICE_INFO_HEADER), ("flags", DISPLAYCONFIG_TARGET_DEVICE_NAME_FLAGS),
                ("outputTechnology", DWORD), ("edidManufactureId", WORD), ("edidProductCodeId", WORD),
                ("connectorInstance", DWORD), ("monitorFriendlyDeviceName", WCHAR * 64),
                ("monitorDevicePath", WCHAR * 128)]


user32.GetDisplayConfigBufferSizes.argtypes = [DWORD, ct.POINTER(DWORD), ct.POINTER(DWORD)]
user32.GetDisplayConfigBufferSizes.restype = LONG
user32.QueryDisplayConfig.argtypes = [DWORD, ct.POINTER(DWORD), ct.POINTER(DISPLAYCONFIG_PATH_INFO),
                                     ct.POINTER(DWORD), ct.c_void_p, ct.POINTER(DWORD)]
user32.QueryDisplayConfig.restype = LONG
user32.DisplayConfigGetDeviceInfo.argtypes = [ct.POINTER(DISPLAYCONFIG_DEVICE_INFO_HEADER)]
user32.DisplayConfigGetDeviceInfo.restype = LONG


def active_paths() -> tuple[tuple[str, str, str, int, int], ...]:
    paths_count, modes_count = DWORD(), DWORD()
    for _ in range(4):
        code = user32.GetDisplayConfigBufferSizes(2, ct.byref(paths_count), ct.byref(modes_count))
        if code:
            raise ct.WinError(code)
        paths = (DISPLAYCONFIG_PATH_INFO * paths_count.value)()
        # MODE_INFO 按 SDK 为 64 字节、8 字节对齐；此处只接收，不解析其模式联合体。
        modes = (ct.c_ulonglong * (8 * modes_count.value))()
        code = user32.QueryDisplayConfig(2, ct.byref(paths_count), paths, ct.byref(modes_count), modes, None)
        if code == 122:
            continue
        if code:
            raise ct.WinError(code)
        result = []
        for path in paths[:paths_count.value]:
            source, target = DISPLAYCONFIG_SOURCE_DEVICE_NAME(), DISPLAYCONFIG_TARGET_DEVICE_NAME()
            for value, kind, info in ((source, 1, path.sourceInfo), (target, 2, path.targetInfo)):
                value.header = DISPLAYCONFIG_DEVICE_INFO_HEADER(kind, ct.sizeof(value), info.adapterId, info.id)
                code = user32.DisplayConfigGetDeviceInfo(ct.byref(value.header))
                if code:
                    raise ct.WinError(code)
            result.append((source.viewGdiDeviceName, target.monitorDevicePath, target.monitorFriendlyDeviceName,
                           target.edidManufactureId, target.edidProductCodeId))
        return tuple(result)
    raise RuntimeError("显示拓扑在查询期间持续变化。")
