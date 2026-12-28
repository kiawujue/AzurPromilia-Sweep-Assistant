"""Offline regression fixtures. No game, input or live Lua session required."""
from dataclasses import replace
from itertools import pairwise
from unittest import TestCase
from unittest.mock import Mock, patch

import boss_avoid
import catch_rules
import catching
import model
import rotation
import tracker
import travel
import water
from following import XYZ
from test_boss_capture import BOSS, SPOT as BOSS_SITE
from test_catching import FIRST, SHINY, PAIR, SPOT, scan
from test_combat import Sim, state


class SweepSafety(TestCase):
    def setUp(self):
        self.enterContext(patch.object(tracker, "log"))
        self.f = replace(state(), x=0, y=0, z=0, mount=6, locked=0, in_battle=True,
                         groups={FIRST.obj: (FIRST.group, "11", "L")},
                         rarities={FIRST.obj: "02"}, scanned=True)
        self.rule = catch_rules.Rule((FIRST.key, SHINY.key), enabled=True)
        self.d = Mock(spot=PAIR)
        self.c = catching.Catcher(self.d, catch_rules.active([self.rule]), Mock(), monitor=True)
        self.c.inputs = Mock()
        self.pools = water.Pools(100, Mock())

    def test_read_boolean_only(self):
        for entry, expected in [("", None), ("SWIM\t?", None), ("SWIM\t1", True), ("SWIM\t0", False)]:
            f = model.parse("1\nP\t100\t0\t0\t0\t1920\t1080\tplay\nGROUND\t0\n"
                            + entry + "\nEND\t100")
            self.assertIs(f.swimming, expected)

    def test_pools_are_local_bounded_and_avoid_low_crossings(self):
        wet = replace(self.f, mount=0, swimming=True)
        for f in [replace(wet, world=101), replace(wet, swimming=None, grounded=False),
                  replace(wet, mode="map"), replace(wet, mount=6)]:
            self.pools.check(f)
        self.assertFalse(self.pools.zones)
        for x in [0, 21, 1]:
            with self.assertRaises(water.EnteredWater):
                self.pools.check(replace(wet, x=x))
            self.pools.check(wet)
            self.pools.recovering = False
        self.assertEqual(len(self.pools.zones), 2)
        self.assertGreater(self.pools.zones[0].radius, self.pools.zones[1].radius)
        self.assertFalse(water.Pools(100, Mock()).zones)
        a, b = XYZ(-20, 0, 0), XYZ(42, 0, 0)
        path = self.pools.path([a, b], ())
        self.assertEqual(path[-1], b)
        self.assertFalse(any(boss_avoid.crosses(i, j, zone)
                             for i, j in pairwise(path) for zone in self.pools.zones))
        self.assertIsNone(self.pools.path([XYZ(-20, 10, 0), XYZ(42, 10, 0)], ()))
        near = self.pools.path([a, XYZ(0, 0, 0)], ())
        self.assertFalse(boss_avoid.contains(near[-1], self.pools.zones[0]))

    def test_all_slots_including_filtered_and_unknown(self):
        s = scan(FIRST, SHINY)
        self.assertTrue(self.c.all_targets(self.f, s))
        self.assertFalse(self.c.all_targets(replace(self.f, mount=0), s))
        for mask in ("00", "?1", "1"):
            self.assertFalse(self.c.all_targets(replace(self.f, groups={FIRST.obj: (FIRST.group, mask, "L")}), s))
        self.c.options.pop(SHINY.key)
        self.assertFalse(self.c.all_targets(self.f, s))
        self.c.encounter = PAIR.sites[0]
        self.assertFalse(self.c.all_targets(self.f, s))
        self.assertTrue(self.c.all_targets(replace(self.f, groups={FIRST.obj: (FIRST.group, "10", "L")}), scan(FIRST)))

    def test_boss_stays_on_damage_path(self):
        boss = replace(BOSS, catch_limit=1500, bar_count=1, bar_index=0, bar_hp=4000, bar_max=10000, rage=0)
        self.c.encounter = BOSS_SITE
        self.c.options[boss.key] = self.rule
        frame = replace(self.f, groups={boss.obj: (boss.group, "1", "L")})
        self.assertFalse(self.c.all_targets(frame, scan(boss)))
        self.assertTrue(boss.needs_damage(100))
        self.assertFalse(replace(boss, total_hp=1500, bar_hp=1500).needs_damage(100))

    def test_only_tap_forward_once_after_mounted_arrival(self):
        mover = travel.Travel(self.d, Mock(), transit=True)
        events = []
        self.d.pause.side_effect = lambda seconds: events.append("pause")
        self.d.key.side_effect = lambda code: events.append(code)
        with patch.object(travel.background, "enabled", False), patch.object(
            travel.win32api, "keybd_event", side_effect=lambda key, scan, flags, extra:
                events.append("up" if flags else "down")
        ):
            mover.keys({ord("W")})
            mover.keys()
            self.assertEqual(events, ["down", "up"])
            mover.report(self.f)
            mover.report(self.f)
            self.assertEqual(events, ["down", "up", "pause", ord("W")])
            mover.keys({ord("W")})
            mover.report(replace(self.f, mount=0))
            self.d.pause.assert_called_once_with(0.1)
            self.d.key.assert_called_once_with(ord("W"))

    def test_mounted_capture_waits_for_coast_and_correction(self):
        near = replace(self.f, x=2.2, z=PAIR.z, in_battle=False)
        far = replace(near, x=9.9)
        mover = travel.Travel(self.d, Mock(), transit=True)
        mover.next = Mock(side_effect=[far, far, near])
        mover.approach = Mock(return_value=near)
        catcher = Mock(can_ride=True)
        catcher.pending.side_effect = lambda: mover.approach.called
        with patch.object(travel.time, "monotonic", side_effect=[0, .1, .35, .4, .65]):
            landed, _, captured = tracker.prepare_station_capture(
                mover, near, PAIR, catcher, rotation.DEFAULT, False)
        self.assertTrue(captured)
        self.assertIs(landed, near)
        mover.approach.assert_called_once_with(far, PAIR, keep_mount=True)
        catcher.run.assert_called_once_with(rotation.DEFAULT, mounted=True)

    def test_mounted_switch_keeps_capture_open_in_range(self):
        self.c.riding = True
        self.c.opened = True
        self.c.monitor = False
        frame = replace(self.f, x=9.9, z=PAIR.z, in_battle=False)
        self.c.sample = Mock(side_effect=[(frame, scan(FIRST, aimed=0))])
        self.c.return_to_anchor = Mock()
        with patch.object(catching, "time", Sim(frame)), self.assertRaises(StopIteration):
            self.c.capture_all(rotation.DEFAULT)
        self.c.return_to_anchor.assert_not_called()
        self.d.key.assert_not_called()

    def test_mounted_throw_without_defense(self):
        self.c.monitor = False
        self.f.groups[FIRST.obj] = (FIRST.group, "10", "L")
        inactive = replace(scan(replace(FIRST, side=0, up=0)), active=False, aimed=0)
        self.c.sample = Mock(side_effect=[(self.f, inactive)] * 2 + [
            (self.f, scan(FIRST, ms=ms)) for ms in (1040, 1080, 1120, 1160, 1200)])
        self.c.throw = Mock(side_effect=StopIteration)
        self.assertTrue(self.c.pending())
        self.assertTrue(self.c.can_ride)
        with (patch.object(catching, "time", Sim(self.f)), patch.object(catching, "Watch") as watch,
              self.assertRaises(StopIteration)):
            self.c.run(rotation.DEFAULT, mounted=True)
        watch.assert_not_called()
        self.c.throw.assert_called_once()
        self.d.key.assert_called_once_with(ord("G"))
        self.c.inputs.press.assert_not_called()

    def mixed_visit(self, *, special=False, high=False):
        mixed = self.d.mixed = object.__new__(tracker.MixedSweep)
        mixed.completed = set()
        mixed.cards = catch_rules.StationRules(catch_rules.task_cards())
        mixed.by_line = {}
        mixed.targets = tracker.SweepTargets()
        self.d.capture_only = special
        self.d.wait.return_value = replace(self.f, y=15 if high else 0, groups_ready=True)
        foot = replace(self.f, mount=0, motion_ms=None)
        travel = Mock()
        with (patch.object(rotation, "load", return_value=rotation.DEFAULT),
              patch.object(rotation, "blocker", return_value=""),
              patch.object(catch_rules, "load", return_value=[self.rule]),
              patch.object(tracker, "Travel") as move,
              patch.object(tracker, "live_member", return_value=True),
              patch.object(tracker, "eligible"),
              patch.object(tracker, "fight_site") as battle,
              patch.object(tracker, "capture_station") as special_visit,
              patch.object(catching.Catcher, "start_feed", lambda c: setattr(c, "monitor", False)),
              patch.object(catching.Catcher, "sample", return_value=(self.f, replace(scan(FIRST, SHINY), active=False))),
              patch.object(catching.Catcher, "run") as capture):
            mover = move.return_value
            mover.descend.return_value = self.f
            mover.dismount.return_value = foot
            mixed.encounter(self.d, self.d.wait.return_value, Mock(point=PAIR, ident=PAIR.line), travel, False)
            if high:
                self.assertTrue(travel.move.call_args.kwargs["keep_for_capture"])
                self.assertIs(mover.keep_for_capture, True)
                mover.descend.assert_called_once()
            special_visit.assert_not_called()
            return mover, capture, battle

    def test_mixed_station_all_targets_stays_mounted_even_from_above(self):
        mover, capture, battle = self.mixed_visit(high=True)
        capture.assert_called_once_with(rotation.DEFAULT, mounted=True)
        mover.dismount.assert_not_called()
        battle.assert_not_called()

    def test_mixed_station_with_combat_member_still_lands(self):
        self.rule = catch_rules.Rule((FIRST.key,), enabled=True)
        mover, capture, battle = self.mixed_visit()
        mover.dismount.assert_called_once()
        capture.assert_not_called()
        battle.assert_called_once()

    def test_mixed_special_only_live_target_stays_mounted(self):
        self.f.groups[FIRST.obj] = (FIRST.group, "01", "L")
        mover, capture, battle = self.mixed_visit(special=True)
        capture.assert_called_once_with(None, mounted=True)
        mover.dismount.assert_not_called()
        battle.assert_not_called()

    def sweep(self, callback):
        self.d.wait.return_value = self.f
        self.d.transfer.return_value = self.f
        self.d.prepare_segment_retry.return_value = self.f
        self.d.prepare_opener.return_value = self.f
        self.d.spot = PAIR
        with (patch.object(tracker, "spawn_groups", return_value={1: PAIR}),
              patch.object(rotation, "load", return_value=rotation.DEFAULT),
              patch.object(rotation, "blocker", return_value=""),
              patch.object(catch_rules, "load", return_value=[self.rule]),
              patch.object(tracker.route_preview, "Navigation"),
              patch.object(tracker, "Travel") as move,
              patch.object(tracker, "fight_site") as battle,
              patch.object(tracker, "remaining", return_value=0),
              patch.object(catching.Catcher, "start_feed", lambda c: setattr(c, "monitor", False)),
              patch.object(catching.Catcher, "sample", return_value=(self.f, replace(scan(FIRST, SHINY), active=False))),
              patch.object(catching.Catcher, "run") as capture):
            move.return_value.run.side_effect = callback
            tracker.Driver.run_sweep(self.d, [1], SPOT.pet, [1], 1000001, [1000001])
            battle.assert_not_called()
            move.return_value.dismount.assert_not_called()
            return capture

    def test_replay_same_stop_after_two_pools(self):
        zones = []
        def visit(*args):
            pools = self.d.pools
            zones.append(len(pools.zones))
            if len(zones) <= 2:
                pools.check(replace(self.f, x=22*len(zones), mount=0, swimming=True))
        capture = self.sweep(visit)
        self.assertEqual(zones, [0, 1, 2])
        self.assertEqual(self.d.transfer.call_count, 3)
        capture.assert_called_once_with(rotation.DEFAULT, mounted=True)
        self.assertIsNone(self.d.pools)

    def test_no_endless_retry(self):
        def visit(*args):
            self.d.pools.check(replace(self.f, mount=0, swimming=True))
        self.sweep(visit).assert_not_called()
        self.assertIn("受阻跳过 1 处", self.d.finish_summary)
        self.assertIsNone(self.d.pools)

    def test_no_plunge_for_capture(self):
        mover = travel.Travel(self.d, Mock(), transit=True)
        mover.keep_for_capture = True
        mover.dismount = Mock()
        self.assertIsNone(mover.route_plunge(replace(self.f, y=55, in_battle=False,
                                                    top_page="pageMainCity"), XYZ(0, 0, 0)))
        mover.dismount.assert_not_called()
