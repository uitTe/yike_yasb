"""桌面整理的单项配置读取、转换与保存。"""

from pathlib import Path

from yaml import safe_dump, safe_load

from core.ui.document_version_store import assert_d_drive, write_flushed
from core.validation.desktop import DesktopConfig


def read_organizer_config(directory: Path) -> DesktopConfig:
    directory = directory.absolute()
    assert_d_drive(directory)
    try:
        content = (directory / "desktop.yaml").read_bytes()
    except FileNotFoundError:
        return DesktopConfig()
    return DesktopConfig.model_validate(safe_load(content))


def save_organizer_config(directory: Path, config: DesktopConfig) -> None:
    directory = directory.absolute()
    assert_d_drive(directory)
    content = safe_dump(config.model_dump(mode="json"), allow_unicode=True, sort_keys=False).encode("utf-8")
    directory.mkdir(parents=True, exist_ok=True)
    write_flushed(directory / "desktop.yaml", content, atomic=True)


def convert_organizer_config(directory: Path) -> DesktopConfig:
    directory = directory.absolute()
    assert_d_drive(directory)
    values = safe_load((directory / "desktop.yaml").read_bytes())
    if not isinstance(values, dict):
        raise ValueError("桌面配置必须包含 YAML 对象。")
    config = DesktopConfig.model_validate({"enabled": values.get("enabled", False)})
    if set(values) - {"enabled"}:
        save_organizer_config(directory, config)
    return config
