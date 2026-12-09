"""
Workspace export/import round-trip for ER diagrams.

A diagram references its connection by name + type in the export; on import it
is re-attached to the matching connection (created by the import or already
present), renamed on name conflict, and skipped with an error when no
connection matches.
"""
import uuid
from datetime import datetime

import pytest

import dataforge_studio.database.config_db as config_db_module
import dataforge_studio.utils.workspace_export as wx
from dataforge_studio.database.config_db import ConfigDatabase, DatabaseConnection, Workspace
from dataforge_studio.database.models.er_diagram import (
    ERDiagram, ERDiagramTable, ERDiagramFKMidpoint, ERDiagramGroup
)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """Fresh ConfigDatabase under tmp_path, wired into the export module."""
    # ConfigDatabase derives its folder from its own __file__ (4 parents up)
    fake = tmp_path / "a" / "b" / "c" / "config_db.py"
    monkeypatch.setattr(config_db_module, "__file__", str(fake))
    db = ConfigDatabase()
    monkeypatch.setattr(wx, "get_config_db", lambda: db)
    return db


def _add_connection(cfg, name="Prod SQL", db_type="sqlserver"):
    now = datetime.now().isoformat()
    conn = DatabaseConnection(
        id=str(uuid.uuid4()), name=name, db_type=db_type,
        connection_string="Server=srv;Database=Sales;", description="",
        created_at=now, updated_at=now,
    )
    cfg.add_database_connection(conn)
    return conn


def _add_workspace(cfg, name="Alpha"):
    now = datetime.now().isoformat()
    ws = Workspace(id=str(uuid.uuid4()), name=name, description="d", is_default=False,
                   created_at=now, updated_at=now, last_used_at=now)
    cfg.add_workspace(ws)
    return ws


def _add_diagram(cfg, conn, ws, name="Datamart Ventes", database_name="Sales"):
    diagram = ERDiagram(name=name, connection_id=conn.id, database_name=database_name,
                        description="desc", zoom_level=0.8, show_column_types=False,
                        group_fks=False)
    diagram.tables = [
        ERDiagramTable("Customer", "dbo", 10.0, 20.0, 0.0, 0.0),
        ERDiagramTable("Invoice", "dbo", 300.0, 40.0, 220.0, 180.0),
    ]
    diagram.fk_midpoints = [
        ERDiagramFKMidpoint("Invoice", "customer_id", "Customer", "id", 150.0, 30.0, 0),
    ]
    diagram.groups = [ERDiagramGroup(name="Core", x=0, y=0, width=500, height=300,
                                     color="#FFCDD2", diagram_id=diagram.id)]
    cfg.save_er_diagram(diagram)
    cfg.add_er_diagram_to_workspace(ws.id, diagram.id)
    cfg.add_database_to_workspace(ws.id, conn.id, database_name or None)
    return diagram


def test_export_contains_full_diagram_layout(cfg):
    conn = _add_connection(cfg)
    ws = _add_workspace(cfg)
    _add_diagram(cfg, conn, ws)

    data = wx.export_workspace_to_json(ws.id)

    assert len(data["diagrams"]) == 1
    d = data["diagrams"][0]
    assert d["name"] == "Datamart Ventes"
    assert d["database_name"] == "Sales"
    assert d["connection"] == {"name": "Prod SQL", "db_type": "sqlserver"}
    assert "connection_id" not in d
    assert [t["table_name"] for t in d["tables"]] == ["Customer", "Invoice"]
    assert d["tables"][1]["width"] == 220.0 and d["tables"][1]["pos_x"] == 300.0
    assert d["fk_midpoints"][0]["mid_x"] == 150.0
    assert d["groups"][0]["color"] == "#FFCDD2"
    assert d["zoom_level"] == 0.8 and d["show_column_types"] is False and d["group_fks"] is False
    assert "1 diagrams" in wx.get_export_summary(data)


def test_export_can_skip_diagrams(cfg):
    conn = _add_connection(cfg)
    ws = _add_workspace(cfg)
    _add_diagram(cfg, conn, ws)
    data = wx.export_workspace_to_json(ws.id, include_diagrams=False)
    assert data["diagrams"] == []


