import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import app
import model
import route_book as book
import sharing
import sweep
import tasks
import tracker
from chart import Chart
from following import mix
from path_library import Library
from system_path import Shape, split
from test_combat import default_plan_book, state


class SystemPathTests(TestCase):
    def setUp(self):
        self.enterContext(default_plan_book())
        self.enterContext(patch("tracker.catch_rules.load", return_value=[]))
        self.tmp = self.enterContext(TemporaryDirectory())
        self.enterContext(
            patch.object(
                sweep,
                "drawing",
                side_effect=lambda w, p, m: Path(self.tmp) / f"{w}-{p}-{m}.json",
            )
        )
        self.f = state()
        self.spots = [
            s
            for s in model.spawn_groups().values()
            if 500001 in s.forms and s.world == 100 and s.y is not None
        ]
        self.nodes = model.transfer_nodes(100, self.f.nodes)
        self.a, self.b = self.spots[:2]
        self.node = model.nearest(self.a, self.nodes)

    def shape(self):
        return Shape(100, 500001, 0, [self.a, self.b], {self.a.line: self.node})

    def test_departure_follows_first_bezier_without_returning_to_pad(self):
        from safe_route import departure_targets
        from system_path import Edge, Knot

        edge = Edge("test", [Knot(0, 0, 0, right=(0, 30), warp=True),
                             Knot(30, 0, 0, left=(0, 30)), Knot(50, 0, 0)], True)
        edge.rebuild()
        self.assertEqual(departure_targets(edge, edge.points[0]), edge.points[1:])
        self.assertEqual(departure_targets(edge, edge.points[8]), edge.points[9:])
        self.assertIn(edge.knots[1].point(), departure_targets(edge, edge.points[-1]))

    def test_recorded_edits_preserve_raw_samples_and_replay_both_sides(self):
        stops = [self.a, self.b]
        lines = [s.line for s in stops]
        samples = [mix(self.node, self.a, i / 150) for i in range(150)]
        samples += [mix(self.a, self.b, i / 150) for i in range(151)]
        section = {
            "node": self.node.id,
            "lines": lines,
            "cuts": [0, 150, 300],
            "points": [{"x": p.x, "y": p.y, "z": p.z, "riding": True} for p in samples],
        }
        data = {
            "schema": 2,
            "stations": sweep.coordinates(lines, stops),
            "sections": [section],
        }
        lib = Library(sweep.drawing(100, 500001, 0))
        lib.save("原版", data)
        other = lib.selected
        lib.save("待编辑", data)
        key = lib.selected
        _, raw, transfers = sweep.decode_user(data, stops, set())
        shape = sweep.recording_shape(stops, raw, transfers, data)
        self.assertEqual([len(e.knots) for e in shape.edges], [2, 2])
        a = shape.edges[0].knots[-1]
        self.assertIs(a, shape.edges[1].knots[0])
        shape.select([a])
        a.x += 15
        a.y += 3
        a.move_handle("left", 5, 7)
        a.move_handle("right", 6, 1, single=True)
        shape.update()
        shape.edges[1].insert(0, 0.4, a.y + 5)
        self.assertTrue(shape.can_save())
        shape.save(lib)
        saved = Library(lib.file)
        self.assertEqual(saved.selected, key)
        self.assertEqual(saved.records[other]["data"], data)
        doc = saved.records[key]["data"]
        self.assertEqual(doc["sections"], data["sections"])
        _, tracks, plan = sweep.load_user(lib.file, stops, set(), record_id=key)
        self.assertEqual(plan, transfers)
        for line, edge in zip(lines, shape.edges):
            self.assertEqual(tracks[line].points, edge.points)
        self.assertEqual(tracks[lines[0]].points[-1], tracks[lines[1]].points[0])
        reopened = sweep.recording_shape(stops, raw, transfers, doc)
        self.assertFalse(reopened.modified())
        reopened.reset()
        self.assertTrue(reopened.can_save())
        reopened.save(saved)
        self.assertEqual(sweep.load_user(lib.file, stops, set())[1], raw)

    def test_profile_centers_overhead_edits_once_at_current_zoom(self):
        q = QApplication.instance() or QApplication([])
        c = Chart()
        self.addCleanup(c.close)
        c.setAttribute(Qt.WA_DontShowOnScreen)
        c.resize(700, 700)
        c.spots = c.route = [self.a, self.b]
        c.pet = 500001
        c.shape = self.shape()
        c.transfers = {self.a.line: self.node}
        c.editing = True
        edge = c.shape.edges[-1]
        c.center_position((self.a.x + self.b.x) / 2, (self.a.z + self.b.z) / 2, 16)
        c.show()
        q.processEvents()
        QTest.mouseClick(c, Qt.LeftButton, pos=c.rect().center())
        vertex = c.shape.active
        self.assertIn(vertex, edge.knots[1:-1])

        def marker(knot):
            return next(pt for pt, k, _ in c.hit_items if k is knot)

        for knot, zoom in ((vertex, 4), (edge.knots[-1], 1)):
            if knot is not vertex:
                c.set_profile(False)
                c.center_on(self.b)
                q.processEvents()
                pos = marker(knot).toPoint()
                QTest.mousePress(c, Qt.LeftButton, pos=pos)
                QTest.mouseMove(c, pos + QPoint(12, 5))
                QTest.mouseRelease(c, Qt.LeftButton, pos=pos + QPoint(12, 5))
            self.assertIs(c.shape.active, knot)
            c.xzoom = zoom
            c.set_profile(True)
            q.processEvents()
            self.assertEqual(c.xzoom, zoom)
            self.assertAlmostEqual(marker(knot).x(), c.plot.center().x())
            c.scroll_profile(c.xoffset - 30)
            q.processEvents()
            self.assertAlmostEqual(marker(knot).x(), c.plot.center().x() + 30)

    def test_right_drag_on_height_chart_pans_without_deleting(self):
        q = QApplication.instance() or QApplication([])
        c = Chart()
        self.addCleanup(c.close)
        c.setAttribute(Qt.WA_DontShowOnScreen)
        c.resize(700, 500)
        c.spots = c.route = [self.a, self.b]
        c.shape = self.shape()
        edge = c.shape.edges[0]
        vertex = edge.insert(0, 0.5, self.a.y)
        c.editing = True
        c.set_profile(True)
        c.xzoom = 1.3
        c.show()
        q.processEvents()
        start = next(pt.toPoint() for pt, k, _ in c.hit_items if k is vertex)
        for editing in (True, False):
            c.editing = editing
            before = c.xoffset
            QTest.mousePress(c, Qt.RightButton, pos=start)
            QTest.mouseMove(c, start - QPoint(35, 0))
            QTest.mouseRelease(c, Qt.RightButton, pos=start - QPoint(35, 0))
            self.assertEqual(c.xoffset, before + 35)
            self.assertIn(vertex, edge.knots)
            self.assertIsNone(c.press)

    def test_hidden_lift_knot_can_be_selected_in_the_linked_height_view(self):
        q = QApplication.instance() or QApplication([])
        c = Chart()
        split_view = c.combined()
        self.addCleanup(split_view.close)
        split_view.setAttribute(Qt.WA_DontShowOnScreen)
        split_view.resize(850, 720)
        c.spots = c.route = [self.a, self.b]
        c.pet = 500001
        c.shape = self.shape()
        c.transfers = {self.a.line: self.node}
        c.editing = True
        edge = c.shape.edges[-1]
        station = edge.knots[-1]
        lift = edge.insert(len(edge.knots)-2, 0.6, station.y + 18)
        lift.x, lift.z = station.x, station.z
        edge.rebuild()
        c.redraw()
        split_view.show()
        q.processEvents()
        c.center_on(self.b)
        q.processEvents()
        self.assertNotIn(lift, [k for _, k, _ in c.hit_items])
        marker = next(pt for pt, k, _ in c.hit_items if k is station)
        self.assertIs(c.hit(marker)[1], station)
        point = next(pt for pt, k, _ in c.elevation.hit_items if k is lift)
        QTest.mouseClick(c.elevation, Qt.LeftButton, pos=point.toPoint())
        q.processEvents()
        self.assertIs(c.shape.active, lift)
        self.assertIn(lift, [k for _, k, _ in c.hit_items])

    def test_overhead_pan_from_vertex_never_selects_moves_or_deletes_it(self):
        q = QApplication.instance() or QApplication([])
        c = Chart()
        self.addCleanup(c.close)
        c.setAttribute(Qt.WA_DontShowOnScreen)
        c.resize(700, 700)
        c.spots = c.route = [self.a, self.b]
        c.pet = 500001
        c.shape = self.shape()
        c.transfers = {self.a.line: self.node}
        edge = c.shape.edges[-1]
        vertex = edge.insert(0, 0.5, self.b.y)
        c.center_on(vertex)
        c.show()
        edited, picked = Mock(), Mock()
        c.edited.connect(edited)
        c.picked.connect(picked)
        delta = QPoint(34, -23)
        for editing in (False, True):
            c.editing = editing
            for button in (Qt.RightButton, Qt.MiddleButton):
                c.update()
                q.processEvents()
                before = c.pan
                start = c.rect().center()
                if editing:
                    start = next(pt.toPoint() for pt, k, _ in c.hit_items if k is vertex)
                QTest.mousePress(c, button, pos=start)
                QTest.mouseMove(c, start + delta)
                QTest.mouseRelease(c, button, pos=start + delta)
                self.assertEqual(c.pan, before + QPointF(delta))
                self.assertIn(vertex, edge.knots)
                self.assertIsNone(c.press)
                edited.assert_not_called()
                picked.assert_not_called()
        q.processEvents()
        pos = next(pt.toPoint() for pt, k, _ in c.hit_items if k is vertex)
        QTest.mouseClick(c, Qt.RightButton, pos=pos)
        self.assertNotIn(vertex, edge.knots)
        edited.assert_called_once()

    def test_box_move_handle_modifiers_and_station_persistence(self):
        q = QApplication.instance() or QApplication([])
        c = Chart()
        c.resize(700, 700)
        c.setAttribute(Qt.WA_DontShowOnScreen)
        c.spots = c.route = [self.a, self.b]
        c.pet = 500001
        c.shape = self.shape()
        c.transfers = {self.a.line: self.node}
        c.editing = True
        c.center_on(self.a)
        c.show()
        try:
            edge, following = c.shape.edges
            a = edge.knots[-1]
            index = max(range(len(following.knots) - 1),
                        key=lambda i: following.knots[i].point().flat(following.knots[i + 1]))
            v = following.insert(index, 0.5, self.b.y)
            q.processEvents()

            def handle(k, role):
                return next(
                    pt for pt, knot, side in c.hit_items if k is knot and role == side
                )

            def drag(start, end, mods=Qt.NoModifier):
                QTest.mousePress(c, Qt.LeftButton, mods, start.toPoint())
                event = Mock()
                event.modifiers.return_value = mods
                event.position.return_value = end
                c.route_move(event)
                QTest.mouseRelease(c, Qt.LeftButton, mods, end.toPoint())
                q.processEvents()

            p, r = handle(a, "vertex"), handle(v, "vertex")
            drag(
                QPointF(min(p.x(), r.x()) - 20, max(p.y(), r.y()) + 20),
                QPointF(max(p.x(), r.x()) + 20, min(p.y(), r.y()) - 20),
            )
            self.assertTrue({a, v} <= c.shape.selection)
            # The default path now has real selectable takeoff and detour knots.
            self.assertEqual(c.shape.selection, {
                k for pos, k, side in c.hit_items if side == "vertex"
                and min(p.x(), r.x()) - 20 <= pos.x() <= max(p.x(), r.x()) + 20
                and min(p.y(), r.y()) - 20 <= pos.y() <= max(p.y(), r.y()) + 20
            })
            initial = (a.x, a.z, v.x, v.z)
            drag(p, p + QPointF(15, 8))
            self.assertNotEqual(a.x, initial[0])
            self.assertAlmostEqual(a.x - initial[0], v.x - initial[2])
            self.assertAlmostEqual(a.z - initial[1], v.z - initial[3])
            handles = v.left, v.right
            pt = handle(a, "right")
            drag(pt, pt + QPointF(4, 10), Qt.ControlModifier)
            self.assertEqual(a.left, (0, 0))
            self.assertNotEqual(a.right, (0, 0))
            QTest.keyClick(c, Qt.Key_Shift)
            self.assertEqual(a.left, tuple(-n for n in a.right))
            self.assertEqual((v.left, v.right), handles)
            c.shape.save()
            saved = self.shape()
            original = saved.original_position(saved.edges[0].knots[-1])
            self.assertEqual((original.x, original.y, original.z), (self.a.x, self.a.y, self.a.z))
            self.assertEqual(saved.geometry(), c.shape.geometry())
            self.assertTrue(all(saved.changed(e) for e in saved.edges))
            self.assertEqual(saved.edges[0].points[-1], saved.edges[1].points[0])
        finally:
            c.close()
            q.processEvents()

    def test_global_route_exchange_switches_map_category_and_target(self):
        q = QApplication.instance() or QApplication([])
        with (
            patch.object(app, "read", return_value=self.f),
            patch.object(app, "game_pid", return_value=1),
            patch.object(app.QMessageBox, "warning") as warning,
        ):
            u = app.App()
            u.setAttribute(Qt.WA_DontShowOnScreen)
            u.timer.stop()
            u.show()
            try:
                for mode in (book.FAMILY, book.NAME):
                    u.views.button(mode).setChecked(True)
                    u.choose_world(100)
                    u.search.setText("雾球蛙")
                    u.system.click()
                    u.pen.click()
                    anchor = u.chart.shape.edges[0].knots[-1]
                    u.chart.shape.select([anchor])
                    anchor.x += 4
                    anchor.move_handle("left", 3, -5, single=True)
                    u.chart.shape.update()
                    u.save_system()
                    expected = u.chart.shape.geometry()
                    ident = u.pet
                    target = str(Path(self.tmp) / f"export-{mode}.json")
                    with patch.object(app.QFileDialog, "getSaveFileName", return_value=(target, "")):
                        u.export_route_button.click()
                    doc = json.loads(Path(target).read_text("utf8"))
                    self.assertEqual(doc["pet"], ident)
                    self.assertEqual(doc["category"], "种族" if mode == book.FAMILY else "名称")
                    u.views.button(3 - mode).setChecked(True)
                    u.choose_world(101)
                    u.search.setText("不存在的奇波")
                    self.assertFalse(u.export_route_button.isEnabled())
                    self.assertTrue(u.import_route_button.isEnabled())
                    with patch.object(app.QFileDialog, "getOpenFileName", return_value=(target, "")):
                        u.import_route_button.click()
                        self.assertEqual((u.world, u.mode, u.pet), (100, mode, ident))
                        self.assertTrue(u.use.isChecked())
                        self.assertEqual(u.chart.shape.geometry(), expected)
                        self.assertEqual(sharing.route_document(u)["data"], doc["data"])
                        self.assertTrue(u.pen.isEnabled())
                        first_key = u.library.selected
                        u.import_route_button.click()
                        self.assertNotEqual(first_key, u.library.selected)
                        self.assertIn(first_key, u.library.records)
                    warning.assert_not_called()
                    _, tracks, nodes = sweep.load_user(u.path_file, u.chart.spots, set())
                    self.assertEqual(nodes, doc["data"]["transfers"])
                    self.assertEqual(tracks[anchor.line].points[-1], anchor.point())
                    previous = u.path_file.read_bytes()
                    doc["data"]["transfers"][0] = -10
                    sharing.write_json(target, doc)
                    with self.assertRaises(ValueError):
                        sharing.import_route(target, u.book, u.pools)
                    self.assertEqual(u.path_file.read_bytes(), previous)
            finally:
                if u.chart.editing:
                    u.cancel_system()
                u.close()
                q.processEvents()

    def test_curve_execution_and_reset(self):
        shape = self.shape().draft()
        first, second = shape.edges
        k = first.insert(0, 0.45, self.a.y + 8)
        k.z += 12
        k.move_handle("left", 4, -2)
        first.knots[-1].y += 5
        first.rebuild()
        second.rebuild()
        self.assertEqual(second.points[0], first.points[-1])
        self.assertFalse(shape.file.exists())
        shape.save()
        saved = self.shape()
        self.assertEqual(saved.edges[0].points, first.points)
        other = Shape(100, 500001, 3, [self.a, self.b], {self.a.line: self.node})
        self.assertFalse(other.changed(other.edges[0]))
        self.f.groups.clear()
        d = Mock()
        d.wait.return_value = self.f
        lines = [self.a.line, self.b.line]
        with patch.object(tracker, "Travel") as travel, patch.object(tracker, "log"):
            tracker.Driver.run_sweep(
                d, lines, 500001, lines, self.node.id, [self.node.id, None], system=True
            )
            runs = travel.return_value.run.call_args_list
            self.assertEqual(runs[0].args[0].points, first.points)
            self.assertEqual(runs[1].args[0].points, second.points)
        new = self.shape()
        new.reset()
        self.assertFalse(new.changed(new.edges[0]))
        self.assertEqual(self.shape().edges[0].points, first.points)
        new.undo()
        self.assertEqual(new.edges[0].points, first.points)
        new.reset()
        new.save()
        original = self.shape()
        self.assertFalse(any(original.changed(e) for e in original.edges))

    def test_cut_preserves_curve_and_changed_origin_is_independent(self):
        shape = self.shape()
        e = shape.edges[0]
        k = e.insert(0, 0.5, self.a.y)
        k.move_handle("right", 4, 7)
        a, b = e.knots[:2]
        before = [split(a, b, t)[2] for t in (0.25, 0.5, 0.75)]
        c = e.insert(0, 0.5, self.a.y)
        after = [split(a, c, 0.5)[2], c, split(c, b, 0.5)[2]]
        for p, q in zip(before, after):
            self.assertLess(p.flat(q), 1e-8)
        shape.save()
        another = next(n for n in self.nodes.values() if n.id != self.node.id)
        changed = Shape(100, 500001, 0, [self.a, self.b], {self.a.line: another})
        self.assertFalse(changed.changed(changed.edges[0]))

    def test_cache_warm_start(self):
        catalog = {s.line: s for s in self.spots}
        with patch.object(book, "CACHE", Path(self.tmp) / "plans"):
            first, _ = book.prepare(catalog, self.f, worlds=[100])
            with (
                patch.object(
                    sweep, "system_path", side_effect=AssertionError("unneeded solve")
                ),
                patch.object(app, "Loading", side_effect=AssertionError()),
            ):
                second, _ = book.prepare(
                    catalog,
                    self.f,
                    worlds=[100],
                    solve=Mock(side_effect=AssertionError()),
                )
                self.assertEqual(first, second)
                third, _ = book.prepare(catalog, self.f, worlds=[100], existing=first)
                self.assertIs(first[100, 0][500001], third[100, 0][500001])
            with patch.object(sweep, "system_path", wraps=sweep.system_path) as plan:
                book.compute(
                    [replace(self.a, x=self.a.x + 1), self.b], 500001, set(), self.nodes
                )
                self.assertTrue(plan.called)

    def test_line_tool_box_selection_and_backspace(self):
        import task_paths
        q = QApplication.instance() or QApplication([])
        c = Chart()
        self.addCleanup(c.close)
        c.setAttribute(Qt.WA_DontShowOnScreen)
        c.resize(700, 700)
        c.spots = c.route = [self.a, self.b]
        c.pet = 500001
        c.transfers = {self.a.line: self.node}
        shape = c.shape = task_paths.catalogue_draft(self.shape(), self.nodes, c.transfers)
        c.editing = True
        c.center_on(self.a)
        c.show()
        q.processEvents()
        start, end = QPoint(240, 220), QPoint(430, 220)
        QTest.mouseClick(c, Qt.LeftButton, pos=start)
        self.assertFalse(shape.vertices)
        shape.drawing = False
        c.set_profile(False)
        q.processEvents()
        for pos in (start, end):
            QTest.mouseClick(c, Qt.LeftButton, pos=pos)
            q.processEvents()
        self.assertEqual(len(shape.vertices), 2)
        shape.drawing = True
        shape.clear_pick()
        c.set_profile(False)
        q.processEvents()
        for pos in (start, end):
            QTest.mouseClick(c, Qt.LeftButton, pos=pos)
            q.processEvents()
        self.assertEqual(shape.wires, [tuple(shape.vertices)])
        QTest.mouseClick(c, Qt.LeftButton, pos=start)
        QTest.mouseClick(c, Qt.LeftButton, Qt.ShiftModifier, QPoint(335, 220))
        self.assertFalse(shape.wires)
        self.assertIsNone(shape.pending)
        for drawing in (True, False):
            shape.drawing = drawing
            c.set_profile(False)
            q.processEvents()
            origin = start - QPoint(20, 30)
            QTest.mousePress(c, Qt.LeftButton, pos=origin)
            QTest.mouseMove(c, end + QPoint(30, 30))
            QTest.mouseRelease(c, Qt.LeftButton, pos=end + QPoint(30, 30))
            self.assertEqual({k for k in shape.selection if k.vertex}, set(shape.vertices))
            self.assertEqual(len(shape.vertices), 2)
        QTest.keyClick(c, Qt.Key_Delete)
        self.assertEqual(len(shape.vertices), 2)
        QTest.keyClick(c, Qt.Key_Backspace)
        self.assertFalse(shape.vertices)
        QTest.keyClick(c, Qt.Key_Z, Qt.ControlModifier)
        self.assertEqual(len(shape.vertices), 2)

    def test_ignored_intermediate_station_removes_incident_curves(self):
        stops = self.spots[:3]
        a, b, c = [s.line for s in stops]
        data = dict(schema=3, stations=sweep.coordinates([a,b,c], stops),
                    lines=[a,b,c], transfers=[self.node.id, None, None],
                    edits={"curves": {f"s{a}-{b}": [], f"s{b}-{c}": []}})
        lines, tracks, transfers = sweep.decode_user(data, [stops[0], stops[2]], {b})
        self.assertEqual(lines, [a, c])
        self.assertEqual(transfers, [self.node.id, None])
        self.assertEqual(tracks[c].knots[0].line, a)
        self.assertEqual(sweep.decode_user(data, stops, set())[0], [a,b,c])
        self.assertEqual(sweep.decode_user(data, stops, {a,b})[2], [self.node.id])
        self.assertEqual(sweep.decode_user(data, stops, {a,b,c}), ([], {}, []))

    def test_pen_and_height_gestures(self):
        q = QApplication.instance() or QApplication([])
        with (
            patch.object(app, "read", return_value=self.f),
            patch.object(app, "game_pid", return_value=1),
        ):
            u = app.App()
            u.setAttribute(Qt.WA_DontShowOnScreen)
            u.show()
            u.timer.stop()
            try:
                u.by_family.click()
                u.search.setText("雾球蛙")
                q.processEvents()
                c = u.chart

                def drag(pos, delta):
                    QTest.mousePress(c, Qt.LeftButton, Qt.NoModifier, pos)
                    QTest.mouseMove(c, pos + delta, 20)
                    QTest.mouseRelease(c, Qt.LeftButton, Qt.NoModifier, pos + delta)
                    q.processEvents()

                base = c.shape
                u.pen.click()
                q.processEvents()
                self.assertFalse(u.save_system_button.isEnabled())
                u.reset_system()
                q.processEvents()
                self.assertFalse(u.save_system_button.isEnabled())
                self.assertFalse(u.sweep_button.isEnabled())
                self.assertTrue(c.wiring())
                u.wire_mode.click()
                q.processEvents()
                a, b, *_ = max(
                    c.segments,
                    key=lambda v: (
                        (v[0] - v[1]).manhattanLength() if not v[2].transfer else 0
                    ),
                )
                drag(((a + b) * 0.5).toPoint(), QPoint(5, 18))
                v = c.shape.active
                self.assertTrue(v.vertex)
                right = next(p for p, k, s in c.hit_items if s == "right")
                drag(right.toPoint(), QPoint(4, 8))
                self.assertEqual(v.left, tuple(-x for x in v.right))
                # Both panes operate on the same draft without a view switch.
                lower = c.elevation
                self.assertTrue(lower.isVisible())
                self.assertTrue(lower.profile)
                self.assertIs(lower.shape, c.shape)
                self.assertFalse(c.profile)
                pos = next(pt for pt, k, _ in lower.hit_items if k is v)
                self.assertTrue(lower.plot.contains(pos))
                with patch("route_view.QInputDialog.getDouble", return_value=(140.25, True)):
                    QTest.mouseDClick(lower, Qt.LeftButton, pos=pos.toPoint())
                q.processEvents()
                self.assertEqual(v.y, 140.25)
                self.assertIs(c.shape.active, v)
                self.assertFalse(c.profile)
                u.map_views.button(1).click()
                q.processEvents()
                self.assertFalse(lower.isVisible())
                focused = next(pt for pt, k, _ in c.hit_items if k is v)
                self.assertAlmostEqual(focused.x(), c.plot.center().x())
                # Restore the full route before checking every marker.
                QTest.mouseDClick(c, Qt.LeftButton, pos=QPoint(10, 10))
                q.processEvents()
                generated = sum(len(e.knots) - 2 for e in base.edges)
                self.assertEqual(len(c.hit_items), len(u.path) + generated + 1)
                for target in (v, c.shape.edges[0].knots[-1]):
                    y = target.y
                    pt = next(pt for pt, k, _ in c.hit_items if k is target)
                    drag(pt.toPoint(), QPoint(0, -14))
                    self.assertGreater(target.y, y)
                position = next(pos for pos, k, _ in c.hit_items if k is v)
                with patch(
                    "route_view.QInputDialog.getDouble", return_value=(167.25, True)
                ):
                    QTest.mouseDClick(
                        c, Qt.LeftButton, Qt.NoModifier, position.toPoint()
                    )
                self.assertEqual(v.y, 167.25)
                self.assertTrue(u.save_system_button.isEnabled())
                self.assertFalse(any(base.changed(e) for e in base.edges))
                u.save_system()
                self.assertFalse(u.save_system_button.isEnabled())
                self.assertTrue(c.shape.file.exists())
                data = c.shape.file.read_bytes()
                u.pen.click()
                self.assertFalse(u.save_system_button.isEnabled())
                u.reset_system()
                self.assertTrue(u.save_system_button.isEnabled())
                u.undo_system()
                self.assertFalse(u.save_system_button.isEnabled())
                u.reset_system()
                u.cancel_system()
                self.assertEqual(data, c.shape.file.read_bytes())
                self.assertTrue(any(c.shape.changed(e) for e in c.shape.edges))
                task = tasks.resolve_task(u, [u.world, u.mode, u.pet, None])
                self.assertTrue(task["system"])
                u.library.save("已有记录", [u.chart.spots[0].line])
                u.load_user_path(select=True)
                u.map_views.button(1).click()
                q.processEvents()
                self.assertTrue(u.use.isChecked())
                self.assertTrue(u.pen.isEnabled())
                self.assertIsNotNone(c.shape)
                u.pen.click()
                self.assertTrue(c.editing)
                u.cancel_system()
                self.assertFalse(c.editing)
                self.assertEqual(data, base.file.read_bytes())
                stop = u.chart.spots[0]
                points = [
                    {"x": stop.x + 4 + i, "y": stop.y + 3, "z": stop.z, "riding": False}
                    for i in range(10, -1, -1)
                ]
                section = {
                    "node": c.node.id,
                    "lines": [stop.line],
                    "cuts": [0, 10],
                    "points": points,
                }
                u.library.save("实地录制", {"schema": 2, "sections": [section]})
                u.load_user_path(select=True)
                u.preview()
                self.assertTrue(u.pen.isEnabled())
                marker = c.shape.edges[0].knots[-1]
                self.assertAlmostEqual(c.shape.original_position(marker).distance(marker), 5)
                u.pen.click()
                self.assertTrue(c.editing)
                end = c.shape.edges[0].knots[-1]
                end.x += 3
                c.shape.select([end])
                c.shape.update()
                u.save_system()
                self.assertFalse(c.editing)
                marker = c.shape.edges[0].knots[-1]
                self.assertEqual(marker.x, stop.x + 7)
                self.assertEqual(c.shape.original_position(marker).x, stop.x)
                self.assertEqual(data, base.file.read_bytes())
                u.pen.click()
                u.reset_system()
                u.save_system()
                marker = c.shape.edges[0].knots[-1]
                self.assertEqual(marker.x, stop.x + 4)
                self.assertAlmostEqual(c.shape.original_position(marker).distance(marker), 5)
            finally:
                if u.chart.editing:
                    u.cancel_system()
                u.close()
                q.processEvents()
