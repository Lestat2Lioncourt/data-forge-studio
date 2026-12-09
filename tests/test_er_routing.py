"""
Auto-routing of ER diagram links — invariants of docs/ER_DIAGRAMS_ROUTING.md.

The reference case is the `fact_Incident` diagram (18 tables, 18 links) that
exposed the missing obstacle awareness: three links ran behind a table, which
made the diagram read as if other relations existed.
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPointF

from dataforge_studio.database.schema_loaders.base import ForeignKeyInfo
from dataforge_studio.ui.managers.er_diagram import routing as rt
from dataforge_studio.ui.managers.er_diagram.scene import ERDiagramScene


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------

def build(tables, fks, group=True):
    """tables: {name: (x, y, w, h)}, fks: [(from, to)]."""
    scene = ERDiagramScene()
    scene.set_group_fks(group)
    for name, (x, y, w, h) in tables.items():
        scene.add_table(name, [{'name': 'id', 'type': 'int'}], ['id'], [],
                        pos_x=x, pos_y=y, width=w, height=h)
    scene.add_relationships([
        ForeignKeyInfo(f"FK_{f}_{t}_{i}", f, f"c{i}", t, "id")
        for i, (f, t) in enumerate(fks)
    ])
    return scene


def rect(table):
    p = table.scenePos()
    return (p.x(), p.y(), p.x() + table.width, p.y() + table.height)


def path(line):
    return [(v.x(), v.y()) for v in line._vertices]


def line(scene, frm, to):
    return next(ln for ln in scene._relationship_lines
                if ln.from_table.table_name == frm and ln.to_table.table_name == to)


def tables_crossed(scene, ln):
    """Names of the foreign tables a link runs through."""
    own = (ln.from_table, ln.to_table)
    p = path(ln)
    return [t.table_name for t in scene._table_items.values()
            if t not in own and rt.hits_any(p, [rt.grow(rect(t), -1.0)])]


def crossing_pairs(scene):
    lines = scene._relationship_lines
    return sum(1 for i in range(len(lines)) for j in range(i + 1, len(lines))
               if rt.conflicts(path(lines[i]), [path(lines[j])]))


def assert_orthogonal(scene):
    for ln in scene._relationship_lines:
        p = path(ln)
        for a, b in zip(p, p[1:]):
            assert abs(a[0] - b[0]) < 0.5 or abs(a[1] - b[1]) < 0.5, \
                f"oblique segment on {ln.from_table.table_name}->{ln.to_table.table_name}"


# The fact_Incident diagram as it was laid out when the defects were reported
FACT_INCIDENT_TABLES = {
    'dim_Calendar': (-1510, 440, 160, 80),
    'dim_Calendar_Next_Working_Days': (-1306, 440, 206, 80),
    'dim_Category_Inc': (-2075, 15, 160, 80),
    'dim_Close_Code': (-1359, 214, 160, 80),
    'dim_Contact_Type': (-1910, -118, 160, 80),
    'dim_Device_Type': (-1902, -242, 160, 86),
    'dim_Group': (-1578, -223, 160, 80),
    'dim_Hold_Reason': (-1359, 83, 160, 80),
    'dim_Impact': (-2080, 122, 160, 80),
    'dim_PUDO': (-1910, 268, 160, 80),
    'dim_Priority': (-1905, 176, 160, 80),
    'dim_Site': (-2078, -109, 160, 80),
    'dim_SubCategory_Inc': (-1903, 70, 151, 80),
    'dim_TimeSlot': (-1707, 437, 160, 80),
    'dim_Urgency': (-2083, 221, 160, 80),
    'dim_User': (-1369, -218, 160, 80),
    'dim_User_Type': (-1176, -218, 160, 80),
    'fact_Incident': (-1661, -56, 190, 407),
}
FACT_INCIDENT_FKS = [('fact_Incident', d) for d in (
    'dim_Group', 'dim_User', 'dim_Hold_Reason', 'dim_Close_Code', 'dim_Calendar',
    'dim_TimeSlot', 'dim_PUDO', 'dim_Priority', 'dim_Urgency', 'dim_SubCategory_Inc',
    'dim_Impact', 'dim_Category_Inc', 'dim_Site', 'dim_Contact_Type', 'dim_Device_Type',
)] + [('dim_User', 'dim_Site'), ('dim_User', 'dim_User_Type'),
      ('dim_Calendar_Next_Working_Days', 'dim_Calendar')]


@pytest.fixture
def incident(qapp):
    return build(FACT_INCIDENT_TABLES, FACT_INCIDENT_FKS)


# ----------------------------------------------------------------------
# R8 — no link runs through a table (reference case)
# ----------------------------------------------------------------------

class TestFactIncident:
    def test_no_link_runs_through_a_table(self, incident):
        for ln in incident._relationship_lines:
            assert tables_crossed(incident, ln) == [], \
                f"{ln.from_table.table_name}->{ln.to_table.table_name}"

    def test_no_crossing_and_all_orthogonal(self, incident):
        assert crossing_pairs(incident) == 0
        assert_orthogonal(incident)

    def test_user_to_site_goes_over_the_tables_in_between(self, incident):
        """No L exists between dim_User and dim_Site: dim_Group and
        dim_Device_Type stand on the way. The link leaves by the top."""
        ln = line(incident, 'dim_User', 'dim_Site')
        assert (ln._from_side, ln._to_side) == ('top', 'top')
        p = path(ln)
        assert len(p) == 4
        outer_y = p[1][1]
        assert outer_y < FACT_INCIDENT_TABLES['dim_Device_Type'][1]
        assert not ln._blocked

    def test_device_type_takes_the_other_l(self, incident):
        """The default L ran behind dim_Contact_Type; the other one is free."""
        ln = line(incident, 'fact_Incident', 'dim_Device_Type')
        assert (ln._from_side, ln._to_side) == ('top', 'right')
        assert len(path(ln)) == 3

    def test_site_keeps_its_l_with_a_slid_anchor(self, incident):
        """Same sides as before: only the anchor moves, into the free
        corridor between dim_Site and dim_Category_Inc."""
        ln = line(incident, 'fact_Incident', 'dim_Site')
        assert (ln._from_side, ln._to_side) == ('left', 'bottom')
        y = path(ln)[0][1]
        site_bottom = FACT_INCIDENT_TABLES['dim_Site'][1] + 80
        category_top = FACT_INCIDENT_TABLES['dim_Category_Inc'][1]
        assert site_bottom < y < category_top

    def test_clean_links_are_left_alone(self, incident):
        """Obstacle avoidance must not disturb what was already right."""
        for dim in ('dim_Hold_Reason', 'dim_Close_Code', 'dim_Priority', 'dim_PUDO'):
            assert len(path(line(incident, 'fact_Incident', dim))) == 2


# ----------------------------------------------------------------------
# R8 / R9 / R11 / R12 — targeted situations
# ----------------------------------------------------------------------

class TestObstacles:
    def test_table_between_two_aligned_tables(self, qapp):
        """A->C used to be a straight line hidden behind B."""
        scene = build({'A': (0, 0, 160, 120), 'B': (260, 0, 160, 120),
                       'C': (520, 0, 160, 120)}, [('A', 'C')])
        ln = line(scene, 'A', 'C')
        assert tables_crossed(scene, ln) == []
        assert ln._from_side == ln._to_side and ln._from_side in ('top', 'bottom')

    def test_end_segments_leave_room_for_the_arrow(self, qapp):
        """R9 — snowflake: five links used to end on a 3 to 7 px segment."""
        tables = {'fact': (0, 0, 200, 260), 'd1': (-320, -40, 170, 120),
                  'd2': (-320, 180, 170, 120), 'd3': (330, -40, 170, 120),
                  'd4': (330, 180, 170, 120), 'top': (20, -240, 170, 110),
                  's1': (-620, -160, 160, 100), 's2': (-620, 60, 160, 100),
                  's3': (640, -160, 160, 100)}
        fks = [('fact', 'd1'), ('fact', 'd2'), ('fact', 'd3'), ('fact', 'd4'),
               ('fact', 'top'), ('d1', 's1'), ('d1', 's2'), ('d2', 's2'),
               ('d3', 's3'), ('top', 's3')]
        scene = build(tables, fks)
        for ln in scene._relationship_lines:
            p = path(ln)
            if len(p) > 2:
                for a, b in ((p[0], p[1]), (p[-2], p[-1])):
                    assert abs(a[0] - b[0]) + abs(a[1] - b[1]) >= rt.MIN_END - 0.5
        assert_orthogonal(scene)

    def test_bundle_of_l_links_is_nested(self, qapp):
        """R11 — three L's leaving one edge towards tables above it."""
        scene = build({'fact': (0, 0, 180, 220), 'near': (260, -260, 150, 100),
                       'far': (520, -200, 150, 100), 'farther': (780, -330, 150, 100)},
                      [('fact', 'near'), ('fact', 'far'), ('fact', 'farther')])
        assert crossing_pairs(scene) == 0

    def test_straight_link_reserves_its_place_on_both_edges(self, qapp):
        """R12 — an L arriving on the edge a straight link ends on must not
        land on the same anchor."""
        scene = build({'fact': (0, 0, 180, 300), 'dim': (320, 100, 160, 100),
                       'other': (0, -260, 180, 120)},
                      [('fact', 'dim'), ('other', 'dim'), ('fact', 'other')])
        dim = rect(scene.get_table_item('dim'))
        ends = [ln._vertices[-1] for ln in scene._relationship_lines
                if ln.to_table.table_name == 'dim']
        assert len(ends) == 2
        gap = abs(ends[0].x() - ends[1].x()) + abs(ends[0].y() - ends[1].y())
        assert gap >= rt.ANCHOR_SPACING
        assert all(dim[0] - 1 <= e.x() <= dim[2] + 1 for e in ends)

    def test_link_without_any_clean_path_is_flagged(self, qapp):
        """Two tables on top of each other: nothing clean exists. The link is
        still drawn, and marked so it is not read as a regular one."""
        scene = build({'A': (0, 0, 200, 200), 'B': (40, 40, 120, 120)}, [('A', 'B')])
        assert line(scene, 'A', 'B')._blocked


