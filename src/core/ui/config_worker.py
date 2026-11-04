"""配置事务在工作线程执行，等待期间继续处理 Qt 消息。"""

import logging
from collections.abc import Callable

from PyQt6.QtCore import QCoreApplication, QEventLoop, QThread


class ConfigWorker(QThread):
    def __init__(self, action: Callable):
        super().__init__()
        self.action = action
        self.result = None
        self.error: BaseException | None = None

    def run(self) -> None:
        try:
            self.result = self.action()
        except BaseException as error:
            self.error = error
            logging.exception("配置事务执行失败。")


def run_config_action(action: Callable):
    app = QCoreApplication.instance()
    if app is None or QThread.currentThread() != app.thread():
        return action()
    loop = QEventLoop()
    worker = ConfigWorker(action)
    worker.finished.connect(loop.quit)
    worker.start()
    loop.exec()
    worker.wait()
    if worker.error is not None:
        raise worker.error
    return worker.result
