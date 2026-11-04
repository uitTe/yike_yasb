"""盒子布局数据及屏幕边界校验。"""

from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from PyQt6.QtCore import QRect, QSize

from core.desktop.models import BoxLayout


class BoxLayoutState(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1] = 1
    boxes: tuple[BoxLayout, ...] = ()
    memberships: dict[str, str] = Field(default_factory=dict)
    dismissed: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_categories(self):
        categories = [box.category for box in self.boxes]
        if len(categories) != len(set(categories)):
            raise ValueError("同一分类只能保存一个盒子。")
        if set(self.memberships.values()) - {"", *categories}:
            raise ValueError("项目显示归属引用了不存在的盒子。")
        return self

    def box(self, category: str) -> BoxLayout:
        return next(box for box in self.boxes if box.category == category)

    def replacing(self, replacement: BoxLayout):
        self.box(replacement.category)
        return self.model_copy(update={"boxes": tuple(
            replacement if box.category == replacement.category else box for box in self.boxes
        )})

    def arrangement_required(self, work_areas: Mapping[str, QRect], minimum_size: QSize) -> bool:
        if minimum_size.width() <= 0 or minimum_size.height() <= 0:
            raise ValueError("盒子的最小尺寸必须大于零。")
        rectangles = {}
        for box in self.boxes:
            area = work_areas.get(box.screen)
            rectangle = QRect(box.x, box.y, box.width, box.height)
            if area is None:
                return True
            if not area.isValid():
                raise ValueError("显示器可用区域无效。")
            if (box.width < minimum_size.width() or box.height < minimum_size.height()
                    or not area.contains(rectangle)):
                return True
            previous = rectangles.setdefault(box.screen, [])
            if any(rectangle.intersects(other) for other in previous):
                return True
            previous.append(rectangle)
        return False
