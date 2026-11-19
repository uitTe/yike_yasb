import logging
import uuid
from contextlib import suppress

from PyQt6.QtCore import QObject, QThread, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QScreen
from PyQt6.QtWidgets import QApplication
from qt_css_engine import TransitionEngine, extract_rules

from core.bar import Bar
from core.bar_helper import GlobalState
from core.config import get_desktop_config, get_runtime_config, get_stylesheet
from core.desktop.services import SharedServices
from core.events.service import EventService
from core.utils.controller import reload_application
from core.utils.utilities import get_screen_by_name
from core.utils.widget_builder import WidgetBuilder
from core.utils.win32.dock import DockWindowController
from core.utils.win32.hotkeys import (
    HotkeyBinding,
    HotkeyDispatcher,
    HotkeyListener,
    collect_widget_keybindings,
)
from core.utils.win32.taskbar import WindowsTaskbarController
from core.validation.bar import BarConfig
from core.validation.config import YasbConfig
from core.validation.desktop import DesktopConfig
from core.widgets.services.taskbar.window_manager import get_shared_task_manager


class BarManager(QObject):
    styles_modified = pyqtSignal()
    config_modified = pyqtSignal()

    def __init__(self, config: YasbConfig, stylesheet: str, desktop_config: DesktopConfig | None = None):
        super().__init__()
        self.config = config
        self.desktop_config = desktop_config if desktop_config is not None else get_desktop_config()
        self.stylesheet, self.rules = extract_rules(stylesheet)
        self.animation_engine = TransitionEngine(self.rules, parent=self)
        GlobalState.set_stylesheet(self.stylesheet)
        GlobalState.set_tooltip_options(self.config.tooltip)
        self.event_service = EventService()
        self.services = SharedServices(self)
        self.desktop_manager = None
        self.widget_event_listeners: set[type[QThread]] = set()
        self.bars: list[Bar] = []
        self.config.bars = {n: bar for n, bar in self.config.bars.items() if bar.enabled}
        self._threads: dict[type[QThread], QThread] = {}
        self._active_listeners = {}
        self._widget_builder = WidgetBuilder(self.config.widgets)
        self._prev_listeners: set[type[QThread]] = set()
        self._hotkey_listener: HotkeyListener | None = None
        self._hotkey_dispatcher: HotkeyDispatcher | None = None
        self._collected_keybindings: list[HotkeyBinding] = []
        self._registered_hotkey_widgets: set[tuple[str, str]] = set()  # (widget_name, screen_name)
        self._taskbar_controller: WindowsTaskbarController | None = None
        self._dock_controller: DockWindowController | None = None
        self._taskbar_replacements: list[Bar] = []

        self.styles_modified.connect(self.on_styles_modified)
        self.config_modified.connect(self.on_config_modified)
        app = QApplication.instance()
        if not isinstance(app, QApplication):
            raise RuntimeError("BarManager requires a running QApplication")
        self._app = app
        self.setParent(app)
        self._app.installEventFilter(self.animation_engine)
        self._app.screenAdded.connect(self.on_screens_update)
        self._app.screenRemoved.connect(self.on_screens_update)

    def _disconnect_reload_signals(self):
        with suppress(TypeError):
            self._app.screenAdded.disconnect(self.on_screens_update)
            self._app.screenRemoved.disconnect(self.on_screens_update)
            self.config_modified.disconnect(self.on_config_modified)

    @pyqtSlot()
    def on_styles_modified(self):
        stylesheet = get_stylesheet(show_error_dialog=True)
        if stylesheet and (stylesheet != self.stylesheet):
            self.stylesheet, new_rules = extract_rules(stylesheet)
            GlobalState.set_stylesheet(self.stylesheet)
            self.animation_engine.reload_rules(new_rules)
            for bar in self.bars:
                bar.setStyleSheet(self.stylesheet)
            if self.desktop_manager is not None:
                self.desktop_manager.set_stylesheet(self.stylesheet)

    @pyqtSlot()
    def on_config_modified(self):
        try:
            config, desktop = get_runtime_config()
        except Exception as e:
            logging.error("Error loading config: %s", e)
            return
        if config and (config != self.config or desktop != self.desktop_config):
            # Fields that don't trigger a full application reload
            exclude = {"watch_config", "watch_stylesheet"}

            if (config.model_dump(exclude=exclude) != self.config.model_dump(exclude=exclude)
                    or desktop != self.desktop_config):
                self._disconnect_reload_signals()
                reload_application("Reloading Application because of config change.")
            else:
                self.config = config
                logging.info("Configuration updated (no reload required).")
            logging.info("Successfully loaded updated config and re-initialised all bars.")

    @pyqtSlot(QScreen)
    def on_screens_update(self, _screen: QScreen) -> None:
        logging.info("Screens updated. Re-initialising all bars.")
        # 屏幕移除后立即停止旧宿主的事件与延迟更新，重载清理异步执行。
        get_shared_task_manager().stop()
        if self.desktop_manager is not None:
            self.desktop_manager.begin_stop()
        self._disconnect_reload_signals()
        reload_application("Reloading Application because of screen update.")

    def run_listeners_in_threads(self):
        self.services.start()

    def stop_listener_threads(self):
        self._disconnect_reload_signals()
        get_shared_task_manager().stop()
        self._app.removeEventFilter(self.animation_engine)
        if self._dock_controller is not None:
            self._dock_controller.stop()
            self._dock_controller = None
        if self._taskbar_controller is not None:
            self._taskbar_controller.stop()
            self._taskbar_controller = None
        # Stop hotkey listener first
        if self._hotkey_listener is not None:
            logging.info("Stopping HotkeyListener...")
            self._hotkey_listener.stop()
            if not self._hotkey_listener.wait(5000):
                raise TimeoutError("快捷键监听线程尚未结束。")
            self._hotkey_listener = None
            self._hotkey_dispatcher = None

        self.services.stop()
        self._threads.clear()
        self.widget_event_listeners.clear()

    @pyqtSlot(str)
    def _on_taskbar_guard_failed(self, message: str) -> None:
        logging.error("%s 底部 Dock 已隐藏，顶部栏和其他组件继续运行。", message)
        if self._dock_controller is not None:
            self._dock_controller.disable()
        for bar in self._taskbar_replacements:
            bar.hide()

    def initialize_bars(self, init: bool = False, *, start_services: bool = True) -> None:
        self._widget_builder = WidgetBuilder(self.config.widgets)
        primary_screen = QApplication.primaryScreen()
        primary_screen_name = primary_screen.name() if primary_screen else None

        available_screens = QApplication.screens()
        available_screen_names = [screen.name() for screen in available_screens]

        # Collect explicitly assigned screens
        assigned_screens: set[str] = set()
        for bar_config in self.config.bars.values():
            if bar_config.screens != ["*"] and bar_config.screens != ["**"]:
                for screen in bar_config.screens:
                    resolved_name = primary_screen_name if screen == "primary" else screen
                    if resolved_name not in available_screen_names:
                        logging.warning("Screen '%s' from config not found among connected screens.", resolved_name)
                        continue
                    assigned_screens.add(resolved_name)

        # Create bars
        initialized_screens: set[str] = set()
        for bar_name, bar_config in self.config.bars.items():
            if bar_config.screens == ["*"]:
                for screen in available_screens:
                    if screen.name() in assigned_screens:
                        continue
                    self.create_bar(bar_config, bar_name, screen, init)
                    initialized_screens.add(screen.name())
            elif bar_config.screens == ["**"]:
                for screen in available_screens:
                    self.create_bar(bar_config, bar_name, screen, init)
                    initialized_screens.add(screen.name())
            else:
                for screen_name in bar_config.screens:
                    resolved_name = primary_screen_name if screen_name == "primary" else screen_name
                    if resolved_name not in available_screen_names:
                        logging.warning("Screen '%s' from config not found among connected screens.", resolved_name)
                        continue
                    screen = get_screen_by_name(resolved_name)
                    if screen:
                        self.create_bar(bar_config, bar_name, screen, init)
                        initialized_screens.add(screen.name())

        self._initialized_screens = initialized_screens
        if start_services:
            self.start_services()

    def start_services(self) -> None:
        if self.desktop_manager is not None:
            self._initialized_screens.update(host.monitor.screen.name() for host in self.desktop_manager.hosts)
        self._collect_keybindings()
        self._start_hotkey_listener()
        self.run_listeners_in_threads()
        self._widget_builder.raise_alerts_if_errors_present()
        if self.config.window_animations:
            get_shared_task_manager().enable_window_animation()
        replacements = [bar for bar in self.bars if bar.config.window_flags.hide_windows_taskbar]
        if replacements:
            if any(bar.config.alignment.position != "bottom" or not bar.isVisible() for bar in replacements):
                raise RuntimeError("接管系统任务栏需要已经显示的底部 Dock")
            if any(not any(bar._widgets.values()) for bar in replacements):
                raise RuntimeError("接管系统任务栏的底部 Dock 必须加载组件")
            self._taskbar_controller = WindowsTaskbarController(self)
            self._taskbar_replacements = replacements
            self._taskbar_controller.failed.connect(self._on_taskbar_guard_failed)
            if not self._taskbar_controller.start():
                return
            self._dock_controller = DockWindowController(
                replacements, self, desktop_band=self.desktop_manager.band if self.desktop_manager is not None else None)
            self._dock_controller.start()

    def _collect_keybindings(self) -> None:
        """Collect keybindings from widget configurations used in enabled bars."""
        self._collected_keybindings.clear()
        seen_hotkeys: dict[str, str] = {}

        active_widget_names: set[str] = set()
        for bar_config in self.config.bars.values():
            if bar_config.enabled:
                widgets = bar_config.widgets
                active_widget_names.update(widgets.left + widgets.center + widgets.right)

        pending = list(active_widget_names)
        while pending:
            widget_config = self.config.widgets.get(pending.pop(), {})
            if not isinstance(widget_config, dict):
                continue
            if widget_config.get("type", "").endswith("grouper.GrouperWidget"):
                for child in widget_config.get("options", {}).get("widgets", []):
                    if child not in active_widget_names:
                        active_widget_names.add(child)
                        pending.append(child)

        for widget_name, widget_config in self.config.widgets.items():
            if widget_name not in active_widget_names or not isinstance(widget_config, dict):
                continue

            options = widget_config.get("options", {})
            keybindings = options.get("keybindings", [])

            if not keybindings:
                continue

            bindings = collect_widget_keybindings(widget_name, keybindings)

            for binding in bindings:
                # Check for conflicts
                hotkey_lower = binding.hotkey.lower()
                if hotkey_lower in seen_hotkeys:
                    existing_widget = seen_hotkeys[hotkey_lower]
                    logging.warning(
                        "Hotkey conflict: '%s' is already assigned to '%s', overriding with '%s'",
                        binding.hotkey,
                        existing_widget,
                        widget_name,
                    )
                    # Remove the old binding so the new one actually takes effect
                    self._collected_keybindings = [
                        b for b in self._collected_keybindings if b.hotkey.lower() != hotkey_lower
                    ]
                seen_hotkeys[hotkey_lower] = widget_name
                self._collected_keybindings.append(binding)

    def _start_hotkey_listener(self) -> None:
        """Start the hotkey listener if keybindings are configured."""
        if not self._collected_keybindings:
            return

        self._hotkey_dispatcher = HotkeyDispatcher(self.services)
        self._hotkey_listener = HotkeyListener(
            self._collected_keybindings,
            self._hotkey_dispatcher,
            self._initialized_screens,
        )
        self._hotkey_listener.start()
        logging.info("Starting HotkeyListener...")

    def create_bar(self, config: BarConfig, name: str, screen: QScreen, init: bool = False) -> None:
        screen_name = screen.name().replace("\\", "").replace(".", "")
        bar_id = f"{name}_{screen_name}_{str(uuid.uuid4())[:8]}"
        bar_widgets, widget_event_listeners = self._widget_builder.build_widgets(config.widgets.model_dump())

        for widget_list in bar_widgets.values():
            for widget in widget_list:
                widget.screen_name = screen.name()

        self.widget_event_listeners = self.widget_event_listeners.union(widget_event_listeners)
        self.bars.append(
            Bar(
                bar_id=bar_id,
                bar_name=name,
                bar_screen=screen,
                stylesheet=self.stylesheet,
                widgets=bar_widgets,
                config=config,
                init=init,
                services=self.services,
            )
        )
