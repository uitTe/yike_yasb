"""桌面启用设置通过真实配置事务保存，主配置保持原有字节。"""

from pathlib import Path

from PyQt6.QtWidgets import QCheckBox

from core.ui.config_document import ConfigDocument
from core.ui.views.desktop_page import DesktopSettingsPage
from core.validation.desktop import DesktopConfig


def test_only_enabled_is_editable_and_main_configuration_is_preserved(tmp_path, qapp):
    original = Path("src/defaults/config.yaml").read_bytes()
    (tmp_path / "config.yaml").write_bytes(original)
    (tmp_path / "desktop.yaml").write_text("enabled: false\n", encoding="utf-8")
    main = ConfigDocument(tmp_path / "config.yaml")
    desktop = ConfigDocument(tmp_path / "desktop.yaml")
    page = DesktopSettingsPage(desktop, main)
    assert page.findChildren(QCheckBox) == [page.enabled]
    assert not page.enabled.isChecked() and not page.pending
    page.enabled.setChecked(True)
    assert page.pending
    page.collect()
    main.save(companion=desktop)
    assert DesktopConfig.model_validate(desktop.data).enabled
    assert set(desktop.data) == {"enabled"}
    assert (tmp_path / "config.yaml").read_bytes() == original
    desktop.reload()
    assert desktop.data["enabled"] is True
    page.close()
