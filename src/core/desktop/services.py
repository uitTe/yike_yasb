"""两种宿主共用的组件服务、刷新调度和定向快捷键。"""

import asyncio
import uuid
from collections import Counter, deque
from dataclasses import dataclass
from itertools import count

from PyQt6 import sip
from PyQt6.QtCore import QObject, QThread, QTimer


@dataclass(frozen=True)
class HotkeyGrant:
    key: tuple[str, str]
    owner_id: str
    order: int


class HotkeyRegistry:
    def __init__(self):
        self._owners = {}
        self._pending = {}
        self._requests = {}
        self._sequence = count()

    def claim(self, widget_name: str, screen_name: str, owner_id: str) -> HotkeyGrant:
        if not owner_id:
            raise ValueError("快捷键请求缺少实例标识。")
        key = widget_name, screen_name
        request = key, owner_id
        if request in self._requests:
            return self._requests[request]
        grant = HotkeyGrant(key, owner_id, next(self._sequence))
        self._requests[request] = grant
        if key not in self._owners:
            self._owners[key] = grant
        else:
            self._pending.setdefault(key, deque()).append(grant)
        return grant

    def release(self, grant: HotkeyGrant) -> str | None:
        request = grant.key, grant.owner_id
        if self._requests.get(request) is not grant:
            return None
        del self._requests[request]
        queue = self._pending.get(grant.key)
        if self._owners.get(grant.key) is not grant:
            if queue is None:
                raise RuntimeError("等待请求没有对应队列。")
            queue.remove(grant)
            if not queue:
                del self._pending[grant.key]
            return None
        del self._owners[grant.key]
        if not queue:
            return None
        successor = queue.popleft()
        if not queue:
            del self._pending[grant.key]
        self._owners[grant.key] = successor
        return successor.owner_id

    def owner(self, widget_name: str, screen_name: str) -> str | None:
        grant = self._owners.get((widget_name, screen_name))
        return grant.owner_id if grant else None