# ----------------------------------------------------------------------
# Routing engine (pure geometry)
# ----------------------------------------------------------------------

class TestFindRoute:
    def test_prefers_sliding_an_l_to_a_detour(self):
        fr, tr = (0, 0, 100, 200), (300, -200, 400, -100)
        # An obstacle on the default horizontal run only
        obstacle = (150, 80, 250, 130)
        current = {('f', 'right'): 100.0, ('t', 'bottom'): 350.0}
        res = rt.find_route(fr, tr, [obstacle], current, {}, [],
                            [rt.FORM_L, rt.FORM_Z, rt.FORM_U])
        score, form, fs, ts, p = res
        assert (form, fs, ts) == (rt.FORM_L, 'right', 'bottom')
        assert rt.is_clean(p, fs, ts, fr, tr, [obstacle], rt.CLEARANCE)

    def test_returns_none_when_everything_is_walled_in(self):
        fr, tr = (0, 0, 100, 100), (300, 0, 400, 100)
        wall = [(-600, -600, -20, 700), (120, -600, 280, 700),
                (-600, -600, 700, -20), (-600, 120, 700, 700)]
        assert rt.find_route(fr, tr, wall, {}, {}, [],
                             [rt.FORM_STRAIGHT, rt.FORM_L, rt.FORM_Z, rt.FORM_U]) is None


