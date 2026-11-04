"""桌面整理的独立配置与联合校验。"""

from typing import TYPE_CHECKING

from pydantic import Field

from core.validation.widgets.base_model import CustomBaseModel

if TYPE_CHECKING:
    from core.validation.config import YasbConfig


class DesktopConfig(CustomBaseModel):
    enabled: bool = Field(default=False, strict=True)


def validate_runtime(config: YasbConfig, desktop: DesktopConfig) -> None:
    if not any(bar.enabled for bar in config.bars.values()) and not desktop.enabled:
        raise ValueError("需要至少启用一个状态栏或桌面整理。")
