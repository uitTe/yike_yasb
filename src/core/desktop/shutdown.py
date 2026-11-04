"""正常退出与重载在同一个停止周期中串行完成。"""

import asyncio
import logging
import uuid
from dataclasses import asdict
from enum import StrEnum
from pathlib import Path

from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtWidgets import QDialog, QLabel, QPushButton, QVBoxLayout

from core.config import get_config_dir
from core.desktop.restart_supervisor import cancel_restart, commit_restart, prepare_restart
from core.utils.icons.service import IconService
from settings import DEFAULT_DESKTOP_DATA_DIRECTORY


class ControlAction(StrEnum):
    EXIT = "exit"
    RELOAD = "reload"


class ShutdownCoordinator:
    def __init__(self, app, bars, desktop, stop_observer):
        self.app, self.bars, self.desktop = app, bars, desktop
        self.stop_observer = stop_observer
        self.state = "RUNNING"
        self.stop_cycle_id = uuid.uuid4().hex
        self.failed_stage = None
        self.error = None
        self._task = None
        self._exit_requested = False
        self._completed = set()
        self.restart_folder = None
        self._restart_preparation = None
        self.receipt = None
        self._dialog = None
        self._replies = []
        self._diagnostics = []
        self.startup_done = asyncio.Event()
        self.startup_done.set()
        if desktop is not None:
            desktop.stop_application = lambda: self.request(ControlAction.EXIT)

    async def request(self, action: ControlAction, *, reply=None):
        if reply is not None:
            self._replies.append(reply)
        if action is ControlAction.EXIT:
            self._exit_requested = True
        if self.state == "STOPPED":
            await self._publish_replies()
            return self.receipt
        if self.desktop is not None:
            self.desktop.begin_stop()
        self.bars.animation_engine.animations_enabled = False
        self.bars._app.removeEventFilter(self.bars.animation_engine)
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(action))
        return await asyncio.shield(self._task)

    async def _publish_replies(self):
        while self._replies:
            reply, delivered = self._replies.pop(0)
            if not reply.done():
                reply.set_result({"state": self.state, "stop_cycle_id": self.stop_cycle_id,
                                  "failed_stage": self.failed_stage,
                                  "receipt": asdict(self.receipt) if self.receipt is not None else None,
                                  "error": str(self.error) if self.error is not None else None})
            if not await asyncio.to_thread(delivered.wait, 5):
                raise TimeoutError("CLI 控制结果尚未完成发送。")

    async def _run(self, action):
        try:
            self.state = "DRAINING"
            await self.startup_done.wait()
            if "observer" not in self._completed:
                await asyncio.to_thread(self.stop_observer)
                self._completed.add("observer")
            if self.desktop is not None and "desktop" not in self._completed:
                await self.desktop.drain()
            self.state = "FINALIZING"
            if self.desktop is not None and "desktop" not in self._completed:
                await self.desktop.shutdown()
                self._completed.add("desktop")
            self.state = "RESTORING"
            if "bars" not in self._completed:
                await self.bars.services.stop_async()
                self.bars.stop_listener_threads()
                for bar in self.bars.bars:
                    bar._shutdown_approved = True
                    bar.close()
                    if not sip.isdeleted(bar):
                        bar.destroy()
                        bar.deleteLater()
                self.bars.bars.clear()
                self._completed.add("bars")
            if "icons" not in self._completed:
                if IconService._instance is not None:
                    await IconService._instance.stop_async()
                self._completed.add("icons")
            if "system_colors" not in self._completed:
                from core.utils.system_colors import SystemColorsService

                SystemColorsService.stop_service()
                self._completed.add("system_colors")
            if action is ControlAction.RELOAD and not self._exit_requested:
                if self.restart_folder is None:
                    root = self.desktop.root if self.desktop is not None else Path(DEFAULT_DESKTOP_DATA_DIRECTORY)
                    root.mkdir(parents=True, exist_ok=True)
                    if self._restart_preparation is None:
                        self._restart_preparation = asyncio.create_task(asyncio.to_thread(
                            prepare_restart, Path(get_config_dir()), root,
                            {"layout_saved": self.desktop is None or self.desktop.layout_saved,
                             "desktop_restored": self.desktop is None or self.desktop.projection is None,
                             "hooks_removed": self.desktop is None or self.desktop.hook is None,
                             "services_stopped": not self.bars.services.started and not self.bars.services.threads,
                             "views_released": self.desktop is None or not self.desktop.cards,
                             "index_stopped": self.desktop is None or self.desktop.index is None,
                             "hosts_closed": self.desktop is None or not self.desktop.hosts}))
                    self.receipt, self.restart_folder = await asyncio.shield(self._restart_preparation)
                if self._exit_requested:
                    await asyncio.to_thread(cancel_restart, self.restart_folder)
                else:
                    await asyncio.to_thread(commit_restart, self.restart_folder)
                    if self._exit_requested:
                        await asyncio.to_thread(cancel_restart, self.restart_folder)
            elif self.restart_folder is not None:
                await asyncio.to_thread(cancel_restart, self.restart_folder)
            self.error = self.failed_stage = None
            if self._dialog is not None:
                self._dialog.close()
                self._dialog.deleteLater()
                self._dialog = None
            for dialog in self._diagnostics:
                dialog.close()
                dialog.deleteLater()
            self._diagnostics.clear()
            await self._publish_replies()
            from core.utils.controller import stop_cli_server

            await asyncio.to_thread(stop_cli_server)
            self.bars.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.state = "STOPPED"
            self.app.close_event.set()
            return self.receipt
        except Exception as error:
            self.failed_stage, self.state, self.error = self.state, "STOP_FAILED", error
            logging.exception("程序停止尚未确认，停止周期 %s，阶段 %s", self.stop_cycle_id, self.failed_stage)
            self._show_failure(action)
            await self._publish_replies()
            return None

    def _show_failure(self, action):
        if self._dialog is not None:
            self._dialog.close()
            self._dialog.deleteLater()
        self._dialog = QDialog()
        self._dialog.setWindowTitle("程序停止尚未完成")
        layout = QVBoxLayout(self._dialog)
        message = QLabel(f"阶段：{self.failed_stage}\n{self.error}\n程序保留当前恢复责任，请处理提示后重新尝试。")
        message.setWordWrap(True)
        layout.addWidget(message)
        retry = QPushButton("重新尝试", self._dialog)
        keep = QPushButton("保持当前状态", self._dialog)
        layout.addWidget(retry)
        layout.addWidget(keep)
        retry.clicked.connect(lambda: asyncio.create_task(self.request(action)))
        keep.clicked.connect(self._dialog.hide)
        self._dialog.show()

    def show_restart_issues(self, issues):
        if not issues:
            return
        dialog = QDialog()
        dialog.setWindowTitle("YASB 未完成重载")
        layout = QVBoxLayout(dialog)
        message = QLabel("\n\n".join(issues))
        message.setWordWrap(True)
        layout.addWidget(message)
        close = QPushButton("关闭提示", dialog)
        close.clicked.connect(dialog.hide)
        layout.addWidget(close)
        self._diagnostics.append(dialog)
        dialog.show()
