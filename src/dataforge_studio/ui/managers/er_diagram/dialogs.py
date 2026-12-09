"""
ER Diagram Dialogs - New diagram, table picker, rename.
"""

from typing import List, Optional, Dict, Tuple, Callable
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QTextEdit, QPushButton, QListWidget, QListWidgetItem,
    QAbstractItemView, QComboBox, QApplication
)
from PySide6.QtCore import Qt
from PySide6.QtGui import QCursor

from ...core.i18n_bridge import tr

import logging
logger = logging.getLogger(__name__)


class NewDiagramDialog(QDialog):
    """Dialog to create a new ER diagram.

    The user picks the connection, then (on multi-database servers) the
    database, and finally the tables. The connection and database combos are
    pre-selected from what the caller passes (tree selection, filter...), so
    the dialog always shows which source the diagram is built on.
    """

    def __init__(self, connections: List[Tuple[str, str]],
                 load_databases: Callable[[str], List[str]],
                 load_tables: Callable[[str, str], List[str]],
                 initial_connection_id: str = "",
                 initial_database: str = "",
                 parent=None):
        """
        Args:
            connections: (connection_id, display name) pairs offered to the user
            load_databases: connection_id -> database names ([] for
                single-database engines). May raise; the error is shown inline.
            load_tables: (connection_id, database_name) -> table names.
                database_name is "" for single-database engines. May raise.
            initial_connection_id: connection pre-selected in the combo
            initial_database: database pre-selected once its list is loaded
        """
        super().__init__(parent)
        self.setWindowTitle("New ER Diagram")
        self.setMinimumSize(500, 560)

        self._load_databases = load_databases
        self._load_tables = load_tables
        self._initial_database = initial_database

        self._name = ""
        self._description = ""
        self._selected_tables: List[str] = []
        self._connection_id = ""
        self._database_name = ""

        layout = QVBoxLayout(self)

        # Connection
        layout.addWidget(QLabel("Connection:"))
        self._conn_combo = QComboBox()
        for conn_id, name in connections:
            self._conn_combo.addItem(name, conn_id)
        layout.addWidget(self._conn_combo)

        # Database (multi-database servers only; hidden otherwise)
        self._db_label = QLabel("Database:")
        layout.addWidget(self._db_label)
        self._db_combo = QComboBox()
        layout.addWidget(self._db_combo)

        # Name
        layout.addWidget(QLabel("Diagram name:"))
        self._name_edit = QLineEdit()
        self._name_edit.setPlaceholderText("e.g., Datamart Ventes")
        layout.addWidget(self._name_edit)

        # Description
        layout.addWidget(QLabel("Description (optional):"))
        self._desc_edit = QTextEdit()
        self._desc_edit.setMaximumHeight(60)
        layout.addWidget(self._desc_edit)

        # Table selection
        self._tables_label = QLabel("Select tables:")
        layout.addWidget(self._tables_label)

        # Filter
        self._filter_edit = QLineEdit()
        self._filter_edit.setPlaceholderText("Filter tables...")
        self._filter_edit.textChanged.connect(self._on_filter_changed)
        layout.addWidget(self._filter_edit)

        # Table list with checkboxes
        self._table_list = QListWidget()
        self._table_list.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        layout.addWidget(self._table_list, stretch=1)

        # Inline status (loading errors, empty source)
        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setVisible(False)
        layout.addWidget(self._status_label)

        # Select all / none
        btn_row = QHBoxLayout()
        select_all_btn = QPushButton("Select All")
        select_all_btn.clicked.connect(self._select_all)
        btn_row.addWidget(select_all_btn)

        select_none_btn = QPushButton("Select None")
        select_none_btn.clicked.connect(self._select_none)
        btn_row.addWidget(select_none_btn)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        # OK / Cancel
        button_row = QHBoxLayout()
        button_row.addStretch()

        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        button_row.addWidget(cancel_btn)

        ok_btn = QPushButton("Create")
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self._on_ok)
        button_row.addWidget(ok_btn)
        self._ok_btn = ok_btn

        layout.addLayout(button_row)

        # Seed the connection first (signals not wired yet), then run the
        # cascade exactly once so the initial database is honoured.
        idx = self._conn_combo.findData(initial_connection_id) if initial_connection_id else -1
        if idx >= 0:
            self._conn_combo.setCurrentIndex(idx)
        self._conn_combo.currentIndexChanged.connect(self._on_connection_changed)
        self._db_combo.currentIndexChanged.connect(self._on_database_changed)
        self._on_connection_changed(self._conn_combo.currentIndex())

    # ------------------------------------------------------------------
    # Source cascade: connection -> database -> tables
    # ------------------------------------------------------------------

    def _set_status(self, text: str):
        self._status_label.setText(text)
        self._status_label.setVisible(bool(text))

    def _fill_tables(self, tables: List[str]):
        self._table_list.clear()
        for table in sorted(tables):
            item = QListWidgetItem(table)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self._table_list.addItem(item)
        self._tables_label.setText(f"Select tables ({len(tables)} available):")
        self._on_filter_changed(self._filter_edit.text())
        self._ok_btn.setEnabled(bool(tables))

    def _on_connection_changed(self, index: int):
        """Reload the database list (or go straight to the tables)."""
        conn_id = self._conn_combo.itemData(index) if index >= 0 else None
        self._db_combo.blockSignals(True)
        self._db_combo.clear()
        self._db_combo.blockSignals(False)
        if not conn_id:
            self._db_label.setVisible(False)
            self._db_combo.setVisible(False)
            self._fill_tables([])
            self._set_status("No connection available.")
            return

        QApplication.setOverrideCursor(QCursor(Qt.CursorShape.WaitCursor))
        try:
            databases = self._load_databases(conn_id)
        except Exception as e:  # shown inline, the user can pick another source
            logger.error(f"Error listing databases for {conn_id}: {e}")
            self._db_label.setVisible(False)
            self._db_combo.setVisible(False)
            self._fill_tables([])
            self._set_status(f"Cannot connect: {e}")
            return
        finally:
            QApplication.restoreOverrideCursor()

        if databases:
            self._db_label.setVisible(True)
            self._db_combo.setVisible(True)
            self._db_combo.blockSignals(True)
            for db in databases:
                self._db_combo.addItem(db, db)
            idx = self._db_combo.findData(self._initial_database) if self._initial_database else -1
            self._db_combo.setCurrentIndex(idx if idx >= 0 else 0)
            self._db_combo.blockSignals(False)
            self._initial_database = ""  # only honoured for the first load
        else:
            self._db_label.setVisible(False)
            self._db_combo.setVisible(False)
        self._on_database_changed(self._db_combo.currentIndex())

    def _on_database_changed(self, index: int):
        """Reload the table list for the current connection/database."""
        conn_id = self._conn_combo.currentData()
        db_name = self._db_combo.itemData(index) if index >= 0 else ""
        if not conn_id:
            return
        QApplication.setOverrideCursor(QCursor(Qt.CursorShape.WaitCursor))
        try:
            tables = self._load_tables(conn_id, db_name or "")
        except Exception as e:
            logger.error(f"Error loading tables for {conn_id}/{db_name}: {e}")
            self._fill_tables([])
            self._set_status(f"Error loading tables: {e}")
            return
        finally:
            QApplication.restoreOverrideCursor()
        self._fill_tables(tables)
        self._set_status("" if tables else "No tables found in this database.")

    def _on_filter_changed(self, text: str):
        """Filter the table list."""
        text_lower = text.lower()
        for i in range(self._table_list.count()):
            item = self._table_list.item(i)
            item.setHidden(text_lower not in item.text().lower())

    def _select_all(self):
        """Check all visible items."""
        for i in range(self._table_list.count()):
            item = self._table_list.item(i)
            if not item.isHidden():
                item.setCheckState(Qt.CheckState.Checked)

    def _select_none(self):
        """Uncheck all items."""
        for i in range(self._table_list.count()):
            self._table_list.item(i).setCheckState(Qt.CheckState.Unchecked)

    def _on_ok(self):
        """Validate and accept."""
        self._name = self._name_edit.text().strip()
        if not self._name:
            self._name_edit.setFocus()
            self._name_edit.setStyleSheet("border: 1px solid red;")
            return

        self._description = self._desc_edit.toPlainText().strip()
        self._selected_tables = []
        for i in range(self._table_list.count()):
            item = self._table_list.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                self._selected_tables.append(item.text())

        if not self._selected_tables:
            self._set_status("Select at least one table.")
            return

        self._connection_id = self._conn_combo.currentData() or ""
        self._database_name = (self._db_combo.currentData() or "") if not self._db_combo.isHidden() else ""
        self.accept()

    @property
    def connection_id(self) -> str:
        return self._connection_id

    @property
    def database_name(self) -> str:
        """Selected database, "" for single-database engines."""
        return self._database_name

    @property
    def diagram_name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return self._description

    @property
    def selected_tables(self) -> List[str]:
        return self._selected_tables


