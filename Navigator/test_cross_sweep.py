"""Offline tests for cross-world sweep dispatch, transfer checks and boss policy."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication

import app
import boss_settings
import model
import rotation
import route_book as book
import sweep
import tasks
import tracker
from test_combat import state


class CrossSweepTests(TestCase):
    @classmethod
    def setUpClass(cls):
        # Real rows with a BOSS, a pack and a single spawn of the same species.
        cls.catalog = {
            key: s
            for key, s in model.spawn_groups().items()
            if (s.world == 100 and s.object_id in (4500026, 4500011, 201079, 200507, 4500091))
            or (s.world == 101 and s.object_id in (6100086, 200293))
        }
        cls.goal = next(s for s in cls.catalog.values() if s.object_id == 6100086)
        cls.pin = model.waypoints()[101][1010001]

    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.setting = self.tmp / "avoid-boss.json"
        self.enterContext(patch.object(app, "BOSS_SETTING", self.setting))
        self.enterContext(patch.object(app, "STATE", self.tmp / "nav.txt"))
        self.enterContext(patch.object(book, "CACHE", self.tmp / "plans"))
        self.enterContext(
            patch.object(
                sweep, "drawing", side_effect=lambda w, p, m: self.tmp / f"{w}-{p}-{m}.json"
            )
        )
        self.enterContext(patch.object(rotation, "load", return_value=rotation.DEFAULT))
        self.enterContext(patch.object(tracker.catch_rules, "load", return_value=[]))
        self.enterContext(patch.object(tracker, "log"))
        self.enterContext(patch.object(tracker.time, "sleep"))
        self.origin = replace(
            state(), scene=0, in_battle=False, locked=0, groups={201079: (9005, "1", "L")}
        )
        self.arrival = replace(
            self.origin,
            world=101,
            x=self.pin.x,
            z=self.pin.z,
            forward=(0, 0, 1),
            groups={self.goal.object_id: (self.goal.group_id, "0" * self.goal.capacity, "C")},
            nodes=model.waypoints()[101],
        )

    def window(self):
        qt = QApplication.instance() or QApplication([])
        self.enterContext(patch.object(app, "game_pid", return_value=1))
        self.enterContext(patch.object(app, "read", return_value=self.origin))
        self.enterContext(patch.object(app, "spawn_groups", return_value=self.catalog))
        self.start = self.enterContext(patch.object(app, "start"))
        ui = app.App()
        ui.timer.stop()

        def dispose():
            ui.worker = None
            ui.close()
            ui.deleteLater()
            qt.sendPostedEvents(None, QEvent.DeferredDelete)
            qt.processEvents()

        self.addCleanup(dispose)
        return ui

    def test_boss_type_and_independent_controls(self):
        u = self.window()
        u.search.setText("菜鸡")
        original = u.path.copy()
        self.assertEqual(len(original), 3)
        for i, s in enumerate(u.chart.spots):
            kind = {4500026: "群居", 4500011: "单点", 201079: "BOSS"}[s.object_id]
            self.assertEqual(u.places.item(i, 0).text(), kind + str(original.index(s.line) + 1))
        boss = next(s for s in u.chart.spots if s.object_id == 201079)
        self.assertEqual(u.avoid_check.text(), "绕开其他 BOSS")
        self.assertFalse(u.include_boss.isHidden())
        for button, include, avoid in (
            (u.avoid_check, True, True),
            (u.include_boss, False, True),
            (u.avoid_check, False, False),
            (u.include_boss, True, False),
        ):
            button.click()
            self.assertEqual(u.avoid_check.isChecked(), avoid)
            self.assertEqual(u.include_boss.isChecked(), include)
            self.assertEqual(boss.line in u.path, include)
            self.assertEqual(boss.line in u.chart.ignored, not include)
            self.assertEqual(u.chart.avoid_boss, avoid)
            self.assertEqual(u.chart.include_boss, include)
            self.assertFalse(u.avoid_error)
            self.assertFalse(u.ignored)
            row = u.chart.spots.index(boss)
            self.assertEqual(u.places.item(row, 4).text(), "默认路径" if include else "不扫荡")
            self.assertEqual(len(u.path), 3 if include else 2)
        self.assertEqual(u.path, original)
        u.avoid_check.click()
        u.search.setText("铁鬃霸主")
        self.assertEqual(len(u.path), 1)
        self.assertTrue(u.include_boss.isChecked())
        u.include_boss.click()
        self.assertFalse(u.path)
        u.sweep_button.click()
        self.start.assert_not_called()
        self.assertIn("BOSS", u.message.text())

    def test_policy_changes_are_global_for_avoid_and_local_for_include(self):
        u = self.window()
        u.search.setText("菜鸡")
        u.include_boss.click()
        self.assertFalse(u.include_boss.isChecked())
        self.assertEqual(len(u.path), 2)
        u.by_family.click()
        self.assertTrue(u.include_boss.isChecked())
        self.assertEqual(len(u.path), 3)
        u.avoid_check.click()
        self.assertTrue(u.include_boss.isChecked())
        self.assertTrue(u.avoid_check.isChecked())
        u.by_name.click()
        self.assertFalse(u.include_boss.isChecked())
        self.assertTrue(u.avoid_check.isChecked())
        u.search.setText("铁鬃霸主")
        self.assertTrue(u.include_boss.isChecked())
        self.assertEqual(len(u.path), 1)
        u.choose_world(101)
        self.assertTrue(u.avoid_check.isChecked())
        u.search.setText(self.goal.name)
        self.assertEqual(u.pet, self.goal.pet)
        self.assertTrue(u.include_boss.isHidden())
        self.assertFalse(u.include_boss.isEnabled())
        u.search.setText("不存在的奇波")
        self.assertTrue(u.include_boss.isHidden())
        self.assertFalse(u.include_boss.isEnabled())
        self.assertTrue(u.avoid_check.isEnabled())
        u.avoid_check.click()
        self.assertFalse(u.avoid_check.isChecked())
        u2 = self.window()
        u2.search.setText("菜鸡")
        self.assertFalse(u2.include_boss.isChecked())
        self.assertFalse(u2.avoid_check.isChecked())
        u2.by_family.click()
        self.assertTrue(u2.include_boss.isChecked())
        u2.avoid_check.click()
        before = u2.entries[u2.pet].policy
        other = u2.book[100, book.NAME][500024]
        u2.toggle_ignore(next(s for s in u2.chart.spots if s.object_id == 4500011), True)
        self.assertEqual(u2.entries[u2.pet].policy, before)
        self.assertIs(u2.book[100, book.NAME][500024], other)
        self.assertIn(201079, [u2.catalog[line].object_id for line in u2.path])

    def test_boss_control_follows_family_of_selected_form_on_current_map(self):
        u = self.window()
        u.search.setText("猪古力")
        self.assertEqual(u.pet, 500057)
        self.assertFalse(u.include_boss.isHidden())
        u.by_family.click()
        self.assertFalse(u.include_boss.isHidden())
        u.choose_world(101)
        u.search.setText(self.goal.name)
        self.assertTrue(u.include_boss.isHidden())
        self.assertTrue(u.avoid_check.isEnabled())
        u.search.setText("雷冠牦")
        self.assertFalse(u.include_boss.isHidden())
        self.assertTrue(u.include_boss.isEnabled())

    def test_setting_write_failure_restores_checkboxes_and_entries(self):
        u = self.window()
        u.search.setText("菜鸡")
        prior = u.book.copy()
        with patch.object(u.boss_settings, "set", side_effect=OSError("full")):
            u.include_boss.click()
        self.assertTrue(u.include_boss.isChecked())
        self.assertEqual(len(u.path), 3)
        with patch.object(u.boss_settings, "set_avoidance", side_effect=OSError("full")):
            u.avoid_check.click()
        self.assertFalse(u.avoid_check.isChecked())
        self.assertTrue(u.include_boss.isChecked())
        self.assertFalse(u.chart.avoid_boss)
        self.assertEqual(u.book, prior)
        self.assertIs(u.entries, u.book[u.world, u.mode])

    def test_both_switches_passed_to_worker_and_user_path_checked(self):
        u = self.window()
        u.search.setText("菜鸡")
        boss = next(s for s in u.chart.spots if s.object_id == 201079)
        u.library.save("已有记录", [boss.line])
        u.load_user_path(select=True)
        self.assertTrue(u.use.isChecked())
        u.avoid_check.click()
        u.include_boss.click()
        self.assertIn("扫荡 BOSS", u.sweep_blocker(u.path))
        u.sweep_button.click()
        self.start.assert_not_called()
        u.include_boss.click()
        self.assertFalse(u.sweep_blocker(u.path))
        u.sweep_button.click()
        self.start.assert_called_once()
        self.assertTrue(self.start.call_args.kwargs["include_boss"])
        self.assertTrue(self.start.call_args.kwargs["avoid_boss"])
        self.assertEqual(self.start.call_args.kwargs["sweep"], [boss.line])

    def test_one_click_remote_world_no_target_snapshot(self):
        self.setting.write_text("true", encoding="utf8")
        u = self.window()
        u.choose_world(101)
        u.search.setText(self.goal.name)
        self.assertNotIn(101, u.kibo.by_world)
        u.frame.in_battle = True
        u.sweep_button.click()
        self.start.assert_called_once()
        kw = self.start.call_args.kwargs
        self.assertTrue(kw["avoid_boss"])
        self.assertEqual(kw["sweep"], [self.goal.line])
        self.assertIn(kw["origin"], model.transfer_nodes(101))
        self.assertFalse(u.avoid_check.isEnabled())

    def test_task_round_trip_dispatches_each_target_world(self):
        # Legacy name tasks migrate to the corresponding family before dispatch.
        settings = boss_settings.Settings(self.setting)
        settings.set(100, book.FAMILY, tasks.family_of(500024), boss_settings.Policy(False, False))
        settings.set(101, book.FAMILY, tasks.family_of(self.goal.pet), boss_settings.Policy(True, False))
        u = self.window()
        u.avoid_check.click()
        t = tasks.Tasks(u, self.tmp / "tasks.json")
        self.enterContext(patch("tasks.LOG", self.tmp / "tracking.log"))
        self.enterContext(patch("launch.LOG", self.tmp / "tracking.log"))
        t.name.setText("往返")
        t.items = [[101, book.NAME, self.goal.pet, None], [100, book.NAME, 500024, None]]
        with (
            patch.object(tasks, "start", side_effect=lambda *a, **kw: Mock()) as start,
            patch.object(tasks, "finished", return_value=True),
            patch.object(tasks.win32process, "GetExitCodeProcess", return_value=0),
            patch.object(tasks.win32api, "GetAsyncKeyState", return_value=0),
        ):
            t.run()
            self.assertEqual(u.world, 101)
            u.frame = self.arrival
            t.tick()
            self.assertEqual(u.world, 100)
            t.tick()
            self.assertEqual(t.phase, "finishing")
            start.assert_called_with(None, pause_only=True, scheduled=True, task_started=t.task_started)
            t.tick()
            self.assertFalse(t.active)
            self.assertEqual(start.call_count, 3)
            for call, w in zip(start.call_args_list, (101, 100)):
                self.assertIn(call.kwargs["origin"], model.transfer_nodes(w))
                self.assertTrue(call.kwargs["avoid_boss"])
                self.assertEqual(call.kwargs["include_boss"], w == 101)
                for key in call.kwargs["sweep"]:
                    self.assertEqual(self.catalog[key].world, w)
                    self.assertNotEqual(self.catalog[key].object_id, 201079)

    def test_only_verified_remote_scene_and_pin(self):
        pin = replace(self.pin, screen=(800, 450))
        page = replace(self.origin, mode="map", scene=101, nodes={pin.id: pin})
        self.assertEqual(tracker.candidates(page, self.goal, pin.id), pin)
        for frame, bad in (
            (page, None),
            (page, 1000001),
            (page, 1000100),
            (page, 1010999),
            (replace(page, mode="play"), pin.id),
            (replace(page, scene=100), pin.id),
            (replace(page, nodes={}), pin.id),
        ):
            with self.subTest(scene=frame.scene, pin=bad), self.assertRaises(RuntimeError):
                tracker.candidates(frame, self.goal, bad)

    def test_cross_world_arrival_needs_three_confirmed_samples(self):
        d = object.__new__(tracker.Driver)
        d.guard = Mock()
        good = self.arrival
        frames = [
            replace(good, world=100),
            replace(good, mode="map"),
            replace(good, mode="busy"),
            replace(good, groups_ready=False),
            replace(good, mount=-1),
            replace(good, team=()),
            good,
            good,
            replace(good, groups={}),
            good,
            good,
            good,
        ]
        frames = [replace(f, seq=i) for i, f in enumerate(frames, 1)]
        with patch.object(tracker, "read", side_effect=frames) as read:
            d.wait_for_arrival(self.goal, self.origin, self.pin, 0)
            self.assertEqual(read.call_count, len(frames))

    def test_boss_panning_uses_marker_and_arrival_uses_landing_pad(self):
        d = object.__new__(tracker.Driver)
        d.guard = Mock()
        for key, boss in model.BOSSES.items():
            with self.subTest(pin=key):
                goal = next(s for s in self.catalog.values() if s.world == boss.world)
                first, target = (
                    (self.origin, self.arrival)
                    if boss.world == 101
                    else (self.arrival, self.origin)
                )
                page = replace(first, mode="map", scene=boss.world, nodes={})
                with patch.object(tracker, "estimate", return_value=(2200, 600)):
                    marker = tracker.candidates(page, goal, key)
                self.assertIsNone(marker.screen)
                self.assertEqual((marker.x, marker.y, marker.z), (boss.x, boss.y, boss.z))
                x, y, z = model.BOSS_LANDINGS[key]
                pad = replace(target, x=x, y=y, z=z)
                center = replace(target, x=boss.x, y=boss.y, z=boss.z)
                frames = [replace(f, seq=i) for i, f in enumerate([center] * 3 + [pad] * 3, 1)]
                with patch.object(tracker, "read", side_effect=frames) as read:
                    d.wait_for_arrival(goal, first, marker, 0)
                    self.assertEqual(read.call_count, len(frames))

    def test_sweep_waits_for_target_world_before_flying(self):
        self.origin = replace(self.origin, in_battle=True, locked=96250)
        d = object.__new__(tracker.Driver)
        d.spot = self.goal
        d.guard = d.pause = d.focus_game = Mock()
        d.transfer = Mock()
        d.prepare_opener = lambda plan, current, **kwargs: current
        good = replace(self.arrival, groups={
            self.goal.object_id: (self.goal.group_id, "1" * self.goal.capacity, "L")
        })
        frames = [
            self.origin,
            replace(good, groups_ready=False),
            replace(good, forward=None),
            replace(good, groups={}),
            good,
            self.arrival,
            # The spread-out group needs a local enemy scan after landing.
            replace(self.arrival, scanned=True),
        ]
        with (
            patch.object(tracker, "read", side_effect=frames) as read,
            patch.object(tracker, "Travel") as travel,
            patch.object(tracker, "fight_site") as fight,
        ):
            travel.return_value.run.side_effect = lambda: self.assertEqual(read.call_count, 5)
            ids = [self.goal.line]
            d.run_sweep(ids, self.goal.pet, ids, self.pin.id, [self.pin.id])
            d.transfer.assert_called_once_with(self.goal, self.origin, self.pin.id)
            travel.return_value.run.assert_called_once()
            self.assertEqual(read.call_count, len(frames))
            fight.assert_not_called()
