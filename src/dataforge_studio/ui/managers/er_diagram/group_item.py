"""
ER Group Item — visual grouping frame around tables.

A translucent pastel-colored rectangle with a title, placed below tables so
relationship lines and table widgets remain fully visible. Dragging a group
moves the tables whose center is inside it at drag start (like a selection).
"""

from typing import Optional
from PySide6.QtWidgets import QGraphicsRectItem, QGraphicsItem
from PySide6.QtGui import QColor, QPen, QBrush, QPainter, QFont, QCursor
from PySide6.QtCore import Qt, QRectF, QPointF, Signal, QObject


class GroupSignals(QObject):
    """Signals for ERGroupItem (QGraphicsItem can't emit directly)."""
    geometry_changed = Signal(str, float, float, float, float)  # id, x, y, w, h


class ERGroupItem(QGraphicsRectItem):
    """Draggable, resizable pastel frame with title for grouping tables visually."""

    TITLE_HEIGHT = 22
    RESIZE_MARGIN = 10
    EDGE_MARGIN = 6  # grip strip outside the top and left edges
    MIN_WIDTH = 100
    MIN_HEIGHT = 60
    BORDER_RADIUS = 6

    # Pastel color presets (hex, alpha applied at paint time)
    PRESETS = [
        "#B3E5FC",  # pastel blue
        "#C8E6C9",  # pastel green
        "#FFF9C4",  # pastel yellow
        "#F8BBD0",  # pastel pink
        "#E1BEE7",  # pastel lavender
        "#FFCCBC",  # pastel peach
        "#D7CCC8",  # pastel taupe
        "#CFD8DC",  # pastel slate
    ]

    def __init__(self, group_id: str, name: str, x: float, y: float,
                 width: float, height: float, color: str = "#B3E5FC"):
        super().__init__(0, 0, width, height)
        self.group_id = group_id
        self.name = name
        self.color = color
        self.width = width
        self.height = height
        self.signals = GroupSignals()

        self.setPos(x, y)
        self.setZValue(-1)  # below tables (z=1) and lines (z=0)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setAcceptHoverEvents(True)

        self._resize_mode = None  # None, or the edges dragged: 'l', 'rb', 't'...
        self._resize_start_pos = None
        self._resize_start_size = None
        self._resize_start_origin = None
        self._drag_start_pos = None  # used to translate inner tables when moving
        self._captured_tables = []  # tables "inside" the group at drag start

    # ------------------------------------------------------------------
    def boundingRect(self):
        m, e = self.RESIZE_MARGIN, self.EDGE_MARGIN
        return QRectF(-e, -e, self.width + e + m, self.height + e + m)

    def shape(self):
        """Hit-test only the title bar and the resize strips. The body area stays
        paint-visible but transparent to clicks — FK lines/tables underneath can
        therefore be selected/dragged even when the group overlaps them."""
        from PySide6.QtGui import QPainterPath
        m, e = self.RESIZE_MARGIN, self.EDGE_MARGIN
        path = QPainterPath()
        path.setFillRule(Qt.FillRule.WindingFill)
        # Title bar (drag handle)
        path.addRect(QRectF(0, 0, self.width, self.TITLE_HEIGHT))
        # Right-edge resize strip (full height + corner overhang)
        path.addRect(QRectF(self.width - m, -e, m * 2, self.height + e + m))
        # Bottom-edge resize strip (full width + corner overhang)
        path.addRect(QRectF(-e, self.height - m, self.width + e + m, m * 2))
        # Left-edge and top-edge strips: mostly outside the frame, so the
        # title bar keeps moving the group
        path.addRect(QRectF(-e, -e, e + self.INNER_GRIP, self.height + e + m))
        path.addRect(QRectF(-e, -e, self.width + e + m, e + self.INNER_GRIP))
        return path

    def paint(self, painter: QPainter, option, widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        # Pastel fill with transparency
        fill = QColor(self.color)
        fill.setAlpha(90)
        painter.setBrush(QBrush(fill))
        border = QColor(self.color)
        border.setAlpha(220)
        painter.setPen(QPen(border, 1.5))
        rect = QRectF(0, 0, self.width, self.height)
        painter.drawRoundedRect(rect, self.BORDER_RADIUS, self.BORDER_RADIUS)

        # Title bar (slightly darker top strip)
        title_rect = QRectF(0, 0, self.width, self.TITLE_HEIGHT)
        title_fill = QColor(self.color)
        title_fill.setAlpha(160)
        painter.setBrush(QBrush(title_fill))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(title_rect, self.BORDER_RADIUS, self.BORDER_RADIUS)
        # Fill the lower half so title bar doesn't have the bottom radius
        bottom_half = QRectF(0, self.TITLE_HEIGHT / 2, self.width, self.TITLE_HEIGHT / 2)
        painter.drawRect(bottom_half)

        # Title text — dark color for readability on pastel
        painter.setPen(QColor(50, 50, 50))
        font = QFont("Segoe UI", 9)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(
            QRectF(8, 2, self.width - 16, self.TITLE_HEIGHT - 4),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            self.name
        )

        # Selection border
        if self.isSelected():
            painter.setPen(QPen(QColor(0, 120, 215), 2, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect, self.BORDER_RADIUS, self.BORDER_RADIUS)

    # ------------------------------------------------------------------
    INNER_GRIP = 3  # how far the top / left grips reach inside the frame

    def _resize_mode_at(self, pos: QPointF) -> Optional[str]:
        """Edges under `pos`: 'l', 'r', 't', 'b', a corner ('lt', 'rb'...), or None."""
        m, e, g = self.RESIZE_MARGIN, self.EDGE_MARGIN, self.INNER_GRIP
        x, y = pos.x(), pos.y()
        if not (-e <= x <= self.width + m and -e <= y <= self.height + m):
            return None
        horiz = 'l' if x < g else 'r' if x > self.width - m else ''
        vert = 't' if y < g else 'b' if y > self.height - m else ''
        return (horiz + vert) or None

    def hoverMoveEvent(self, event):
        shape = self._resize_cursor(self._resize_mode_at(event.pos()))
        if shape is not None:
            self.setCursor(QCursor(shape))
        elif event.pos().y() < self.TITLE_HEIGHT:
            self.setCursor(QCursor(Qt.CursorShape.OpenHandCursor))
        else:
            self.unsetCursor()
        super().hoverMoveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            mode = self._resize_mode_at(event.pos())
            if mode:
                self._resize_start_pos = event.scenePos()
                self.begin_resize(mode)
                event.accept()
                return
            # Capture tables inside the group for co-movement
            self._drag_start_pos = self.pos()
            self._captured_tables = self._tables_inside()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._resize_mode:
            dx = event.scenePos().x() - self._resize_start_pos.x()
            dy = event.scenePos().y() - self._resize_start_pos.y()
            self.resize_from(self._resize_mode, dx, dy)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def begin_resize(self, mode: str):
        """Start a resize on the edges in `mode`.

        The tables the group frames are anchored to its top-left corner:
        dragging the left or the top edge carries them along, and the room
        opens on the right or at the bottom. The right and bottom edges leave
        them where they are.
        """
        self._resize_mode = mode
        self._resize_start_size = (self.width, self.height)
        self._resize_start_origin = (self.pos().x(), self.pos().y())
        self._captured_tables = []  # not a move: itemChange() must not shift them
        self._resize_tables = ([(tbl, QPointF(pos)) for tbl, pos in self._tables_inside()]
                               if ('l' in mode or 't' in mode) else [])

    def resize_from(self, mode: str, dx: float, dy: float):
        """Apply a resize drag of (dx, dy) since the press, on the edges in `mode`."""
        w0, h0 = self._resize_start_size
        x0, y0 = self._resize_start_origin
        new_x, new_y, new_w, new_h = self._resized(
            mode, x0, y0, w0, h0, dx, dy, self.MIN_WIDTH, self.MIN_HEIGHT)
        self.prepareGeometryChange()
        self.width = new_w
        self.height = new_h
        self.setRect(0, 0, new_w, new_h)
        if (new_x, new_y) != (self.pos().x(), self.pos().y()):
            self.setPos(new_x, new_y)  # itemChange() emits geometry_changed
        else:
            self.signals.geometry_changed.emit(
                self.group_id, self.pos().x(), self.pos().y(), new_w, new_h)
        shift = QPointF(new_x - x0, new_y - y0)
        for tbl, start in getattr(self, '_resize_tables', ()):
            tbl.setPos(start + shift)

    @staticmethod
    def _resize_cursor(mode: Optional[str]):
        """Cursor shape for a resize mode ('l', 'rb', 't'...), None when not resizing."""
        if not mode:
            return None
        if mode in ('lt', 'rb'):
            return Qt.CursorShape.SizeFDiagCursor
        if mode in ('rt', 'lb'):
            return Qt.CursorShape.SizeBDiagCursor
        return (Qt.CursorShape.SizeHorCursor if mode in ('l', 'r')
                else Qt.CursorShape.SizeVerCursor)

    @staticmethod
    def _resized(mode: str, x0, y0, w0, h0, dx, dy, min_w, min_h):
        """New (x, y, w, h) after dragging the edges named in `mode` by
        (dx, dy). The opposite edges stay where they are: dragging the left or
        the top edge moves the origin, so the content — laid out from the top
        left — follows that edge and the room opens on the other side."""
        x, y, w, h = x0, y0, w0, h0
        if 'r' in mode:
            w = max(min_w, w0 + dx)
        elif 'l' in mode:
            w = max(min_w, w0 - dx)
            x = x0 + w0 - w
        if 'b' in mode:
            h = max(min_h, h0 + dy)
        elif 't' in mode:
            h = max(min_h, h0 - dy)
            y = y0 + h0 - h
        return x, y, w, h

    def mouseReleaseEvent(self, event):
        if self._resize_mode:
            self._resize_mode = None
            event.accept()
        else:
            super().mouseReleaseEvent(event)
        self._captured_tables = []

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            # Translate captured tables along with group
            if self._drag_start_pos is not None and self._captured_tables:
                delta = self.pos() - self._drag_start_pos
                self._drag_start_pos = self.pos()
                for (tbl, start_pos) in self._captured_tables:
                    tbl.setPos(tbl.pos() + delta)
            self.signals.geometry_changed.emit(
                self.group_id, self.pos().x(), self.pos().y(), self.width, self.height
            )
        return super().itemChange(change, value)

    def _tables_inside(self):
        """Return tables whose center is within this group's bounding box at this instant."""
        from .table_item import ERTableItem
        result = []
        if not self.scene():
            return result
        my_rect = QRectF(self.pos(), QRectF(0, 0, self.width, self.height).size())
        for item in self.scene().items():
            if isinstance(item, ERTableItem):
                cx = item.pos().x() + item.width / 2
                cy = item.pos().y() + item.height / 2
                if my_rect.contains(QPointF(cx, cy)):
                    result.append((item, item.pos()))
        return result
