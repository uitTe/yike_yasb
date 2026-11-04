from asyncio import AbstractEventLoop, Event

from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QApplication

from core.i18n import initialize_language


class YASBApplication(QApplication):
    """
    Subclass of QApplication to provide type-safe access to application-wide
    asyncio loop and shutdown events.
    Might also be used to store other application-wide state.
    """

    def __init__(self, args: list[str]):
        super().__init__(args)
        initialize_language()
        self.loop: AbstractEventLoop | None = None
        self.close_event: Event | None = None
        self.shutdown_coordinator = None
        self.exit_code = 0
        self.aboutToQuit.connect(self._verify_shutdown)

    def _verify_shutdown(self):
        if self.shutdown_coordinator is not None and self.shutdown_coordinator.state != "STOPPED":
            raise RuntimeError("程序最终退出前尚未取得完整清理确认。")

    def event(self, event):
        if event.type() == QEvent.Type.Quit and self.shutdown_coordinator is not None:
            if self.shutdown_coordinator.state != "STOPPED":
                from core.utils.controller import exit_application

                exit_application("应用窗口请求退出。")
                event.ignore()
                return True
        return super().event(event)
