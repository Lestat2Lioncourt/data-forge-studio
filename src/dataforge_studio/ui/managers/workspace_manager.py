"""
Workspace Manager - Managing workspaces and their resources.

Uses ObjectViewerWidget for unified content display (same as RootFolderManager).
"""

from pathlib import Path
from typing import Optional, TYPE_CHECKING, Any
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QSplitter, QTreeWidget, QTreeWidgetItem,
    QLabel, QMenu, QFileDialog, QTabWidget, QLineEdit
)
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction

from ..widgets.toolbar_builder import ToolbarBuilder
from ..widgets.dialog_helper import DialogHelper
from ..widgets.tree_populator import TreePopulator
from ..widgets.object_viewer_widget import ObjectViewerWidget
from ..widgets.pinnable_panel import PinnablePanel
from ..core.i18n_bridge import tr
from ..utils.tree_helpers import (
    populate_tree_with_local_folder,
    populate_tree_with_remote_files,
)
from ...database.config_db import get_config_db, Workspace, Script
from ...database.models.workspace_resource import WorkspaceFileRoot, WorkspaceDatabase
from ...utils.image_loader import get_icon, get_database_icon, get_database_icon_with_dot, get_auto_color, get_accent_color
from ..utils.tree_item_builders import (
    get_database_display_icon, get_database_display_name,
    get_rootfolder_display_icon,
    get_query_display_icon, get_query_display_name,
    get_script_display_icon, get_script_display_name,
    get_job_display_icon, get_job_display_name,
    get_category_display_icon,
)
from ...utils.workspace_export import (
    export_workspace_to_json, save_export_to_file, get_export_summary,
    load_import_from_file, check_workspace_conflict, import_workspace_from_json,
    ImportConflictMode, get_import_summary
)
from ...constants import QUERY_PREVIEW_LIMIT
from ...utils.db_capabilities import is_multi_database_server

import logging
import sqlite3
import uuid
logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from .database_manager import DatabaseManager
    from .rootfolder_manager import RootFolderManager
    from .scripts_manager import ScriptsManager
    from .jobs_manager import JobsManager


