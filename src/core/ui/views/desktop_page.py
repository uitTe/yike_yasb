"""桌面整理启用设置及公共配置版本选择。"""

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QCheckBox, QVBoxLayout, QWidget

from core.ui.views.configuration_recovery import ConfigurationRecoveryDialog  # noqa: F401
from core.ui.widget_catalog import text
from core.validation.desktop import DesktopConfig


class DesktopSettingsPage(QWidget):
    changed = pyqtSignal()

    def __init__(self, document, main_document, parent=None):
        super().__init__(parent)
        self.document = document
        self.pending = False
        config = DesktopConfig.model_validate(document.data)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.enabled = QCheckBox(text("Enable desktop organization", "启用桌面整理"), self)
        self.enabled.setChecked(config.enabled)
        self.enabled.toggled.connect(self._changed)
        layout.addWidget(self.enabled)

    def _changed(self):
        self.pending = True
        self.changed.emit()

    def collect(self):
        self.document.assign(("enabled",), self.enabled.isChecked())
        self.pending = False