class TablePickerDialog(QDialog):
    """Dialog to add tables to an existing diagram."""

    def __init__(self, available_tables: List[str], already_selected: List[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add Tables to Diagram")
        self.setMinimumSize(400, 400)

        self._selected_tables: List[str] = []

        layout = QVBoxLayout(self)

        layout.addWidget(QLabel("Select tables to add:"))

        self._filter_edit = QLineEdit()
        self._filter_edit.setPlaceholderText("Filter tables...")
        self._filter_edit.textChanged.connect(self._on_filter_changed)
        layout.addWidget(self._filter_edit)

        self._table_list = QListWidget()
        for table in sorted(available_tables):
            if table not in already_selected:
                item = QListWidgetItem(table)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Unchecked)
                self._table_list.addItem(item)
        layout.addWidget(self._table_list, stretch=1)

        button_row = QHBoxLayout()
        button_row.addStretch()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        button_row.addWidget(cancel_btn)
        ok_btn = QPushButton("Add")
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self._on_ok)
        button_row.addWidget(ok_btn)
        layout.addLayout(button_row)

    def _on_filter_changed(self, text: str):
        text_lower = text.lower()
        for i in range(self._table_list.count()):
            item = self._table_list.item(i)
            item.setHidden(text_lower not in item.text().lower())

    def _on_ok(self):
        self._selected_tables = []
        for i in range(self._table_list.count()):
            item = self._table_list.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                self._selected_tables.append(item.text())
        if self._selected_tables:
            self.accept()

    @property
    def selected_tables(self) -> List[str]:
        return self._selected_tables
