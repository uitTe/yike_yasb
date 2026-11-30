"""桌面整理恢复流程与停止周期的回归验证。"""

import asyncio
import uuid
from pathlib import Path

import pytest

import core.desktop.manager as manager_module
from core.desktop.manager import DesktopManager
from core.desktop.services import SharedServices
from core.validation.config import YasbConfig
from core.validation.desktop import DesktopConfig

DATA_ROOT = Path("D:/code/yasb/work/test-recovery-stop")


@pytest.fixture()
def data_root():
    root = DATA_ROOT / uuid.uuid4().hex
    root.mkdir(parents=True, exist_ok=True)
    try:
        yield root
    finally:
        for path in sorted(root.rglob("*"), reverse=True):
            path.unlink() if path.is_file() else path.rmdir()
        root.rmdir()


def make_manager(data_root):
    config = YasbConfig(bars={}, widgets={}, watch_config=False, watch_stylesheet=False,
                        show_systray=False, system_colors=False, window_animations=False)
    return DesktopManager(config, DesktopConfig(enabled=True), SharedServices(), "", data_root=data_root / "data")


async def never_finishes():
    await asyncio.Event().wait()


def test_shutdown_cancels_recovery_task_that_never_finishes(qapp, monkeypatch, data_root):
    monkeypatch.setattr(manager_module, "RECOVERY_DRAIN_TIMEOUT", 0.2)
    manager = make_manager(data_root)
    try:
        async def scenario():
            task = asyncio.create_task(never_finishes())
            manager._recovery_task = task
            manager.recovering = True
            await manager.shutdown()
            assert task.cancelled() or task.done()
            assert manager._drained is True
            assert manager.layout_saved is True
            assert manager.stopping is True

        asyncio.run(scenario())
    finally:
        manager.begin_stop()


def test_drain_does_not_wait_for_itself(qapp, data_root):
    manager = make_manager(data_root)
    try:
        async def scenario():
            task = asyncio.current_task()
            manager._recovery_task = task
            await manager.drain()
            assert manager._drained is True

        asyncio.run(scenario())
    finally:
        manager.begin_stop()


def test_recovery_loop_returns_without_touching_the_desktop_after_stop(qapp, data_root):
    manager = make_manager(data_root)
    manager.begin_stop()
    try:
        async def scenario():
            await asyncio.wait_for(manager._recover_explorer(), 1)
            assert manager.index is None
            assert manager.projection is None
            assert manager.hosts == []

        asyncio.run(scenario())
    finally:
        manager.begin_stop()


def test_stop_signal_is_not_set_before_a_stop_request(qapp, data_root):
    manager = make_manager(data_root)
    try:
        assert manager._recovery_stop.is_set() is False

        async def scenario():
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(manager._recovery_stop.wait(), 0.2)

        asyncio.run(scenario())
        assert manager.stopping is False
    finally:
        manager.begin_stop()


def test_begin_stop_releases_backoff_immediately(qapp, data_root):
    manager = make_manager(data_root)
    try:
        async def scenario():
            waiter = asyncio.create_task(asyncio.wait_for(manager._recovery_stop.wait(), 30))
            await asyncio.sleep(0)
            manager.begin_stop()
            await asyncio.wait_for(waiter, 1)
            assert manager._recovery_stop.is_set()

        asyncio.run(scenario())
    finally:
        manager.begin_stop()
