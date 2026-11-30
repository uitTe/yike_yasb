"""文件盒子、显示分类、布局及原生视图的生命周期。"""

import asyncio
import logging
from functools import partial
from pathlib import Path

from PyQt6 import sip
from PyQt6.QtCore import QObject, QRect, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import QApplication, QInputDialog, QMessageBox

from core.desktop.cards.zone_card import ZoneCard
from core.desktop.layout.boxes import BoxLayoutStore
from core.desktop.organizer import DesktopOrganizer
from core.desktop.shell.background_menu import DesktopBackgroundMenu
from core.desktop.shell.native_filter import ExplorerUnavailableError, NativeDesktopFilter
from core.desktop.style import DESKTOP_STYLES
from core.desktop.tidy.index import DesktopIndex
from core.desktop.window.band import HostBand
from core.desktop.window.hook import DesktopHook
from core.desktop.window.host import DesktopHost
from core.desktop.window.screenspace import ScreenSpace
from core.events.service import EventService
from core.utils.win32.bindings.user32 import user32
from core.utils.win32.desktop import find_desktop_view
from core.validation.desktop import validate_runtime

RECOVERY_DRAIN_TIMEOUT = 30


class DesktopManager(QObject):
    status_changed = pyqtSignal(str)
    command_requested = pyqtSignal(str)

    def __init__(self, config, desktop, services, stylesheet: str, *, data_root: Path | None = None):
        super().__init__()
        validate_runtime(config, desktop)
        self.config, self.desktop, self.services = config, desktop, services
        self.store = BoxLayoutStore(data_root)
        self.root = self.store.root
        self.stylesheet = stylesheet
        self.hosts, self.cards = [], {}
        self._hosts, self._work_areas = {}, {}
        self.band = HostBand(self)
        self.index = self.organizer = self.hook = None
        self.projection = None
        self.command_requested.connect(self._desktop_command, Qt.ConnectionType.QueuedConnection)
        EventService().register_event("handle_desktop_cli", self.command_requested)
        self.ready = self.stopping = self.layout_saved = False
        self._index_ready = asyncio.Event()
        self._startup_error = None
        self._failure_task = None
        self._shutdown_task = None
        self.recovering = False
        self._recovery_task = None
        self._recovery_stop = asyncio.Event()
        self._screen_connections = []
        self._screen_hooks_connected = False
        self._drained = False
        self._reflow_timer = QTimer(self)
        self._reflow_timer.setSingleShot(True)
        self._reflow_timer.timeout.connect(self._refresh_screens)

    async def prepare(self):
        self.root.mkdir(parents=True, exist_ok=True)

    def _create_hosts(self):
        self.space = ScreenSpace()
        monitors = sorted(self.space.monitors, key=lambda item: item.screen is not QApplication.primaryScreen())
        for monitor in monitors:
            key = monitor.evidence.path
            if key in self._hosts:
                raise RuntimeError("显示器的设备路径必须唯一。")
            host = DesktopHost(monitor, self.band, self)
            host.setStyleSheet(self.stylesheet + "\n" + DESKTOP_STYLES)
            self.hosts.append(host)
            self._hosts[key] = host
            self._work_areas[key] = QRect(monitor.screen.availableGeometry())
            for signal in (monitor.screen.availableGeometryChanged, monitor.screen.geometryChanged):
                signal.connect(self._schedule_reflow)
                self._screen_connections.append((monitor.screen, signal))
        if not self.hosts:
            raise RuntimeError("没有可用显示器。")

    async def initialize(self, *, defer_ready=False):
        self._create_hosts()
        minimum = ZoneCard.minimum_box_size(self.hosts[0].font())
        saved = await asyncio.to_thread(self.store.read, self._work_areas, minimum)
        for key, host in self._hosts.items():
            self._work_areas[key] = QRect(host.monitor.screen.availableGeometry())
        self.projection = await NativeDesktopFilter.create(self)
        projection = self.projection
        self.projection.failed.connect(partial(self._projection_failed, projection))
        self.index = DesktopIndex(self.projection.read_items)
        self.organizer = DesktopOrganizer(self.index, saved.state, self.store, self._work_areas, minimum, self)
        self.organizer.about_to_change.connect(self.finish_interactions)
        self.organizer.updated.connect(self._apply_snapshot)
        self.organizer.space_insufficient.connect(self._space_insufficient)
        self.index.failed.connect(partial(self._projection_failed, projection))
        if self.hook is None:
            self.hook = DesktopHook(self.band)
            self.hook.explorer_restarted.connect(self._explorer_restarted)
        desktop_view = find_desktop_view()
        if desktop_view is None:
            raise ExplorerUnavailableError("Explorer 桌面视图不可用。")
        self._desktop_view = desktop_view.view
        QApplication.instance().screenAdded.connect(self._schedule_reflow)
        QApplication.instance().screenRemoved.connect(self._schedule_reflow)
        self._screen_hooks_connected = True
        if not defer_ready:
            await self.finish_startup()

    async def finish_startup(self):
        if self.stopping:
            return
        self.index.start()
        await asyncio.wait_for(self._index_ready.wait(), 20)
        if self.stopping:
            return
        if self._startup_error is not None:
            raise self._startup_error
        self.band.timer.start()
        self.band.tick()
        self.ready = True
        self.projection.install_background_menu(DesktopBackgroundMenu.commands())
        logging.info("桌面整理已就绪，显示器 %s 个，文件盒子 %s 个。", len(self.hosts), len(self.cards))

    def _apply_snapshot(self, snapshot):
        if self.stopping:
            return
        try:
            editor = self.organizer.editor
            categories = {box.category for box in editor.state.boxes}
            for category in tuple(self.cards):
                if category not in categories:
                    card = self.cards.pop(category)
                    card.release()
                    card.hide()
                    card.deleteLater()
            for box in editor.state.boxes:
                if box.category not in self.cards:
                    card = ZoneCard(box.category, editor, self._hosts, self.organizer.items_for(box.category))
                    self.cards[box.category] = card
                    card.geometry_changed.connect(self._sync_regions)
                    card.failed.connect(self._runtime_failed)
                    card.create_requested.connect(self.create_box)
                    card.dissolve_requested.connect(self.organizer.dissolve_box)
                    card.view.items_dropped.connect(partial(self.organizer.assign_items, box.category),
                                                    Qt.ConnectionType.QueuedConnection)
                else:
                    card = self.cards[box.category]
                    card._apply_geometry()
                card.show()
            self._sync_regions()
            for host in self.hosts:
                host.show()
            for card in self.cards.values():
                if not card.view.is_ready:
                    card.view._raise_failure()
                    raise RuntimeError("原生文件视图尚未完成创建。")
                card.refresh(self.organizer.items_for(card.category))
                card.view.desktop_names = frozenset(item.parsing_name.casefold() for item in snapshot.items)
            self.projection.exclude(tuple(item for item in snapshot.items
                                          if self.organizer.destination(item, editor.state)))
            self._index_ready.set()
        except Exception as error:
            self._runtime_failed(error)

    def _sync_regions(self, *_args):
        for host in self.hosts:
            cards = [card for card in self.cards.values() if card.parentWidget() is host and not card.isWindow()]
            if cards != host.cards:
                host.cards = cards
                host.apply_input_region()

    def finish_interactions(self):
        for card in tuple(self.cards.values()):
            card.finish_interaction()

    def arrange(self):
        if self.stopping or not self.ready:
            return
        self.finish_interactions()
        self.organizer.arrange()

    def create_box(self):
        if not self.ready or self.stopping:
            return
        name, accepted = QInputDialog.getText(self.hosts[0], "新建盒子", "盒子名称：", text="新建盒子")
        if not accepted:
            return
        if not name.strip():
            QMessageBox.warning(self.hosts[0], "新建盒子", "盒子名称不能为空。")
            return
        try:
            self.organizer.create_box(name)
        except ValueError as error:
            QMessageBox.information(self.hosts[0], "新建盒子", str(error))

    def _desktop_command(self, command):
        {"desktop-new-box": self.create_box, "desktop-arrange": self.arrange}[command]()

    def _space_insufficient(self, message):
        self.status_changed.emit(message)
        if not self.ready:
            self._runtime_failed(RuntimeError(message))
        else:
            QMessageBox.information(self.hosts[0], "整理桌面", message)

    def _schedule_reflow(self, *_args):
        if not self.stopping and not self.recovering and self.organizer is not None:
            self._reflow_timer.start(100)

    def _refresh_screens(self):
        if self.stopping or self.recovering:
            return
        try:
            self.finish_interactions()
            self._close_windows()
            self._create_hosts()
            minimum = ZoneCard.minimum_box_size(self.hosts[0].font())
            self.organizer.minimum_size = minimum
            if self.organizer.editor is not None:
                self.organizer.editor.minimum_size = minimum
            self.index.request_scan()
        except Exception as error:
            self._runtime_failed(error)

    def _explorer_restarted(self):
        if self.stopping:
            return
        current = find_desktop_view()
        if self.recovering:
            return
        if self.projection is not None and self.projection._explorer_exited():
            self._runtime_failed(ExplorerUnavailableError("Explorer 进程已经结束，正在等待桌面恢复。"))
            return
        if current is not None and not self.ready:
            self._desktop_view = current.view
            self.band.schedule()
            return
        if current is None or current.view != self._desktop_view:
            self._runtime_failed(RuntimeError("Explorer 桌面已重建，请重新启用桌面整理。"))
        else:
            self.band.schedule()

    def _projection_failed(self, projection, error):
        if projection is self.projection:
            self._runtime_failed(error)

    def _runtime_failed(self, error):
        if self.stopping:
            return
        lost_explorer = isinstance(error, ExplorerUnavailableError) or (
            self.projection is not None and self.projection._explorer_exited())
        if lost_explorer and (self.ready or self.recovering):
            if self.recovering:
                self._startup_error = ExplorerUnavailableError(str(error))
                self._index_ready.set()
            else:
                self._start_explorer_recovery()
            return
        if self._startup_error is not None:
            return
        self._startup_error = error
        logging.error("桌面整理停止：%s", error, exc_info=(type(error), error, error.__traceback__))
        self.status_changed.emit(str(error))
        self._index_ready.set()
        for card in self.cards.values():
            card.hide()
        for host in self.hosts:
            host.hide()
        if self.ready and self._failure_task is None:
            self._failure_task = asyncio.create_task(self._stop_after_failure())

    def _start_explorer_recovery(self):
        self.recovering = True
        self.ready = False
        self._reflow_timer.stop()
        self.organizer.stop()
        for card in self.cards.values():
            card.hide()
        for host in self.hosts:
            host.hide()
        logging.info("Explorer 已结束，桌面整理正在等待新桌面，顶部栏和 Dock 继续运行。")
        self.status_changed.emit("Explorer 正在重启，桌面整理等待恢复。")
        self._recovery_task = asyncio.create_task(self._recover_explorer())
        self._recovery_task.add_done_callback(self._recovery_finished)

    async def _recover_explorer(self):
        failures = 0
        while not self.stopping:
            await self._shutdown(keep_explorer_hook=True)
            while not self.stopping:
                desktop = find_desktop_view()
                listing = user32.FindWindowExW(desktop.view, 0, "SysListView32", None) if desktop else 0
                if listing:
                    break
                await asyncio.sleep(0.25)
            if self.stopping:
                return
            self._drained = False
            self.layout_saved = False
            self._startup_error = None
            self._index_ready.clear()
            try:
                await self.initialize()
            except (ExplorerUnavailableError, OSError) as error:
                failures += 1
                delay = min(2 ** min(failures, 5), 30)
                logging.warning("桌面连接尚未恢复，%s 秒后重新连接：%s", delay, error)
                self.status_changed.emit("桌面整理正在重新连接，顶部栏和 Dock 继续运行。")
                try:
                    await asyncio.wait_for(self._recovery_stop.wait(), delay)
                except TimeoutError:
                    pass
                continue
            if self.stopping:
                return
            self.recovering = False
            logging.info("Explorer 重启后桌面整理已恢复，显示器 %s 个，文件盒子 %s 个。", len(self.hosts), len(self.cards))
            self.status_changed.emit("桌面整理已恢复。")
            return

    def _recovery_finished(self, task):
        if task is not self._recovery_task:
            return
        self.recovering = False
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logging.error("桌面整理恢复失败：%s", error, exc_info=(type(error), error, error.__traceback__))
            self.status_changed.emit(str(error))
            self._failure_task = asyncio.create_task(self._stop_after_failure())

    async def _stop_after_failure(self):
        self.ready = False
        logging.warning("桌面整理已暂停，顶部栏和 Dock 继续运行。")
        await self.shutdown()

    def set_stylesheet(self, stylesheet):
        self.stylesheet = stylesheet
        self._schedule_reflow()

    def begin_stop(self):
        if self.stopping:
            return
        self.stopping = True
        self._recovery_stop.set()
        self.ready = False
        EventService().unregister_event("handle_desktop_cli", self.command_requested)
        self._reflow_timer.stop()
        if self.recovering:
            self._index_ready.set()
        if self.organizer is not None:
            self.organizer.stop()

    async def drain(self):
        if self._recovery_task is not None and asyncio.current_task() is not self._recovery_task:
            _, pending = await asyncio.wait((self._recovery_task,), timeout=RECOVERY_DRAIN_TIMEOUT)
            if pending:
                logging.warning("桌面整理恢复流程未在 %s 秒内结束，取消后继续停止。", RECOVERY_DRAIN_TIMEOUT)
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
        if self._drained:
            return
        if self.organizer is not None:
            self.organizer.stop()
        self.finish_interactions()
        if self.organizer is not None and self.organizer.editor is not None:
            self.organizer.editor.commit()
        self.layout_saved = True
        if self.index is not None:
            await asyncio.to_thread(self.index.stop)
            self.index.deleteLater()
            self.index = None
        self._drained = True

    def _close_windows(self):
        for screen, signal in self._screen_connections:
            if not sip.isdeleted(screen):
                signal.disconnect(self._schedule_reflow)
        self._screen_connections.clear()
        for card in self.cards.values():
            card.release()
            card.hide()
            card.deleteLater()
        self.cards.clear()
        for host in self.hosts:
            host.cards.clear()
            host.shutdown()
        self.hosts.clear()
        self._hosts.clear()
        self._work_areas.clear()

    async def shutdown(self):
        self.begin_stop()
        if self._shutdown_task is None or self._shutdown_task.done():
            self._shutdown_task = asyncio.create_task(self._shutdown())
        await asyncio.shield(self._shutdown_task)

    async def _shutdown(self, *, keep_explorer_hook=False):
        if self.organizer is not None:
            self.organizer.stop()
        await self.drain()
        self.band.timer.stop()
        if self.hook is not None and not keep_explorer_hook:
            self.hook.stop()
            self.hook = None
        app = QApplication.instance()
        if self._screen_hooks_connected:
            app.screenAdded.disconnect(self._schedule_reflow)
            app.screenRemoved.disconnect(self._schedule_reflow)
            self._screen_hooks_connected = False
        self._close_windows()
        if self.projection is not None:
            self.projection.close()
            self.projection.deleteLater()
            self.projection = None
        if self.organizer is not None:
            self.organizer.deleteLater()
            self.organizer = None
