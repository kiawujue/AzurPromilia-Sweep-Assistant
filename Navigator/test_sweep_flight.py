"""Offline sweep guidance checks. No game window or real input is used."""

from dataclasses import replace
from itertools import chain, pairwise, repeat
from unittest import TestCase
from unittest.mock import Mock, patch

import win32con as vk

import safe_route
import travel
from boss_avoid import Blocked, Zone, crosses
from following import XYZ, Path
from model import BOSSES, Frame, Monster, Spot, parse
from routes import Point, Route


class SweepFlightTests(TestCase):
    def setUp(self):
        self.air = Frame(1, 100, 0, 100, 0, 1920, 1080, "play", mount=6, forward=(0, 0, 1))
        self.spot = Spot(100, 500001, "目标", "w", 1, 0, 100, 20, object_id=2, group_id=3)
        self.driver = Mock(spot=self.spot)
        self.travel = travel.Travel(self.driver, Mock(), transit=True)
        self.events = []

        def keys(values=()):
            self.travel.held = set(values)
            self.events.append(self.travel.held)

        self.travel.keys = keys
        self.travel.next = Mock()

    def test_departure_rechecks_lingering_combat_flag_without_teleporting(self):
        hit = replace(self.air, mount=0, in_battle=True)
        free = replace(hit, seq=4, in_battle=False)
        self.travel.leaving_combat = True
        self.travel.finish_battle = Mock(return_value=free)
        self.travel.next.side_effect = [replace(hit,seq=2),replace(hit,seq=3),free]
        with patch.object(travel, "active_attacker",return_value=None):
            self.assertIs(self.travel.departure_state(hit),free)
        self.travel.finish_battle.assert_not_called()
        self.assertFalse(self.travel.leaving_combat)
        self.assertTrue(all(not keys for keys in self.events))
        self.travel.leaving_combat = True
        self.travel.next.side_effect = [replace(hit,seq=5)]
        with patch.object(travel, "active_attacker",side_effect=[None,object()]):
            self.assertIs(self.travel.departure_state(hit),free)
        self.travel.finish_battle.assert_called_once()

    def test_combat_arrival_ignores_height_only_at_the_final_station(self):
        t = self.travel
        t.strict = True
        near = replace(self.air, z=13, y=165)
        self.assertFalse(t.at_combat_station(near, self.spot))
        t.combat_radius = 7
        self.assertFalse(t.at_combat_station(replace(near, x=1), self.spot))
        self.assertFalse(t.at_combat_station(near, XYZ(0, 165, 13)))
        self.assertIs(t.approach(near, self.spot, keep_mount=True), near)
        low = replace(near, y=40)
        route = safe_route.Flight([low, self.spot], False)
        self.assertIs(t.replay(route, low), low)
        t.next.assert_not_called()
        detour = Path([near, XYZ(20, 165, 20), self.spot], preserve=True)
        self.assertFalse(t.at_combat_station(near, detour.end, detour, 0))
        self.assertTrue(t.at_combat_station(near, detour.end, detour, detour.length))

    def test_ground_shift_requires_held_w_and_verified_forward_progress(self):
        t = self.travel
        f = replace(self.air, mount=0, current=101)
        w, shift = ord("W"), vk.VK_SHIFT
        t.sprint(f, {w}, 30, 1)
        t.sprint(replace(f, seq=2, z=1), {w}, 30, 1.1)
        t.sprint(replace(f, seq=3, z=-1), {w}, 30, 1.25)
        self.assertEqual(self.events, [{w}] * 3)
        t.sprint(replace(f, seq=4, z=1), {w}, 30, 1.35)
        self.assertEqual(self.events[-1], {w, shift})
        t.sprint(replace(f, current=202, seq=5, z=2), {w}, 30, 1.45)
        self.assertEqual(self.events[-1], {w})
        t.sprint(replace(f, seq=6, z=4), {ord("A")}, 30, 2.1)
        self.assertEqual(self.events[-1], {ord("A")})
        t.sprint(replace(f, seq=7, z=5), {w}, 30, 2.5)
        self.assertEqual(self.events[-1], {w})

    def test_cave_turn_crossed_between_two_flight_frames(self):
        motion = travel.FlightMotion()
        a = replace(self.air, x=647.91, y=118.14, z=-139.9, motion_ms=1000)
        b = replace(a, x=648.55, y=117.5, z=-140.2, seq=2, motion_ms=1110)
        corner = XYZ(647, 117, -140)
        self.assertGreater(a.y - corner.y, 1.1)
        self.assertGreater(corner.flat(b), 1.5)
        motion.observe(a, 1)
        motion.observe(b, 1.11)
        self.assertTrue(motion.crossed_turn(b, corner, 1.1))
        self.assertFalse(motion.crossed_turn(b, corner, .51))
        self.assertFalse(motion.crossed_turn(replace(b, in_battle=True), corner, 1.1))
        motion.observe(replace(a, motion_ms=1550), 1.55)
        self.assertFalse(motion.crossed_turn(a, corner, 1.1))

    def test_background_turn_blocks_shift_even_with_forward_momentum(self):
        run = travel.ForwardRun()
        keys = {ord("W")}
        with (patch.object(travel.background, "enabled", True),
              patch.object(travel.background.channel, "last_turn", 0.4)):
            for i in range(9):
                f = replace(self.air, seq=i+1, mount=0, grounded=True, z=i*.42)
                self.assertEqual(run.ready(f, i/10, keys, keys), i == 8)

    def test_background_ground_dash_checks_recent_progress_and_never_retaps(self):
        w, shift = ord("W"), vk.VK_SHIFT
        with patch.object(travel.background, "enabled", True):
            for i, z in enumerate((0, .4, .8, 1.2, 1.2, 1.1, 1.5, 1.9, 2.3, 2.7, 3.1, 5, 7, 9, 11, 13, 15)):
                f = replace(self.air, mount=0, grounded=True, seq=i+1, motion_ms=i*100, z=z)
                self.travel.sprint(f, {w}, 35, i/10)
                self.assertEqual(self.events[-1], {w} if i < 9 else {w, shift})
            self.assertEqual(len(self.events), 17)
            self.assertEqual(len(self.travel.dashes), 1)
            self.travel.sprint(replace(f, seq=18), {ord("S")}, 35, 1.7)
            self.assertEqual(self.events[-1], {ord("S")})

    def test_background_sprinting_works_in_all_eight_directions(self):
        with (patch.object(travel.background, "enabled", True),
              patch.object(travel.background.channel, "last_turn", -2)):
            for direction in travel.DIRECTIONS:
                with self.subTest(direction=direction):
                    keys = set(map(ord, direction))
                    self.travel.dashes.clear()
                    self.travel.keys()
                    dx = ("D" in direction) - ("A" in direction)
                    dz = ("W" in direction) - ("S" in direction)
                    for i in range(6):
                        f = replace(self.air, mount=0, grounded=True, x=i*dx*.4, z=i*dz*.4,
                                    seq=i+1, forward=(0,0,1), motion_ms=i*100)
                        self.travel.sprint(f, keys, 32, i/10)
                    self.assertEqual(self.events[-1], keys | {vk.VK_SHIFT})

    def test_each_direction_and_diagonal_must_start_before_shift(self):
        for direction in travel.DIRECTIONS:
            with self.subTest(direction=direction):
                keys = set(map(ord, direction))
                self.travel.dashes.clear()
                self.travel.keys()
                f = replace(self.air, mount=0)
                self.travel.sprint(f, keys, 30, 0)
                self.assertEqual(self.events[-1], keys)
                x = ("D" in direction) - ("A" in direction)
                z = ("W" in direction) - ("S" in direction)
                self.travel.sprint(replace(f, seq=2, x=-x, z=-z), keys, 30, 0.21)
                self.assertEqual(self.events[-1], keys)
                self.travel.sprint(replace(f, seq=3, x=x, z=z), keys, 30, 0.31)
                self.assertEqual(self.events[-1], keys | {vk.VK_SHIFT})

    def test_sprint_holds_through_steering_and_taps_again_only_with_room(self):
        f = replace(self.air, mount=0, grounded=True)
        w, d, shift = ord("W"), ord("D"), vk.VK_SHIFT
        t = self.travel
        t.sprint(f, {w}, 30, 0)
        t.sprint(replace(f, seq=2, z=1), {w}, 29, 0.25)
        t.sprint(replace(f, seq=3, z=2), {w, d}, 28, 0.4)
        self.assertEqual(self.events, [{w}, {w, shift}, {w, d, shift}])
        t.sprint(replace(f, seq=4, z=6), {w}, 24, 0.95)
        self.assertEqual(self.events[-2:], [{w}, {w, shift}])
        self.driver.pause.assert_called_once_with(0.055)
        t.sprint(replace(f, seq=5, z=24), {w}, 6, 3)
        self.assertEqual(self.events[-1], {w, shift})
        t.sprint(replace(f, seq=6, z=27), {w}, 3, 3.3)
        self.assertEqual(self.events[-1], {w})
        self.driver.pause.assert_called_once()

    def test_short_transfer_uses_live_position_and_preserves_detours(self):
        foot = replace(self.air, mount=0, in_battle=False)
        self.travel.departure = True
        self.driver.wait.return_value = foot
        route = safe_route.Flight([XYZ(0, 100, -80), XYZ(0, 100, 20)], True)
        with patch.object(self.travel, "lift_off") as lift, patch.object(
            self.travel, "replay", return_value=foot
        ) as replay, patch.object(self.travel, "report"):
            self.travel.navigate(route)
            lift.assert_not_called()
            replay.assert_called_once_with(route, foot)
            route.points.insert(1, XYZ(40, 100, 10))
            self.travel.navigate(route)
            lift.assert_called_once_with(foot)

    def test_transfer_lifts_just_once_on_long_replay_then_dismounts_immediately(self):
        self.travel.departure = True
        self.driver.wait.return_value = replace(self.air, mount=0)
        high = replace(self.air, y=103)
        end = replace(high, z=45, groups_ready=True, groups={2: (3, "1", "L")})
        self.travel.next.side_effect = [
            replace(self.air, y=101.5),
            high,
            *[replace(high, z=z) for z in range(5, 45, 5)],
            end,
        ]
        route = safe_route.Flight([XYZ(0, 100, 0), XYZ(0, 100, 45)], True)
        with patch.object(self.travel, "restore_ride", return_value=self.air) as mount:
            self.travel.run(route)
        self.assertEqual(mount.call_count, 1)
        self.assertEqual(
            [keys for keys in self.events if keys],
            [{vk.VK_SPACE}, {vk.VK_SPACE}, *[{ord("W")}] * 9],
        )
        self.driver.wait.side_effect = [end, replace(end, mount=0)]
        self.travel.dismount()
        self.driver.key.assert_called_once_with(ord("T"))
        self.driver.pause.assert_not_called()

    def test_noncombat_route_retries_without_retreat_or_attack(self):
        hit = replace(self.air, mount=0, in_battle=True, locked=96250)
        with self.assertRaises(travel.RetrySegment):
            self.travel.approach(hit, XYZ(0, 100, 70.9), keep_mount=True)
        self.assertFalse(any(self.events))
        self.assertFalse(self.travel.held)

    def test_dragon_leg_fights_before_summoning(self):
        start = replace(self.air, mount=0, in_battle=True)
        clear = replace(start, in_battle=False, grounded=True, mount_controls=True, mount_permission="ready")
        self.travel.battle_check = Mock(return_value=clear)
        self.travel.next.side_effect = [clear, replace(self.air, z=7), replace(self.air, z=70)]
        end = self.travel.approach(start, XYZ(0, 100, 70.9), keep_mount=True)
        self.travel.battle_check.assert_called_once_with(start)
        self.assertEqual(end.z, 70)
        self.assertEqual([keys for keys in self.events if keys], [{vk.VK_SPACE}])
        self.assertFalse(self.travel.held)

    def test_empty_battle_walks_towards_next_stop_until_mount_allowed(self):
        start = replace(self.air, mount=0, in_battle=True, scanned=True)
        self.travel.battle_check = Mock(return_value=start)
        self.travel.next.side_effect = [
            replace(start, z=1, scanned=False),
            replace(start, z=2),
            replace(start, z=3, in_battle=False),
            replace(start, z=4, in_battle=False),
            replace(start, z=5, in_battle=False, grounded=True, mount_controls=True, mount_permission="ready"),
            replace(start, z=6, in_battle=False, grounded=True, mount_controls=True, mount_permission="ready"),
            replace(self.air, z=7),
            replace(self.air, z=70),
        ]
        end = self.travel.approach(start, XYZ(0, 100, 70.9), keep_mount=True)
        self.assertEqual(end.z, 70)
        self.travel.battle_check.assert_called_once_with(start)
        moving = [keys for keys in self.events if keys]
        self.assertEqual(moving[:2], [{ord("W")}] * 2)
        self.assertEqual(moving.count({vk.VK_SPACE}), 1)

    def test_leaving_combat_rechecks_new_attackers_and_ignores_bystanders(self):
        f = replace(
            self.air,
            mount=0,
            in_battle=True,
            scanned=True,
            monsters={10: Monster(10, 500021, 0, 100, 5)},
            foes={10: (11, 4, 0)},
        )
        self.travel.leaving_combat = True
        self.assertFalse(self.travel.needs_battle(f))
        self.assertTrue(self.travel.needs_battle(replace(f, attackers={10})))
        self.assertFalse(self.travel.needs_battle(replace(f, in_battle=False)))
        self.assertFalse(self.travel.leaving_combat)

    def test_recorded_leg_walks_on_empty_scan_instead_of_retrying_battle(self):
        start = replace(self.air, mount=0, in_battle=True, scanned=True)
        self.travel.battle_check = Mock(return_value=start)
        self.travel.next.side_effect = [replace(start, z=z) for z in (3, 6, 9, 12)]
        route = Route(1, [Point(0, 100, z, False) for z in (0, 12)])
        self.assertEqual(self.travel.replay(route, start).z, 12)
        self.travel.battle_check.assert_called_once_with(start)
        self.assertIn({ord("W")}, self.events)
        self.assertFalse(self.travel.held)

    def test_cleared_station_can_take_off_while_unrelated_enemy_keeps_aggro(self):
        foot = replace(self.air, mount=0, grounded=True, mount_controls=True, mount_permission="ready", in_battle=True,
                       scanned=True, attackers={77}, monsters={77: Monster(77, 500002, 0, 100, 1)})
        self.driver.departing = True
        self.travel.sweep_leg = True
        self.travel.battle_check = Mock(side_effect=AssertionError("不应追击路过的敌人"))
        self.driver.wait.return_value = foot
        air = replace(self.air, in_battle=True)
        self.travel.next.side_effect = [foot, air]
        self.assertFalse(self.travel.needs_battle(foot))
        with patch.object(self.travel, "follow_leg", return_value=air), patch.object(self.travel, "report"):
            self.travel.navigate()
        self.assertEqual([keys for keys in self.events if keys], [{vk.VK_SPACE}])
        self.driver.departing = False
        self.assertTrue(self.travel.needs_battle(foot))

    def test_projectile_breaks_hold_then_waits_for_standing_before_retry(self):
        foot = replace(self.air, mount=0, grounded=True, mount_controls=True, mount_permission="ready", in_battle=False)
        down = replace(foot, mount_controls=False)
        self.travel.sweep_leg = True
        del self.travel.next
        self.driver.travel_watch = Mock()
        self.driver.travel_watch.travel_key.side_effect = [None, "right", None, None, None]
        self.driver.wait.return_value = down
        self.travel.motion_frame = Mock(side_effect=[foot, foot, down, foot, self.air])
        with patch("combat.Inputs") as inputs:
            self.assertEqual(self.travel.mount(foot), self.air)
        inputs.return_value.press.assert_called_once_with("right")
        inputs.return_value.release.assert_called_once_with("right")
        self.assertEqual([keys for keys in self.events if keys], [{vk.VK_SPACE}] * 2)
        self.assertFalse(self.travel.held)

    def test_transit_dodge_releases_movement_and_never_counters(self):
        self.driver.travel_watch = Mock()
        self.driver.travel_watch.travel_key.return_value = "dodge"
        self.travel.held = {ord("A"), vk.VK_SPACE}
        with patch("combat.Inputs") as inputs:
            self.assertTrue(self.travel.defend_in_transit(replace(self.air, mount=0, in_battle=True)))
        inputs.return_value.press.assert_any_call(vk.VK_LSHIFT)
        inputs.return_value.release.assert_any_call(vk.VK_LSHIFT)
        self.assertFalse(self.travel.held)
        self.assertNotIn("left", [c.args[0] for c in inputs.return_value.press.call_args_list])

    def test_new_battle_interrupts_mount_hold_without_four_idle_retries(self):
        foot = replace(self.air, mount=0, in_battle=False)
        hit = replace(foot, in_battle=True)
        self.travel.next.side_effect = [replace(foot, grounded=True, mount_controls=True, mount_permission="ready"), hit]
        result = self.travel.restore_ride(foot, XYZ(0, 100, 71), initial=True)
        self.assertIs(result, hit)
        self.assertEqual([keys for keys in self.events if keys], [{vk.VK_SPACE}])
        self.driver.pause.assert_not_called()

    def test_wall_while_leaving_combat_releases_walk_and_requests_transfer(self):
        start = replace(self.air, mount=0, in_battle=True, scanned=True)
        route = Route(1, [Point(0, 100, z, False) for z in (0, 52)])
        for path in (None, route):
            with self.subTest(recorded=bool(path)):
                self.events.clear()
                self.travel.battle_check = Mock(return_value=start)
                self.travel.leaving_combat = False
                self.driver.wait.return_value = start
                self.travel.next.side_effect = [
                    replace(start, seq=i, x=0.03 * (i % 2)) for i in range(2, 35)
                ]
                with (
                    patch.object(travel.time, "monotonic", side_effect=lambda: self.travel.next.call_count / 10),
                    self.assertRaisesRegex(travel.RetrySegment, "位移不足"),
                ):
                    self.travel.run(path)
                self.assertIn({ord("W")}, self.events)
                self.assertEqual(self.events.count({ord("W"), vk.VK_SPACE}), 2)
                self.assertFalse(self.travel.held)
                self.travel.next.reset_mock()

    def test_step_over_wall_resumes_direct_and_recorded_walks(self):
        start = replace(self.air, mount=0, in_battle=False)
        route = Route(1, [Point(0, 100, z, False) for z in (0, self.spot.z)])
        jump = {ord("W"), vk.VK_SPACE}

        def sample(f):
            self.assertLess(f.seq, 60)
            advance = self.events.count(jump) >= 2 and ord("W") in self.travel.held
            return replace(f, seq=f.seq + 1, z=f.z + (2 if advance else 0))

        for path in (None, route):
            with self.subTest(recorded=bool(path)):
                self.events.clear()
                self.driver.wait.return_value = start
                self.travel.next.reset_mock()
                self.travel.next.side_effect = sample
                self.travel.report = Mock()
                with patch.object(travel.time, "monotonic", side_effect=lambda: self.travel.next.call_count / 10):
                    self.travel.run(path)
                self.assertLessEqual(self.spot.dist(self.travel.report.call_args.args[0]), 5)
                self.assertEqual(self.events.count(jump), 2)
                self.assertFalse(self.travel.held)
                self.driver.transfer.assert_not_called()

    def test_jumping_in_place_or_sliding_sideways_does_not_clear_wall(self):
        start = replace(self.air, mount=0)
        self.travel.next.side_effect = lambda f: replace(
            f, seq=f.seq + 1, x=f.x + 0.2, y=f.y + 0.3, grounded=False
        )
        with self.assertRaisesRegex(travel.RetrySegment, "二段跳"):
            self.travel.jump_obstacle(start, {ord("W"), vk.VK_SHIFT})
        self.assertEqual(self.events.count({ord("W"), vk.VK_SPACE}), 2)
        self.assertFalse(self.travel.held)

    def test_jump_down_ledge_requires_landing_to_confirm_escape(self):
        start = replace(self.air, mount=0)
        landed = replace(start, seq=16, y=92, grounded=True)
        self.travel.next.side_effect = [
            *(replace(start, seq=i, y=103 - i * 0.65, grounded=False) for i in range(2, 16)),
            landed,
        ]
        result = self.travel.jump_obstacle(start, {ord("A"), ord("W")})
        self.assertIs(result, landed)
        self.assertEqual(self.events.count({ord("A"), ord("W"), vk.VK_SPACE}), 2)
        self.assertFalse(self.travel.held)

    def test_short_taps_then_mounted_attempt_requires_forward_motion(self):
        start = replace(self.air, mount=0, grounded=True)
        watch = travel.WalkWatch()
        self.assertFalse(watch.check(start, 0, True))
        self.assertTrue(watch.check(replace(start, seq=2), 0.8, True))
        for escapes in (True, False):
            self.events.clear()
            self.driver.pause.reset_mock()
            self.travel.mount = Mock(return_value=self.air)
            self.travel.next.side_effect = lambda f, escapes=escapes: replace(
                f, seq=f.seq + 1, z=1 if f.mounted and escapes else 0, y=f.y + int(f.mounted)
            )
            with patch("travel.time.monotonic", side_effect=(i / 10 for i in range(100))):
                if escapes:
                    self.assertEqual(self.travel.jump_obstacle(start, {ord("W")}).z, 1)
                else:
                    with self.assertRaisesRegex(travel.RetrySegment, "骑乘后前向位移不足"):
                        self.travel.jump_obstacle(start, {ord("W")})
            self.travel.mount.assert_called_once()
            pauses = [c.args[0] for c in self.driver.pause.call_args_list]
            self.assertEqual(pauses.count(travel.JUMP_PRESS), 2)
            self.assertLessEqual(travel.JUMP_PRESS, 0.04)
            self.assertFalse(self.travel.held)

    def test_delayed_wrong_mount_aborts_without_retry(self):
        self.travel.mount = Mock(return_value=replace(self.air, mount=0))
        self.travel.next.return_value = replace(self.air, mount=3)
        with self.assertRaisesRegex(RuntimeError, "请使用全程飞行类坐骑"):
            self.travel.restore_ride(replace(self.air, mount=0), initial=True)
        self.travel.mount.assert_called_once()

    def test_falling_and_network_gap_restart_ground_stall_timer(self):
        watch = travel.WalkWatch()
        for i in range(30):
            frame = replace(self.air, seq=i, mount=0, y=100 - i * 0.45)
            watch.check(frame, i / 10, True)
        watch.check(replace(frame, seq=30), 12, True)
        watch.check(replace(frame, seq=31), 12.2, True)
        watch.check(replace(frame, seq=32), 12.4, False)
        self.assertIsNone(watch.anchor)
        self.assertFalse(self.travel.held)

    def test_fight_releases_movement_before_combat_and_returns_to_recorded_leg(self):
        start = replace(self.air, mount=0, in_battle=True)

        def clear(f):
            self.assertFalse(self.travel.held)
            return replace(f, in_battle=False)

        self.travel.battle_check = Mock(side_effect=clear)
        self.travel.held = {ord("W")}
        self.travel.next.side_effect = [replace(self.air, z=2), replace(self.air, z=65)]
        path = Route(1, [Point(0, 100, z, True) for z in (0, 65)])
        result = self.travel.replay(path, start)
        self.assertEqual(result.z, 65)
        self.travel.battle_check.assert_called_once_with(start)

    def test_no_second_departure_climb_or_early_descent_on_direct_flight(self):
        self.travel.departure = True
        high = replace(self.air, y=109)
        end = replace(high, z=66)
        self.travel.next.side_effect = [high, replace(high, z=35), end]
        arrived = self.travel.approach(high, XYZ(0, 60, 66), keep_mount=True)
        self.assertEqual(arrived, end)
        self.assertEqual([keys for keys in self.events if keys], [{ord("W")}] * 2)
        down = replace(high, forward=(0, -0.6, 0.8))
        self.assertIn(
            vk.VK_SPACE, travel.flight_keys(down, XYZ(0, 60, 66), {ord("W")}, minimum=109)
        )

    def test_mounted_after_foot_keeps_recorded_climb_but_does_not_dive_to_finish(self):
        foot = replace(self.air, mount=0)
        points = [Point(0, 100, 0, False), Point(0, 110, 0, True), Point(0, 70, 12, True)]
        original = points.copy()
        high = replace(self.air, y=111)
        end = replace(high, z=12)
        self.travel.next.side_effect = [replace(self.air, y=105), high, replace(high, z=6), end]
        with patch.object(self.travel, "restore_ride", return_value=self.air) as mount:
            self.assertEqual(self.travel.replay(Route(1, points), foot), end)
        self.assertEqual(mount.call_count, 1)
        self.assertIn({vk.VK_SPACE}, self.events)
        self.assertIn({ord("W")}, self.events)
        self.assertFalse(any(vk.VK_CONTROL in keys for keys in self.events))
        self.assertEqual(points, original)
        self.driver.pause.assert_not_called()

    def test_sideways_escape_is_bounded_and_only_for_direct_system_legs(self):
        watch = travel.MotionWatch()
        watch.attempts = 2
        with self.assertRaisesRegex(RuntimeError, "连续移动"):
            self.travel.recover_slow(self.air, self.spot, watch)
        self.travel.direct_system_leg = True
        with (
            patch("boss_avoid.zones_for", return_value=(Zone(9, 100, 0),)),
            self.assertRaisesRegex(RuntimeError, "安全侧移"),
        ):
            self.travel.recover_slow(self.air, self.spot, watch)
        end = replace(self.air, x=7.2, y=103)
        self.travel.next.side_effect = [replace(self.air, x=3), end]
        with patch("boss_avoid.zones_for", return_value=()):
            self.assertEqual(self.travel.recover_slow(self.air, self.spot, watch), end)
        self.assertIn({ord("D")}, self.events)
        self.assertIn({ord("D"), vk.VK_SPACE}, self.events)
        self.assertFalse(self.travel.held)
        self.assertEqual(watch.attempts, 3)
        # Lateral movement must allow a forward acceleration window, even at
        # the former retry limit, instead of testing the first slow frame.
        self.assertFalse(watch.slow(end, watch.resume_until - 0.6, advancing=True))
        self.assertFalse(watch.slow(end, watch.resume_until - 0.2, advancing=True))
        self.assertIsNone(watch.sample)
        watch.attempts = 4
        with self.assertRaisesRegex(RuntimeError, "连续移动"):
            self.travel.recover_slow(self.air, self.spot, watch)

    def test_height_alone_does_not_count_as_horizontal_progress(self):
        watch = travel.MotionWatch()
        self.assertFalse(watch.slow(self.air, 0, advancing=True))
        self.assertTrue(watch.slow(replace(self.air, y=106), 1.3, advancing=True))
        self.assertFalse(watch.slow(replace(self.air, y=112), 2.6, advancing=False))

    def test_slowdown_uses_player_xz_average_and_game_clock(self):
        watch = travel.MotionWatch()
        # Two metres per 200 ms at a diagonal. Host polling delays vary.
        for i in range(4):
            f = replace(self.air, x=1.2 * i, z=1.6 * i, motion_ms=200 * i, boost_ready=bool(i % 2))
            self.assertFalse(watch.slow(f, i**2, advancing=True))
        self.assertAlmostEqual(watch.average, 10)
        # Still moving 5 m/s horizontally, even with a much faster vertical climb.
        blocked = replace(f, z=f.z + 1, y=115, motion_ms=800)
        self.assertTrue(watch.slow(blocked, 9.01, advancing=True))
        self.assertAlmostEqual(watch.horizontal, 5)
        self.assertAlmostEqual(watch.average, 10)

    @patch.object(travel.background, "enabled", True)
    def test_background_drive_recovers_without_interrupting_input(self):
        watch = travel.MotionWatch()
        for i, z in enumerate((0, 2, 4, 4.8, 5, 5, 5.4, 7, 9)):
            f = replace(self.air, motion_ms=200*i, z=z)
            self.assertFalse(watch.slow(f, i, advancing=True))

    @patch.object(travel.background, "enabled", True)
    def test_background_obstacle_requires_sustained_loss_of_progress(self):
        watch = travel.MotionWatch()
        for i, z in enumerate((0, 2, 4, 4, 4, 4, 4)):
            f = replace(self.air, motion_ms=200*i, z=z, mount_floor=False)
            self.assertEqual(watch.slow(f, i, advancing=True), i == 6)

    @patch.object(travel.background, "enabled", True)
    def test_background_stall_rechecks_forward_flight_before_climbing(self):
        t = self.travel
        air = replace(self.air, motion_ms=1000, mount_speed=0)
        watch = travel.MotionWatch()
        watch.slow_start = air, 0
        t.held = {ord("W")}
        t.next.side_effect = [replace(air, motion_ms=1200, z=0.2), replace(air, motion_ms=1400, z=1.1)]
        with patch.object(travel.background, "channel", held=t.held) as channel:
            frame, resumed = t.check_flight_input(air, watch)
            self.assertEqual([c.args for c in channel.send.call_args_list], [("probe",), ("buttons",)])
        self.assertTrue(resumed)
        self.assertEqual(frame.z, 1.1)
        self.assertIsNone(watch.slow_start)
        self.assertEqual(watch.attempts, 0)
        self.assertEqual(self.events, [{ord("W")}])

    @patch.object(travel.background, "enabled", True)
    def test_background_still_blocked_or_sliding_sideways_allows_avoidance(self):
        t = self.travel
        air = replace(self.air, motion_ms=1000, mount_speed=0)
        watch = travel.MotionWatch()
        watch.slow_start = air, 0
        t.held = {ord("W")}
        t.next.side_effect = [replace(air, motion_ms=1400), replace(air, motion_ms=1800, x=0.9)]
        with patch.object(travel.background, "channel", held=t.held):
            frame, resumed = t.check_flight_input(air, watch)
        self.assertFalse(resumed)
        self.assertEqual(frame.motion_ms, 1800)

    @patch.object(travel.background, "enabled", True)
    def test_sliding_by_a_blocked_low_vertex_is_not_route_progress(self):
        t = self.travel
        air = replace(self.air, x=-403.5, y=251.9, z=615.5, motion_ms=1000, mount_speed=0)
        route = [XYZ(-399.5,252.5,619.5), XYZ(-403.5,247.5,615.5), XYZ(-406.37,247.1,587.42)]
        path = Path(route, preserve=True, strict=True, vertices=route[1:-1])
        start = path.locate(air, 0)
        watch = travel.MotionWatch()
        watch.slow_start = air, 0
        t.held = {ord("D")}
        t.next.side_effect = [replace(air, motion_ms=1200, x=-402.3),
                              replace(air, motion_ms=1800, x=-403.45)]
        with patch.object(travel.background, "channel", held=t.held):
            _, restored = t.check_flight_input(air, watch, path=path, station=start)
        self.assertFalse(restored)

    @patch.object(travel.background, "enabled", True)
    def test_background_no_device_reset_on_short_dip_or_vertical_move(self):
        t = self.travel
        watch = travel.MotionWatch()
        with patch.object(travel.background, "channel") as channel:
            t.held = {ord("W")}
            self.assertFalse(t.check_flight_input(self.air, watch)[1])
            watch.slow_start = self.air, 0
            t.held = {vk.VK_SPACE}
            self.assertFalse(t.check_flight_input(self.air, watch)[1])
            t.held = {ord("W")}
            with self.assertRaises(travel.RetrySegment):
                t.check_flight_input(replace(self.air, walk_enabled=False), watch)
            channel.send.assert_not_called()

    @patch.object(travel.background, "enabled", True)
    def test_background_pitch_reversal_counts_real_descent(self):
        watch = travel.MotionWatch()
        for now, y in ((0, 106.1), (0.3, 107.6), (0.7, 106.8), (1.3, 106.7)):
            self.assertFalse(watch.stalled_vertical(replace(self.air, y=y), now, True, -1))
        self.assertTrue(watch.stalled_vertical(replace(self.air, y=106.7), 2.1, True, -1))

    def test_live_mount_speed_with_legacy_reader_fallback(self):
        packet = "1\nP\t100\t0\t100\t0\t1920\t1080\tplay\n{}END\t100"
        f = parse(packet.format("RIDE\t9.7\t2.4\n"))
        self.assertEqual((f.mount_speed, f.sprint_duration), (9.7, 2.4))
        for row in ("", "RIDE\tnan\t-1\n", "RIDE\tinvalid\tbad\n"):
            self.assertIsNone(parse(packet.format(row)).mount_speed)

    def test_cruise_is_relative_for_different_mounts(self):
        watch = travel.MotionWatch()
        for mount, speed in enumerate((1.2, 8.77, 10.09, 18.6), 1):
            for i in range(5):
                frame = replace(
                    self.air,
                    mount_entity=mount,
                    mount_speed=speed,
                    z=i * speed * 0.2,
                    motion_ms=i * 200,
                )
                self.assertFalse(watch.slow(frame, 0.2 * i, advancing=True))
            self.assertAlmostEqual(watch.average, speed)
            self.assertTrue(watch.slow(replace(frame, motion_ms=1000), 1, advancing=True))

    def test_remount_same_entity_starts_new_baseline(self):
        watch = travel.MotionWatch()
        for seq, speed in ((1, 10.09), (90, 8.77)):
            for i in range(3):
                f = replace(
                    self.air,
                    mount_entity=10,
                    mount_speed=speed,
                    z=speed * 0.2 * i,
                    motion_ms=i * 200,
                )
                self.assertFalse(watch.slow(f, i * 0.2, advancing=True, ride_seq=seq))
            self.assertAlmostEqual(watch.average, speed)

    def test_remount_and_passive_speed_change(self):
        watch = travel.MotionWatch()
        z = 0
        for i, speed in enumerate([10.09] * 4 + [8.77] * 3 + [10.09] * 10):
            z += speed * 0.2
            f = replace(
                self.air, z=z, motion_ms=i * 200, mount_entity=1 if i < 4 else 2, mount_speed=speed
            )
            self.assertFalse(watch.slow(f, i * 0.2, advancing=True))
            if i == 5:
                self.assertAlmostEqual(watch.average, 8.77)
        self.assertAlmostEqual(watch.average, 10.09)

    def test_uses_mount_speed_for_average_but_actual_coordinates_for_collision(self):
        watch = travel.MotionWatch()
        for i in range(4):
            f = replace(self.air, z=2 * i, motion_ms=i * 200, mount_speed=9.7)
            self.assertFalse(watch.slow(f, i * 0.2, advancing=True))
        self.assertAlmostEqual(watch.average, 9.7)
        self.assertTrue(watch.slow(replace(f, y=114, motion_ms=800), 0.8, advancing=True))
        self.assertAlmostEqual(watch.average, 9.7)

    def test_dash_cooldown_and_partial_windows_do_not_enter_cruise(self):
        watch = travel.MotionWatch()
        z = 0
        for ms, speed, dash in [
            (0, 0, False),
            (200, 10, False),
            (400, 10, False),
            (600, 21.4, True),
            (800, 14, True),
            (1000, 13, False),
            (1200, 10, False),
        ]:
            z += 0.2 * speed
            frame = replace(self.air, z=z, motion_ms=ms)
            self.assertFalse(watch.slow(frame, ms / 1000, advancing=True, boosting=dash))
        self.assertEqual(len(watch.cruise), 3)
        self.assertAlmostEqual(watch.average, 10)

    def test_normal_progress_exits_climb_even_with_stale_boost_speed(self):
        watch = travel.MotionWatch()
        watch.cruise.append(21.4)
        start = replace(self.air, motion_ms=0)
        clear = replace(start, motion_ms=200, z=2, y=101)
        self.travel.next.side_effect = [clear]
        self.assertEqual(self.travel.recover_slow(start, self.spot, watch), clear)
        self.assertFalse(watch.cruise)
        self.assertFalse(self.travel.held)

    def test_small_slowdown_requires_confirmation_and_boost_is_not_cruise(self):
        watch = travel.MotionWatch()
        for i, z in enumerate([0, 2, 4, 9, 11, 12.8, 14.8, 16.6, 18.4, 20.2, 22.0]):
            f = replace(self.air, z=z, motion_ms=200 * i)
            self.assertFalse(watch.slow(f, i, advancing=True, boosting=i == 3))
            if i == 4:
                self.assertAlmostEqual(watch.average, 10)

    def test_first_acceleration_frame_is_not_a_collision(self):
        watch = travel.MotionWatch()
        for i, z in enumerate((0, 0.18, 1.5)):
            self.assertFalse(
                watch.slow(replace(self.air, z=z, motion_ms=i * 200), i, advancing=True)
            )
        self.assertTrue(watch.slow(replace(self.air, z=1.5, motion_ms=600), 3, advancing=True))

    def test_dragon_turn_speed_dips_do_not_trigger_repeated_climbs(self):
        watch = travel.MotionWatch()
        z = 0
        for i, speed in enumerate([0, 8.5, 8.4, 7.4, 7.3, 8.5, 8.3, 7.5, 7.4, 8.5, 8.4, 8.4]):
            z += speed * 0.2
            f = replace(self.air, z=z, motion_ms=200 * i)
            self.assertFalse(watch.slow(f, i, advancing=True))
        self.assertTrue(watch.slow(replace(f, motion_ms=2400), 12, advancing=True))

    def test_small_position_jitter_alone_does_not_start_climbing(self):
        watch = travel.MotionWatch()
        for i in range(50):
            z = 1.7 * i + (0.04, 0.01, -0.03, -0.04, 0.02)[i % 5]
            f = replace(self.air, z=z, motion_ms=200 * i)
            self.assertFalse(watch.slow(f, i, advancing=True))

    def test_mountain_keeps_climbing_until_xz_progress_on_direct_and_recorded_routes(self):
        for recorded in (False, True):
            with self.subTest(recorded=recorded):
                self.events.clear()
                # A normal cruise with Shift ready, outside its cooldown.
                start = replace(self.air, motion_ms=0, boost_ready=True)
                frames = [replace(start, z=i * 2, motion_ms=200 * i) for i in (1, 2, 3)]
                # At the cliff the player slows to 3 m/s and then only gains height.
                frames.append(replace(start, z=6.6, motion_ms=800))
                frames.extend(
                    replace(start, z=6.6, y=100 + i, motion_ms=800 + 200 * i) for i in range(1, 31)
                )
                frames.extend(
                    replace(start, z=z, y=131, motion_ms=7000 + i * 200)
                    for i, z in enumerate([8.6, 10.6, 12.6, 14.6, 16.6, 18.6, 20])
                )
                snapshots = []

                def step(f, snapshots=snapshots, frames=frames):
                    snapshots.append((f.motion_ms, self.travel.held.copy()))
                    return frames.pop(0)

                self.travel.next.side_effect = step
                if recorded:
                    route = Route(1, [Point(0, 100, 0, True), Point(0, 100, 20, True)])
                    end = self.travel.replay(route, start)
                else:
                    end = self.travel.approach(start, self.spot, keep_mount=True)
                self.assertLessEqual(abs(end.z - 20), 2.8)
                climb = [(ms, keys) for ms, keys in snapshots if ms >= 800 and vk.VK_SPACE in keys]
                self.assertEqual([ms for ms, _ in climb], list(range(800, 7000, 200)))
                self.assertTrue(all(keys == {ord("W"), vk.VK_SPACE} for _, keys in climb))
                self.assertFalse(any(vk.VK_CONTROL in keys for keys in self.events))
                self.assertFalse(self.travel.held)

    def test_cancel_during_sustained_climb_releases_both_keys(self):
        self.travel.next.side_effect = [replace(self.air, y=117), RuntimeError("Esc")]
        with self.assertRaisesRegex(RuntimeError, "Esc"):
            self.travel.recover_slow(self.air, self.spot, travel.MotionWatch())
        self.assertFalse(self.travel.held)

    def test_no_vertical_progress_still_uses_bounded_fallback(self):
        watch = travel.MotionWatch()
        self.travel.next.return_value = self.air
        with patch("travel.time.monotonic", side_effect=(i * 0.2 for i in range(80))):
            self.travel.recover_slow(self.air, self.spot, watch)
        self.assertEqual(watch.attempts, 1)
        self.assertIn({ord("S"), vk.VK_SPACE}, self.events)
        self.assertFalse(self.travel.held)

    def test_back_climb_returns_past_logged_obstruction_on_both_routes(self):
        for recorded in (False, True):
            with self.subTest(recorded=recorded):
                self.simulate_overhang(recorded)

    def test_low_vertex_stall_backs_down_and_returns_below_ledge(self):
        for recorded in (False, True):
            with self.subTest(recorded=recorded):
                self.events.clear()
                self.travel.next.reset_mock()
                goal = replace(self.spot, y=90)

                def step(f):
                    self.assertLess(self.travel.next.call_count, 70)
                    keys = self.travel.held
                    z, y = f.z, f.y
                    if ord("S") in keys:
                        self.assertIn(vk.VK_CONTROL, keys)
                        z -= 1
                    if vk.VK_CONTROL in keys and (z <= -3 or y <= 95):
                        y -= 1
                    if ord("W") in keys and y <= 95:
                        z += 1.5
                    return replace(f, z=z, y=y, seq=f.seq + 1)

                self.travel.next.side_effect = step
                with patch("travel.time.monotonic", side_effect=lambda: self.travel.next.call_count / 5):
                    if recorded:
                        route = Route(1, [Point(0, 100, 0, True), Point(0, 90, 20, True)])
                        end = self.travel.replay(route, self.air)
                    else:
                        end = self.travel.approach(self.air, goal, keep_mount=True)
                self.assertLessEqual(goal.dist(end), 2.8)
                self.assertIn({ord("W"), vk.VK_CONTROL}, self.events)
                self.assertIn({ord("S"), vk.VK_CONTROL}, self.events)
                self.assertIn({vk.VK_CONTROL}, self.events)
                descent = self.events.index({ord("W"), vk.VK_CONTROL})
                climb = self.events.index({ord("W"), vk.VK_SPACE})
                retreat = self.events.index({ord("S"), vk.VK_CONTROL})
                self.assertLess(descent, climb)
                self.assertLess(climb, retreat)
                self.assertFalse(self.travel.held)

    def test_unending_vertical_motion_cannot_consume_whole_station_deadline(self):
        self.travel.next.side_effect = lambda f: replace(f, y=f.y + 0.6)
        with (
            patch("travel.time.monotonic", side_effect=(i * 0.2 for i in range(100))),
            self.assertRaisesRegex(travel.RetrySegment, "秒仍未通过"),
        ):
            self.travel.recover_slow(self.air, self.spot, travel.MotionWatch())
        self.assertFalse(self.travel.held)

    def test_recovery_does_not_descend_into_protected_area(self):
        self.travel.zones = (Zone(0, 70, 0),)
        with self.assertRaisesRegex(travel.RetrySegment, "BOSS"):
            self.travel.recover_slow(self.air, replace(self.spot, y=80), travel.MotionWatch())
        self.assertFalse(self.travel.held)
        self.travel.next.assert_not_called()

    def simulate_overhang(self, recorded):
        # Recreate the fifth stop's blocked position and a lip above the player.
        start = replace(self.air, x=208.5, y=150, z=-396.3, forward=(0, 0, -1))
        self.events.clear()
        clock = 0
        goal = replace(self.spot, x=start.x, y=start.y, z=start.z - 31.4)
        self.travel.direct_system_leg = not recorded
        returned = False

        def step(f, origin=start):
            nonlocal clock, returned
            clock += 0.2
            self.assertLess(clock, 15)
            keys = self.travel.held
            y, z = f.y, f.z
            if ord("S") in keys:
                self.assertIn(vk.VK_SPACE, keys)
                z += 1
            if vk.VK_SPACE in keys and (z >= origin.z + 3 or y >= origin.y + 5):
                y += 1
            if ord("W") in keys and (z > origin.z + 0.1 or y >= origin.y + 5):
                if z >= origin.z:
                    self.assertIn(vk.VK_SPACE, keys)
                    self.assertGreaterEqual(y, origin.y + 5)
                z -= 1.5
                returned = True
            return replace(f, seq=f.seq + 1, y=y, z=z)

        self.travel.next.side_effect = step
        with patch("travel.time.monotonic", side_effect=lambda: clock):
            if recorded:
                route = Route(
                    1,
                    [
                        Point(start.x, start.y, start.z, True),
                        Point(goal.x, goal.y, goal.z, True),
                    ],
                )
                end = self.travel.replay(route, start)
            else:
                end = self.travel.approach(start, goal, keep_mount=True)
        self.assertTrue(returned)
        self.assertLessEqual(goal.dist(end), 2.8)
        self.assertIn({ord("S"), vk.VK_SPACE}, self.events)
        self.assertIn({vk.VK_SPACE}, self.events)
        self.assertTrue(all(k <= {ord("W"), ord("S"), vk.VK_SPACE} for k in self.events))
        self.assertFalse(self.travel.held)

    def test_back_climb_uses_opposite_of_actual_heading(self):
        raised = replace(self.air, x=-3, y=107)
        self.travel.next.side_effect = [raised]
        self.travel.recover_slow(self.air, XYZ(20, 100, 0), travel.MotionWatch(), vertical=True)
        self.assertIn({ord("A"), vk.VK_SPACE}, self.events)
        self.assertFalse(self.travel.held)

    def test_second_back_climb_creates_more_room_before_return(self):
        watch = travel.MotionWatch()
        watch.attempts = 1
        self.travel.next.side_effect = [
            replace(self.air, z=-5),
            replace(self.air, z=-8, y=101),
            replace(self.air, z=-8, y=110),
        ]
        self.travel.recover_slow(self.air, self.spot, watch, vertical=True)
        self.assertEqual(
            [k for k in self.events if k],
            [{ord("S"), vk.VK_SPACE}, {ord("S"), vk.VK_SPACE}, {vk.VK_SPACE}],
        )
        self.assertEqual(watch.attempts, 0)
        self.assertFalse(self.travel.held)

    def test_boss_behind_prevents_backtracking_at_low_altitude(self):
        with patch("boss_avoid.zones_for", return_value=(Zone(0, 100, -15),)):
            self.travel.next.side_effect = [replace(self.air, y=107)]
            self.travel.recover_slow(self.air, self.spot, travel.MotionWatch(), vertical=True)
        self.assertEqual([k for k in self.events if k], [{vk.VK_SPACE}])

    def test_escape_releases_both_keys_while_reversing(self):
        self.travel.next.side_effect = RuntimeError("Esc")
        with self.assertRaisesRegex(RuntimeError, "Esc"):
            self.travel.recover_slow(self.air, self.spot, travel.MotionWatch(), vertical=True)
        self.assertIn({ord("S"), vk.VK_SPACE}, self.events)
        self.assertFalse(self.travel.held)

    def test_transfer_takeoff_releases_space_at_three_metres(self):
        raised = replace(self.air, y=self.air.y + 3)
        self.travel.next.side_effect = [replace(self.air, y=self.air.y + 2.9), raised]
        self.assertEqual(self.travel.lift_off(self.air), raised)
        self.assertFalse(self.travel.held)

    def test_mounted_transfer_lifts_even_when_station_is_only_9_7m_away(self):
        self.travel.departure = True
        self.travel.spot = replace(self.spot, z=9.7)
        self.driver.wait.return_value = self.air
        raised = replace(self.air, y=103)
        self.travel.next.side_effect = [raised]
        with patch.object(self.travel, "approach", return_value=raised) as go, patch.object(self.travel, "report"):
            self.travel.navigate()
        go.assert_called_once_with(raised, self.travel.spot, keep_mount=True)
        self.assertEqual(self.events, [{vk.VK_SPACE}, set()])

    def test_strict_direct_arrival_requires_height_in_both_directions(self):
        self.travel.strict = True
        for offset, key in ((6, vk.VK_CONTROL), (-6, vk.VK_SPACE)):
            self.events.clear()
            high_or_low = replace(self.air, z=20, y=100 + offset)
            corrected = replace(high_or_low, y=100 + offset / 4)
            self.travel.next.side_effect = [replace(self.air, z=5), replace(self.air, z=11), high_or_low, corrected]
            self.assertEqual(self.travel.approach(self.air, self.spot, keep_mount=True), corrected)
            self.assertEqual(self.events[-2:], [{key}, set()])

    def test_strict_follows_downhill_and_preserves_vertical_turn(self):
        self.travel.strict = True
        # The last sample is 3 m below the goal. Require a correction here.
        self.travel.strict_height = 2.0
        route = safe_route.Flight([XYZ(0, 100, 0), XYZ(0, 94, 10), XYZ(0, 100, 20)], False, edited=True)
        turn = replace(self.air, z=10)
        end = replace(self.air, z=20)
        self.travel.next.side_effect = [
            replace(self.air, z=5, y=97), turn, replace(turn, y=94), replace(turn, z=15, y=97), end,
        ]
        self.assertEqual(self.travel.replay(route, self.air), end)
        self.assertIn({vk.VK_CONTROL}, self.events)
        self.assertTrue(any(vk.VK_SPACE in keys for keys in self.events))

    def test_strict_cannot_skip_a_straight_edited_vertex_from_above(self):
        points = [XYZ(0, 100, z) for z in (0, 5, 15)]
        path = Path(points, strict=True, preserve=True, edited=True, vertices=points[1:2],
                    strict_height=2.0)
        station = path.locate(replace(self.air, z=6, y=103), 0)
        self.assertLess(station, path.marks[1])
        corrected = replace(self.air, z=6, y=101.5)
        self.assertGreaterEqual(path.locate(corrected, station), path.marks[1])

    def test_strict_height_boundary_is_inclusive(self):
        points = [XYZ(0, 100, z) for z in (0, 5, 15)]
        path = Path(points, strict=True, preserve=True, edited=True, vertices=points[1:2],
                    strict_height=3.0)
        for offset in (-3.0, 3.0):
            f = replace(self.air, z=6, y=100 + offset)
            self.assertGreaterEqual(path.locate(f, 0), path.marks[1])
        self.assertLess(path.locate(replace(self.air, z=6, y=103.1), 0), path.marks[1])

    def test_blocked_transfer_takeoff_rises_after_backing_away(self):
        raised = replace(self.air, z=-4, y=107)
        clock = 0

        def step(f):
            nonlocal clock
            clock += 0.2
            return raised if ord("S") in self.travel.held else f

        self.travel.next.side_effect = step
        with patch("travel.time.monotonic", side_effect=lambda: clock):
            self.assertEqual(self.travel.lift_off(self.air), raised)
        self.assertIn({ord("S"), vk.VK_SPACE}, self.events)
        self.assertFalse(self.travel.held)

    def test_boost_arrival_on_final_edge_does_not_fly_back(self):
        route = Route(1, [Point(0, 100, 0, True), Point(0, 100, 20, True)])
        end = replace(self.air, y=155, z=20)
        self.travel.next.side_effect = [end]
        self.assertEqual(self.travel.replay(route, self.air), end)
        self.driver.pause.assert_not_called()
        self.assertEqual(self.events, [{ord("W")}, set()])

    def test_horizontal_stall_climbs_forward_without_descending_after_recovery(self):
        route = Route(1, [Point(0, 100, 0, True), Point(0, 100, 20, True)])
        high = replace(self.air, y=108)
        end = replace(high, z=20)
        frames = iter([self.air] * 3 + [replace(high, z=z) for z in (2, 7, 14)] + [end])
        clock = 0

        def advance(_):
            nonlocal clock
            clock += 0.5
            return next(frames)

        self.travel.next.side_effect = advance
        with patch("travel.time.monotonic", side_effect=lambda: clock):
            self.assertEqual(self.travel.replay(route, self.air), end)
        self.assertIn({ord("W"), vk.VK_SPACE}, self.events)
        self.assertTrue(all(vk.VK_CONTROL not in keys for keys in self.events))

    def test_recovery_keeps_climbs_and_turns_after_the_obstruction(self):
        pts = [XYZ(0, 100, 0), XYZ(0, 100, 12), XYZ(0.5, 100, 18), XYZ(0, 115, 24), XYZ(0, 80, 33)]
        path = Path(pts, preserve=True)
        launch, _ = travel.takeoff_path(path, 0, 106)
        self.assertIn(pts[2], launch.points)
        adjusted = travel.cruise_path(launch, 109, 5)
        self.assertEqual(adjusted.points[0], XYZ(0, 109, launch.at(5).z))
        self.assertIn(XYZ(0.5, 109, 18), adjusted.points)
        self.assertEqual(adjusted.end, XYZ(0, 115, 33))
        self.assertEqual(path.points, pts)

    def test_excess_height_at_sharp_turn_does_not_stall_or_cut_the_corner(self):
        path = travel.cruise_path(Path([XYZ(0, 100, 0), XYZ(0, 100, 8), XYZ(10, 100, 8)]), 100)
        before = XYZ(0, 127, 5)
        s = path.locate(before, 0)
        self.assertEqual(path.target(before, s, True)[0], XYZ(0, 100, 8))
        overshoot = XYZ(0, 127, 11)
        s = path.locate(overshoot, s)
        self.assertLess(s, 8)
        self.assertEqual(path.target(overshoot, s, True)[0], XYZ(0, 100, 8))
        at = XYZ(0, 127, 8)
        self.assertEqual(path.locate(at, s), 8)
        self.assertGreater(path.target(at, 8, True)[0].x, 0)

    def test_do_not_accelerate_through_shallow_tangent(self):
        pts = [XYZ(0, 0, 0), XYZ(0, 0, 26), XYZ(10, 0, 55)]
        self.assertAlmostEqual(Path(pts, preserve=True).straight(0), 26)

    def test_recording_simplified_before_diversion_keeps_every_protected_bend(self):
        z = Zone(0, 100, 0)
        start = XYZ(-90, 100, 0)
        stop = replace(self.spot, x=90, z=0)
        recorded = [Point(x, 100, 0, True) for x in range(-80, 91, 2)]
        track = Route(1, recorded.copy())
        with (
            patch.object(safe_route, "zones_for", return_value=(z,)),
            patch.object(safe_route, "unsafe", return_value=False),
        ):
            _, samples = next(safe_route.legs([stop], {1: start}, {1: track}))
            shown = safe_route.preview([stop], {1: start}, {1: track}, None)[1]
            plan = safe_route.flight(start, samples, 100, True)
        self.assertEqual(track.points, recorded)
        self.assertEqual(shown, plan.points)
        self.assertLess(len(samples), len(recorded))
        self.assertTrue(plan.preserve)
        self.assertGreater(len(shown), 3)
        self.assertTrue(all(not crosses(a, b, z) for a, b in pairwise(shown)))

    def test_high_crossing_uses_only_existing_altitude(self):
        zone = Zone(0, 100, 0)
        start = XYZ(-60, 145, 0)
        end = XYZ(60, 100, 0)
        with patch.object(safe_route, "zones_for", return_value=(zone,)):
            path = safe_route.guide([start, end], 100)
            high = safe_route.flight(XYZ(-60, 210, 0), [start, end], 100, False)
        self.assertIsNone(high)
        self.assertLessEqual(max(p.y for p in path), start.y)
        self.assertTrue(all(p.z == 0 for p in path))
        self.assertTrue(all(not crosses(a, b, zone) for a, b in pairwise(path)))

    def test_related_boss_is_exempt_in_preview_and_actual_flight(self):
        boss = BOSSES[1001002]
        start = XYZ(boss.x - 70, boss.y, boss.z)
        end = replace(self.spot, x=boss.x + 70, y=boss.y, z=boss.z)
        related = replace(end, pet=500057)
        origins = {1: start}
        direct = safe_route.preview([related], origins, {}, None)[1]
        self.assertEqual(len(direct), 2)
        self.assertIsNone(safe_route.flight(start, direct, 100, True, related.pet))
        other = safe_route.preview([end], origins, {}, None)[1]
        self.assertGreater(len(other), 2)
        self.assertEqual(
            safe_route.preview([related], origins, {}, None, include_boss=False)[1], other
        )
        self.assertEqual(safe_route.flight(start, direct, 100, True, end.pet).points, other)
        self.assertEqual(safe_route.flight(start, direct, 100, True).points, other)
        inside = replace(related, x=boss.x)
        self.assertEqual(len(safe_route.preview([inside], origins, {}, None)[1]), 2)
        with self.assertRaisesRegex(Blocked, "绕开其他 BOSS"):
            safe_route.preview([inside], origins, {}, None, include_boss=False)
        with self.assertRaisesRegex(Blocked, "绕开其他 BOSS"):
            safe_route.preview([replace(inside, pet=end.pet)], origins, {}, None)

    def test_sweep_worker_all_combinations_of_avoidance_and_boss_inclusion(self):
        import tracker

        boss = BOSSES[1001002]
        start = replace(
            self.air,
            x=boss.x - 70,
            y=boss.y,
            z=boss.z,
            groups_ready=True,
            groups={2: (3, "0", "L")},
        )
        departing = replace(start, groups={2: (3, "1", "L")})
        for include in (True, False):
            for avoid in (True, False):
                for pet in (500057, 500001):  # 猪古力 is the youngest form of 铁鬃霸主.
                    goal = replace(self.spot, pet=pet, x=boss.x + 70, y=boss.y, z=boss.z)
                    with (
                        self.subTest(include=include, avoid=avoid, pet=pet),
                        patch.object(tracker, "spawn_groups", return_value={1: goal}),
                        patch.object(
                            tracker.rotation, "load", return_value=tracker.rotation.DEFAULT
                        ),
                        patch.object(tracker.rotation, "blocker", return_value=""),
                        patch.object(tracker.catch_rules, "load", return_value=[]),
                        patch.object(tracker, "log"),
                        patch.object(tracker, "Travel") as travel_class,
                        patch.object(safe_route, "flight", wraps=safe_route.flight) as flight,
                    ):
                        self.driver.wait.side_effect = chain([departing], repeat(start))
                        tracker.Driver.run_sweep(
                            self.driver,
                            [1],
                            pet,
                            [1],
                            1000001,
                            [1000001],
                            avoid_boss=avoid,
                            include_boss=include,
                        )
                        flight.assert_not_called()
                        mover = travel_class.return_value
                        mover.run.assert_called_once_with()
                        if avoid:
                            self.assertEqual(mover.zones, tracker.zones_for(start.world, pet if include else None))
                        else:
                            self.assertNotIn("zones", vars(mover))

    def test_low_detour_retains_terrain_clearance(self):
        with patch.object(safe_route, "zones_for", return_value=(Zone(0, 100, 0),)):
            pts = safe_route.guide([XYZ(-60, 100, 0), XYZ(60, 102, 0)], 100)
        self.assertGreaterEqual(max(p.y for p in pts), 112)
        self.assertEqual(pts[-1], XYZ(60, 102, 0))
