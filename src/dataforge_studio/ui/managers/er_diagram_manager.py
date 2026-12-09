"""
ER Diagram Manager - Main widget for viewing and managing ER diagrams.

Layout:
- Left: List of saved diagrams
- Right: QGraphicsView displaying the active diagram
"""

from typing import Optional, Dict, List, Any
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QSplitter, QGraphicsView,
    QTreeWidget, QTreeWidgetItem, QPushButton, QFileDialog, QLabel,
    QComboBox, QMessageBox
)
from PySide6.QtCore import Qt, Signal, QPointF
from PySide6.QtGui import QWheelEvent, QKeyEvent, QAction, QKeySequence

from ..widgets.toolbar_builder import ToolbarBuilder
from ..widgets.dialog_helper import DialogHelper
from ..core.i18n_bridge import tr
from ...database.config_db import get_config_db
from ...database.models import ERDiagram, ERDiagramTable
from ...database.schema_loaders import SchemaLoaderFactory, ForeignKeyInfo, PrimaryKeyInfo

from .er_diagram.scene import ERDiagramScene
from .er_diagram.dialogs import NewDiagramDialog, TablePickerDialog
from .er_diagram.export import export_to_png, export_to_svg
from .er_diagram.hover_overlay import FKHoverOverlay

import logging
logger = logging.getLogger(__name__)

# Tree item data roles: UserRole holds the diagram id (diagram nodes only),
# the two below identify the source of any node (connection / database /
# diagram) so "New Diagram" can start from whatever is selected.
_CONN_ROLE = Qt.ItemDataRole.UserRole + 1
_DB_ROLE = Qt.ItemDataRole.UserRole + 2


