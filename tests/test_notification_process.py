"""使用真实 Windows 通知与独立读取进程验证错误边界。"""

import os
import time

import psutil
from PyQt6.QtCore import QDate, QProcess, QTimer
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QLabel, QPushButton

from core.validation.widgets.yasb.clock import ClockConfig
from core.widgets.services.notifications.popup import DateNotificationPopup
from core.widgets.services.notifications.service import NotificationService
from core.widgets.yasb.clock import ClockWidget


def wait_for(qapp, predicate):
    deadline = time.monotonic() + 15
    while not predicate():
        assert time.monotonic() < deadline, "真实通知读取未在时限内完成。"
        QTest.qWait(20)
        qapp.processEvents()


def test_real_notification_query_failure_recovery_and_shutdown(qapp):
    service = NotificationService.instance()
    owner = ClockWidget(ClockConfig())
    popup = DateNotificationPopup(owner, QDate.currentDate)
    assert popup.service is service
    ticks = []
    timer = QTimer()
    timer.timeout.connect(lambda: ticks.append(time.monotonic()))
    timer.start(10)
    parent = psutil.Process(os.getpid())
    try:
        service.refresh()
        first = service._worker
        first_finished = QSignalSpy(first.finished)
        wait_for(qapp, lambda: service._worker is None)
        assert service.snapshot.allowed is True and service.snapshot.error is None
        assert service.snapshot.records
        assert len({record.id for record in service.snapshot.records}) == len(service.snapshot.records)
        assert list(service.snapshot.records) == sorted(service.snapshot.records, key=lambda record: record.created,
                                                       reverse=True)
        assert all(record.app_id and record.app_name for record in service.snapshot.records)
        assert first_finished[0][0] == 0
        assert ticks

        service.dismiss(-1)
        failed = service._worker
        failed_finished = QSignalSpy(failed.finished)
        wait_for(qapp, lambda: service._worker is None)
        assert failed_finished[0][0] != 0
        assert service.snapshot.allowed is None and service.snapshot.error
        assert not service.snapshot.records and parent.is_running()
        assert not popup.clear_button.isEnabled()
        assert any(service.snapshot.error in label.text() for label in popup.findChildren(QLabel))
        retry = next(button for button in popup.findChildren(QPushButton)
                     if button.accessibleName() == "重新读取通知")
        retry.click()
        wait_for(qapp, lambda: service._worker is None)
        assert service.snapshot.allowed is True and service.snapshot.error is None

        service.refresh()
        crashed = service._worker
        wait_for(qapp, lambda: crashed.processId() != 0)
        process = psutil.Process(crashed.processId())
        process.kill()
        wait_for(qapp, lambda: service._worker is None)
        assert service.snapshot.error and parent.is_running()
        assert not process.is_running()

        service.refresh()
        stopping = service._worker
        wait_for(qapp, lambda: stopping.state() == QProcess.ProcessState.Running)
        stopping_pid = stopping.processId()
        service._shutdown()
        assert not psutil.pid_exists(stopping_pid)
        assert service._worker is None
        service.refresh()
        assert service._worker is None
    finally:
        timer.stop()
        service._shutdown()
        service.changed.disconnect(popup._render_notifications)
        popup.close()
        popup.deleteLater()
        owner.detach()
        owner.deleteLater()
        service.deleteLater()
        NotificationService._instance = None