def test_import_reattaches_diagram_to_imported_connection(cfg):
    conn = _add_connection(cfg)
    ws = _add_workspace(cfg)
    _add_diagram(cfg, conn, ws)
    data = wx.export_workspace_to_json(ws.id)

    # Simulate the receiver: wipe the sender's objects, keep the file
    cfg.delete_er_diagram(cfg.get_workspace_er_diagrams(ws.id)[0].id)
    cfg.delete_workspace(ws.id)
    cfg.delete_database_connection(conn.id)
    assert cfg.get_all_er_diagrams() == []

    result = wx.import_workspace_from_json(data, wx.ImportConflictMode.RENAME)

    assert result["errors"] == []
    assert result["resources"]["databases"]["created"] == 1
    assert result["resources"]["diagrams"] == {"created": 1, "existing": 0}
    new_ws_id = result["workspace_id"]
    stubs = cfg.get_workspace_er_diagrams(new_ws_id)
    assert len(stubs) == 1
    imported = cfg.get_er_diagram(stubs[0].id)
    new_conn = [c for c in cfg.get_all_database_connections() if c.name == "Prod SQL"][0]
    assert imported.connection_id == new_conn.id
    assert imported.database_name == "Sales"
    assert [(t.table_name, t.pos_x, t.width) for t in imported.tables] == [
        ("Customer", 10.0, 0.0), ("Invoice", 300.0, 220.0)]
    assert len(imported.fk_midpoints) == 1 and imported.fk_midpoints[0].mid_y == 30.0
    assert len(imported.groups) == 1 and imported.groups[0].name == "Core"
    assert imported.zoom_level == 0.8 and imported.group_fks is False
    assert "diagrams: 1 créé(s)" in wx.get_import_summary(result)


def test_import_matches_existing_connection_by_name_case_insensitive(cfg):
    conn = _add_connection(cfg, name="Prod SQL")
    ws = _add_workspace(cfg)
    _add_diagram(cfg, conn, ws)
    data = wx.export_workspace_to_json(ws.id, include_databases=False)
    assert data["databases"] == []

    # Receiver has the connection under a different case, no databases in file
    cfg.delete_er_diagram(cfg.get_workspace_er_diagrams(ws.id)[0].id)
    cfg.delete_database_connection(conn.id)
    theirs = _add_connection(cfg, name="prod sql")

    result = wx.import_workspace_from_json(data, wx.ImportConflictMode.RENAME)
    assert result["errors"] == []
    imported = cfg.get_er_diagram(cfg.get_workspace_er_diagrams(result["workspace_id"])[0].id)
    assert imported.connection_id == theirs.id


def test_import_renames_diagram_on_conflict(cfg):
    conn = _add_connection(cfg)
    ws = _add_workspace(cfg)
    _add_diagram(cfg, conn, ws)
    data = wx.export_workspace_to_json(ws.id)

    # Import twice into the same config: the second copy gets a suffix
    r1 = wx.import_workspace_from_json(data, wx.ImportConflictMode.RENAME)
    r2 = wx.import_workspace_from_json(data, wx.ImportConflictMode.RENAME)
    assert r1["errors"] == [] and r2["errors"] == []
    names = sorted(d.name for d in cfg.get_er_diagrams_by_connection(conn.id))
    assert names == ["Datamart Ventes", "Datamart Ventes (importé 1)",
                     "Datamart Ventes (importé 2)"]


def test_import_skips_diagram_without_matching_connection(cfg):
    conn = _add_connection(cfg)
    ws = _add_workspace(cfg)
    _add_diagram(cfg, conn, ws)
    data = wx.export_workspace_to_json(ws.id, include_databases=False)

    cfg.delete_er_diagram(cfg.get_workspace_er_diagrams(ws.id)[0].id)
    cfg.delete_database_connection(conn.id)

    result = wx.import_workspace_from_json(data, wx.ImportConflictMode.RENAME)
    assert result["resources"]["diagrams"] == {"created": 0, "existing": 0}
    assert len(result["errors"]) == 1
    assert "Datamart Ventes" in result["errors"][0] and "Prod SQL" in result["errors"][0]
    assert cfg.get_all_er_diagrams() == []
    # The rest of the workspace is still imported
    assert result["workspace_id"] is not None


def test_import_tolerates_legacy_file_without_diagrams(cfg):
    conn = _add_connection(cfg)
    ws = _add_workspace(cfg)
    data = wx.export_workspace_to_json(ws.id)
    del data["diagrams"]
    result = wx.import_workspace_from_json(data, wx.ImportConflictMode.RENAME)
    assert result["errors"] == []
    assert result["resources"]["diagrams"] == {"created": 0, "existing": 0}
