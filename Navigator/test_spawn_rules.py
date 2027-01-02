from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication

import app
import model
import rotation
import route_book as book
import tracker
from kibo_cache import KiboCache
from test_combat import state


class SpawnTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        for mod in (model, book, tracker):
            self.enterContext(patch.object(mod, "DATA", root))
        self.enterContext(patch.object(tracker, "log"))
        self.catalog = model.spawn_groups()
        self.owl = next(s for s in self.catalog.values() if s.world == 101 and s.object_id == 6100201)
        self.fixed = next(s for s in self.catalog.values() if s.world == 101 and s.object_id == 6500636)
        self.f = replace(state(), world=101, scene=101, mode="play", top_page="pageMainCity",
                         mount=6, in_battle=False, locked=0, scanned=True, foes={}, monsters={},
                         x=self.fixed.x, y=self.fixed.y+6, z=self.fixed.z,
                         groups={s.object_id: (s.group_id, "1"*s.capacity, "C")
                                 for s in (self.owl, self.fixed)})

    def test_lua_period_overrides_cached_group_not_live_pack(self):
        raw = ("21\nP\t101\t0\t0\t0\t1920\t1080\tplay\nPERIOD\t1\nSPAWN\t6100201\t5200\t2\n"
               "G\t6100201\t5200\t11\tC\nGROUPS\t101\t1\nEND\t101")
        day = model.parse(raw)
        self.assertEqual(day.spawn_periods, {(6100201, 5200): 2})
        self.assertEqual(model.alive(self.owl, day), 0)
        self.assertEqual(model.refresh_text(self.owl, day), "未刷新")
        self.assertEqual(model.alive(self.owl, replace(day, period=2)), 2)
        self.assertEqual(model.alive(self.owl, model.parse(raw.replace("11\tC", "11\tL"))), 2)
        conflict = model.parse(raw.replace("PERIOD\t1", "PERIOD\t1\nSELECTED_PERIOD\t2"))
        self.assertEqual(conflict.period, 0)
        self.assertFalse(model.outside_window(self.owl, conflict))
        self.assertFalse(model.outside_window(self.fixed, day))
        plan = dict(sweep=[self.owl.line], family=True, include_boss=True, avoid_boss=True)
        self.assertFalse(list(tracker.special_stations(101, [plan], self.catalog, day, set(), {6100201: None})))

    def test_stale_local_history_and_inactive_do_not_outvote_live_data(self):
        cache = KiboCache(self.catalog)
        cache.observe(replace(self.f, groups={6100201: (5200, "11", "L"),
                                            **{self.fixed.object_id: self.f.groups[self.fixed.object_id]}}, period=2))
        self.assertEqual(cache.refresh_label(self.owl, None), "已刷满")
        self.assertEqual(cache.refresh_label(self.fixed, None), "已刷满")
        cache.observe(replace(self.f, seq=33, period=1, groups={6500171:(6005, "1", "C")},
                              inactive_groups={self.fixed.object_id}))
        self.assertEqual(cache.refresh_label(self.owl, None), "未刷新")
        self.assertEqual(cache.refresh_label(self.fixed, None), "未刷新")
        self.assertNotIn(self.fixed.object_id, cache.current.groups)

    def test_current_client_flags_use_the_same_counts_as_loaded_groups(self):
        cache = KiboCache(self.catalog)
        single = next(s for s in self.catalog.values() if s.world == 101 and s.object_id == 4500035)
        for source in ("C", "L"):
            for bits, label in (("11", "已刷满"), ("10", "未刷满"), ("00", "未刷新")):
                groups = {single.object_id: (single.group_id, "1", source),
                          self.fixed.object_id: (self.fixed.group_id, bits, source)}
                cache.observe(replace(self.f, groups=groups))
                self.assertEqual(cache.refresh_label(single, None), "已刷新")
                self.assertEqual(cache.refresh_label(self.fixed, None), label)
        cache.observe(replace(self.f, groups=groups, completed_groups={single.object_id}, foes={}))
        self.assertEqual(cache.refresh_label(single, None), "未刷新")
        cache.observe(replace(self.f, period=0))
        self.assertEqual(cache.refresh_label(self.owl, None), "待确认")
        cache.observe(replace(self.f, period=1))
        self.assertEqual(cache.refresh_label(self.owl, None), "未刷新")
        cache.observe(replace(self.f, period=2))
        self.assertEqual(cache.refresh_label(self.owl, None), "已刷满")
        cache.observe(None)
        self.assertEqual(cache.refresh_label(self.fixed, None), "待同步")

    def driver(self):
        d = Mock(mixed=None, sweep_progress=None)
        def wait(predicate=lambda _: True, *args, **kwargs):
            for _ in range(10):
                self.f = replace(self.f, seq=self.f.seq+12)
                if predicate(self.f):
                    return self.f
            raise AssertionError("Unexpected wait")
        d.wait.side_effect = wait
        d.prepare_opener.return_value = d.transfer.return_value = self.f
        return d

    def sweep(self, d, spot):
        with (patch("tracker.Travel"), patch("tracker.rotation.load", return_value=rotation.DEFAULT),
              patch("tracker.catch_rules.load", return_value=[]), patch("tracker.home_idle.checkpoint")):
            return tracker.Driver.run_sweep(d, [spot.line], spot.chain[-1], [spot.line],
                                            1010007, [1010007], family=True, scheduled=True, system=True)

    def test_timed_skip_no_transfer_or_persistent_exclusion(self):
        self.f = replace(self.f, period=1, x=self.owl.x, y=self.owl.y+6, z=self.owl.z)
        d = self.driver()
        self.assertEqual(self.sweep(d, self.owl), tracker.EMPTY_SWEEP)
        d.transfer.assert_not_called()
        self.f = replace(self.f, period=2)
        d = self.driver()
        self.sweep(d, self.owl)
        d.transfer.assert_called_once()
        self.assertFalse(book.read_ignored(book.invalid_file(101)))

    def test_first_absence_suppresses_next_transfer_until_new_evidence(self):
        s = self.fixed
        d = self.driver()
        self.sweep(d, s)
        d.transfer.assert_called_once()
        self.assertIn(s.line, book.read_ignored(book.absent_file(101)))
        for mode, pet in ((book.FAMILY, s.chain[-1]), (book.NAME, s.pet)):
            self.assertTrue(book.read_ignored(book.ignore_file(101, mode, pet)))
        self.assertFalse(book.restore_invalid(self.f, self.catalog))
        d = self.driver()
        self.assertEqual(self.sweep(d, s), tracker.EMPTY_SWEEP)
        d.transfer.assert_not_called()
        empty = replace(self.f, groups={s.object_id: (s.group_id, "0"*s.capacity, "C")})
        self.assertFalse(book.restore_invalid(empty, self.catalog))
        self.assertEqual(book.restore_invalid(self.f, self.catalog), {s.line})
        self.assertFalse(book.read_ignored(book.absent_file(101)))

    def test_completed_and_unactivated_skip_before_transfer(self):
        obj = self.fixed.object_id
        self.f = replace(self.f, completed_groups={obj}, groups={})
        d = self.driver()
        self.assertEqual(self.sweep(d, self.fixed), tracker.EMPTY_SWEEP)
        d.transfer.assert_not_called()
        self.assertFalse(book.read_ignored(book.invalid_file(101)))
        self.f = replace(self.f, completed_groups=set(), inactive_groups={obj})
        self.assertEqual(self.sweep(d, self.fixed), tracker.EMPTY_SWEEP)
        d.transfer.assert_not_called()
        self.assertIn(self.fixed.line, book.read_ignored(book.invalid_file(101)))

    def test_mixed_arrival_and_live_recovery(self):
        s = self.fixed
        mix = tracker.MixedSweep(dict(stops=[(s.line, None, False, True)], radius=60, round=[1, 1]),
                                 self.enterContext(ExitStack()))
        stop = mix.regular_stop(mix.by_line[s.line], self.f)
        self.assertIsNone(mix.verify_stop(self.driver(), stop, self.f))
        self.assertIn(s.line, book.read_ignored(book.absent_file(101)))
        live = replace(self.f, foes={7: tracker.slot_of(s.sites[0])},
                       monsters={7: model.Monster(7, s.pet, s.x, s.y, s.z)})
        self.assertEqual(book.restore_invalid(live, self.catalog), {s.line})

    def test_ignore_requires_three_distinct_valid_scans_no_prior_fight(self):
        s = self.fixed
        for bad in (dict(in_battle=True), dict(world=100), dict(y=s.y+22), dict(groups_ready=False),
                    dict(top_page="pageMainMenu"), dict(network_wait=True), dict(foes={1: tracker.slot_of(s)})):
            check = tracker.AbsentScans()
            for seq in (10, 10, 12):
                check.observe(s, replace(self.f, seq=seq))
            self.assertEqual(len(check.scans), 2)
            check.observe(s, replace(self.f, seq=13, **bad))
            self.assertFalse(check.scans)
        for i in range(3):
            check.observe(s, replace(self.f, seq=20+i))
        progress = tracker.SweepProgress(101, {s.object_id}, Mock())
        progress.seen.add(tracker.slot_of(s.sites[0]))
        self.assertFalse(check.ignore(s, self.catalog, progress))

    def test_badges_follow_sorted_rows_and_header(self):
        qt = QApplication.instance() or QApplication([])
        self.f = replace(self.f, period=1, seq=66)
        with patch.object(app, "read", return_value=self.f), patch.object(app, "game_pid", return_value=1):
            ui = app.App()
            def check_rows(label):
                self.assertGreater(ui.places.rowCount(), 0)
                for i in range(ui.places.rowCount()):
                    cell = ui.places.item(i, 0)
                    self.assertFalse(cell.icon().isNull())
                    self.assertTrue(cell.toolTip().startswith(label))

            try:
                ui.choose_world(101)
                ui.search.setText("焰翎龙")
                self.assertFalse(ui.spawn_badge.isHidden())
                self.assertIn("全天", ui.spawn_badge.toolTip())
                check_rows("全天")
                all_day = ui.spawn_badge.pixmap().toImage()
                ui.search.setText("小暮鸮")
                self.assertFalse(ui.spawn_badge.isHidden())
                self.assertIn("各点位刷新时段不同", ui.spawn_badge.toolTip())
                self.assertNotEqual(ui.spawn_badge.pixmap().toImage(), all_day)
                mixed = ui.spawn_badge.pixmap().toImage()
                for _ in range(2):
                    ui.sort_places(0)
                    for i, s in enumerate(ui.chart.spots):
                        cell = ui.places.item(i, 0)
                        self.assertFalse(cell.icon().isNull())
                        if s.object_id == self.fixed.object_id:
                            self.assertTrue(cell.toolTip().startswith("全天"))
                        else:
                            self.assertTrue(cell.toolTip().startswith("仅夜间"))
                            self.assertEqual(ui.places.item(i, 2).text(), "未刷新")
                # Different schedules at distinct pads must not be merged into all day.
                periods = {(s.object_id, s.group_id): 1 if s.object_id == self.fixed.object_id else 2
                           for s in ui.spawn_spots}
                ui.update_spawn_badge(replace(self.f, spawn_periods=periods))
                self.assertEqual(ui.spawn_badge.pixmap().toImage(), mixed)
                self.assertIn("仅日间 1 处 · 仅夜间 2 处", ui.spawn_badge.toolTip())
                ui.search.setText("幽幽稻草人")
                self.assertFalse(ui.spawn_badge.isHidden())
                self.assertIn("仅夜间", ui.spawn_badge.toolTip())
                self.assertEqual(ui.spawn_badge.pixmap().toImage(), app.spawn_icon(2).toImage())
                self.assertNotEqual(ui.spawn_badge.pixmap().toImage(), mixed)
                check_rows("仅夜间")
                daytime = {(s.object_id, s.group_id): 1 for s in ui.spawn_spots}
                ui.update_spawn_badge(replace(self.f, spawn_periods=daytime))
                self.assertFalse(ui.spawn_badge.isHidden())
                self.assertIn("仅日间", ui.spawn_badge.toolTip())
                self.assertEqual(ui.spawn_badge.pixmap().toImage(), app.spawn_icon(1).toImage())
                check_rows("仅日间")
                ui.spawn_spots = [replace(s, object_id=0) for s in ui.spawn_spots]
                ui.update_spawn_badge(None)
                check_rows("刷新时段未知")
            finally:
                ui.close()
                qt.processEvents()