class ZoomableGraphicsView(QGraphicsView):
    """QGraphicsView with mouse wheel zoom and delete support."""

    delete_requested = Signal(list)  # list of table_name strings

    def wheelEvent(self, event: QWheelEvent):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            factor = 1.15
            if event.angleDelta().y() > 0:
                self.scale(factor, factor)
            else:
                self.scale(1 / factor, 1 / factor)
            event.accept()
        else:
            # Plain wheel → forward to scene (scrolls table columns or pans view)
            super().wheelEvent(event)

    def keyPressEvent(self, event: QKeyEvent):
        if event.matches(QKeySequence.StandardKey.Undo):
            mgr = self._editing_manager()
            if mgr is not None:
                mgr.undo()
                event.accept()
                return
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            from .er_diagram.table_item import ERTableItem
            from .er_diagram.group_item import ERGroupItem
            selected = self.scene().selectedItems() if self.scene() else []
            names = [item.table_name for item in selected
                     if isinstance(item, ERTableItem)]
            if names:
                self.delete_requested.emit(names)
                event.accept()
                return
            groups = [item for item in selected if isinstance(item, ERGroupItem)]
            mgr = self._editing_manager()
            if groups and mgr is not None:
                for g in groups:
                    mgr.ask_delete_group(g.group_id)
                event.accept()
                return
        super().keyPressEvent(event)

    def _editing_manager(self):
        """The manager, when this view is its editing view (not a preview)."""
        mgr = self._find_manager()
        if mgr is not None and getattr(mgr, '_view', None) is self:
            return mgr
        return None

    def mousePressEvent(self, event):
        """Pan on empty canvas + unfreeze safety net."""
        if self.scene() and hasattr(self.scene(), 'unfreeze_all_tables'):
            self.scene().unfreeze_all_tables()
        # Start pan if clicking on empty canvas (no item under cursor)
        if event.button() == Qt.MouseButton.LeftButton and not self.itemAt(event.pos()):
            self._panning = True
            self._pan_start = event.pos()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if getattr(self, '_panning', False):
            delta = event.pos() - self._pan_start
            self._pan_start = event.pos()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if getattr(self, '_panning', False):
            self._panning = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event):
        from PySide6.QtWidgets import QMenu
        from .er_diagram.table_item import ERTableItem
        from .er_diagram.relationship_line import ERRelationshipLine, _DragPoint
        from .er_diagram.group_item import ERGroupItem
        item = self.itemAt(event.pos())

        # Right-click on a visual group → rename / change color / delete
        group_hit = item
        while group_hit and not isinstance(group_hit, (ERGroupItem, ERTableItem,
                                                       ERRelationshipLine, _DragPoint)):
            group_hit = group_hit.parentItem()
        if isinstance(group_hit, ERGroupItem):
            menu = QMenu(self)
            rename_action = QAction(tr("er_rename_group"), self)
            rename_action.triggered.connect(lambda: self._rename_group(group_hit))
            menu.addAction(rename_action)
            color_menu = menu.addMenu(tr("er_change_color"))
            for preset in ERGroupItem.PRESETS:
                act = QAction(preset, self)
                act.triggered.connect(lambda _=False, p=preset, g=group_hit: self._change_group_color(g, p))
                color_menu.addAction(act)
            menu.addSeparator()
            del_action = QAction(tr("er_delete_group"), self)
            del_action.triggered.connect(lambda: self._delete_group(group_hit))
            menu.addAction(del_action)
            n_inside = len(group_hit._tables_inside())
            if n_inside and self._editing_manager() is not None:
                del_all = QAction(tr("er_delete_group_with_tables", count=n_inside), self)
                del_all.triggered.connect(
                    lambda: self._delete_group(group_hit, with_tables=True))
                menu.addAction(del_all)
            menu.exec(event.globalPos())
            event.accept()
            return

        # Right-click on drag point → delete / split segment
        if isinstance(item, _DragPoint):
            line = item._parent_line
            seg_idx = item._seg_index
            n_segs = len(line._vertices) - 1
            menu = QMenu(self)
            split_action = QAction(tr("er_split_segment"), self)
            split_action.triggered.connect(lambda: self._split_segment(line, seg_idx))
            menu.addAction(split_action)
            if n_segs > 1:
                del_action = QAction(tr("er_delete_segment"), self)
                del_action.triggered.connect(lambda: self._delete_segment(line, seg_idx))
                menu.addAction(del_action)
            menu.exec(event.globalPos())
            event.accept()
            return

        # Right-click on FK line → delete segment (find closest segment)
        orig = item
        while item and not isinstance(item, (ERTableItem, ERRelationshipLine)):
            item = item.parentItem()
        if isinstance(item, ERRelationshipLine):
            scene_pos = self.mapToScene(event.pos())
            seg_idx = self._find_closest_segment(item, scene_pos)
            n_segs = len(item._vertices) - 1
            menu = QMenu(self)
            split_action = QAction(tr("er_split_segment"), self)
            split_action.triggered.connect(lambda: self._split_segment(item, seg_idx))
            menu.addAction(split_action)
            if n_segs > 1:
                del_action = QAction(tr("er_delete_segment"), self)
                del_action.triggered.connect(lambda: self._delete_segment(item, seg_idx))
                menu.addAction(del_action)
            if item._user_modified:
                menu.addSeparator()
                reset_action = QAction(tr("er_reset_link"), self)
                reset_action.triggered.connect(lambda: self._reset_link(item))
                menu.addAction(reset_action)
            menu.exec(event.globalPos())
            event.accept()
            return

        if isinstance(orig, ERTableItem) or (item and isinstance(item, ERTableItem)):
            tbl = orig if isinstance(orig, ERTableItem) else item
            # Walk up to find ERTableItem
            while tbl and not isinstance(tbl, ERTableItem):
                tbl = tbl.parentItem()
            if isinstance(tbl, ERTableItem):
                menu = QMenu(self)
                mgr = self._find_manager()
                if mgr is not None and getattr(mgr, '_view', None) is self:
                    add_refs = QAction(tr("er_add_referenced_tables"), self)
                    add_refs.triggered.connect(
                        lambda: mgr._add_referenced_tables(tbl.table_name))
                    menu.addAction(add_refs)
                    menu.addSeparator()
                action = QAction(tr("er_remove_table"), self)
                action.triggered.connect(lambda: self.delete_requested.emit([tbl.table_name]))
                menu.addAction(action)
                menu.exec(event.globalPos())
                event.accept()
                return

        # Right-click on the empty canvas → diagram-level actions
        mgr = self._editing_manager()
        if orig is None and mgr is not None and mgr._current_diagram and mgr._scene:
            at = self.mapToScene(event.pos())
            menu = QMenu(self)
            add_group = QAction(tr("er_add_group"), self)
            add_group.triggered.connect(lambda: mgr._add_group(at=at))
            menu.addAction(add_group)
            if mgr.can_undo():
                menu.addSeparator()
                undo = QAction(tr("er_undo"), self)
                undo.setShortcut(QKeySequence.StandardKey.Undo)
                undo.triggered.connect(mgr.undo)
                menu.addAction(undo)
            menu.exec(event.globalPos())
            event.accept()
            return
        super().contextMenuEvent(event)

    def _find_closest_segment(self, line, scene_pos):
        """Find the segment index closest to a scene position."""
        import math
        best_idx, best_dist = 0, float('inf')
        for i in range(len(line._vertices) - 1):
            a, b = line._vertices[i], line._vertices[i + 1]
            mid = QPointF((a.x() + b.x()) / 2, (a.y() + b.y()) / 2)
            dist = math.sqrt((mid.x() - scene_pos.x()) ** 2 + (mid.y() - scene_pos.y()) ** 2)
            if dist < best_dist:
                best_dist = dist
                best_idx = i
        return best_idx

    def _split_segment(self, line, seg_idx):
        """Divide a segment.

        - Single segment path: insert an L-corner (no side change).
        - Anchor segment (first/last of a multi-segment path): shift the anchor along
          the same edge and insert a jog (2 new vertices). The anchor SIDE is preserved.
        - Intermediate segment: inserts a midpoint vertex (collinear — user then drags).
        """
        verts = line._vertices
        n_segs = len(verts) - 1
        if seg_idx >= n_segs:
            return

        line._user_modified = True
        is_from_anchor = (seg_idx == 0)
        is_to_anchor = (seg_idx == n_segs - 1)

        if n_segs == 1:
            # Single segment (both from + to anchor): insert one L-corner, no side change
            a, b = verts[0], verts[1]
            from_side, _ = line._get_sides()
            if from_side in ('left', 'right'):
                corner = QPointF(b.x(), a.y())
            else:
                corner = QPointF(a.x(), b.y())
            verts.insert(1, corner)
        elif is_from_anchor:
            self._jog_anchor_segment(line, is_from=True)
        elif is_to_anchor:
            self._jog_anchor_segment(line, is_from=False)
        else:
            # Intermediate: midpoint insertion (collinear)
            a, b = verts[seg_idx], verts[seg_idx + 1]
            mid = QPointF((a.x() + b.x()) / 2, (a.y() + b.y()) / 2)
            verts.insert(seg_idx + 1, mid)

        line._rebuild_path()
        line.notify_routing_changed()

    def _jog_anchor_segment(self, line, is_from: bool):
        """Divide an anchor segment while preserving the anchor side.

        Shifts the anchor point along its edge and inserts a jog (two new vertices)
        so the path now takes a small detour: anchor' → perpendicular hop → back to
        the original segment axis → continues to the rest of the path.
        """
        verts = line._vertices
        table = line.from_table if is_from else line.to_table
        anchor_idx = 0 if is_from else len(verts) - 1
        next_idx = 1 if is_from else len(verts) - 2

        anchor_pt = verts[anchor_idx]
        next_pt = verts[next_idx]

        # Detect current anchor side from position on table bounds
        tpos = table.scenePos()
        tw, th = table.width, table.height
        if abs(anchor_pt.x() - tpos.x()) < 2:
            side = 'left'
        elif abs(anchor_pt.x() - (tpos.x() + tw)) < 2:
            side = 'right'
        elif abs(anchor_pt.y() - tpos.y()) < 2:
            side = 'top'
        else:
            side = 'bottom'

        SHIFT = 30  # px: jog amplitude along the edge

        if side in ('top', 'bottom'):
            # Anchor slides along X. Original segment is vertical (same X as next_pt).
            # Shift anchor right if there is room; otherwise shift left.
            edge_left = tpos.x() + 4
            edge_right = tpos.x() + tw - 4
            new_x = anchor_pt.x() + SHIFT
            if new_x > edge_right:
                new_x = anchor_pt.x() - SHIFT
            new_x = max(edge_left, min(edge_right, new_x))
            new_anchor = QPointF(new_x, anchor_pt.y())

            # Jog height: halfway between anchor and next_pt along Y
            mid_y = (anchor_pt.y() + next_pt.y()) / 2
            jog1 = QPointF(new_x, mid_y)          # vertical from anchor to jog level
            jog2 = QPointF(next_pt.x(), mid_y)    # horizontal back to original X
        else:
            # side in ('left', 'right') — anchor slides along Y; original segment horizontal
            edge_top = tpos.y() + 4
            edge_bot = tpos.y() + th - 4
            new_y = anchor_pt.y() + SHIFT
            if new_y > edge_bot:
                new_y = anchor_pt.y() - SHIFT
            new_y = max(edge_top, min(edge_bot, new_y))
            new_anchor = QPointF(anchor_pt.x(), new_y)

            mid_x = (anchor_pt.x() + next_pt.x()) / 2
            jog1 = QPointF(mid_x, new_y)
            jog2 = QPointF(mid_x, next_pt.y())

        if is_from:
            verts[0] = new_anchor
            verts.insert(1, jog2)
            verts.insert(1, jog1)
        else:
            verts[-1] = new_anchor
            verts.insert(-1, jog1)
            verts.insert(-1, jog2)

    def _split_anchor(self, line, is_from: bool):
        """Change the anchor side to perpendicular, creating an L-bend."""
        verts = line._vertices
        table = line.from_table if is_from else line.to_table
        anchor_idx = 0 if is_from else len(verts) - 1
        other_idx = 1 if is_from else len(verts) - 2

        anchor_pt = verts[anchor_idx]
        other_pt = verts[other_idx]

        # Detect current side from anchor point position
        tpos = table.scenePos()
        tw, th = table.width, table.height
        if abs(anchor_pt.x() - tpos.x()) < 2:
            current_side = 'left'
        elif abs(anchor_pt.x() - (tpos.x() + tw)) < 2:
            current_side = 'right'
        elif abs(anchor_pt.y() - tpos.y()) < 2:
            current_side = 'top'
        else:
            current_side = 'bottom'

        # Choose a perpendicular side based on other_pt position relative to table center
        cx, cy = tpos.x() + tw / 2, tpos.y() + th / 2
        if current_side in ('left', 'right'):
            new_side = 'top' if other_pt.y() < cy else 'bottom'
        else:
            new_side = 'left' if other_pt.x() < cx else 'right'

        # Compute new anchor point on the new side
        new_anchor = table.get_connection_point(new_side)

        # Single corner: orthogonal bend between new_anchor and other_pt
        if new_side in ('top', 'bottom'):
            corner = QPointF(new_anchor.x(), other_pt.y())
        else:
            corner = QPointF(other_pt.x(), new_anchor.y())

        if is_from:
            line._from_side = new_side
            verts[0] = new_anchor
            verts.insert(1, corner)
        else:
            line._to_side = new_side
            verts[-1] = new_anchor
            verts.insert(-1, corner)

        # Push corner if the resulting segment overlaps any table edge
        self._offset_corner_from_obstacles(line, is_from)

    def _offset_corner_from_obstacles(self, line, is_from: bool):
        """Push the L-bend corner away if any resulting segment overlaps a table's edge zone."""
        verts = line._vertices
        if len(verts) < 4:
            return
        scene = line.scene()
        if not scene or not hasattr(scene, '_table_items'):
            return

        GAP = 25
        # Corner is inserted right after new_anchor (index 1) or right before (index -2)
        corner_idx = 1 if is_from else len(verts) - 2
        # Segments touching the corner: (corner_idx-1, corner_idx) and (corner_idx, corner_idx+1)
        # Skip the stub (corner_idx-1) because it's expected to exit perpendicular to the anchor.

        for _ in range(4):
            if corner_idx >= len(verts) or corner_idx < 0:
                return
            corner = verts[corner_idx]
            prev_pt = verts[corner_idx - 1] if is_from else verts[corner_idx + 1]
            next_pt = verts[corner_idx + 1] if is_from else verts[corner_idx - 1]

            moved = False
            for t in scene._table_items.values():
                tpos = t.scenePos()
                tw, th = t.width, t.height
                left, right = tpos.x() - GAP, tpos.x() + tw + GAP
                top, bottom = tpos.y() - GAP, tpos.y() + th + GAP

                # Check if the segment corner→next_pt overlaps the padded zone
                # Segment is always horizontal or vertical (orthogonal)
                seg_vertical = abs(corner.x() - next_pt.x()) < 1
                if seg_vertical:
                    seg_x = corner.x()
                    seg_y1 = min(corner.y(), next_pt.y())
                    seg_y2 = max(corner.y(), next_pt.y())
                    # Segment vertical at x=seg_x, from y1 to y2
                    if left <= seg_x <= right and not (seg_y2 < top or seg_y1 > bottom):
                        # Push corner horizontally out of the zone
                        dist_left = abs(seg_x - left)
                        dist_right = abs(right - seg_x)
                        if dist_left < dist_right:
                            corner = QPointF(left - 1, corner.y())
                        else:
                            corner = QPointF(right + 1, corner.y())
                        verts[corner_idx] = corner
                        # Adjust prev to keep orthogonal (prev had same Y, corner new X)
                        verts[corner_idx - 1 if is_from else corner_idx + 1] = QPointF(
                            verts[corner_idx - 1 if is_from else corner_idx + 1].x(),
                            corner.y()
                        ) if False else verts[corner_idx - 1 if is_from else corner_idx + 1]
                        # Actually prev segment is horizontal so its Y is corner's Y (unchanged)
                        # and prev X stays at stub X (anchor perpendicular). Rebuild prev point.
                        moved = True
                        break
                else:
                    seg_y = corner.y()
                    seg_x1 = min(corner.x(), next_pt.x())
                    seg_x2 = max(corner.x(), next_pt.x())
                    if top <= seg_y <= bottom and not (seg_x2 < left or seg_x1 > right):
                        dist_top = abs(seg_y - top)
                        dist_bottom = abs(bottom - seg_y)
                        if dist_top < dist_bottom:
                            corner = QPointF(corner.x(), top - 1)
                        else:
                            corner = QPointF(corner.x(), bottom + 1)
                        verts[corner_idx] = corner
                        moved = True
                        break
            if not moved:
                break

    def _reset_link(self, line):
        """Reset one FK line's routing back to auto-layout (clears waypoints + side overrides)."""
        scene = self.scene()
        if scene is None or not hasattr(scene, 'reset_line_routing'):
            return
        scene.reset_line_routing(line)
        # Also drop any saved midpoints for this line in the current diagram model
        mgr = self._find_manager()
        if mgr is not None and mgr._current_diagram is not None:
            ft = line.from_table.table_name
            tt = line.to_table.table_name
            fc = line.from_column
            tc = line.to_column
            mgr._current_diagram.fk_midpoints = [
                mp for mp in mgr._current_diagram.fk_midpoints
                if not (mp.from_table == ft and mp.to_table == tt
                        and mp.from_column == fc and mp.to_column == tc)
            ]
            mgr.mark_dirty()

    def _delete_segment(self, line, seg_idx):
        """Delete a segment by removing the shared vertex, merging adjacent segments."""
        line._user_modified = True
        verts = line._vertices
        n = len(verts)
        if n <= 2:
            return  # Can't delete if only 1 segment

        # Remove the vertex at the END of the segment (seg_idx + 1)
        # unless it's the last vertex (to_pt), then remove seg_idx
        if seg_idx + 1 >= n - 1:
            # Last segment — remove vertex before to_pt
            if seg_idx > 0:
                del verts[seg_idx]
        elif seg_idx == 0:
            # First segment — remove vertex after from_pt
            if len(verts) > 2:
                del verts[1]
        else:
            # Middle segment — remove the shared vertex
            del verts[seg_idx + 1]

        line._rebuild_path()
        line.notify_routing_changed()

    def _rename_group(self, group_item):
        """Prompt the user for a new title for the group."""
        from PySide6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(
            self, tr("er_rename_group"), tr("er_group_name_prompt"),
            text=group_item.name
        )
        if not ok or not name.strip():
            return
        name = name.strip()
        group_item.name = name
        group_item.update()
        # Persist into model
        mgr = self._find_manager()
        if mgr and mgr._current_diagram:
            for g in mgr._current_diagram.groups:
                if g.id == group_item.group_id:
                    g.name = name
                    break
            mgr.mark_dirty()

    def _change_group_color(self, group_item, color_hex: str):
        """Change a group's pastel color."""
        group_item.color = color_hex
        group_item.update()
        mgr = self._find_manager()
        if mgr and mgr._current_diagram:
            for g in mgr._current_diagram.groups:
                if g.id == group_item.group_id:
                    g.color = color_hex
                    break
            mgr.mark_dirty()

    def _delete_group(self, group_item, with_tables: bool = False):
        """Remove the group — and, on request, the tables it frames."""
        mgr = self._find_manager()
        if mgr is not None:
            mgr.delete_group(group_item.group_id, with_tables=with_tables)
        elif self.scene() is not None and hasattr(self.scene(), 'remove_group'):
            self.scene().remove_group(group_item.group_id)

    def _find_manager(self):
        """Walk up the parent chain to find the ERDiagramManager."""
        w = self.parent()
        while w is not None and not isinstance(w, ERDiagramManager):
            w = w.parent()
        return w

    def resizeEvent(self, event):
        super().resizeEvent(event)
        scene = self.scene()
        if scene is not None:
            rect = scene.itemsBoundingRect()
            if not rect.isEmpty():
                self.fitInView(rect.adjusted(-50, -50, 50, 50),
                               Qt.AspectRatioMode.KeepAspectRatio)


