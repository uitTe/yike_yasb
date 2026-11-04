"""盒子边缘拖动、最后有效布局和实际布局保存。"""

import pytest
from pydantic import ValidationError
from PyQt6.QtCore import QPoint, QRect, QSize, Qt

from core.desktop.layout.boxes import BoxLayoutEditor, BoxLayoutStore
from core.desktop.layout.engine import drag_rectangle
from core.desktop.layout.state import BoxLayoutState
from core.desktop.models import BoxCategory, BoxLayout


def test_drag_keeps_opposite_edges_fixed():
    left, right, top, bottom = Qt.Edge.LeftEdge, Qt.Edge.RightEdge, Qt.Edge.TopEdge, Qt.Edge.BottomEdge
    expected = {
        Qt.Edge(0): (30, 40, 240, 180),
        left: (30, 50, 260, 180),
        right: (50, 50, 220, 180),
        top: (50, 40, 240, 190),
        bottom: (50, 50, 240, 170),
        left | top: (30, 40, 260, 190),
        right | top: (50, 40, 220, 190),
        left | bottom: (30, 50, 260, 170),
        right | bottom: (50, 50, 220, 170),
    }
    origin = QRect(50, 50, 240, 180)
    for edges, rectangle in expected.items():
        assert drag_rectangle(origin, QPoint(-20, -10), edges).getRect() == rectangle
    assert origin == QRect(50, 50, 240, 180)


def test_invalid_candidates_keep_last_valid_layout_and_save_only_boxes(tmp_path):
    store = BoxLayoutStore(tmp_path)
    areas = {"first": QRect(0, 0, 1000, 800), "second": QRect(-1000, 0, 1000, 800)}
    size = QSize(160, 142)
    first = BoxLayout(category=BoxCategory.APPS, name="程序", screen="first", x=20, y=20, width=240, height=180)
    second = BoxLayout(category=BoxCategory.DOCUMENTS, name="文档", screen="first",
                       x=400, y=20, width=240, height=180)
    editor = BoxLayoutEditor(BoxLayoutState(boxes=(first, second)), store, areas, size)
    assert editor.update_geometry(first.category, QRect(100, 100, 240, 180), resize=False)
    accepted = editor.state
    for rectangle in (QRect(400, 20, 240, 180), QRect(-20, 20, 240, 180),
                      QRect(10, 10, 159, 180), QRect(10, 10, 240, 141), QRect(10, 10, -10, 180)):
        assert not editor.update_geometry(first.category, rectangle, resize=False)
        assert editor.state == accepted
    assert not store.path.exists()
    editor.commit()
    assert store.read(areas, size).state == accepted
    assert not editor.update_geometry(first.category, QRect(-700, 100, 240, 180), resize=True)
    assert editor.update_geometry(first.category, QRect(-700, 100, 240, 180), resize=False)
    assert editor.state.box(first.category).screen == "second"
    assert editor.state.box(second.category) == second
    editor.rename(first.category, "  常用程序  ")
    saved = store.read(areas, size)
    assert not saved.arrangement_required
    assert saved.state == editor.state
    assert saved.state.box(first.category).name == "常用程序"
    assert saved.state.box(first.category).category == first.category
    assert saved.state.box(first.category).x == -700
    before = store.path.read_bytes()
    with pytest.raises(ValidationError):
        editor.rename(first.category, "  ")
    assert store.path.read_bytes() == before
    assert editor.state == saved.state
    assert all(path.name == "boxes.json" or path.name.startswith("boxes.json.replaced.")
               for path in tmp_path.iterdir())
