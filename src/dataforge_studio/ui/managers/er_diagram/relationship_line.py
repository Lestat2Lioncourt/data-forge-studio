"""
ER Relationship Line — Orthogonal FK connector with per-segment drag points.

Path model: a list of vertices [from_pt, wp0, wp1, ..., to_pt].
- from_pt/to_pt are on table edges (recomputed when tables move)
- Waypoints (wp*) are user-adjustable via drag points
- On drag release: collinear segments merge, out-of-bounds anchors split
"""

from typing import Optional, List
from PySide6.QtWidgets import QGraphicsPathItem, QGraphicsEllipseItem, QGraphicsItem, QGraphicsTextItem
from PySide6.QtGui import QPainter, QColor, QPen, QPainterPath, QPolygonF, QBrush, QCursor, QFont
from PySide6.QtCore import Qt, QPointF, QRectF, QTimer

from .table_item import ERTableItem

import logging
import math

logger = logging.getLogger(__name__)

MERGE_THRESHOLD = 5  # pixels — segments closer than this are considered collinear
GAP = 25  # stub length (pixels out from table edge)
# Self-referencing FK (table -> itself): the link is drawn as a U-shaped loop
# hanging off one edge. SELF_LOOP_OUT is how far the loop sticks out of the
# table, SELF_LOOP_SPAN the default distance between its two anchors.
SELF_LOOP_OUT = 40
SELF_LOOP_SPAN = 50
SELF_LOOP_MARGIN = 12  # keep the anchors away from the table corners
# The handles of a link stay up this long after the mouse left it, so a handle
# that is not right under the line (e.g. shown over a table) can be reached.
HANDLE_LINGER_MS = 600
MANUAL_NODE_RADIUS = 3.5  # R13 — dot marking each hand-placed corner


class _DragPoint(QGraphicsEllipseItem):
    """Draggable control point on a relationship line segment."""

    SIZE = 10

    def __init__(self, parent_line):
        super().__init__(-self.SIZE / 2, -self.SIZE / 2, self.SIZE, self.SIZE)
        self._parent_line = parent_line
        self._seg_index = 0
        self._drag_start_pos = None
        from ...core.theme_bridge import ThemeBridge
        palette = ThemeBridge.get_instance().get_er_diagram_colors()
        self.setBrush(QBrush(QColor(palette["line"])))
        self.setPen(QPen(QColor(palette["header_fg"]), 1.5))
        self.setCursor(QCursor(Qt.CursorShape.SizeAllCursor))
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, False)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setAcceptHoverEvents(True)
        self.setZValue(10)
        self.setVisible(False)

    def hoverEnterEvent(self, event):
        self._parent_line._keep_handles()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event):
        self._parent_line._schedule_hide()
        super().hoverLeaveEvent(event)

    def _freeze_tables(self):
        self._frozen_items = []
        if self.scene():
            for item in self.scene().items():
                if hasattr(item, 'table_name') and item.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsMovable:
                    item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, False)
                    self._frozen_items.append(item)

    def _unfreeze_tables(self):
        for item in getattr(self, '_frozen_items', []):
            item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)
        self._frozen_items = []

    def mousePressEvent(self, event):
        # Qt moves every selected movable item along with the one being
        # dragged: a group (or table) still selected from a previous move
        # would follow this handle. Grabbing a handle is a new gesture, so
        # the previous selection is dropped.
        if self.scene():
            self.scene().clearSelection()
        self._freeze_tables()
        self._drag_start_pos = self.pos()
        # While grabbed, this point must keep following the same segment even
        # if the drag adds or removes a segment before it
        self._parent_line._active_dp = self
        event.accept()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self._unfreeze_tables()
        self._parent_line._active_dp = None
        self._parent_line._on_drag_release()
        self._parent_line._schedule_hide()
        if self.scene():
            for view in self.scene().views():
                view.viewport().update()
        super().mouseReleaseEvent(event)

    def ungrabMouse(self):
        self._unfreeze_tables()
        self._parent_line._active_dp = None
        super().ungrabMouse()

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            if not self._parent_line._repositioning:
                self._parent_line._on_segment_dragged(self._seg_index, self.pos())
        return super().itemChange(change, value)


