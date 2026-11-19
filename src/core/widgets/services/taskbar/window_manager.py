import ctypes
import logging
from collections.abc import Callable
from ctypes.wintypes import SMALL_RECT
from typing import Any, override
from weakref import WeakSet

import PyQt6.sip as sip
from PyQt6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QObject, Qt, QTimer, pyqtSignal

from core.utils.win32 import constants as WCONST
from core.utils.win32.bindings.ole32 import ole32
from core.utils.win32.bindings.user32 import (
    DeregisterShellHookWindow,
    EnumWindows,
    GetForegroundWindow,
    IsWindow,
    RegisterShellHookWindow,
    RegisterWindowMessage,
    SetWinEventHook,
    UnhookWinEvent,
)
from core.utils.win32.bindings.user32 import user32 as _user32_raw
from core.utils.win32.structs import MSG, SHELLHOOKINFO, WINDOWPLACEMENT, WINEVENTPROC, WNDENUMPROC
from core.utils.win32.window_actions import fit_window_to_monitor
from core.widgets.services.taskbar.application_window import ApplicationWindow

logger = logging.getLogger("taskbar_window_manager")
logger.setLevel(logging.INFO)
# Global shared instance
_shared_task_manager: TaskbarWindowManager | None = None
_shellhook_event_filter: _ShellHookEventFilter | None = None


def get_shared_task_manager() -> TaskbarWindowManager:
    """Return the singleton TaskbarWindowManager instance, creating it if needed."""
    global _shared_task_manager
    if _shared_task_manager is None:
        _shared_task_manager = TaskbarWindowManager()
    return _shared_task_manager


def connect_taskbar(widget: Any) -> TaskbarWindowManager:
    """Wire a taskbar widget to the shared manager and push current windows to it."""
    task_manager = get_shared_task_manager()
    widget.task_manager = task_manager
    task_manager._widgets.add(widget)
    if getattr(widget.config, "tab_mode", False):
        task_manager._taskbar_widgets.add(widget)

    # Connect signals if the widget implements them
    if hasattr(widget, "_on_window_added"):
        task_manager.window_added.connect(widget._on_window_added)
    if hasattr(widget, "_on_window_removed"):
        task_manager.window_removed.connect(widget._on_window_removed)
    if hasattr(widget, "_on_window_updated"):
        task_manager.window_updated.connect(widget._on_window_updated)
    if hasattr(widget, "_on_window_minimize_changed"):
        task_manager.window_minimize_changed.connect(widget._on_window_minimize_changed)

    # Install native event filter once to catch SHELLHOOK via Qt
    global _shellhook_event_filter
    try:
        app = QCoreApplication.instance()
        if _shellhook_event_filter is None and app is not None:
            _shellhook_event_filter = _ShellHookEventFilter(lambda: _shared_task_manager)
            app.installNativeEventFilter(_shellhook_event_filter)
    except Exception as e:
        logger.warning("Failed to install native event filter: %s", e)

    # Try to obtain the top-level Qt window handle
    hwnd = None
    try:
        top = widget.window() if hasattr(widget, "window") else None
        if top is not None and hasattr(top, "winId"):
            hwnd = int(top.winId())
    except Exception as e:
        logger.warning("Unable to obtain Qt window handle for shell hook: %s", e)

    # Keep cloaked tasks if any connected widget has show_only_visible=False.
    # Once set to True, never downgrade - each widget filters independently via _should_show_window.
    try:
        keep_cloaked = bool(getattr(widget, "_show_only_visible", True) is False)
        if keep_cloaked:
            setattr(task_manager, "keep_cloaked_tasks", True)
        elif not hasattr(task_manager, "keep_cloaked_tasks"):
            setattr(task_manager, "keep_cloaked_tasks", False)
    except Exception:
        if not hasattr(task_manager, "keep_cloaked_tasks"):
            setattr(task_manager, "keep_cloaked_tasks", False)

    # Start the task manager using the Qt hwnd
    task_manager.start(hwnd)

    # Send existing windows to this widget
    if hasattr(widget, "_on_window_added"):
        for hwnd, app_window in task_manager.get_windows().items():
            try:
                window_data = app_window.as_dict()
                widget._on_window_added(hwnd, window_data)
            except Exception as e:
                logger.error("Error sending existing window %s to widget: %s", hwnd, e)

    return task_manager


