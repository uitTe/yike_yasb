import pytest
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QWidget

from core.desktop.host_context import HostContext
from core.desktop.services import SharedServices, instance_id
from core.desktop.window.screenspace import ScreenSpace
from core.events.service import EventService
from core.widgets.base import BaseWidget, DriveState

pytestmark = pytest.mark.native_host


def context_for(services, monitor):
    return HostContext("host", "desktop", instance_id(), monitor.screen, monitor.handle, services)


def test_real_qt_drive_handoff_waits_for_anchor_and_invalidates_old_generation(qapp):
    monitor = ScreenSpace().monitors[0]
    services = SharedServices()
    widget = BaseWidget(timer_interval=10)
    count = []
    widget.register_callback("record", lambda: count.append(widget._generation))
    widget.callback_timer = "record"
    widget.start_timer()
    widget.attach(context_for(services, monitor))
    QTest.qWait(30)
    assert not count
    widget.update_host_anchor(widget)
    assert len(count) == 1
    generation = widget._generation
    services.schedule(widget, "fast")
    widget._first_refresh_if_valid(generation)
    widget.start_timer()
    assert not widget.timer.isActive() and widget._drive is DriveState.SCHEDULED
    QTest.qWait(20)
    assert len(count) == 2
    widget.suspend()
    widget.start_timer()
    assert widget._resume_drive is DriveState.SCHEDULED
    widget.resume()
    assert widget._drive is DriveState.SCHEDULED and not widget.timer.isActive()
    widget.detach()
    QTest.qWait(20)
    assert not services.tasks and not services.widgets
    widget.deleteLater()


def test_real_hotkey_owner_transfer_and_subscription_release(qapp):
    monitor = ScreenSpace().monitors[0]
    services, handled, widgets = SharedServices(), [], []
    events = EventService()
    before = sum(map(len, events._registered_event_signals.values()))
    for index in range(3):
        widget = BaseWidget()
        widget.widget_name = "shared"
        widget.register_callback("record", lambda index=index: handled.append(index))
        widget.attach(context_for(services, monitor))
        widgets.append(widget)
    services.dispatch_hotkey("shared", "record", monitor.screen.name())
    assert handled == [0]
    widgets[1].detach()
    widgets[0].detach()
    services.dispatch_hotkey("shared", "record", monitor.screen.name())
    assert handled == [0, 2]
    widgets[2].detach()
    assert services.hotkeys.owner("shared", monitor.screen.name()) is None
    assert sum(map(len, events._registered_event_signals.values())) == before
    for widget in widgets:
        widget.deleteLater()


def test_real_nested_widgets_preserve_identity_when_moving_between_screens(qapp):
    monitors = ScreenSpace().monitors
    assert len(monitors) >= 2
    services = SharedServices()
    first, second = QWidget(), QWidget()
    first.setScreen(monitors[0].screen)
    second.setScreen(monitors[1].screen)
    parent, child = BaseWidget(), BaseWidget()
    parent.setParent(first)
    child.setParent(parent)
    context = context_for(services, monitors[0])
    context.owner = first
    parent.attach(context)
    child_id = child.host_context.instance_id
    parent.setParent(second)
    destination = HostContext("second", "desktop", context.instance_id,
                              monitors[1].screen, monitors[1].handle, services, owner=second)
    parent.reattach(destination, second)
    assert parent.host_context.instance_id == context.instance_id
    assert child.host_context.instance_id == child_id
    assert child.host_context.host_id == "second" and child.host_context.screen is monitors[1].screen
    assert services.grants[child_id].key[1] == monitors[1].screen.name()
    parent.set_host_visible(False)
    assert parent._drive is DriveState.SUSPENDED and child._drive is DriveState.SUSPENDED
    parent.set_host_visible(True)
    assert child.host_context._visible
    parent.detach()
    assert not services.widgets and not services.grants
    first.deleteLater()
    second.deleteLater()