# ----------------------------------------------------------------------
# Hand editing — dragging an end segment past the corner of its table
# ----------------------------------------------------------------------

class TestDragPastTheCorner:
    def _user_to_site(self, incident):
        """Put the link back in the state it had before obstacle avoidance:
        a hand-edited L leaving dim_User by its left edge."""
        ln = line(incident, 'dim_User', 'dim_Site')
        ln._user_modified = True
        ln._from_side, ln._to_side = 'left', 'top'
        ln._vertices = [QPointF(-1369, -178), QPointF(-1998, -178), QPointF(-1998, -109)]
        ln._rebuild_path()
        return ln

    def test_anchor_moves_to_the_top_edge(self, incident):
        ln = self._user_to_site(incident)
        # Drag the horizontal run above dim_User (top at y = -218)
        ln._on_segment_dragged(0, QPointF(-1680, -270))
        assert ln._from_side == 'top'
        p = path(ln)
        assert p[0] == (-1357.0, -218.0)          # just round the corner it passed
        assert [pt[1] for pt in p[1:3]] == [-270.0, -270.0]
        assert p[-1] == (-1998.0, -109.0)
        assert tables_crossed(incident, ln) == []

    def test_dragging_back_restores_the_side_edge(self, incident):
        ln = self._user_to_site(incident)
        ln._on_segment_dragged(0, QPointF(-1680, -270))
        # The dragged run is now segment 1; bring it back in front of the table
        ln._on_segment_dragged(1, QPointF(-1680, -170))
        assert ln._from_side == 'left'
        p = path(ln)
        assert len(p) == 3
        assert p[0] == (-1369.0, -170.0)

    def test_small_overshoot_does_not_switch(self, incident):
        ln = self._user_to_site(incident)
        ln._on_segment_dragged(0, QPointF(-1680, -220))  # 2 px above the top
        assert ln._from_side == 'left'
        assert len(path(ln)) == 3

    def test_l_dragged_in_front_of_its_table_becomes_straight(self, qapp):
        # fact above, target below and partly under it: an L leaving by the left
        sc = build({'fact': (0, 0, 190, 400), 'dim': (-60, 500, 160, 80)},
                   [('fact', 'dim')])
        ln = line(sc, 'fact', 'dim')
        ln._user_modified = True
        ln._from_side, ln._to_side = 'left', 'top'
        ln._vertices = [QPointF(0, 380), QPointF(-30, 380), QPointF(-30, 500)]
        ln._rebuild_path()
        # Drag the vertical run to the right, under fact
        ln._on_segment_dragged(1, QPointF(40, 440))
        assert (ln._from_side, ln._to_side) == ('bottom', 'top')
        assert path(ln) == [(40.0, 400.0), (40.0, 500.0)]

    def test_same_from_the_target_end(self, qapp):
        sc = build({'dim': (-60, 500, 160, 80), 'fact': (0, 0, 190, 400)},
                   [('dim', 'fact')])
        ln = line(sc, 'dim', 'fact')
        ln._user_modified = True
        ln._from_side, ln._to_side = 'top', 'left'
        ln._vertices = [QPointF(-30, 500), QPointF(-30, 380), QPointF(0, 380)]
        ln._rebuild_path()
        ln._on_segment_dragged(0, QPointF(40, 440))
        assert (ln._from_side, ln._to_side) == ('top', 'bottom')
        assert path(ln) == [(40.0, 500.0), (40.0, 400.0)]


class TestDragWithASelection:
    def test_selected_group_does_not_follow_a_link_handle(self, qapp):
        """Qt moves every selected movable item with the one being dragged: a
        group left selected by a previous move used to follow the handle."""
        from PySide6.QtCore import Qt, QPoint
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QGraphicsView

        scene = build({'A': (0, 0, 180, 200), 'B': (400, 300, 180, 160)}, [('A', 'B')])
        group = scene.add_group('g1', 'Group', 350, 250, 300, 260)
        view = QGraphicsView(scene)
        view.resize(900, 700)
        view.show()
        QTest.qWait(20)

        group.setSelected(True)
        ln = line(scene, 'A', 'B')
        ln._sync_drag_points()
        handle = ln._drag_points[0]
        handle.setVisible(True)
        group_pos = (group.pos().x(), group.pos().y())
        link_before = path(ln)

        start = view.mapFromScene(handle.scenePos())
        viewport = view.viewport()
        QTest.mousePress(viewport, Qt.LeftButton, Qt.NoModifier, start)
        for k in range(1, 6):
            QTest.mouseMove(viewport, start + QPoint(8 * k, 8 * k), 5)
        QTest.mouseRelease(viewport, Qt.LeftButton, Qt.NoModifier, start + QPoint(40, 40))

        assert (group.pos().x(), group.pos().y()) == group_pos
        assert path(ln) != link_before
        view.close()


