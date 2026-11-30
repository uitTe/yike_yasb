"""创建一个不再处理消息的窗口，供标题读取的阻塞行为检查使用。"""

import ctypes
import sys
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = wintypes.LPARAM
user32.RegisterClassW.argtypes = [ctypes.c_void_p]
user32.RegisterClassW.restype = wintypes.ATOM


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


def main() -> int:
    title = sys.argv[1]
    instance = kernel32.GetModuleHandleW(None)
    proc = ctypes.WINFUNCTYPE(wintypes.LPARAM, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)(
        ("DefWindowProcW", user32)
    )
    window_class = WNDCLASSW()
    window_class.lpfnWndProc = ctypes.cast(proc, ctypes.c_void_p)
    window_class.hInstance = instance
    window_class.lpszClassName = "YasbHungWindowProbe"
    if not user32.RegisterClassW(ctypes.byref(window_class)):
        error = ctypes.get_last_error()
        if error != 1410:
            raise OSError(error, "窗口类注册失败")
    hwnd = user32.CreateWindowExW(0, "YasbHungWindowProbe", title, 0x80000000, 400, 300, 280, 140, None, None, instance, None)
    if not hwnd:
        raise OSError(ctypes.get_last_error(), "窗口创建失败")
    print(int(hwnd), flush=True)
    time.sleep(600)
    return 0


if __name__ == "__main__":
    sys.exit(main())