class ERRelationshipLine(QGraphicsPathItem):
    """
    FK relationship line between two ERTableItems.

    Path = list of vertices. First vertex on from_table edge, last on to_table edge.
    Intermediate vertices (waypoints) are user-adjustable.
    """

    LINE_WIDTH = 2
    ARROW_SIZE = 10

    @staticmethod
    def _palette():
        from ...core.theme_bridge import ThemeBridge
        return ThemeBridge.get_instance().get_er_diagram_colors()

    def __init__(self, from_table: ERTableItem, from_column: str,
                 to_table: ERTableItem, to_column: str,
                 fk_name: str = "", is_dark: bool = True,
                 column_pairs: list = None, fk_sizes: list = None):
        super().__init__()
        self.from_table = from_table
        self.to_table = to_table
        self.from_column = from_column
        self.to_column = to_column
        self.fk_name = fk_name
        self.is_dark = is_dark
        self.column_pairs = column_pairs or [(from_column, to_column)]
        # Number of columns of each FK constraint carried by this line. One
        # entry > 1 is a composite FK; several entries are grouped FKs.
        self.fk_sizes = list(fk_sizes) if fk_sizes else [1] * len(self.column_pairs)

        self._vertices: List[QPointF] = []  # Full path: [from_pt, wp..., to_pt]
        self._drag_points: list = []
        self._repositioning = False
        self._from_side: Optional[str] = None  # None = use auto
        self._to_side: Optional[str] = None
        self._user_modified = False  # True after user drag/split — only then save waypoints
        self._hovered = False
        self._read_only = False
        self._label: Optional[QGraphicsTextItem] = None
        self._show_label = False
        # Self-loop only: table position at the last path build, so a
        # hand-tuned loop can follow its table rigidly when it moves.
        self._loop_table_pos: Optional[QPointF] = None
        # Anchors relative to their table at the last path build, so a
        # hand-edited line keeps its anchors where they are when a table moves.
        self._from_rel: Optional[QPointF] = None
        self._to_rel: Optional[QPointF] = None
        # R8 — set by the scene when no path avoiding the tables exists
        self._blocked = False
        self._active_dp = None  # drag point currently grabbed, if any
        self._hide_timer: Optional[QTimer] = None
        # R13 — (clean, crossings) of this hand-edited path when the layout
        # last settled; kept by the scene.
        self._manual_base = None

        self.setZValue(0)
        self.setAcceptHoverEvents(True)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))

        from_table.signals.position_changed.connect(lambda *_: self._on_table_moved())
        to_table.signals.position_changed.connect(lambda *_: self._on_table_moved())

        self._init_vertices()
        self._rebuild_path()

    # =====================================================================
    # Vertex model
    # =====================================================================

    @property
    def is_self_reference(self) -> bool:
        """True when the FK points back to its own table (R7)."""
        return self.from_table is self.to_table

    def _self_loop_anchors(self, side: str):
        """Default anchor pair of a self-loop on `side`: centred on the edge,
        SELF_LOOP_SPAN apart, clamped away from the corners."""
        pos = self.from_table.scenePos()
        w, h = self.from_table.width, self.from_table.height
        if side in ('left', 'right'):
            x = pos.x() if side == 'left' else pos.x() + w
            lo, hi = pos.y() + SELF_LOOP_MARGIN, pos.y() + h - SELF_LOOP_MARGIN
            c = pos.y() + h / 2
            half = min(SELF_LOOP_SPAN / 2, max(0.0, (hi - lo) / 2))
            return QPointF(x, max(lo, c - half)), QPointF(x, min(hi, c + half))
        y = pos.y() if side == 'top' else pos.y() + h
        lo, hi = pos.x() + SELF_LOOP_MARGIN, pos.x() + w - SELF_LOOP_MARGIN
        c = pos.x() + w / 2
        half = min(SELF_LOOP_SPAN / 2, max(0.0, (hi - lo) / 2))
        return QPointF(max(lo, c - half), y), QPointF(min(hi, c + half), y)

    def _self_loop_vertices(self, fp: QPointF, tp: QPointF, side: str) -> List[QPointF]:
        """U-shaped chain fp -> out -> out -> tp, SELF_LOOP_OUT away from the edge."""
        dx, dy = self._exit_vector(side)
        k = SELF_LOOP_OUT / GAP
        out_f = QPointF(fp.x() + dx * k, fp.y() + dy * k)
        out_t = QPointF(tp.x() + dx * k, tp.y() + dy * k)
        return [fp, out_f, out_t, tp]

    def _auto_sides(self):
        """Auto-compute best connection sides.

        - Self-reference: both ends on the same edge (loop), right by default;
          the scene may override with a less crowded edge.
        - Tables well-aligned on Y (centers close): parallel horizontal
        - Tables well-aligned on X: parallel vertical
        - Otherwise (diagonal layout): perpendicular sides (L-path)
        """
        if self.is_self_reference:
            return ('right', 'right')
        fp = self.from_table.scenePos()
        tp = self.to_table.scenePos()
        fw, fh = self.from_table.width, self.from_table.height
        tw, th = self.to_table.width, self.to_table.height

        dx = (tp.x() + tw / 2) - (fp.x() + fw / 2)
        dy = (tp.y() + th / 2) - (fp.y() + fh / 2)

        # Alignment thresholds: centers within 30% of the larger table's dimension
        y_aligned = abs(dy) < max(fh, th) * 0.3
        x_aligned = abs(dx) < max(fw, tw) * 0.3

        if y_aligned and not x_aligned:
            return ('right', 'left') if dx > 0 else ('left', 'right')
        if x_aligned and not y_aligned:
            return ('bottom', 'top') if dy > 0 else ('top', 'bottom')
        # Diagonal or both-aligned: perpendicular sides
        from_side = 'right' if dx > 0 else 'left'
        to_side = 'top' if dy > 0 else 'bottom'
        return from_side, to_side

    def _exit_vector(self, side):
        vecs = {'left': (-GAP, 0), 'right': (GAP, 0), 'top': (0, -GAP), 'bottom': (0, GAP)}
        return vecs[side]

    def _get_sides(self):
        """Get effective sides (manual overrides or auto)."""
        auto_f, auto_t = self._auto_sides()
        return (self._from_side or auto_f, self._to_side or auto_t)

    def _init_vertices(self):
        """Generate initial vertices for auto-routing."""
        from_side, to_side = self._get_sides()
        if self.is_self_reference:
            # R7 — a straight segment between two points of the same table
            # would run through it (invisible); draw a loop instead.
            fp, tp = self._self_loop_anchors(from_side)
            self._vertices = self._self_loop_vertices(fp, tp, from_side)
            return
        fp = self.from_table.get_connection_point(from_side)
        tp = self.to_table.get_connection_point(to_side)

        f_horiz = from_side in ('left', 'right')
        t_horiz = to_side in ('left', 'right')

        # Direct straight segment if parallel sides and ranges overlap
        ftop = self.from_table.scenePos()
        ttop = self.to_table.scenePos()
        fh, th = self.from_table.height, self.to_table.height
        fw, tw = self.from_table.width, self.to_table.width
        MARGIN = 10
        if f_horiz and t_horiz:
            y_start = max(ftop.y(), ttop.y()) + MARGIN
            y_end = min(ftop.y() + fh, ttop.y() + th) - MARGIN
            if y_start < y_end:
                common_y = (y_start + y_end) / 2
                self._vertices = [QPointF(fp.x(), common_y), QPointF(tp.x(), common_y)]
                return
        elif not f_horiz and not t_horiz:
            x_start = max(ftop.x(), ttop.x()) + MARGIN
            x_end = min(ftop.x() + fw, ttop.x() + tw) - MARGIN
            if x_start < x_end:
                common_x = (x_start + x_end) / 2
                self._vertices = [QPointF(common_x, fp.y()), QPointF(common_x, tp.y())]
                return

        dx_f, dy_f = self._exit_vector(from_side)
        dx_t, dy_t = self._exit_vector(to_side)
        stub_f = QPointF(fp.x() + dx_f, fp.y() + dy_f)
        stub_t = QPointF(tp.x() + dx_t, tp.y() + dy_t)

        if f_horiz and t_horiz:
            mid_x = (stub_f.x() + stub_t.x()) / 2
            self._vertices = [fp, stub_f,
                              QPointF(mid_x, stub_f.y()),
                              QPointF(mid_x, stub_t.y()),
                              stub_t, tp]
        elif not f_horiz and not t_horiz:
            mid_y = (stub_f.y() + stub_t.y()) / 2
            self._vertices = [fp, stub_f,
                              QPointF(stub_f.x(), mid_y),
                              QPointF(stub_t.x(), mid_y),
                              stub_t, tp]
        else:
            # Mixed sides (perpendicular) — minimal 2-segment L, no stubs needed
            # The corner is the point where the perpendicular axes meet
            if f_horiz:
                corner = QPointF(tp.x(), fp.y())
            else:
                corner = QPointF(fp.x(), tp.y())
            self._vertices = [fp, corner, tp]

        # Merge collinear segments to simplify path
        self._merge_collinear()

    def rebuild_intermediates(self, mid_ratio: float = 0.5):
        """Regenerate intermediate vertices between current vertices[0] and vertices[-1]
        using the current sides. Keeps endpoints fixed (from distribution).

        mid_ratio: for Z-paths (parallel sides), where to place the mid segment along
        the perpendicular axis. 0=near source, 1=near target. Used to stagger lines.
        """
        if len(self._vertices) < 2:
            return
        from_side, to_side = self._get_sides()
        fp = self._vertices[0]
        tp = self._vertices[-1]

        if self.is_self_reference:
            # Keep the anchors the scene distributed on the edge, rebuild the loop
            if abs(fp.x() - tp.x()) < 1 and abs(fp.y() - tp.y()) < 1:
                fp, tp = self._self_loop_anchors(from_side)
            self._vertices = self._self_loop_vertices(fp, tp, from_side)
            return

        f_horiz = from_side in ('left', 'right')
        t_horiz = to_side in ('left', 'right')

        dx_f, dy_f = self._exit_vector(from_side)
        dx_t, dy_t = self._exit_vector(to_side)
        stub_f = QPointF(fp.x() + dx_f, fp.y() + dy_f)
        stub_t = QPointF(tp.x() + dx_t, tp.y() + dy_t)

        if f_horiz and t_horiz:
            # Direct horizontal when Y matches
            if abs(fp.y() - tp.y()) < 1:
                self._vertices = [fp, tp]
                self._merge_collinear()
                return
            mid_x = stub_f.x() + (stub_t.x() - stub_f.x()) * mid_ratio
            self._vertices = [fp, stub_f,
                              QPointF(mid_x, stub_f.y()),
                              QPointF(mid_x, stub_t.y()),
                              stub_t, tp]
        elif not f_horiz and not t_horiz:
            # Direct vertical when X matches
            if abs(fp.x() - tp.x()) < 1:
                self._vertices = [fp, tp]
                self._merge_collinear()
                return
            mid_y = stub_f.y() + (stub_t.y() - stub_f.y()) * mid_ratio
            self._vertices = [fp, stub_f,
                              QPointF(stub_f.x(), mid_y),
                              QPointF(stub_t.x(), mid_y),
                              stub_t, tp]
        else:
            if f_horiz:
                corner = QPointF(tp.x(), fp.y())
            else:
                corner = QPointF(fp.x(), tp.y())
            self._vertices = [fp, corner, tp]

        self._merge_collinear()

    @staticmethod
    def _same_path(a: List[QPointF], b: List[QPointF], tol: float = 1.0) -> bool:
        """True when two vertex chains describe the same polyline."""
        if len(a) != len(b):
            return False
        return all(abs(p.x() - q.x()) <= tol and abs(p.y() - q.y()) <= tol
                   for p, q in zip(a, b))

    @staticmethod
    def _side_axis(side: str) -> str:
        """Axis of the segment leaving a side: 'h' (horizontal) or 'v'."""
        return 'h' if side in ('left', 'right') else 'v'

    @staticmethod
    def _leaves_outward(anchor: QPointF, nxt: QPointF, side: str) -> bool:
        """R6 — True when anchor->nxt exits the table instead of running back
        inside it."""
        if side == 'left':
            return nxt.x() <= anchor.x()
        if side == 'right':
            return nxt.x() >= anchor.x()
        if side == 'top':
            return nxt.y() <= anchor.y()
        return nxt.y() >= anchor.y()

    def _orthogonalize(self, verts: List[QPointF],
                       from_side: str, to_side: str) -> Optional[List[QPointF]]:
        """Snap a vertex chain so every segment is axis-aligned (R6).

        Segment axes alternate, starting on the axis imposed by from_side. The
        chain is rejected (None) when it cannot satisfy the invariant:
        - its segment count has the wrong parity for the two sides, so the last
          segment could not be perpendicular to to_side;
        - an end segment would leave its anchor back inside the table.

        Rejection happens for waypoints saved under a different side
        assignment: replaying them would yield oblique segments.
        """
        # Waypoints lying on a straight run (the stubs of the former Z paths,
        # a segment split and never moved) carry no bend: they would break
        # the alternation of axes below.
        kept = [verts[0]]
        for i in range(1, len(verts) - 1):
            prev, cur, nxt = kept[-1], verts[i], verts[i + 1]
            same_x = abs(prev.x() - cur.x()) < 1 and abs(cur.x() - nxt.x()) < 1
            same_y = abs(prev.y() - cur.y()) < 1 and abs(cur.y() - nxt.y()) < 1
            if not (same_x or same_y):
                kept.append(cur)
        kept.append(verts[-1])
        verts = kept

        n_seg = len(verts) - 1
        if n_seg < 1:
            return None

        first_axis = self._side_axis(from_side)
        flip = {'h': 'v', 'v': 'h'}
        last_axis = first_axis if (n_seg - 1) % 2 == 0 else flip[first_axis]
        if last_axis != self._side_axis(to_side):
            return None

        out = [verts[0]]
        axis = first_axis
        for v in verts[1:]:
            prev = out[-1]
            out.append(QPointF(v.x(), prev.y()) if axis == 'h'
                       else QPointF(prev.x(), v.y()))
            axis = flip[axis]

        # Pin the far end back on its anchor, realigning the last bend
        out[-1] = verts[-1]
        if len(out) >= 2:
            if last_axis == 'h':
                out[-2] = QPointF(out[-2].x(), out[-1].y())
            else:
                out[-2] = QPointF(out[-1].x(), out[-2].y())

        if not self._leaves_outward(out[0], out[1], from_side):
            return None
        if not self._leaves_outward(out[-1], out[-2], to_side):
            return None
        return out

    def set_waypoints(self, waypoints: List[QPointF]):
        """Restore waypoints (loaded from DB). Replaces intermediate vertices.

        Preserves the endpoints already placed by auto-layout distribution
        (each fact-edge anchor is unique) instead of collapsing to the edge
        center — otherwise several restored lines stack on the same anchor.

        The restored chain must satisfy R6 (every segment axis-aligned, end
        segments perpendicular to their edge and pointing outward). A chain
        saved under a different side assignment cannot, and is discarded: the
        line then keeps its auto-routed geometry rather than being rendered
        with oblique segments.

        A chain that reproduces the auto-routed path exactly carries no user
        intent, so the line is left auto (`_user_modified` stays False) and
        keeps re-routing when tables move.
        """
        if not waypoints:
            return
        from_side, to_side = self._get_sides()
        if len(self._vertices) >= 2:
            fp = self._vertices[0]
            tp = self._vertices[-1]
        else:
            fp = self.from_table.get_connection_point(from_side)
            tp = self.to_table.get_connection_point(to_side)

        # The saved chain tells which edge each end leaves from: the waypoint
        # next to a table stands straight in front of one of its edges. Trust
        # it over the sides the auto-routing would pick today — a link the
        # user moved onto another edge (e.g. a U going over a table) has
        # sides no automatic rule would choose.
        from_side, fp = self._end_from_waypoint(self.from_table, waypoints[0],
                                                from_side, fp)
        to_side, tp = self._end_from_waypoint(self.to_table, waypoints[-1],
                                              to_side, tp)

        chain = self._orthogonalize([fp] + list(waypoints) + [tp],
                                    from_side, to_side)
        if chain is not None and not self._same_path(chain, self._vertices):
            self._from_side, self._to_side = from_side, to_side
        if chain is None:
            logger.debug(
                "FK %s->%s: saved waypoints incompatible with sides %s->%s, "
                "keeping auto layout",
                self.from_table.table_name, self.to_table.table_name,
                from_side, to_side)
            return

        if self._same_path(chain, self._vertices):
            return  # identical to auto-layout — nothing was customised

        self._vertices = chain
        self._user_modified = True
        self._rebuild_path()

    @staticmethod
    def _end_from_waypoint(table, wp: QPointF, side: str, anchor: QPointF):
        """Edge and anchor an end segment reaching `wp` must start from.

        `wp` stands in front of exactly one edge when it is within the
        table's extent on one axis and outside it on the other. Anywhere else
        (inside the table, or off a corner) nothing can be inferred and the
        given side and anchor are kept.
        """
        p = table.scenePos()
        x0, y0, x1, y1 = p.x(), p.y(), p.x() + table.width, p.y() + table.height
        in_x = x0 <= wp.x() <= x1
        in_y = y0 <= wp.y() <= y1
        if in_x and not in_y:
            if wp.y() < y0:
                return 'top', QPointF(wp.x(), y0)
            return 'bottom', QPointF(wp.x(), y1)
        if in_y and not in_x:
            if wp.x() < x0:
                return 'left', QPointF(x0, wp.y())
            return 'right', QPointF(x1, wp.y())
        return side, anchor

    def get_waypoints(self) -> List[QPointF]:
        """Return intermediate waypoints (for save). Excludes from_pt/to_pt.
        Returns empty if path is auto-generated (let load recreate from init)."""
        if not self._user_modified or len(self._vertices) <= 2:
            return []
        return list(self._vertices[1:-1])

    # =====================================================================
    # Path rendering
    # =====================================================================

    def _rebuild_path(self):
        """Rebuild the QPainterPath from current vertices."""
        if len(self._vertices) < 2:
            return
        path = QPainterPath()
        path.moveTo(self._vertices[0])
        for v in self._vertices[1:]:
            path.lineTo(v)

        self.prepareGeometryChange()
        self.setPath(path)
        self._mid_seg_center = path.pointAtPercent(0.5)
        if self.is_self_reference:
            self._loop_table_pos = QPointF(self.from_table.scenePos())
        self._from_rel = self._vertices[0] - self.from_table.scenePos()
        self._to_rel = self._vertices[-1] - self.to_table.scenePos()

        if self._drag_points and not self._read_only:
            self._sync_drag_points()
        if self._show_label:
            self._update_label_position()

    # =====================================================================
    # Drag points
    # =====================================================================

    def _sync_drag_points(self):
        """Create/update one drag point per segment (skip very short ones)."""
        if not self.scene():
            return
        n_segs = len(self._vertices) - 1
        centers = []
        for i in range(n_segs):
            a, b = self._vertices[i], self._vertices[i + 1]
            length = math.sqrt((b.x() - a.x()) ** 2 + (b.y() - a.y()) ** 2)
            if length >= 10:
                centers.append((i, self._handle_center(a, b)))

        # The point being dragged keeps its segment: a drag can add or remove
        # a segment before it (see _switch_end_side), and handing the grabbed
        # point over to another segment would hijack the drag.
        active = self._active_dp if self._active_dp in self._drag_points else None
        active_center = None
        if active is not None:
            active_center = next((c for c in centers if c[0] == active._seg_index), None)
        rest = [c for c in centers if c is not active_center]
        others = [dp for dp in self._drag_points if dp is not active]

        # Adjust pool size
        while len(others) < len(rest):
            dp = _DragPoint(self)
            dp.setVisible(False)
            self.scene().addItem(dp)
            others.append(dp)
        while len(others) > len(rest):
            dp = others.pop()
            if dp.scene():
                dp.scene().removeItem(dp)
        self._drag_points = ([active] if active is not None else []) + others

        self._repositioning = True
        for dp, (seg_idx, center) in zip(others, rest):
            dp._seg_index = seg_idx
            dp.setPos(center)
        if active_center is not None:
            active.setPos(active_center[1])
        self._repositioning = False

    def _handle_center(self, a: QPointF, b: QPointF) -> QPointF:
        """Where the handle of segment a-b goes: its middle, unless a table
        covers it — then the middle of the longest stretch left uncovered, so
        the handle is never drawn on (or hidden behind) a table when it can be
        avoided. A segment covered from end to end keeps its middle."""
        mid = QPointF((a.x() + b.x()) / 2, (a.y() + b.y()) / 2)
        tables = getattr(self.scene(), '_table_items', None)
        if not tables:
            return mid
        pad = _DragPoint.SIZE / 2 + 2
        horiz = abs(b.y() - a.y()) < abs(b.x() - a.x())
        lo, hi = sorted((a.x(), b.x()) if horiz else (a.y(), b.y()))
        c = a.y() if horiz else a.x()
        covered = []
        for t in tables.values():
            p = t.scenePos()
            x0, y0 = p.x() - pad, p.y() - pad
            x1, y1 = p.x() + t.width + pad, p.y() + t.height + pad
            c0, c1, s0, s1 = (y0, y1, x0, x1) if horiz else (x0, x1, y0, y1)
            if c0 < c < c1 and s0 < hi and s1 > lo:
                covered.append((s0, s1))
        if not covered:
            return mid
        free, cursor = [], lo
        for s0, s1 in sorted(covered):
            if s0 > cursor:
                free.append((cursor, s0))
            cursor = max(cursor, s1)
        if cursor < hi:
            free.append((cursor, hi))
        m = (lo + hi) / 2
        if not free or any(f0 <= m <= f1 for f0, f1 in free):
            return mid
        f0, f1 = max(free, key=lambda f: f[1] - f[0])
        at = (f0 + f1) / 2
        return QPointF(at, c) if horiz else QPointF(c, at)

    def _keep_handles(self):
        if self._hide_timer is not None:
            self._hide_timer.stop()

    def _schedule_hide(self):
        """Hide the handles shortly, unless the mouse comes back on the line
        or on one of them in the meantime."""
        if self._hide_timer is None:
            self._hide_timer = QTimer()
            self._hide_timer.setSingleShot(True)
            self._hide_timer.timeout.connect(self._hide_handles_if_idle)
        self._hide_timer.start(HANDLE_LINGER_MS)

    def _hide_handles_if_idle(self):
        if self._hovered or self._active_dp is not None:
            return
        if any(dp.scene() and dp.isUnderMouse() for dp in self._drag_points):
            self._hide_timer.start(HANDLE_LINGER_MS)
            return
        for dp in self._drag_points:
            dp.setVisible(False)

    def boundingRect(self) -> QRectF:
        # paint() draws past the path: end markers, count badge, corner dots
        return super().boundingRect().adjusted(-10, -10, 10, 10)

    def detach(self):
        """Remove the helper items this line added to the scene (drag points,
        label). Call before removing the line itself."""
        if self._hide_timer is not None:
            self._hide_timer.stop()
        for dp in self._drag_points:
            if dp.scene():
                dp.scene().removeItem(dp)
        self._drag_points = []
        self._active_dp = None
        if self._label is not None and self._label.scene():
            self._label.scene().removeItem(self._label)
        self._label = None

    # =====================================================================
    # Drag handling
    # =====================================================================

    def _is_horizontal(self, seg_index: int) -> bool:
        a, b = self._vertices[seg_index], self._vertices[seg_index + 1]
        return abs(b.y() - a.y()) < abs(b.x() - a.x())

    def _on_segment_dragged(self, seg_index: int, new_center: QPointF):
        """Called during drag — move the segment's two vertices."""
        if seg_index >= len(self._vertices) - 1:
            return
        self._user_modified = True
        if not self.is_self_reference:
            seg_index = self._switch_end_side(seg_index, new_center, is_from=True)
            seg_index = self._switch_end_side(seg_index, new_center, is_from=False)
        a = self._vertices[seg_index]
        b = self._vertices[seg_index + 1]
        horiz = self._is_horizontal(seg_index)

        if horiz:
            # Horizontal segment: user drags vertically → change Y of both vertices
            new_y = new_center.y()
            # Clamp vertex 0 (from_pt) to table edge
            if seg_index == 0:
                new_y = self._clamp_to_table(self.from_table, 'y', new_y)
            self._vertices[seg_index] = QPointF(a.x(), new_y)
            # Clamp last vertex (to_pt)
            if seg_index + 1 == len(self._vertices) - 1:
                new_y = self._clamp_to_table(self.to_table, 'y', new_y)
            self._vertices[seg_index + 1] = QPointF(b.x(), new_y)
        else:
            # Vertical segment: user drags horizontally → change X of both vertices
            new_x = new_center.x()
            if seg_index == 0:
                new_x = self._clamp_to_table(self.from_table, 'x', new_x)
            self._vertices[seg_index] = QPointF(new_x, a.y())
            if seg_index + 1 == len(self._vertices) - 1:
                new_x = self._clamp_to_table(self.to_table, 'x', new_x)
            self._vertices[seg_index + 1] = QPointF(new_x, b.y())

        self._rebuild_path()

    # Distance past a table edge at which a dragged end segment lets go of
    # that edge (and, coming back, at which it grabs it again).
    SIDE_SWITCH_SLACK = 5
    # Where the anchor lands on the adjacent edge: just round the corner it
    # was dragged past, so it follows the corner instead of jumping away.
    SIDE_SWITCH_CORNER = 12

    def _switch_end_side(self, seg_index: int, pos: QPointF, is_from: bool) -> int:
        """Let a drag carry an end of the link onto an adjacent edge.

        An end segment can only slide along its edge: dragged past the corner
        it used to stop there, which made it impossible to route a link over
        its own table (e.g. leave by the top to pass above a neighbour).

        - Dragging the END segment past the corner moves the anchor onto the
          adjacent edge, just round that corner, and inserts the segment that
          joins it: left/right <-> top/bottom.
        - Dragging the segment next to it in front of the table (i.e. inside
          the table's span) puts the anchor on the edge that segment leaves
          by, when the rest of the path does lie on that side. This undoes the
          switch above, and also turns an L dragged in front of its table
          into a straight link.

        Returns the index of the dragged segment, which shifts by one when a
        vertex is inserted or removed before it.
        """
        verts = self._vertices
        n_seg = len(verts) - 1
        table = self.from_table if is_from else self.to_table
        p = table.scenePos()
        x0, y0, x1, y1 = p.x(), p.y(), p.x() + table.width, p.y() + table.height
        slack = self.SIDE_SWITCH_SLACK

        end_seg = 0 if is_from else n_seg - 1
        anchor = verts[0] if is_from else verts[-1]
        horiz = self._is_horizontal(seg_index)

        def set_side(side):
            if is_from:
                self._from_side = side
            else:
                self._to_side = side

        def shift(delta):
            if self._active_dp is not None:
                self._active_dp._seg_index += delta

        # --- leaving the edge: the dragged segment is the end segment
        if seg_index == end_seg:
            if horiz:
                # the anchor was on the left or the right edge: it stays next
                # to that edge on the new one
                c = min(self.SIDE_SWITCH_CORNER, (x1 - x0) / 2)
                ax = min(max(anchor.x(), x0 + c), x1 - c)
                if pos.y() < y0 - slack:
                    side, new_anchor = 'top', QPointF(ax, y0)
                elif pos.y() > y1 + slack:
                    side, new_anchor = 'bottom', QPointF(ax, y1)
                else:
                    return seg_index
                joint = QPointF(new_anchor.x(), anchor.y())
            else:
                c = min(self.SIDE_SWITCH_CORNER, (y1 - y0) / 2)
                ay = min(max(anchor.y(), y0 + c), y1 - c)
                if pos.x() < x0 - slack:
                    side, new_anchor = 'left', QPointF(x0, ay)
                elif pos.x() > x1 + slack:
                    side, new_anchor = 'right', QPointF(x1, ay)
                else:
                    return seg_index
                joint = QPointF(anchor.x(), new_anchor.y())
            set_side(side)
            if is_from:
                verts[0:1] = [new_anchor, joint]
                shift(1)
                return seg_index + 1
            verts[-1:] = [joint, new_anchor]
            return seg_index

        # --- coming back: the dragged segment is the one next to the end
        # segment, and the end segment is the short joint created above
        next_seg = 1 if is_from else n_seg - 2
        if n_seg < 2 or seg_index != next_seg:
            return seg_index
        if n_seg == 2:
            # An L: the dragged segment is also the end segment of the other
            # table, and cannot leave that table's edge. Brought in front of
            # this table, the L becomes a straight link.
            other = self.to_table if is_from else self.from_table
            if horiz:
                pos = QPointF(pos.x(), self._clamp_to_table(other, 'y', pos.y()))
            else:
                pos = QPointF(self._clamp_to_table(other, 'x', pos.x()), pos.y())
        if self._is_horizontal(end_seg) == horiz:
            return seg_index
        far = verts[2] if is_from else verts[-3]
        if horiz:
            if not (y0 + slack < pos.y() < y1 - slack):
                return seg_index
            if x0 <= far.x() <= x1:
                return seg_index  # the path does not leave sideways
            side = 'left' if far.x() < x0 else 'right'
            new_anchor = QPointF(x0 if side == 'left' else x1, pos.y())
        else:
            if not (x0 + slack < pos.x() < x1 - slack):
                return seg_index
            if y0 <= far.y() <= y1:
                return seg_index
            side = 'top' if far.y() < y0 else 'bottom'
            new_anchor = QPointF(pos.x(), y0 if side == 'top' else y1)
        set_side(side)
        if is_from:
            verts[0:2] = [new_anchor]
            shift(-1)
            return seg_index - 1
        verts[-2:] = [new_anchor]
        return seg_index

    def _clamp_to_table(self, table, axis: str, value: float) -> float:
        """Clamp a coordinate to the table's bounding box."""
        pos = table.scenePos()
        if axis == 'y':
            return max(pos.y() + 5, min(value, pos.y() + table.height - 5))
        else:
            return max(pos.x() + 5, min(value, pos.x() + table.width - 5))

    def _on_drag_release(self):
        """Called on mouseRelease — merge collinear segments, rebuild points."""
        self._merge_collinear()
        self._rebuild_path()
        self.notify_routing_changed()

    def notify_routing_changed(self):
        """Tell the scene this line's routing was edited (unsaved change)."""
        scene = self.scene()
        if scene is not None and hasattr(scene, 'routing_changed'):
            scene.routing_changed.emit()

    def _merge_collinear(self):
        """Remove intermediate vertices where adjacent segments are collinear."""
        if len(self._vertices) <= 3:
            return  # Need at least from + 2 wp + to to have something to merge
        merged = [self._vertices[0]]
        for i in range(1, len(self._vertices) - 1):
            prev = merged[-1]
            curr = self._vertices[i]
            nxt = self._vertices[i + 1]
            # Check if prev→curr→nxt are collinear (all same X or all same Y within threshold)
            same_x = abs(prev.x() - curr.x()) < MERGE_THRESHOLD and abs(curr.x() - nxt.x()) < MERGE_THRESHOLD
            same_y = abs(prev.y() - curr.y()) < MERGE_THRESHOLD and abs(curr.y() - nxt.y()) < MERGE_THRESHOLD
            if not (same_x or same_y):
                merged.append(curr)
        merged.append(self._vertices[-1])
        self._vertices = merged

    # =====================================================================
    # Table movement
    # =====================================================================

    def _on_table_moved(self):
        """Recompute path when tables move.

        - If user hasn't modified the path: regenerate entirely via _init_vertices.
          Then the scene will redistribute anchors via _compute_line_offsets.
        - If user has modified: preserve waypoints but realign adjacent ones for orthogonality.
        """
        scene = self.scene()
        if len(self._vertices) < 2 or scene is None:
            return  # no scene: the line was removed, only the signal remains

        if not self._user_modified:
            # The scene routes all the auto lines together, once per move:
            # every line attached to the table asks, the first one is served.
            if hasattr(scene, 'reroute_on_move'):
                scene.reroute_on_move()
            else:
                self._init_vertices()
                self._rebuild_path()
            return

        from_side, to_side = self._get_sides()
        if self.is_self_reference:
            # Everything hangs off one table: translate the whole loop with it
            # so a hand-tuned shape keeps clear of the table body.
            if self._loop_table_pos is not None:
                delta = self.from_table.scenePos() - self._loop_table_pos
                self._vertices = [v + delta for v in self._vertices]
            else:
                fp, tp = self._self_loop_anchors(from_side)
                self._vertices = self._self_loop_vertices(fp, tp, from_side)
            self._rebuild_path()
            return
        # A hand-edited line keeps its anchors where the user left them on
        # each edge — snapping them back to the middle would stack them on the
        # anchors of the auto lines.
        new_fp = self._follow_table(self.from_table, from_side, self._from_rel)
        new_tp = self._follow_table(self.to_table, to_side, self._to_rel)

        # Align adjacent waypoints to maintain orthogonality after table move
        if len(self._vertices) > 2:
            first_wp = self._vertices[1]
            if from_side in ('left', 'right'):
                self._vertices[1] = QPointF(first_wp.x(), new_fp.y())
            else:
                self._vertices[1] = QPointF(new_fp.x(), first_wp.y())

            last_wp = self._vertices[-2]
            if to_side in ('left', 'right'):
                self._vertices[-2] = QPointF(last_wp.x(), new_tp.y())
            else:
                self._vertices[-2] = QPointF(new_tp.x(), last_wp.y())

        self._vertices[0] = new_fp
        self._vertices[-1] = new_tp
        self._rebuild_path()
        # R13 — once the move is over, the scene checks this path still holds
        if hasattr(scene, 'manual_line_moved'):
            scene.manual_line_moved(self)

    @staticmethod
    def _follow_table(table, side: str, rel: Optional[QPointF]) -> QPointF:
        """Anchor on `side` after `table` moved or was resized: same offset
        along the edge as before, kept on the edge and off its corners."""
        if rel is None:
            return table.get_connection_point(side)
        p = table.scenePos()
        w, h = table.width, table.height
        if side in ('left', 'right'):
            y = max(p.y() + min(5, h / 2), min(p.y() + rel.y(), p.y() + h - min(5, h / 2)))
            return QPointF(p.x() if side == 'left' else p.x() + w, y)
        x = max(p.x() + min(5, w / 2), min(p.x() + rel.x(), p.x() + w - min(5, w / 2)))
        return QPointF(x, p.y() if side == 'top' else p.y() + h)

    # =====================================================================
    # Labels
    # =====================================================================

    def set_show_label(self, show: bool):
        self._show_label = show
        if show:
            self._ensure_label()
            if self._label:
                self._label.setVisible(True)
                self._update_label_position()
        elif self._label:
            self._label.setVisible(False)

    def _ensure_label(self):
        if self._label is None and self.scene() and self.fk_name:
            self._label = QGraphicsTextItem()
            self._label.setPlainText(self.fk_name)
            self._label.setFont(QFont("Consolas", 7))
            self._label.setDefaultTextColor(QColor(self._palette()["popup_dim"]))
            self._label.setZValue(0.5)
            self.scene().addItem(self._label)

    def _update_label_position(self):
        if self._label and hasattr(self, '_mid_seg_center'):
            self._label.setPos(self._mid_seg_center.x() + 4, self._mid_seg_center.y() - 12)

    # =====================================================================
    # Hover
    # =====================================================================

    def apply_theme(self):
        """Refresh after a theme change.

        The line itself re-reads the palette in paint(), so only the FK label —
        whose colour is set once when it is created — and the drag points need
        touching.
        """
        palette = self._palette()
        if self._label is not None:
            self._label.setDefaultTextColor(QColor(palette["popup_dim"]))
        for dp in self._drag_points:
            dp.setBrush(QBrush(QColor(palette["line"])))
            dp.setPen(QPen(QColor(palette["header_fg"]), 1.5))
        self.update()

    def set_read_only(self, read_only: bool):
        """Freeze the routing: no drag points, so the geometry cannot be edited.
        Hovering still emits relation_hovered — showing the FK columns is the
        whole point of a preview."""
        self._read_only = read_only
        if read_only:
            for dp in self._drag_points:
                dp.setVisible(False)
                if dp.scene():
                    dp.scene().removeItem(dp)
            self._drag_points = []

    def hoverEnterEvent(self, event):
        self._hovered = True
        self._keep_handles()
        if self.scene():
            if not self._read_only:
                self._sync_drag_points()
                for dp in self._drag_points:
                    dp.setVisible(True)
            palette = self._palette()
            fk_color, pk_color, dim = palette["fk"], palette["pk"], palette["popup_dim"]
            fk_header = f"<span style='color:{dim}'>{self.fk_name}</span><br>" if self.fk_name else ""
            pairs_html = [
                f"&nbsp;&nbsp;&nbsp;&nbsp;"
                f"<span style='color:{fk_color}'><b>{self.from_table.table_name}.{fc}</b></span>"
                f" <span style='color:{dim}'>&rarr;</span> "
                f"<span style='color:{pk_color}'><b>{self.to_table.table_name}.{tc}</b></span>"
                for fc, tc in self.column_pairs
            ]
            hint = ""
            if self._user_modified and not self._read_only:
                from ...core.i18n_bridge import tr
                hint = f"<br><span style='color:{dim}'>{tr('er_link_manual_hint')}</span>"
            self.scene().relation_hovered.emit(fk_header + "<br>".join(pairs_html) + hint)
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event):
        self._hovered = False
        self._schedule_hide()
        if self.scene():
            self.scene().relation_hovered.emit("")
        self.update()
        super().hoverLeaveEvent(event)

    # =====================================================================
    # Paint
    # =====================================================================

    def paint(self, painter: QPainter, option, widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = self._palette()
        color = QColor(palette["line_hover"] if self._hovered else palette["line"])

        # Line width: single FK = normal, multi-FK (2+) = max for immediate visual identification
        n_pairs = len(self.column_pairs)
        width = self.LINE_WIDTH if n_pairs <= 1 else self.LINE_WIDTH + 2

        pen = QPen(color, width)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        if self._blocked:
            # R8 — no path avoiding the tables exists: the link is drawn, but
            # dashed, so it is not mistaken for a link to the table it crosses
            pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(self.path())

        path = self.path()
        if path.elementCount() >= 2:
            # Circle at source (FK origin)
            first = QPointF(path.elementAt(0).x, path.elementAt(0).y)
            r = self.ARROW_SIZE * 0.5
            painter.setPen(QPen(color, self.LINE_WIDTH))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(first, r, r)

            # Arrow at target (PK destination)
            last = QPointF(path.elementAt(path.elementCount() - 1).x,
                           path.elementAt(path.elementCount() - 1).y)
            prev = QPointF(path.elementAt(path.elementCount() - 2).x,
                           path.elementAt(path.elementCount() - 2).y)
            self._draw_arrow(painter, prev, last, color)

            # R13 — a hand-routed link shows its corners as small dots: it is
            # frozen where the user put it, and should look so
            if self._user_modified and len(self._vertices) > 2:
                painter.setPen(QPen(color, 1.5))
                painter.setBrush(QColor(palette["scene_bg"]))
                for v in self._vertices[1:-1]:
                    painter.drawEllipse(v, MANUAL_NODE_RADIUS, MANUAL_NODE_RADIUS)

            # Badge with count when multiple FKs are grouped on this line
            if n_pairs >= 2 and hasattr(self, '_mid_seg_center'):
                count, circle, square = self.badge()
                self._draw_count_badge(painter, self._mid_seg_center, count, color,
                                       palette, circle=circle, square=square)

    def badge(self):
        """(count, circle, square) of the badge drawn on a multi-column line.

        - circle: several FK constraints grouped on this line — their number.
          This is what "Group FKs" merges and splits.
        - square: one composite FK — the number of its columns. It is a single
          constraint: ungrouping leaves it as it is.
        - circle in a square: grouped FKs, at least one of them composite —
          the number of constraints.
        """
        n_fk = len(self.fk_sizes)
        composite = any(n > 1 for n in self.fk_sizes)
        if n_fk > 1:
            return n_fk, True, composite
        return len(self.column_pairs), False, True

    def _draw_count_badge(self, painter: QPainter, center: QPointF, count: int,
                          color: QColor, palette: dict, circle: bool = True,
                          square: bool = False):
        """Draw the count badge on the middle of the line — see badge()."""
        from PySide6.QtGui import QFont as _QFont
        badge_bg = QColor(palette["popup_bg"].split(',')[0].replace('rgba(', '').strip()
                         if 'rgba' in palette["popup_bg"] else palette["popup_bg"])
        # Use a subtle fill: blend the popup bg with line color
        badge_bg = QColor(palette["scene_bg"])
        r = 8
        from PySide6.QtCore import QRectF as _QRectF2
        painter.setBrush(badge_bg)
        painter.setPen(QPen(color, 1.2))
        if square:
            side = r + 2.5 if circle else r   # room for the circle inside
            painter.drawRoundedRect(
                _QRectF2(center.x() - side, center.y() - side, 2 * side, 2 * side), 2, 2)
        if circle:
            painter.drawEllipse(center, r, r)
        # Text
        painter.setPen(QPen(color, 1))
        font = _QFont("Segoe UI", 7)
        font.setBold(True)
        painter.setFont(font)
        from PySide6.QtCore import QRectF as _QRectF
        rect = _QRectF(center.x() - r, center.y() - r, 2 * r, 2 * r)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, str(count))

    def _draw_arrow(self, painter: QPainter, from_pt: QPointF, to_pt: QPointF, color: QColor):
        dx = to_pt.x() - from_pt.x()
        dy = to_pt.y() - from_pt.y()
        length = math.sqrt(dx * dx + dy * dy)
        if length < 1:
            return
        dx /= length
        dy /= length
        s = self.ARROW_SIZE
        p1 = QPointF(to_pt.x() - s * dx + s * 0.5 * dy,
                     to_pt.y() - s * dy - s * 0.5 * dx)
        p2 = QPointF(to_pt.x() - s * dx - s * 0.5 * dy,
                     to_pt.y() - s * dy + s * 0.5 * dx)
        painter.setBrush(color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPolygon(QPolygonF([to_pt, p1, p2]))
