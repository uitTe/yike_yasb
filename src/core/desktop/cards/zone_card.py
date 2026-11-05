"""盒子的标题操作、边缘尺寸调整及 Windows 原生文件内容区域。"""

import ctypes as ct
from collections.abc import Mapping
from ctypes.wintypes import MSG

import win32gui
from PyQt6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QActionGroup, QFont, QFontMetrics, QPainterPath, QRegion
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QMessageBox,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.desktop.cards.backdrop import BoxBackdrop
from core.desktop.layout.boxes import BoxLayoutEditor
from core.desktop.layout.engine import drag_rectangle
from core.desktop.models import BoxCategory, BoxViewMode
from core.desktop.shell.appearance import colorref
from core.desktop.shell.view import DesktopShellView
from core.desktop.style import BOX_BACKGROUND, BOX_CORNER_RADIUS


class ZoneCard(QFrame):
    create_requested = pyqtSignal()
    dissolve_requested = pyqtSignal(str)
    failed = pyqtSignal(object)
    geometry_changed = pyqtSignal(object)
    layout_committed = pyqtSignal(object)
    edge_width = 6
    corner_radius = BOX_CORNER_RADIUS

    def __init__(self, category: BoxCategory, editor: BoxLayoutEditor, hosts: Mapping[str, QWidget], items):
        box = editor.state.box(category)
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.category, self.editor = category, editor
        self._drag_origin = None
        self._previewing = False
        self._drag_edges = Qt.Edge(0)
        self.band = hosts[box.screen].band
        self.backdrop = None
        self._native = 0
        self.setFont(hosts[box.screen].font())
        self.setStyleSheet(hosts[box.screen].styleSheet())
        self.setWindowTitle(f"YASB 桌面盒子 · {box.category}")
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        if (editor.minimum_size.width() < self.minimum_box_size(self.font()).width()
                or editor.minimum_size.height() < self.minimum_box_size(self.font()).height()):
            raise ValueError("布局的最小尺寸必须能够容纳盒子标题和一个文件项目。")
        self.setMinimumSize(editor.minimum_size)
        self.setProperty("class", "card zone-card")
        self.setProperty("cssEngineDisableShadow", True)
        self.setMouseTracking(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)
        self.header = QFrame(self)
        self.header.setFixedHeight(max(24, QFontMetrics(self.font()).height()))
        self.header.setCursor(Qt.CursorShape.SizeAllCursor)
        header = QHBoxLayout(self.header)
        header.setContentsMargins(0, 0, 0, 0)
        self.title = QLabel(box.name, self.header)
        self.title.setProperty("class", "zone-title")
        self.title.setToolTip(box.name)
        policy = self.title.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        self.title.setSizePolicy(policy)
        header.addWidget(self.title)
        for widget in (self.header, self.title):
            widget.setMouseTracking(True)
            widget.installEventFilter(self)
        layout.addWidget(self.header)
        self.view = DesktopShellView(box.category, items, self, view_mode=box.view_mode)
        self.view.setProperty("cssEngineDisableShadow", True)
        self.view.setMinimumSize(112, 96)
        self.view.failed.connect(self.failed.emit)
        layout.addWidget(self.view, 1)
        self.setFocusProxy(self.view)
        required = self.minimumSizeHint()
        if required.width() > editor.minimum_size.width() or required.height() > editor.minimum_size.height():
            raise ValueError("当前样式所需的盒子最小尺寸超出了布局约定。")
        self._native = int(self.winId())
        self._apply_background()
        self.band.join(self._native)
        self.backdrop = BoxBackdrop(self, self.band)
        self.view.input_proxy_hwnd = int(self.backdrop.winId())
        self._apply_geometry()

    def _apply_background(self):
        style = win32gui.GetWindowLong(self._native, -20)
        win32gui.SetWindowLong(self._native, -20, style | 0x80000)
        win32gui.SetLayeredWindowAttributes(self._native, colorref(BOX_BACKGROUND), 0, 1)

    @staticmethod
    def minimum_box_size(font: QFont | None = None) -> QSize:
        header_height = max(24, QFontMetrics(font if font is not None else QApplication.font()).height())
        return QSize(160, header_height + 96 + 16 + 6 + 2)

    @property
    def box(self):
        return self.editor.state.box(self.category)

    def _apply_geometry(self):
        box = self.box
        rectangle = QRect(box.x, box.y, box.width, box.height)
        if self.geometry() != rectangle:
            self.setGeometry(rectangle)
        self.geometry_changed.emit(self)

    def _edges_at(self, point: QPoint):
        edges = Qt.Edge(0)
        if not self.rect().contains(point):
            return edges
        if point.x() < self.edge_width:
            edges |= Qt.Edge.LeftEdge
        elif point.x() >= self.width() - self.edge_width:
            edges |= Qt.Edge.RightEdge
        if point.y() < self.edge_width:
            edges |= Qt.Edge.TopEdge
        elif point.y() >= self.height() - self.edge_width:
            edges |= Qt.Edge.BottomEdge
        return edges

    def _update_cursor(self, point: QPoint):
        edges = self._edges_at(point)
        horizontal = edges & (Qt.Edge.LeftEdge | Qt.Edge.RightEdge)
        vertical = edges & (Qt.Edge.TopEdge | Qt.Edge.BottomEdge)
        if horizontal and vertical:
            diagonal = edges in (Qt.Edge.LeftEdge | Qt.Edge.TopEdge, Qt.Edge.RightEdge | Qt.Edge.BottomEdge)
            self.setCursor(Qt.CursorShape.SizeFDiagCursor if diagonal else Qt.CursorShape.SizeBDiagCursor)
        elif horizontal:
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif vertical:
            self.setCursor(Qt.CursorShape.SizeVerCursor)
        else:
            self.unsetCursor()

    def _capture_mouse(self):
        self.grabMouse()
        if QWidget.mouseGrabber() is not self:
            raise RuntimeError("盒子无法捕获鼠标，拖动操作不能继续。")

    def _update_drag(self, position: QPoint):
        origin, box = self._drag_origin
        delta = position - origin
        if not self._previewing:
            if delta.isNull() or not self._drag_edges and delta.manhattanLength() < QApplication.startDragDistance():
                return
            self._previewing = True
        rectangle = drag_rectangle(QRect(box.x, box.y, box.width, box.height), delta, self._drag_edges)
        if rectangle.width() < self.minimumWidth():
            if self._drag_edges & Qt.Edge.LeftEdge:
                rectangle.setLeft(rectangle.right() - self.minimumWidth() + 1)
            else:
                rectangle.setWidth(self.minimumWidth())
        if rectangle.height() < self.minimumHeight():
            if self._drag_edges & Qt.Edge.TopEdge:
                rectangle.setTop(rectangle.bottom() - self.minimumHeight() + 1)
            else:
                rectangle.setHeight(self.minimumHeight())
        self.setGeometry(rectangle)

    def finish_interaction(self):
        if self._drag_origin is None:
            return
        origin, self._drag_origin = self._drag_origin, None
        resizing = bool(self._drag_edges)
        self._drag_edges = Qt.Edge(0)
        if QWidget.mouseGrabber() is self:
            self.releaseMouse()
        self.unsetCursor()
        if not self._previewing:
            return
        self._previewing = False
        rectangle = QRect(self.geometry())
        self.editor.update_geometry(self.category, rectangle, resize=resizing)
        self._apply_geometry()
        if self.box != origin[1]:
            self.editor.commit()
            self.layout_committed.emit(self)

    def _mouse_event(self, event):
        point = self.mapFromGlobal(event.globalPosition().toPoint())
        if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            edges = self._edges_at(point)
            if not edges and not self.header.geometry().contains(point):
                return False
            self._drag_edges = edges
            self._drag_origin = event.globalPosition().toPoint(), self.box
            self._update_cursor(point)
            if not edges:
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            self._capture_mouse()
            return True
        if event.type() == QEvent.Type.MouseMove:
            if self._drag_origin is not None:
                self._update_drag(event.globalPosition().toPoint())
                return True
            self._update_cursor(point)
        if (event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton
                and self._drag_origin is not None):
            self._update_drag(event.globalPosition().toPoint())
            self.finish_interaction()
            return True
        return False

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease):
            if self._mouse_event(event):
                return True
        elif event.type() == QEvent.Type.ContextMenu:
            self.finish_interaction()
            menu = QMenu(self)
            views = menu.addMenu("视图")
            modes = QActionGroup(views)
            view_actions = {}
            for mode, label in ((BoxViewMode.LIST, "列表视图"), (BoxViewMode.TILES, "平铺视图")):
                action = views.addAction(label)
                action.setCheckable(True)
                action.setChecked(self.box.view_mode == mode)
                modes.addAction(action)
                view_actions[action] = mode
            menu.addSeparator()
            create = menu.addAction("新建盒子")
            rename = menu.addAction("重命名盒子")
            dissolve = menu.addAction("解散盒子")
            selected = menu.exec(event.globalPos())
            if selected is create:
                self.create_requested.emit()
            elif selected is rename:
                self._rename()
            elif selected is dissolve:
                self.dissolve_requested.emit(self.category)
            elif selected in view_actions:
                self._set_view_mode(view_actions[selected])
            return True
        return super().eventFilter(watched, event)

    def _set_view_mode(self, mode):
        self.view.set_view_mode(mode)
        self.editor.set_view_mode(self.category, mode)
        self.layout_committed.emit(self)

    def _rename(self):
        name, accepted = QInputDialog.getText(self, "重命名盒子", "盒子名称：", text=self.box.name)
        if accepted:
            if not name.strip():
                QMessageBox.warning(self, "重命名盒子", "盒子名称不能为空。")
                return
            self.editor.rename(self.category, name)
            self.title.setText(self.box.name)
            self.title.setToolTip(self.box.name)
            self.layout_committed.emit(self)

    def mousePressEvent(self, event):
        if self._mouse_event(event):
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._mouse_event(event):
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._mouse_event(event):
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event):
        if self._drag_origin is None:
            self.unsetCursor()
        super().leaveEvent(event)

    def hideEvent(self, event):
        self.finish_interaction()
        if self.backdrop is not None:
            self.backdrop.hide()
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        if self.backdrop is not None:
            self.backdrop.sync()

    def moveEvent(self, event):
        super().moveEvent(event)
        if self.backdrop is not None:
            self.backdrop.sync()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        outline = QPainterPath()
        outline.addRoundedRect(QRectF(self.rect()).adjusted(2, 2, -2, -2),
                               self.corner_radius - 2, self.corner_radius - 2)
        self.setMask(QRegion(outline.toFillPolygon().toPolygon()))
        if self.backdrop is not None:
            self.backdrop.sync()

    def refresh(self, items):
        self.view.refresh(items)

    def release(self):
        self.finish_interaction()
        self.band.leave(self._native)
        self._native = 0
        self.view.dispose()
        if self.backdrop is not None:
            self.backdrop.release()
            self.backdrop = None

    def closeEvent(self, event):
        event.ignore()

    def event(self, event):
        if event.type() == QEvent.Type.UngrabMouse:
            self.finish_interaction()
        elif event.type() == QEvent.Type.WinIdChange and getattr(self, "_native", 0):
            previous, self._native = self._native, int(self.winId())
            self._apply_background()
            self.band.replace(previous, self._native)
        elif event.type() == QEvent.Type.DeferredDelete and hasattr(self, "view"):
            self.release()
        return super().event(event)

    def nativeEvent(self, event_type, message):
        if getattr(self, "_native", 0):
            self.band.preserve_position(ct.cast(int(message), ct.POINTER(MSG)).contents)
        return False, 0