class WorkspaceManager(QWidget):
    """
    Workspace manager - browse and manage workspaces and their resources.

    Layout:
    - TOP: Toolbar (New, Rename, Delete, Refresh)
    - LEFT: Tree (workspaces > databases/queries/rootfolders)
    - RIGHT: ObjectViewerWidget (unified content display)
    """


    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)

        self.config_db = get_config_db()
        self._loaded = False
        self._current_workspace_id = None
        self._current_item: Optional[Workspace] = None

        self._database_manager: Optional["DatabaseManager"] = None
        self._rootfolder_manager: Optional["RootFolderManager"] = None
        self._ftproot_manager: Optional["FTPRootManager"] = None
        self._scripts_manager: Optional["ScriptsManager"] = None
        self._jobs_manager: Optional["JobsManager"] = None

        # Pending FTP loads: {ftp_root_id: (parent_item, remote_path)}
        self._pending_ftp_loads_map: dict = {}

        # Filter state
        self._filter_pending_pattern: Optional[str] = None  # Pattern waiting for FTP loads
        self._filter_debounce_timer: Optional["QTimer"] = None  # Debounce timer for filter input

        self._setup_ui()

    def set_managers(
        self,
        database_manager: Optional["DatabaseManager"] = None,
        rootfolder_manager: Optional["RootFolderManager"] = None,
        ftproot_manager: Optional["FTPRootManager"] = None,
        scripts_manager: Optional["ScriptsManager"] = None,
        jobs_manager: Optional["JobsManager"] = None,
        er_diagram_manager: Optional[QWidget] = None
    ):
        """Set references to managers for delegation."""
        self._database_manager = database_manager
        self._rootfolder_manager = rootfolder_manager
        self._ftproot_manager = ftproot_manager
        self._scripts_manager = scripts_manager
        self._jobs_manager = jobs_manager
        self._er_diagram_manager = er_diagram_manager

        # Connect to FTPRootManager's connection signals
        if self._ftproot_manager:
            self._ftproot_manager.connection_established.connect(
                self._on_ftp_connection_established
            )
            self._ftproot_manager.connection_failed.connect(
                self._on_ftp_connection_failed
            )

        # Refresh workspace tree when a query is saved (auto-linked)
        if self._database_manager:
            self._database_manager.query_saved.connect(self._on_query_saved_from_workspace)

    def showEvent(self, event):
        """Lazy-load data on first show."""
        super().showEvent(event)
        if not self._loaded:
            self._loaded = True
            from PySide6.QtCore import QTimer
            QTimer.singleShot(100, self._load_workspaces)

    # ==================== ManagerProtocol Implementation ====================

    def refresh(self) -> None:
        self._refresh()
        # Preview tabs are not part of the tree: revalidate them too
        self.refresh_previews()

    def set_workspace_filter(self, workspace_id: Optional[str]) -> None:
        pass  # WorkspaceManager doesn't filter by workspace

    def get_workspace_filter(self) -> Optional[str]:
        return None

    def get_current_item(self) -> Optional[Workspace]:
        return self._current_item

    def clear_selection(self) -> None:
        self._current_item = None
        self._current_workspace_id = None
        self.workspace_tree.clearSelection()

    # ==================== UI Setup ====================

    def _setup_ui(self):
        """Setup UI components."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        # Toolbar
        toolbar_builder = ToolbarBuilder(self)
        toolbar_builder.add_button("New", self._new_workspace, icon="add.png")
        toolbar_builder.add_button("Edit", self._edit_workspace, icon="edit.png")
        toolbar_builder.add_button("Delete", self._delete_workspace, icon="delete.png")
        toolbar_builder.add_separator()
        toolbar_builder.add_button("Import", self._import_workspace, icon="import.png")
        toolbar_builder.add_separator()
        toolbar_builder.add_button(tr("btn_refresh"), self._refresh, icon="refresh.png")
        toolbar_builder.add_separator()
        toolbar_builder.add_button(tr("export_all_results_excel"),
                                   self._export_all_results_excel,
                                   icon="download.png")

        self.toolbar = toolbar_builder.build()
        layout.addWidget(self.toolbar)

        # Main splitter
        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter.setHandleWidth(6)
        self.main_splitter.setChildrenCollapsible(False)

        # Left panel: Pinnable panel with workspace tree
        self.left_panel = PinnablePanel(
            title=tr("menu_workspaces"),
            icon_name="workspace.png"
        )
        self.left_panel.set_normal_width(350)

        # Tree widget inside the pinnable panel
        tree_container = QWidget()
        tree_layout = QVBoxLayout(tree_container)
        tree_layout.setContentsMargins(0, 0, 0, 0)
        tree_layout.setSpacing(4)

        # Filter input
        self.filter_input = QLineEdit()
        self.filter_input.setPlaceholderText("Filtre: *valeur* ou valeur")
        self.filter_input.setClearButtonEnabled(True)
        self.filter_input.textChanged.connect(self._on_filter_changed)
        tree_layout.addWidget(self.filter_input)

        self.workspace_tree = QTreeWidget()
        self.workspace_tree.setHeaderHidden(True)
        self.workspace_tree.setIndentation(20)
        # A workspace unfolds into its resources: it shows the expand marker
        self.workspace_tree.setRootIsDecorated(True)
        self.workspace_tree.setExpandsOnDoubleClick(False)
        self.workspace_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.workspace_tree.customContextMenuRequested.connect(self._on_tree_context_menu)
        self.workspace_tree.itemClicked.connect(self._on_tree_click)
        self.workspace_tree.itemDoubleClicked.connect(self._on_tree_double_click)
        self.workspace_tree.itemExpanded.connect(self._on_item_expanded)
        tree_layout.addWidget(self.workspace_tree)

        self.left_panel.set_content(tree_container)
        self.main_splitter.addWidget(self.left_panel)

        # Right panel: Tab widget for queries (like DatabaseManager)
        from ..widgets.editable_tab_widget import EditableTabWidget
        self.tab_widget = EditableTabWidget()
        self.tab_widget.setTabsClosable(True)
        self.tab_widget.setMovable(True)
        self.tab_widget.tabCloseRequested.connect(self._close_tab)
        self.tab_widget.set_protected_tabs({0})  # Preview tab
        self.tab_widget.setMinimumWidth(200)
        self.tab_widget.enable_new_tab_button()
        self.tab_widget.newTabRequested.connect(self._on_new_query_tab_requested)

        # Add welcome/preview tab with ObjectViewerWidget
        self.object_viewer = ObjectViewerWidget()
        self.tab_widget.addTab(self.object_viewer, "Info")

        self.main_splitter.addWidget(self.tab_widget)

        # Set splitter proportions
        self.main_splitter.setSizes([350, 850])
        self.main_splitter.setStretchFactor(0, 0)
        self.main_splitter.setStretchFactor(1, 1)

        layout.addWidget(self.main_splitter)

    def _on_new_tab_requested(self):
        """Create a new query tab via the "+" button."""
        if self._database_manager:
            self._database_manager._new_query_tab(
                target_tab_widget=self.tab_widget,
                workspace_id=self._current_workspace_id
            )

    def _close_tab(self, index: int):
        """Close a tab (but not the Preview tab)."""
        if index == 0:  # Don't close Preview tab
            return

        widget = self.tab_widget.widget(index)
        self.tab_widget.removeTab(index)
        if widget:
            if hasattr(widget, 'cleanup'):
                widget.cleanup()
            widget.deleteLater()

    def _on_new_query_tab_requested(self):
        """Handle '+' button click — create new query tab via DatabaseManager."""
        if self._database_manager:
            self._database_manager._new_query_tab(
                target_tab_widget=self.tab_widget,
                workspace_id=self._current_workspace_id
            )

    # ==================== Tree Filtering ====================

    def _on_filter_changed(self, text: str):
        """Handle filter input change with debounce."""
        from PySide6.QtCore import QTimer

        # Cancel any pending debounce timer
        if self._filter_debounce_timer:
            self._filter_debounce_timer.stop()
            self._filter_debounce_timer.deleteLater()
            self._filter_debounce_timer = None

        pattern = text.strip()

        # If empty, immediately clear filter (no debounce needed)
        if not pattern:
            self._filter_pending_pattern = None
            self._pending_ftp_loads_map.clear()
            self._set_all_items_visible(self.workspace_tree.invisibleRootItem())
            self._collapse_all(self.workspace_tree.invisibleRootItem())
            self._show_status_message("")
            return

        # Show typing indicator
        self._show_status_message("⌨ Saisie en cours...", timeout=0)

        # Debounce: wait 400ms after last keystroke before filtering
        self._filter_debounce_timer = QTimer()
        self._filter_debounce_timer.setSingleShot(True)
        self._filter_debounce_timer.timeout.connect(lambda: self._execute_filter(pattern))
        self._filter_debounce_timer.start(400)

    def _execute_filter(self, text: str):
        """Execute the actual filter after debounce delay."""
        import fnmatch

        self._filter_debounce_timer = None
        pattern = text.lower()

        # Add wildcards if not present
        if "*" not in pattern and "?" not in pattern:
            pattern = f"*{pattern}*"

        # Store pattern for async FTP loading
        self._filter_pending_pattern = pattern
        self._pending_ftp_loads_map.clear()

        # Check if we need to load lazy items
        has_lazy = self._has_lazy_items(self.workspace_tree.invisibleRootItem())
        if has_lazy:
            self._show_status_message(tr("ws_loading_workspace"), timeout=0)

        # First, expand all items with dummy children to load content
        self._expand_all_lazy_items(self.workspace_tree.invisibleRootItem())

        # Small delay to let expansion handlers complete, then filter
        from PySide6.QtCore import QTimer
        QTimer.singleShot(100, lambda: self._apply_filter(pattern))

    def _expand_all_lazy_items(self, parent: QTreeWidgetItem):
        """Expand all items that have dummy children (trigger lazy loading)."""
        for i in range(parent.childCount()):
            child = parent.child(i)
            # Check if has dummy child
            if TreePopulator.has_dummy_child(child):
                child.setExpanded(True)  # Triggers _on_item_expanded
            # Recurse into children
            self._expand_all_lazy_items(child)

    def _apply_filter(self, pattern: str):
        """Apply filter pattern to tree after content is loaded."""
        # Check if pattern changed while loading
        if self._filter_pending_pattern != pattern:
            return  # Pattern changed, abort this filter

        # Expand any remaining lazy items (from newly loaded content)
        has_lazy = self._has_lazy_items(self.workspace_tree.invisibleRootItem())
        if has_lazy:
            self._expand_all_lazy_items(self.workspace_tree.invisibleRootItem())
            from PySide6.QtCore import QTimer
            QTimer.singleShot(100, lambda: self._apply_filter(pattern))
            return

        # Check for pending FTP loads
        if self._pending_ftp_loads_map:
            self._show_status_message(
                tr("ws_ftp_connecting", count=len(self._pending_ftp_loads_map)),
                timeout=0
            )
            from PySide6.QtCore import QTimer
            QTimer.singleShot(500, lambda: self._apply_filter(pattern))
            return

        # All content loaded, apply filter
        self._filter_tree_recursive(self.workspace_tree.invisibleRootItem(), pattern)

        # Clear filter state and show result
        self._filter_pending_pattern = None
        match_count = self._count_visible_items(self.workspace_tree.invisibleRootItem())
        self._show_status_message(tr("ws_filter_applied", count=match_count))

    def _has_lazy_items(self, parent: QTreeWidgetItem) -> bool:
        """Check if any items still have dummy children."""
        for i in range(parent.childCount()):
            child = parent.child(i)
            if TreePopulator.has_dummy_child(child):
                return True
            if self._has_lazy_items(child):
                return True
        return False

    def _filter_tree_recursive(self, parent: QTreeWidgetItem, pattern: str) -> bool:
        """
        Recursively filter tree items.
        Returns True if this item or any descendant matches.
        """
        import fnmatch

        any_child_visible = False

        for i in range(parent.childCount()):
            child = parent.child(i)
            item_text = child.text(0).lower()

            # Skip dummy items
            data = child.data(0, Qt.ItemDataRole.UserRole)
            if data and data.get("type") == "dummy":
                child.setHidden(True)
                continue

            # Check if this item matches
            item_matches = fnmatch.fnmatch(item_text, pattern)

            # Recursively check children
            child_matches = self._filter_tree_recursive(child, pattern)

            # Item is visible if it matches OR any child matches
            is_visible = item_matches or child_matches
            child.setHidden(not is_visible)

            # Expand items with matching children (to show the matches)
            if child_matches:
                child.setExpanded(True)

            if is_visible:
                any_child_visible = True

        return any_child_visible

    def _set_all_items_visible(self, parent: QTreeWidgetItem):
        """Make all items visible (clear filter)."""
        for i in range(parent.childCount()):
            child = parent.child(i)
            # Hide dummy items, show everything else
            data = child.data(0, Qt.ItemDataRole.UserRole)
            if data and data.get("type") == "dummy":
                continue
            child.setHidden(False)
            self._set_all_items_visible(child)

    def _collapse_all(self, parent: QTreeWidgetItem):
        """Collapse all items."""
        for i in range(parent.childCount()):
            child = parent.child(i)
            child.setExpanded(False)
            self._collapse_all(child)

    def _count_visible_items(self, parent: QTreeWidgetItem) -> int:
        """Count visible (non-hidden) leaf items."""
        count = 0
        for i in range(parent.childCount()):
            child = parent.child(i)
            if child.isHidden():
                continue
            # Skip dummy items
            data = child.data(0, Qt.ItemDataRole.UserRole)
            if data and data.get("type") == "dummy":
                continue
            # Count leaf items (no visible children) or recurse
            child_count = self._count_visible_items(child)
            if child_count == 0:
                count += 1  # Leaf item
            else:
                count += child_count
        return count

    def _show_status_message(self, message: str, timeout: int = 5000):
        """Show message in the main window status bar."""
        try:
            from PySide6.QtWidgets import QApplication
            main_window = QApplication.activeWindow()
            if main_window and hasattr(main_window, 'statusBar'):
                main_window.statusBar().showMessage(message, timeout)
        except Exception:
            pass

    # ==================== Tree Loading ====================

    def _load_workspaces(self):
        """Load all workspaces into tree."""
        self.workspace_tree.clear()
        workspaces = self.config_db.get_all_workspaces()

        # Put auto_connect (favorite) workspace first
        workspaces.sort(key=lambda w: (not getattr(w, 'auto_connect', False), w.name))

        for ws in workspaces:
            self._add_workspace_to_tree(ws)

        # Auto-expand: favorite workspace, or the only one if there's just one
        favorite_item = None
        for i in range(self.workspace_tree.topLevelItemCount()):
            item = self.workspace_tree.topLevelItem(i)
            data = item.data(0, Qt.ItemDataRole.UserRole)
            ws = data.get("workspace_obj") if data else None
            if ws and getattr(ws, 'auto_connect', False):
                favorite_item = item
                break

        if favorite_item:
            self.workspace_tree.setCurrentItem(favorite_item)
            self._auto_expand_workspace(favorite_item)
        elif self.workspace_tree.topLevelItemCount() == 1:
            ws_item = self.workspace_tree.topLevelItem(0)
            self.workspace_tree.setCurrentItem(ws_item)
            self._auto_expand_workspace(ws_item)

    def _auto_expand_workspace(self, ws_item: QTreeWidgetItem):
        """Expand workspace with categories visible, collapse all others."""
        # Collapse all other workspaces and their descendants
        for i in range(self.workspace_tree.topLevelItemCount()):
            top_item = self.workspace_tree.topLevelItem(i)
            if top_item != ws_item:
                self._collapse_all(top_item)
                top_item.setExpanded(False)

        # Expand the selected workspace (triggers lazy loading via _on_item_expanded)
        ws_item.setExpanded(True)

        # Expand each category node (but not deeper)
        for i in range(ws_item.childCount()):
            child = ws_item.child(i)
            data = child.data(0, Qt.ItemDataRole.UserRole)
            if data and data.get("type") == "resource_category":
                child.setExpanded(True)

    def _add_workspace_to_tree(self, workspace: Workspace):
        """Add a workspace to the tree."""
        ws_item = QTreeWidgetItem(self.workspace_tree)
        ws_icon = get_icon("workspace.png", size=16) or get_icon("folder.png", size=16)
        if ws_icon:
            ws_item.setIcon(0, ws_icon)

        # Show auto_connect indicator (handle missing attribute for old data)
        display_name = workspace.name
        auto_connect = getattr(workspace, 'auto_connect', False)
        if auto_connect:
            display_name = f"⚡ {workspace.name}"

        ws_item.setText(0, display_name)
        # Workspaces are the headings of this tree: slightly larger than the
        # resources they hold, relative to whatever font the theme gives it
        font = self.workspace_tree.font()
        if font.pointSizeF() > 0:
            font.setPointSizeF(font.pointSizeF() + 2)
        elif font.pixelSize() > 0:
            font.setPixelSize(font.pixelSize() + 3)
        font.setWeight(font.Weight.DemiBold)
        ws_item.setFont(0, font)
        ws_item.setData(0, Qt.ItemDataRole.UserRole, {
            "type": "workspace",
            "id": workspace.id,
            "workspace_obj": workspace
        })

        if auto_connect:
            ws_item.setToolTip(0, tr("ws_auto_connect_tooltip"))

        TreePopulator.add_dummy_child(ws_item)

    def _load_workspace_resources(self, ws_item: QTreeWidgetItem, workspace_id: str):
        """Load resources for a workspace, grouped by category."""
        # Databases — grouped by server. Multi-database connections (SQL Server,
        # MySQL/MariaDB) show a server node with one child per linked database;
        # single-database connections show a single node.
        # See docs/PLAN_WORKSPACE_DB_GRANULARITY.md.
        ws_databases = self.config_db.get_workspace_databases_with_context(workspace_id)
        if ws_databases:
            # Pre-pass: normalize legacy server-level ('') links for multi-db
            # connections that ALREADY have a live connection (never forces one).
            if self._normalize_connected_server_links(workspace_id, ws_databases):
                ws_databases = self.config_db.get_workspace_databases_with_context(workspace_id)

            db_cat = self._create_category_item(ws_item, "Databases", "database.png", len(ws_databases))
            self._populate_workspace_databases(db_cat, ws_databases)

        # Queries
        queries = self.config_db.get_workspace_queries(workspace_id)
        if queries:
            q_cat = self._create_category_item(ws_item, "Queries", "query.png", len(queries))
            self._add_queries_grouped_by_category(q_cat, queries)

        # Scripts
        scripts = self.config_db.get_workspace_scripts(workspace_id)
        if scripts:
            s_cat = self._create_category_item(ws_item, "Scripts", "script.png", len(scripts))
            self._add_scripts_grouped_by_type(s_cat, scripts)

        # Jobs
        jobs = self.config_db.get_workspace_jobs(workspace_id)
        if jobs:
            j_cat = self._create_category_item(ws_item, "Jobs", "jobs.png", len(jobs))
            self._add_jobs_grouped_by_type(j_cat, jobs)

        # ER Diagrams
        er_diagrams = self.config_db.get_workspace_er_diagrams(workspace_id)
        if er_diagrams:
            d_cat = self._create_category_item(
                ws_item, "ER Diagrams", "diagram.png", len(er_diagrams))
            # A diagram is only identified by its name together with where it
            # comes from: two bases (test / production) can each hold a
            # diagram of the same name. With a single source the origin is
            # written after the name; with several, diagrams are grouped
            # under their source, as in the diagram manager.
            conn_names = {c.id: c.name
                          for c in self.config_db.get_all_database_connections()}
            sources = self.diagram_sources(er_diagrams, conn_names)
            grouped = len(sources) > 1
            d_icon = get_icon("diagram.png", size=16)
            src_icon = get_icon("database.png", size=16)
            for source, diagrams in sources.items():
                parent = d_cat
                if grouped:
                    parent = QTreeWidgetItem(d_cat)
                    if src_icon:
                        parent.setIcon(0, src_icon)
                    parent.setText(0, f"{source} ({len(diagrams)})")
                    parent.setData(0, Qt.ItemDataRole.UserRole,
                                   {"type": "er_diagram_source"})
                    parent.setExpanded(True)
                for diagram in diagrams:
                    d_item = QTreeWidgetItem(parent)
                    if d_icon:
                        d_item.setIcon(0, d_icon)
                    label = diagram.name if grouped else f"{diagram.name}  ({source})"
                    d_item.setText(0, label)
                    d_item.setToolTip(
                        0, f"{diagram.description or diagram.name}\n{source}")
                    d_item.setData(0, Qt.ItemDataRole.UserRole, {
                        "type": "er_diagram",
                        "id": diagram.id,
                        "resource_obj": diagram
                    })

        # RootFolders
        ws_file_roots = self.config_db.get_workspace_file_roots_with_context(workspace_id)
        if ws_file_roots:
            rf_cat = self._create_category_item(ws_item, "RootFolders", "RootFolders.png", len(ws_file_roots))
            for ws_fr in ws_file_roots:
                fr = ws_fr.file_root
                fr_item = QTreeWidgetItem(rf_cat)
                fr_icon = get_rootfolder_display_icon()
                if fr_icon:
                    fr_item.setIcon(0, fr_icon)
                fr_item.setText(0, ws_fr.display_name)

                full_path = Path(fr.path)
                if ws_fr.subfolder_path:
                    full_path = full_path / ws_fr.subfolder_path

                fr_item.setData(0, Qt.ItemDataRole.UserRole, {
                    "type": "rootfolder",
                    "id": fr.id,
                    "subfolder_path": ws_fr.subfolder_path,
                    "full_path": str(full_path),
                    "resource_obj": fr,
                    "ws_file_root": ws_fr
                })
                TreePopulator.add_dummy_child(fr_item)

        # FTP Roots (with dummy child for expansion/navigation)
        ws_ftp_roots = self.config_db.get_workspace_ftp_roots_with_context(workspace_id)
        if ws_ftp_roots:
            ftp_cat = self._create_category_item(ws_item, "FTP", "ftp.png", len(ws_ftp_roots))
            for ws_ftp in ws_ftp_roots:
                ftp = ws_ftp.ftp_root
                ftp_item = QTreeWidgetItem(ftp_cat)
                if self._ftproot_manager:
                    ftp_icon = self._ftproot_manager.get_ftp_icon(ftp.id)
                    if ftp_icon:
                        ftp_item.setIcon(0, ftp_icon)
                ftp_item.setText(0, ws_ftp.display_name)
                ftp_item.setData(0, Qt.ItemDataRole.UserRole, {
                    "type": "ftproot",
                    "id": ftp.id,
                    "subfolder_path": ws_ftp.subfolder_path,
                    "full_remote_path": ws_ftp.full_remote_path,
                    "resource_obj": ftp,
                    "ws_ftp_root": ws_ftp
                })
                TreePopulator.add_dummy_child(ftp_item)

    @staticmethod
    def diagram_sources(diagrams, conn_names) -> dict:
        """Diagrams by origin, "connection / database", both sorted by name.
        The connection is part of it: a test and a production server usually
        hold a database of the same name."""
        sources = {}
        for d in diagrams:
            conn = conn_names.get(d.connection_id, "?")
            source = f"{conn} / {d.database_name}" if d.database_name else conn
            sources.setdefault(source, []).append(d)
        return {k: sorted(v, key=lambda d: d.name.lower())
                for k, v in sorted(sources.items(), key=lambda kv: kv[0].lower())}

    def _create_category_item(self, parent: QTreeWidgetItem, name: str, icon_name: str, count: int) -> QTreeWidgetItem:
        """Create a category grouping item under a workspace."""
        cat_item = QTreeWidgetItem(parent)
        icon = get_icon(icon_name, size=20)
        if icon:
            cat_item.setIcon(0, icon)
        cat_item.setText(0, f"{name} ({count})")
        font = cat_item.font(0)
        font.setBold(True)
        font.setPointSize(font.pointSize() + 1)
        cat_item.setFont(0, font)
        cat_item.setData(0, Qt.ItemDataRole.UserRole, {
            "type": "resource_category",
            "name": name
        })
        return cat_item

    # ==================== Database grouping (by server) ====================

    def _group_databases_by_connection(self, ws_databases: list) -> list:
        """Group WorkspaceDatabase entries by connection id, preserving order.

        Returns a list of (connection, [WorkspaceDatabase, ...]) tuples.
        """
        groups = []
        index = {}
        for ws_db in ws_databases:
            conn = ws_db.connection
            if conn is None:
                continue
            if conn.id not in index:
                index[conn.id] = len(groups)
                groups.append((conn, []))
            groups[index[conn.id]][1].append(ws_db)
        return groups

    def _enumerate_databases(self, db_conn, connection) -> list:
        """Return the list of database names on a server, or [] on failure."""
        try:
            from ...database.schema_loaders import SchemaLoaderFactory
            loader = SchemaLoaderFactory.create(
                db_conn.db_type, connection, db_conn.id, db_conn.name
            )
            if loader:
                return loader.get_databases() or []
        except Exception as e:
            logger.warning(f"Could not enumerate databases for {db_conn.name}: {e}")
        return []

    def _normalize_connected_server_links(self, workspace_id: str, ws_databases: list) -> bool:
        """Convert legacy server-level ('') links into per-database links.

        Only for multi-database connections that ALREADY have an open connection
        (never forces a new one). Returns True if anything changed.
        """
        if not self._database_manager:
            return False
        changed = False
        for conn, entries in self._group_databases_by_connection(ws_databases):
            has_server_link = any(not e.database_name for e in entries)
            if not has_server_link or not is_multi_database_server(conn.db_type):
                continue
            connection = self._database_manager.connections.get(conn.id)
            if not connection:
                continue  # offline — normalized lazily on first successful expand
            names = self._enumerate_databases(conn, connection)
            if names and self.config_db.replace_server_link_with_databases(
                workspace_id, conn.id, names
            ):
                changed = True
        return changed

    def _populate_workspace_databases(self, db_cat: QTreeWidgetItem, ws_databases: list):
        """Build database nodes under the category, grouping multi-db servers."""
        for i, (conn, entries) in enumerate(self._group_databases_by_connection(ws_databases)):
            multi = is_multi_database_server(conn.db_type)
            specifics = [e for e in entries if e.database_name]
            has_server_link = any(not e.database_name for e in entries)

            if not multi:
                # Single-database connection: one node directly (no server level)
                self._add_workspace_db_leaf(db_cat, entries[0], i)
                continue

            if specifics and not has_server_link:
                # Normalized multi-db server: server node + one child per database
                server_item = self._add_workspace_server_node(db_cat, conn, i)
                for ws_db in specifics:
                    self._add_workspace_db_leaf(server_item, ws_db, i)
            else:
                # Legacy server-level link not yet normalized (offline). Render a
                # single node that loads the full server on expand; it normalizes
                # itself (persists per-database links) once the connection succeeds.
                server_entry = WorkspaceDatabase(connection=conn, database_name="")
                self._add_workspace_db_leaf(db_cat, server_entry, i, pending_server=True)

    def _add_workspace_server_node(self, parent: QTreeWidgetItem, conn, index: int) -> QTreeWidgetItem:
        """Create a pure grouping node for a multi-database server (no lazy load)."""
        server_item = QTreeWidgetItem(parent)
        icon = get_database_display_icon(conn, index)
        if icon:
            server_item.setIcon(0, icon)
        server_item.setText(0, conn.name)
        server_item.setData(0, Qt.ItemDataRole.UserRole, {
            "type": "server_group",
            "id": conn.id,
            "resource_obj": conn,
            "config": conn,
        })
        return server_item

    def _add_workspace_db_leaf(self, parent: QTreeWidgetItem, ws_db, index: int,
                               pending_server: bool = False) -> QTreeWidgetItem:
        """Create a database leaf node (lazy schema load)."""
        db = ws_db.connection
        db_item = QTreeWidgetItem(parent)
        icon = get_database_display_icon(db, index)
        if icon:
            db_item.setIcon(0, icon)
        db_item.setText(0, ws_db.display_name)
        data = {
            "type": "database",
            "id": db.id,
            "database_name": ws_db.database_name,
            "resource_obj": db,
            "ws_database": ws_db,
        }
        if pending_server:
            # Hook for lazy normalization once the server connects (see
            # _load_database_schema).
            data["normalize_server"] = True
        db_item.setData(0, Qt.ItemDataRole.UserRole, data)
        TreePopulator.add_dummy_child(db_item)
        return db_item

    def _add_queries_grouped_by_category(self, parent: QTreeWidgetItem, queries: list):
        """Add queries grouped by category."""
        categories = {}
        for q in queries:
            cat = q.category or "Uncategorized"
            if cat not in categories:
                categories[cat] = []
            categories[cat].append(q)

        for cat_name, cat_queries in sorted(categories.items()):
            cat_item = QTreeWidgetItem(parent)
            cat_icon = get_category_display_icon()
            if cat_icon:
                cat_item.setIcon(0, cat_icon)
            cat_item.setText(0, f"{cat_name} ({len(cat_queries)})")
            cat_item.setData(0, Qt.ItemDataRole.UserRole, {
                "type": "query_category",
                "name": cat_name
            })

            for query in cat_queries:
                q_item = QTreeWidgetItem(cat_item)
                q_icon = get_query_display_icon()
                if q_icon:
                    q_item.setIcon(0, q_icon)
                q_item.setText(0, get_query_display_name(query))
                q_item.setData(0, Qt.ItemDataRole.UserRole, {
                    "type": "query",
                    "id": query.id,
                    "resource_obj": query
                })

    def _add_scripts_grouped_by_type(self, parent: QTreeWidgetItem, scripts: list):
        """Add scripts grouped by type."""
        types = {}
        for s in scripts:
            stype = s.script_type or "Other"
            if stype not in types:
                types[stype] = []
            types[stype].append(s)

        for type_name, type_scripts in sorted(types.items()):
            type_item = QTreeWidgetItem(parent)
            type_icon = get_category_display_icon()
            if type_icon:
                type_item.setIcon(0, type_icon)
            type_item.setText(0, f"{type_name} ({len(type_scripts)})")
            type_item.setData(0, Qt.ItemDataRole.UserRole, {
                "type": "script_type",
                "name": type_name
            })

            for script in type_scripts:
                s_item = QTreeWidgetItem(type_item)
                s_icon = get_script_display_icon()
                if s_icon:
                    s_item.setIcon(0, s_icon)
                s_item.setText(0, get_script_display_name(script))
                s_item.setData(0, Qt.ItemDataRole.UserRole, {
                    "type": "script",
                    "id": script.id,
                    "resource_obj": script
                })

    def _add_jobs_grouped_by_type(self, parent: QTreeWidgetItem, jobs: list):
        """Add jobs grouped by type."""
        types = {}
        for j in jobs:
            jtype = j.job_type or "script"
            if jtype not in types:
                types[jtype] = []
            types[jtype].append(j)

        for type_name, type_jobs in sorted(types.items()):
            type_item = QTreeWidgetItem(parent)
            type_icon = get_category_display_icon()
            if type_icon:
                type_item.setIcon(0, type_icon)
            type_item.setText(0, f"Jobs: {type_name} ({len(type_jobs)})")
            type_item.setData(0, Qt.ItemDataRole.UserRole, {
                "type": "job_type",
                "name": type_name
            })

            for job in type_jobs:
                j_item = QTreeWidgetItem(type_item)
                j_icon = get_job_display_icon()
                if j_icon:
                    j_item.setIcon(0, j_icon)
                j_item.setText(0, get_job_display_name(job))
                j_item.setData(0, Qt.ItemDataRole.UserRole, {
                    "type": "job",
                    "id": job.id,
                    "resource_obj": job
                })

    def _on_item_expanded(self, item: QTreeWidgetItem):
        """Handle item expansion (lazy loading)."""
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return

        if not TreePopulator.has_dummy_child(item):
            return

        TreePopulator.remove_dummy_child(item)
        item_type = data.get("type", "")

        if item_type == "workspace":
            self._load_workspace_resources(item, data["id"])
        elif item_type == "database":
            self._load_database_schema(item, data)
        elif item_type == "rootfolder":
            self._load_rootfolder_contents(item, data)
        elif item_type == "ftproot":
            self._load_ftproot_contents(item, data)
        elif item_type == "remote_folder":
            self._load_remote_folder_contents(item, data)
        elif item_type == "folder":
            # Load folder contents with file counts (same as RootFolderManager)
            folder_path = data.get("path")
            if folder_path:
                self._load_folder_contents(item, Path(folder_path), recursive=False)
        elif item_type in ["tables_folder", "views_folder", "procedures_folder", "functions_folder"]:
            pass  # Database schema folders - already loaded

    def _load_database_schema(self, db_item: QTreeWidgetItem, data: dict):
        """
        Load database schema by delegating to DatabaseManager.

        This ensures consistent behavior (loading indicator, connection handling)
        between DatabaseManager and WorkspaceManager.
        """
        if not self._database_manager:
            logger.warning("WorkspaceManager: No database_manager available")
            return

        db_conn = data.get("resource_obj")
        database_name = data.get("database_name")

        if not db_conn:
            logger.warning(f"WorkspaceManager: No resource_obj in data")
            return

        # Delegate entirely to DatabaseManager for consistent behavior.
        # Pass database_name as-is: a real database name loads only that DB,
        # while None/empty (server-level attach) loads the full server schema
        # (all databases) — same result as the Resources view.
        success = self._database_manager.load_specific_database_schema(
            parent_item=db_item,
            db_conn=db_conn,
            database_name=database_name
        )

        if not success:
            DialogHelper.warning(f"Could not load schema for: {db_conn.name}")
            return

        # Lazy normalization (F): a legacy server-level ('') link that just loaded
        # successfully gets its per-database links persisted, so the next workspace
        # reload renders it as a proper server group. Silent — no disruptive refresh.
        if data.get("normalize_server"):
            self._normalize_server_link_after_load(db_item, db_conn)

    def _normalize_server_link_after_load(self, db_item: QTreeWidgetItem, db_conn):
        """Persist per-database links for a just-loaded legacy server-level link."""
        connection = self._database_manager.connections.get(db_conn.id)
        if not connection:
            return
        names = self._enumerate_databases(db_conn, connection)
        if not names:
            return
        workspace_id = self._find_workspace_id_for_item(db_item)
        if not workspace_id:
            return
        if self.config_db.replace_server_link_with_databases(workspace_id, db_conn.id, names):
            logger.info(
                f"Normalized server link for '{db_conn.name}' into "
                f"{len(names)} database link(s) in workspace {workspace_id}"
            )

    def _find_workspace_id_for_item(self, item: QTreeWidgetItem):
        """Walk up the tree to find the owning workspace id, or None."""
        ancestor = item.parent()
        while ancestor:
            data = ancestor.data(0, Qt.ItemDataRole.UserRole)
            if data and data.get("type") == "workspace":
                return data.get("id")
            ancestor = ancestor.parent()
        return None

    def _load_folder_contents(self, parent_item: QTreeWidgetItem, folder_path: Path, recursive: bool = False):
        """Load folder contents using tree_helpers (no plugin dependency)."""
        # Use tree_helpers directly - no dependency on RootFolderManager
        populate_tree_with_local_folder(parent_item, folder_path, recursive=recursive)

    def _load_rootfolder_contents(self, parent_item: QTreeWidgetItem, data: dict):
        """Load rootfolder contents."""
        full_path = data.get("full_path")
        if not full_path:
            return

        folder_path = Path(full_path)
        if not folder_path.exists():
            return

        self._load_folder_contents(parent_item, folder_path, recursive=False)

    def _load_ftproot_contents(self, parent_item: QTreeWidgetItem, data: dict):
        """
        Load FTP root contents by delegating to FTPRootManager.

        Connects if needed, then loads remote folder contents.
        """
        if not self._ftproot_manager:
            logger.warning("WorkspaceManager: No ftproot_manager available")
            return

        ftp_root = data.get("resource_obj")
        if not ftp_root:
            return

        ftp_root_id = ftp_root.id
        remote_path = data.get("full_remote_path", ftp_root.initial_path)

        # Check if already connected
        if ftp_root_id not in self._ftproot_manager._connections:
            # Need to connect first - delegate to FTPRootManager
            self._ftproot_manager._connect_ftp_root(ftp_root)
            # Connection is async, contents will load when connected
            # Store pending load info for this FTP root
            self._pending_ftp_loads_map[ftp_root_id] = (parent_item, remote_path)
            return

        # Already connected - load contents
        self._load_ftp_folder_from_manager(parent_item, ftp_root_id, remote_path)

    def _load_remote_folder_contents(self, parent_item: QTreeWidgetItem, data: dict):
        """Load remote FTP folder contents."""
        if not self._ftproot_manager:
            return

        ftp_root_id = data.get("ftproot_id")
        remote_path = data.get("path")

        if ftp_root_id and remote_path:
            self._load_ftp_folder_from_manager(parent_item, ftp_root_id, remote_path)

    def _load_ftp_folder_from_manager(self, parent_item: QTreeWidgetItem, ftp_root_id: str, remote_path: str):
        """Load FTP folder contents by delegating to FTPRootManager."""
        if not self._ftproot_manager:
            logger.warning("WorkspaceManager: No ftproot_manager available")
            return

        # Delegate to FTPRootManager's public API
        success = self._ftproot_manager.load_folder_to_tree(ftp_root_id, remote_path, parent_item)

        if not success:
            DialogHelper.warning(tr("ws_ftp_load_error"), parent=self)

    def _on_ftp_connection_established(self, ftp_root_id: str):
        """Handle FTP connection established - update icon and process pending load."""
        # Update FTP icons in the tree
        self._update_ftp_icons(ftp_root_id)

        # Check if we have a pending load for this FTP root
        if ftp_root_id not in self._pending_ftp_loads_map:
            return

        # Get and remove pending load info
        parent_item, remote_path = self._pending_ftp_loads_map.pop(ftp_root_id)

        # Load the FTP folder contents
        self._load_ftp_folder_from_manager(parent_item, ftp_root_id, remote_path)

    def _on_ftp_connection_failed(self, ftp_root_id: str):
        """Handle FTP connection failure - update icon and remove from pending list."""
        self._update_ftp_icons(ftp_root_id)
        if ftp_root_id in self._pending_ftp_loads_map:
            self._pending_ftp_loads_map.pop(ftp_root_id)

    def _update_ftp_icons(self, ftp_root_id: str):
        """Update FTP item icons in the workspace tree after connection state change."""
        if not self._ftproot_manager:
            return
        new_icon = self._ftproot_manager.get_ftp_icon(ftp_root_id)
        if not new_icon:
            return
        # Walk the tree to find all FTP items with this ID
        root = self.workspace_tree.invisibleRootItem()
        self._update_ftp_icons_recursive(root, ftp_root_id, new_icon)

    def _update_ftp_icons_recursive(self, item, ftp_root_id: str, new_icon):
        """Recursively find and update FTP items in the tree."""
        for i in range(item.childCount()):
            child = item.child(i)
            data = child.data(0, Qt.ItemDataRole.UserRole)
            if data and data.get("type") == "ftproot" and data.get("id") == ftp_root_id:
                child.setIcon(0, new_icon)
            if child.childCount() > 0:
                self._update_ftp_icons_recursive(child, ftp_root_id, new_icon)

    def _on_query_saved_from_workspace(self):
        """Refresh current workspace when a query is saved (auto-linked)."""
        if self._current_workspace_id:
            self.refresh_workspace(self._current_workspace_id, select_and_expand=False)

    def _add_tree_item(self, parent: QTreeWidgetItem, text: list, data: dict) -> QTreeWidgetItem:
        """Callback for TreePopulator."""
        item = QTreeWidgetItem(parent)
        item.setText(0, text[0])
        item.setData(0, Qt.ItemDataRole.UserRole, data)
        return item

    # ==================== Tree Event Handlers ====================

    def _on_tree_click(self, item: QTreeWidgetItem, column: int):
        """Handle click - show details."""
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return

        item_type = data.get("type", "")

        if item_type == "workspace":
            ws = data["workspace_obj"]
            self._current_workspace_id = ws.id
            self._current_item = ws
            self.object_viewer.show_details(
                name=ws.name,
                obj_type="Workspace",
                description=ws.description or "",
                created=ws.created_at or "",
                updated=ws.updated_at or ""
            )
            self.tab_widget.setCurrentIndex(0)  # Switch to Preview tab
            self._auto_expand_workspace(item)

        elif item_type == "database":
            pass  # Info shown in query tabs, not in Info tab

        elif item_type == "query":
            pass  # Info shown in query tabs, not in Info tab

        elif item_type == "script":
            pass  # Future: dedicated script editor tab

        elif item_type == "job":
            pass  # Future: dedicated job viewer tab

        elif item_type == "er_diagram":
            # A single click renders the diagram: unlike a query, seeing it IS
            # the point. The tab is reused, so clicking around stays cheap.
            if self._er_diagram_manager:
                self._er_diagram_manager.render_diagram(
                    data.get("resource_obj"), self.tab_widget
                )

        elif item_type == "rootfolder":
            fr = data.get("resource_obj")
            full_path = data.get("full_path", "")
            subfolder = data.get("subfolder_path", "")
            if subfolder:
                self.object_viewer.show_details(Path(subfolder).name, "Subfolder", full_path)
            else:
                self.object_viewer.show_details(fr.name or fr.path, "RootFolder", fr.path)
            self.tab_widget.setCurrentIndex(0)  # Switch to Preview tab

        elif item_type == "ftproot":
            ftp = data.get("resource_obj")
            subfolder = data.get("subfolder_path", "")
            remote_path = data.get("full_remote_path", "")
            protocol = ftp.protocol.upper() if ftp else "FTP"
            if subfolder:
                self.object_viewer.show_details(Path(subfolder).name, f"{protocol} Subfolder", remote_path)
            else:
                display_name = ftp.name or f"{ftp.host}:{ftp.port}" if ftp else "FTP"
                self.object_viewer.show_details(display_name, f"{protocol} Connection", f"{ftp.host}:{ftp.port}" if ftp else "")
            self.tab_widget.setCurrentIndex(0)  # Switch to Preview tab

        elif item_type == "folder":
            path = data.get("path", "")
            if self._rootfolder_manager:
                self._rootfolder_manager.show_folder(
                    Path(path).name, path, target_viewer=self.object_viewer
                )
            self.tab_widget.setCurrentIndex(0)  # Switch to Preview tab

        elif item_type == "er_diagram":
            # Render the diagram in a workspace tab, like a saved query opens
            # its results there. Editing still happens in the ER Diagrams view.
            if self._er_diagram_manager:
                self._er_diagram_manager.render_diagram(
                    data.get("resource_obj"), self.tab_widget
                )
        elif item_type == "file":
            file_path = data.get("path")
            if file_path and self._rootfolder_manager:
                self._rootfolder_manager.show_file(Path(file_path), target_viewer=self.object_viewer)
                self.tab_widget.setCurrentIndex(0)  # Switch to Preview tab

        elif item_type in ["table", "view"]:
            pass  # Info shown in query tabs, not in Info tab

        elif item_type in ["resource_category", "query_category", "script_type", "job_type", "tables_folder", "views_folder"]:
            pass  # Category nodes, no info to show

    def _on_tree_double_click(self, item: QTreeWidgetItem, column: int):
        """Handle double-click - display content or expand."""
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return

        item_type = data.get("type", "")

        if item_type in ["table", "view"]:
            # Use DatabaseManager method with QueryTab in WorkspaceManager's tab_widget
            if self._database_manager:
                self._database_manager._generate_select_query(
                    data, limit=QUERY_PREVIEW_LIMIT, target_tab_widget=self.tab_widget,
                    workspace_id=self._current_workspace_id
                )
        elif item_type == "query":
            # Execute saved query in workspace tab
            query_obj = data.get("resource_obj")
            if query_obj and self._database_manager:
                self._database_manager.execute_saved_query(
                    query_obj, target_tab_widget=self.tab_widget,
                    workspace_id=self._current_workspace_id
                )
        elif item_type == "file":
            file_path = data.get("path")
            if file_path and self._rootfolder_manager:
                self._rootfolder_manager.show_file(Path(file_path), target_viewer=self.object_viewer)
                self.tab_widget.setCurrentIndex(0)  # Switch to Preview tab
        elif item_type == "remote_file":
            # Preview remote FTP file
            if self._ftproot_manager:
                self._ftproot_manager._preview_remote_file(data, target_viewer=self.object_viewer)
                self.tab_widget.setCurrentIndex(0)  # Switch to Preview tab
        elif item_type in ["workspace", "database", "rootfolder", "ftproot", "remote_folder",
                           "folder", "tables_folder", "views_folder", "query_category", "script_type",
                           "resource_category"]:
            item.setExpanded(not item.isExpanded())

    # ==================== Context Menu ====================

    def _on_tree_context_menu(self, position):
        """Show context menu."""
        item = self.workspace_tree.itemAt(position)
        if not item:
            return

        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return

        item_type = data.get("type", "")
        menu = QMenu(self)

        if item_type == "workspace":
            ws = data.get("workspace_obj")

            edit_action = QAction(tr("ws_ctx_edit"), self)
            edit_action.triggered.connect(lambda: self._edit_workspace_item(item, data))
            menu.addAction(edit_action)

            # Set as favorite / unfavorite
            is_favorite = getattr(ws, 'auto_connect', False) if ws else False
            if is_favorite:
                fav_action = QAction(tr("ws_ctx_remove_favorite"), self)
                fav_action.triggered.connect(lambda: self._toggle_favorite_workspace(ws, False))
            else:
                fav_action = QAction(tr("ws_ctx_set_favorite"), self)
                fav_action.triggered.connect(lambda: self._toggle_favorite_workspace(ws, True))
            menu.addAction(fav_action)

            menu.addSeparator()

            delete_action = QAction(tr("ws_ctx_delete"), self)
            delete_action.triggered.connect(lambda: self._delete_workspace_item(data["id"]))
            menu.addAction(delete_action)

            menu.addSeparator()

            export_action = QAction(tr("ws_ctx_export"), self)
            export_action.triggered.connect(lambda: self._export_workspace(data["id"], data.get("workspace_obj").name))
            menu.addAction(export_action)

        elif item_type == "script":
            # Use ScriptsManager's context actions
            if self._scripts_manager:
                script = data.get("resource_obj")
                if script:
                    script_actions = self._scripts_manager.get_script_context_actions(
                        script, self, target_viewer=self.object_viewer
                    )
                    for action in script_actions:
                        menu.addAction(action)
                    menu.addSeparator()

            remove_action = QAction(tr("ws_ctx_remove_resource"), self)
            remove_action.triggered.connect(lambda: self._remove_resource_from_workspace(item, data))
            menu.addAction(remove_action)

        elif item_type == "job":
            # Use JobsManager's context actions
            if self._jobs_manager:
                job = data.get("resource_obj")
                if job:
                    job_actions = self._jobs_manager.get_job_context_actions(
                        job, self, target_viewer=self.object_viewer
                    )
                    for action in job_actions:
                        menu.addAction(action)
                    menu.addSeparator()

            remove_action = QAction(tr("ws_ctx_remove_resource"), self)
            remove_action.triggered.connect(lambda: self._remove_resource_from_workspace(item, data))
            menu.addAction(remove_action)

        elif item_type == "er_diagram":
            # Use ERDiagramManager's context actions
            if self._er_diagram_manager:
                diagram = data.get("resource_obj")
                for action in self._er_diagram_manager.get_diagram_context_actions(
                    diagram, self, target_viewer=self.object_viewer,
                    target_tab_widget=self.tab_widget
                ):
                    menu.addAction(action)
                menu.addSeparator()

            remove_action = QAction(tr("ws_ctx_remove_resource"), self)
            remove_action.triggered.connect(
                lambda: self._remove_resource_from_workspace(item, data))
            menu.addAction(remove_action)

        elif item_type == "query":
            if self._database_manager:
                ws_id = self._current_workspace_id
                for action in self._database_manager.get_query_context_actions(
                    data, self, target_tab_widget=self.tab_widget, workspace_id=ws_id
                ):
                    menu.addAction(action)
                menu.addSeparator()

            remove_action = QAction(tr("ws_ctx_remove_resource"), self)
            remove_action.triggered.connect(lambda: self._remove_resource_from_workspace(item, data))
            menu.addAction(remove_action)

        elif item_type == "query_category":
            # Right-click on a query category folder inside a workspace:
            # offer to execute every query of that category that is currently
            # displayed under this node (already filtered by workspace membership).
            if self._database_manager:
                queries = []
                for i in range(item.childCount()):
                    child = item.child(i)
                    cdata = child.data(0, Qt.ItemDataRole.UserRole) or {}
                    if cdata.get("type") == "query":
                        q = cdata.get("resource_obj")
                        if q is not None:
                            queries.append(q)
                if queries:
                    cat_name = data.get("name", "")
                    exec_all = QAction(tr("queries_exec_all_in_category"), self)
                    exec_all.triggered.connect(
                        lambda checked=False, qs=queries, name=cat_name:
                            self._execute_all_queries_in_category(qs, name)
                    )
                    menu.addAction(exec_all)

        elif item_type == "server_group":
            # Pure grouping node for a multi-database server: offer to detach the
            # whole server (all its linked databases) in one command.
            remove_action = QAction(tr("ws_ctx_remove_server"), self)
            remove_action.triggered.connect(
                lambda: self._remove_server_group_from_workspace(item, data)
            )
            menu.addAction(remove_action)

        elif item_type == "database":
            if self._database_manager:
                ws_id = self._current_workspace_id
                for action in self._database_manager.get_database_context_actions(
                    data, self, target_tab_widget=self.tab_widget, workspace_id=ws_id
                ):
                    menu.addAction(action)
                menu.addSeparator()

            remove_action = QAction(tr("ws_ctx_remove_resource"), self)
            remove_action.triggered.connect(lambda: self._remove_resource_from_workspace(item, data))
            menu.addAction(remove_action)

        elif item_type == "rootfolder":
            if self._rootfolder_manager:
                for action in self._rootfolder_manager.get_folder_context_actions(
                    data, self, target_viewer=self.object_viewer
                ):
                    menu.addAction(action)
                menu.addSeparator()

            remove_action = QAction(tr("ws_ctx_remove_resource"), self)
            remove_action.triggered.connect(lambda: self._remove_resource_from_workspace(item, data))
            menu.addAction(remove_action)

        elif item_type == "folder":
            if self._rootfolder_manager:
                for action in self._rootfolder_manager.get_folder_context_actions(
                    data, self, target_viewer=self.object_viewer
                ):
                    menu.addAction(action)

        elif item_type in ["table", "view"]:
            if self._database_manager:
                ws_id = self._current_workspace_id
                for action in self._database_manager.get_table_context_actions(
                    data, self, target_tab_widget=self.tab_widget, workspace_id=ws_id
                ):
                    menu.addAction(action)

        elif item_type == "procedure":
            if self._database_manager:
                ws_id = self._current_workspace_id
                for action in self._database_manager.get_procedure_context_actions(
                    data, self, target_tab_widget=self.tab_widget, workspace_id=ws_id
                ):
                    menu.addAction(action)

        elif item_type == "function":
            if self._database_manager:
                ws_id = self._current_workspace_id
                for action in self._database_manager.get_function_context_actions(
                    data, self, target_tab_widget=self.tab_widget, workspace_id=ws_id
                ):
                    menu.addAction(action)

        elif item_type == "remote_folder":
            if self._ftproot_manager:
                for action in self._ftproot_manager.get_remote_folder_context_actions(
                    data, self, target_viewer=self.object_viewer
                ):
                    menu.addAction(action)

        elif item_type == "remote_file":
            if self._ftproot_manager:
                for action in self._ftproot_manager.get_remote_file_context_actions(
                    data, self, target_viewer=self.object_viewer
                ):
                    menu.addAction(action)

        elif item_type == "file":
            if self._rootfolder_manager:
                for action in self._rootfolder_manager.get_file_context_actions(
                    data, self, target_viewer=self.object_viewer
                ):
                    menu.addAction(action)

        if menu.actions():
            menu.exec(self.workspace_tree.viewport().mapToGlobal(position))

    def _export_all_results_excel(self):
        """Export every non-empty result grid in this workspace's tab widget
        to a single .xlsx file. Delegates to the database manager's export
        helper but scopes it to `self.tab_widget` so DB-manager tabs from
        other contexts don't leak into the workspace's Excel."""
        if self._database_manager is None:
            return
        self._database_manager._export_all_results_excel(
            tab_widgets=[self.tab_widget], parent=self,
        )

    def _execute_all_queries_in_category(self, queries: list, category_name: str):
        """Execute every saved query in `queries` against the current workspace tab widget.
        Delegates to the database manager's batch helper so a missing VPN /
        unreachable database produces a single deduped warning rather than one
        timeout + dialog per query."""
        if not queries or not self._database_manager:
            return
        ws_id = self._current_workspace_id
        result = self._database_manager.execute_saved_queries_batch(
            queries, target_tab_widget=self.tab_widget, workspace_id=ws_id,
        )
        try:
            w = self.window()
            while w is not None and not hasattr(w, 'status_bar'):
                w = w.parent()
            if w is not None and hasattr(w, 'status_bar'):
                w.status_bar.set_message(
                    tr("queries_exec_all_done",
                       count=result.get("executed", len(queries)), name=category_name)
                )
        except Exception:
            pass

    def _remove_resource_from_workspace(self, item: QTreeWidgetItem, data: dict):
        """Remove resource from workspace."""
        # Traverse up to find the workspace ancestor (through category levels)
        workspace_id = None
        ancestor = item.parent()
        while ancestor:
            ancestor_data = ancestor.data(0, Qt.ItemDataRole.UserRole)
            if ancestor_data and ancestor_data.get("type") == "workspace":
                workspace_id = ancestor_data.get("id")
                break
            ancestor = ancestor.parent()

        if not workspace_id:
            return
        item_type = data.get("type")
        resource_id = data.get("id")

        if not workspace_id or not resource_id:
            return

        if not DialogHelper.confirm(tr("ws_ctx_remove_confirm", item_type=item_type)):
            return

        try:
            if item_type == "database":
                # Pass the specific database_name so we remove the exact link
                # (a specific-database link, not the server-level '' link).
                self.config_db.remove_database_from_workspace(
                    workspace_id, resource_id, data.get("database_name")
                )
            elif item_type == "query":
                self.config_db.remove_query_from_workspace(workspace_id, resource_id)
            elif item_type == "rootfolder":
                self.config_db.remove_file_root_from_workspace(workspace_id, resource_id)
            elif item_type == "ftproot":
                self.config_db.remove_ftp_root_from_workspace(workspace_id, resource_id)
            elif item_type == "script":
                self.config_db.remove_script_from_workspace(workspace_id, resource_id)
            elif item_type == "job":
                self.config_db.remove_job_from_workspace(workspace_id, resource_id)
            elif item_type == "er_diagram":
                self.config_db.remove_er_diagram_from_workspace(workspace_id, resource_id)

            direct_parent = item.parent()
            if direct_parent:
                direct_parent.removeChild(item)
                # Remove an empty server group node (multi-db grouping), then the
                # empty category node above it.
                parent_data = direct_parent.data(0, Qt.ItemDataRole.UserRole) or {}
                if (parent_data.get("type") in ("server_group", "er_diagram_source")
                        and direct_parent.childCount() == 0):
                    grandparent = direct_parent.parent()
                    if grandparent:
                        grandparent.removeChild(direct_parent)
                        direct_parent = grandparent
                # Remove empty category node
                cat_data = direct_parent.data(0, Qt.ItemDataRole.UserRole)
                if cat_data and cat_data.get("type") == "resource_category" and direct_parent.childCount() == 0:
                    grandparent = direct_parent.parent()
                    if grandparent:
                        grandparent.removeChild(direct_parent)
            logger.info(f"Removed {item_type} {resource_id} from workspace {workspace_id}")

        except sqlite3.Error as e:
            logger.error(f"Error removing resource: {e}")
            DialogHelper.error("Error removing resource", details=str(e))

    def _remove_server_group_from_workspace(self, item: QTreeWidgetItem, data: dict):
        """Detach a whole server (all its databases) from the workspace at once."""
        workspace_id = self._find_workspace_id_for_item(item)
        db_id = data.get("id")
        if not workspace_id or not db_id:
            return

        conn = data.get("resource_obj")
        server_name = conn.name if conn else "this server"
        if not DialogHelper.confirm(
            tr("ws_ctx_remove_server_confirm", name=server_name)
        ):
            return

        try:
            self.config_db.remove_all_databases_from_workspace(workspace_id, db_id)
            # Remove the server node, then the category if it becomes empty
            parent = item.parent()
            if parent:
                parent.removeChild(item)
                cat_data = parent.data(0, Qt.ItemDataRole.UserRole)
                if cat_data and cat_data.get("type") == "resource_category" and parent.childCount() == 0:
                    grandparent = parent.parent()
                    if grandparent:
                        grandparent.removeChild(parent)
            logger.info(f"Removed server {db_id} (all databases) from workspace {workspace_id}")
        except sqlite3.Error as e:
            logger.error(f"Error removing server from workspace: {e}")
            DialogHelper.error("Error removing server", details=str(e))

    # ==================== Workspace CRUD ====================

    def _new_workspace(self):
        """Create a new workspace."""
        from ..widgets.edit_dialogs import EditWorkspaceDialog

        from PySide6.QtWidgets import QDialog
        dialog = EditWorkspaceDialog(parent=self, is_new=True)
        if dialog.exec() == QDialog.Accepted:
            name, description, auto_connect, shared_path, shared_contact = dialog.get_values()
            if name:
                ws = Workspace(
                    id=str(uuid.uuid4()),
                    name=name,
                    description=description,
                    auto_connect=auto_connect,
                    shared_path=shared_path,
                    shared_contact=shared_contact
                )
                if self.config_db.add_workspace(ws):
                    # If auto_connect enabled, disable on other workspaces
                    if auto_connect:
                        self.config_db.set_workspace_auto_connect(ws.id, True)
                    self._refresh()
                    DialogHelper.info(tr("ws_created", name=name))
                else:
                    DialogHelper.warning(tr("ws_create_failed"))

    def _edit_workspace(self):
        """Edit selected workspace."""
        selected = self.workspace_tree.selectedItems()
        if not selected:
            DialogHelper.warning("Please select a workspace")
            return

        data = selected[0].data(0, Qt.ItemDataRole.UserRole)
        if data and data.get("type") == "workspace":
            self._edit_workspace_item(selected[0], data)

    def _toggle_favorite_workspace(self, ws, enable: bool):
        """Set or remove a workspace as favorite (auto_connect)."""
        self.config_db.set_workspace_auto_connect(ws.id, enable)
        self._refresh()

    def _edit_workspace_item(self, item: QTreeWidgetItem, data: dict):
        """Edit workspace dialog."""
        from ..widgets.edit_dialogs import EditWorkspaceDialog

        ws = data.get("workspace_obj")
        if not ws:
            return

        dialog = EditWorkspaceDialog(
            parent=self,
            name=ws.name,
            description=ws.description or "",
            auto_connect=getattr(ws, 'auto_connect', False),
            shared_path=getattr(ws, 'shared_path', "") or "",
            shared_contact=getattr(ws, 'shared_contact', "") or "",
            is_new=False
        )

        from PySide6.QtWidgets import QDialog
        if dialog.exec() == QDialog.Accepted:
            name, description, auto_connect, shared_path, shared_contact = dialog.get_values()
            if name:
                ws.name = name
                ws.description = description
                ws.auto_connect = auto_connect
                ws.shared_path = shared_path
                ws.shared_contact = shared_contact

                if self.config_db.update_workspace(ws):
                    # If auto_connect changed, update accordingly
                    if auto_connect:
                        self.config_db.set_workspace_auto_connect(ws.id, True)
                    self._refresh()
                    DialogHelper.info(tr("ws_updated"))
                else:
                    DialogHelper.warning(tr("ws_update_failed"))

    def _delete_workspace(self):
        """Delete selected workspace."""
        selected = self.workspace_tree.selectedItems()
        if not selected:
            DialogHelper.warning("Please select a workspace")
            return

        data = selected[0].data(0, Qt.ItemDataRole.UserRole)
        if data and data.get("type") == "workspace":
            self._delete_workspace_item(data["id"])

    def _delete_workspace_item(self, workspace_id: str):
        """Delete workspace by ID."""
        if not DialogHelper.confirm(tr("ws_ctx_delete_confirm")):
            return

        try:
            self.config_db.delete_workspace(workspace_id)
            self._refresh()
            DialogHelper.info("Workspace deleted")
        except sqlite3.Error as e:
            logger.error(f"Error deleting workspace: {e}")
            DialogHelper.error("Error deleting workspace", details=str(e))

    def _refresh(self):
        """Refresh the tree."""
        self._load_workspaces()
        self.object_viewer.clear()

    def _find_workspace_item(self, workspace_id: str) -> Optional[QTreeWidgetItem]:
        """Find a workspace item in the tree by ID."""
        for i in range(self.workspace_tree.topLevelItemCount()):
            item = self.workspace_tree.topLevelItem(i)
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data and data.get("type") == "workspace" and data.get("id") == workspace_id:
                return item
        return None

    def refresh_previews(self):
        """Ask the ER manager to rebuild preview tabs whose diagram changed."""
        if self._er_diagram_manager is not None:
            self._er_diagram_manager.refresh_previews()

    def refresh_workspace(self, workspace_id: str, select_and_expand: bool = True):
        """
        Refresh a specific workspace in the tree.

        Called when a resource is added/removed from a workspace via the menu builder.

        Args:
            workspace_id: ID of the workspace to refresh
            select_and_expand: If True, select and expand the workspace after refresh
        """
        ws_item = self._find_workspace_item(workspace_id)
        if not ws_item:
            # Workspace not found - might be new, do full refresh
            self._load_workspaces()
            ws_item = self._find_workspace_item(workspace_id)

        if ws_item:
            # Collapse, clear children, and reload
            was_expanded = ws_item.isExpanded()
            ws_item.setExpanded(False)
            # Remove all children using Qt's takeChildren()
            ws_item.takeChildren()
            TreePopulator.add_dummy_child(ws_item)

            if select_and_expand:
                # Select and expand the workspace
                self.workspace_tree.setCurrentItem(ws_item)
                ws_item.setExpanded(True)  # This triggers _on_item_expanded
            elif was_expanded:
                # A background refresh must not fold what the user had open
                ws_item.setExpanded(True)

    # ==================== Import/Export ====================

    def _export_workspace(self, workspace_id: str, workspace_name: str):
        """Export workspace to JSON file."""
        try:
            default_filename = f"{workspace_name.replace(' ', '_')}_export.json"
            filepath, _ = QFileDialog.getSaveFileName(
                self, "Export Workspace", default_filename,
                "JSON Files (*.json);;All Files (*)"
            )
            if not filepath:
                return

            export_data = export_workspace_to_json(
                workspace_id,
                include_credentials=False,
                include_databases=True,
                include_rootfolders=True,
                include_queries=True,
                include_scripts=True,
                include_jobs=True,
                include_diagrams=True
            )
            save_export_to_file(export_data, filepath)

            summary = get_export_summary(export_data)
            DialogHelper.info(f"Export successful!\n\n{summary}\n\nFile: {filepath}")

        except (OSError, ValueError) as e:
            logger.error(f"Export failed: {e}")
            DialogHelper.error(f"Export failed: {str(e)}")

    def _import_workspace(self):
        """Import workspace from JSON file."""
        try:
            filepath, _ = QFileDialog.getOpenFileName(
                self, "Import Workspace", "",
                "JSON Files (*.json);;All Files (*)"
            )
            if not filepath:
                return

            import_data = load_import_from_file(filepath)

            export_type = import_data.get("export_type", "")
            if export_type not in ["workspace", "connections"]:
                DialogHelper.error(f"Unsupported export type: {export_type}")
                return

            ws_name = import_data.get("workspace", {}).get("name", "Imported Workspace")
            conflict = check_workspace_conflict(ws_name)

            mode = ImportConflictMode.RENAME
            if conflict:
                from PySide6.QtWidgets import QMessageBox
                result = QMessageBox.question(
                    self, "Workspace Exists",
                    f"Workspace '{ws_name}' already exists.\n\nCreate new or merge?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel
                )
                if result == QMessageBox.StandardButton.Cancel:
                    return
                elif result == QMessageBox.StandardButton.No:
                    mode = ImportConflictMode.MERGE

            result = import_workspace_from_json(import_data, mode)
            summary = get_import_summary(result)
            DialogHelper.info(f"Import successful!\n\n{summary}")
            self._refresh()

        except Exception as e:
            logger.error(f"Import failed: {e}")
            DialogHelper.error(f"Import failed: {str(e)}")

    def cleanup(self):
        """Disconnect cross-manager signals and stop timers."""
        if hasattr(self, '_filter_debounce_timer') and self._filter_debounce_timer is not None:
            try:
                self._filter_debounce_timer.stop()
                self._filter_debounce_timer.deleteLater()
            except Exception:
                pass
            self._filter_debounce_timer = None

        if self._ftproot_manager is not None:
            try:
                self._ftproot_manager.connection_established.disconnect(
                    self._on_ftp_connection_established
                )
                self._ftproot_manager.connection_failed.disconnect(
                    self._on_ftp_connection_failed
                )
            except Exception:
                pass

        if self._database_manager is not None:
            try:
                self._database_manager.query_saved.disconnect(
                    self._on_query_saved_from_workspace
                )
            except Exception:
                pass

        self._database_manager = None
        self._rootfolder_manager = None
        self._ftproot_manager = None
        self._scripts_manager = None
        self._jobs_manager = None