def disconnect_taskbar(widget: Any) -> None:
    """解除单个组件订阅，其他屏幕继续使用共享服务。"""
    manager = widget.task_manager
    if manager is None or widget not in manager._widgets:
        return
    manager._widgets.discard(widget)
    manager._taskbar_widgets.discard(widget)
    for signal, slot in (
        (manager.window_added, widget._on_window_added),
        (manager.window_removed, widget._on_window_removed),
        (manager.window_updated, widget._on_window_updated),
        (manager.window_minimize_changed, widget._on_window_minimize_changed),
    ):
        signal.disconnect(slot)
    remaining = [item for item in manager._widgets if not sip.isdeleted(item)]
    if manager.is_initialized() and remaining and int(widget.window().winId()) == manager._shell_hook_hwnd:
        manager._unregister_shell_hooks()
        manager._register_shell_hooks(int(remaining[0].window().winId()))
    if not remaining:
        manager.stop()


class _ShellHookEventFilter(QAbstractNativeEventFilter):
    """Qt native event filter that forwards SHELLHOOK messages to the manager."""

    def __init__(self, manager_getter: Callable[[], TaskbarWindowManager | None]):
        super().__init__()
        self._get_manager = manager_getter  # callable returning TaskbarWindowManager

    @override
    def nativeEventFilter(self, eventType: Any, message: sip.voidptr | None) -> tuple[bool, sip.voidptr | None]:
        if eventType != b"windows_generic_MSG" or message is None:
            return False, sip.voidptr(0)
        msg = ctypes.cast(int(message), ctypes.POINTER(MSG)).contents
        manager = self._get_manager()
        if manager and msg.message == manager.shell_hook_message:
            result = manager.handle_shell_hook_message(int(msg.wParam), int(msg.lParam))
            return True, sip.voidptr(result)
        return False, sip.voidptr(0)


