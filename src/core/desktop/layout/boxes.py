"""盒子布局的独立读取与原子保存。"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QRect, QSize

from core.desktop.layout.state import BoxLayoutState
from core.desktop.models import BoxCategory, BoxLayout, BoxViewMode
from core.ui.document_version_store import assert_d_drive, write_flushed
from settings import DEFAULT_DESKTOP_DATA_DIRECTORY


@dataclass(frozen=True)
class BoxLayoutRead:
    state: BoxLayoutState
    arrangement_required: bool


class BoxLayoutStore:
    def __init__(self, root: Path | None = None):
        self.root = Path(root if root is not None else DEFAULT_DESKTOP_DATA_DIRECTORY).absolute()
        assert_d_drive(self.root)
        self.path = self.root / "boxes.json"

    def read(self, work_areas: Mapping[str, QRect], minimum_size: QSize) -> BoxLayoutRead:
        try:
            content = self.path.read_bytes()
        except FileNotFoundError:
            return BoxLayoutRead(BoxLayoutState(), True)
        state = BoxLayoutState.model_validate_json(content)
        return BoxLayoutRead(state, state.arrangement_required(work_areas, minimum_size))

    def save(self, state: BoxLayoutState, work_areas: Mapping[str, QRect], minimum_size: QSize) -> None:
        if state.arrangement_required(work_areas, minimum_size):
            raise ValueError("盒子布局需要重新排列，当前布局不能保存。")
        self.root.mkdir(parents=True, exist_ok=True)
        write_flushed(self.path, state.model_dump_json(indent=2).encode("utf-8"), atomic=True)


class BoxLayoutEditor:
    """移动、尺寸调整和名称修改共同使用当前完整布局。"""

    def __init__(self, state: BoxLayoutState, store: BoxLayoutStore,
                 work_areas: Mapping[str, QRect], minimum_size: QSize):
        if state.arrangement_required(work_areas, minimum_size):
            raise ValueError("盒子布局需要完成排列后才能编辑。")
        self.state, self.store = state, store
        self.work_areas, self.minimum_size = work_areas, QSize(minimum_size)

    def update_geometry(self, category: BoxCategory, rectangle: QRect, *, resize: bool) -> bool:
        if not rectangle.isValid():
            return False
        current = self.state.box(category)
        # 移动可以切换屏幕，调整尺寸固定当前屏幕及对侧位置。
        screens = (current.screen,) if resize else (current.screen, *(
            screen for screen in self.work_areas if screen != current.screen
        ))
        for screen in screens:
            replacement = BoxLayout(category=category, name=current.name, screen=screen,
                                    x=rectangle.x(), y=rectangle.y(),
                                    width=rectangle.width(), height=rectangle.height(), view_mode=current.view_mode)
            candidate = self.state.replacing(replacement)
            if not candidate.arrangement_required(self.work_areas, self.minimum_size):
                self.state = candidate
                return True
        return False

    def rename(self, category: BoxCategory, name: str) -> None:
        current = self.state.box(category)
        replacement = BoxLayout(**(current.model_dump() | {"name": name}))
        if replacement == current:
            return
        candidate = self.state.replacing(replacement)
        self.store.save(candidate, self.work_areas, self.minimum_size)
        self.state = candidate

    def commit(self) -> None:
        self.store.save(self.state, self.work_areas, self.minimum_size)

    def set_view_mode(self, category: str, mode: BoxViewMode) -> None:
        current = self.state.box(category)
        replacement = BoxLayout(**(current.model_dump() | {"view_mode": mode}))
        if replacement == current:
            return
        candidate = self.state.replacing(replacement)
        self.store.save(candidate, self.work_areas, self.minimum_size)
        self.state = candidate
