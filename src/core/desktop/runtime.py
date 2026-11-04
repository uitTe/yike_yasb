"""恢复进程使用的身份、互斥与用户目录保护。"""

import ctypes as ct
import sys
from dataclasses import dataclass
from pathlib import Path

import psutil
import win32security

from core.desktop.shell.identity import OwnedHandle, checked
from core.utils.win32.bindings.advapi32 import get_current_user_sid
from core.utils.win32.bindings.kernel32 import kernel32 as k
from settings import IS_FROZEN, SCRIPT_PATH


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    created: int
    sid: str
    session: int


def creation_ticks(handle: int) -> int:
    values = [ct.c_ulonglong() for _ in range(4)]
    checked(k.GetProcessTimes(handle, *(ct.byref(value) for value in values)))
    return values[0].value


def identity_of(pid: int) -> ProcessIdentity:
    with OwnedHandle(k.OpenProcess(0x100000 | 0x1000, False, pid)) as process:
        token = win32security.OpenProcessToken(process.value, 8)
        try:
            sid = win32security.ConvertSidToStringSid(win32security.GetTokenInformation(token, 1)[0])
        finally:
            token.Close()
        session = ct.c_ulong()
        checked(k.ProcessIdToSessionId(pid, ct.byref(session)))
        return ProcessIdentity(pid, creation_ticks(process.value), sid, session.value)


def owner_alive(pid: int, created: int) -> bool:
    value = k.OpenProcess(0x100000 | 0x1000, False, pid)
    if not value:
        error = ct.get_last_error()
        if error == 87:
            return False
        raise ct.WinError(error)
    with OwnedHandle(value) as process:
        result = k.WaitForSingleObject(process.value, 0)
        if result == 0:
            return False
        if result != 258:
            raise ct.WinError(ct.get_last_error())
        return creation_ticks(process.value) == created


def process_from_launcher(process: ProcessIdentity, launcher: ProcessIdentity) -> bool:
    if process == launcher:
        return True
    if process.sid != launcher.sid or process.session != launcher.session:
        return False
    for parent in psutil.Process(process.pid).parents():
        if parent.pid == launcher.pid:
            return identity_of(parent.pid) == launcher
    return False


def application_command() -> list[str]:
    return [str(Path(SCRIPT_PATH) / 'yasb.exe')] if IS_FROZEN else [sys.executable, "-B", str(Path(SCRIPT_PATH) / "main.py")]


def helper_command(role: str, *arguments: str) -> list[str]:
    if role != "restart_supervisor":
        raise ValueError("未知桌面辅助进程。")
    if IS_FROZEN:
        return [sys.executable, f"--desktop-{role}", *arguments]
    return [sys.executable, "-B", str(Path(SCRIPT_PATH) / "desktop_helper.py"), role, *arguments]


def user_acl():
    sid = get_current_user_sid()
    if not sid:
        raise RuntimeError("无法读取桌面恢复用户。")
    acl = win32security.ACL()
    for value in (win32security.ConvertStringSidToSid(sid),
                  win32security.CreateWellKnownSid(win32security.WinLocalSystemSid)):
        acl.AddAccessAllowedAceEx(2, 3, 0x1F01FF, value)
    return acl


def seal_directory(path: Path) -> None:
    win32security.SetNamedSecurityInfo(str(path), 1, ct.c_long(4 | 0x80000000).value,
                                     None, None, user_acl(), None)
