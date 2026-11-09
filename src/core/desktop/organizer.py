"""读取当前分类，提交完整盒子布局并通知界面刷新。"""

from collections.abc import Mapping
from uuid import uuid4

from PyQt6.QtCore import QObject, QRect, QSize, pyqtSignal

from core.desktop.layout.boxes import BoxLayoutEditor, BoxLayoutStore
from core.desktop.layout.engine import BoxSpaceError, arrange_boxes
from core.desktop.layout.state import BoxLayoutState
from core.desktop.models import BoxCategory, BoxLayout, DesktopSnapshot
from core.desktop.tidy.index import DesktopIndex
from core.desktop.tidy.rules import category_for


class DesktopOrganizer(QObject):
    about_to_change = pyqtSignal()
    updated = pyqtSignal(object)
    space_insufficient = pyqtSignal(str)

    def __init__(self, index: DesktopIndex, saved: BoxLayoutState, store: BoxLayoutStore,
                 work_areas: Mapping[str, QRect], minimum_size: QSize, parent=None):
        super().__init__(parent)
        self.index, self.store = index, store
        self.work_areas, self.minimum_size = work_areas, QSize(minimum_size)
        self.editor: BoxLayoutEditor | None = None
        self.snapshot: DesktopSnapshot | None = None
        self._saved = saved
        self._seen_version = 0
        self._arrange_request: int | None = None
        self._stopped = False
        self.index.changed.connect(self._apply_snapshot)

    def arrange(self) -> None:
        self._arrange_request = self.index.request_scan()

    def _apply_snapshot(self, snapshot: DesktopSnapshot) -> None:
        if self._stopped or snapshot.version <= self._seen_version:
            return
        self._seen_version = snapshot.version
        # 等待点击之后开始读取的快照，避免消费已经排队的旧结果。
        requested = self._arrange_request is not None and snapshot.request_id >= self._arrange_request
        if requested:
            self._arrange_request = None
        previous = self.editor.state if self.editor is not None else self._saved
        names = {item.parsing_name.casefold() for item in snapshot.items}
        previous = previous.model_copy(update={"memberships": {
            name: target for name, target in previous.memberships.items() if name in names}})
        if requested:
            previous = previous.model_copy(update={"memberships": {}, "dismissed": ()})
        preserve = not requested and not previous.arrangement_required(self.work_areas, self.minimum_size)
        assigned = {self.destination(item, previous) for item in snapshot.items} - {""}
        categories = (*tuple(category for category in BoxCategory if category in assigned),
                      *tuple(box.category for box in previous.boxes if box.category not in BoxCategory))
        try:
            candidate = arrange_boxes(categories, previous, self.work_areas, self.minimum_size,
                                      preserve_positions=preserve)
        except BoxSpaceError as error:
            self.space_insufficient.emit(str(error))
            return
        if requested or candidate != previous:
            self.about_to_change.emit()
            self.store.save(candidate, self.work_areas, self.minimum_size)
        if self.editor is None:
            self.editor = BoxLayoutEditor(candidate, self.store, self.work_areas, self.minimum_size)
        else:
            self.editor.state = candidate
        self.snapshot = snapshot
        self.updated.emit(snapshot)

    @staticmethod
    def destination(item, state):
        name = item.parsing_name.casefold()
        target = state.memberships.get(name, str(category_for(item)))
        return "" if target in state.dismissed else target

    def items_for(self, category):
        return tuple(item for item in self.snapshot.items
                     if self.destination(item, self.editor.state) == category)

    def _commit(self, state):
        self.about_to_change.emit()
        self.store.save(state, self.work_areas, self.minimum_size)
        self.editor.state = state
        self.updated.emit(self.snapshot)

    def create_box(self, name):
        state = self.editor.state
        size = QSize(320, 240).expandedTo(self.minimum_size)
        for screen, area in self.work_areas.items():
            others = [box for box in state.boxes if box.screen == screen]
            xs = sorted({area.x(), *(box.x + box.width + 12 for box in others)})
            ys = sorted({area.y(), *(box.y + box.height + 12 for box in others)})
            for y in ys:
                for x in xs:
                    box = BoxLayout(category=f"custom:{uuid4().hex}", name=name, screen=screen,
                                    x=x, y=y, width=size.width(), height=size.height())
                    candidate = state.model_copy(update={"boxes": (*state.boxes, box)})
                    if not candidate.arrangement_required(self.work_areas, self.minimum_size):
                        self._commit(candidate)
                        return box
        raise BoxSpaceError("屏幕没有可用于新建盒子的空闲位置。")

    def dissolve_box(self, category):
        state = self.editor.state
        state.box(category)
        memberships = dict(state.memberships)
        memberships.update({item.parsing_name.casefold(): "" for item in self.items_for(category)})
        candidate = BoxLayoutState(boxes=tuple(box for box in state.boxes if box.category != category),
                                   memberships={name: target for name, target in memberships.items() if target != category},
                                   dismissed=tuple(dict.fromkeys((*state.dismissed, category))))
        self._commit(candidate)

    def assign_items(self, category, names):
        state = self.editor.state
        if category:
            state.box(category)
        known = {item.parsing_name.casefold() for item in self.snapshot.items}
        names = tuple(name.casefold() for name in names)
        if not names or not set(names).issubset(known):
            raise ValueError("只能修改当前桌面项目的显示归属。")
        self._commit(state.model_copy(update={"memberships": state.memberships | dict.fromkeys(names, category)}))

    def stop(self):
        if self._stopped:
            return
        self._stopped = True
        self.index.changed.disconnect(self._apply_snapshot)