# ----------------------------------------------------------------------
# Save / restore of hand-edited paths
# ----------------------------------------------------------------------

class TestRestore:
    def test_u_drawn_by_hand_survives_a_reload(self, incident):
        ln = line(incident, 'dim_User', 'dim_Site')
        ln._user_modified = True
        ln._from_side, ln._to_side = 'top', 'top'
        ln._vertices = [QPointF(-1300, -218), QPointF(-1300, -300),
                        QPointF(-2000, -300), QPointF(-2000, -109)]
        ln._rebuild_path()
        saved = incident.get_fk_midpoints()
        assert len(saved) == 2

        reloaded = build(FACT_INCIDENT_TABLES, FACT_INCIDENT_FKS)
        for mp in saved:
            reloaded.set_fk_midpoint(mp['from_table'], mp['from_column'],
                                     mp['to_table'], mp['to_column'],
                                     mp['mid_x'], mp['mid_y'], seq=mp['seq'])
        reloaded.apply_fk_midpoints()
        ln2 = line(reloaded, 'dim_User', 'dim_Site')
        assert ln2._user_modified
        assert (ln2._from_side, ln2._to_side) == ('top', 'top')
        assert path(ln2) == [(-1300.0, -218.0), (-1300.0, -300.0),
                             (-2000.0, -300.0), (-2000.0, -109.0)]

    def test_waypoints_are_applied_as_a_whole(self, qapp):
        """Replayed one at a time, a truncated chain was accepted as if the
        user had drawn it, and the line was frozen on it."""
        scene = build({'A': (0, 0, 180, 200), 'B': (320, 320, 180, 160)}, [('A', 'B')])
        ln = line(scene, 'A', 'B')
        before = path(ln)
        # A Z saved by the former router (bottom -> top, with its two stubs),
        # while today's router gives this pair an L (bottom -> left)
        for seq, (x, y) in enumerate([(90, 225), (90, 260), (410, 260), (410, 295)]):
            scene.set_fk_midpoint('A', ln.from_column, 'B', 'id', x, y, seq=seq)
            assert path(ln) == before          # nothing drawn until applied
        scene.apply_fk_midpoints()
        # The whole chain is restored on the edges it was drawn for, without
        # its redundant stub points
        assert ln._user_modified
        assert (ln._from_side, ln._to_side) == ('bottom', 'top')
        assert path(ln) == [(90.0, 200.0), (90.0, 260.0), (410.0, 260.0), (410.0, 320.0)]

    def test_hand_edited_anchor_stays_put_when_its_table_moves(self, qapp):
        scene = build({'fact': (0, 0, 180, 240), 'd1': (330, -40, 160, 110),
                       'd2': (330, 170, 160, 110)}, [('fact', 'd1'), ('fact', 'd2')])
        a = line(scene, 'fact', 'd1')
        a._user_modified = True
        offset = a._vertices[0].y() - scene.get_table_item('fact').scenePos().y()
        scene.get_table_item('fact').setPos(0, 30)
        assert a._vertices[0].y() - 30 == pytest.approx(offset)
        # ... and the auto line of the same edge keeps its distance
        b = line(scene, 'fact', 'd2')
        assert abs(a._vertices[0].y() - b._vertices[0].y()) >= rt.ANCHOR_SPACING


# ----------------------------------------------------------------------
# Housekeeping
# ----------------------------------------------------------------------

class TestHousekeeping:
    def test_one_routing_per_table_move(self, qapp):
        scene = build(FACT_INCIDENT_TABLES, FACT_INCIDENT_FKS)
        calls = []
        original = scene._compute_line_offsets
        scene._compute_line_offsets = lambda *a, **k: (calls.append(1), original(*a, **k))
        fact = scene.get_table_item('fact_Incident')   # 15 links attached
        fact.setPos(fact.pos().x() + 5, fact.pos().y())
        assert len(calls) == 1

    def test_removing_a_table_leaves_no_orphan_items(self, qapp):
        scene = build({'A': (0, 0, 180, 200), 'B': (320, 0, 180, 160),
                       'C': (320, 300, 180, 160)},
                      [('A', 'B'), ('A', 'C'), ('B', 'C')])
        scene.set_show_fk_names(True)
        for ln in scene._relationship_lines:
            ln._sync_drag_points()
        scene.remove_table('C')
        kinds = [type(i).__name__ for i in scene.items()]
        remaining = scene._relationship_lines
        assert len(remaining) == 1
        assert kinds.count('_DragPoint') == len(remaining[0]._drag_points)
        assert kinds.count('QGraphicsTextItem') == 1


def hand_route(scene, ln, points):
    """Give `ln` a hand-drawn path, as a finished handle drag would."""
    ln._user_modified = True
    ln._vertices = [QPointF(x, y) for x, y in points]
    ln._from_side = rt.side_at(rect(ln.from_table), points[0])
    ln._to_side = rt.side_at(rect(ln.to_table), points[-1])
    ln._rebuild_path()
    scene.refresh_manual_baselines()


