"""桌面盒子、分类快照和重载回执。"""

from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class BoxCategory(StrEnum):
    APPS = "apps"
    DOCUMENTS = "docs"
    MEDIA = "media"
    FOLDERS = "folders"
    OTHER = "other"


class BoxViewMode(StrEnum):
    LIST = "list"
    TILES = "tiles"


BOX_CATEGORY_NAMES = {
    BoxCategory.APPS: "程序与快捷方式",
    BoxCategory.DOCUMENTS: "文档",
    BoxCategory.MEDIA: "图片与媒体",
    BoxCategory.FOLDERS: "文件夹",
    BoxCategory.OTHER: "其他",
}


class BoxLayout(BaseModel):
    """位置使用对应显示器上的 Qt 全局逻辑坐标。"""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    category: str = Field(min_length=1)
    name: str = Field(min_length=1)
    screen: str = Field(min_length=1)
    x: int = Field(strict=True)
    y: int = Field(strict=True)
    width: int = Field(gt=0, strict=True)
    height: int = Field(gt=0, strict=True)
    view_mode: BoxViewMode = BoxViewMode.LIST


@dataclass(frozen=True)
class ShellDesktopItem:
    """保留 pywin32 返回的桌面 PIDL，内容保持在内存中。"""

    pidl: tuple[bytes, ...]
    name: str
    parsing_name: str
    attributes: int


@dataclass(frozen=True)
class DesktopSnapshot:
    version: int
    items: tuple[ShellDesktopItem, ...]
    groups: tuple[tuple[BoxCategory, tuple[ShellDesktopItem, ...]], ...]
    request_id: int = 0


@dataclass(frozen=True)
class MonitorEvidence:
    display_name: str
    path: str
    edid_mfr: str
    edid_product: int
    edid_serial: str | None
    model: str


@dataclass(frozen=True)
class ReloadReceipt:
    ticket_id: str
    status_endpoint: str
