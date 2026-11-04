"""两份配置的持久化意图、实际版本保留及启动恢复。"""

import hashlib
import os
import time
import uuid
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from core.desktop.shell.identity import FileRecord, pin_parent_chain, read_record, verify_record
from core.ui.document_version_store import (
    DocumentConflictError,
    DocumentRecoveryError,
    DocumentSnapshot,
    DocumentVersionStore,
    FileVersion,
    assert_d_drive,
    process_created,
    protected_document,
    snapshot,
    write_flushed,
)

DOCUMENTS = ("config.yaml", "desktop.yaml")


class DocumentReplaceRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    attempt: int = Field(ge=1)
    baseline: FileVersion
    candidate: FileVersion
    result: Literal["not_started", "verified", "conflict", "unknown"] = "not_started"
    win32_error: int | None = None


class TxnRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    txn_id: str
    version: Literal[3] = 3
    kind: Literal["config"] = "config"
    root_identity: FileRecord
    owner_pid: int
    owner_created: int
    started_at: int = Field(default_factory=time.time_ns)
    resolves: list[str] = Field(default_factory=list)
    stage: Literal["preparing", "prepared", "config_saved", "pair_saved", "validated", "archived",
                   "conflict", "needs_review"] = "preparing"
    outcome: Literal["pending", "committed", "not_applied", "conflict", "needs_review"] = "pending"
    before: dict[str, FileVersion]
    after_hashes: dict[str, str]
    documents: dict[str, list[DocumentReplaceRecord]]


@dataclass(frozen=True)
class ConfigCommit:
    commit_id: str
    config: bytes
    desktop: bytes
    versions: tuple[FileVersion, FileVersion]

    def snapshots(self) -> dict[str, DocumentSnapshot]:
        return {name: DocumentSnapshot(version, content if version.record is not None else None)
                for name, version, content in zip(DOCUMENTS, self.versions, (self.config, self.desktop), strict=True)}


@dataclass
class ConfigWriteSession:
    transaction: ConfigTransaction
    record: TxnRecord
    resources: ExitStack
    results: list[DocumentSnapshot] = field(default_factory=list)
    pending_name: str | None = None

    def publish_next(self) -> None:
        if self.pending_name is not None or len(self.results) >= len(DOCUMENTS):
            raise RuntimeError("当前事务不允许开始下一次替换。")
        self.pending_name = DOCUMENTS[len(self.results)]
        self.transaction._publish(self.record, self.pending_name)

    def confirm_next(self) -> None:
        if self.pending_name is None:
            raise RuntimeError("没有等待核对的正式替换。")
        name = self.pending_name
        item = self.record.documents[name][-1]
        result = self.transaction._verify_replacement(self.record, name, item, self.resources)
        self.results.append(result)
        self.pending_name = None
        self.record.stage = "config_saved" if len(self.results) == 1 else "pair_saved"
        self.transaction._save(self.record)

    def apply_next(self) -> None:
        self.publish_next()
        self.confirm_next()

    def commit(self) -> ConfigCommit:
        if len(self.results) != len(DOCUMENTS) or self.pending_name is not None:
            raise RuntimeError("两份文档尚未全部确认。")
        return self.transaction._commit_result(self.record, *self.results)


def validate_pair(config: bytes, desktop: bytes) -> None:
    from core.config import parse_env
    from core.ui.config_document import validate_file_structure
    from core.validation.config import YasbConfig
    from core.validation.desktop import DesktopConfig, validate_runtime

    first, second = yaml.safe_load(config), yaml.safe_load(desktop)
    validate_file_structure("config", first)
    validate_file_structure("desktop", second)
    validate_runtime(YasbConfig.model_validate(parse_env(first)), DesktopConfig.model_validate(parse_env(second)))


def candidate_matches(actual: FileVersion, expected: FileVersion) -> bool:
    return (actual.record is not None and expected.record is not None
            and actual.record.identity == expected.record.identity and actual.digest == expected.digest)


