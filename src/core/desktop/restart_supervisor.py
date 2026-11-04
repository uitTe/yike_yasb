"""独立监督旧进程退出、固定入口启动与完整就绪确认。"""

import ctypes as ct
import os
import sys
import threading
import time
import uuid
from ctypes.wintypes import HANDLE
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QDialog, QLabel, QPushButton, QVBoxLayout

from core.desktop.ipc import MessageServer, call
from core.desktop.models import ReloadReceipt
from core.desktop.runtime import (
    ProcessIdentity,
    application_command,
    creation_ticks,
    helper_command,
    identity_of,
    owner_alive,
    process_from_launcher,
    seal_directory,
)
from core.desktop.shell.identity import FileRecord, OwnedHandle, checked, read_record, verify_record
from core.ui.document_version_store import DocumentVersionStore, assert_d_drive, snapshot, write_flushed
from core.utils.process import start_independent_process
from core.utils.win32.bindings.kernel32 import kernel32 as k
from core.utils.win32.bindings.user32 import user32 as u


class RestartRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    ticket_id: str
    phase: Literal["prepared", "armed", "committed", "old_exited", "starting", "ready", "failed", "cancelled"] = "prepared"
    old: ProcessIdentity
    supervisor: ProcessIdentity | None = None
    new: ProcessIdentity | None = None
    launcher: ProcessIdentity | None = None
    config_root: str
    config_identity: FileRecord
    data_root: str
    data_identity: FileRecord
    entry: tuple[str, ...]
    arguments: tuple[str, ...]
    cleanup: dict[str, bool]
    endpoint: str
    detail: str = ""
    created_at: int = Field(default_factory=time.time_ns)


def save_record(folder: Path, record: RestartRecord) -> None:
    with DocumentVersionStore(folder).locked():
        write_flushed(folder / "record.json", record.model_dump_json(indent=2).encode(), atomic=True)


def load_record(folder: Path) -> RestartRecord:
    assert_d_drive(folder)
    with DocumentVersionStore(folder).locked():
        record = RestartRecord.model_validate_json(snapshot(folder / "record.json").content)
    assert_d_drive(Path(record.config_root))
    assert_d_drive(Path(record.data_root))
    if uuid.UUID(hex=record.ticket_id).hex != folder.name or tuple(application_command()) != record.entry:
        raise RuntimeError("重载票据或固定入口不符。")
    verify_record(read_record(Path(record.config_root)), record.config_identity)
    verify_record(read_record(Path(record.data_root)), record.data_identity)
    required_cleanup = {"layout_saved", "desktop_restored", "hooks_removed", "services_stopped", "hosts_closed",
                        "views_released", "index_stopped"}
    if not required_cleanup.issubset(record.cleanup) or not all(record.cleanup.values()):
        raise RuntimeError("重载票据缺少完整清理确认。")
    return record


def prepare_restart(config_root: Path, data_root: Path, cleanup: dict[str, bool]) -> tuple[ReloadReceipt, Path]:
    root = data_root / "restart"
    assert_d_drive(root)
    root.mkdir(parents=True, exist_ok=True)
    folder = root / uuid.uuid4().hex
    folder.mkdir()
    seal_directory(folder)
    old = identity_of(os.getpid())
    arguments = tuple(arg for arg in sys.argv[1:] if arg != "--restart-wait")
    if "--restart-ticket" in arguments:
        index = arguments.index("--restart-ticket")
        arguments = arguments[:index] + arguments[index + 2:]
    record = RestartRecord(ticket_id=folder.name, old=old, config_root=str(config_root),
                           config_identity=read_record(config_root), data_root=str(data_root),
                           data_identity=read_record(data_root), entry=tuple(application_command()), arguments=arguments,
                           cleanup=cleanup, endpoint=f"\\\\.\\pipe\\YASB.Restart.{folder.name}")
    save_record(folder, record)
    pid, process = start_independent_process(helper_command("restart_supervisor", str(folder)), keep_handle=True)
    with OwnedHandle(process):
        launcher = identity_of(pid)
        until = time.monotonic() + 15
        while True:
            current = load_record(folder)
            if current.supervisor is not None:
                supervisor = identity_of(current.supervisor.pid)
                if supervisor != current.supervisor or not process_from_launcher(supervisor, launcher):
                    raise RuntimeError("监督执行进程与启动器身份不符。")
                break
            if time.monotonic() >= until:
                raise TimeoutError("监督执行进程尚未登记实际身份。")
            time.sleep(0.03)
        response = call(record.endpoint, {"ticket": folder.name, "op": "status"}, expected_server=supervisor)
    if response["phase"] != "armed":
        raise RuntimeError(f"重载监督未确认接管：{response}")
    return ReloadReceipt(folder.name, str(folder / "record.json")), folder