class TestManualLinkSpoiledByAMove:
    """R13 — a hand-edited link goes back to auto when a move spoils it."""

    def scene(self):
        return build({'F': (0, 0, 180, 400), 'T': (400, 280, 160, 80),
                      'H': (700, 120, 160, 80)}, [('F', 'T'), ('F', 'H')])

    def test_new_crossing_hands_the_link_back(self, qapp):
        sc = self.scene()
        ln = line(sc, 'F', 'T')
        # low on F's right edge, then up into T's bottom: crosses nothing
        hand_route(sc, ln, [(180, 390), (480, 390), (480, 360)])
        assert ln._manual_base == (True, 0)
        # T goes above H: the frozen L now cuts the F -> H link
        sc._table_items['T'].setPos(400, 0)
        assert ln._user_modified            # nothing is decided mid-move
        assert sc._check_manual_lines(force=True) == [ln]
        assert not ln._user_modified
        assert not crossing_pairs(sc)
        assert path(ln)[0][1] < path(line(sc, 'F', 'H'))[0][1]

    def test_path_still_fine_is_kept(self, qapp):
        sc = self.scene()
        ln = line(sc, 'F', 'T')
        hand_route(sc, ln, [(180, 390), (480, 390), (480, 360)])
        sc._table_items['T'].setPos(430, 270)
        assert sc._check_manual_lines(force=True) == []
        assert ln._user_modified

    def test_running_through_a_table_hands_the_link_back(self, qapp):
        sc = self.scene()
        ln = line(sc, 'F', 'T')
        hand_route(sc, ln, [(180, 390), (480, 390), (480, 360)])
        sc._table_items['H'].setPos(220, 350)     # dropped on the path
        sc._table_items['T'].setPos(401, 280)     # the line's own table moves
        assert sc._check_manual_lines(force=True) == [ln]

    def test_crossing_the_user_drew_is_not_held_against_the_link(self, qapp):
        sc = self.scene()
        ln = line(sc, 'F', 'T')
        # drawn on purpose across the F -> H link
        hand_route(sc, ln, [(180, 50), (600, 50), (600, 320), (560, 320)])
        base = ln._manual_base
        sc._table_items['T'].setPos(400, 290)
        if sc._manual_state(ln)[1] <= base[1] and sc._manual_state(ln)[0] >= base[0]:
            assert sc._check_manual_lines(force=True) == []
            assert ln._user_modified


class TestHandles:
    def test_handle_avoids_a_table_covering_the_middle(self, qapp):
        sc = build({'A': (0, 0, 160, 80), 'B': (700, 0, 160, 80),
                    'C': (380, 200, 100, 80)}, [('A', 'B')])
        ln = line(sc, 'A', 'B')
        (x0, y), (x1, _) = path(ln)[0], path(ln)[-1]
        sc._table_items['C'].setPos(380, y - 40)   # sits on the middle
        ln._user_modified = True                   # keep the path as it is
        ln._vertices = [QPointF(x0, y), QPointF(x1, y)]
        ln._rebuild_path()
        ln._sync_drag_points()
        dp = ln._drag_points[0]
        c = rect(sc._table_items['C'])
        assert not (c[0] <= dp.pos().x() <= c[2])
        assert x0 < dp.pos().x() < x1 and dp.pos().y() == y

    def test_handles_linger_after_the_mouse_left_the_line(self, qapp):
        from PySide6.QtTest import QTest
        from dataforge_studio.ui.managers.er_diagram import relationship_line as rl
        sc = build({'A': (0, 0, 160, 80), 'B': (400, 200, 160, 80)}, [('A', 'B')])
        ln = line(sc, 'A', 'B')
        ln._sync_drag_points()
        for dp in ln._drag_points:
            dp.setVisible(True)
        ln._schedule_hide()
        assert all(dp.isVisible() for dp in ln._drag_points)
        QTest.qWait(rl.HANDLE_LINGER_MS + 150)
        assert not any(dp.isVisible() for dp in ln._drag_points)


class TestAddReferencedTables:
    """Right-click on a table -> add every table it points to through a FK."""

    def test_only_missing_targets_of_outgoing_fks_each_once(self):
        from dataforge_studio.ui.managers.er_diagram_manager import ERDiagramManager
        fk = lambda f, t, i: ForeignKeyInfo(f"FK{i}", f, f"c{i}", t, "id")
        fks = [fk('fact', 'dim_A', 0), fk('fact', 'dim_B', 1), fk('fact', 'dim_A', 2),
               fk('fact', 'fact', 3), fk('fact', 'dim_C', 4), fk('other', 'fact', 5)]
        assert ERDiagramManager.referenced_tables(fks, 'fact', ['fact', 'dim_C'])             == ['dim_A', 'dim_B']

    def test_new_tables_are_stacked_in_columns_without_overlap(self):
        from dataforge_studio.ui.managers.er_diagram_manager import ERDiagramManager
        sizes = [(160, 80)] * 7
        pos = ERDiagramManager.stack_positions(sizes, 1000, 50, max_height=400)
        assert pos[0] == (1000, 50)
        boxes = [(x, y, x + w, y + h) for (x, y), (w, h) in zip(pos, sizes)]
        for i, a in enumerate(boxes):
            assert a[3] - 50 <= 400
            for b in boxes[i + 1:]:
                assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1]
        assert len({x for x, _ in pos}) == 3     # three tables per column


