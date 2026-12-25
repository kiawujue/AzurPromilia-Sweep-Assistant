"""Fixed map paths, independent of the game window."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication

import app
import model
import rotation
import sweep
import tracker
from editor import Editor
from test_combat import default_plan_book, state


class MapSweep(TestCase):
    def setUp(self):
        self.enterContext(default_plan_book())
        self.enterContext(patch("tracker.catch_rules.load", return_value=[]))
        self.spots = [s for s in model.spawn_groups().values() if 500001 in s.forms]
        self.f = state()
        for s in self.spots:
            self.f.groups[s.object_id] = (s.group_id, "0" * s.capacity, "L")

    def test_order_and_mount(self):
        first, last = self.spots[-1], self.spots[0]
        self.f.mount = 6
        self.f.groups[last.object_id] = (last.group_id, "1" * last.capacity, "L")
        d = Mock()
        d.wait.return_value = self.f
        events = []
        with (
            patch.object(tracker, "Travel") as mover,
            patch.object(tracker, "log"),
            patch.object(tracker, "fight_site") as fight,
        ):
            m = mover.return_value
            m.run.side_effect = lambda: events.append(d.spot.line)
            m.approach.side_effect = lambda *a, **k: events.append("bend")

            def off():
                self.f.mount = 0
                events.append("off")

            m.dismount.side_effect = off
            tracker.Driver.run_sweep(
                d, [first.line, last.line], 500001, [first.line, [1, 2], last.line], 123
            )
            self.assertEqual(events, [first.line, "bend", last.line, "off"])
            self.assertTrue(all(call.kwargs["transit"] for call in mover.call_args_list))
            fight.assert_called_once()
            d.transfer.assert_called_once_with(first, self.f, 123)

    def test_all_empty(self):
        d = Mock()
        self.f.mount = 2
        d.wait.return_value = self.f
        with (
            patch.object(tracker, "Travel") as mover,
            patch.object(tracker, "log"),
            patch.object(tracker, "fight_site") as fight,
        ):
            result = tracker.Driver.run_sweep(d, [s.line for s in self.spots], 500001)
            self.assertEqual(result, tracker.EMPTY_SWEEP)
            d.focus_game.assert_not_called()
            d.transfer.assert_not_called()
            mover.assert_not_called()
            fight.assert_not_called()

    def test_replay_by_id(self):
        from dataclasses import asdict

        from path_library import Library
        from routes import Point

        first, last = self.spots[:2]
        lines = [first.line, last.line]
        node = model.nearest(first, model.transfer_nodes(first.world))

        def section(spot):
            return {
                "lines": [spot.line],
                "node": node.id,
                "cuts": [0, 1],
                "points": [asdict(Point(spot.x + dx, spot.y, spot.z, True, True)) for dx in (2, 0)],
            }

        data = {"schema": 2, "sections": [section(first), section(last)]}
        with (
            TemporaryDirectory() as tmp,
            patch("tracker.Travel") as travel,
            patch("tracker.log"),
            patch("tracker.sweep.drawing", return_value=Path(tmp) / "map.json"),
        ):
            lib = Library(Path(tmp) / "map.json")
            lib.save("等级 4", data)
            key = lib.selected
            lib.save(
                "等级 5", {"path": [last.line], "stations": sweep.coordinates([last.line], [last])}
            )
            driver = Mock()
            self.f.mount = 2
            driver.wait.return_value = self.f
            tracker.Driver.run_sweep(
                driver, lines, 500001, lines, node.id, [node.id, node.id], recorded=key,
                test_path=True,
            )
            self.assertEqual(travel.return_value.run.call_count, 2)
            travel.return_value.dismount.assert_not_called()
            self.assertEqual(travel.return_value.run.call_args.args[0].points[-1].x, last.x)
            filtered, tracks, origins = sweep.load_user(lib.file, [first, last], {first.line}, record_id=key)
            self.assertEqual(filtered, [last.line])
            self.assertEqual(list(tracks), [last.line])
            self.assertEqual(origins, [node.id])

    def test_invalid_paths(self):
        a, b = self.spots[:2]
        for path in (
            [],
            [a.line, a.line],
            [a.line, [0, 0]],
            [[0, 0], a.line],
            [a.line, [9999, 1], b.line],
            [0],
        ):
            with self.assertRaises(ValueError):
                sweep.resolve(path, self.spots)

    def test_legacy_paths_and_recording_without_drawing_tool(self):
        q = QApplication.instance() or QApplication([])
        with (
            TemporaryDirectory() as folder,
            patch.object(app, "read", return_value=self.f),
            patch.object(app, "game_pid", return_value=1),
            patch.object(sweep, "drawing", return_value=Path(folder) / "map.json"),
        ):
            u = app.App()
            u.search.setText("迅狼")
            old = list(u.path)
            self.assertFalse(any(b.text() == "绘制路径" for b in u.findChildren(app.QPushButton)))
            u.chart.picked.emit(2)
            self.assertEqual(u.places.currentRow(), 2)
            self.assertIsNone(u.draft)
            self.assertEqual(u.path, old)
            chosen = [u.chart.spots[2].line, [2, 3], u.chart.spots[1].line]
            u.library.save(
                "路线 1", {"path": chosen, "stations": sweep.coordinates(chosen, u.chart.spots)}
            )
            u.load_user_path(select=True)
            self.assertEqual(u.path, chosen)
            self.assertTrue(u.use.isChecked())
            u.system.click()
            self.assertEqual(u.path, old)
            u.filter()
            self.assertEqual(u.path, chosen)
            self.assertEqual(u.places.item(0, 4).text(), "用户路径")
            saved = u.path_file.read_bytes()
            first = u.chart.spots[0]
            u.ignore_boxes[0].click()
            self.assertTrue(u.use.isChecked())
            self.assertEqual(u.path, [chosen[-1]])
            self.assertEqual(u.places.item(u.chart.spots.index(first), 4).text(), "用户忽略")
            self.assertEqual(u.path_file.read_bytes(), saved)
            u.ignore_boxes[u.chart.spots.index(first)].click()
            self.assertTrue(u.use.isEnabled())
            u.use.click()
            self.assertEqual(u.path, chosen)
            second = next(s for s in u.chart.spots if s.line not in chosen and s.y is not None)
            with self.assertRaisesRegex(ValueError, "已存在"):
                u.library.save("路线 1", [second.line])
            u.library.save("等级 6", [second.line])
            u.load_user_path(select=True)
            u.preview()
            self.assertEqual(u.picker.count(), 2)
            self.assertEqual(u.path, [second.line])
            u.ignore_boxes[u.chart.spots.index(first)].click()
            self.assertTrue(u.use.isEnabled())
            u.switch_record(0)
            self.assertTrue(u.use.isEnabled())
            self.assertEqual(u.path, [chosen[-1]])
            u.switch_record(1)
            self.assertTrue(u.use.isChecked())
            with patch("app.QInputDialog.getText", return_value=("高等级", True)):
                u.rename_path()
            u.filter()
            self.assertEqual(u.picker.currentText(), "高等级")
            self.assertEqual(u.path, [second.line])
            node = model.nearest(second, u.pools[u.world])
            f = self.f
            f.x, f.y, f.z = node.x, node.y, node.z
            f.mount = 2
            u.record_button.click()
            self.assertIsNotNone(u.capture)
            self.assertFalse(u.save_record.isEnabled())
            for i in range(1, 501):
                f.x, f.y, f.z = [
                    a + (b - a) * i / 500
                    for a, b in zip((node.x, node.y, node.z), (second.x, second.y, second.z))
                ]
                f.motion_ms = 100 * i
                u.capture.observe(f)
            u.mark_station()
            self.assertEqual(u.draft, [second.line])
            self.assertTrue(u.save_record.isEnabled())
            u.undo()
            self.assertFalse(u.save_record.isEnabled())
            u.mark_station()
            u.route_name.clear()
            self.assertFalse(u.save_record.isEnabled())
            u.route_name.setText("实地录制")
            self.assertTrue(u.save_record.isEnabled())
            u.save_path()
            self.assertFalse(u.save_record.isEnabled())
            self.assertEqual(u.picker.count(), 3)
            self.assertEqual(u.transfers, [node.id])
            self.assertTrue(u.chart.tracks[second.line].points)
            u.filter()
            self.assertEqual(u.picker.currentText(), "实地录制")
            u.chart.resize(600, 600)
            u.chart.grab()
            center, index = u.chart.numbers[0]
            anchor = {i: p for p, i in u.chart.hover}[index]
            u.chart.scale_at(anchor, 0.75)
            u.chart.grab()
            new_anchor = {i: p for p, i in u.chart.hover}[index]
            self.assertLess(
                ((center - anchor) - (u.chart.numbers[0][0] - new_anchor)).manhattanLength(), 1e-6
            )
            u.close()
            q.processEvents()

    def test_rarity(self):
        s = self.spots[0].sites[0]
        for code, label in enumerate(["普通", "异色", "闪光", "闪光异色", "星彩", "闪光星彩"]):
            data = f"1\nP\t100\t0\t0\t0\t1\t1\tplay\nG\t{s.object_id}\t{s.group_id}\t{'1' * s.capacity}\tL\nRARITY\t{s.object_id}\t{s.group_id}\t{str(code) * s.capacity}\nGROUPS\t100\t1\nEND\t100"
            self.assertEqual(model.rarity_text(s, model.parse(data), s.pet), label)

    def test_custom_party(self):
        q = QApplication.instance() or QApplication([])
        f = state((104001, 107001, 108001))
        plan = rotation.Plan(
            (rotation.Step(104001, "q"),),
            (rotation.Step(107001, "e"),),
            rotation.End("cooldown", 108001),
        )
        self.assertFalse(rotation.blocker(f, plan))
        self.assertTrue(rotation.blocker(state(), plan))
        with TemporaryDirectory() as folder:
            path = Path(folder) / "rotation.json"
            rotation.save(plan, path)
            e = Editor(None, None, path)
            self.assertEqual(e.plan(), plan)
            self.assertFalse(hasattr(e, "add_role"))
            self.assertFalse(e.apply_button.isEnabled())
            self.assertEqual(e.plan(), plan)
            e.close()
            q.processEvents()

    def test_disappears_just_before_dismount(self):
        d = Mock(spot=self.spots[0], pet=500001)
        self.f.mount = 2
        d.wait.return_value = self.f
        m = tracker.Travel(d, Mock(), transit=True)
        self.assertEqual(m.dismount().mount, 2)
        d.key.assert_not_called()

    def test_map_party_slots(self):
        q = QApplication.instance() or QApplication([])
        f = state((104001, 107001, 108001))
        with TemporaryDirectory() as folder:
            e = Editor(None, f, Path(folder) / "test.json")
            with patch("editor.QMessageBox.question", return_value=app.QMessageBox.Yes):
                e.apply_party()
            self.assertEqual(rotation.required(e.plan()), [104001, 107001, 108001])
            self.assertFalse(rotation.blocker(f, e.plan()))
            e.close()
            q.processEvents()

    def test_task_map_click_uses_catalogue_identity_and_manual_ignore(self):
        from PySide6.QtCore import Qt, QTimer
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QMessageBox
        from scaled_window import ScaledWindow
        import route_book as book
        import tasks

        q = QApplication.instance() or QApplication([])
        with (
            TemporaryDirectory() as tmp,
            patch.object(sweep, "drawing", side_effect=lambda w, p, v: Path(tmp) / f"{w}-{p}-{v}.json"),
            patch.object(app, "read", return_value=self.f),
            patch.object(app, "game_pid", return_value=1),
        ):
            u = app.App()
            window = ScaledWindow(u)
            window.setAttribute(Qt.WA_DontShowOnScreen)
            window.resize(1221, 731)
            window.show()
            u.timer.stop()
            u.switch_page(2)
            t, view = u.tasks, u.overview
            t.new_button.click()
            chart = view.chart

            def click_point(pos, action):
                observed = []

                def answer():
                    box = q.activeModalWidget()
                    if isinstance(box, QMessageBox):
                        buttons = {b.text(): b for b in box.buttons()}
                        observed.append((box.parentWidget() is window, box.graphicsProxyWidget(),
                                         bool(box.text() and box.informativeText()), set(buttons)))
                        if action in buttons:
                            buttons[action].click()
                        else:
                            box.reject()

                with patch.object(QMessageBox, "exec", side_effect=AssertionError("point opened a dialog")):
                    QTest.mouseClick(chart, Qt.LeftButton, pos=pos)
                self.assertFalse(view.ignore_button.isHidden())
                QTimer.singleShot(30, answer)
                QTest.mouseClick(view.ignore_button, Qt.LeftButton)
                self.assertEqual(observed, [(True, None, True, {"确认忽略", "取消"})])
                u.timer.stop()

            original = u.world, u.mode, u.pet
            for mode in (book.NAME, book.FAMILY):
                pet = next(p for p, e in u.book[101, mode].items() if len(e.legs) > 1)
                t.items = [[101, mode, pet, None]]
                t.mixed.setChecked(mode == book.FAMILY)
                view.choose(101)
                chart.grab()
                stop = chart.labels[chart.spots[0].line]
                point = stop.point
                chart.center_position(point.x, point.z, 16)
                chart.grab()
                pos = next(p for p, i in chart.hover if i == 0).toPoint()
                t.sidebar.setCurrentWidget(t.left)
                chart.picked.emit(0)
                self.assertTrue(view.ignore_button.isHidden())
                t.edit_task()
                view.delay.stop()
                chart.grab()
                click_point(pos, "取消")
                self.assertIn(point.line, tasks.resolve_task(u, t.items[0])["sweep"])
                chart.grab()
                click_point(pos, "确认忽略")
                self.assertNotIn(point.line, tasks.resolve_task(u, t.items[0])["sweep"])
                self.assertNotIn(point.line, [s.point.line for s in chart.labels.values()])
                self.assertEqual((u.world, u.mode, u.pet), original)
                path = book.ignore_file(101, mode, pet)
                self.assertTrue(sweep.member_ids(point, stop.data) <= book.read_ignored(
                    path.with_name("manual-" + path.name)))
                if mode == book.FAMILY:
                    for plan in tasks.capture_routes(u, 101, t.items):
                        if point.line in plan["sweep"]:
                            self.assertIn(point.line, plan["ignored_stops"])
                u.update_ignored((101, mode, pet), [point], False)
                self.assertIn(point.line, tasks.resolve_task(u, t.items[0])["sweep"])
            t.load(-1)
            window.close()
            q.processEvents()

    def test_ignore_replans_persists_and_restores(self):
        q = QApplication.instance() or QApplication([])
        with (
            TemporaryDirectory() as tmp,
            patch.object(
                sweep, "drawing", side_effect=lambda w, p, v: Path(tmp) / f"{w}-{p}-{v}.json"
            ),
            patch.object(app, "read", return_value=self.f),
            patch.object(app, "game_pid", return_value=1),
            patch.object(app, "start") as run,
        ):
            u = app.App()
            u.search.setText("迅狼")
            original = u.path.copy()
            first = u.chart.spots[0]
            before = u.transfers.copy()
            u.ignore_boxes[0].click()
            self.assertNotIn(first.line, u.path)
            self.assertNotIn(first.line, u.chart.transfers)
            self.assertEqual(len(original) - 1, len(u.path))
            self.assertEqual(len(u.path), len(u.transfers))
            u.close()
            u = app.App()
            u.search.setText("迅狼")
            row = u.chart.spots.index(first)
            self.assertTrue(u.ignore_boxes[row].isChecked())
            self.assertNotIn(first.line, u.path)
            u.ignore_boxes[row].click()
            self.assertEqual(original, u.path)
            self.assertEqual(before, u.transfers)
            for line in original:
                row = next(i for i, s in enumerate(u.chart.spots) if s.line == line)
                u.ignore_boxes[row].click()
            self.assertFalse(u.path)
            self.assertFalse(u.chart.transfers)
            u.sweep_button.click()
            run.assert_not_called()
            u.close()
            q.processEvents()

    def test_ignore_form_and_family(self):
        q = QApplication.instance() or QApplication([])
        with (
            TemporaryDirectory() as tmp,
            patch.object(
                sweep, "drawing", side_effect=lambda w, p, v: Path(tmp) / f"{w}-{p}-{v}.json"
            ),
            patch.object(app, "read", return_value=self.f),
            patch.object(app, "game_pid", return_value=1),
        ):
            u = app.App()
            u.search.setText("火灵仔")
            u.ignore_boxes[0].click()
            self.assertFalse(u.path)
            u.by_family.click()
            self.assertTrue(u.path)
            self.assertFalse(u.ignored)
            grouped = next(i for i, s in enumerate(u.chart.spots) if s.object_id == 4500143)
            line = u.chart.spots[grouped].line
            u.ignore_boxes[grouped].click()
            self.assertNotIn(line, u.path)
            u.by_name.click()
            self.assertFalse(u.path)
            u.ignore_boxes[0].click()
            self.assertTrue(u.path)
            u.by_family.click()
            self.assertNotIn(line, u.path)
            u.by_name.click()
            u.search.setText("火灵偶")
            self.assertFalse(u.ignored)
            self.assertTrue(u.path)
            u.close()
            q.processEvents()

    def test_incompatible_drawing(self):
        a, b, c = self.spots[:3]
        path = [a.line, [1, 2], b.line]
        self.assertEqual(len(sweep.validate_drawing(path, self.spots, {c.line})), 3)
        with self.assertRaisesRegex(ValueError, "忽略"):
            sweep.validate_drawing(path, self.spots, {b.line})