def commit_restart(folder: Path) -> None:
    record = load_record(folder)
    response = call(record.endpoint, {"ticket": folder.name, "op": "commit"}, expected_server=record.supervisor)
    if response["phase"] != "committed":
        raise RuntimeError("重载交接提交尚未确认。")


def cancel_restart(folder: Path) -> None:
    record = load_record(folder)
    response = call(record.endpoint, {"ticket": folder.name, "op": "cancel"}, expected_server=record.supervisor)
    if response["phase"] != "cancelled":
        raise RuntimeError("重载取消尚未确认。")


def notify_ready(folder: Path, evidence: dict) -> None:
    record = load_record(folder)
    if record.phase != "starting" or record.new != identity_of(os.getpid()):
        raise RuntimeError("新实例与重载票据不符。")
    response = call(record.endpoint, {"ticket": folder.name, "op": "ready", "evidence": evidence},
                    expected_server=record.supervisor)
    if response["phase"] != "ready":
        raise RuntimeError("监督进程尚未确认完整就绪。")


def register_startup(folder: Path) -> None:
    record = load_record(folder)
    if record.phase != "starting":
        raise RuntimeError("重载票据没有授权启动新实例。")
    response = call(record.endpoint, {"ticket": folder.name, "op": "startup"}, expected_server=record.supervisor)
    if response["phase"] != "starting":
        raise RuntimeError("新实例执行身份尚未登记。")


def unfinished_restarts(data_root: Path) -> tuple[str, ...]:
    assert_d_drive(data_root)
    root = data_root / "restart"
    if not root.exists():
        return ()
    issues = []
    for path in sorted(root.glob("*/record.json")):
        try:
            record = RestartRecord.model_validate_json(snapshot(path).content)
            if record.phase in ("ready", "cancelled"):
                continue
            record = load_record(path.parent)
            if record.supervisor is not None and owner_alive(record.supervisor.pid, record.supervisor.created):
                continue
            old_alive = owner_alive(record.old.pid, record.old.created)
            new_alive = record.new is not None and owner_alive(record.new.pid, record.new.created)
            issues.append(f"{path}\n阶段：{record.phase}；旧实例存活：{old_alive}；新实例存活：{new_alive}；监督进程已结束。")
        except (OSError, ValueError, RuntimeError) as error:
            issues.append(f"{path}\n票据尚未完成核对：{error}")
    return tuple(issues)