class TestNewGroupPlacement:
    """A new group frame must not appear over tables: it would capture them."""

    @staticmethod
    def spot(view, obstacles):
        from dataforge_studio.ui.managers.er_diagram_manager import ERDiagramManager
        return ERDiagramManager.free_spot(360, 240, view, obstacles)

    @staticmethod
    def overlaps(x, y, o):
        return x < o[2] and x + 360 > o[0] and y < o[3] and y + 240 > o[1]

    def test_top_left_of_the_view_when_it_is_empty(self):
        assert self.spot((0, 0, 1200, 800), [(600, 400, 800, 500)]) == (20, 20)

    def test_slides_to_the_first_free_place(self):
        tables = [(0, 0, 300, 200), (350, 0, 500, 300)]
        x, y = self.spot((0, 0, 1200, 800), tables)
        assert not any(self.overlaps(x, y, t) for t in tables)
        assert 0 <= x and x + 360 <= 1200 and 0 <= y and y + 240 <= 800

    def test_goes_left_of_everything_when_the_view_is_full(self):
        tables = [(x, y, x + 160, y + 80)
                  for x in range(0, 1200, 200) for y in range(0, 800, 120)]
        x, y = self.spot((0, 0, 1200, 800), tables)
        assert x + 360 < 0 and y == 0
        assert not any(self.overlaps(x, y, t) for t in tables)


class TestUndo:
    """Ctrl+Z takes back additions and removals of tables and groups."""

    @staticmethod
    def diagram():
        from dataforge_studio.database.models import (
            ERDiagram, ERDiagramGroup, ERDiagramFKMidpoint)
        d = ERDiagram(name='d', connection_id='c')
        d.add_table('fact', pos_x=10, pos_y=20)
        d.add_table('dim', pos_x=300, pos_y=40)
        d.groups.append(ERDiagramGroup(id='g1', name='G', x=0, y=0, width=100,
                                       height=100, diagram_id=d.id))
        d.fk_midpoints.append(ERDiagramFKMidpoint(
            from_table='fact', from_column='a', to_table='dim', to_column='id',
            mid_x=1, mid_y=2, seq=0))
        return d

    @staticmethod
    def entry(d, removed_tables=(), removed_groups=(), added_tables=(), added_groups=()):
        import copy
        return {
            'diagram_id': d.id,
            'tables': [copy.deepcopy(t) for t in d.tables if t.table_name in removed_tables],
            'midpoints': [copy.deepcopy(m) for m in d.fk_midpoints
                          if m.from_table in removed_tables or m.to_table in removed_tables],
            'groups': [copy.deepcopy(g) for g in d.groups if g.id in removed_groups],
            'added_tables': list(added_tables), 'added_groups': list(added_groups),
        }

    def test_removed_table_comes_back_where_it_was_with_its_hand_routed_link(self):
        from dataforge_studio.ui.managers.er_diagram_manager import ERDiagramManager
        d = self.diagram()
        e = self.entry(d, removed_tables=['dim'])
        d.remove_table('dim')
        d.fk_midpoints = []                       # as collected from the scene
        d.update_table_position('fact', 99, 99)   # moved after the removal
        ERDiagramManager.apply_undo(d, e)
        pos = {t.table_name: (t.pos_x, t.pos_y) for t in d.tables}
        assert pos == {'fact': (99, 99), 'dim': (300, 40)}
        assert [(m.to_table, m.mid_x) for m in d.fk_midpoints] == [('dim', 1)]

    def test_group_removed_with_its_tables_comes_back_whole(self):
        from dataforge_studio.ui.managers.er_diagram_manager import ERDiagramManager
        d = self.diagram()
        e = self.entry(d, removed_tables=['dim'], removed_groups=['g1'])
        d.remove_table('dim')
        d.groups = []
        ERDiagramManager.apply_undo(d, e)
        assert d.get_table_names() == ['fact', 'dim']
        assert [g.id for g in d.groups] == ['g1']

    def test_additions_are_taken_back(self):
        from dataforge_studio.database.models import ERDiagramGroup
        from dataforge_studio.ui.managers.er_diagram_manager import ERDiagramManager
        d = self.diagram()
        e = self.entry(d, added_tables=['dim2'], added_groups=['g2'])
        d.add_table('dim2')
        d.groups.append(ERDiagramGroup(id='g2', name='N', x=0, y=0, width=1,
                                       height=1, diagram_id=d.id))
        ERDiagramManager.apply_undo(d, e)
        assert d.get_table_names() == ['fact', 'dim']
        assert [g.id for g in d.groups] == ['g1']


class TestWorkspaceDiagramSources:
    """In a workspace a diagram is shown with where it comes from."""

    def test_same_name_on_test_and_production_is_told_apart(self):
        from dataforge_studio.database.models import ERDiagram
        from dataforge_studio.ui.managers.workspace_manager import WorkspaceManager
        ds = [ERDiagram(name='Ventes', connection_id='p', database_name='DWH'),
              ERDiagram(name='Ventes', connection_id='t', database_name='DWH'),
              ERDiagram(name='Achats', connection_id='p', database_name='DWH'),
              ERDiagram(name='Divers', connection_id='t', database_name='')]
        src = WorkspaceManager.diagram_sources(ds, {'p': 'PROD', 't': 'TEST'})
        assert {k: [d.name for d in v] for k, v in src.items()} == {
            'PROD / DWH': ['Achats', 'Ventes'], 'TEST': ['Divers'],
            'TEST / DWH': ['Ventes']}


