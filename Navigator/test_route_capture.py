"""Offline route interruptions with synthetic movement and read-only actor snapshots."""

from dataclasses import replace
from itertools import chain, repeat
from unittest import TestCase
from unittest.mock import Mock, patch

import catch_rules
import catching
import model
import tracker
import travel
from boss_settings import Policy
from following import XYZ
from routes import Point, Route
from test_boss_capture import BOSS
from test_boss_capture import SPOT as BOSS_SPOT
from test_catching import SPOT, STOCK, scan
from test_special_capture import ODD, OTHER


def field(mob=OTHER, *, y=0):
    return model.parse(
        f"1\nP\t100\t0\t{y}\t0\t1920\t1080\tplay\n"
        f"E\t{mob.entity}\t{mob.pet}\t{mob.x}\t{mob.y}\t{mob.z}\n"
        f"FOE\t{mob.entity}\t{mob.obj}\t{mob.group}\t{mob.slot}\n"
        f"LOCALRARITY\t{mob.entity}\t{mob.rarity}\n"
        "SCAN\t1\nEND\t100"
    )


class RouteCaptureTests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(tracker, "log"))
        for name in ("keybd_event", "mouse_event"):
            self.enterContext(patch.object(travel.win32api, name, side_effect=AssertionError(name)))
        self.enterContext(patch.object(catching.CatchFeed, "start", side_effect=AssertionError()))
        self.f = replace(field(), mount=6, forward=(0, 0, 1))
        self.driver = Mock(spot=SPOT, deadline=180)
        self.mover = Mock(d=self.driver, transit=False)
        self.completed = set()
        self.check = tracker.RouteCapture(Policy(), self.completed)

    def test_field_scan_requires_local_actor_and_prioritizes_live_rarity(self):
        mob, identity = next(catching.field_specials(self.f, ()))
        self.assertEqual(identity, (mob.pet, OTHER.rarity, OTHER.obj, OTHER.group, OTHER.slot))
        for f in (
            replace(self.f, mode="map"),
            replace(self.f, scene=101),
            replace(self.f, monsters={}),
            replace(self.f, scanned=False),
            replace(self.f, foes={}),
            field(replace(OTHER, rarity=-1)),
            field(replace(OTHER, rarity=0)),
            field(replace(OTHER, z=46)),
            field(y=46),
        ):
            self.assertIsNone(self.check(self.mover, f))
        self.mover.keys.assert_not_called()
        legacy = replace(
            self.f,
            local_rarities={},
            groups={OTHER.obj: (OTHER.group, "1", "L")},
            rarities={OTHER.obj: "5"},
        )
        self.assertTrue(list(catching.field_specials(legacy, ())))
        self.assertFalse(
            list(
                catching.field_specials(
                    replace(legacy, groups={OTHER.obj: (OTHER.group, "1", "C")}), ()
                )
            )
        )
        self.assertFalse(
            list(catching.field_specials(replace(legacy, local_rarities={mob.entity: 0}), ()))
        )

    def test_task_only_rules_never_interrupt_travel_or_pause_for_rainbow(self):
        normal = replace(OTHER, rarity=0)
        row = catch_rules.Rule((normal.key, OTHER.key), (ODD,), rainbow=True)
        settings = catch_rules.for_task(catch_rules.Rules([row]), [row.uid])
        options = catch_rules.route_options(settings)
        self.assertFalse(options)
        self.assertIsNone(tracker.rainbow_monitor(catch_rules.active(settings), self.completed))
        f = field(normal)
        sightings = lambda frame: list(catching.field_specials(frame, (), options=options))
        self.assertFalse(sightings(f))
        self.assertFalse(sightings(self.f))
        self.assertFalse(sightings(replace(f, monsters={}, markers={normal.obj: (normal.group, 0, 2)})))
        self.assertFalse(list(catching.field_specials(f, (), {normal.obj}, options=options)))
        self.assertEqual(catching.choose(None, options, scan(normal), f, set()), (None, None))
        self.assertEqual(catching.choose(None, options, scan(OTHER), self.f, set()), (None, None))
        self.assertFalse(row.enabled)

    def test_route_uses_global_card_even_when_task_overrides_same_rarity(self):
        local = catch_rules.Rule((OTHER.key,), (), rainbow=True)
        settings = catch_rules.for_task(catch_rules.Rules([local], any_special=True), [local.uid])
        options = catch_rules.route_options(settings)
        self.assertIs(options[OTHER.key], catch_rules.SPECIAL)
        self.assertEqual(catching.choose(None, options, scan(OTHER), self.f, set()), (OTHER, ODD))
        self.assertIsNone(tracker.rainbow_monitor(catch_rules.active(settings), self.completed))

    def test_completed_actor_is_ignored_on_following_leg_only_while_slot_is_clear(self):
        f = replace(self.f, groups={OTHER.obj: (OTHER.group, "0", "C")})
        self.completed.add((OTHER.entity, OTHER.obj, OTHER.group, OTHER.slot))
        self.assertIsNone(self.check(self.mover, f))
        f.groups[OTHER.obj] = OTHER.group, "1", "L"
        self.assertTrue(list(catching.field_specials(f, self.completed)))
        self.assertTrue(
            list(catching.field_specials(field(replace(OTHER, entity=555)), self.completed))
        )

    def test_rainbow_pause_in_transit_requires_matching_live_shiny_and_zero_stock(self):
        shiny = replace(OTHER, rarity=catch_rules.SHINY)
        rule = catch_rules.Rule((shiny.key,), rainbow=True, enabled=True)
        active = catch_rules.active([rule])
        monitor = tracker.rainbow_monitor(active, self.completed)
        self.assertIsNone(
            tracker.rainbow_monitor(catch_rules.active([replace(rule, enabled=False)]), set())
        )
        self.assertIsNone(
            tracker.rainbow_monitor(catch_rules.active([replace(rule, rainbow=False)]), set())
        )
        empty = STOCK | {catch_rules.RAINBOW: 0}
        for f in (
            replace(field(shiny), cards=STOCK),
            replace(field(shiny), cards={}),
            replace(field(shiny), cards=empty, scanned=False),
            replace(field(replace(shiny, rarity=5)), cards=empty),
            replace(field(replace(shiny, pet=SPOT.pet)), cards=empty),
        ):
            monitor(self.mover, f)
        self.mover.keys.assert_not_called()
        with self.assertRaises(catching.RainbowEmpty):
            monitor(self.mover, replace(field(shiny), cards=empty))
        self.mover.keys.assert_called_once_with()

    def test_avoid_unplanned_boss_and_prioritize_other_special_before_allowed_boss(self):
        boss = replace(BOSS, rarity=5)
        f = field(boss)
        self.assertFalse(list(catching.field_specials(f, ())))
        options = catch_rules.SPECIAL_TARGETS
        for spot in (SPOT, None):
            self.assertEqual(catching.choose(spot, options, scan(boss), f, set()), (None, None))
        self.assertEqual(catching.choose(BOSS_SPOT, options, scan(boss), f, set()), (boss, ODD))
        self.assertEqual(
            catching.choose(BOSS_SPOT, options, scan(boss, OTHER), f, set()), (OTHER, ODD)
        )

    def test_combat_cannot_resume_at_sensor_boundary_or_during_a_missing_actor(self):
        runner = catching.Catcher(self.driver, catch_rules.SPECIAL_TARGETS, Mock())
        runner.feed = Mock()
        for actor in ((), (replace(OTHER, z=46),), (OTHER,)):
            runner.feed.read.return_value = replace(scan(*actor), active=0)
            with self.assertRaises(catching.CapturePending):
                runner.check_battle(replace(self.f, mount=0))
        self.assertIn(OTHER.entity, runner.specials)

    def simulate_detour(self, catcher, stock=STOCK):
        catcher.specials = {}
        catcher.sample.return_value = self.f, replace(scan(OTHER, stock=stock), active=0)
        landed = replace(self.f, z=24, motion_ms=170, mount=0)
        self.mover.dismount.return_value = landed
        self.driver.wait.return_value = landed
        resumed = replace(self.f, monsters={}, foes={})
        self.check.move = Mock(side_effect=[replace(landed, mount=6), resumed])
        return resumed

    def test_stop_release_land_confirm_and_return_without_recursing(self):
        with (
            patch.object(tracker, "Catcher") as factory,
            patch.object(tracker, "wait_landing") as land,
        ):
            catcher = factory.return_value.__enter__.return_value
            resumed = self.simulate_detour(catcher)

            def capture(plan):
                self.mover.keys.assert_called_once_with()
                self.mover.dismount.assert_called_once_with(capture=True)
                land.assert_called_once()
                self.assertIn(OTHER.entity, catcher.specials)
                self.assertIsNone(plan)
                catcher.specials.clear()
                return True

            catcher.run.side_effect = capture
            self.assertIs(self.check(self.mover, self.f), resumed)
            self.assertIs(factory.call_args.kwargs["completed"], self.completed)
            self.assertTrue(factory.call_args.kwargs["transit"])
            self.assertEqual(
                [call.args[2] for call in self.check.move.call_args_list],
                [XYZ(0, 0, 24), XYZ(0, 0, 0)],
            )
            self.assertIs(self.driver.spot, SPOT)

    def test_sweep_resumes_on_line_without_visiting_checkpoint(self):
        with patch.object(tracker, "Catcher") as factory, patch.object(tracker, "wait_landing"):
            catcher = factory.return_value.__enter__.return_value
            self.simulate_detour(catcher)
            self.mover.transit = True
            catcher.run.side_effect = lambda plan: catcher.specials.clear() or True
            self.assertIs(self.check(self.mover, self.f), self.driver.wait.return_value)
            self.check.move.assert_called_once()
            self.assertIs(self.mover.resume_nearest, True)

    def test_return_after_capture_deals_with_attackers_before_rejoining(self):
        with patch.object(tracker, "Catcher") as factory, patch.object(tracker, "wait_landing"):
            catcher = factory.return_value.__enter__.return_value
            self.simulate_detour(catcher)
            catcher.run.side_effect = lambda plan: catcher.specials.clear() or True
            hit = replace(self.driver.wait.return_value, in_battle=True)
            self.driver.wait.return_value = hit
            clear = replace(hit, in_battle=False)
            self.mover.finish_battle.return_value = clear
            self.check(self.mover, self.f)
            self.mover.finish_battle.assert_called_once_with(hit)
            self.check.move.assert_called_with(
                self.driver, clear, XYZ(0, 0, 0), battle_check=self.mover.battle_check
            )

    def test_no_return_for_unconfirmed_capture_or_rainbow_only(self):
        for stock in (STOCK, {catch_rules.RAINBOW: 2}):
            with patch.object(tracker, "Catcher") as factory, patch.object(tracker, "wait_landing"):
                catcher = factory.return_value.__enter__.return_value
                self.simulate_detour(catcher, stock)
                catcher.run.return_value = True  # pending identity was never cleared
                with self.assertRaisesRegex(RuntimeError, "暂停扫荡"):
                    self.check(self.mover, self.f)
                if stock is STOCK:
                    self.check.move.assert_called_once()
                else:
                    catcher.run.assert_not_called()
                    self.check.move.assert_not_called()

    def test_global_detour_rainbow_rule_stops_before_dismount_on_empty_stock(self):
        row = catch_rules.Rule((OTHER.key,), (), rainbow=True, enabled=True)
        self.check.options = catch_rules.active(catch_rules.Rules([row], any_special=True))
        with patch.object(tracker, "Catcher") as factory:
            catcher = factory.return_value.__enter__.return_value
            self.simulate_detour(catcher, STOCK | {catch_rules.RAINBOW: 0})
            with self.assertRaises(catching.RainbowEmpty):
                self.check(self.mover, self.f)
            self.mover.dismount.assert_not_called()
            catcher.run.assert_not_called()

    def test_direct_and_recorded_leg_continue_after_interruption(self):
        for recorded in (True, False):
            t = travel.Travel(self.driver, Mock(), transit=True)
            t.keys = Mock()
            base = replace(self.f, scanned=False)
            start = replace(base, z=0)
            mid = replace(self.f, z=6)
            resumed = replace(base, z=6)
            end = replace(base, z=12)
            t.capture_check = Mock(
                side_effect=lambda mover, f, mid=mid, resumed=resumed: resumed if f is mid else None
            )
            t.next = Mock(side_effect=[mid, end])
            if recorded:
                path = Route(1, [Point(0, 0, 0, True), Point(0, 0, 12, True)])
                self.assertIs(t.replay(path, start), end)
            else:
                self.assertIs(t.approach(start, XYZ(0, 0, 12), keep_mount=True), end)
            seen = [x.args[1] for x in t.capture_check.call_args_list]
            self.assertIn(mid, seen)
            self.assertIn(resumed, seen)

    def test_enabled_without_rows_attaches_to_travel_and_empty_station(self):
        spot = replace(SPOT, line=1, x=100)
        f = replace(self.f, groups_ready=True, groups={spot.object_id: (spot.group_id, "0", "L")})
        departing = replace(f, groups={spot.object_id: (spot.group_id, "1", "L")})
        self.driver.wait.side_effect = chain([departing], repeat(f))
        with (
            patch.object(tracker, "spawn_groups", return_value={1: spot}),
            patch.object(tracker.rotation, "load", return_value=tracker.rotation.DEFAULT),
            patch.object(tracker.rotation, "blocker", return_value=""),
            patch.object(
                tracker.catch_rules, "load", return_value=catch_rules.Rules(any_special=True)
            ),
            patch.object(tracker, "Travel") as travel_class,
            patch.object(tracker, "Catcher") as catcher_class,
            patch.object(tracker, "fight_site") as fight,
        ):
            catcher_class.return_value.__enter__.return_value.pending.return_value = False
            tracker.Driver.run_sweep(self.driver, [1], spot.pet, [1], 1000001, [1000001])
            monitor = travel_class.return_value.capture_check
            self.assertIsInstance(monitor, tracker.RouteCapture)
            self.assertIs(monitor.completed, catcher_class.call_args.kwargs["completed"])
            self.assertIs(catcher_class.call_args.args[1][OTHER.key], catch_rules.SPECIAL)
            fight.assert_not_called()
