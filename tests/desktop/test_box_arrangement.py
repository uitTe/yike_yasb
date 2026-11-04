"""盒子固定顺序、分类刷新及完整布局的空间检查。"""

import pytest
from PyQt6.QtCore import QRect, QSize

from core.desktop.layout.engine import BoxSpaceError, arrange_boxes
from core.desktop.layout.state import BoxLayoutState
from core.desktop.models import BOX_CATEGORY_NAMES, BoxCategory, BoxLayout


def test_arrange_preserves_names_and_sizes_and_uses_rows_on_both_screens():
    dimensions = ((240, 160), (300, 180), (200, 160), (220, 180), (260, 170))
    previous = BoxLayoutState(boxes=tuple(
        BoxLayout(category=category, name=f"自定义{category.value}", screen="disconnected",
                  x=50, y=50, width=width, height=height)
        for category, (width, height) in zip(BoxCategory, dimensions, strict=True)
    ))
    areas = {"primary": QRect(100, 60, 552, 400), "left": QRect(-900, 0, 552, 400)}
    result = arrange_boxes(tuple(reversed(tuple(BoxCategory))), previous, areas, QSize(160, 144))
    assert tuple(box.category for box in result.boxes) == tuple(BoxCategory)
    assert [(box.screen, box.x, box.y) for box in result.boxes] == [
        ("primary", 100, 60), ("primary", 352, 60), ("primary", 100, 252),
        ("primary", 312, 252), ("left", -900, 0),
    ]
    assert [(box.name, box.width, box.height) for box in result.boxes] == [
        (box.name, box.width, box.height) for box in previous.boxes
    ]
    assert not result.arrangement_required(areas, QSize(160, 144))
    assert all(box.screen == "disconnected" for box in previous.boxes)


def test_refresh_adds_and_removes_categories_without_moving_existing_boxes():
    areas = {"primary": QRect(0, 0, 1200, 800)}
    minimum = QSize(160, 144)
    previous = BoxLayoutState(boxes=(
        BoxLayout(category=BoxCategory.APPS, name="常用程序", screen="primary",
                  x=400, y=300, width=240, height=180),
        BoxLayout(category=BoxCategory.DOCUMENTS, name="资料", screen="primary",
                  x=700, y=300, width=260, height=200),
    ))
    categories = (BoxCategory.OTHER, BoxCategory.DOCUMENTS, BoxCategory.APPS)
    added = arrange_boxes(categories, previous, areas, minimum, preserve_positions=True)
    assert added.boxes[:2] == previous.boxes
    assert added.box(BoxCategory.OTHER).name == BOX_CATEGORY_NAMES[BoxCategory.OTHER]
    assert (added.box(BoxCategory.OTHER).width, added.box(BoxCategory.OTHER).height) == (320, 240)
    assert not added.arrangement_required(areas, minimum)
    unchanged = arrange_boxes(categories, added, areas, minimum, preserve_positions=True)
    assert unchanged == added
    removed = arrange_boxes((BoxCategory.DOCUMENTS,), added, areas, minimum, preserve_positions=True)
    assert removed.boxes == (previous.box(BoxCategory.DOCUMENTS),)
    assert arrange_boxes((), removed, areas, minimum).boxes == ()


def test_insufficient_space_does_not_change_saved_layout(tmp_path):
    from core.desktop.layout.boxes import BoxLayoutStore

    areas = {"primary": QRect(0, 0, 500, 300)}
    minimum = QSize(160, 144)
    previous = BoxLayoutState(boxes=(
        BoxLayout(category=BoxCategory.APPS, name="程序", screen="primary", x=20, y=20, width=320, height=240),
    ))
    store = BoxLayoutStore(tmp_path)
    store.save(previous, areas, minimum)
    content = store.path.read_bytes()
    for preserve in (False, True):
        with pytest.raises(BoxSpaceError, match="空间不足"):
            arrange_boxes((BoxCategory.APPS, BoxCategory.DOCUMENTS), previous, areas, minimum,
                          preserve_positions=preserve)
        assert store.path.read_bytes() == content
        assert store.read(areas, minimum).state == previous