class ConfigTransaction:
    def __init__(self, root: Path):
        self.store = DocumentVersionStore(root)
        self.root = self.store.root
        self.transactions = self.root / "config_txn"

    def _folder(self, record: TxnRecord) -> Path:
        if uuid.UUID(hex=record.txn_id).hex != record.txn_id:
            raise DocumentRecoveryError("事务目录标识无效。")
        return self.transactions / record.txn_id

    def _save(self, record: TxnRecord) -> None:
        write_flushed(self._folder(record) / "record.json", record.model_dump_json(indent=2).encode(), atomic=True)

    def _check_record(self, record: TxnRecord, folder: Path, root: FileRecord) -> None:
        if folder != self._folder(record):
            raise DocumentRecoveryError("事务记录与目录标识不符。")
        verify_record(root, record.root_identity)
        self._check_directory(folder, root)
        if set(record.before) != set(DOCUMENTS) or set(record.after_hashes) != set(DOCUMENTS) or set(record.documents) != set(DOCUMENTS):
            raise DocumentRecoveryError("配置事务文档集合无效。")
        if record.stage == "archived" and record.outcome not in ("committed", "not_applied"):
            raise DocumentRecoveryError("事务终结结果与阶段矛盾。")
        for name in DOCUMENTS:
            attempts = record.documents[name]
            if [item.attempt for item in attempts] != list(range(1, len(attempts) + 1)):
                raise DocumentRecoveryError("事务替换尝试顺序无效。")
            if any(item.baseline != record.before[name] for item in attempts):
                raise DocumentRecoveryError("事务基线发生变化。")
            if any(item.candidate.record is None or item.candidate.digest != record.after_hashes[name] for item in attempts):
                raise DocumentRecoveryError("候选身份或摘要与意图不符。")

    def _check_directory(self, path: Path, root: FileRecord) -> None:
        assert_d_drive(path)
        actual = read_record(path)
        if not actual.is_directory or actual.identity.is_reparse or actual.identity.volume != root.identity.volume:
            raise DocumentRecoveryError(f"事务目录类型或同卷条件不符：{path}")

    def _candidate(self, record: TxnRecord, name: str, attempt: int) -> Path:
        return self._folder(record) / "candidate" / f"{name}.{attempt}"

    def _backup(self, record: TxnRecord, name: str, attempt: int) -> Path:
        return self._folder(record) / "replaced" / f"{name}.{attempt}"

    def _after(self, record: TxnRecord, name: str) -> bytes:
        data = (self._folder(record) / "after" / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != record.after_hashes[name]:
            raise DocumentRecoveryError("事务候选完整内容损坏。")
        return data

    def _new_attempt(self, record: TxnRecord, name: str) -> DocumentReplaceRecord:
        attempts = record.documents[name]
        path = self._candidate(record, name, len(attempts) + 1)
        self._check_directory(path.parent, record.root_identity)
        write_flushed(path, self._after(record, name))
        item = DocumentReplaceRecord(attempt=len(attempts) + 1, baseline=record.before[name],
                                     candidate=snapshot(path).version)
        if item.candidate.record.identity.volume != record.root_identity.identity.volume:
            raise DocumentRecoveryError("候选文档与正式目录不在同一卷。")
        attempts.append(item)
        self._save(record)
        return item

    def _issue(self, record: TxnRecord, kind: Literal["conflict", "needs_review"], detail: str) -> None:
        record.stage = kind
        record.outcome = kind
        self._save(record)
        error = DocumentConflictError if kind == "conflict" else DocumentRecoveryError
        raise error(f"{detail}；事务材料：{self._folder(record)}")

    def _verify_replacement(self, record: TxnRecord, name: str, item: DocumentReplaceRecord,
                            stack: ExitStack) -> DocumentSnapshot:
        try:
            return self._verify_protected(record, name, item, stack)
        except OSError as exc:
            item.result, item.win32_error = "unknown", exc.winerror
            self._issue(record, "needs_review", f"无法取得实际替换结果保护：{name}，错误 {exc.winerror}")

    def _verify_protected(self, record: TxnRecord, name: str, item: DocumentReplaceRecord,
                          stack: ExitStack) -> DocumentSnapshot:
        backup = self._backup(record, name, item.attempt)
        if item.baseline.record is not None:
            actual = stack.enter_context(protected_document(backup, exclusive=True))
            if actual.version != item.baseline:
                item.result = "conflict"
                self._issue(record, "conflict", f"实际被替换文档与基线不同：{name}")
            original = (self._folder(record) / "before" / name).read_bytes()
            if actual.content != original:
                self._issue(record, "needs_review", f"完整基线证据不一致：{name}")
        elif backup.exists():
            self._issue(record, "needs_review", f"首次创建出现意外备份：{name}")
        formal = stack.enter_context(protected_document(self.root / name, exclusive=True))
        if not candidate_matches(formal.version, item.candidate) or formal.content != self._after(record, name):
            self._issue(record, "needs_review", f"正式文档与候选不符：{name}")
        item.result = "verified"
        return formal

    def _publish(self, record: TxnRecord, name: str) -> None:
        current = snapshot(self.root / name, allow_absent=True)
        if current.version != record.before[name]:
            if current.content is not None:
                write_flushed(self._folder(record) / "observed" / f"{name}.{uuid.uuid4().hex}", current.content)
            self._issue(record, "conflict", f"正式文档已经改变：{name}")
        item = record.documents[name][-1]
        try:
            self.store.replace(name, self._candidate(record, name, item.attempt),
                               self._backup(record, name, item.attempt), absent=item.baseline.record is None)
        except DocumentConflictError:
            item.result = "conflict"
            self._issue(record, "conflict", f"首次创建竞争：{name}")
        except OSError as exc:
            item.result, item.win32_error = "unknown", exc.winerror
            self._issue(record, "needs_review", f"替换结果需要核对：{name}，错误 {exc.winerror}")

    def _apply(self, record: TxnRecord, name: str, stack: ExitStack) -> DocumentSnapshot:
        self._publish(record, name)
        return self._verify_replacement(record, name, record.documents[name][-1], stack)

    def _commit_result(self, record: TxnRecord, first: DocumentSnapshot, second: DocumentSnapshot) -> ConfigCommit:
        if first.content is None or second.content is None:
            raise DocumentRecoveryError("正式配置缺失。")
        validate_pair(first.content, second.content)
        record.stage = "validated"
        self._save(record)
        record.stage, record.outcome = "archived", "committed"
        self._save(record)
        return ConfigCommit(record.txn_id, first.content, second.content, (first.version, second.version))

    def save(self, documents: dict[str, bytes], baseline: dict[str, DocumentSnapshot], *,
             resolve_transactions: tuple[str, ...] = ()) -> ConfigCommit:
        with self.prepare(documents, baseline, resolve_transactions=resolve_transactions) as session:
            for _ in DOCUMENTS:
                session.apply_next()
            return session.commit()

    @contextmanager
    def prepare(self, documents: dict[str, bytes], baseline: dict[str, DocumentSnapshot], *,
                resolve_transactions: tuple[str, ...] = ()):
        if set(documents) != set(DOCUMENTS) or set(baseline) != set(DOCUMENTS):
            raise ValueError("配置事务必须包含固定的两份文档。")
        validate_pair(documents[DOCUMENTS[0]], documents[DOCUMENTS[1]])
        with self.store.locked() as root, ExitStack() as stack:
            if resolve_transactions:
                pending = []
                for folder in self.transactions.iterdir():
                    path = folder / "record.json"
                    if not folder.is_dir() or not path.is_file():
                        continue
                    previous = TxnRecord.model_validate_json(path.read_bytes())
                    self._check_record(previous, folder, root)
                    if previous.stage != "archived" and previous.stage != "preparing":
                        if previous.stage not in ("conflict", "needs_review"):
                            raise DocumentRecoveryError("必须先恢复尚未核对的事务。")
                        pending.append(previous.txn_id)
                if set(pending) != set(resolve_transactions):
                    raise DocumentConflictError("待处理事务已经变化，请重新选择版本。")
            else:
                self._recover_locked(root)
            for name in DOCUMENTS:
                current = stack.enter_context(protected_document(self.root / name, allow_absent=True))
                if current != baseline[name]:
                    raise DocumentConflictError(f"配置文件已被其他程序修改：{name}")
            txn_id = uuid.uuid4().hex
            folder = self.transactions / txn_id
            assert_d_drive(self.transactions)
            self.transactions.mkdir(exist_ok=True)
            self._check_directory(self.transactions, root)
            stack.enter_context(pin_parent_chain(self.transactions, allowed_root=self.root))
            folder.mkdir()
            stack.enter_context(pin_parent_chain(folder, allowed_root=self.root))
            for child in ("before", "after", "candidate", "replaced", "observed"):
                (folder / child).mkdir()
                stack.enter_context(pin_parent_chain(folder / child, allowed_root=self.root))
            record = TxnRecord(txn_id=txn_id, root_identity=root, owner_pid=os.getpid(), owner_created=process_created(),
                               before={name: baseline[name].version for name in DOCUMENTS},
                               after_hashes={name: hashlib.sha256(data).hexdigest() for name, data in documents.items()},
                               documents={name: [] for name in DOCUMENTS}, resolves=list(resolve_transactions))
            self._save(record)
            for name in DOCUMENTS:
                if baseline[name].content is not None:
                    write_flushed(folder / "before" / name, baseline[name].content)
                write_flushed(folder / "after" / name, documents[name])
                self._new_attempt(record, name)
            record.stage = "prepared"
            self._save(record)
            yield ConfigWriteSession(self, record, stack)

    def recover(self) -> tuple[ConfigCommit, ...]:
        with self.store.locked() as root:
            return self._recover_locked(root)

    def read(self) -> ConfigCommit:
        from core.ui.config_document import ConfigDocument

        with self.store.locked() as root, ExitStack() as stack:
            self._recover_locked(root)
            first = stack.enter_context(protected_document(self.root / DOCUMENTS[0]))
            second = stack.enter_context(protected_document(self.root / DOCUMENTS[1], allow_absent=True))
            desktop = second.content if second.content is not None else ConfigDocument._default_desktop_bytes()
            validate_pair(first.content, desktop)
            key = hashlib.sha256(first.content + b"\0" + desktop).hexdigest()
            commit_id = f"disk:{key}"
            matches = []
            if self.transactions.exists():
                for folder in self.transactions.iterdir():
                    path = folder / "record.json"
                    if not path.is_file():
                        continue
                    record = TxnRecord.model_validate_json(path.read_bytes())
                    if record.stage == "archived" and record.outcome == "committed" and all(
                            record.documents[name] and candidate_matches(actual.version, record.documents[name][-1].candidate)
                            for name, actual in zip(DOCUMENTS, (first, second), strict=True)):
                        matches.append(record)
            if matches:
                commit_id = max(matches, key=lambda item: item.started_at).txn_id
            return ConfigCommit(commit_id, first.content, desktop, (first.version, second.version))

    def _recover_locked(self, root: FileRecord) -> tuple[ConfigCommit, ...]:
        results = []
        if not self.transactions.exists():
            return ()
        self._check_directory(self.transactions, root)
        records = []
        for folder in self.transactions.iterdir():
            if not folder.is_dir() or folder.is_symlink():
                raise DocumentRecoveryError("事务集合包含无效目录。")
            record_path = folder / "record.json"
            if not record_path.exists():
                continue
            record = TxnRecord.model_validate_json(record_path.read_bytes())
            self._check_record(record, folder, root)
            records.append(record)
        by_id = {record.txn_id: record for record in records}
        resolved = set()
        for record in records:
            if record.stage == "preparing":
                continue
            for old_id in record.resolves:
                previous = by_id.get(old_id)
                if previous is None or previous.stage not in ("conflict", "needs_review") or previous.started_at >= record.started_at:
                    raise DocumentRecoveryError("用户版本选择引用无效。")
                resolved.add(old_id)
        for record in sorted(records, key=lambda item: item.started_at):
            folder = self._folder(record)
            if record.txn_id in resolved:
                continue
            if record.stage == "archived":
                continue
            if record.stage in ("conflict", "needs_review"):
                error = DocumentConflictError if record.stage == "conflict" else DocumentRecoveryError
                raise error(f"存在未处理的配置事务：{folder}")
            if record.stage == "preparing":
                if any(self._backup(record, name, item.attempt).exists()
                       for name in DOCUMENTS for item in record.documents[name]):
                    self._issue(record, "needs_review", "准备阶段出现实际替换证据")
                continue
            results.append(self._recover_record(record))
        return tuple(result for result in results if result is not None)

    def _recover_record(self, record: TxnRecord) -> ConfigCommit | None:
        with ExitStack() as resources:
            for directory in (self._folder(record), *(self._folder(record) / name for name in
                                                      ("before", "after", "candidate", "replaced", "observed"))):
                self._check_directory(directory, record.root_identity)
                resources.enter_context(pin_parent_chain(directory, allowed_root=self.root))
            return self._recover_protected_record(record)

    def _recover_protected_record(self, record: TxnRecord) -> ConfigCommit | None:
        for name in DOCUMENTS:
            if not record.documents[name]:
                self._issue(record, "needs_review", "缺少替换意图")
            self._after(record, name)
        current = {name: snapshot(self.root / name, allow_absent=True) for name in DOCUMENTS}
        attempts = {name: record.documents[name][-1] for name in DOCUMENTS}
        applied = {name: candidate_matches(current[name].version, attempts[name].candidate) for name in DOCUMENTS}
        untouched = {name: current[name].version == record.before[name] for name in DOCUMENTS}
        if all(untouched.values()):
            if record.stage != "prepared" or any(self._backup(record, name, item.attempt).exists()
                                                   for name in DOCUMENTS for item in record.documents[name]):
                self._issue(record, "needs_review", "正式版本与已记录进展矛盾")
            for name in DOCUMENTS:
                candidate = self._candidate(record, name, attempts[name].attempt)
                if not candidate.is_file() or snapshot(candidate).version != attempts[name].candidate:
                    self._issue(record, "needs_review", "未应用候选材料不完整")
            record.stage, record.outcome = "archived", "not_applied"
            self._save(record)
            return None
        if not applied[DOCUMENTS[0]] or not (applied[DOCUMENTS[1]] or untouched[DOCUMENTS[1]]):
            self._issue(record, "needs_review", "正式对象不符合可恢复顺序")
        with ExitStack() as stack:
            first = self._verify_replacement(record, DOCUMENTS[0], attempts[DOCUMENTS[0]], stack)
            if applied[DOCUMENTS[1]]:
                second = self._verify_replacement(record, DOCUMENTS[1], attempts[DOCUMENTS[1]], stack)
            else:
                previous = attempts[DOCUMENTS[1]]
                if self._backup(record, DOCUMENTS[1], previous.attempt).exists():
                    self._issue(record, "needs_review", "第二份文档存在未核对替换结果")
                self._new_attempt(record, DOCUMENTS[1])
                second = self._apply(record, DOCUMENTS[1], stack)
            record.stage = "pair_saved"
            self._save(record)
            return self._commit_result(record, first, second)

    def resolve(self, documents: dict[str, bytes], baseline: dict[str, DocumentSnapshot],
                pending: tuple[str, ...]) -> ConfigCommit:
        """用户选择完整内容后保留原证据，建立独立的新事务。"""
        return self.save(documents, baseline, resolve_transactions=pending)

    def pending_choices(self) -> tuple[str, ...]:
        with self.store.locked() as root:
            result = []
            if not self.transactions.exists():
                return ()
            for folder in self.transactions.iterdir():
                path = folder / 'record.json'
                if not folder.is_dir() or not path.is_file():
                    continue
                record = TxnRecord.model_validate_json(path.read_bytes())
                self._check_record(record, folder, root)
                if record.stage in ('conflict', 'needs_review'):
                    result.append(record.txn_id)
                elif record.stage not in ('archived', 'preparing'):
                    raise DocumentRecoveryError('必须先完成尚未核对的配置事务恢复。')
            return tuple(result)