class SharedServices(QObject):
    _provider_totals = Counter()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.hotkeys = HotkeyRegistry()
        self.widgets = {}
        self.grants = {}
        self.listeners = set()
        self.threads = {}
        self.tasks = {}
        self.started = False
        self._listener_refs = Counter()
        self._retiring = set()
        self._provider_refs = Counter()

    def register(self, widget) -> None:
        context = widget.host_context
        if context.instance_id in self.widgets:
            raise RuntimeError("组件实例重复登记。")
        self.widgets[context.instance_id] = widget
        widget.destroyed.connect(lambda _obj=None, identifier=context.instance_id: self.unregister(identifier))
        self.grants[context.instance_id] = self.hotkeys.claim(widget.widget_name or type(widget).__name__,
                                                           context.screen.name(), context.instance_id)
        if widget.event_listener:
            self.listeners.add(widget.event_listener)
            self._listener_refs[widget.event_listener] += 1
        for provider in widget.providers:
            self._provider_refs[provider] += 1
            self._provider_totals[provider] += 1
        if self.started:
            self._start_listeners()
            self._start_providers()

    def unregister(self, instance_id: str) -> None:
        self.unschedule(instance_id)
        grant = self.grants.pop(instance_id, None)
        if grant is not None:
            self.hotkeys.release(grant)
        widget = self.widgets.pop(instance_id, None)
        if widget is not None:
            for provider in widget.providers:
                self._provider_refs[provider] -= 1
                self._provider_totals[provider] -= 1
                if self._provider_refs[provider] == 0:
                    del self._provider_refs[provider]
                if self._provider_totals[provider] == 0:
                    del self._provider_totals[provider]
                    provider.stop()
                    if isinstance(provider, QThread):
                        provider.deleteLater()
        if widget is not None and widget.event_listener is not None:
            listener = widget.event_listener
            self._listener_refs[listener] -= 1
            if self._listener_refs[listener] == 0:
                del self._listener_refs[listener]
                self.listeners.discard(listener)
                thread = self.threads.get(listener)
                if thread is not None:
                    stop = getattr(thread, "stop", None)
                    if callable(stop):
                        stop()
                    self._retiring.add(listener)
                    thread.quit()

    def dispatch_hotkey(self, name: str, action: str, screen: str) -> None:
        instance_id = self.hotkeys.owner(name, screen)
        widget = self.widgets.get(instance_id)
        if widget is not None and not sip.isdeleted(widget) and widget._attached:
            if widget.host_context.instance_id != instance_id:
                raise RuntimeError("快捷键拥有者与组件实例不符。")
            widget._run_callback(action)

    def move(self, widget, context) -> None:
        identifier = context.instance_id
        if widget.host_context.instance_id != identifier or self.widgets.get(identifier) is not widget:
            raise RuntimeError("迁移必须保留组件实例标识。")
        self.unschedule(identifier)
        self.hotkeys.release(self.grants.pop(identifier))
        self.grants[identifier] = self.hotkeys.claim(widget.widget_name or type(widget).__name__,
                                                   context.screen.name(), identifier)

    def schedule(self, widget, tier: str) -> None:
        from core.widgets.base import DriveState

        if tier not in ("realtime", "fast", "normal", "slow", "event"):
            raise ValueError(f"组件调度档位无效：{tier}")
        widget._scheduler_tier = tier
        if tier == "realtime":
            if not widget._attached:
                raise RuntimeError("未挂接组件不能登记调度。")
            self.unschedule(widget.host_context.instance_id)
            widget._generation += 1
            widget._awaiting_anchor = None
            if widget._drive is DriveState.SUSPENDED:
                widget._resume_drive = DriveState.SELF_TIMER
            else:
                widget._drive = DriveState.IDLE
            widget.start_timer()
            return
        widget.take_over_by_scheduler()
        context, generation = widget.host_context, widget._generation
        self.unschedule(context.instance_id)
        if widget._drive is DriveState.SUSPENDED:
            return

        def refresh_current():
            if not sip.isdeleted(widget):
                widget._scheduled_refresh_if_valid(generation)

        timer = QTimer(self)
        timer.timeout.connect(refresh_current)
        if tier != "event":
            timer.start({"fast": 1000, "normal": 5000, "slow": 30000}[tier])
        self.tasks[context.instance_id] = (timer, tier)
        QTimer.singleShot(0, refresh_current)

    def unschedule(self, instance_id: str) -> None:
        task = self.tasks.pop(instance_id, None)
        if task:
            task[0].stop()
            task[0].deleteLater()

    def start(self) -> None:
        if self.started:
            raise RuntimeError("共享服务已经启动。")
        self.started = True
        self._start_listeners()
        self._start_providers()

    def _start_providers(self) -> None:
        for provider in self._provider_refs:
            active = provider.isActive() if isinstance(provider, QTimer) else provider.isRunning()
            if not active:
                provider.start()

    def _start_listeners(self) -> None:
        for listener in self.listeners - self.threads.keys():
            thread = listener()
            self.threads[listener] = thread
            thread.finished.connect(lambda listener=listener, thread=thread: self._listener_finished(listener, thread))
            thread.start()

    def _listener_finished(self, listener, thread) -> None:
        if self.threads.get(listener) is not thread:
            return
        if not self.started:
            return
        if listener not in self._retiring and self.started and listener in self.listeners:
            raise RuntimeError(f"组件监听器意外结束：{listener.__name__}")
        del self.threads[listener]
        self._retiring.discard(listener)
        thread.deleteLater()
        if self.started:
            self._start_listeners()

    def dispatch_styles(self, stylesheet: str) -> None:
        for widget in self.widgets.values():
            if not sip.isdeleted(widget):
                widget.window().setStyleSheet(stylesheet)

    def _prepare_stop(self):
        self.started = False
        for widget in tuple(self.widgets.values()):
            if not sip.isdeleted(widget):
                widget.detach()
        for listener, thread in self.threads.items():
            if listener in self.listeners:
                stop = getattr(thread, "stop", None)
                if callable(stop):
                    stop()
            thread.quit()
        self.listeners.clear()
        return tuple(self.threads.items())

    @staticmethod
    def _wait_threads(threads):
        for listener, thread in threads:
            if not thread.wait(5000):
                raise TimeoutError(f"组件监听器尚未结束：{listener.__name__}")

    def _finish_stop(self):
        for thread in self.threads.values():
            thread.deleteLater()
        self.threads.clear()
        self._listener_refs.clear()
        self._retiring.clear()

    def stop(self) -> None:
        self._wait_threads(self._prepare_stop())
        self._finish_stop()

    async def stop_async(self) -> None:
        await asyncio.to_thread(self._wait_threads, self._prepare_stop())
        self._finish_stop()


def instance_id() -> str:
    return uuid.uuid4().hex
