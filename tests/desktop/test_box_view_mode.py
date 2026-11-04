"""盒子视图的历史布局兼容、保存和几何编辑保持。"""

import pytest
from pydantic import ValidationError
from PyQt6.QtCore import QRect, QSize

from core.desktop.layout.boxes import BoxLayoutEditor, BoxLayoutStore
from core.desktop.layout.engine import arrange_boxes
from core.desktop.layout.state import BoxLayoutState
from core.desktop.models import BoxCategory, BoxLayout, BoxViewMode


def test_box_view_mode_survives_save_move_resize_rename_and_arrange(tmp_path):
    areas, minimum = {"primary": QRect(0, 0, 1600, 1000)}, QSize(160, 144)
    box = BoxLayout(category="docs", name="文档", screen="primary", x=20, y=20, width=320, height=240)
    assert box.view_mode == BoxViewMode.LIST
    assert BoxLayout.model_validate_json(box.model_dump_json(exclude={"view_mode"})).view_mode == BoxViewMode.LIST
    other = box.model_copy(update={"category": "apps", "x": 700})
    store = BoxLayoutStore(tmp_path)
    editor = BoxLayoutEditor(BoxLayoutState(boxes=(box, other)), store, areas, minimum)
    editor.set_view_mode(box.category, BoxViewMode.TILES)
    assert store.read(areas, minimum).state == editor.state
    assert editor.state.box("apps") == other
    with pytest.raises(ValidationError):
        editor.set_view_mode(box.category, "invalid")
    assert store.read(areas, minimum).state == editor.state
    assert editor.update_geometry(box.category, QRect(40, 40, 320, 240), resize=False)
    assert editor.update_geometry(box.category, QRect(40, 40, 400, 280), resize=True)
    editor.rename(box.category, "资料")
    editor.commit()
    for preserve in (False, True):
        arranged = arrange_boxes((BoxCategory.APPS, BoxCategory.DOCUMENTS), editor.state, areas, minimum,
                                 preserve_positions=preserve)
        assert arranged.box(box.category).view_mode == BoxViewMode.TILES
        assert arranged.box("apps").view_mode == BoxViewMode.LIST
    assert store.read(areas, minimum).state.box(box.category).view_mode == BoxViewMode.TILES
    editor.set_view_mode(box.category, BoxViewMode.LIST)
    assert store.read(areas, minimum).state.box(box.category).view_mode == BoxViewMode.LIST
