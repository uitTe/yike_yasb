import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from core.desktop.shell.identity import open_handle
from core.ui.config_document import ConfigDocument
from core.ui.config_transaction import ConfigTransaction
from core.ui.document_version_store import DocumentConflictError, snapshot
from core.utils.win32.constants import GENERIC_READ

FIRST = b"bars: {test: {}}\nwidgets: {}\ndebug: false\n"
SECOND = b"enabled: false\n"
AFTER = {"config.yaml": b"bars: {}\nwidgets: {}\ndebug: true\n",
         "desktop.yaml": b"enabled: true\n"}


def initialize(root):
    (root / "config.yaml").write_bytes(FIRST)
    (root / "desktop.yaml").write_bytes(SECOND)
    return {name: snapshot(root / name) for name in AFTER}


def test_pair_commit_keeps_backups_and_only_desktop_configuration(tmp_path):
    baseline = initialize(tmp_path)
    result = ConfigTransaction(tmp_path).save(AFTER, baseline)
    assert result.config == AFTER["config.yaml"] and result.desktop == AFTER["desktop.yaml"]
    folder = tmp_path / "config_txn" / result.commit_id
    assert (folder / "replaced/config.yaml.1").read_bytes() == FIRST
    assert (folder / "replaced/desktop.yaml.1").read_bytes() == SECOND
    assert json.loads((folder / "record.json").read_bytes())["outcome"] == "committed"
    document = ConfigDocument(tmp_path / "config.yaml")
    assert document.data["bars"] == {}
    document.assign(("debug",), False)
    document.save()
    assert not document.dirty


@pytest.mark.parametrize("phase", ["prepared", "first_published", "first_confirmed", "second_published", "pair_confirmed"])
def test_real_process_termination_and_recovery(tmp_path, phase):
    initialize(tmp_path)
    child_path = Path(__file__).parents[1] / "support/desktop_transaction_child.py"
    process = subprocess.Popen([sys.executable, "-B", str(child_path), str(tmp_path), phase],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[2] / "src")})
    try:
        transaction_id = process.stdout.readline().strip()
        if not transaction_id:
            raise AssertionError(process.stderr.read())
        process.terminate()
        process.wait(timeout=10)
        result = ConfigTransaction(tmp_path).recover()
        folder = tmp_path / "config_txn" / transaction_id
        record = json.loads((folder / "record.json").read_bytes())
        if phase == "prepared":
            assert not result and record["outcome"] == "not_applied"
            assert (tmp_path / "config.yaml").read_bytes() == FIRST
        else:
            assert len(result) == 1 and record["outcome"] == "committed"
            assert all((tmp_path / name).read_bytes() == data for name, data in AFTER.items())
            if phase in ("first_published", "first_confirmed"):
                assert len(record["documents"]["desktop.yaml"]) == 2
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
        for stream in (process.stdin, process.stdout, process.stderr):
            stream.close()


def test_actual_backup_preserves_external_version_after_comparison(tmp_path):
    baseline = initialize(tmp_path)
    transaction = ConfigTransaction(tmp_path)
    external = b"bars: {external: {}}\nwidgets: {}\n"
    with transaction.prepare(AFTER, baseline) as session:
        candidate = transaction._candidate(session.record, "config.yaml", 1)
        backup = transaction._backup(session.record, "config.yaml", 1)
        child = Path(__file__).parents[1] / "support/desktop_transaction_child.py"
        subprocess.run([sys.executable, "-B", str(child), str(tmp_path), "external"],
                       env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[2] / "src")},
                       capture_output=True, text=True, check=True, timeout=20)
        transaction.store.replace("config.yaml", candidate, backup, absent=False)
        session.pending_name = "config.yaml"
        with pytest.raises(DocumentConflictError, match="实际被替换"):
            session.confirm_next()
        pending = session.record.txn_id
    assert backup.read_bytes() == external
    assert (tmp_path / "desktop.yaml").read_bytes() == SECOND
    with pytest.raises(DocumentConflictError):
        transaction.read()
    selected = {name: snapshot(tmp_path / name) for name in AFTER}
    resolved = transaction.resolve(AFTER, selected, (pending,))
    assert resolved.config == AFTER["config.yaml"]
    assert transaction.read().desktop == AFTER["desktop.yaml"]
    assert backup.read_bytes() == external


def test_first_creation_race_preserves_external_file(tmp_path):
    baseline = initialize(tmp_path)
    (tmp_path / "desktop.yaml").unlink()
    baseline["desktop.yaml"] = snapshot(tmp_path / "desktop.yaml", allow_absent=True)
    transaction = ConfigTransaction(tmp_path)
    with transaction.prepare(AFTER, baseline) as session:
        session.apply_next()
        (tmp_path / "desktop.yaml").write_bytes(SECOND)
        with pytest.raises(DocumentConflictError):
            session.publish_next()
    assert (tmp_path / "desktop.yaml").read_bytes() == SECOND


def test_remove_last_bar_uses_desktop_companion(tmp_path):
    initialize(tmp_path)
    (tmp_path / "desktop.yaml").write_bytes(AFTER["desktop.yaml"])
    document = ConfigDocument(tmp_path / "config.yaml")
    document.remove(("bars", "test"))
    document.save()
    assert yaml.safe_load((tmp_path / "config.yaml").read_bytes())["bars"] == {}


def test_real_mutex_wait_timeout_keeps_original_ownership(tmp_path):
    initialize(tmp_path)
    child = Path(__file__).parents[1] / "support/desktop_transaction_child.py"
    command = [sys.executable, "-B", str(child), str(tmp_path), "lock"]
    environment = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[2] / "src")}
    with ConfigTransaction(tmp_path).store.locked():
        result = subprocess.run(command, env=environment, capture_output=True, text=True, check=True, timeout=10)
        assert result.stdout.strip() == "timeout"
    result = subprocess.run(command, env=environment, capture_output=True, text=True, check=True, timeout=10)
    assert result.stdout.strip() == "acquired"


def test_real_record_write_failure_stops_second_replacement(tmp_path):
    baseline = initialize(tmp_path)
    transaction = ConfigTransaction(tmp_path)
    with transaction.prepare(AFTER, baseline) as session:
        record_path = transaction._folder(session.record) / "record.json"
        with open_handle(record_path, GENERIC_READ, share=1):
            with pytest.raises(OSError):
                session.apply_next()
    assert (tmp_path / "config.yaml").read_bytes() == AFTER["config.yaml"]
    assert (tmp_path / "desktop.yaml").read_bytes() == SECOND
    assert len(transaction.recover()) == 1


def test_save_processes_qt_events_and_preserves_newer_draft(qapp, tmp_path):
    from PyQt6.QtCore import QTimer

    initialize(tmp_path)
    document = ConfigDocument(tmp_path / "config.yaml")
    document.assign(("debug",), True)
    QTimer.singleShot(0, lambda: document.assign(("debug",), False))
    document.save()
    assert yaml.safe_load((tmp_path / "config.yaml").read_bytes())["debug"] is True
    assert document.data["debug"] is False and document.dirty
    document.save()
    assert not document.dirty


def test_actual_qasync_startup_config_is_nonblocking():
    script = Path(__file__).parents[1] / "support/desktop_startup_probe.py"
    result = subprocess.run([sys.executable, "-B", str(script)],
                            env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[2] / "src")},
                            capture_output=True, text=True, check=True, timeout=30)
    assert json.loads(result.stdout)["joint_config_loaded"]
