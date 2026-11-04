"""正式文档的同卷替换、实际备份与版本核对原语。"""

import ctypes as ct
import hashlib
import os
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, model_validator

from core.desktop.shell.identity import (
    FileRecord,
    checked,
    open_handle,
    parent_access,
    read_record_from_handle,
)
from core.utils.win32.bindings.advapi32 import get_current_user_sid
from core.utils.win32.bindings.kernel32 import kernel32 as k
from core.utils.win32.constants import DELETE, GENERIC_READ, WAIT_ABANDONED, WAIT_OBJECT_0, WAIT_TIMEOUT


class DocumentConflictError(ValueError):
    pass


class DocumentRecoveryError(ValueError):
    pass


class FileVersion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    record: FileRecord | None
    digest: str | None

    @model_validator(mode="after")
    def validate_version(self):
        if (self.record is None) != (self.digest is None):
            raise ValueError("缺失文档的身份及摘要必须同时为空。")
        if self.digest is not None and (len(self.digest) != 64 or any(char not in "0123456789abcdef" for char in self.digest)):
            raise ValueError("文档摘要格式无效。")
        return self


@dataclass(frozen=True)
class DocumentSnapshot:
    version: FileVersion
    content: bytes | None


def read_all(handle: int) -> bytes:
    checked(k.SetFilePointerEx(handle, 0, None, 0))
    result = bytearray()
    buffer = ct.create_string_buffer(1024 * 1024)
    while True:
        count = ct.c_ulong()
        checked(k.ReadFile(handle, buffer, len(buffer), ct.byref(count), None))
        if not count.value:
            return bytes(result)
        result.extend(buffer.raw[:count.value])


@contextmanager
def protected_document(path: Path, *, exclusive: bool = False, allow_absent: bool = False):
    try:
        owner = open_handle(path, GENERIC_READ | (DELETE if exclusive else 0), share=1 if exclusive else 5)
    except OSError as exc:
        if allow_absent and exc.winerror == 2:
            yield DocumentSnapshot(FileVersion(record=None, digest=None), None)
            return
        raise
    with owner:
        record = read_record_from_handle(owner.value)
        if record.is_directory or record.identity.is_reparse:
            raise ValueError(f"正式文档必须为普通文件：{path}")
        content = read_all(owner.value)
        yield DocumentSnapshot(FileVersion(record=record, digest=hashlib.sha256(content).hexdigest()), content)


def snapshot(path: Path, *, allow_absent: bool = False) -> DocumentSnapshot:
    with protected_document(path, allow_absent=allow_absent) as result:
        return result


def write_flushed(path: Path, content: bytes, *, atomic: bool = False) -> None:
    target = path.with_name(path.name + f".pending.{uuid.uuid4().hex}") if atomic else path
    with target.open("xb") as output:
        output.write(content)
        output.flush()
        os.fsync(output.fileno())
    if atomic:
        if path.exists():
            backup = path.with_name(path.name + f".replaced.{uuid.uuid4().hex}")
            checked(k.ReplaceFileW(str(path), str(target), str(backup), 0, None, None))
        else:
            checked(k.MoveFileExW(str(target), str(path), 0))


def process_created() -> int:
    values = [ct.c_ulonglong() for _ in range(4)]
    checked(k.GetProcessTimes(k.GetCurrentProcess(), *(ct.byref(value) for value in values)))
    return values[0].value


def assert_d_drive(path: Path) -> None:
    if path.absolute().drive.upper() != "D:" or path.resolve().drive.upper() != "D:":
        raise ValueError(f"文档事务输出需要使用获授权的 D 盘目录：{path}")


class DocumentVersionStore:
    def __init__(self, root: Path):
        self.root = root.absolute()
        assert_d_drive(self.root)

    @contextmanager
    def locked(self, timeout_ms: int = 30000):
        from core.desktop.shell.identity import OwnedHandle

        with open_handle(self.root, parent_access(), share=3) as directory:
            record = read_record_from_handle(directory.value)
            if not record.is_directory or record.identity.is_reparse:
                raise ValueError("文档根目录必须是实际目录。")
            sid = get_current_user_sid()
            if not sid:
                raise RuntimeError("无法确定文档事务用户。")
            key = hashlib.sha256(f"{sid}:{record.identity.volume}:{record.identity.file_id}".encode()).hexdigest()
            with OwnedHandle(k.CreateMutexW(None, False, f"Global\\YASB.DocumentTxn.{key}")) as mutex:
                result = k.WaitForSingleObject(mutex.value, timeout_ms)
                if result == WAIT_TIMEOUT:
                    raise TimeoutError("文档事务仍由其他执行者处理。")
                if result not in (WAIT_OBJECT_0, WAIT_ABANDONED):
                    raise ct.WinError(ct.get_last_error())
                try:
                    yield record
                finally:
                    checked(k.ReleaseMutex(mutex.value))

    def replace(self, name: str, candidate: Path, backup: Path, *, absent: bool) -> None:
        formal = self.root / name
        if absent:
            ok = k.MoveFileExW(str(candidate), str(formal), 0)
        else:
            ok = k.ReplaceFileW(str(formal), str(candidate), str(backup), 0, None, None)
        if not ok:
            error = ct.get_last_error()
            if absent and error in (80, 183):
                raise DocumentConflictError(f"正式文档已由其他程序创建：{name}")
            raise ct.WinError(error)