class TestResizeFromAnyEdge:
    """Tables and groups resize from the four edges; the opposite edge stays put."""

    @staticmethod
    def start(item):
        item._resize_start_size = (item.width, item.height)
        item._resize_start_origin = (item.pos().x(), item.pos().y())

    def test_left_edge_of_a_table_moves_its_origin_and_keeps_the_right_edge(self, qapp):
        sc = build({'A': (100, 100, 200, 150), 'B': (500, 100, 160, 80)}, [('A', 'B')])
        a = sc._table_items['A']
        self.start(a)
        a.resize_from('l', -40, 0)
        assert (a.pos().x(), a.pos().y(), a.width, a.height) == (60, 100, 240, 150)
        assert a.pos().x() + a.width == 300
        # the link still leaves from the (unchanged) right edge
        assert path(line(sc, 'A', 'B'))[0][0] == 300

    def test_top_left_corner_and_minimum_size(self, qapp):
        sc = build({'A': (100, 100, 200, 150)}, [])
        a = sc._table_items['A']
        self.start(a)
        a.resize_from('lt', 500, 500)           # far past the opposite corner
        assert (a.width, a.height) == (a.MIN_WIDTH, a.MIN_HEIGHT)
        assert (a.pos().x() + a.width, a.pos().y() + a.height) == (300, 250)

    def test_right_and_bottom_edges_behave_as_before(self, qapp):
        sc = build({'A': (100, 100, 200, 150)}, [])
        a = sc._table_items['A']
        self.start(a)
        a.resize_from('rb', 30, 20)
        assert (a.pos().x(), a.pos().y(), a.width, a.height) == (100, 100, 230, 170)

    def test_group_resized_by_top_left_carries_its_tables(self, qapp):
        sc = build({'A': (120, 140, 160, 80), 'Out': (600, 600, 160, 80)}, [])
        g = sc.add_group('g', 'G', 100, 100, 300, 200)
        a, out = sc._table_items['A'], sc._table_items['Out']
        g.begin_resize('lt')
        g.resize_from('lt', -50, -30)
        g.resize_from('lt', -60, -40)           # the drag goes on: no drift
        assert (g.pos().x(), g.pos().y(), g.width, g.height) == (40, 60, 360, 240)
        # the table keeps its offset from the top-left corner (20, 40) ...
        assert (a.pos().x() - g.pos().x(), a.pos().y() - g.pos().y()) == (20, 40)
        # ... the right and bottom edges did not move, a table outside neither
        assert (g.pos().x() + g.width, g.pos().y() + g.height) == (400, 300)
        assert (out.pos().x(), out.pos().y()) == (600, 600)

    def test_group_resized_by_right_or_bottom_leaves_its_tables(self, qapp):
        sc = build({'A': (120, 140, 160, 80)}, [])
        g = sc.add_group('g', 'G', 100, 100, 300, 200)
        g.begin_resize('rb')
        g.resize_from('rb', 80, 50)
        assert (g.pos().x(), g.pos().y(), g.width, g.height) == (100, 100, 380, 250)
        assert (sc._table_items['A'].pos().x(), sc._table_items['A'].pos().y()) == (120, 140)

    def test_grip_zones(self, qapp):
        sc = build({'A': (0, 0, 200, 150)}, [])
        a = sc._table_items['A']
        assert a._resize_mode_at(QPointF(-3, 70)) == 'l'
        assert a._resize_mode_at(QPointF(100, -3)) == 't'
        assert a._resize_mode_at(QPointF(-3, -3)) == 'lt'
        assert a._resize_mode_at(QPointF(205, 155)) == 'rb'
        assert a._resize_mode_at(QPointF(205, -3)) == 'rt'
        assert a._resize_mode_at(QPointF(100, 70)) is None
        assert a._resize_mode_at(QPointF(-30, 70)) is None


class TestBundleAroundAHandRoutedLink:
    """fact_Ritm regression: a group moved up-left of the fact table. Its four
    links leave the same edge as a hand-routed link and must nest under it."""

    TABLES = {
        'fact_Ritm': (536, 270, 242, 298),
        'dim_Priority': (-206, 161, 183, 80), 'dim_Category_Ritm': (-200, 60, 160, 80),
        'dim_SubCategory_Ritm': (6, 111, 176, 80), 'dim_Category_Item': (12, -7, 185, 80),
        'dim_Configuration_Item': (339, 121, 210, 80), 'dim_Contact_Type': (339, 27, 179, 80),
        'dim_Site': (534, 28, 188, 80), 'dim_User_Type': (573, 119, 162, 80),
        'dim_User': (763, 88, 187, 80),
    }

    @pytest.fixture
    def ritm(self, qapp):
        sc = build(self.TABLES, [('fact_Ritm', n) for n in self.TABLES if n != 'fact_Ritm'])
        hand_route(sc, line(sc, 'fact_Ritm', 'dim_Contact_Type'),
                   [(536, 363), (295, 363), (295, 67), (339, 67)])
        sc._compute_line_offsets()
        return sc

    def test_no_crossing_and_no_table_crossed(self, ritm):
        assert crossing_pairs(ritm) == 0
        assert not [ln for ln in ritm._relationship_lines if tables_crossed(ritm, ln)]

    def test_links_are_nested_under_the_hand_routed_one(self, ritm):
        anchor = lambda n: path(line(ritm, 'fact_Ritm', n))[0][1]
        bend = lambda n: path(line(ritm, 'fact_Ritm', n))[1][0]
        group = ['dim_Category_Item', 'dim_Category_Ritm',
                 'dim_SubCategory_Ritm', 'dim_Priority']
        # all four leave below the hand-routed anchor, which they would cross otherwise
        assert all(anchor(n) > 363 for n in group)
        # the nearest bend is the highest anchor
        by_anchor = sorted(group, key=anchor)
        assert by_anchor == sorted(group, key=bend, reverse=True)

    def test_no_squeeze_between_unrelated_tables(self, ritm):
        # dim_Category_Item used to take the other L, through the 41 px gap
        # between dim_Site and dim_User and 3 px above dim_Contact_Type
        ln = line(ritm, 'fact_Ritm', 'dim_Category_Item')
        assert ln._from_side == 'left'


