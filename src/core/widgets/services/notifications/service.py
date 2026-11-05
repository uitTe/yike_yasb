import json
import logging
import sys
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QObject, QProcess, QProcessEnvironment, pyqtSignal
from PyQt6.QtWidgets import QApplication
from winrt.windows.ui.notifications import NotificationKinds
from winrt.windows.ui.notifications.management import UserNotificationListener, UserNotificationListenerAccessStatus


@dataclass(frozen=True)
class NotificationRecord:
    id: int
    app_id: str
    app_name: str
    created: datetime
    texts: tuple[str, ...]


@dataclass(frozen=True)
class NotificationSnapshot:
    allowed: bool | None
    records: tuple[NotificationRecord, ...] = ()
    error: str | None = None


async def read_notifications(actions: tuple[int, ...]) -> NotificationSnapshot:
    listener = UserNotificationListener.current
    if listener.get_access_status() != UserNotificationListenerAccessStatus.ALLOWED:
        return NotificationSnapshot(allowed=False)
    for notification_id in actions:
        listener.remove_notification(notification_id)
    records = []
    for notification in await listener.get_notifications_async(NotificationKinds.TOAST):
        texts = tuple(
            dict.fromkeys(
                element.text
                for binding in notification.notification.visual.bindings
                for element in binding.get_text_elements()
            )
        )
        app = notification.app_info
        records.append(
            NotificationRecord(
                notification.id,
                app.app_user_model_id,
                app.display_info.display_name,
                notification.creation_time,
                texts,
            )
        )
    records.sort(key=lambda record: record.created, reverse=True)
    return NotificationSnapshot(allowed=True, records=tuple(records))


class NotificationQuery(QProcess):
    loaded = pyqtSignal(object)
    done = pyqtSignal()

    def __init__(self, actions: tuple[int, ...], parent: QObject):
        super().__init__(parent)
        self.actions = actions
        self._stopping = False
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert("PYTHONUTF8", "1")
        environment.insert("PYTHONIOENCODING", "utf-8")
        self.setProcessEnvironment(environment)
        self.started.connect(self._send_actions)
        self.finished.connect(self._completed)
        self.errorOccurred.connect(self._process_error)

    def start(self):
        arguments = (["--notification-query"] if getattr(sys, "frozen", False) else
                     ["-B", str(Path(__file__).resolve().parents[4] / "notification_helper.py")])
        super().start(sys.executable, arguments)

    def _send_actions(self):
        self.write(json.dumps(self.actions).encode("utf-8"))
        self.closeWriteChannel()

    def _process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.loaded.emit(NotificationSnapshot(allowed=None, error=self.errorString()))
            self.done.emit()

    def _completed(self, code, status):
        if self._stopping:
            self.done.emit()
            return
        output = bytes(self.readAllStandardOutput())
        diagnostics = bytes(self.readAllStandardError())
        if status != QProcess.ExitStatus.NormalExit or code != 0:
            message = (json.loads(output)["error"] if status == QProcess.ExitStatus.NormalExit and output
                       else f"通知读取进程异常终止，退出码 {code}。")
            logging.error("通知读取失败：%s；进程诊断：%r", message, diagnostics)
            snapshot = NotificationSnapshot(allowed=None, error=message)
        else:
            result = json.loads(output)
            records = tuple(NotificationRecord(**(record | {"created": datetime.fromisoformat(record["created"]),
                                                            "texts": tuple(record["texts"])}))
                            for record in result["records"])
            snapshot = NotificationSnapshot(allowed=result["allowed"], records=records)
        self.loaded.emit(snapshot)
        self.done.emit()

    def stop(self):
        self._stopping = True
        if self.state() != QProcess.ProcessState.NotRunning:
            self.kill()
            if not self.waitForFinished(5000):
                raise TimeoutError("通知读取进程尚未结束。")


class NotificationService(QObject):
    changed = pyqtSignal(object)
    _instance = None

    @classmethod
    def instance(cls) -> NotificationService:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self):
        app = QApplication.instance()
        if app is None:
            raise RuntimeError("通知服务需要 QApplication。")
        super().__init__(app)
        self.snapshot: NotificationSnapshot | None = None
        self._worker: NotificationQuery | None = None
        self._actions: deque[int] = deque()
        self._pending = False
        self._stopping = False
        app.aboutToQuit.connect(self._shutdown)

    def refresh(self):
        if self._stopping:
            return
        if self._worker is not None:
            self._pending = True
            return
        actions = tuple(self._actions)
        self._actions.clear()
        self._pending = False
        self._worker = NotificationQuery(actions, self)
        self._worker.loaded.connect(self._receive)
        self._worker.done.connect(self._finished)
        self._worker.start()

    def dismiss(self, notification_id: int):
        self.dismiss_many((notification_id,))

    def clear(self):
        notification_ids = tuple(record.id for record in self.snapshot.records) if self.snapshot is not None else ()
        self.dismiss_many(notification_ids)

    def dismiss_many(self, notification_ids: Iterable[int]):
        self._actions.extend(notification_ids)
        self.refresh()

    def _receive(self, snapshot: NotificationSnapshot):
        if snapshot != self.snapshot:
            self.snapshot = snapshot
            self.changed.emit(snapshot)

    def _finished(self):
        self._worker.deleteLater()
        self._worker = None
        if self._pending:
            self.refresh()

    def _shutdown(self):
        self._stopping = True
        self._pending = False
        if self._worker is not None:
            self._worker.stop()
