"""盒子候选排列及拖动矩形。"""

from collections.abc import Mapping

from PyQt6.QtCore import QPoint, QRect, QSize, Qt

from core.desktop.layout.state import BoxLayoutState
from core.desktop.models import BOX_CATEGORY_NAMES, BoxCategory, BoxLayout, BoxViewMode

BOX_GAP = 12

class BoxSpaceError(ValueError):
    """当前可用区域无法容纳要求的完整盒子布局。"""


def arrange_boxes(categories: tuple[BoxCategory, ...], previous: BoxLayoutState,
                  work_areas: Mapping[str, QRect], minimum_size: QSize,
                  *, preserve_positions: bool = False) -> BoxLayoutState:
    selected = tuple(str(category) for category in categories)
    if len(selected) != len(set(selected)):
        raise ValueError("排列分类不能重复。")
    if not minimum_size.isValid() or minimum_size.isEmpty():
        raise ValueError("盒子的最小尺寸必须大于零。")
    if any(not area.isValid() for area in work_areas.values()):
        raise ValueError("显示器可用区域无效。")
    if selected and not work_areas:
        raise BoxSpaceError("没有可用于显示盒子的屏幕。")
    order = (*tuple(category for category in BoxCategory if category in selected),
             *tuple(category for category in selected if category not in BoxCategory))
    saved = {box.category: box for box in previous.boxes}
    default = QSize(320, 240).expandedTo(minimum_size)
    placed = [saved[category] for category in order if category in saved] if preserve_positions else []
    if BoxLayoutState(boxes=tuple(placed)).arrangement_required(work_areas, minimum_size):
        raise BoxSpaceError("当前盒子布局需要重新排列。")
    cursors = {screen: (area.x(), area.y(), 0) for screen, area in work_areas.items()}
    for category in order:
        old = saved.get(category)
        if preserve_positions and old is not None:
            continue
        width, height = (old.width, old.height) if old is not None else (default.width(), default.height())
        name = old.name if old is not None else BOX_CATEGORY_NAMES[category]
        if width < minimum_size.width() or height < minimum_size.height():
            raise BoxSpaceError(f"盒子“{name}”的保存尺寸小于当前界面要求的最小尺寸。")
        found = False
        for screen, area in work_areas.items():
            if preserve_positions:
                others = [box for box in placed if box.screen == screen]
                xs = sorted({area.x(), *(box.x + box.width + BOX_GAP for box in others)})
                ys = sorted({area.y(), *(box.y + box.height + BOX_GAP for box in others)})
                positions = ((x, y) for y in ys for x in xs)
            else:
                x, y, row_height = cursors[screen]
                if x + width > area.x() + area.width():
                    x, y, row_height = area.x(), y + row_height + BOX_GAP, 0
                positions = ((x, y),)
            for x, y in positions:
                box = BoxLayout(category=category, name=name, screen=screen, x=x, y=y, width=width, height=height,
                                view_mode=old.view_mode if old is not None else BoxViewMode.LIST)
                if preserve_positions and any(
                    QRect(x, y, width, height).adjusted(-BOX_GAP, -BOX_GAP, BOX_GAP, BOX_GAP).intersects(
                        QRect(other.x, other.y, other.width, other.height)) for other in others
                ):
                    continue
                candidate = BoxLayoutState(boxes=(*placed, box))
                if candidate.arrangement_required(work_areas, minimum_size):
                    continue
                placed.append(box)
                if not preserve_positions:
                    cursors[screen] = x + width + BOX_GAP, y, max(row_height, height)
                found = True
                break
            if found:
                break
        if not found:
            raise BoxSpaceError(f"屏幕可用空间不足，无法容纳全部盒子（{name}：{width} × {height}）。")
    result = previous.model_copy(update={"boxes": tuple(
        next(box for box in placed if box.category == category) for category in order)})
    if result.arrangement_required(work_areas, minimum_size):
        raise RuntimeError("排列结果未通过盒子布局检查。")
    return result


def drag_rectangle(origin: QRect, delta: QPoint, edges: Qt.Edge) -> QRect:
    rectangle = QRect(origin)
    if not edges:
        rectangle.translate(delta)
    else:
        if edges & Qt.Edge.LeftEdge:
            rectangle.setLeft(rectangle.left() + delta.x())
        if edges & Qt.Edge.RightEdge:
            rectangle.setRight(rectangle.right() + delta.x())
        if edges & Qt.Edge.TopEdge:
            rectangle.setTop(rectangle.top() + delta.y())
        if edges & Qt.Edge.BottomEdge:
            rectangle.setBottom(rectangle.bottom() + delta.y())
    return rectangle
