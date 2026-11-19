"""降低检查进程的完整性级别，验证真实 UIPI 拒绝访问。"""

import subprocess
import sys

import win32api
import win32security

if sys.argv[1] != "--child":
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), 0x88)
    try:
        win32security.SetTokenInformation(
            token, win32security.TokenIntegrityLevel,
            (win32security.ConvertStringSidToSid("S-1-16-4096"), 32),
        )
    finally:
        token.Close()
    # 新进程在首次连接 Windows 界面子系统前继承低完整性身份。
    raise SystemExit(subprocess.run([sys.executable, "-B", __file__, "--child", *sys.argv[1:]]).returncode)

from core.utils.win32.bindings.user32 import user32
from core.utils.win32.window_actions import (
    _fit_window_to_monitor,
    fit_window_to_monitor,
    release_covering_app_windows,
)

target, reference = map(int, sys.argv[2:])

try:
    _fit_window_to_monitor(target, reference, None)
except PermissionError as error:
    assert error.winerror == 5
else:
    raise AssertionError("真实 Windows 接口没有拒绝低完整性进程的位置修改")

assert not fit_window_to_monitor(target, reference)
assert not release_covering_app_windows(target, [target, reference])
assert user32.IsWindow(target) and user32.IsWindow(reference)
print("permission_denied_isolated", flush=True)