class ERDiagramManager(QWidget):
    """
    Main ER Diagram manager widget.

    Layout: toolbar + splitter (diagram list | diagram view)
    """

    # Emitted when a diagram must be edited here: the host brings this view to
    # the front. Without it, open_diagram() would load out of sight.
    edit_requested = Signal(str)  # diagram_id

    def __init__(self, parent=None):
        super().__init__(parent)
        self._database_manager = None
        self._current_diagram: Optional[ERDiagram] = None
        self._scene: Optional[ERDiagramScene] = None
        self._is_dark = True
        self._show_fk_names = False
        self._show_column_types = True
        self._group_fks = True
        # Unsaved changes: layout edits live in the scene and in the in-memory
        # model until "Save Diagram" writes them out. Nothing is persisted
        # behind the user's back.
        self._dirty = False
        self._loading = False
        self._workspace_manager = None
        # Tab widgets we have rendered previews into, so a save can refresh them
        self._preview_tab_widgets: List[Any] = []

        self._setup_ui()
        self._load_diagram_list()

        from ..core.theme_bridge import ThemeBridge
        ThemeBridge.get_instance().register_observer(self._on_theme_changed)

    def _on_theme_changed(self, theme_colors: dict):
        """Restyle every diagram this manager owns — its own view AND the
        read-only previews it has rendered into other containers.

        Restyling in place rather than reloading: a preview lives in another
        view and has no reason to pay for a schema reload, and the editing view
        would lose any unsaved layout if it were rebuilt.
        """
        if getattr(self, '_hover_overlay', None) is not None:
            self._hover_overlay.apply_theme()
        if self._scene is not None:
            self._scene.apply_theme()

        for tabs in list(getattr(self, '_preview_tab_widgets', [])):
            try:
                count = tabs.count()
            except RuntimeError:
                self._preview_tab_widgets.remove(tabs)  # C++ side already gone
                continue
            for i in range(count):
                page = tabs.widget(i)
                scene = getattr(page, '_er_diagram_scene', None)
                if scene is not None:
                    scene.apply_theme()
                overlay = getattr(page, '_er_hover_overlay', None)
                if overlay is not None:
                    overlay.apply_theme()

    def set_database_manager(self, db_manager):
        """Set reference to DatabaseManager for connections and schema loading."""
        self._database_manager = db_manager

    def _setup_ui(self):
        """Setup the UI."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        # Toolbar
        toolbar_builder = ToolbarBuilder(self)
        toolbar_builder.add_button("New Diagram", self._new_diagram, icon="add")
        toolbar_builder.add_separator()
        toolbar_builder.add_button("Add Tables", self._add_tables, icon="table")
        self._save_btn = toolbar_builder.add_button(
            "Save Diagram", self._save_positions, icon="save", return_button=True
        )
        toolbar_builder.add_button("Fit View", self._fit_view, icon="view")
        toolbar_builder.add_separator()
        toolbar_builder.add_button("Export PNG", self._export_png, icon="download")
        toolbar_builder.add_button("Export SVG", self._export_svg, icon="download")
        toolbar_builder.add_separator()
        toolbar_builder.add_button("FK Names", self._toggle_fk_names, icon="view")
        toolbar_builder.add_button("Column Types", self._toggle_column_types, icon="view")
        self._group_fks_btn = toolbar_builder.add_button(
            "Group FKs", self._toggle_group_fks, icon="link_grouped", return_button=True
        )
        toolbar_builder.add_separator()
        toolbar_builder.add_button("Reset Layout", self._reset_layout, icon="refresh")
        toolbar_builder.add_separator()
        toolbar_builder.add_button("Delete", self._delete_diagram, icon="delete")

        self.toolbar = toolbar_builder.build()
        layout.addWidget(self.toolbar)

        # Splitter
        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left: diagram list
        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(4, 4, 4, 4)

        left_layout.addWidget(QLabel("Diagrams"))

        # Connection filter
        self._conn_combo = QComboBox()
        self._conn_combo.addItem("All connections", "")
        self._conn_combo.currentIndexChanged.connect(self._on_connection_filter_changed)
        left_layout.addWidget(self._conn_combo)

        # Diagrams grouped connection -> database -> diagram, mirroring the
        # database tree. Both keys are already stored on er_diagrams.
        self._diagram_tree = QTreeWidget()
        self._diagram_tree.setHeaderHidden(True)
        self._diagram_tree.setUniformRowHeights(True)
        self._diagram_tree.currentItemChanged.connect(self._on_diagram_selected)
        self._diagram_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._diagram_tree.customContextMenuRequested.connect(self._on_tree_context_menu)
        left_layout.addWidget(self._diagram_tree)

        self.splitter.addWidget(left_panel)

        # Right: graphics view
        self._view = ZoomableGraphicsView()
        self._view.setDragMode(QGraphicsView.DragMode.NoDrag)
        self._view.setRenderHint(self._view.renderHints())
        self._view.delete_requested.connect(self._remove_tables_from_diagram)
        self.splitter.addWidget(self._view)

        # FK hover popup — same overlay class as read-only previews
        self._hover_overlay = FKHoverOverlay(self._view)

        self.splitter.setSizes([250, 750])
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)

        layout.addWidget(self.splitter)

    def _load_diagram_list(self):
        """Rebuild the diagram tree: connection -> database -> diagram."""
        from ...utils.image_loader import get_icon

        self._diagram_tree.blockSignals(True)
        self._diagram_tree.clear()
        config_db = get_config_db()

        # Keep the connection filter in sync (it still narrows the tree)
        current_filter = self._conn_combo.currentData()
        self._conn_combo.blockSignals(True)
        self._conn_combo.clear()
        self._conn_combo.addItem("All connections", "")
        connections = config_db.get_all_database_connections()
        for conn in connections:
            self._conn_combo.addItem(conn.name, conn.id)
        idx = self._conn_combo.findData(current_filter)
        if idx >= 0:
            self._conn_combo.setCurrentIndex(idx)
        self._conn_combo.blockSignals(False)

        conn_filter = self._conn_combo.currentData()
        if conn_filter:
            diagrams = config_db.get_er_diagrams_by_connection(conn_filter)
        else:
            diagrams = config_db.get_all_er_diagrams()

        conn_names = {c.id: c.name for c in connections}
        conn_icon = get_icon("connect", size=16)
        db_icon = get_icon("database", size=16)
        diagram_icon = get_icon("diagram", size=16)

        conn_nodes: Dict[str, QTreeWidgetItem] = {}
        db_nodes: Dict[tuple, QTreeWidgetItem] = {}

        for diagram in sorted(diagrams, key=lambda d: (
                conn_names.get(d.connection_id, ""), d.database_name or "", d.name)):
            cid = diagram.connection_id
            if cid not in conn_nodes:
                node = QTreeWidgetItem(self._diagram_tree,
                                       [conn_names.get(cid, "(unknown connection)")])
                node.setData(0, _CONN_ROLE, cid)
                if conn_icon:
                    node.setIcon(0, conn_icon)
                conn_nodes[cid] = node
            parent = conn_nodes[cid]

            # Diagrams on a multi-database server get an intermediate node;
            # single-database engines hang straight off the connection.
            if diagram.database_name:
                key = (cid, diagram.database_name)
                if key not in db_nodes:
                    node = QTreeWidgetItem(parent, [diagram.database_name])
                    node.setData(0, _CONN_ROLE, cid)
                    node.setData(0, _DB_ROLE, diagram.database_name)
                    if db_icon:
                        node.setIcon(0, db_icon)
                    db_nodes[key] = node
                parent = db_nodes[key]

            item = QTreeWidgetItem(parent, [f"{diagram.name} ({len(diagram.tables)} tables)"])
            item.setData(0, Qt.ItemDataRole.UserRole, diagram.id)
            item.setData(0, _CONN_ROLE, cid)
            item.setData(0, _DB_ROLE, diagram.database_name or "")
            item.setToolTip(0, diagram.description or diagram.name)
            if diagram_icon:
                item.setIcon(0, diagram_icon)

        self._diagram_tree.expandAll()
        self._diagram_tree.blockSignals(False)
        self._select_tree_item(self._current_diagram.id if self._current_diagram else None)

    def _diagram_ids_under(self, item) -> List[str]:
        """Diagram ids carried by an item, or by all its descendants."""
        did = item.data(0, Qt.ItemDataRole.UserRole)
        if did:
            return [did]
        ids: List[str] = []
        for i in range(item.childCount()):
            ids.extend(self._diagram_ids_under(item.child(i)))
        return ids

    def _build_workspace_submenu(self, diagram_id: str):
        """Workspace submenu for a single diagram (same builder as the other
        resource managers, so the behaviour is identical everywhere)."""
        from ..widgets.workspace_menu_builder import build_workspace_menu
        config_db = get_config_db()
        return build_workspace_menu(
            parent=self,
            item_id=diagram_id,
            get_item_workspaces=lambda: config_db.get_er_diagram_workspaces(diagram_id),
            add_to_workspace=lambda ws: config_db.add_er_diagram_to_workspace(ws, diagram_id),
            remove_from_workspace=lambda ws: config_db.remove_er_diagram_from_workspace(ws, diagram_id),
            on_workspace_changed=self._on_workspace_changed,
        )

    def _build_bulk_workspace_menu(self, diagram_ids: List[str]):
        """"Add every diagram under this node" menu, for a connection or
        database node. Adding is a one-shot bulk link: diagrams created later
        are not pulled in, and each one can be removed individually."""
        from PySide6.QtWidgets import QMenu
        from ...utils.image_loader import get_icon

        config_db = get_config_db()
        menu = QMenu(tr("menu_workspaces"), self)
        icon = get_icon("workspace", size=16)
        if icon:
            menu.setIcon(icon)
        workspaces = config_db.get_all_workspaces()
        if not workspaces:
            action = QAction(tr("new_workspace"), self)
            action.setEnabled(False)
            menu.addAction(action)
            return menu
        for ws in workspaces:
            action = QAction(tr("er_add_all_to_workspace").format(name=ws.name), self)
            action.triggered.connect(
                lambda _=False, w=ws.id: self._add_diagrams_to_workspace(w, diagram_ids))
            menu.addAction(action)
        return menu

    def _add_diagrams_to_workspace(self, workspace_id: str, diagram_ids: List[str]):
        config_db = get_config_db()
        for did in diagram_ids:
            config_db.add_er_diagram_to_workspace(workspace_id, did)
        self._on_workspace_changed(workspace_id)

    def _on_workspace_changed(self, workspace_id: str):
        """Refresh the workspace view so the change shows up immediately."""
        mgr = getattr(self, '_workspace_manager', None)
        if mgr is not None and hasattr(mgr, 'refresh_workspace'):
            mgr.refresh_workspace(workspace_id)

    def set_workspace_manager(self, workspace_manager):
        """Injected so workspace additions refresh the workspace tree."""
        self._workspace_manager = workspace_manager

    def _on_tree_context_menu(self, pos):
        """Right-click: workspaces + rename/delete on a diagram, bulk add on a
        connection or database node."""
        from PySide6.QtWidgets import QMenu

        item = self._diagram_tree.itemAt(pos)
        if item is None:
            return
        diagram_id = item.data(0, Qt.ItemDataRole.UserRole)

        if not diagram_id:
            # Connection or database node: offer to add all diagrams below it
            ids = self._diagram_ids_under(item)
            if not ids:
                return
            menu = QMenu(self._diagram_tree)
            menu.addMenu(self._build_bulk_workspace_menu(ids))
            menu.exec(self._diagram_tree.viewport().mapToGlobal(pos))
            return

        menu = QMenu(self._diagram_tree)
        menu.addMenu(self._build_workspace_submenu(diagram_id))
        menu.addSeparator()
        rename_action = QAction(tr("er_rename_diagram"), self)
        rename_action.triggered.connect(lambda: self._rename_diagram(diagram_id))
        menu.addAction(rename_action)
        menu.addSeparator()
        delete_action = QAction(tr("er_delete_diagram"), self)
        delete_action.triggered.connect(lambda: self._delete_diagram(diagram_id))
        menu.addAction(delete_action)
        menu.exec(self._diagram_tree.viewport().mapToGlobal(pos))

    def _rename_diagram(self, diagram_id: str):
        """Rename a diagram from the tree, whether or not it is the open one."""
        from PySide6.QtWidgets import QInputDialog

        config_db = get_config_db()
        if self._current_diagram and self._current_diagram.id == diagram_id:
            current_name = self._current_diagram.name
        else:
            existing = config_db.get_er_diagram(diagram_id)
            if existing is None:
                return
            current_name = existing.name

        name, ok = QInputDialog.getText(
            self, tr("er_rename_diagram"), tr("er_diagram_name_prompt"),
            text=current_name
        )
        if not ok:
            return
        name = name.strip()
        if not name or name == current_name:
            return

        # Targeted UPDATE: renaming must not commit pending layout edits
        config_db.rename_er_diagram(diagram_id, name)
        if self._current_diagram and self._current_diagram.id == diagram_id:
            self._current_diagram.name = name
        self._load_diagram_list()
        self._refresh_dirty_indicator()
        self._refresh_workspaces_of(diagram_id)

    def _refresh_workspaces_of(self, diagram_id: str):
        """Redraw the diagram wherever a workspace shows it. The link is by
        id, so it survives a rename — but the workspace tree and the preview
        tabs were built with the former name and nothing told them."""
        mgr = getattr(self, '_workspace_manager', None)
        if mgr is not None and hasattr(mgr, 'refresh_workspace'):
            for ws in get_config_db().get_er_diagram_workspaces(diagram_id):
                try:
                    mgr.refresh_workspace(ws.id, select_and_expand=False)
                except Exception as e:
                    logger.warning(f"Could not refresh workspace {ws.id}: {e}")
        self.refresh_previews()

    def _iter_diagram_items(self):
        """Yield every leaf item (those carrying a diagram id)."""
        stack = [self._diagram_tree.topLevelItem(i)
                 for i in range(self._diagram_tree.topLevelItemCount())]
        while stack:
            it = stack.pop()
            if it is None:
                continue
            if it.data(0, Qt.ItemDataRole.UserRole):
                yield it
            stack.extend(it.child(i) for i in range(it.childCount()))

    def _find_tree_item(self, diagram_id: str) -> Optional[QTreeWidgetItem]:
        if not diagram_id:
            return None
        for it in self._iter_diagram_items():
            if it.data(0, Qt.ItemDataRole.UserRole) == diagram_id:
                return it
        return None

    def _select_tree_item(self, diagram_id: Optional[str]):
        """Select a diagram in the tree without triggering a reload."""
        item = self._find_tree_item(diagram_id) if diagram_id else None
        self._diagram_tree.blockSignals(True)
        self._diagram_tree.setCurrentItem(item)
        self._diagram_tree.blockSignals(False)

    def _on_connection_filter_changed(self, index: int):
        """Filter diagrams by connection."""
        self._load_diagram_list()

    # ------------------------------------------------------------------
    # Unsaved changes
    # ------------------------------------------------------------------

    def mark_dirty(self):
        """Flag the current diagram as having unsaved changes."""
        if self._loading or not self._current_diagram or self._dirty:
            return
        self._dirty = True
        self._refresh_dirty_indicator()

    def _clear_dirty(self):
        if not self._dirty:
            return
        self._dirty = False
        self._refresh_dirty_indicator()

    def _refresh_dirty_indicator(self):
        """Mark the tree entry with a bullet and highlight the Save button."""
        item = self._find_tree_item(
            self._current_diagram.id if self._current_diagram else None)
        if item is not None:
            label = item.text(0).lstrip('• ')
            item.setText(0, f"• {label}" if self._dirty else label)
        if getattr(self, '_save_btn', None) is not None:
            self._save_btn.setToolTip(
                tr("er_save_diagram_unsaved") if self._dirty
                else tr("er_save_diagram"))

    def _confirm_discard_changes(self) -> bool:
        """Ask what to do with unsaved changes. False means "stay here"."""
        if not self._dirty or not self._current_diagram:
            return True
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(tr("er_unsaved_title"))
        box.setText(tr("er_unsaved_text").format(name=self._current_diagram.name))
        box.setStandardButtons(
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel
        )
        box.setDefaultButton(QMessageBox.StandardButton.Save)
        choice = box.exec()
        if choice == QMessageBox.StandardButton.Save:
            self._save_positions()
            return True
        if choice == QMessageBox.StandardButton.Discard:
            self._clear_dirty()
            return True
        return False

    def _on_diagram_selected(self, current, previous):
        """Load the selected diagram, guarding unsaved changes first."""
        if not current:
            return
        diagram_id = current.data(0, Qt.ItemDataRole.UserRole)
        if not diagram_id or (self._current_diagram
                              and diagram_id == self._current_diagram.id):
            return

        if not self._confirm_discard_changes():
            # User cancelled — put the selection back where it was
            self._select_tree_item(
                self._current_diagram.id if self._current_diagram else None)
            return

        self._load_diagram(diagram_id)

    def _load_diagram(self, diagram_id: str, model: Optional[ERDiagram] = None):
        """Load a diagram and display it, then reset the unsaved-changes flag.

        model: rebuild from this in-memory diagram instead of re-reading the
        database. Used when the scene has to be rebuilt (Add Tables, Group FKs)
        so that pending layout edits are not silently dropped.
        """
        self._loading = True
        try:
            self._load_diagram_impl(diagram_id, model)
        finally:
            self._loading = False
        self._select_tree_item(diagram_id)
        self._clear_dirty()

    def build_scene(self, diagram: ERDiagram) -> Optional[ERDiagramScene]:
        """Build a populated ERDiagramScene for a diagram.

        Shared by the editing view and by read-only previews rendered in another
        container, so the schema loading and scene assembly exist only once.
        Returns None when the database is unreachable.
        """
        config_db = get_config_db()
        if not self._database_manager:
            DialogHelper.warning("Database Manager not available.", parent=self)
            return None

        db_conn = config_db.get_database_connection(diagram.connection_id)
        if not db_conn:
            DialogHelper.warning("Connection configuration not found.", parent=self)
            return None

        connection = self._database_manager.connections.get(diagram.connection_id)
        if not connection:
            connection = self._database_manager.reconnect_database(diagram.connection_id)
        if not connection:
            DialogHelper.warning(
                f"Cannot connect to '{db_conn.name}'.\n"
                "Connect to the database in the Database Manager first.",
                parent=self
            )
            return None

        try:
            loader = SchemaLoaderFactory.create(
                db_conn.db_type, connection, db_conn.id,
                diagram.database_name or db_conn.name
            )
        except (ValueError, KeyError) as e:
            DialogHelper.error(f"Cannot create schema loader: {e}", parent=self)
            return None

        # Load metadata - retry once if the FK query comes back empty (cold connection)
        table_names = diagram.get_table_names()
        foreign_keys = loader.load_foreign_keys(table_names, diagram.database_name)
        if not foreign_keys and table_names:
            logger.warning("FK query returned empty - retrying after reconnect")
            connection = self._database_manager.reconnect_database(diagram.connection_id)
            if connection:
                try:
                    loader = SchemaLoaderFactory.create(
                        db_conn.db_type, connection, db_conn.id,
                        diagram.database_name or db_conn.name
                    )
                    foreign_keys = loader.load_foreign_keys(table_names, diagram.database_name)
                except Exception as e:
                    logger.error(f"FK retry failed: {e}")
        logger.info(f"FK loaded: {len(foreign_keys)} entries")
        primary_keys = loader.load_primary_keys(table_names, diagram.database_name)

        pk_by_table: Dict[str, List[str]] = {}
        for pk in primary_keys:
            pk_by_table.setdefault(pk.table_name, []).append(pk.column_name)

        fk_columns_by_table: Dict[str, List[str]] = {}
        for fk in foreign_keys:
            fk_columns_by_table.setdefault(fk.from_table, []).append(fk.from_column)

        scene = ERDiagramScene(is_dark=self._is_dark)
        # Grouping must be set BEFORE add_relationships so it applies while the
        # lines are created
        scene.set_group_fks(diagram.group_fks)

        for dt in diagram.tables:
            try:
                col_nodes = loader.load_columns(dt.table_name)
                columns = [{'name': c.name, 'type': c.metadata.get('type', '')}
                           for c in col_nodes]
            except Exception:
                columns = [{'name': '(error loading columns)', 'type': ''}]

            scene.add_table(
                table_name=dt.table_name,
                columns=columns,
                pk_columns=pk_by_table.get(dt.table_name, []),
                fk_columns=fk_columns_by_table.get(dt.table_name, []),
                schema_name=dt.schema_name,
                pos_x=dt.pos_x, pos_y=dt.pos_y,
                width=dt.width, height=dt.height,
            )

        scene.add_relationships(foreign_keys)

        for mp in diagram.fk_midpoints:
            scene.set_fk_midpoint(
                mp.from_table, mp.from_column, mp.to_table, mp.to_column,
                mp.mid_x, mp.mid_y, seq=mp.seq
            )
        scene.apply_fk_midpoints()

        for g in diagram.groups:
            scene.add_group(g.id, g.name, g.x, g.y, g.width, g.height, g.color)

        if not any(t.pos_x != 0 or t.pos_y != 0 for t in diagram.tables):
            scene.auto_layout()

        if not diagram.show_column_types:
            scene.set_show_column_types(False)

        return scene

    def _load_diagram_impl(self, diagram_id: str, model: Optional[ERDiagram] = None):
        """Build the scene for a diagram and attach it to the editing view."""
        config_db = get_config_db()
        diagram = model if model is not None else config_db.get_er_diagram(diagram_id)
        if not diagram:
            return

        self._current_diagram = diagram

        scene = self.build_scene(diagram)
        if scene is None:
            return

        self._scene = scene
        self._group_fks = diagram.group_fks
        self._show_column_types = diagram.show_column_types
        self._update_group_fks_icon()

        # Editing signals - a read-only preview does not connect these
        scene.table_moved.connect(self._on_table_moved)
        scene.routing_changed.connect(self.mark_dirty)
        scene.group_geometry_changed.connect(self._on_group_geometry_changed)
        self._hover_overlay.attach(scene)

        self._view.setScene(scene)
        self._fit_scene_in(self._view, scene)

    @staticmethod
    def _fit_scene_in(view: QGraphicsView, scene: ERDiagramScene):
        """Zoom a view so the whole diagram is visible.

        The saved zoom level is deliberately ignored: a diagram that has just
        been opened should always be fully visible.
        """
        rect = scene.itemsBoundingRect()
        if not rect.isEmpty():
            view.fitInView(rect.adjusted(-50, -50, 50, 50),
                           Qt.AspectRatioMode.KeepAspectRatio)

    def _on_table_moved(self, table_name: str, x: float, y: float):
        """Track table position changes (for save)."""
        if self._current_diagram:
            self._current_diagram.update_table_position(table_name, x, y)
            self.mark_dirty()

    def _tree_selection_context(self):
        """(connection_id, database_name) of the node selected in the tree.

        Works for a connection, a database or a diagram node — the roles are
        set on all three. Returns ("", "") when nothing is selected.
        """
        item = self._diagram_tree.currentItem()
        if item is None:
            return "", ""
        return (item.data(0, _CONN_ROLE) or "", item.data(0, _DB_ROLE) or "")

    def _default_new_diagram_source(self, connections):
        """Connection/database pre-selected in the New Diagram dialog.

        Priority: node selected in the tree, then the connection filter, then
        the first open connection, then the first configured one.
        """
        known = {c.id for c in connections}
        conn_id, db_name = self._tree_selection_context()
        if conn_id in known:
            return conn_id, db_name
        conn_id = self._conn_combo.currentData()
        if conn_id in known:
            return conn_id, ""
        if self._database_manager:
            for open_id in self._database_manager.connections:
                if open_id in known:
                    return open_id, ""
        return (connections[0].id if connections else ""), ""

    def _open_schema_loader(self, connection_id: str):
        """Schema loader on an open (or auto-reconnected) connection.

        Raises RuntimeError with a user-readable message when the connection
        cannot be established, so the dialog can show it inline.
        """
        config_db = get_config_db()
        db_conn = config_db.get_database_connection(connection_id)
        if not db_conn:
            raise RuntimeError("Unknown connection.")
        connection = self._database_manager.connections.get(connection_id)
        if not connection:
            connection = self._database_manager.reconnect_database(connection_id)
        if not connection:
            raise RuntimeError(f"Cannot connect to '{db_conn.name}'.")
        loader = SchemaLoaderFactory.create(
            db_conn.db_type, connection, db_conn.id, db_conn.name or ""
        )
        if not loader:
            raise RuntimeError(f"No schema loader for '{db_conn.db_type}'.")
        return loader

    def _new_diagram(self):
        """Create a new ER diagram on a connection/database chosen by the user."""
        if not self._confirm_discard_changes():
            return
        if not self._database_manager:
            DialogHelper.warning("Database Manager not available.", parent=self)
            return

        config_db = get_config_db()
        connections = config_db.get_business_database_connections()
        if not connections:
            DialogHelper.warning(
                "No database connection configured.\n"
                "Add a connection in the Database Manager first.",
                parent=self
            )
            return

        initial_conn, initial_db = self._default_new_diagram_source(connections)

        def load_databases(conn_id: str) -> List[str]:
            return self._open_schema_loader(conn_id).get_databases()

        def load_tables(conn_id: str, db_name: str) -> List[str]:
            loader = self._open_schema_loader(conn_id)
            tables = loader.load_tables(db_name) if db_name else loader.load_tables()
            return [t.metadata.get('table', t.name) for t in tables]

        dialog = NewDiagramDialog(
            [(c.id, c.name) for c in connections],
            load_databases, load_tables,
            initial_connection_id=initial_conn,
            initial_database=initial_db,
            parent=self,
        )
        if dialog.exec() != NewDiagramDialog.DialogCode.Accepted:
            return

        # Create diagram
        diagram = ERDiagram(
            name=dialog.diagram_name,
            connection_id=dialog.connection_id,
            database_name=dialog.database_name,
            description=dialog.description,
        )
        for table in dialog.selected_tables:
            diagram.add_table(table)

        # Save
        config_db.save_er_diagram(diagram)

        # Reload list and select the new diagram
        self._current_diagram = diagram
        self._load_diagram_list()
        self._load_diagram(diagram.id)
        self._offer_workspaces_for(diagram)

    @staticmethod
    def sibling_workspaces(config_db, diagram) -> list:
        """Workspaces holding another diagram of the same connection and
        database as `diagram`, by name, each once."""
        found = {}
        for other in config_db.get_er_diagrams_by_connection(diagram.connection_id):
            if other.id == diagram.id:
                continue
            if (other.database_name or "") != (diagram.database_name or ""):
                continue
            for ws in config_db.get_er_diagram_workspaces(other.id):
                found.setdefault(ws.id, ws)
        return sorted(found.values(), key=lambda ws: (ws.name or "").lower())

    def _offer_workspaces_for(self, diagram):
        """A workspace links its diagrams one by one: a diagram created later
        on the same database is not in it. Offer to add the new diagram to the
        workspaces that already hold its siblings."""
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QCheckBox

        config_db = get_config_db()
        try:
            workspaces = self.sibling_workspaces(config_db, diagram)
        except Exception as e:
            logger.warning(f"Could not look up workspaces for the new diagram: {e}")
            return
        if not workspaces:
            return

        dialog = QDialog(self)
        dialog.setWindowTitle(tr("er_attach_title"))
        layout = QVBoxLayout(dialog)
        prompt = QLabel(tr("er_attach_prompt", name=diagram.name))
        prompt.setWordWrap(True)
        layout.addWidget(prompt)
        boxes = []
        for ws in workspaces:
            box = QCheckBox(ws.name)
            box.setChecked(True)
            layout.addWidget(box)
            boxes.append((box, ws))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr("er_attach_ok"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("er_attach_skip"))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        chosen = [ws for box, ws in boxes if box.isChecked()]
        for ws in chosen:
            config_db.add_er_diagram_to_workspace(ws.id, diagram.id)
        if chosen:
            self._refresh_workspaces_of(diagram.id)

    def _add_tables(self):
        """Add tables to the current diagram."""
        if not self._current_diagram or not self._database_manager:
            return

        config_db = get_config_db()
        conn = self._database_manager.connections.get(self._current_diagram.connection_id)
        db_conn = config_db.get_database_connection(self._current_diagram.connection_id)
        if not conn or not db_conn:
            return

        try:
            loader = SchemaLoaderFactory.create(
                db_conn.db_type, conn, db_conn.id, self._current_diagram.database_name or db_conn.name
            )
            target_database = self._current_diagram.database_name or None
            tables = loader.load_tables(target_database) if target_database else loader.load_tables()
            available = [t.metadata.get('table', t.name) for t in tables]
        except Exception as e:
            logger.error(f"Failed to load tables for Add Tables dialog: {e}")
            DialogHelper.error(f"Cannot load tables: {e}", parent=self)
            return

        already = self._current_diagram.get_table_names()
        dialog = TablePickerDialog(available, already, parent=self)
        if dialog.exec() != TablePickerDialog.DialogCode.Accepted:
            return

        self._push_undo(added_tables=[t for t in dialog.selected_tables
                                      if t not in already])
        for table in dialog.selected_tables:
            self._current_diagram.add_table(table)
        self._load_diagram(self._current_diagram.id, model=self._current_diagram)
        self.mark_dirty()

    @staticmethod
    def referenced_tables(foreign_keys, table_name: str, already) -> List[str]:
        """Tables `table_name` points to through a FK and that are not in the
        diagram yet, in FK order, each once."""
        present = set(already)
        targets: List[str] = []
        for fk in foreign_keys:
            if (fk.from_table == table_name and fk.to_table != table_name
                    and fk.to_table not in present):
                present.add(fk.to_table)
                targets.append(fk.to_table)
        return targets

    @staticmethod
    def stack_positions(sizes, x: float, y: float, max_height: float,
                        gap: float = 30.0, column_gap: float = 80.0):
        """Positions of boxes of the given (width, height) stacked in columns
        from (x, y): a column is closed once it reaches `max_height`."""
        positions, col_x, cur_y, col_w = [], x, y, 0.0
        for w, h in sizes:
            if cur_y > y and cur_y + h - y > max_height:
                col_x += col_w + column_gap
                cur_y, col_w = y, 0.0
            positions.append((col_x, cur_y))
            cur_y += h + gap
            col_w = max(col_w, w)
        return positions

    def _status(self, message: str):
        try:
            w = self.window()
            while w is not None and not hasattr(w, 'status_bar'):
                w = w.parent()
            if w is not None and hasattr(w, 'status_bar'):
                w.status_bar.set_message(message)
        except Exception:
            pass

    def _add_referenced_tables(self, table_name: str):
        """Add to the diagram every table `table_name` points to through a FK
        — e.g. all the dimensions of a fact table, in one go.

        The new tables are stacked to the right of everything already there,
        level with the source table: nothing existing is moved or covered.
        """
        diagram = self._current_diagram
        if not diagram or not self._scene or not self._database_manager:
            return
        config_db = get_config_db()
        conn = self._database_manager.connections.get(diagram.connection_id)
        db_conn = config_db.get_database_connection(diagram.connection_id)
        if not conn or not db_conn:
            return
        try:
            loader = SchemaLoaderFactory.create(
                db_conn.db_type, conn, db_conn.id, diagram.database_name or db_conn.name)
            fks = loader.load_foreign_keys([table_name], diagram.database_name)
        except Exception as e:
            logger.error(f"Failed to load foreign keys of {table_name}: {e}")
            DialogHelper.error(f"Cannot load foreign keys: {e}", parent=self)
            return

        new_tables = self.referenced_tables(fks, table_name, diagram.get_table_names())
        if not new_tables:
            self._status(tr("er_no_referenced_tables", table=table_name))
            return

        self._push_undo(added_tables=new_tables)
        for name in new_tables:
            diagram.add_table(name)
        self._load_diagram(diagram.id, model=diagram)
        scene = self._scene
        source = scene.get_table_item(table_name) if scene else None
        items = [scene.get_table_item(n) for n in new_tables] if scene else []
        items = [it for it in items if it is not None]
        if source is None or not items:
            return

        new_set = set(new_tables)
        right = max((it.scenePos().x() + it.width
                     for name, it in scene._table_items.items()
                     if name not in new_set), default=0.0)
        top = source.scenePos().y()
        positions = self.stack_positions(
            [(it.width, it.height) for it in items],
            right + 120, top, max(source.height, 600.0))
        for it, (px, py) in zip(items, positions):
            it.setPos(px, py)
        for name, (px, py) in scene.get_table_positions().items():
            diagram.update_table_position(name, px, py)
        self._fit_view()
        self.mark_dirty()
        self._status(tr("er_referenced_tables_added",
                        count=len(items), table=table_name))

    def _collect_scene_state(self):
        """Fold the scene's current geometry back into the in-memory diagram.

        Split out of the save so the scene can be rebuilt (Add Tables, Group
        FKs) without losing pending edits, and without touching the database.
        """
        if not self._current_diagram or not self._scene:
            return

        positions = self._scene.get_table_positions()
        for table_name, (x, y) in positions.items():
            self._current_diagram.update_table_position(table_name, x, y)

        # Save table sizes (resize handles)
        sizes = self._scene.get_table_sizes()
        for table_name, (w, h) in sizes.items():
            self._current_diagram.update_table_size(table_name, w, h)

        # Save FK midpoints
        from ...database.models import ERDiagramFKMidpoint, ERDiagramGroup
        midpoints_data = self._scene.get_fk_midpoints()
        self._current_diagram.fk_midpoints = [
            ERDiagramFKMidpoint(**mp) for mp in midpoints_data
        ]

        # Save groups
        self._current_diagram.groups = [
            ERDiagramGroup(id=gid, name=name, x=x, y=y, width=w, height=h,
                           color=color, diagram_id=self._current_diagram.id)
            for (gid, name, x, y, w, h, color) in self._scene.get_groups()
        ]

        # Save zoom level + column types toggle + group_fks
        transform = self._view.transform()
        self._current_diagram.zoom_level = transform.m11()
        self._current_diagram.show_column_types = self._show_column_types
        self._current_diagram.group_fks = self._group_fks

    def _save_positions(self):
        """Persist the diagram: geometry, FK waypoints, groups, view toggles."""
        if not self._current_diagram or not self._scene:
            return

        self._collect_scene_state()
        get_config_db().save_er_diagram(self._current_diagram)
        self._clear_dirty()
        self._load_diagram_list()
        # A preview of this diagram may be open in another view
        self.refresh_previews()

        # Status bar notification instead of popup
        try:
            w = self.window()
            while w is not None and not hasattr(w, 'status_bar'):
                w = w.parent()
            if w is not None and hasattr(w, 'status_bar'):
                w.status_bar.set_message(tr("er_diagram_saved"))
        except Exception:
            pass

    def _remove_tables_from_diagram(self, table_names: list):
        """Remove selected tables from the diagram (not from the database)."""
        if not self._current_diagram or not self._scene:
            return
        self._push_undo(removed_tables=table_names)
        for name in table_names:
            self._scene.remove_table(name)
            self._current_diagram.remove_table(name)
        self.mark_dirty()

    # ------------------------------------------------------------------
    # Undo (Ctrl+Z) — additions and removals of tables and groups
    # ------------------------------------------------------------------

    UNDO_DEPTH = 30

    def _push_undo(self, removed_tables=(), removed_groups=(),
                   added_tables=(), added_groups=()):
        """Record how to take back the change about to be made.

        Call BEFORE removing anything: what is removed is copied from the
        diagram as it stands now (positions, sizes, hand-routed links). Only
        the objects concerned are recorded, so undoing a removal leaves alone
        whatever was moved since.
        """
        import copy
        diagram = self._current_diagram
        if not diagram:
            return
        self._collect_scene_state()
        gone = set(removed_tables)
        gone_groups = set(removed_groups)
        entry = {
            'diagram_id': diagram.id,
            'tables': [copy.deepcopy(t) for t in diagram.tables if t.table_name in gone],
            'midpoints': [copy.deepcopy(m) for m in diagram.fk_midpoints
                          if m.from_table in gone or m.to_table in gone],
            'groups': [copy.deepcopy(g) for g in diagram.groups if g.id in gone_groups],
            'added_tables': list(added_tables),
            'added_groups': list(added_groups),
        }
        stack = self.__dict__.setdefault('_undo_stack', [])
        stack.append(entry)
        del stack[:-self.UNDO_DEPTH]

    def can_undo(self) -> bool:
        diagram = self._current_diagram
        stack = self.__dict__.get('_undo_stack') or []
        return bool(diagram and stack and stack[-1]['diagram_id'] == diagram.id)

    def undo(self):
        """Take back the last addition or removal of tables or groups."""
        diagram = self._current_diagram
        stack = self.__dict__.setdefault('_undo_stack', [])
        if not diagram or not self._scene:
            return
        if stack and stack[-1]['diagram_id'] != diagram.id:
            stack.clear()  # another diagram was opened since
        if not stack:
            self._status(tr("er_nothing_to_undo"))
            return
        entry = stack.pop()
        self._collect_scene_state()
        self.apply_undo(diagram, entry)

        # Rebuild the scene without losing the user's zoom and position
        transform = self._view.transform()
        h = self._view.horizontalScrollBar().value()
        v = self._view.verticalScrollBar().value()
        self._load_diagram(diagram.id, model=diagram)
        self._view.setTransform(transform)
        self._view.horizontalScrollBar().setValue(h)
        self._view.verticalScrollBar().setValue(v)
        self.mark_dirty()
        self._status(tr("er_undone"))

    @staticmethod
    def apply_undo(diagram, entry):
        """Apply an undo entry to the in-memory diagram."""
        added_tables = set(entry['added_tables'])
        added_groups = set(entry['added_groups'])
        if added_tables:
            diagram.tables = [t for t in diagram.tables
                              if t.table_name not in added_tables]
            diagram.fk_midpoints = [m for m in diagram.fk_midpoints
                                    if m.from_table not in added_tables
                                    and m.to_table not in added_tables]
        if added_groups:
            diagram.groups = [g for g in diagram.groups if g.id not in added_groups]
        present = {t.table_name for t in diagram.tables}
        diagram.tables.extend(t for t in entry['tables'] if t.table_name not in present)
        diagram.fk_midpoints.extend(entry['midpoints'])
        present_groups = {g.id for g in diagram.groups}
        diagram.groups.extend(g for g in entry['groups'] if g.id not in present_groups)

    # ------------------------------------------------------------------
    # Group removal
    # ------------------------------------------------------------------

    def _tables_in_group(self, group_id: str) -> List[str]:
        item = self._scene.get_group_item(group_id) if self._scene else None
        if item is None:
            return []
        return [t.table_name for t, _pos in item._tables_inside()]

    def delete_group(self, group_id: str, with_tables: bool = False):
        """Remove a group frame; with_tables also removes from the diagram the
        tables it frames (never from the database)."""
        if not self._current_diagram or not self._scene:
            return
        names = self._tables_in_group(group_id) if with_tables else []
        self._push_undo(removed_tables=names, removed_groups=[group_id])
        for name in names:
            self._scene.remove_table(name)
            self._current_diagram.remove_table(name)
        self._scene.remove_group(group_id)
        self._current_diagram.groups = [
            g for g in self._current_diagram.groups if g.id != group_id
        ]
        self.mark_dirty()

    def ask_delete_group(self, group_id: str):
        """Delete key on a group: alone, or with the tables it frames?"""
        from PySide6.QtWidgets import QMessageBox
        if not self._scene or self._scene.get_group_item(group_id) is None:
            return
        names = self._tables_in_group(group_id)
        if not names:
            self.delete_group(group_id)
            return
        item = self._scene.get_group_item(group_id)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(tr("er_delete_group"))
        box.setText(tr("er_delete_group_question", name=item.name, count=len(names)))
        alone = box.addButton(tr("er_delete_group_alone"),
                              QMessageBox.ButtonRole.AcceptRole)
        both = box.addButton(tr("er_delete_group_with_tables", count=len(names)),
                             QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(tr("cancel"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(alone)
        box.exec()
        if box.clickedButton() is alone:
            self.delete_group(group_id)
        elif box.clickedButton() is both:
            self.delete_group(group_id, with_tables=True)

    def _fit_view(self):
        """Center and zoom to show all tables within the viewport."""
        if not self._scene:
            return
        rect = self._scene.itemsBoundingRect()
        if rect.isEmpty():
            return
        self._view.fitInView(rect.adjusted(-50, -50, 50, 50),
                             Qt.AspectRatioMode.KeepAspectRatio)

    def _toggle_fk_names(self):
        """Toggle FK name labels on/off."""
        if not self._scene:
            return
        self._show_fk_names = not self._show_fk_names
        self._scene.set_show_fk_names(self._show_fk_names)

    def _toggle_column_types(self):
        """Toggle display of column types in tables (compact vs detailed)."""
        if not self._scene:
            return
        self._show_column_types = not self._show_column_types
        self._scene.set_show_column_types(self._show_column_types)
        self.mark_dirty()

    def _toggle_group_fks(self):
        """Toggle grouping of multiple FKs between same table pair."""
        self._group_fks = not self._group_fks
        self._update_group_fks_icon()
        if not self._current_diagram:
            return
        # Rebuild from the in-memory model so pending layout edits survive
        self._collect_scene_state()
        self._current_diagram.group_fks = self._group_fks
        self._load_diagram(self._current_diagram.id, model=self._current_diagram)
        self.mark_dirty()

    def _reset_layout(self):
        """Clear every manual FK geometry on the current diagram and rerun the
        auto-layout. Display-only: table positions/sizes/groups untouched, NO
        database save — the user decides whether to persist via Save Diagram
        or to drop the result by reloading the diagram."""
        if not self._current_diagram or not self._scene:
            DialogHelper.warning(tr("er_no_diagram_selected"), parent=self)
            return
        if not DialogHelper.confirm(tr("er_reset_layout_confirm")):
            return
        self._scene.reset_all_routing()
        # Clear in-memory midpoints so "Save Diagram" after this truly commits
        # the reset. If the user reloads instead, DB midpoints are still there.
        self._current_diagram.fk_midpoints = []
        self.mark_dirty()
        try:
            w = self.window()
            while w is not None and not hasattr(w, 'status_bar'):
                w = w.parent()
            if w is not None and hasattr(w, 'status_bar'):
                w.status_bar.set_message(tr("er_layout_reset_done"))
        except Exception:
            pass

    def _add_group(self, at=None):
        """Create a new visual group frame in an empty spot of the diagram:
        from `at` (scene position of a right-click) when given, else from the
        top left of the visible area."""
        if not self._current_diagram or not self._scene:
            DialogHelper.warning(tr("er_no_diagram_selected"), parent=self)
            return

        from PySide6.QtWidgets import QInputDialog
        from ...database.models import ERDiagramGroup

        name, ok = QInputDialog.getText(
            self, tr("er_add_group"), tr("er_group_name_prompt"),
            text=tr("er_group_default_name")
        )
        if not ok or not name.strip():
            return
        name = name.strip()

        # A group moves the tables it frames: created over existing tables it
        # would capture them at once. It goes where nothing stands.
        view_rect = self._view.mapToScene(self._view.viewport().rect()).boundingRect()
        width, height = 360.0, 240.0
        scene = self._scene
        obstacles = [(it.scenePos().x(), it.scenePos().y(),
                      it.scenePos().x() + it.width, it.scenePos().y() + it.height)
                     for it in scene._table_items.values()]
        obstacles += [(gx, gy, gx + gw, gy + gh)
                      for (_gid, _name, gx, gy, gw, gh, _color) in scene.get_groups()]
        x, y = self.free_spot(
            width, height,
            (view_rect.left() if at is None else at.x() - 20,
             view_rect.top() if at is None else at.y() - 20,
             view_rect.right(), view_rect.bottom()),
            obstacles)

        group = ERDiagramGroup(name=name, x=x, y=y, width=width, height=height)
        self._push_undo(added_groups=[group.id])
        item = self._scene.add_group(group.id, group.name, group.x, group.y,
                                     group.width, group.height, group.color)
        self._view.ensureVisible(item, 40, 40)
        self._current_diagram.groups.append(group)
        self.mark_dirty()

    @staticmethod
    def free_spot(width: float, height: float, view, obstacles,
                  margin: float = 20.0, step: float = 40.0):
        """Top-left corner for a new width x height frame that covers nothing.

        Looks through the visible area `view` (x0, y0, x1, y1) from its top
        left, row by row. When the visible area has no room left, the frame
        goes to the left of everything, level with the top of the diagram.
        """
        def free(x, y):
            return not any(x - margin < o[2] and x + width + margin > o[0] and
                           y - margin < o[3] and y + height + margin > o[1]
                           for o in obstacles)

        x0, y0 = view[0] + margin, view[1] + margin
        y = y0
        while y + height <= view[3] - margin or y == y0:
            x = x0
            while x + width <= view[2] - margin or x == x0:
                if free(x, y):
                    return x, y
                x += step
            y += step
        if not obstacles:
            return x0, y0
        left = min(o[0] for o in obstacles)
        top = min(o[1] for o in obstacles)
        return left - width - 2 * margin, top

    def _on_group_geometry_changed(self, group_id: str, x: float, y: float,
                                    w: float, h: float):
        """Persist group position/size into the current diagram model."""
        if not self._current_diagram:
            return
        for g in self._current_diagram.groups:
            if g.id == group_id:
                g.x, g.y, g.width, g.height = x, y, w, h
                break
        self.mark_dirty()

    def _update_group_fks_icon(self):
        """Swap toolbar icon based on current grouping state."""
        if hasattr(self, '_group_fks_btn') and self._group_fks_btn is not None:
            from ...utils.image_loader import get_icon
            name = "link_grouped" if self._group_fks else "link_multi"
            icon = get_icon(name, size=20)
            if icon:
                self._group_fks_btn.setIcon(icon)
            tooltip = tr("er_ungroup_fks") if self._group_fks else tr("er_group_fks")
            self._group_fks_btn.setToolTip(tooltip)

    def _export_png(self):
        """Export diagram to PNG."""
        if not self._scene:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export PNG", "", "PNG Files (*.png)")
        if path:
            if export_to_png(self._scene, path):
                DialogHelper.info(f"Exported to {path}", parent=self)

    def _export_svg(self):
        """Export diagram to SVG."""
        if not self._scene:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export SVG", "", "SVG Files (*.svg)")
        if path:
            if export_to_svg(self._scene, path):
                DialogHelper.info(f"Exported to {path}", parent=self)

    def _delete_diagram(self, diagram_id: Optional[str] = None):
        """Delete a diagram: the open one from the toolbar, any one from the tree."""
        # The toolbar connects this to clicked(bool) — ignore that argument
        if not isinstance(diagram_id, str):
            diagram_id = None
        config_db = get_config_db()
        if diagram_id and (not self._current_diagram
                           or diagram_id != self._current_diagram.id):
            target = config_db.get_er_diagram(diagram_id)
            if target is None:
                return
            name, is_current = target.name, False
        else:
            if not self._current_diagram:
                return
            diagram_id = self._current_diagram.id
            name, is_current = self._current_diagram.name, True

        if not DialogHelper.confirm(f"Delete diagram '{name}'?"):
            return

        config_db.delete_er_diagram(diagram_id)
        if is_current:
            self._current_diagram = None
            self._dirty = False
            self._scene = None
            self._view.setScene(None)
        self._load_diagram_list()

    # ------------------------------------------------------------------
    # Public API for cross-context display (see ARCHITECTURE.md §2)
    # ------------------------------------------------------------------

    def refresh_previews(self):
        """Rebuild any open preview tab whose diagram was saved since.

        Called after a save and on a workspace refresh: a preview left open in
        another view would otherwise keep showing the layout it was built with.
        """
        config_db = get_config_db()
        for tabs in list(self._preview_tab_widgets):
            try:
                count = tabs.count()
            except RuntimeError:
                self._preview_tab_widgets.remove(tabs)  # C++ side already gone
                continue
            for i in range(count):
                page = tabs.widget(i)
                did = getattr(page, '_er_diagram_id', None)
                if not did:
                    continue
                fresh = config_db.get_er_diagram(did)
                if fresh is None:
                    continue
                if getattr(page, '_er_diagram_updated_at', None) != fresh.updated_at:
                    was_current = (tabs.currentIndex() == i)
                    tabs.removeTab(i)
                    page.deleteLater()
                    self.render_diagram(fresh, tabs)
                    if not was_current:
                        tabs.setCurrentIndex(0)
                    return  # indices shifted; a further pass will catch the rest

    def render_diagram(self, diagram: ERDiagram, target_tab_widget) -> bool:
        """Render a diagram read-only in a tab of another container.

        Mirrors how a saved query opens its results in a workspace tab: the
        preview lives where the user is, editing stays in the ER Diagrams view.
        Re-selects the tab if this diagram is already open there.

        Args:
            diagram: the ERDiagram to render
            target_tab_widget: QTabWidget receiving the preview tab
        """
        if diagram is None or target_tab_widget is None:
            return False

        full = get_config_db().get_er_diagram(diagram.id) or diagram

        # Already open? Bring it forward — unless the diagram was saved since,
        # in which case the tab shows a stale layout and must be rebuilt.
        for i in range(target_tab_widget.count()):
            widget = target_tab_widget.widget(i)
            if getattr(widget, '_er_diagram_id', None) != diagram.id:
                continue
            if getattr(widget, '_er_diagram_updated_at', None) == full.updated_at:
                target_tab_widget.setCurrentIndex(i)
                return True
            target_tab_widget.removeTab(i)
            widget.deleteLater()
            break

        scene = self.build_scene(full)
        if scene is None:
            return False

        # Read-only: nothing here can be saved, so nothing here pretends to be
        # editable. Hovering a link still lists its FK columns.
        scene.set_read_only(True)

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        bar = QHBoxLayout()
        bar.setContentsMargins(8, 4, 8, 4)
        hint = QLabel(tr("er_preview_readonly"))
        hint.setEnabled(False)
        bar.addWidget(hint)
        bar.addStretch()
        edit_btn = QPushButton(tr("er_edit_diagram"))
        edit_btn.clicked.connect(lambda: self.open_diagram(diagram.id))
        bar.addWidget(edit_btn)
        layout.addLayout(bar)

        view = ZoomableGraphicsView()
        view.setDragMode(QGraphicsView.DragMode.NoDrag)
        view.setScene(scene)
        layout.addWidget(view)

        # The overlay must live on THIS view: the manager's own popup is a child
        # of the editing view and would render off-screen here.
        overlay = FKHoverOverlay(view)
        overlay.attach(scene)

        # Keep references alive and let us find the tab again
        page._er_diagram_scene = scene
        page._er_diagram_id = diagram.id
        page._er_diagram_updated_at = full.updated_at
        page._er_hover_overlay = overlay

        if target_tab_widget not in self._preview_tab_widgets:
            self._preview_tab_widgets.append(target_tab_widget)

        index = target_tab_widget.addTab(page, diagram.name)
        target_tab_widget.setCurrentIndex(index)
        self._fit_scene_in(view, scene)
        return True

    def show_diagram(self, diagram: ERDiagram, target_viewer=None,
                     target_tab_widget=None):
        """Display a diagram in another container.

        Args:
            diagram: the ERDiagram to display
            target_viewer: ObjectViewerWidget receiving the details
            target_tab_widget: QTabWidget receiving a rendered preview tab
        """
        if diagram is None:
            return
        if target_tab_widget is not None:
            self.render_diagram(diagram, target_tab_widget)
            return
        if target_viewer is None:
            return
        config_db = get_config_db()
        db_conn = config_db.get_database_connection(diagram.connection_id)
        location = diagram.database_name or (db_conn.name if db_conn else "")
        obj_type = f"ER Diagram ({location})" if location else "ER Diagram"

        n_tables = len(diagram.tables)
        if not n_tables:
            # Workspace listings load diagrams without their children
            full = config_db.get_er_diagram(diagram.id)
            n_tables = len(full.tables) if full else 0

        description = diagram.description or ""
        summary = tr("er_table_count").format(count=n_tables)
        target_viewer.show_details(
            name=diagram.name,
            obj_type=obj_type,
            description=f"{description}\n\n{summary}".strip(),
            created=diagram.created_at or "",
            updated=diagram.updated_at or "",
        )

    def get_diagram_context_actions(self, diagram: ERDiagram, parent,
                                    target_viewer=None,
                                    target_tab_widget=None) -> List[QAction]:
        """Context menu actions for a diagram, usable from any view.

        Keeps the behaviour in this manager instead of duplicating it in the
        workspace tree.
        """
        actions: List[QAction] = []
        if diagram is None:
            return actions

        if target_tab_widget is not None:
            preview_action = QAction(tr("er_preview_diagram"), parent)
            preview_action.triggered.connect(
                lambda: self.render_diagram(diagram, target_tab_widget))
            actions.append(preview_action)

        edit_action = QAction(tr("er_edit_diagram"), parent)
        edit_action.triggered.connect(lambda: self.open_diagram(diagram.id))
        actions.append(edit_action)

        view_action = QAction(tr("er_view_details"), parent)
        view_action.triggered.connect(
            lambda: self.show_diagram(diagram, target_viewer))
        actions.append(view_action)

        rename_action = QAction(tr("er_rename_diagram"), parent)
        rename_action.triggered.connect(lambda: self._rename_diagram(diagram.id))
        actions.append(rename_action)

        return actions

    def open_diagram(self, diagram_id: str, confirm: bool = True):
        """Open a diagram by id for editing, from anywhere in the app.

        Switching views moves the user out of where they were, so it is
        announced rather than done behind their back. Unsaved changes on the
        currently open diagram are guarded first, then this view is brought to
        the front — otherwise the diagram would load out of sight.

        Args:
            diagram_id: diagram to edit
            confirm: ask before switching views (False when the caller already did)
        """
        name = ""
        current = get_config_db().get_er_diagram(diagram_id)
        if current is not None:
            name = current.name
        if confirm and not DialogHelper.confirm(
                tr("er_switch_to_edit_confirm").format(name=name),
                title=tr("er_switch_to_edit_title"), parent=self):
            return

        if not self._current_diagram or self._current_diagram.id != diagram_id:
            if not self._confirm_discard_changes():
                return
            self._load_diagram(diagram_id)
        self.edit_requested.emit(diagram_id)

    def refresh(self):
        """Refresh the diagram list."""
        self._load_diagram_list()