class TestFkBadge:
    """Circle = grouped FKs, square = one composite FK, both = a mix."""

    @staticmethod
    def scene(group):
        sc = ERDiagramScene()
        sc.set_group_fks(group)
        for n, x in (('fact', 0), ('cal', 400), ('user', 800), ('mix', 1200)):
            sc.add_table(n, [{'name': 'id', 'type': 'int'}], ['id'], [], pos_x=x, pos_y=0)
        fk = ForeignKeyInfo
        sc.add_relationships([
            fk('FK_open', 'fact', 'opened', 'cal', 'day'),       # 2 simple FKs
            fk('FK_close', 'fact', 'closed', 'cal', 'day'),
            fk('FK_user', 'fact', 'contract', 'user', 'contract'),  # 1 composite FK
            fk('FK_user', 'fact', 'sid', 'user', 'sid'),
            fk('FK_m1', 'fact', 'a', 'mix', 'a'),                 # composite + simple
            fk('FK_m1', 'fact', 'b', 'mix', 'b'),
            fk('FK_m2', 'fact', 'c', 'mix', 'a'),
        ])
        return sc

    def test_grouped(self, qapp):
        sc = self.scene(True)
        assert line(sc, 'fact', 'cal').badge() == (2, True, False)    # circle 2
        assert line(sc, 'fact', 'user').badge() == (2, False, True)   # square 2
        assert line(sc, 'fact', 'mix').badge() == (2, True, True)     # circle in square

    def test_ungrouped_keeps_the_composite_whole(self, qapp):
        sc = self.scene(False)
        to = lambda n: [ln for ln in sc._relationship_lines if ln.to_table.table_name == n]
        assert len(to('cal')) == 2 and len(to('user')) == 1 and len(to('mix')) == 2
        assert to('user')[0].badge() == (2, False, True)


class TestUngroupedFksOfOnePair:
    """Group FKs off: the separate FKs between two tables must not cross."""

    @pytest.mark.parametrize("pos", [(330, 420), (-330, 420), (330, -260), (-330, -260)])
    def test_l_bundle_does_not_cross(self, qapp, pos):
        sc = ERDiagramScene()
        sc.set_group_fks(False)
        sc.add_table('fact', [{'name': 'id', 'type': 'int'}], ['id'], [],
                     pos_x=0, pos_y=0, width=200, height=300)
        sc.add_table('dim', [{'name': 'id', 'type': 'int'}], ['id'], [],
                     pos_x=pos[0], pos_y=pos[1], width=160, height=80)
        sc.add_table('other', [{'name': 'id', 'type': 'int'}], ['id'], [],
                     pos_x=pos[0], pos_y=120, width=160, height=80)
        sc.add_relationships([
            ForeignKeyInfo('FK_open', 'fact', 'opened', 'dim', 'id'),
            ForeignKeyInfo('FK_close', 'fact', 'closed', 'dim', 'id'),
            ForeignKeyInfo('FK_reopen', 'fact', 'reopened', 'dim', 'id'),
            ForeignKeyInfo('FK_other', 'fact', 'o', 'other', 'id'),
        ])
        assert len(sc._relationship_lines) == 4
        assert crossing_pairs(sc) == 0
        assert_orthogonal(sc)


class TestOfferWorkspacesForANewDiagram:
    """A new diagram is offered the workspaces of its siblings on the same base."""

    def test_only_workspaces_of_diagrams_of_the_same_database(self):
        from types import SimpleNamespace as NS
        from dataforge_studio.database.models import ERDiagram
        from dataforge_studio.ui.managers.er_diagram_manager import ERDiagramManager
        new = ERDiagram(name='new', connection_id='c', database_name='DWH')
        same1 = ERDiagram(name='a', connection_id='c', database_name='DWH')
        same2 = ERDiagram(name='b', connection_id='c', database_name='DWH')
        other_db = ERDiagram(name='x', connection_id='c', database_name='STAGING')
        links = {same1.id: [NS(id='w2', name='Ventes'), NS(id='w1', name='achats')],
                 same2.id: [NS(id='w2', name='Ventes')],
                 other_db.id: [NS(id='w3', name='Autre')], new.id: [NS(id='w9', name='Z')]}
        db = NS(get_er_diagrams_by_connection=lambda cid: [new, same1, same2, other_db],
                get_er_diagram_workspaces=lambda did: links.get(did, []))
        assert [w.id for w in ERDiagramManager.sibling_workspaces(db, new)] == ['w1', 'w2']
