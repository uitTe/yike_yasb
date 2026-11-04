"""公共配置版本选择界面。"""

from pathlib import Path

from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QTabWidget, QVBoxLayout, QWidget

from core.ui.config_transaction import ConfigTransaction
from core.ui.config_worker import run_config_action
from core.ui.document_version_store import snapshot
from core.ui.widget_catalog import text


class ConfigurationRecoveryDialog(QDialog):
    def __init__(self, root: Path, *, drafts=None, parent=None):
        super().__init__(parent)
        self.root, self.drafts = root, drafts
        self.baseline, self.pending = {}, ()
        self.saved = False
        self.validated = False
        self.setWindowTitle(text('Choose configuration versions', '选择配置版本'))
        self.resize(1050, 720)
        layout = QVBoxLayout(self)
        self.message = QLabel(text('Review the disk versions and the contents to retain. Saving preserves all existing versions.',
                                  '查看当前磁盘版本与准备保留的内容。确认后建立新事务，保留全部已有版本。'))
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        tabs = QTabWidget(self)
        self.editors, self.disk = {}, {}
        for name in ('config.yaml', 'desktop.yaml'):
            panel = QWidget()
            columns = QHBoxLayout(panel)
            disk, editor = QPlainTextEdit(panel), QPlainTextEdit(panel)
            disk.setReadOnly(True)
            for title, control in [(text('Current disk version', '当前磁盘版本'), disk),
                                   (text('Contents to retain', '准备保留的内容'), editor)]:
                column = QVBoxLayout()
                column.addWidget(QLabel(title))
                column.addWidget(control)
                columns.addLayout(column, 1)
            tabs.addTab(panel, name)
            self.editors[name], self.disk[name] = editor, disk
        layout.addWidget(tabs, 1)
        buttons = QHBoxLayout()
        for label, callback in [(text('Recheck disk versions', '重新核对磁盘版本'), self.compare),
                                (text('Use disk contents', '采用磁盘内容'), self.use_disk),
                                (text('Save selected versions', '确认保存所选版本'), self.save)]:
            button = QPushButton(label)
            button.clicked.connect(callback)
            buttons.addWidget(button)
        self.continuation = QPushButton(text('Continue editing', '继续编辑配置'), self)
        self.continuation.setEnabled(False)
        self.continuation.clicked.connect(self.accept)
        buttons.addWidget(self.continuation)
        layout.addLayout(buttons)
        self.compare()
        for name, editor in self.editors.items():
            content = (self.drafts[name] if self.drafts is not None else
                       self.baseline[name].content if name in self.baseline else b'')
            editor.setPlainText((content or b'').decode('utf-8'))

    def compare(self):
        def read_versions():
            transaction = ConfigTransaction(self.root)
            return ({name: snapshot(self.root / name, allow_absent=True) for name in self.editors},
                    transaction.pending_choices())

        try:
            self.baseline, self.pending = run_config_action(read_versions)
        except (OSError, ValueError) as error:
            self.validated = False
            self.message.setText(str(error))
            return
        self.validated = True
        self.message.setText(text('Disk versions checked. Choose the contents to retain, then save.',
                                 '已核对磁盘版本。请选择准备保留的内容，再确认保存。'))
        for name, editor in self.disk.items():
            editor.setPlainText((self.baseline[name].content or b'').decode('utf-8'))

    def use_disk(self):
        for name, editor in self.editors.items():
            editor.setPlainText(self.disk[name].toPlainText())

    def save(self):
        if not self.validated:
            self.message.setText(text('Check the disk versions and transactions again before saving.',
                                     '磁盘版本或事务尚未完成核对，请先重新检查。'))
            return
        documents = {}
        for name, editor in self.editors.items():
            content = self.baseline[name].content or b''
            selected = editor.toPlainText()
            current = content.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')
            if selected == current:
                documents[name] = content
            else:
                newline = '\r\n' if b'\r\n' in content else '\n'
                documents[name] = selected.replace('\n', newline).encode('utf-8')
        try:
            result = run_config_action(lambda: ConfigTransaction(self.root).resolve(documents, self.baseline, self.pending))
        except (OSError, ValueError) as error:
            self.message.setText(str(error))
            return
        self.baseline, self.saved = result.snapshots(), True
        self.continuation.setEnabled(True)
        self.message.setText(text('Configuration saved. Commit {commit}. Reload the application to apply.',
                                 '配置已保存，提交 {commit}。重新加载应用后生效。').format(commit=result.commit_id))