class TaskbarWindowManager(QObject):
    """
    Tracks top-level windows and emits signals on create/destroy/update/activation.
    Receives SHELLHOOK via the application's Qt top-level window; uses WinEvent hooks for cloak changes.
    """

    # Signal definitions for Qt integration
    window_added = pyqtSignal(int, dict)
    window_removed = pyqtSignal(int, dict)
    window_updated = pyqtSignal(int, dict)
    window_monitor_changed = pyqtSignal(int, dict)
    window_minimize_changed = pyqtSignal(int, bool)
    _native_event_received = pyqtSignal(int, int, object)

    shell_hook_message: int | None = None

    def __init__(self):
        super().__init__()
        self._windows: dict[int, ApplicationWindow] = {}
        self._widgets: WeakSet = WeakSet()
        self._taskbar_widgets: WeakSet = WeakSet()
        self.animator = None
        self._initialized = False
        self._shell_hook_registered = False
        self._shell_hook_hwnd: int | None = None
        self._win_event_hooks: list[int] = []
        self._com_initialized = False
        self.keep_cloaked_tasks = False
        # Debounce timers for per-hwnd coalesced updates (e.g., Explorer icon settling)
        self._pending_updates: dict[int, QTimer] = {}
        self._restore_bounds: dict[int, tuple[int, tuple[int, int, int, int], bool]] = {}
        self._pending_monitors: dict[int, tuple[QTimer, ApplicationWindow]] = {}
        self._native_event_received.connect(self._handle_native_event, Qt.ConnectionType.QueuedConnection)
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.stop)

        # Windows API setup
        self._user32 = _user32_raw
        self._ole32 = ole32

        # COM initialization
        try:
            self._ole32.CoInitialize(0)
            self._com_initialized = True
        except Exception as e:
            logger.warning("CoInitialize failed or already initialized: %s", e)

    def enable_window_animation(self) -> None:
        """在概览配置启用后，为已连接的顶部页签启动收放动画。"""
        if self.animator is None and self._taskbar_widgets:
            from core.widgets.services.taskbar.genie import GenieAnimator

            self.animator = GenieAnimator(self)
            for hwnd in self._windows:
                self.animator.remember(hwnd)

    def start(self, hwnd: int | None = None):
        """Register shell hooks on provided Qt hwnd; set WinEvent hooks and enumerate existing windows."""
        if self._initialized:
            return

        if not self._com_initialized:
            self._ole32.CoInitialize(0)
            self._com_initialized = True

        try:
            if not hwnd:
                raise RuntimeError("Qt top-level window handle (hwnd) is required for shell hooks")
            self._register_shell_hooks(hwnd)
            self._set_win_event_hooks()

            # Enumerate existing windows
            self._enumerate_existing_windows()
            if self.animator is not None:
                for window_hwnd in self._windows:
                    self.animator.remember(window_hwnd)

            self._initialized = True
            logger.info("TaskbarWindowManager is starting...")

        except Exception as e:
            logger.error("Failed to start TaskbarWindowManager: %s", e)
            self.stop()
            raise

    def stop(self):
        """Tear down hooks. Balance COM init if we created it."""
        if not self._initialized and not self._win_event_hooks and not self._shell_hook_registered:
            return
        self._initialized = False
        self._restore_bounds.clear()
        for timer, _window in self._pending_monitors.values():
            timer.stop()
            timer.deleteLater()
        self._pending_monitors.clear()
        self._windows.clear()

        if self.animator is not None:
            self.animator.stop()

        try:
            # Cleanup any pending debounce timers
            try:
                for t in list(self._pending_updates.values()):
                    try:
                        t.stop()
                        t.deleteLater()
                    except Exception:
                        pass
            finally:
                self._pending_updates.clear()
            self._cleanup_win_event_hooks()
            self._unregister_shell_hooks()

            self._initialized = False
            logger.info("TaskbarWindowManager stopped")

        except Exception as e:
            logger.error("Error stopping TaskbarWindowManager: %s", e)

        # COM uninitialization (balance CoInitialize)
        try:
            if self._com_initialized:
                self._ole32.CoUninitialize()
                self._com_initialized = False
        except Exception as e:
            logger.warning("CoUninitialize failed: %s", e)

    def _register_shell_hooks(self, hwnd: int):
        """Register shell hook messages on an existing Qt top-level window handle."""
        try:
            if not hwnd:
                raise ValueError("Invalid hwnd for shell hook registration")

            if not RegisterShellHookWindow(hwnd):
                raise RuntimeError("Failed to register shell hook on provided hwnd")

            self.shell_hook_message = RegisterWindowMessage("SHELLHOOK")
            if not self.shell_hook_message:
                raise RuntimeError("Failed to register SHELLHOOK message")

            self._shell_hook_registered = True
            self._shell_hook_hwnd = int(hwnd)

        except Exception as e:
            logger.error("Failed to register shell hooks on hwnd %s: %s", hwnd, e)
            raise

    def _set_win_event_hooks(self):
        """Install WinEvent hooks for cloak/uncloak, show/hide and minimize/restore."""
        try:

            def win_event_callback(
                hWinEventHook: int | None,
                eventType: int,
                hWnd: int | None,
                idObject: int,
                idChild: int,
                dwEventThread: int,
                dwmsEventTime: int,
            ) -> None:
                if hWnd and idObject == 0 and idChild == 0:
                    hwnd = int(hWnd)
                    window = self._windows.get(hwnd)
                    if window is None and eventType in (
                        WCONST.EVENT_OBJECT_LOCATIONCHANGE, WCONST.EVENT_SYSTEM_MOVESIZEEND
                    ):
                        return
                    self._native_event_received.emit(eventType, hwnd, window)

            self._win_event_callback = WINEVENTPROC(win_event_callback)
            callback_ptr = self._win_event_callback

            flags = WCONST.WINEVENT_OUTOFCONTEXT | WCONST.WINEVENT_SKIPOWNPROCESS

            location_hook = SetWinEventHook(
                WCONST.EVENT_OBJECT_LOCATIONCHANGE, WCONST.EVENT_OBJECT_LOCATIONCHANGE, 0, callback_ptr, 0, 0, flags
            )
            if location_hook:
                self._win_event_hooks.append(location_hook)
            else:
                raise ctypes.WinError(ctypes.get_last_error())

            move_hook = SetWinEventHook(
                WCONST.EVENT_SYSTEM_MOVESIZEEND, WCONST.EVENT_SYSTEM_MOVESIZEEND, 0, callback_ptr, 0, 0, flags
            )
            if not move_hook:
                raise ctypes.WinError(ctypes.get_last_error())
            self._win_event_hooks.append(move_hook)

            cloak_hook = SetWinEventHook(
                WCONST.EVENT_OBJECT_CLOAKED, WCONST.EVENT_OBJECT_UNCLOAKED, 0, callback_ptr, 0, 0, flags
            )

            if cloak_hook:
                self._win_event_hooks.append(cloak_hook)
            else:
                logger.warning("Failed to set cloak/uncloak event hooks")

            minimize_hook = SetWinEventHook(
                WCONST.EVENT_SYSTEM_MINIMIZESTART,
                WCONST.EVENT_SYSTEM_MINIMIZEEND,
                0,
                callback_ptr,
                0,
                0,
                flags,
            )
            if minimize_hook:
                self._win_event_hooks.append(minimize_hook)
            else:
                logger.warning("Failed to set minimize/restore event hooks")

            # SHOW/HIDE hooks unconditionally to capture transient windows
            show_hide_hook = SetWinEventHook(
                WCONST.EVENT_OBJECT_SHOW, WCONST.EVENT_OBJECT_HIDE, 0, callback_ptr, 0, 0, flags
            )
            if show_hide_hook:
                self._win_event_hooks.append(show_hide_hook)
            else:
                logger.warning("Failed to set show/hide event hooks")

        except Exception as e:
            logger.error("Failed to set WinEvent hooks: %s", e)
            raise

    def _handle_native_event(self, event: int, hwnd: int, window: ApplicationWindow | None) -> None:
        """在 GUI 线程处理原生事件，关闭后的窗口记录立即失效。"""
        if not self._initialized:
            return
        current = self._windows.get(hwnd)
        if window is not None and current is not window:
            if current is not None or event not in (WCONST.EVENT_OBJECT_SHOW, WCONST.EVENT_OBJECT_UNCLOAKED):
                return
        if event == WCONST.EVENT_OBJECT_LOCATIONCHANGE:
            if window is not None and hwnd not in self._pending_monitors:
                timer = QTimer(self)
                timer.setSingleShot(True)
                timer.timeout.connect(lambda: self._flush_monitor_update(hwnd, window))
                self._pending_monitors[hwnd] = timer, window
                timer.start(50)
            return
        self.refresh_window_monitor(hwnd)
        if event == WCONST.EVENT_SYSTEM_MOVESIZEEND:
            return
        if event == WCONST.EVENT_OBJECT_UNCLOAKED:
            self._on_window_uncloaked(hwnd)
        elif event == WCONST.EVENT_OBJECT_CLOAKED:
            self._on_window_cloaked(hwnd)
        elif event == WCONST.EVENT_OBJECT_SHOW:
            self._on_window_show(hwnd)
        elif event == WCONST.EVENT_OBJECT_HIDE:
            self._on_window_hide(hwnd)
        elif event == WCONST.EVENT_SYSTEM_MINIMIZESTART:
            self._on_window_minimized(hwnd, True)
        elif event == WCONST.EVENT_SYSTEM_MINIMIZEEND:
            self._on_window_minimized(hwnd, False)

    def _flush_monitor_update(self, hwnd: int, window: ApplicationWindow) -> None:
        pending = self._pending_monitors.get(hwnd)
        if pending is None or pending[1] is not window:
            return
        self._pending_monitors.pop(hwnd)
        pending[0].deleteLater()
        if self._windows.get(hwnd) is window:
            self.refresh_window_monitor(hwnd)
            if self.animator is not None and IsWindow(hwnd):
                self.animator.remember(hwnd)

    def refresh_window_monitor(self, hwnd: int) -> None:
        """按真实窗口位置提交归属，先移除原屏幕页签，再增加目标页签。"""
        if not self._initialized:
            return
        window = self._windows.get(hwnd)
        if window is None:
            return
        if not IsWindow(hwnd):
            self._remove_window(hwnd)
            return
        monitor = self._user32.MonitorFromWindow(hwnd, 2)
        if not monitor:
            if not IsWindow(hwnd):
                self._remove_window(hwnd)
                return
            raise ctypes.WinError(ctypes.get_last_error())
        if monitor == window.monitor_handle:
            return
        window.monitor_handle = monitor
        window.monitor_revision += 1
        self._restore_bounds.pop(hwnd, None)
        if self.animator is not None:
            self.animator.forget(hwnd)
            self.animator.remember(hwnd)
        data = window.as_dict()
        widgets = [widget for widget in self._widgets if not sip.isdeleted(widget)]
        for should_show in (False, True):
            for widget in widgets:
                if widget._should_show_window(hwnd, data) == should_show:
                    widget._on_window_monitor_changed(hwnd, data)
        self.window_monitor_changed.emit(hwnd, data)

    def handle_shell_hook_message(self, wparam: int, lparam: int) -> int:
        """Handle shell hook messages and schedule appropriate updates."""
        if not self._initialized:
            return 0
        if wparam == WCONST.HSHELL_GETMINRECT and lparam:
            info = SHELLHOOKINFO.from_address(lparam)
            for widget in self._taskbar_widgets:
                if sip.isdeleted(widget):
                    continue
                rect = widget.get_minimize_rect(info.hwnd)
                if rect is None:
                    continue
                # Windows 的 Shell 消息可使用四个 SHORT 传递动画矩形。
                if info.rc.right == 0 and info.rc.bottom == 0:
                    packed = SMALL_RECT.from_address(lparam + SHELLHOOKINFO.rc.offset)
                    packed.Left, packed.Top = rect.left, rect.top
                    packed.Right, packed.Bottom = rect.right, rect.bottom
                else:
                    info.rc.left, info.rc.top = rect.left, rect.top
                    info.rc.right, info.rc.bottom = rect.right, rect.bottom
                logger.debug(
                    "窗口 %s 最小化目标：%s, %s, %s, %s", info.hwnd, rect.left, rect.top, rect.right, rect.bottom
                )
                if self.animator is not None:
                    self.animator.animate(info.hwnd, rect)
                return 1
            return 0
        try:
            event = wparam
            hwnd_int = int(lparam) if lparam else 0

            if event == WCONST.HSHELL_WINDOWCREATED:
                self._on_window_created(hwnd_int)
            elif event == WCONST.HSHELL_WINDOWDESTROYED:
                self._on_window_destroyed(hwnd_int)
            elif event in (WCONST.HSHELL_WINDOWACTIVATED, WCONST.HSHELL_RUDEAPPACTIVATED):
                self._on_window_activated(hwnd_int)
            elif event == WCONST.HSHELL_REDRAW:
                self._on_window_redraw(hwnd_int)
            elif event == WCONST.HSHELL_FLASH:
                self._on_window_flash(hwnd_int)
            elif event == WCONST.HSHELL_ENDTASK:
                self._on_window_destroyed(hwnd_int)
            elif event == WCONST.HSHELL_WINDOWREPLACING:
                self._on_window_replacing(hwnd_int)
            elif event == WCONST.HSHELL_WINDOWREPLACED:
                self._on_window_replaced(hwnd_int)
            elif event == WCONST.HSHELL_MONITORCHANGED:
                self._on_window_monitor_changed(hwnd_int)
            else:
                pass

            return 0

        except Exception as e:
            logger.error("Error handling shell hook message: %s", e)
            return 0

    def _on_window_created(self, hwnd: int) -> None:
        """Create or update immediately; rely on HSHELL_MONITORCHANGED for monitor updates."""
        if self.animator is not None:
            self.animator.remember(hwnd)
        try:
            if hwnd in self._windows:
                self._update_window(hwnd)
            else:
                self._add_window(hwnd)
        except Exception as e:
            logger.error("Error handling window created for %s: %s", hwnd, e)

    def _on_window_destroyed(self, hwnd: int) -> None:
        """Remove a window when it's destroyed."""
        self._restore_bounds.pop(hwnd, None)
        if self.animator is not None:
            self.animator.forget(hwnd)
        try:
            if hwnd in self._windows:
                self._remove_window(hwnd)
        except Exception as e:
            logger.error("Error handling window destroyed for %s: %s", hwnd, e)

    def _on_window_minimized(self, hwnd: int, minimized: bool) -> None:
        """Report that a tracked window was minimized or restored."""
        if hwnd in self._windows:
            if minimized:
                placement = WINDOWPLACEMENT(length=ctypes.sizeof(WINDOWPLACEMENT))
                if not self._user32.GetWindowPlacement(hwnd, ctypes.byref(placement)):
                    raise ctypes.WinError(ctypes.get_last_error())
                rect = placement.rcNormalPosition
                self._restore_bounds[hwnd] = (
                    self._user32.MonitorFromWindow(hwnd, 2),
                    (rect.left, rect.top, rect.right, rect.bottom),
                    placement.showCmd == WCONST.SW_MAXIMIZE or bool(placement.flags & 2),
                )
            elif IsWindow(hwnd) and not self._user32.IsIconic(hwnd):
                saved = self._restore_bounds.pop(hwnd, None)
                # 系统恢复沿用当前屏幕，任务栏跨屏恢复使用已经调整过的位置。
                normal = saved[1] if saved and saved[0] == self._user32.MonitorFromWindow(hwnd, 2) else None
                if saved and saved[2] and not self._user32.IsZoomed(hwnd):
                    self._user32.ShowWindow(hwnd, WCONST.SW_MAXIMIZE)
                fit_window_to_monitor(hwnd, hwnd, normal)
            self.window_minimize_changed.emit(hwnd, minimized)

    def _on_window_activated(self, hwnd: int) -> None:
        """Mark activated window active and clear flashing; emit updates for state changes."""
        self.refresh_window_monitor(hwnd)
        try:
            foreground_hwnd = GetForegroundWindow()

            if not hwnd and foreground_hwnd:
                hwnd = foreground_hwnd

            windows_to_update: set[int] = set()
            old_states: dict[int, bool] = {}

            for window_hwnd, window in self._windows.items():
                if hasattr(window, "is_active"):
                    old_states[window_hwnd] = window.is_active

            for window_hwnd, window in self._windows.items():
                if hasattr(window, "is_active"):
                    window.is_active = False
                    if old_states.get(window_hwnd, False) != window.is_active:
                        windows_to_update.add(window_hwnd)

            if hwnd and hwnd in self._windows:
                window = self._windows[hwnd]
                if hasattr(window, "is_active"):
                    window.is_active = True
                    if old_states.get(hwnd, False) != window.is_active:
                        windows_to_update.add(hwnd)
                if hasattr(window, "is_flashing") and window.is_flashing:
                    window.is_flashing = False
                    windows_to_update.add(hwnd)
            elif hwnd:
                self._add_window(hwnd, is_active=True)
            else:
                if foreground_hwnd and foreground_hwnd in self._windows:
                    window = self._windows[foreground_hwnd]
                    if hasattr(window, "is_active"):
                        window.is_active = True
                        if old_states.get(foreground_hwnd, False) != window.is_active:
                            windows_to_update.add(foreground_hwnd)
                    if hasattr(window, "is_flashing") and window.is_flashing:
                        window.is_flashing = False
                        windows_to_update.add(foreground_hwnd)

            for window_hwnd in windows_to_update:
                if window_hwnd in self._windows:
                    window_data = self._windows[window_hwnd].as_dict()
                    self.window_updated.emit(window_hwnd, window_data)

        except Exception as e:
            logger.error("Error handling window activated for %s: %s", hwnd, e)

    def _on_window_redraw(self, hwnd: int) -> None:
        """Update or add window on redraw notification."""
        try:
            if hwnd in self._windows:
                # Debounce redraw to avoid reading icon too early (e.g., Explorer folder switch)
                self._debounce_update(hwnd, delay=50)
            else:
                self._add_window(hwnd)
        except Exception as e:
            logger.error("Error handling window redraw for %s: %s", hwnd, e)

    def _on_window_flash(self, hwnd: int) -> None:
        """Mark window as flashing and emit an update when the state changes."""
        self.refresh_window_monitor(hwnd)
        if hwnd == GetForegroundWindow() and not self._user32.IsIconic(hwnd):
            return
        try:
            if hwnd in self._windows:
                window = self._windows[hwnd]
                if hasattr(window, "is_flashing"):
                    was_flashing = window.is_flashing
                    window.is_flashing = True
                    if not was_flashing:
                        window_data = window.as_dict()
                        self.window_updated.emit(hwnd, window_data)
                    else:
                        self._update_window(hwnd)
                else:
                    self._update_window(hwnd)
            else:
                self._add_window(hwnd, is_flashing=True)
        except Exception as e:
            logger.error("Error handling window flash for %s: %s", hwnd, e)

    def _on_window_replacing(self, hwnd: int) -> None:
        """Handle replacement by updating if present."""
        if hwnd in self._windows:
            self._update_window(hwnd)

    def _on_window_replaced(self, hwnd: int) -> None:
        """Remove old window on replacement."""
        if hwnd in self._windows:
            self._remove_window(hwnd)

    def _on_window_monitor_changed(self, hwnd: int) -> None:
        """同步 Shell 通知对应窗口的真实屏幕。"""
        if hwnd in self._windows:
            self.refresh_window_monitor(hwnd)
        else:
            self._try_add_window_delayed(hwnd, delay=50)

    def _on_window_cloaked(self, hwnd: int) -> None:
        """Cloaked: keep or remove based on preference (keep_cloaked_tasks)."""
        try:
            if hwnd in self._windows:
                app_window = self._windows[hwnd]
                if getattr(self, "keep_cloaked_tasks", False):
                    # Keep and refresh so widgets can react
                    app_window.update()
                    self.window_updated.emit(hwnd, app_window.as_dict())
                else:
                    # Keep UWP transient frames, let widgets filter them
                    is_uwp = False
                    try:
                        cls = (app_window.class_name or "").strip()
                        pname = (app_window.process_name or "").strip()
                        is_uwp = (
                            cls in ("Windows.UI.Core.CoreWindow", "ApplicationFrameWindow")
                            or pname == "ApplicationFrameHost.exe"
                        )
                    except Exception:
                        is_uwp = False

                    if is_uwp:
                        # Keep and refresh _update_window has the UWP transient-keep heuristic
                        app_window.update()
                        self.window_updated.emit(hwnd, app_window.as_dict())
                    else:
                        # Remove when not keeping cloaked tasks
                        self._remove_window(hwnd)
        except Exception as e:
            logger.error("Error handling window cloaked for %s: %s", hwnd, e)

    def _on_window_uncloaked(self, hwnd: int) -> None:
        """Uncloaked: ensure tracking and refresh UI."""
        try:
            if hwnd in self._windows:
                # Already tracked force-emit so widgets that removed it while cloaked can re-add it
                app_window = self._windows[hwnd]
                app_window.update()
                self.window_updated.emit(hwnd, app_window.as_dict())
            else:
                # Was removed while cloaked; add it back now that it's visible
                self._add_window(hwnd)
        except Exception as e:
            logger.error("Error handling window uncloaked for %s: %s", hwnd, e)

    def _on_window_show(self, hwnd: int) -> None:
        """SHOW event add or refresh the window."""
        try:
            if hwnd in self._windows:
                self._update_window(hwnd)
            else:
                self._add_window(hwnd)
        except Exception as e:
            logger.error("Error handling window show for %s: %s", hwnd, e)

    def _on_window_hide(self, hwnd: int) -> None:
        """HIDE event remove from taskbar tracking."""
        try:
            if hwnd in self._windows:
                self._remove_window(hwnd)
        except Exception as e:
            logger.error("Error handling window hide for %s: %s", hwnd, e)

    def _add_window(self, hwnd: int, is_active: bool = False, is_flashing: bool = False) -> None:
        """Create and track a window if it should be on the taskbar."""
        if hwnd in self._windows:
            self._update_window(hwnd)
            return
        try:
            # Validate the handle is a real window
            if not IsWindow(hwnd):
                return

            # Create ApplicationWindow instance
            app_window = ApplicationWindow(hwnd)

            # Check if window should be shown in taskbar
            if not app_window.is_taskbar_window():
                # For UWP apps, sometimes they need a moment to fully initialize
                # Schedule a delayed check for UWP apps that might not be ready yet
                try:
                    if app_window.class_name in ["ApplicationFrameWindow", "Windows.UI.Core.CoreWindow"]:
                        QTimer.singleShot(500, lambda: self._delayed_uwp_check(hwnd))
                except:
                    pass
                return

            # Set initial state
            if hasattr(app_window, "is_active"):
                app_window.is_active = is_active
            if hasattr(app_window, "is_flashing"):
                app_window.is_flashing = is_flashing

            # Add to collection
            self._windows[hwnd] = app_window

            # Emit signal
            window_data = app_window.as_dict()
            self.window_added.emit(hwnd, window_data)

        except Exception as e:
            logger.error("Error adding window %s: %s", hwnd, e)

    def _delayed_uwp_check(self, hwnd: int) -> None:
        """Retry adding UWP windows after a short delay."""
        if not self._initialized:
            return
        try:
            if hwnd in self._windows:
                return

            if not IsWindow(hwnd):
                return

            app_window = ApplicationWindow(hwnd)
            if app_window.is_taskbar_window():
                self._windows[hwnd] = app_window
                window_data = app_window.as_dict()
                self.window_added.emit(hwnd, window_data)
        except Exception as e:
            logger.error("Delayed UWP check failed for %s: %s", hwnd, e)

    def _try_add_window_delayed(self, hwnd: int, delay: int = 50) -> None:
        """Try to add a window after a delay (for monitor changes)."""

        def delayed_check():
            if not self._initialized:
                return
            try:
                if hwnd in self._windows:
                    return

                if not IsWindow(hwnd):
                    return

                app_window = ApplicationWindow(hwnd)
                if app_window.is_taskbar_window():
                    self._windows[hwnd] = app_window
                    window_data = app_window.as_dict()
                    self.window_added.emit(hwnd, window_data)
            except Exception as e:
                logger.error("Delayed window add failed for %s: %s", hwnd, e)

        QTimer.singleShot(delay, delayed_check)

    def _remove_window(self, hwnd: int) -> None:
        """Stop tracking a window and emit removal."""
        pending = self._pending_monitors.pop(hwnd, None)
        if pending is not None:
            pending[0].stop()
            pending[0].deleteLater()
        self._restore_bounds.pop(hwnd, None)
        try:
            if hwnd in self._windows:
                app_window = self._windows[hwnd]
                window_data = app_window.as_dict()
                del self._windows[hwnd]
                self.window_removed.emit(hwnd, window_data)

        except Exception as e:
            logger.error("Error removing window %s: %s", hwnd, e)

    def _update_window(self, hwnd: int) -> None:
        """Update cached data for a window and emit if something changed."""
        if not self._initialized:
            return
        self.refresh_window_monitor(hwnd)
        try:
            if hwnd in self._windows:
                app_window = self._windows[hwnd]
                old_data = app_window.as_dict()

                app_window.update()

                if not app_window.is_taskbar_window():
                    # Keep UWP windows through transient transitions, let widgets filter them
                    try:
                        cls = (app_window.class_name or "").strip()
                        pname = (app_window.process_name or "").strip()
                        is_uwp = (
                            cls in ("Windows.UI.Core.CoreWindow", "ApplicationFrameWindow")
                            or pname == "ApplicationFrameHost.exe"
                        )
                        if is_uwp:
                            new_data = app_window.as_dict()
                            self.window_updated.emit(hwnd, new_data)
                            return
                    except Exception:
                        pass
                    # If cloaked and preference says keep cloaked tasks, keep and emit
                    try:
                        is_cloaked = bool(app_window.is_cloaked())
                    except Exception:
                        is_cloaked = False

                    if is_cloaked and getattr(self, "keep_cloaked_tasks", False):
                        new_data = app_window.as_dict()
                        self.window_updated.emit(hwnd, new_data)
                        return

                    # Otherwise remove
                    self._remove_window(hwnd)
                    return

                new_data = app_window.as_dict()

                if old_data != new_data:
                    self.window_updated.emit(hwnd, new_data)

        except Exception as e:
            logger.error("Error updating window %s: %s", hwnd, e)

    def _schedule_window_update(self, hwnd: int) -> None:
        """Schedule a window update on the Qt event loop."""
        QTimer.singleShot(0, lambda: self._update_window(hwnd))

    def _debounce_update(self, hwnd: int, delay: int = 60):
        """Coalesce rapid updates for a hwnd within 'delay' ms by resetting a single-shot timer."""
        try:
            existing = self._pending_updates.get(hwnd)
            if existing is not None:
                try:
                    existing.stop()
                    existing.deleteLater()
                except Exception:
                    pass
            timer = QTimer(self)
            timer.setSingleShot(True)
            window = self._windows.get(hwnd)

            def fire():
                try:
                    self._pending_updates.pop(hwnd, None)
                except Exception:
                    self._pending_updates.clear()
                if self._windows.get(hwnd) is window:
                    self._update_window(hwnd)

            timer.timeout.connect(fire)
            self._pending_updates[hwnd] = timer
            timer.start(max(0, int(delay)))
        except Exception as e:
            logger.debug("debounce failed for %s: %s", hwnd, e)

    def _enumerate_existing_windows(self):
        """Enumerate and track existing windows at startup."""
        try:

            def enum_proc(hwnd: int, lParam: object) -> bool:
                try:
                    self._add_window(hwnd)
                except:
                    pass
                return True

            EnumWindows(WNDENUMPROC(enum_proc), 0)

            foreground_hwnd = GetForegroundWindow()
            if foreground_hwnd and foreground_hwnd in self._windows:
                window = self._windows[foreground_hwnd]
                if hasattr(window, "is_active"):
                    window.is_active = True

        except Exception as e:
            logger.error("Error enumerating existing windows: %s", e)

    # Removed helper: simplified to call _on_window_monitor_changed after creation

    def _cleanup_win_event_hooks(self):
        """Uninstall WinEvent hooks."""
        for hook in self._win_event_hooks:
            try:
                UnhookWinEvent(hook)
            except:
                pass
        self._win_event_hooks.clear()

    def _unregister_shell_hooks(self):
        """Unregister shell hook window."""
        if self._shell_hook_registered and self._shell_hook_hwnd:
            try:
                DeregisterShellHookWindow(self._shell_hook_hwnd)
                self._shell_hook_registered = False
                self._shell_hook_hwnd = None
            except Exception as e:
                logger.error("Error unregistering shell hooks: %s", e)

    # Hidden window creation/destruction removed

    def rescan_windows(self) -> None:
        """Forget every tracked window and enumerate the open ones again."""
        self._windows.clear()
        self._enumerate_existing_windows()

    def get_windows(self) -> dict[int, ApplicationWindow]:
        """Return a copy of all tracked windows keyed by hwnd."""
        return self._windows.copy()

    def get_window(self, hwnd: int) -> ApplicationWindow | None:
        """Return a tracked window by handle or None."""
        return self._windows.get(hwnd)

    def is_initialized(self) -> bool:
        """True if the manager has started and installed its hooks."""
        return self._initialized
