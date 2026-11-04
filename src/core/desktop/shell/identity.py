"""公共配置事务及进程通信使用的文件身份和原生句柄。"""

import ctypes as ct
import os
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

from core.utils.win32.bindings.kernel32 import kernel32 as k
from core.utils.win32.constants import (
    FILE_ADD_FILE,
    FILE_ADD_SUBDIRECTORY,
    FILE_ATTRIBUTE_DIRECTORY,
    FILE_ATTRIBUTE_REPARSE_POINT,
    FILE_FLAG_BACKUP_SEMANTICS,
    FILE_FLAG_OPEN_REPARSE_POINT,
    FILE_LIST_DIRECTORY,
    FILE_READ_ATTRIBUTES,
    FILE_READ_EA,
    FILE_SHARE_READ,
    FILE_SHARE_WRITE,
    INVALID_HANDLE_VALUE,
    READ_CONTROL,
    SYNCHRONIZE,
)
from core.utils.win32.structs import FILE_BASIC_INFO, FILE_ID_INFO, FILE_STANDARD_INFO


def checked(success: object) -> None:
    if not success:
        raise ct.WinError(ct.get_last_error())


@dataclass(frozen=True)
class FileIdentity:
    volume: int
    file_id: int
    is_reparse: bool


@dataclass(frozen=True)
class FileRecord:
    identity: FileIdentity
    size: int
    created: int
    modified: int
    attributes: int
    links: int

    @property
    def is_directory(self) -> bool:
        return bool(self.attributes & FILE_ATTRIBUTE_DIRECTORY)


class OwnedHandle:
    def __init__(self, value: int):
        if value in (None, 0, INVALID_HANDLE_VALUE, ct.c_void_p(-1).value):
            raise ct.WinError(ct.get_last_error())
        self._value: int | None = value

    @property
    def value(self) -> int:
        if self._value is None:
            raise RuntimeError("原生句柄已经关闭。")
        return self._value

    def close(self) -> None:
        if self._value is not None:
            checked(k.CloseHandle(self._value))
            self._value = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


def open_handle(path: Path, access: int = FILE_READ_ATTRIBUTES, *, share: int = 7,
                open_target: bool = False) -> OwnedHandle:
    flags = FILE_FLAG_BACKUP_SEMANTICS | (0 if open_target else FILE_FLAG_OPEN_REPARSE_POINT)
    return OwnedHandle(k.CreateFileW(str(path.absolute()), access, share, None, 3, flags, None))


def read_record_from_handle(handle: int) -> FileRecord:
    identity, basic, standard = FILE_ID_INFO(), FILE_BASIC_INFO(), FILE_STANDARD_INFO()
    for info_class, value in ((18, identity), (0, basic), (1, standard)):
        checked(k.GetFileInformationByHandleEx(handle, info_class, ct.byref(value), ct.sizeof(value)))
    return FileRecord(FileIdentity(identity.VolumeSerialNumber, int.from_bytes(identity.FileId, "little"),
                                   bool(basic.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT)),
                      standard.EndOfFile, basic.CreationTime, basic.LastWriteTime,
                      basic.FileAttributes, standard.NumberOfLinks)


def read_record(path: Path, *, open_target: bool = False) -> FileRecord:
    with open_handle(path, open_target=open_target) as owner:
        return read_record_from_handle(owner.value)


def verify_record(actual: FileRecord, expected: FileRecord) -> None:
    if (actual.identity, actual.created, actual.is_directory) != (
            expected.identity, expected.created, expected.is_directory):
        raise ValueError("来源对象身份或类型发生变化。")
    if not actual.is_directory and (actual.size, actual.modified) != (expected.size, expected.modified):
        raise ValueError("来源对象内容属性发生变化。")


def parent_access(*, target_directory: bool | None = None, copy_ea: bool = False) -> int:
    return (FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES | READ_CONTROL | SYNCHRONIZE
            | (FILE_READ_EA if copy_ea else 0)
            | (0 if target_directory is None else FILE_ADD_SUBDIRECTORY if target_directory else FILE_ADD_FILE))


@contextmanager
def pin_parent_chain(parent: Path, *, allowed_root: Path, target_directory: bool | None = None):
    root, parent = Path(os.path.abspath(allowed_root)), Path(os.path.abspath(parent))
    relative = parent.relative_to(root)
    with ExitStack() as stack:
        paths = [root]
        for part in relative.parts:
            paths.append(paths[-1] / part)
        for index, path in enumerate(paths):
            access = parent_access(target_directory=target_directory if index == len(paths) - 1 else None)
            owner = stack.enter_context(open_handle(path, access, share=FILE_SHARE_READ | FILE_SHARE_WRITE))
            record = read_record_from_handle(owner.value)
            if not record.is_directory or record.identity.is_reparse:
                raise ValueError(f"父目录类型无效或包含重解析点：{path}")
        yield owner
