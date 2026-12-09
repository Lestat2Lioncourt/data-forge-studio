"""
ER Diagram Scene - QGraphicsScene orchestrating tables and relationships.
"""

from typing import Dict, List, Optional, Any
from PySide6.QtWidgets import QGraphicsScene, QGraphicsItem
from PySide6.QtGui import QColor
from PySide6.QtCore import Qt, Signal, QObject, QTimer

from .table_item import ERTableItem
from .relationship_line import ERRelationshipLine
from .group_item import ERGroupItem
from ....database.schema_loaders.base import ForeignKeyInfo, PrimaryKeyInfo

import logging
logger = logging.getLogger(__name__)


class ERDiagramScene(QGraphicsScene):
    """
    Scene containing ERTableItems and ERRelationshipLines.

    Manages:
    - Adding/removing tables
    - Auto-detecting FK relationships
    - Auto-layout for initial placement
    - Position tracking for save
    """

    # Signal emitted when a table position changes (for auto-save)
    table_moved = Signal(str, float, float)  # table_name, x, y

    # Signal emitted when a relationship is hovered (HTML text, "" to hide)
    relation_hovered = Signal(str)

    # Signal emitted when a group's geometry changes (id, x, y, w, h)
    group_geometry_changed = Signal(str, float, float, float, float)

    # Signal emitted when a FK line's routing is edited (drag, split, delete,
    # reset) — lets the manager flag the diagram as having unsaved changes
    routing_changed = Signal()

    def __init__(self, is_dark: bool = True, parent=None):
        super().__init__(parent)
        self.is_dark = is_dark
        self._group_fks = True  # Default: merge all FKs between same table pair
        self._read_only = False

        # Track items
        self._table_items: Dict[str, ERTableItem] = {}  # table_name -> ERTableItem
        self._relationship_lines: List[ERRelationshipLine] = []
        self._group_items: Dict[str, ERGroupItem] = {}  # group_id -> ERGroupItem
        self._last_route_sig = None  # layout the auto lines were last routed for
        self._route_cache: Dict[int, dict] = {}  # id(line) -> {situation: route}
        self._route_incomplete = False  # a budgeted routing left links over
        self._settle_timer = QTimer(self)
        self._settle_timer.setSingleShot(True)
        self._settle_timer.timeout.connect(self._settle_routing)
        # R13 — hand-edited lines whose table moved, checked once the move ends
        self._manual_moved: Dict[int, ERRelationshipLine] = {}
        self._manual_timer = QTimer(self)
        self._manual_timer.setSingleShot(True)
        self._manual_timer.timeout.connect(self._check_manual_lines)
        self.routing_changed.connect(self.refresh_manual_baselines)

        # Background
        from ...core.theme_bridge import ThemeBridge
        palette = ThemeBridge.get_instance().get_er_diagram_colors()
        self.setBackgroundBrush(QColor(palette["scene_bg"]))

    def add_table(self, table_name: str, columns: List[Dict],
                  pk_columns: List[str], fk_columns: List[str],
                  schema_name: str = "",
                  pos_x: float = 0.0, pos_y: float = 0.0,
                  width: float = 0.0, height: float = 0.0) -> ERTableItem:
        """Add a table to the diagram. width/height=0 means "keep natural size"."""
        if table_name in self._table_items:
            return self._table_items[table_name]

        item = ERTableItem(
            table_name=table_name,
            columns=columns,
            pk_columns=pk_columns,
            fk_columns=fk_columns,
            schema_name=schema_name,
            is_dark=self.is_dark
        )
        item.setPos(pos_x, pos_y)
        if width > 0 and height > 0:
            item.set_size(width, height)
        item.signals.position_changed.connect(self.table_moved.emit)

        self.addItem(item)
        self._table_items[table_name] = item
        return item

    def get_table_sizes(self) -> Dict[str, tuple]:
        """Return current width/height per table: {name: (w, h)}."""
        return {
            name: (item.width, item.height)
            for name, item in self._table_items.items()
        }

    def remove_table(self, table_name: str):
        """Remove a table and its relationships from the diagram."""
        if table_name not in self._table_items:
            return

        item = self._table_items.pop(table_name)

        # Remove related FK lines
        lines_to_remove = [
            line for line in self._relationship_lines
            if line.from_table is item or line.to_table is item
        ]
        for line in lines_to_remove:
            line.detach()  # its drag points and label are scene items too
            self._route_cache.pop(id(line), None)
            self.removeItem(line)
            self._relationship_lines.remove(line)

        self.removeItem(item)
        # The table no longer stands in anyone's way, and the edges it was
        # linked to carry fewer anchors
        self._compute_line_offsets()

    def add_relationships(self, foreign_keys: List[ForeignKeyInfo]):
        """Add FK relationship lines. When group_fks is True (default), merges ALL FKs
        between a same pair of tables into a single wider line. Otherwise groups only
        composite FKs (by fk_name)."""
        from collections import OrderedDict

        if self._group_fks:
            # Group by (from_table, to_table) — merge ALL FKs between same pair
            pair_groups: OrderedDict = OrderedDict()
            pair_names: dict = {}  # (from, to) -> list of fk_names
            # (from, to) -> {constraint: [column pairs]}: a composite FK is
            # one constraint over several columns, and is drawn differently
            pair_fks: dict = {}
            for fk in foreign_keys:
                key = (fk.from_table, fk.to_table)
                if key not in pair_groups:
                    pair_groups[key] = []
                    pair_names[key] = []
                    pair_fks[key] = OrderedDict()
                pair = (fk.from_column, fk.to_column)
                if pair not in pair_groups[key]:
                    pair_groups[key].append(pair)
                constraint = pair_fks[key].setdefault(
                    fk.fk_name or f"{fk.from_table}.{fk.from_column}", [])
                if pair not in constraint:
                    constraint.append(pair)
                if fk.fk_name and fk.fk_name not in pair_names[key]:
                    pair_names[key].append(fk.fk_name)

            for (from_tbl, to_tbl), pairs in pair_groups.items():
                from_item = self._table_items.get(from_tbl)
                to_item = self._table_items.get(to_tbl)
                if from_item and to_item:
                    names = pair_names[(from_tbl, to_tbl)]
                    display_name = " / ".join(names) if len(names) <= 2 else f"{len(names)} FK"
                    line = ERRelationshipLine(
                        from_table=from_item,
                        from_column=pairs[0][0],
                        to_table=to_item,
                        to_column=pairs[0][1],
                        fk_name=display_name,
                        is_dark=self.is_dark,
                        column_pairs=pairs,
                        fk_sizes=[len(c) for c in pair_fks[(from_tbl, to_tbl)].values()],
                    )
                    self.addItem(line)
                    self._relationship_lines.append(line)
        else:
            # Group by fk_name only (composite FKs combined, separate FKs stay separate)
            groups: OrderedDict = OrderedDict()
            for fk in foreign_keys:
                key = (fk.fk_name or f"{fk.from_table}.{fk.from_column}", fk.from_table, fk.to_table)
                if key not in groups:
                    groups[key] = []
                pair = (fk.from_column, fk.to_column)
                if pair not in groups[key]:
                    groups[key].append(pair)

            for (fk_name, from_tbl, to_tbl), pairs in groups.items():
                from_item = self._table_items.get(from_tbl)
                to_item = self._table_items.get(to_tbl)
                if from_item and to_item:
                    line = ERRelationshipLine(
                        from_table=from_item,
                        from_column=pairs[0][0],
                        to_table=to_item,
                        to_column=pairs[0][1],
                        fk_name=fk_name,
                        is_dark=self.is_dark,
                        column_pairs=pairs,
                        fk_sizes=[len(pairs)],
                    )
                    self.addItem(line)
                    self._relationship_lines.append(line)

        self._compute_line_offsets()

    # ==================================================================
    # Auto-routing — rules R1..R5 are specified in docs/ER_DIAGRAMS_ROUTING.md
    # ==================================================================

    # R3.1 — a straight link is kept only if its anchor stays at least this
    # fraction of the homogeneous step away from both ends of its edge.
    HOMOGENEITY_MIN = 0.5
    # Minimum edge overlap (px) making a straight link geometrically possible.
    STRAIGHT_MIN_OVERLAP = 20
    # R3.2 (interim) — a table carrying at least this many outgoing links
    # spreads them on its lateral sides instead of crowding a single side.
    LATERAL_SPREAD_MIN = 2

    # A link forced onto other sides by an obstacle changes the anchor count of
    # two edges, so the distribution is redone — a bounded number of times.
    MAX_ROUTING_ROUNDS = 3

    # Time the obstacle search may take per mouse move while a table is being
    # dragged. A usual diagram needs a fraction of it; a very dense one gets
    # the links it had no time for routed as soon as the mouse pauses.
    DRAG_BUDGET_MS = 25
    SETTLE_DELAY_MS = 120

    def _compute_line_offsets(self, budget_ms=None):
        """Route every auto line: choose sides, place anchors, rebuild paths.

        Implements docs/ER_DIAGRAMS_ROUTING.md — R1 straight > L > Z > U,
        R2 inclusion-constrained anchors, R3 form/side choice, R4 homogeneous
        distribution per sub-segment, R5 crossing-free ordering on an edge,
        R8..R10 obstacle avoidance.

        With `budget_ms` the obstacle search stops when the time is spent; the
        links left over keep their plain path until _settle_routing() runs.
        """
        import time

        self._last_route_sig = self._layout_signature()
        auto_lines = [ln for ln in self._relationship_lines if not ln._user_modified]
        if not auto_lines:
            return
        for ln in auto_lines:
            ln._blocked = False

        deadline = (time.perf_counter() + budget_ms / 1000.0) if budget_ms else None
        self._route_incomplete = False
        forced = {}  # id(line) -> (form, from_side, to_side), set by R8
        for _ in range(self.MAX_ROUTING_ROUNDS):
            line_sides, pin_coord = self._assign_sides(auto_lines, forced)
            self._place_anchors(auto_lines, line_sides, pin_coord, forced)
            self._rebuild_all(auto_lines, line_sides, forced)
            if not self._resolve_obstacles(auto_lines, line_sides, forced, deadline):
                break
            if deadline is not None and time.perf_counter() > deadline:
                # Every link has a valid path; only the redistribution of the
                # edges that gained or lost an anchor is postponed.
                self._route_incomplete = True
                break

        if self._route_incomplete:
            self._settle_timer.start(self.SETTLE_DELAY_MS)
        else:
            self._settle_timer.stop()

    def _settle_routing(self):
        """Finish, without a time limit, what a budgeted routing left over."""
        if self._route_incomplete:
            self._compute_line_offsets()
            self.update()

    def _layout_signature(self):
        """Everything the auto-routing depends on. Lets a table move be routed
        once, however many links are attached to the table."""
        return (
            tuple((name, t.scenePos().x(), t.scenePos().y(), t.width, t.height)
                  for name, t in self._table_items.items()),
            tuple(id(ln) for ln in self._relationship_lines if not ln._user_modified),
        )

    # ------------------------------------------------------------------
    # R13 — a hand-edited path a table move has spoiled goes back to auto
    # ------------------------------------------------------------------

    MANUAL_CHECK_DELAY_MS = 150

    def _manual_state(self, line):
        """(clean, crossings) of a hand-edited path: does it keep clear of the
        tables (R8/R9), and how many other links does it cross (R5)."""
        from . import routing as rt

        path = [(v.x(), v.y()) for v in line._vertices]
        fr, tr = self._rect(line.from_table), self._rect(line.to_table)
        fs, ts = rt.side_at(fr, path[0]), rt.side_at(tr, path[-1])
        others = [self._rect(t) for t in self._table_items.values()
                  if t is not line.from_table and t is not line.to_table]
        clean = (fs is not None and ts is not None
                 and rt.is_clean(path, fs, ts, fr, tr, others))
        other_paths = [[(v.x(), v.y()) for v in ln._vertices]
                       for ln in self._relationship_lines
                       if ln is not line and len(ln._vertices) >= 2]
        return clean, rt.conflicts(path, other_paths)

    def refresh_manual_baselines(self):
        """Record the state every hand-edited path is in now: what the user
        drew, or accepted, is the reference a later table move is judged by."""
        for ln in self._relationship_lines:
            if (ln._user_modified and not ln.is_self_reference
                    and len(ln._vertices) >= 2):
                ln._manual_base = self._manual_state(ln)
            else:
                ln._manual_base = None

    def manual_line_moved(self, line):
        """A table carrying this hand-edited line moved. The verdict waits
        for the end of the move: a table dragged across the diagram spoils
        paths on its way that are fine again where it is dropped."""
        if self._read_only or line.is_self_reference:
            return
        self._manual_moved[id(line)] = line
        self._manual_timer.start(self.MANUAL_CHECK_DELAY_MS)

    def _check_manual_lines(self, force=False):
        """R13 — hand a hand-edited link back to the auto-routing when the
        move left it worse than the user had it: now running through a table
        (or with an unsound end), or crossing more links than before."""
        from PySide6.QtWidgets import QApplication

        if not force and QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            self._manual_timer.start(self.MANUAL_CHECK_DELAY_MS)  # still dragging
            return
        moved, self._manual_moved = self._manual_moved, {}
        reverted = []
        for ln in moved.values():
            if (not ln._user_modified or ln not in self._relationship_lines
                    or len(ln._vertices) < 2):
                continue
            base = ln._manual_base
            if base is None:
                continue
            clean, crossings = self._manual_state(ln)
            if (base[0] and not clean) or crossings > base[1]:
                reverted.append(ln)
        if reverted:
            for ln in reverted:
                ln._user_modified = False
                ln._from_side = ln._to_side = None
                ln._init_vertices()
            self._compute_line_offsets()
            for ln in self._relationship_lines:
                ln._rebuild_path()
            self.update()
        self.refresh_manual_baselines()
        return reverted

    def reroute_on_move(self):
        """Called by every auto line attached to a table that moved or was
        resized. Only the first call of a given layout does the work."""
        if self._layout_signature() != self._last_route_sig:
            self._compute_line_offsets(budget_ms=self.DRAG_BUDGET_MS)

    # ------------------------------------------------------------------
    # Geometry helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _span(table, side):
        """(start, end) of an edge along its own axis."""
        p = table.scenePos()
        if side in ('top', 'bottom'):
            return p.x(), p.x() + table.width
        return p.y(), p.y() + table.height

    @staticmethod
    def _shared_coord(a0, a1, b0, b1):
        """R2 — coordinate of a straight link between two overlapping spans.

        When one span is included in the other, the included one imposes its
        middle: it has the least room, and the point is then guaranteed to fall
        inside the wider span. Otherwise the middle of the overlap is used.
        """
        if b0 >= a0 and b1 <= a1:
            return (b0 + b1) / 2
        if a0 >= b0 and a1 <= b1:
            return (a0 + a1) / 2
        return (max(a0, b0) + min(a1, b1)) / 2

    def _straight_candidate(self, ft, tt):
        """Geometric candidate for a 1-segment straight link, or None.

        Returns (from_side, to_side, coord). Only checks feasibility — whether
        the candidate is clean enough to keep is R3.1's job.
        """
        if ft is tt:
            return None  # R7 — a self-reference is never a straight link
        fp, tp = ft.scenePos(), tt.scenePos()
        fx0, fx1 = fp.x(), fp.x() + ft.width
        fy0, fy1 = fp.y(), fp.y() + ft.height
        tx0, tx1 = tp.x(), tp.x() + tt.width
        ty0, ty1 = tp.y(), tp.y() + tt.height

        # Horizontal link needs a vertical overlap
        if min(fy1, ty1) - max(fy0, ty0) >= self.STRAIGHT_MIN_OVERLAP:
            coord = self._shared_coord(fy0, fy1, ty0, ty1)
            if (tx0 + tx1) / 2 > (fx0 + fx1) / 2:
                return 'right', 'left', coord
            return 'left', 'right', coord

        # Vertical link needs a horizontal overlap
        if min(fx1, tx1) - max(fx0, tx0) >= self.STRAIGHT_MIN_OVERLAP:
            coord = self._shared_coord(fx0, fx1, tx0, tx1)
            if (ty0 + ty1) / 2 > (fy0 + fy1) / 2:
                return 'bottom', 'top', coord
            return 'top', 'bottom', coord

        return None

    @staticmethod
    def _l_sides(ft, tt, horizontal_first):
        """R3.2/R3.3 — the two sides of an L path between diagonal tables.

        A diagonal pair admits exactly two orthogonal L paths. Either way the
        target is entered on the side facing the source (R3.3).
        """
        fcx = ft.scenePos().x() + ft.width / 2
        fcy = ft.scenePos().y() + ft.height / 2
        tcx = tt.scenePos().x() + tt.width / 2
        tcy = tt.scenePos().y() + tt.height / 2
        if horizontal_first:
            # leave sideways, arrive on the target's top or bottom
            return ('right' if tcx > fcx else 'left',
                    'top' if tcy > fcy else 'bottom')
        # leave vertically, arrive on the target's left or right
        return ('bottom' if tcy > fcy else 'top',
                'left' if tcx > fcx else 'right')

    def _self_loop_side(self, line, auto_lines):
        """R7 — edge carrying a self-loop: the lateral side facing the fewer
        other tables linked to this one, right on a tie."""
        table = line.from_table
        cx = table.scenePos().x() + table.width / 2
        left = right = 0
        for ln in auto_lines:
            if ln is line or ln.is_self_reference:
                continue
            if ln.from_table is table:
                other = ln.to_table
            elif ln.to_table is table:
                other = ln.from_table
            else:
                continue
            ocx = other.scenePos().x() + other.width / 2
            if ocx < cx:
                left += 1
            else:
                right += 1
        return 'left' if left < right else 'right'

    def _distribution_ok(self, coord, table, side, n_anchors):
        """R3.1 — is `coord` far enough from both ends of the edge?

        Compares the smallest margin to the homogeneous step L/(n+1). Below
        HOMOGENEITY_MIN the anchor is jammed into a corner and the straight
        link is not worth its cost.
        """
        start, end = self._span(table, side)
        step = (end - start) / (n_anchors + 1)
        if step <= 0:
            return False
        return min(coord - start, end - coord) / step >= self.HOMOGENEITY_MIN

    # ------------------------------------------------------------------
    # R1 / R2 / R3 — side assignment
    # ------------------------------------------------------------------

    def _assign_sides(self, auto_lines, forced=None):
        """Choose the form and the two sides of every auto line.

        `forced` holds the links an obstacle pushed onto other sides (R8):
        their sides are taken as given.

        Straight candidates are accepted optimistically, then demoted to an L
        when they would push an anchor into a corner (R3.1). That test needs
        the per-edge anchor count, which itself depends on the chosen sides, so
        the assignment is iterated until it stabilises.

        Returns (line_sides, pin_coord):
          line_sides[id(line)] = (from_side, to_side)
          pin_coord[id(line)]  = imposed coordinate, for straight links only
        """
        from collections import defaultdict

        forced = forced or {}

        # Pairs carrying many composite FKs keep the legacy spread across two
        # sides of the target — see _assign_sides_multi_fk.
        pair_lines = defaultdict(list)
        for ln in auto_lines:
            pair_lines[(id(ln.from_table), id(ln.to_table))].append(ln)
        multi_fk_sides = {}
        simple_lines = []
        for lines in pair_lines.values():
            if len(lines) >= 5 and not lines[0].is_self_reference:
                multi_fk_sides.update(self._assign_sides_multi_fk(lines))
            else:
                simple_lines.extend(lines)

        # Interim R3.2 criterion: a busy source spreads its links sideways
        out_degree = defaultdict(int)
        for ln in auto_lines:
            out_degree[id(ln.from_table)] += 1

        candidate = {id(ln): self._straight_candidate(ln.from_table, ln.to_table)
                     for ln in simple_lines}
        keep_straight = {id(ln): (candidate[id(ln)] is not None
                                  and id(ln) not in forced)
                         for ln in simple_lines}

        loop_side = {id(ln): self._self_loop_side(ln, auto_lines)
                     for ln in simple_lines if ln.is_self_reference}

        def build():
            sides, pins = dict(multi_fk_sides), {}
            for ln in simple_lines:
                if ln.is_self_reference:
                    fs = ts = loop_side[id(ln)]
                elif id(ln) in forced:
                    _, fs, ts = forced[id(ln)]
                elif keep_straight[id(ln)]:
                    fs, ts, coord = candidate[id(ln)]
                    pins[id(ln)] = coord
                else:
                    horizontal_first = (out_degree[id(ln.from_table)]
                                        >= self.LATERAL_SPREAD_MIN)
                    fs, ts = self._l_sides(ln.from_table, ln.to_table,
                                           horizontal_first)
                sides[id(ln)] = (fs, ts)
                ln._from_side, ln._to_side = fs, ts
            for ln in auto_lines:
                if id(ln) in forced and id(ln) in multi_fk_sides:
                    _, fs, ts = forced[id(ln)]
                    sides[id(ln)] = (fs, ts)
                    ln._from_side, ln._to_side = fs, ts
            return sides, pins

        def demote(sides, pins):
            """Drop straight links whose anchor would land in a corner."""
            counts = defaultdict(int)
            for ln in auto_lines:
                fs, ts = sides[id(ln)]
                counts[(id(ln.from_table), fs)] += 1
                counts[(id(ln.to_table), ts)] += 1
            changed = False
            for ln in simple_lines:
                if not keep_straight[id(ln)]:
                    continue
                fs, ts = sides[id(ln)]
                coord = pins[id(ln)]
                if not (self._distribution_ok(coord, ln.from_table, fs,
                                              counts[(id(ln.from_table), fs)])
                        and self._distribution_ok(coord, ln.to_table, ts,
                                                  counts[(id(ln.to_table), ts)])):
                    keep_straight[id(ln)] = False
                    changed = True
            return changed

        for _ in range(4):
            line_sides, pin_coord = build()
            if not demote(line_sides, pin_coord):
                break
        else:
            line_sides, pin_coord = build()

        return line_sides, pin_coord

    def _assign_sides_multi_fk(self, lines):
        """Legacy spread for a pair linked by 5+ separate FK lines.

        Splits the anchors between the target's facing side and an adjacent
        perpendicular side, so a dense bundle does not pile up on one edge.
        Kept unchanged: it only triggers with group_fks disabled.
        """
        import math

        base_from, base_to = lines[0]._auto_sides()
        ft = lines[0].from_table
        tt = lines[0].to_table

        base_horiz = base_to in ('left', 'right')
        ft_cy = ft.scenePos().y() + ft.height / 2
        ft_cx = ft.scenePos().x() + ft.width / 2
        tt_cy = tt.scenePos().y() + tt.height / 2
        tt_cx = tt.scenePos().x() + tt.width / 2

        if base_horiz:
            perp = 'top' if ft_cy < tt_cy else 'bottom'
        else:
            perp = 'left' if ft_cx < tt_cx else 'right'

        base_len = tt.width if base_to in ('top', 'bottom') else tt.height
        perp_len = tt.width if perp in ('top', 'bottom') else tt.height
        perp_ratio = (perp_len / (base_len + perp_len)
                      if (base_len + perp_len) > 0 else 0.5)
        n_perp = max(1, min(len(lines) - 1, math.ceil(len(lines) * perp_ratio)))
        n_base = len(lines) - n_perp

        fs_axis_vert = base_from in ('left', 'right')
        ft_columns = [c.get('name') for c in getattr(ft, 'columns', [])]

        def col_index(ln):
            try:
                return ft_columns.index(ln.from_column)
            except (ValueError, AttributeError):
                return 999

        def target_pos_outer(ln):
            t = ln.to_table
            if fs_axis_vert:
                return t.scenePos().y() + t.height / 2
            return t.scenePos().x() + t.width / 2

        lines_sorted = sorted(
            lines, key=lambda ln: (target_pos_outer(ln), col_index(ln),
                                   ln.fk_name or ''))

        if fs_axis_vert:
            perp_at_end = ft.scenePos().y() < tt.scenePos().y()
        else:
            perp_at_end = ft.scenePos().x() < tt.scenePos().x()

        if perp_at_end:
            base_lines = lines_sorted[:n_base]
            perp_lines = lines_sorted[n_base:]
        else:
            perp_lines = lines_sorted[:len(lines_sorted) - n_base]
            base_lines = lines_sorted[len(lines_sorted) - n_base:]

        sides = {}
        for ln in base_lines:
            ln._from_side, ln._to_side = base_from, base_to
            sides[id(ln)] = (base_from, base_to)
        for ln in perp_lines:
            ln._from_side, ln._to_side = base_from, perp
            sides[id(ln)] = (base_from, perp)
        return sides

    # ------------------------------------------------------------------
    # R2 / R4 / R5 — anchor placement
    # ------------------------------------------------------------------

    def _place_anchors(self, auto_lines, line_sides, pin_coord, forced=None):
        """Place both endpoints of every auto line on their table edges.

        Parallel-sided links (straight / Z) keep the master-slave scheme: the
        busier edge lays its anchors out and the other end matches that
        coordinate. Perpendicular links (L) have their anchors on two different
        axes, so each end is laid out independently on its own edge.

        R12 — an edge accounts for every anchor it carries: the far end of a
        straight link and the anchors of hand-edited lines are not laid out
        here, but they reserve their place (`fixed`) so nothing lands on them.
        """
        from collections import defaultdict
        from . import routing as rt

        forced = forced or {}
        id_to_table = {id(t): t for t in self._table_items.values()}

        # A self-loop has both anchors on one edge: they are laid out as two
        # independent entries of that edge (R7), never as master/slave. So is
        # a link rerouted around an obstacle (R8): its two anchors are free.
        parallel = {}
        for ln in auto_lines:
            fs, ts = line_sides[id(ln)]
            parallel[id(ln)] = (not ln.is_self_reference and
                                id(ln) not in forced and
                                (fs in ('left', 'right')) == (ts in ('left', 'right')))

        counts = defaultdict(int)
        for ln in auto_lines:
            fs, ts = line_sides[id(ln)]
            counts[(id(ln.from_table), fs)] += 1
            counts[(id(ln.to_table), ts)] += 1

        master_is_from = {}
        for ln in auto_lines:
            if not parallel[id(ln)]:
                continue
            fs, ts = line_sides[id(ln)]
            master_is_from[id(ln)] = (counts[(id(ln.from_table), fs)]
                                      >= counts[(id(ln.to_table), ts)])

        # One entry per anchor that the distribution rule has to place
        edge_entries = defaultdict(list)  # (table_id, side) -> [(line, is_from)]
        for ln in auto_lines:
            fs, ts = line_sides[id(ln)]
            if parallel[id(ln)]:
                if master_is_from[id(ln)]:
                    edge_entries[(id(ln.from_table), fs)].append((ln, True))
                else:
                    edge_entries[(id(ln.to_table), ts)].append((ln, False))
            else:
                edge_entries[(id(ln.from_table), fs)].append((ln, True))
                edge_entries[(id(ln.to_table), ts)].append((ln, False))

        # Places reserved on an edge by anchors this pass does not lay out
        # (table_id, side) -> [(coord, (line, is_from))]
        fixed = defaultdict(list)
        for ln in auto_lines:
            if parallel[id(ln)] and id(ln) in pin_coord:
                fs, ts = line_sides[id(ln)]
                if master_is_from[id(ln)]:
                    fixed[(id(ln.to_table), ts)].append((pin_coord[id(ln)], (ln, False)))
                else:
                    fixed[(id(ln.from_table), fs)].append((pin_coord[id(ln)], (ln, True)))
        for ln in self._relationship_lines:
            if not ln._user_modified or len(ln._vertices) < 2:
                continue
            for tbl, v, is_from in ((ln.from_table, ln._vertices[0], True),
                                    (ln.to_table, ln._vertices[-1], False)):
                pt = (v.x(), v.y())
                side = rt.side_at(self._rect(tbl), pt)
                if side is not None:
                    fixed[(id(tbl), side)].append((rt.coord_of(side, pt), (ln, is_from)))

        # Several separate FKs between the same two tables (ungrouped view)
        # follow the same route: rank them, so that both ends agree on who is
        # inside and who is outside of the bundle.
        siblings = defaultdict(list)
        for ln in auto_lines:
            siblings[(id(ln.from_table), id(ln.to_table), line_sides[id(ln)])].append(ln)
        sib_rank = {}
        for group in siblings.values():
            if len(group) > 1:
                for i, ln in enumerate(sorted(group, key=lambda l: l.fk_name or '')):
                    sib_rank[id(ln)] = i

        for (tid, side), entries in edge_entries.items():
            table = id_to_table.get(tid)
            if table is not None:
                self._layout_edge(table, side, entries, pin_coord, line_sides,
                                  fixed.get((tid, side), ()), forced, sib_rank)

        self._place_slaves(auto_lines, line_sides, parallel, master_is_from)

    @staticmethod
    def _rect(table):
        """(x0, y0, x1, y1) of a table in scene coordinates."""
        p = table.scenePos()
        return (p.x(), p.y(), p.x() + table.width, p.y() + table.height)

    # Below this spacing an edge piece is too crowded for the order-based
    # allocation around reserved anchors: the proportional one is used.
    MIN_ANCHOR_STEP = 8

    def _layout_edge(self, table, side, entries, pin_coord, line_sides=None,
                     fixed=(), forced=None, sib_rank=None):
        """R2 + R4 + R5 + R11 — place all the anchors carried by one edge.

        Constrained anchors (straight links, R2) go to their imposed coordinate
        and split the edge into sub-segments; the remaining anchors spread
        homogeneously inside each sub-segment (R4), around the places already
        reserved by `fixed` (R12).

        R11 — the ordering along the edge follows the path, not just the
        direction of the far table. An L bends towards one end of the edge:
        the L's bending the same way are nested, the one with the nearest bend
        outermost, so they never cross each other nor the links going straight
        ahead, which keep the middle of the edge.

        The bend is read on the path itself when it is known — a link rerouted
        around a table (`forced`: an L turned into a Z, a U...) or drawn by
        hand — and deduced from the far table otherwise. The anchors reserved
        by `fixed` take part in that order: a free anchor goes on the side of
        a reserved one where its path does not have to cross it.
        """
        from math import atan2
        from PySide6.QtCore import QPointF as _QPointF

        line_sides = line_sides or {}
        pos = table.scenePos()
        w, h = table.width, table.height
        start, end = self._span(table, side)
        cx, cy = pos.x() + w / 2, pos.y() + h / 2
        lateral = side in ('left', 'right')
        # Coordinate of this edge along its normal
        edge_at = {'left': pos.x(), 'right': pos.x() + w,
                   'top': pos.y(), 'bottom': pos.y() + h}[side]

        def other_end(entry):
            ln, is_from = entry
            return ln.to_table if is_from else ln.from_table

        def angle(entry):
            ot = other_end(entry)
            return atan2(ot.scenePos().y() + ot.height / 2 - cy,
                         ot.scenePos().x() + ot.width / 2 - cx)

        forced = forced or {}
        sib_rank = sib_rank or {}

        def bend_key(entry):
            """Order key read on the actual path, None for a straight one."""
            ln, is_from = entry
            vs = ln._vertices if is_from else ln._vertices[::-1]
            if len(vs) < 3:
                return None
            p1, p2 = vs[1], vs[2]
            along = (p2.y() - p1.y()) if lateral else (p2.x() - p1.x())
            if abs(along) < 1:
                return None
            reach = abs((p1.x() if lateral else p1.y()) - edge_at)
            name = ln.fk_name or ''
            return (0, reach, name) if along < 0 else (2, -reach, name)

        def order_key(entry):
            ln, is_from = entry
            if (id(ln) in forced or ln._user_modified) and not ln.is_self_reference:
                key = bend_key(entry)
                if key is not None:
                    return key
            ot = other_end(entry)
            ocx = ot.scenePos().x() + ot.width / 2
            ocy = ot.scenePos().y() + ot.height / 2
            sides = line_sides.get(id(ln))
            far_side = None
            if sides and not ln.is_self_reference:
                far_side = sides[1] if is_from else sides[0]
            name = ln.fk_name or ''
            # An L whose far end sits on a perpendicular side bends along this
            # edge: towards its start when the far side is 'bottom' / 'right'
            # (the far table lies before us), towards its end otherwise.
            if far_side is not None and (far_side in ('left', 'right')) != lateral:
                far_c = ocx if lateral else ocy
                reach = abs(far_c - edge_at)
                if is_from and id(ln) in sib_rank:
                    # FKs of one pair tie on `reach`. On the far edge they
                    # are laid out by name; the real bend of each one stands
                    # at its far anchor, so their order here follows from it
                    # — the sibling entering nearest must bend nearest.
                    reach += (1 if far_c > edge_at else -1) * sib_rank[id(ln)] * 0.01
                if far_side in ('bottom', 'right'):
                    return (0, reach, name)
                return (2, -reach, name)
            if lateral:
                return (1, ocy, name)
            return (1, angle(entry) if side == 'top' else -angle(entry), name)

        entries.sort(key=order_key)

        def set_pos(entry, coord):
            ln, is_from = entry
            vidx = 0 if is_from else -1
            if side == 'left':
                ln._vertices[vidx] = _QPointF(pos.x(), coord)
            elif side == 'right':
                ln._vertices[vidx] = _QPointF(pos.x() + w, coord)
            elif side == 'top':
                ln._vertices[vidx] = _QPointF(coord, pos.y())
            else:
                ln._vertices[vidx] = _QPointF(coord, pos.y() + h)

        CORNER_MARGIN = 10
        pinned = {}
        for e in entries:
            c = pin_coord.get(id(e[0]))
            if c is not None and (start + CORNER_MARGIN) < c < (end - CORNER_MARGIN):
                pinned[id(e[0])] = c

        # Sub-segments delimited by the constrained anchors
        segments, seg_start, current = [], start, []
        for e in entries:
            if id(e[0]) in pinned:
                segments.append((seg_start, pinned[id(e[0])], current))
                current, seg_start = [], pinned[id(e[0])]
            else:
                current.append(e)
        segments.append((seg_start, end, current))

        for e in entries:
            if id(e[0]) in pinned:
                set_pos(e, pinned[id(e[0])])

        for s_start, s_end, s_entries in segments:
            m = len(s_entries)
            if m == 0:
                continue
            # R12 — reserved places cut the sub-segment further; its anchors
            # are shared between the pieces in proportion to their length.
            cut_items = sorted(((c, order_key(e)) for c, e in fixed
                                if s_start + 1 < c < s_end - 1), key=lambda t: t[0])
            cuts = [c for c, _ in cut_items]
            bounds = [s_start] + cuts + [s_end]
            pieces = [(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1)]
            # Each anchor goes after the reserved anchors that come before it
            # in the order of the edge, so its path does not cross theirs...
            alloc, idx = [0] * len(pieces), 0
            for e in s_entries:
                k = order_key(e)
                idx = max(idx, sum(1 for _, ck in cut_items if ck < k))
                alloc[idx] += 1
            if any(n and (b - a) / (n + 1) < self.MIN_ANCHOR_STEP
                   for (a, b), n in zip(pieces, alloc)):
                # ... unless a piece gets too crowded: then they are shared
                # between the pieces in proportion to their length.
                total = (s_end - s_start) or 1.0
                shares = [m * (b - a) / total for a, b in pieces]
                alloc = [int(s) for s in shares]
                by_remainder = sorted(range(len(pieces)),
                                      key=lambda i: shares[i] - alloc[i], reverse=True)
                for i in by_remainder[:m - sum(alloc)]:
                    alloc[i] += 1
            k = 0
            for (a, b), n in zip(pieces, alloc):
                step = (b - a) / (n + 1)
                for j in range(n):
                    set_pos(s_entries[k], a + step * (j + 1))
                    k += 1

    def _place_slaves(self, auto_lines, line_sides, parallel, master_is_from):
        """Parallel links only — the non-master end matches its master's
        coordinate, clamped inside its own edge so it never lands on a corner."""
        from PySide6.QtCore import QPointF as _QPointF

        SLAVE_CORNER_MARGIN = 5
        for ln in auto_lines:
            if not parallel[id(ln)]:
                continue
            fs, ts = line_sides[id(ln)]
            if master_is_from[id(ln)]:
                master = ln._vertices[0]
                table, side, vidx = ln.to_table, ts, -1
            else:
                master = ln._vertices[-1]
                table, side, vidx = ln.from_table, fs, 0

            p = table.scenePos()
            w, h = table.width, table.height
            if side in ('top', 'bottom'):
                x = max(p.x() + SLAVE_CORNER_MARGIN,
                        min(p.x() + w - SLAVE_CORNER_MARGIN, master.x()))
                y = p.y() if side == 'top' else p.y() + h
            else:
                y = max(p.y() + SLAVE_CORNER_MARGIN,
                        min(p.y() + h - SLAVE_CORNER_MARGIN, master.y()))
                x = p.x() if side == 'left' else p.x() + w
            ln._vertices[vidx] = _QPointF(x, y)

    # ------------------------------------------------------------------
    # Path regeneration
    # ------------------------------------------------------------------

    def _rebuild_all(self, auto_lines, line_sides, forced=None):
        """Regenerate intermediate vertices and repaint every auto line.

        Z-paths sharing the same pair and sides get their middle segment
        staggered so they do not overlap. Links rerouted around an obstacle
        are skipped: _resolve_obstacles draws them.
        """
        from collections import defaultdict

        forced = forced or {}
        zpath_groups = defaultdict(list)
        for ln in auto_lines:
            if id(ln) in forced:
                continue
            fs, ts = line_sides[id(ln)]
            if (fs in ('left', 'right')) == (ts in ('left', 'right')):
                zpath_groups[(id(ln.from_table), id(ln.to_table), fs, ts)].append(ln)

        mid_ratio = {}
        for group in zpath_groups.values():
            n = len(group)
            fs = line_sides[id(group[0])][0]
            if fs in ('left', 'right'):
                group.sort(key=lambda ln: ln._vertices[0].y())
            else:
                group.sort(key=lambda ln: ln._vertices[0].x())

            if n == 1:
                mid_ratio[id(group[0])] = 0.5
                continue

            ft, tt = group[0].from_table, group[0].to_table
            if fs in ('left', 'right'):
                source_before = ((ft.scenePos().y() + ft.height / 2)
                                 < (tt.scenePos().y() + tt.height / 2))
            else:
                source_before = ((ft.scenePos().x() + ft.width / 2)
                                 < (tt.scenePos().x() + tt.width / 2))

            for i, ln in enumerate(group):
                # 0.2 → mid segment near the source, 0.8 → near the target
                mid_ratio[id(ln)] = (0.8 - i * 0.6 / (n - 1)) if source_before \
                    else (0.2 + i * 0.6 / (n - 1))

        for ln in auto_lines:
            if id(ln) in forced:
                continue
            if len(ln._vertices) == 2 and not ln.is_self_reference:
                a, b = ln._vertices[0], ln._vertices[1]
                if abs(a.x() - b.x()) < 1 or abs(a.y() - b.y()) < 1:
                    ln._rebuild_path()
                    continue
            ln.rebuild_intermediates(mid_ratio=mid_ratio.get(id(ln), 0.5))
            ln._rebuild_path()

    # ------------------------------------------------------------------
    # R8 / R9 / R10 — obstacle avoidance
    # ------------------------------------------------------------------

    def _resolve_obstacles(self, auto_lines, line_sides, forced, deadline=None):
        """Reroute every auto line whose path runs through a table.

        The default routing above ignores the other tables. Here each dirty
        path is replaced by the cheapest clean one (routing.find_route):
        sliding its anchors into a free corridor, taking the other L, a Z, or
        a U going around. A line left without any clean path is flagged
        `_blocked` and drawn dashed — moving a table is then the user's call.

        Returns True when a link changed sides, i.e. the anchor distribution
        of the edges involved has to be redone.
        """
        import time
        from PySide6.QtCore import QPointF as _QPointF
        from . import routing as rt

        rects = {id(t): self._rect(t) for t in self._table_items.values()}

        def pts(ln):
            return [(v.x(), v.y()) for v in ln._vertices]

        paths = {id(ln): pts(ln) for ln in self._relationship_lines
                 if len(ln._vertices) >= 2}

        def anchors_in_use(skip):
            """(table_id, side) -> coordinates held by the other links."""
            used = {}
            for ln in self._relationship_lines:
                if ln is skip or id(ln) not in paths:
                    continue
                p = paths[id(ln)]
                for tbl, pt in ((ln.from_table, p[0]), (ln.to_table, p[-1])):
                    side = rt.side_at(rects[id(tbl)], pt)
                    if side is not None:
                        used.setdefault((id(tbl), side), []).append(
                            rt.coord_of(side, pt))
            return used

        sides_changed = False
        for ln in auto_lines:
            if ln.is_self_reference or id(ln) not in paths:
                continue
            fr, tr = rects[id(ln.from_table)], rects[id(ln.to_table)]
            others = [r for tid, r in rects.items()
                      if tid not in (id(ln.from_table), id(ln.to_table))]
            fs, ts = line_sides[id(ln)]
            path = paths[id(ln)]
            was_forced = id(ln) in forced

            if not was_forced and rt.is_clean(path, fs, ts, fr, tr, others):
                continue

            used = anchors_in_use(ln)
            taken = {}
            for side in rt.SIDES:
                taken[('f', side)] = used.get((id(ln.from_table), side), ())
                taken[('t', side)] = used.get((id(ln.to_table), side), ())
            prefer = {('f', fs): rt.coord_of(fs, path[0]),
                      ('t', ts): rt.coord_of(ts, path[-1])}
            other_paths = [p for lid, p in paths.items() if lid != id(ln)]

            if len(path) == 2 and not was_forced:
                # A straight link stays straight if it can be aimed elsewhere
                forms = [rt.FORM_STRAIGHT, rt.FORM_L, rt.FORM_Z, rt.FORM_U]
            else:
                # An L was preferred to a straight link on purpose (R3.1):
                # the straight link only comes back as a last resort.
                forms = [rt.FORM_L, rt.FORM_Z, rt.FORM_U, rt.FORM_STRAIGHT]

            def search(allowed, only=None):
                """Best route, first keeping clear of the anchors in use, then
                ignoring them: a better form whose anchor lands close to
                another one is worth taking, since changing sides triggers a
                new distribution of the edge, which spaces them out."""
                best = None
                for tk in (taken, {}):
                    for pad in (rt.CLEARANCE, rt.TOUCH):
                        r = rt.find_route(fr, tr, others, prefer, tk, other_paths,
                                          allowed, only=only, pad=pad,
                                          explored=explored)
                        if r is not None:
                            if best is None or r[0] < best[0]:
                                best = r
                            break
                    if best is not None and best[0] == 0:
                        break
                if best is None or allowed.index(best[1]) + 1 >= len(allowed):
                    return best
                # A path squeezed between tables at the bare clearance is
                # legal but reads badly. One form further down the hierarchy
                # is worth taking when it keeps a comfortable distance (GAP)
                # from every table it passes.
                roomy = rt.find_route(fr, tr, others, prefer, {}, other_paths,
                                      allowed, only=only, pad=rt.GAP,
                                      explored=explored)
                if (roomy is not None and roomy[1] != best[1]
                        and roomy[1] != rt.FORM_U  # a U is a detour, never an upgrade
                        and roomy[0] <= best[0] + 1
                        and rt.hits_any(best[4], [rt.grow(r, rt.GAP) for r in others])):
                    return roomy
                return best

            # The answer only depends on the two tables, the default path and
            # the tables the search looked at: those standing between the two
            # ends, plus — only if a U had to be tried — those within its
            # reach. While a table is dragged, the links it does not concern
            # are served from the previous mouse move.
            box = (min(fr[0], tr[0]), min(fr[1], tr[1]),
                   max(fr[2], tr[2]), max(fr[3], tr[3]))

            def tables_in(b):
                return tuple(r for r in others
                             if r[0] < b[2] and r[2] > b[0]
                             and r[1] < b[3] and r[3] > b[1])

            key = (fr, tr, tuple(path), fs, ts, forced.get(id(ln)),
                   tables_in(rt.grow(box, rt.CLEARANCE)))
            memo = self._route_cache.setdefault(id(ln), {})
            cached = memo.get(key)
            if cached is not None and (cached[1] is None or cached[1] ==
                                       tables_in(rt.grow(box, rt.U_REACH))):
                result = cached[0]
            elif (deadline is not None and not was_forced
                  and time.perf_counter() > deadline):
                # Out of time for this mouse move: the link keeps its plain
                # path for now, _settle_routing() will come back to it.
                self._route_incomplete = True
                continue
            else:
                explored = set()
                result = None
                if was_forced:
                    form, ffs, fts = forced[id(ln)]
                    result = search([form], only=(ffs, fts))
                if result is None:
                    result = search(forms)
                if len(memo) >= 8:
                    memo.clear()
                far = (tables_in(rt.grow(box, rt.U_REACH))
                       if rt.FORM_U in explored else None)
                memo[key] = (result, far)
            if result is None:
                if was_forced:
                    # Its custom geometry is gone: fall back to a plain path
                    del forced[id(ln)]
                    sides_changed = True
                    ln._from_side = ln._to_side = None
                    ln._init_vertices()
                    ln._rebuild_path()
                    paths[id(ln)] = pts(ln)
                ln._blocked = True
                continue

            _, form, nfs, nts, new_path = result
            ln._vertices = [_QPointF(x, y) for x, y in new_path]
            ln._from_side, ln._to_side = nfs, nts
            ln._rebuild_path()
            paths[id(ln)] = new_path
            line_sides[id(ln)] = (nfs, nts)
            if (nfs, nts) != (fs, ts) and forced.get(id(ln)) != (form, nfs, nts):
                forced[id(ln)] = (form, nfs, nts)
                sides_changed = True
        return sides_changed


    def auto_layout(self):
        """Arrange tables in a grid layout."""
        tables = list(self._table_items.values())
        if not tables:
            return

        # Simple grid layout
        cols = max(1, int(len(tables) ** 0.5))
        spacing_x = 300
        spacing_y = 350

        for i, item in enumerate(tables):
            row = i // cols
            col = i % cols
            item.setPos(col * spacing_x + 50, row * spacing_y + 50)

    def get_table_positions(self) -> Dict[str, tuple]:
        """Get current positions of all tables.

        Returns:
            Dict mapping table_name -> (x, y)
        """
        return {
            name: (item.scenePos().x(), item.scenePos().y())
            for name, item in self._table_items.items()
        }

    def get_table_item(self, table_name: str) -> Optional[ERTableItem]:
        """Get a table item by name."""
        return self._table_items.get(table_name)

    def unfreeze_all_tables(self):
        """Safety reset — ensure all tables are movable (fixes stuck state after drag bug).

        Does nothing on a read-only scene: the view calls this on every mouse
        press, which would otherwise undo set_read_only() on the first click.
        """
        if self._read_only:
            return
        for item in self._table_items.values():
            item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)

    def get_fk_midpoints(self) -> list:
        """Get all waypoints for all FK lines that have been manually adjusted.

        Returns:
            List of dicts (one per waypoint, with seq for ordering).
        """
        midpoints = []
        for line in self._relationship_lines:
            wps = line.get_waypoints()
            for i, wp in enumerate(wps):
                midpoints.append({
                    'from_table': line.from_table.table_name,
                    'from_column': line.from_column,
                    'to_table': line.to_table.table_name,
                    'to_column': line.to_column,
                    'mid_x': wp.x(),
                    'mid_y': wp.y(),
                    'seq': i,
                })
        return midpoints

    def set_fk_midpoint(self, from_table: str, from_column: str,
                        to_table: str, to_column: str,
                        mid_x: float, mid_y: float, seq: int = 0):
        """Record a saved waypoint (at position seq) of a FK line.

        Nothing is drawn yet: a chain only makes sense as a whole, and
        replaying it one waypoint at a time let a truncated chain be accepted
        as if the user had drawn it. Call apply_fk_midpoints() once every
        waypoint is recorded.
        """
        from PySide6.QtCore import QPointF
        for line in self._relationship_lines:
            if (line.from_table.table_name == from_table and
                line.from_column == from_column and
                line.to_table.table_name == to_table and
                line.to_column == to_column):
                if not getattr(line, '_pending_waypoints', None):
                    line._pending_waypoints = []
                while len(line._pending_waypoints) <= seq:
                    line._pending_waypoints.append(None)
                line._pending_waypoints[seq] = QPointF(mid_x, mid_y)
                return

    def apply_fk_midpoints(self):
        """Restore the recorded waypoint chains, then route the remaining auto
        lines around the anchors the restored ones occupy."""
        restored = False
        for line in self._relationship_lines:
            pending = getattr(line, '_pending_waypoints', None)
            if not pending:
                continue
            line._pending_waypoints = []
            if any(p is None for p in pending):
                continue  # a hole in the sequence: the chain is not trustworthy
            line.set_waypoints(pending)
            restored = restored or line._user_modified
        if restored:
            self._compute_line_offsets()
        self.refresh_manual_baselines()

    def reset_line_routing(self, line):
        """Clear manual geometry/overrides for one FK line and let auto-layout redo it."""
        line._user_modified = False
        line._from_side = None
        line._to_side = None
        if hasattr(line, '_pending_waypoints'):
            line._pending_waypoints = []
        line._init_vertices()
        self._compute_line_offsets()
        for ln in self._relationship_lines:
            ln._rebuild_path()

    def reset_all_routing(self):
        """Clear manual geometry/overrides on EVERY FK line and rerun the full
        auto-layout. Table positions, sizes and visual groups are untouched."""
        for line in self._relationship_lines:
            line._user_modified = False
            line._from_side = None
            line._to_side = None
            if hasattr(line, '_pending_waypoints'):
                line._pending_waypoints = []
            line._init_vertices()
        self._compute_line_offsets()
        for line in self._relationship_lines:
            line._rebuild_path()

    def set_show_fk_names(self, show: bool):
        """Show or hide FK names on all relationship lines."""
        for line in self._relationship_lines:
            line.set_show_label(show)

    def set_group_fks(self, group: bool):
        """Toggle grouping of multiple FKs between same pair of tables."""
        self._group_fks = group

    def apply_theme(self):
        """Re-read the ER palette and restyle every item in place.

        The scene background and the table stylesheets are set at construction,
        so nothing repaints them on its own. Reloading the diagram would work
        for the editing view, but a preview rendered in another container cannot
        be reloaded — hence an in-place refresh, with no database access.
        """
        from ...core.theme_bridge import ThemeBridge
        palette = ThemeBridge.get_instance().get_er_diagram_colors()
        self.setBackgroundBrush(QColor(palette["scene_bg"]))

        for item in self._table_items.values():
            item.apply_theme()
        for line in self._relationship_lines:
            line.apply_theme()
        for group in self._group_items.values():
            group.update()

        self.update()

    def set_read_only(self, read_only: bool):
        """Freeze every item so the diagram can be shown outside the editor
        without pretending to be editable. Hover popups keep working."""
        self._read_only = read_only
        for item in self._table_items.values():
            item.set_read_only(read_only)
        for line in self._relationship_lines:
            line.set_read_only(read_only)
        for group in self._group_items.values():
            group.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, not read_only)
            group.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, not read_only)

    def set_show_column_types(self, show: bool):
        """Show or hide column types in all tables."""
        for item in self._table_items.values():
            item.set_show_types(show)

    def clear_all(self):
        """Remove all items from the scene."""
        self._table_items.clear()
        self._relationship_lines.clear()
        self._group_items.clear()
        self._route_cache.clear()
        self._last_route_sig = None
        self._route_incomplete = False
        self._settle_timer.stop()
        self._manual_timer.stop()
        self._manual_moved = {}
        self.clear()

    # ------------------------------------------------------------------
    # Groups (visual frames around tables)
    # ------------------------------------------------------------------
    def add_group(self, group_id: str, name: str, x: float, y: float,
                  width: float, height: float, color: str = "#B3E5FC") -> ERGroupItem:
        """Add a visual group frame to the scene."""
        if group_id in self._group_items:
            return self._group_items[group_id]
        item = ERGroupItem(group_id, name, x, y, width, height, color)
        item.signals.geometry_changed.connect(self.group_geometry_changed.emit)
        self.addItem(item)
        self._group_items[group_id] = item
        return item

    def remove_group(self, group_id: str):
        """Remove a visual group (tables inside stay in place)."""
        item = self._group_items.pop(group_id, None)
        if item is not None:
            self.removeItem(item)

    def get_groups(self) -> list:
        """Return list of (id, name, x, y, w, h, color) tuples for all groups."""
        result = []
        for gid, item in self._group_items.items():
            result.append((gid, item.name, item.pos().x(), item.pos().y(),
                           item.width, item.height, item.color))
        return result

    def get_group_item(self, group_id: str) -> Optional[ERGroupItem]:
        return self._group_items.get(group_id)

    def update_group(self, group_id: str, name: Optional[str] = None,
                     color: Optional[str] = None):
        """Update a group's name and/or color in place."""
        item = self._group_items.get(group_id)
        if item is None:
            return
        if name is not None:
            item.name = name
        if color is not None:
            item.color = color
        item.update()