class RestartSupervisor:
    def __init__(self, folder: Path):
        self.folder, self.record = folder, load_record(folder)
        self.lock = threading.RLock()
        self.me = identity_of(os.getpid())
        if self.record.old.sid != self.me.sid or self.record.old.session != self.me.session:
            raise RuntimeError("监督会话与旧实例不符。")
        self.parent = OwnedHandle(k.OpenProcess(0x100000 | 0x1000, False, self.record.old.pid))
        if creation_ticks(self.parent.value) != self.record.old.created:
            raise RuntimeError("监督持有的旧进程身份不符。")
        self.cancel = OwnedHandle(k.CreateEventW(None, True, False, None))
        self.server = MessageServer(self.record.endpoint)
        self._old_exited = False
        self._committed = False
        self._server_error = None
        self.new_started_at = None
        self.new_handle = None
        self.launcher_handle = None
        self.record.supervisor, self.record.phase = self.me, "armed"
        save_record(folder, self.record)
        self.server_thread = threading.Thread(target=self._serve, name="RestartControl", daemon=True)
        self.wait_thread = threading.Thread(target=self._wait_old, name="RestartWait", daemon=True)
        self.server_thread.start()
        self.wait_thread.start()

    def _phase(self, phase: str, detail: str = "") -> None:
        self.record.phase, self.record.detail = phase, detail
        save_record(self.folder, self.record)

    def _serve(self):
        try:
            while self.record.phase not in ("ready", "cancelled"):
                self.server.serve_once(self.handle)
        except BaseException as error:
            with self.lock:
                self._server_error = error
                self._phase("failed", f"监督控制通道失败：{error}")

    def handle(self, message, peer):
        with self.lock:
            if message.get("ticket") != self.record.ticket_id:
                raise RuntimeError("监督控制票据不符。")
            operation = message.get("op")
            if operation == "commit":
                if peer != self.record.old or self.record.phase not in ("armed", "committed"):
                    raise RuntimeError("重载提交执行者或阶段不符。")
                self._phase("committed")
                self._committed = True
                if self._old_exited:
                    raise RuntimeError("旧实例在提交确认前已经结束。")
            elif operation == "cancel":
                if peer != self.record.old:
                    raise RuntimeError("重载取消执行者不符。")
                self._phase("cancelled", "已经取消重载；已启动实例的实际身份继续保留")
                checked(k.SetEvent(self.cancel.value))
            elif operation == "startup":
                if self.record.phase != "starting" or self.record.launcher is None or not process_from_launcher(peer, self.record.launcher):
                    raise RuntimeError("新实例不属于已授权的启动器。")
                if self.record.new is not None and self.record.new != peer:
                    raise RuntimeError("票据已经登记其他执行进程。")
                if self.new_handle is None:
                    self.new_handle = OwnedHandle(k.OpenProcess(0x100000 | 0x1000, False, peer.pid))
                self.record.new = peer
                save_record(self.folder, self.record)
            elif operation == "ready":
                if self.record.phase != "starting" or peer != self.record.new:
                    raise RuntimeError("新实例就绪执行者或阶段不符。")
                evidence = message.get("evidence", {})
                if evidence.get("config_root") != self.record.config_root or evidence.get("data_root") != self.record.data_root:
                    raise RuntimeError("新实例配置或数据目录与票据不符。")
                verify_record(read_record(Path(evidence["config_root"])), self.record.config_identity)
                verify_record(read_record(Path(evidence["data_root"])), self.record.data_identity)
                required = {"transactions", "services", "hosts", "views", "index"}
                if set(evidence.get("checks", {})) != required or not all(evidence["checks"].values()):
                    raise RuntimeError("新实例尚未满足全部就绪条件。")
                if not evidence.get("windows"):
                    raise RuntimeError("新实例没有提供可核对的宿主窗口。")
                for hwnd in evidence["windows"]:
                    pid = ct.c_ulong()
                    if not u.IsWindow(hwnd):
                        raise RuntimeError("新实例宿主已经失效。")
                    u.GetWindowThreadProcessId(hwnd, ct.byref(pid))
                    if pid.value != peer.pid:
                        raise RuntimeError("宿主窗口不属于新实例。")
                self._phase("ready")
            elif operation != "status":
                raise ValueError("未知监督请求。")
            return {"ticket": self.record.ticket_id, "phase": self.record.phase, "detail": self.record.detail}

    def _wait_old(self):
        handles = (HANDLE * 2)(self.cancel.value, self.parent.value)
        result = k.WaitForMultipleObjects(2, handles, False, 0xFFFFFFFF)
        with self.lock:
            if result == 0:
                return
            if result != 1:
                self._phase("failed", f"等待旧实例失败：{ct.get_last_error()}")
                return
            self._old_exited = True
            if not self._committed:
                self._phase("cancelled", "旧实例在重载提交前结束")
                self.wake()
                return
            self._phase("old_exited")
            try:
                self._start_new()
            except Exception as error:
                self._phase("failed", f"新实例启动失败：{error}")

    def _start_new(self):
        if self._new_alive():
            raise RuntimeError("已有新实例仍然存活，不能重复启动。")
        verify_record(read_record(Path(self.record.config_root)), self.record.config_identity)
        verify_record(read_record(Path(self.record.data_root)), self.record.data_identity)
        self._phase("starting")
        self.new_started_at = time.monotonic()
        variables = {"YASB_DESKTOP_DATA_DIRECTORY": self.record.data_root,
                     "YASB_CONFIG_DIRECTORY": self.record.config_root}
        previous = {name: os.environ.get(name) for name in variables}
        try:
            os.environ.update(variables)
            pid, handle = start_independent_process([*application_command(), *self.record.arguments,
                                                    "--restart-ticket", str(self.folder)], keep_handle=True)
        finally:
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
        if self.launcher_handle is not None:
            self.launcher_handle.close()
        self.launcher_handle = OwnedHandle(handle)
        self.record.launcher = identity_of(pid)
        self.record.new = None
        save_record(self.folder, self.record)

    def _new_alive(self):
        return any(process is not None and owner_alive(process.pid, process.created)
                   for process in (self.record.new, self.record.launcher))

    def retry(self):
        with self.lock:
            if not self._old_exited:
                raise RuntimeError("旧实例尚未结束。")
            if self._new_alive():
                raise RuntimeError("新实例仍然运行，请先检查其实际状态。")
            try:
                self._start_new()
            except Exception as error:
                self._phase("failed", f"新实例启动失败：{error}")

    def wake(self):
        def request_status():
            call(self.record.endpoint, {"ticket": self.record.ticket_id, "op": "status"}, expected_server=self.me)

        threading.Thread(target=request_status, name="RestartWake", daemon=True).start()


