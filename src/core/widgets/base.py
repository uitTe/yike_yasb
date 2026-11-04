import re
import subprocess
from collections.abc import Callable
from dataclasses import replace
from enum import Enum, auto
from typing import Any, override
from uuid import uuid4

from pydantic import BaseModel
from PyQt6.QtCore import QEvent, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QContextMenuEvent, QMouseEvent
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QWidget

from core.desktop.host_context import HostContext
from core.events.service import EventService
from core.utils.win32.system_function import function_map
from core.widgets.registry import register_widget_class


class DriveState(Enum):
    IDLE = auto()
    SELF_TIMER = auto()
    SCHEDULED = auto()
    SUSPENDED = auto()


class BaseWidget(QWidget):
    validation_schema: dict[str, Any] | type[BaseModel] | None = None
    event_listener: type[QThread] | None = None

    _hotkey_signal = pyqtSignal(str, str, str)

    def __init_subclass__(cls, **kwargs: Any):
        """Register the widget class with the registry"""
        super().__init_subclass__(**kwargs)
        register_widget_class(cls)

    def __init__(self, timer_interval: int | None = None, class_name: str = ""):
        super().__init__()
        self._widget_frame = QFrame()
        self._widget_frame_layout = QHBoxLayout()
        self.widget_layout = QHBoxLayout()
        self.timer_interval = timer_interval
        self.bar = None
        self.host_context: HostContext | None = None
        self._attached = False
        self._drive = DriveState.IDLE
        self._resume_drive = DriveState.IDLE
        self._generation = 0
        self._awaiting_anchor = None
        self._timer_requested = False
        self._scheduler_tier = None
        self._disposers: list[Callable[[], object]] = []
        self.providers: list[QThread | QTimer] = []
        self.bar_id: str | None = None
        self.monitor_hwnd: int | None = None
        self.widget_name: str | None = None  # Set by WidgetBuilder after construction
        self.screen_name: str | None = None  # Set by BarManager when bar is created
        self.parent_layout_type: str | None = None  # Set by Bar when the widget is placed
        self.hotkey_enabled = True  # Set to False by BarManager for duplicate widgets

        if class_name:
            self._widget_frame.setProperty("class", f"widget {class_name}")
        else:
            self._widget_frame.setProperty("class", "widget")

        self.timer = QTimer(self)

        self.widget_layout.setSpacing(0)
        self.widget_layout.setContentsMargins(0, 0, 0, 0)
        self._widget_frame_layout.setSpacing(0)
        self._widget_frame_layout.setContentsMargins(0, 0, 0, 0)

        # Wrap widgets in a widget frame with class name 'widget'
        self._widget_frame.setLayout(self.widget_layout)
        self._widget_frame_layout.addWidget(self._widget_frame)
        self.setLayout(self._widget_frame_layout)

        self.callbacks: dict[str, Callable[..., object]] = {}
        self.register_callback("default", self._cb_do_nothing)
        self.register_callback("do_nothing", self._cb_do_nothing)
        self.register_callback("exec", self._cb_execute_subprocess)

        self.callback_default: str = "default"
        self.callback_timer: str = "default"
        self.callback_left: str = self.callback_default
        self.callback_middle: str = self.callback_default
        self.callback_right: str = self.callback_default

        self._event_service = EventService()
        self._hotkey_signal.connect(self._handle_hotkey_event)
        self._event_service.register_event("handle_widget_hotkey", self._hotkey_signal)

    def clear_hover_state(self):
        """Clear stuck :hover CSS state after opening a popup."""
        for w in [self, self._widget_frame, *self._widget_frame.findChildren(QWidget)]:
            w.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
            style = w.style()
            if style is not None:
                style.unpolish(w)
                style.polish(w)

    def _handle_hotkey_event(self, widget_name: str, action: str, target_screen: str) -> None:
        """
        Handle incoming hotkey events.
        """
        if not self.hotkey_enabled:
            return

        # Check if this event is for our widget (by config name)
        if widget_name != self.widget_name:
            return

        # Only respond if screens match exactly
        if not target_screen or self.screen_name != target_screen:
            return
        if self.host_context is not None:
            if self.host_context.services.hotkeys.owner(widget_name, target_screen) != self.host_context.instance_id:
                return

        # Execute the callback
        if action:
            self._run_callback(action)

    def register_callback(self, callback_name: str, fn: Callable[..., object]):
        self.callbacks[callback_name] = fn

    def attach(self, context: HostContext) -> None:
        if self._attached:
            raise RuntimeError("组件已经挂接。")
        self._attached = True
        self._generation += 1
        self.host_context = context
        self.bar_id, self.screen_name = context.host_id, context.screen.name()
        self.monitor_hwnd = context.monitor_hwnd
        context.services.register(self)
        context.owner = context.owner or self
        for child in self.findChildren(BaseWidget):
            if not child._attached:
                child_context = replace(context, instance_id=uuid4().hex,
                                        owner=context.owner if context.host_kind == "desktop" else child)
                child.attach(child_context)
        if self._timer_requested:
            self._drive = DriveState.SELF_TIMER
            self._start_timer_now(defer_first=True)
        if not context._visible:
            self.suspend()

    def add_disposer(self, action: Callable[[], object]) -> None:
        self._disposers.append(action)

    def use_provider(self, provider: QThread | QTimer) -> None:
        if self._attached:
            raise RuntimeError("Provider 必须在挂接前登记。")
        if provider not in self.providers:
            self.providers.append(provider)

    def connect_provider(self, signal, callback) -> None:
        signal.connect(callback)
        self.add_disposer(lambda: signal.disconnect(callback))

    def provider_refresh_allowed(self) -> bool:
        context = self.host_context
        return (self._attached and context is not None and context._visible
                and not context.anchor_rect.isNull() and self._drive is not DriveState.SUSPENDED
                and (self._drive is not DriveState.SCHEDULED or self._scheduler_tier == "event"))

    def start_timer(self):
        self._timer_requested = True
        if not self._attached:
            return
        if self._drive is DriveState.SUSPENDED:
            if self._resume_drive is DriveState.IDLE:
                self._resume_drive = DriveState.SELF_TIMER
            return
        if self._drive is DriveState.SCHEDULED:
            return
        if self._drive is DriveState.SELF_TIMER and self.timer.isActive():
            return
        self._drive = DriveState.SELF_TIMER
        self._start_timer_now(defer_first=False)

    def _start_timer_now(self, *, defer_first: bool) -> None:
        if not self._attached or self._drive is not DriveState.SELF_TIMER:
            raise RuntimeError("组件自身定时器驱动状态无效。")
        if self.timer_interval and self.timer_interval > 0:
            if self.timer.receivers(self.timer.timeout) == 0:
                self.timer.timeout.connect(self._self_refresh_if_valid)
            self.timer.start(self.timer_interval)
        generation = self._generation
        if defer_first:
            QTimer.singleShot(0, lambda: self._first_refresh_if_valid(generation))
        else:
            self._first_refresh_if_valid(generation)

    def _first_refresh_if_valid(self, generation: int) -> None:
        if not self._attached or generation != self._generation or self._drive is not DriveState.SELF_TIMER:
            return
        context = self.host_context
        if context is None or not context._visible:
            return
        if context.anchor_rect.isNull():
            self._awaiting_anchor = generation
            return
        self._awaiting_anchor = None
        self._timer_callback()

    def _self_refresh_if_valid(self) -> None:
        self._first_refresh_if_valid(self._generation)

    def update_host_anchor(self, owner: QWidget | None = None) -> None:
        if self.host_context is None:
            return
        self.host_context.update_anchor(owner or self.host_context.owner or self)
        if self._awaiting_anchor is not None:
            if self._drive is DriveState.SCHEDULED:
                self._scheduled_refresh_if_valid(self._awaiting_anchor)
            else:
                self._first_refresh_if_valid(self._awaiting_anchor)

    def _scheduled_refresh_if_valid(self, generation: int) -> None:
        if not self._attached or generation != self._generation or self._drive is not DriveState.SCHEDULED:
            return
        context = self.host_context
        if context is None or not context._visible:
            return
        if context.anchor_rect.isNull():
            self._awaiting_anchor = generation
            return
        self._awaiting_anchor = None
        self.refresh()

    def take_over_by_scheduler(self) -> None:
        if not self._attached:
            raise RuntimeError("未挂接组件不能接管调度。")
        self._generation += 1
        self._awaiting_anchor = None
        self.timer.stop()
        if self.timer.receivers(self.timer.timeout):
            self.timer.timeout.disconnect()
        if self._drive is DriveState.SUSPENDED:
            self._resume_drive = DriveState.SCHEDULED
        else:
            self._drive = DriveState.SCHEDULED

    def refresh(self) -> None:
        self._timer_callback()

    def suspend(self) -> None:
        if not self._attached or self._drive is DriveState.SUSPENDED:
            return
        self._resume_drive = self._drive
        self._drive = DriveState.SUSPENDED
        self._generation += 1
        self._awaiting_anchor = None
        self.timer.stop()
        self.host_context.services.unschedule(self.host_context.instance_id)

    def resume(self) -> None:
        if not self._attached or self._drive is not DriveState.SUSPENDED:
            return
        self._generation += 1
        self._drive = self._resume_drive
        self.update_host_anchor()
        if self._drive is DriveState.SELF_TIMER:
            self._start_timer_now(defer_first=True)
        elif self._drive is DriveState.SCHEDULED:
            self.host_context.services.schedule(self, self._scheduler_tier)

    def reattach(self, context: HostContext, owner: QWidget) -> None:
        if not self._attached:
            raise RuntimeError("未挂接组件不能迁移。")
        if context.instance_id != self.host_context.instance_id:
            raise ValueError("迁移必须保留组件实例标识。")
        drive = self._resume_drive if self._drive is DriveState.SUSPENDED else self._drive
        self._generation += 1
        self._awaiting_anchor = None
        self.timer.stop()
        previous_services = self.host_context.services
        if previous_services is context.services:
            context.services.move(self, context)
        self.host_context = context
        self.screen_name, self.bar_id, self.monitor_hwnd = context.screen.name(), context.host_id, context.monitor_hwnd
        context.update_anchor(owner)
        if previous_services is not context.services:
            context.services.register(self)
            previous_services.unregister(context.instance_id)
        self._drive = drive
        if drive is DriveState.SELF_TIMER:
            self._start_timer_now(defer_first=True)
        elif drive is DriveState.SCHEDULED:
            context.services.schedule(self, self._scheduler_tier)
        if not context._visible:
            self.suspend()
        for child in self.findChildren(BaseWidget):
            if not child._attached:
                continue
            previous = child.host_context
            if (previous.host_id, previous.host_kind, previous.screen, previous.services) != (
                    context.host_id, context.host_kind, context.screen, context.services):
                target = context.owner if context.host_kind == "desktop" else child
                child.reattach(replace(context, instance_id=previous.instance_id, owner=target), target)

    def set_host_visible(self, visible: bool) -> None:
        if self.host_context is None or self.host_context._visible == visible:
            return
        self.host_context._visible = visible
        self.resume() if visible else self.suspend()
        for child in self.findChildren(BaseWidget):
            child.set_host_visible(visible)

    def detach(self) -> None:
        for child in self.findChildren(BaseWidget):
            if child._attached:
                child.detach()
        self._generation += 1
        self._awaiting_anchor = None
        self.timer.stop()
        if self._attached:
            self.host_context.services.unregister(self.host_context.instance_id)
        self._attached = False
        self._drive = DriveState.IDLE
        self._event_service.unregister_signals(self)
        while self._disposers:
            self._disposers.pop()()
        self.host_context = None

    def closeEvent(self, event) -> None:
        self.detach()
        super().closeEvent(event)

    def event(self, event):
        if event.type() == QEvent.Type.DeferredDelete:
            self.detach()
        result = super().event(event)
        if hasattr(self, "host_context") and self.host_context is not None:
            if event.type() in (QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.Show):
                self.update_host_anchor()
        return result

    @override
    def mouseReleaseEvent(self, a0: QMouseEvent | None) -> None:
        if a0 is not None:
            self._handle_mouse_events(a0)

    @override
    def contextMenuEvent(self, a0: QContextMenuEvent | None) -> None:
        if a0 is not None:
            a0.accept()

    def _handle_mouse_events(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self._run_callback(self.callback_left)
        elif event.button() == Qt.MouseButton.MiddleButton:
            self._run_callback(self.callback_middle)
        elif event.button() == Qt.MouseButton.RightButton:
            self._run_callback(self.callback_right)

    def _run_callback(self, callback_str: str):
        callback_args: list[str]
        if " " in callback_str:
            callback_args = [arg.strip('"') for arg in re.findall(r'".+?"|[^ ]+', callback_str)]
            callback_type = callback_args[0]
            callback_args = callback_args[1:]
        else:
            callback_type = callback_str
            callback_args = []

        if callback_type not in self.callbacks:
            raise ValueError(f"组件回调不存在：{callback_type}")
        self.callback = self.callbacks[callback_type]
        self.callback(*callback_args)

    def _timer_callback(self):
        self._run_callback(self.callback_timer)

    def _cb_execute_subprocess(self, cmd: str, *cmd_args: str):
        if cmd in function_map:
            function_map[cmd]()
        else:
            subprocess.Popen([cmd, *cmd_args] if cmd_args else [cmd], shell=True)

    def _cb_do_nothing(self):
        pass

    def _init_container(self):
        self._widget_container_layout = QHBoxLayout()
        self._widget_container_layout.setSpacing(0)
        self._widget_container_layout.setContentsMargins(0, 0, 0, 0)
        self._widget_container = QFrame()
        self._widget_container.setLayout(self._widget_container_layout)
        self._widget_container.setProperty("class", "widget-container")
        self.widget_layout.addWidget(self._widget_container)
        self._widgets: list[QLabel] = []
        self._widgets_alt: list[QLabel] = []

    def build_widget_label(
        self,
        content: str,
        content_alt: str | None = None,
        label_placeholder: str | None = None,
        hide_icons: bool = False,
    ):
        def process_content(content: str, is_alt: bool = False) -> list[QLabel]:
            label_parts = re.split(r"(<span.*?>.*?</span>)", content)
            label_parts = [part for part in label_parts if part]
            widgets: list[QLabel] = []
            for part in label_parts:
                part = part.strip()
                if not part:
                    continue
                is_icon = "<span" in part and "</span>" in part
                if is_icon:
                    class_name = re.search(r'class=(["\'])([^"\']+?)\1', part)
                    class_result = class_name.group(2) if class_name else "icon"
                    icon = re.sub(r"<span.*?>|</span>", "", part).strip()
                    label = QLabel(icon)
                    label.setProperty("class", class_result)
                    if hide_icons:
                        label.hide()
                else:
                    label = QLabel(part)
                    label.setProperty("class", "label alt" if is_alt else "label")
                    if label_placeholder is not None:
                        label.setText(label_placeholder)
                label.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self._widget_container_layout.addWidget(label)
                widgets.append(label)
                if is_alt:
                    label.hide()
                elif not (is_icon and hide_icons):
                    label.show()
            return widgets

        self._widgets = process_content(content)
        if content_alt:
            self._widgets_alt = process_content(content_alt, is_alt=True)