def main(arguments=None) -> int:
    folder = Path((arguments or sys.argv[1:])[0])
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    supervisor = RestartSupervisor(folder)
    dialog = QDialog()
    dialog.setWindowTitle("YASB 重新加载状态")
    layout = QVBoxLayout(dialog)
    label = QLabel()
    label.setWordWrap(True)
    layout.addWidget(label)
    retry, cancel = QPushButton("重新启动"), QPushButton("取消监督")
    layout.addWidget(retry)
    layout.addWidget(cancel)
    retry.clicked.connect(supervisor.retry)

    def cancel_requested():
        with supervisor.lock:
            supervisor._phase("cancelled", "用户已经取消监督，实际新实例身份继续保留")
            checked(k.SetEvent(supervisor.cancel.value))
        supervisor.wake()

    cancel.clicked.connect(cancel_requested)

    def poll():
        with supervisor.lock:
            record = supervisor.record
            if record.phase in ("ready", "cancelled") and not supervisor.server.active:
                app.quit()
                return
            if record.phase == "starting" and record.launcher is not None:
                if not supervisor._new_alive():
                    supervisor._phase("failed", "新实例在完整就绪前退出")
                elif supervisor.new_started_at is not None and time.monotonic() - supervisor.new_started_at > 30:
                    supervisor._phase("failed", "新实例仍然存活，完整就绪尚未确认")
            if record.phase == "failed":
                label.setText(record.detail)
                retry.setEnabled(supervisor._old_exited and not supervisor._new_alive())
                dialog.show()

    timer = QTimer()
    timer.timeout.connect(poll)
    timer.start(200)
    app.exec()
    supervisor.wait_thread.join(timeout=5)
    supervisor.server_thread.join(timeout=5)
    if supervisor.wait_thread.is_alive() or supervisor.server_thread.is_alive():
        raise RuntimeError("监督进程的工作线程尚未结束。")
    supervisor.parent.close()
    supervisor.cancel.close()
    if supervisor.new_handle is not None:
        supervisor.new_handle.close()
    if supervisor.launcher_handle is not None:
        supervisor.launcher_handle.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
