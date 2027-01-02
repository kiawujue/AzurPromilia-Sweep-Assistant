"""Offline tests. All game input paths are replaced by local fakes."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import win32con as vk
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QCheckBox

import catch_rules as r
import catching as c
import model
import tracker
from catch_page import CatchPage, Targets
from test_combat import Sim, state

COMMON = 1000001
ODD = 1000002
FANCY = 1000007
DRAGON = 500206
FIRST = c.Target(94134, DRAGON, 0, 4500170, 5086, 0, 0, 0.0, 0.0, 3.0, 1.0, -0.4, 5.0)
SHINY = replace(FIRST, entity=94135, rarity=2, slot=1)
SPOT = model.Spot(100, DRAGON, "驮驮龙", "w", 1, 0, 0, 3, object_id=4500170, group_id=5086)
SITE = replace(SPOT, capacity=2)
PAIR = replace(SITE, members=(SITE, replace(SITE, slot=1)))
STOCK = {i: 0 for i in r.NAMES} | {COMMON: 1, ODD: 3, r.RAINBOW: 1}


def scan(*mobs, card=COMMON, aimed=94134, stock=None, ms=1000):
    stock = STOCK if stock is None else stock
    return c.Scan(
        ms,
        100,
        101,
        1,
        card,
        aimed,
        1,
        0,
        tuple(k for k, n in stock.items() if n),
        94.1,
        stock.copy(),
        {m.entity: m for m in mobs},
    )


class CaptureTests(TestCase):
    def setUp(self):
        self.f = replace(
            state(),
            x=0,
            y=0,
            z=0,
            in_battle=True,
            locked=0,
            cards=STOCK.copy(),
            groups={4500170: (5086, "10", "L")},
        )
        self.rule = r.Rule(tuple((DRAGON, k) for k in range(6)), rainbow=True, enabled=True)
        self.driver = Mock(spot=PAIR)
        # Exercise the fallback label reader when the main page is unavailable.
        self.driver.current_page.return_value = ""
        self.options = r.active([self.rule])
        self.runner = c.Catcher(self.driver, self.options, Mock())
        self.runner.inputs = Mock()

    def test_continuous_capture_times_out_even_during_repeated_defense(self):
        sim = Sim(self.f)
        self.runner.pending = Mock(return_value=True)
        self.runner.guard_attack = Mock(return_value=True)
        self.runner.throw = Mock()

        def sample():
            sim.sleep(4)
            self.assertLess(sim.t, 65)
            return self.f, scan(FIRST, ms=int(sim.t * 1000))

        self.runner.sample = sample
        with (patch.object(c, "time", sim), patch.object(c, "Watch"),
              self.assertRaisesRegex(c.CaptureTimeout, "60 秒")):
            self.runner.run(None)
        self.assertGreaterEqual(sim.t, 60)
        self.runner.throw.assert_not_called()
        self.runner.inputs.clear.assert_called()
        self.assertFalse(self.runner.completed)

    def test_throw_waits_for_fresh_stationary_positions_after_coasting(self):
        target = replace(FIRST, side=0, up=0, screen_offset=0)
        for mount, axis in ((0, "x"), (6, "z"), (6, "y")):
            with self.subTest(mount=mount, axis=axis):
                runner = c.Catcher(self.driver, self.options, Mock())
                runner.riding = bool(mount)
                runner.inputs = Sim(self.f)
                runner.steer_walk({ord("W")})
                # Aim is valid throughout. Repeated motion stamps and continued
                # coasting after releasing W must not satisfy the still interval.
                samples = [(1000, .6), (1060, .5), (1120, .4), (1180, .2),
                           (1240, 0), (1240, 0), (1300, 0), (1360, 0)]
                runner.sample = Mock(side_effect=[
                    (replace(self.f, mount=mount, motion_ms=ms, **{axis: pos}),
                     scan(target, ms=1000 + i * 60))
                    for i, (ms, pos) in enumerate(samples)
                ])
                runner.throw = Mock(side_effect=StopIteration)
                with patch.object(c, "time", runner.inputs), self.assertRaises(StopIteration):
                    runner.capture_all()
                self.assertFalse(runner.inputs.held)
                runner.throw.assert_called_once()
                self.assertEqual(runner.sample.call_count, len(samples))

    def test_throw_rejects_moving_mount_airborne_walker_and_stale_motion(self):
        watch = c.ThrowStability()
        mount = replace(self.f, mount=6, mount_speed=2.)
        for t in (1000, 1120, 1240):
            self.assertFalse(watch.observe(replace(mount, motion_ms=t), t, False))
        stopped = replace(mount, mount_speed=0., motion_ms=1300)
        for t in (1300, 1360, 1420, 1480):
            self.assertFalse(watch.observe(stopped, t, False))
        self.assertFalse(watch.observe(replace(stopped, motion_ms=1600), 1600, False))
        self.assertTrue(watch.observe(replace(stopped, motion_ms=1720), 1720, False))
        for t in (1780, 1900):
            self.assertFalse(watch.observe(replace(self.f, grounded=False, motion_ms=t), t, False))

    def test_station_return_uses_only_horizontal_distance_and_stops_at_six(self):
        for mount in (0, 6):
            with self.subTest(mount=mount):
                runner = c.Catcher(self.driver, self.options, Mock())
                runner.riding = bool(mount)
                runner.walk = Mock()
                frame = replace(self.f, mount=mount, x=12, z=PAIR.z, y=80)
                s = scan(FIRST)
                self.assertFalse(runner.return_to_anchor(frame, s, 0, None))
                runner.walk.assert_not_called()
                self.assertTrue(runner.return_to_anchor(replace(frame, x=10, z=PAIR.z+7), s, .1, None))
                self.assertTrue(runner.return_to_anchor(replace(frame, x=8), s, .2, None))
                self.assertFalse(runner.return_to_anchor(replace(frame, x=6), s, .3, None))
                self.assertFalse(runner.returning)
                self.assertEqual(runner.walk.call_count, 2)

    def test_aimed_mounted_capture_returns_before_descent_or_throw_beyond_twelve(self):
        runner = self.runner
        runner.riding = True
        runner.walk = Mock()
        runner.throw = Mock()
        runner.lower_for_aim = Mock(return_value=False)
        target = replace(FIRST, x=11, side=0, up=0)
        runner.sample = Mock(side_effect=[
            (replace(self.f, mount=6, x=x, y=4, z=PAIR.z), scan(target, ms=ms))
            for x, ms in [(12.01, 1000), (11, 1120), (7, 1240)]
        ])
        with patch.object(c, "time", Sim(self.f)), self.assertRaises(StopIteration):
            runner.capture_all()
        self.assertEqual(runner.walk.call_count, 3)
        self.assertTrue(all(call.kwargs["returning"] for call in runner.walk.call_args_list))
        runner.lower_for_aim.assert_not_called()
        runner.throw.assert_not_called()

    def test_split_capture_switches_back_to_original_group_before_chasing(self):
        # 6100087: the two approaches are 36.2 m apart. On switching back
        # the live actor is 18.5 m from the rider, inside the original group.
        part = PAIR.sites[0]
        group = replace(PAIR, members=(part, replace(PAIR.sites[1], x=36.2)))
        runner = c.Catcher(Mock(spot=part), self.options, Mock(), monitor=True, station=group)
        runner.riding = True
        runner.inputs = Sim(self.f)
        runner.inputs.turn = Mock()
        runner.walk = Mock()
        runner.throw = Mock(side_effect=StopIteration)
        original = replace(FIRST, entity=107737, side=0, up=0)
        remote = replace(original, slot=1, entity=107744, x=36.2)
        busy = replace(original, busy=1)
        back = replace(original, x=11.7)
        runner.sample = Mock(side_effect=[
            (replace(self.f, x=x, z=part.z, mount=6, motion_ms=ms,
                     groups={FIRST.obj: (FIRST.group, mask, "L")}, attackers={remote.entity}),
             scan(*actors, aimed=aimed, ms=ms))
            for ms, x, actors, mask, aimed in (
                (1000, 0, (busy, remote), "11", 0),
                (1100, 30.3, (busy, remote), "11", 0),
                (1200, 30.2, (back,), "10", 0),
                (1300, 19, (back,), "10", 0),
                (1400, 5.8, (back,), "10", back.entity),
                (1520, 5.8, (back,), "10", back.entity),
            )
        ])
        with patch.object(c, "time", runner.inputs), self.assertRaises(StopIteration):
            runner.capture_all()
        self.assertEqual([call.args[1].x for call in runner.walk.call_args_list], [36.2, 0, 0])
        self.assertIs(runner.anchor, part)
        self.assertFalse(runner.returning)
        runner.throw.assert_called_once()

    def test_near_ordinary_retry_precedes_distant_ordinary_but_keeps_local_rotation(self):
        runner = c.Catcher(self.driver, self.options, Mock(), monitor=True)
        other = replace(FIRST, entity=2, slot=1, z=25)
        runner.retry_shots[FIRST.entity] = c.Throw(FIRST, COMMON, 0)
        self.assertEqual(runner.select(self.f, scan(FIRST, other))[0], FIRST)
        near = replace(other, z=8)
        self.assertEqual(runner.select(self.f, scan(FIRST, near))[0], near)
        rare = replace(other, rarity=2)
        self.assertEqual(runner.select(self.f, scan(FIRST, rare))[0], rare)

    def test_approach_brakes_outward_but_permits_travel_towards_the_station(self):
        runner = self.runner
        runner.riding = True
        fast = replace(self.f, x=8, z=PAIR.z, mount=6, mount_speed=10.)
        outward = replace(FIRST, x=24)
        inward = replace(FIRST, x=-8)
        self.assertEqual(runner.approach_distance(fast, outward), 0.)
        self.assertGreater(runner.approach_distance(replace(fast, mount_speed=0), outward), 0.)
        edge = replace(fast, x=11.9, mount_speed=0)
        self.assertEqual(runner.approach_distance(edge, outward), 0.)
        self.assertGreater(runner.approach_distance(edge, inward), 12.)

    def test_edge_holds_station_and_requires_game_lock_to_throw(self):
        runner = self.runner
        runner.riding = True
        runner.walk = Mock()
        runner.throw = Mock(side_effect=StopIteration)
        frame = replace(self.f, x=11, z=PAIR.z, mount=6, mount_speed=0.)
        target = replace(FIRST, x=25, side=0, up=0)
        runner.sample = Mock(side_effect=[
            (replace(frame, motion_ms=ms), replace(scan(target, ms=ms, aimed=aimed), active=active))
            for ms, active, aimed in [(1000, 0, 0), (1120, 0, 0), (1180, 1, 0),
                                      (1240, 1, FIRST.entity), (1300, 1, FIRST.entity)]
        ])
        with patch.object(c, "time", Sim(self.f)), self.assertRaises(StopIteration):
            runner.capture_all()
        runner.walk.assert_not_called()
        self.driver.key.assert_called_once_with(ord("G"))
        self.assertEqual(runner.sample.call_count, 5)
        runner.throw.assert_called_once()

    def test_long_mounted_approach_releases_forward_before_auto_flight(self):
        runner = self.runner
        runner.riding = True
        clock = runner.inputs = Sim(self.f)
        forward = {ord("W")}
        with patch.object(c, "time", clock):
            for t, held in [(0, True), (2.45, True), (2.5, False), (2.55, False),
                            (2.61, False), (2.66, True)]:
                clock.t = t
                runner.steer_walk(forward)
                self.assertEqual(clock.held, forward if held else set())
        self.assertEqual(clock.down, [ord("W"), ord("W")])

    def test_mounted_aim_lowers_to_live_actor_then_waits_for_a_fresh_aim(self):
        runner = self.runner
        runner.can_ride = True
        clock = runner.inputs = Sim(self.f)
        target = replace(FIRST, side=0, up=0, y=3, z=7)
        steps = iter([(10, False), (5, False), (4.2, False), (3.7, False),
                      (3.6, False), (3.6, False), (3.6, True), (3.6, True)])
        actions = []

        def sample():
            y, active = next(steps)
            clock.sleep(.09)
            f = replace(self.f, mount=6, y=y+2, mount_feet=(0, y, 0), mount_floor=False)
            return f, replace(scan(target, ms=round(clock.t*1000)), active=active)

        def record(action):
            self.assertFalse(clock.held)
            actions.append((action, clock.t))

        runner.sample = sample
        self.driver.key.side_effect = record
        runner.throw = lambda: record("throw")
        with patch.object(c, "time", clock), self.assertRaises(StopIteration):
            runner.run(None, mounted=True)
        self.assertEqual(clock.down, [vk.VK_CONTROL])
        self.assertEqual(len(clock.released), 1)
        self.assertEqual(clock.released[0][0], vk.VK_CONTROL)
        self.assertEqual([a for a, _ in actions], [ord("G"), "throw"])
        self.assertGreaterEqual(actions[0][1] - clock.released[0][1], .15)

    def test_descent_stops_on_floor_or_stall_and_does_not_repeat(self):
        for floor in (False, True):
            with self.subTest(floor=floor):
                runner = self.runner
                clock = runner.inputs = Sim(self.f)
                high = replace(self.f, mount=6, y=8, mount_floor=False)
                s = replace(scan(FIRST), active=False)
                state = c.AimDescent()
                self.assertTrue(runner.lower_for_aim(high, s, FIRST, 0, state))
                self.assertEqual(clock.held, {vk.VK_CONTROL})
                stopped = replace(high, mount_floor=floor)
                now = .05 if floor else .85
                self.assertTrue(runner.lower_for_aim(stopped, s, FIRST, now, state))
                self.assertFalse(clock.held)
                self.assertFalse(runner.lower_for_aim(stopped, s, FIRST, now+.2, state))
                self.assertEqual(clock.down, [vk.VK_CONTROL])

    def test_descent_after_switch_waits_for_outstanding_card_and_exits_aim(self):
        high = replace(self.f, mount=6, y=7, mount_floor=False)
        runner = self.runner
        runner.close_mode = Mock()
        runner.inputs = Sim(high)
        state = c.AimDescent()
        still = replace(FIRST, y=6)
        self.assertFalse(runner.lower_for_aim(high, scan(still), still, 0, state))
        runner.pending_throws[still.entity] = c.Throw(still, COMMON, 0)
        self.assertTrue(runner.lower_for_aim(high, scan(SHINY), SHINY, .1, state))
        runner.close_mode.assert_not_called()
        runner.pending_throws[still.entity].busy_at = .15
        self.assertTrue(runner.lower_for_aim(high, scan(SHINY), SHINY, .2, state))
        runner.close_mode.assert_called_once()
        self.assertFalse(runner.inputs.held)
        self.assertTrue(runner.lower_for_aim(high, replace(scan(SHINY), active=False), SHINY, .6, state))
        self.assertEqual(runner.inputs.held, {vk.VK_CONTROL})

    def test_directly_above_target_descends_before_first_miss_and_respects_exclusions(self):
        runner = self.runner
        runner.riding = True
        runner.inputs = Sim(self.f)
        frame = replace(self.f, mount=6, forward=(0, 0, 1))
        target = replace(FIRST, z=0, y=-6)
        sample = replace(scan(target), active=False, aimed=0)
        with patch.object(c.boss_avoid, "zones_for", return_value=()):
            self.assertTrue(runner.lower_for_aim(frame, sample, target, 0, c.AimDescent()))
            self.assertEqual(runner.inputs.held, {vk.VK_CONTROL})
        runner.stop_walk()
        runner.misses[target.entity] = 5
        descent = c.AimDescent()
        with patch.object(c.boss_avoid, "zones_for", return_value=(c.boss_avoid.Zone(0, -6, 0),)):
            self.assertTrue(runner.lower_for_aim(frame, sample, target, 1, descent))
            self.assertFalse(runner.lower_for_aim(frame, sample, target, 1.2, descent))
            self.assertTrue(runner.move_after_misses(frame, sample, target, 1.2, None))
            self.assertFalse(runner.inputs.held)
            self.assertEqual(runner.inputs.down, [vk.VK_CONTROL])

    def test_losing_mount_during_descent_releases_ctrl_without_throwing(self):
        runner = self.runner
        runner.can_ride = True
        clock = runner.inputs = Sim(self.f)
        sample = replace(scan(FIRST), active=False, aimed=0)
        runner.sample = Mock(side_effect=[(replace(self.f, mount=6, y=8), sample), (self.f, sample)])
        runner.throw = Mock()
        with patch.object(c, "time", clock), self.assertRaises(c.RetrySegment):
            runner.run(None, mounted=True)
        self.assertEqual(clock.down, [vk.VK_CONTROL])
        self.assertFalse(clock.held)
        self.driver.key.assert_not_called()
        runner.throw.assert_not_called()

    def test_fifth_miss_repositions_by_height_and_distance(self):
        frame = replace(self.f, mount=6, forward=(0, 0, 1))
        for z, y, expected in [
            (8, 4, {ord("W"), c.vk.VK_SPACE}),
            (8, -4, {ord("W")}),
            (8, 0, {ord("W")}),
            (2, 1.5, {ord("S")}),
            (0, 6, {c.vk.VK_SPACE}),
        ]:
            with self.subTest(z=z, y=y):
                target = replace(FIRST, z=z, y=y)
                sample = replace(scan(target), active=False, aimed=0)
                runner = c.Catcher(self.driver, self.options, Mock())
                runner.riding = True
                runner.steer_walk = Mock()
                runner.misses[target.entity] = 4
                self.assertFalse(runner.move_after_misses(frame, sample, target, 1, None))
                runner.misses[target.entity] += 1
                with patch.object(c.boss_avoid, "zones_for", return_value=()):
                    self.assertTrue(runner.move_after_misses(frame, sample, target, 2, None))
                runner.steer_walk.assert_called_once_with(expected)
                self.assertTrue(runner.move_after_misses(frame, sample, target, 5, None))
                self.assertFalse(runner.move_after_misses(frame, sample, target, 6, None))
                self.assertNotIn(target.entity, runner.misses)

    def test_mounted_reposition_stops_before_reaiming(self):
        runner = self.runner
        runner.riding = True
        runner.steer_walk = Mock()
        runner.stop_walk = Mock()
        target = replace(FIRST, z=8, y=4)
        runner.misses[target.entity] = 5
        frame = replace(self.f, mount=6, forward=(0, 0, 1))
        sample = replace(scan(target), active=False, aimed=0)
        with patch.object(c.boss_avoid, "zones_for", return_value=()):
            self.assertTrue(runner.move_after_misses(frame, sample, target, 0, None))
            higher = replace(frame, y=3)
            self.assertTrue(runner.move_after_misses(higher, sample, target, .3, None))
            runner.steer_walk.assert_called_with({ord("W")})
            closer = replace(higher, z=3)
            runner.stop_walk.reset_mock()
            self.assertTrue(runner.move_after_misses(closer, sample, target, .5, None))
            runner.stop_walk.assert_called_once()
            self.assertFalse(runner.move_after_misses(closer, sample, target, .6, None))

    def test_miss_count_is_per_actor_and_late_hit_cancels_move(self):
        target = replace(FIRST, z=8, y=4)
        sample = scan(target)
        self.runner.misses[SHINY.entity] = 3
        for i in range(5):
            self.runner.pending_throws[target.entity] = c.Throw(target, COMMON, i)
            self.runner.reconcile(self.f, sample, i + .41, STOCK)
            self.assertEqual(self.runner.misses[target.entity], i + 1)
        self.runner.close_mode = Mock()
        self.assertTrue(self.runner.move_after_misses(self.f, sample, target, 5, None))
        self.runner.close_mode.assert_called_once()
        late = scan(replace(target, busy=1))
        self.runner.restore_late_results(self.f, late, 5.1)
        self.runner.reconcile(self.f, late, 5.1, STOCK)
        self.assertEqual(self.runner.misses, {SHINY.entity: 3})
        self.assertFalse(self.runner.move_after_misses(self.f, late, target, 5.2, None))

    def test_bag_protocol_unknown_and_empty(self):
        for data, expected in [
            ("", {}),
            ("CARDS\tbad\n", {}),
            ("CARDS\t1000001:10\n", {}),
            ("CARDS\t" + ",".join(f"{k}:{v}" for k, v in STOCK.items()) + "\n", STOCK),
        ]:
            f = model.parse("1\nP\t100\t0\t0\t0\t1920\t1080\tplay\n" + data + "END\t100")
            self.assertEqual(f.cards, expected)

    def test_parse_live_aim(self):
        row = (
            "17343292,100,101,1,1000001,94134,1,0,0,1000001:1000002:1000091,94.1200:74.5607,"
            + ":".join(f"{k}={v}" for k, v in STOCK.items())
        )
        row += "|94134,500206,0,4500170,5086,0,0,0,0,3,1,-.4,5,-1,-1,-1"
        s = c.decode(row)
        self.assertEqual(c.decode(row + "|ENGAGED,94134").engaged, {FIRST.entity})
        result = c.decode(row + "|RESULT,958,1004")
        self.assertEqual(result.result, (958, 1004))
        self.assertFalse(result.aligned(FIRST, COMMON))
        self.assertEqual(s.targets[FIRST.entity], FIRST)
        self.assertTrue(s.aligned(FIRST, COMMON))
        for patching in [
            {"card": ODD},
            {"aimed": SHINY.entity},
            {"chance": 0},
            {"ready": 0},
            {"held": 1},
            {"active": 0},
            {"available": ()},
        ]:
            self.assertFalse(replace(s, **patching).aligned(FIRST, COMMON))
        self.assertFalse(s.aligned(replace(FIRST, busy=1), COMMON))

    def test_capture_result_only_clicks_verified_bottom_hint_once(self):
        f = replace(self.f, width=1920, height=1080)
        opened = replace(scan(), active=0, result=(958, 1004))
        self.runner.sample = Mock(
            side_effect=[
                (f, opened),
                (f, replace(opened, ms=1095)),
                (f, replace(opened, ms=1180)),
                (f, replace(opened, ms=1280, result=None)),
            ]
        )
        self.runner.dismiss_result(f, opened)
        self.driver.click.assert_called_once_with(f, (958, 1004))

    def test_never_click_action_row_or_unstable_result(self):
        f = replace(self.f, width=1920, height=1080)
        unsafe = replace(scan(), active=0, result=(661, 932))
        self.runner.sample = Mock(
            side_effect=[
                (f, replace(unsafe, ms=1090)),
                (f, replace(unsafe, ms=1190, result=(958, 1004))),
                (f, replace(unsafe, ms=1290, result=None)),
            ]
        )
        self.runner.dismiss_result(f, unsafe)
        self.driver.click.assert_not_called()

    def test_result_esc_after_failed_click_or_missing_hint(self):
        f = replace(self.f, width=1920, height=1080, top_page="pageGetPet")
        for hint in ((958, 1004), (0, 0)):
            with self.subTest(hint=hint):
                self.driver.reset_mock()
                opened = replace(scan(), active=0, result=hint)
                frames = [(f, replace(opened, ms=ms)) for ms in range(1100, 2800, 100)]
                frames.append((replace(f, top_page="pageMainCity"), replace(opened, ms=2800, result=None)))
                self.runner.sample = Mock(side_effect=frames)
                self.runner.dismiss_result(f, opened)
                self.driver.key.assert_called_once_with(c.vk.VK_ESCAPE)
                self.assertEqual(self.driver.click.call_count, int(hint != (0, 0)))

    def test_late_result_does_not_press_escape_over_another_page(self):
        f = replace(self.f, top_page="pageGetPet")
        opened = replace(scan(), active=0, result=(0, 0))
        other = replace(f, top_page="pageMainCity")
        self.runner.sample = Mock(side_effect=[
            (f, replace(opened, ms=2100)),
            (other, replace(opened, ms=2200)),
            (other, replace(opened, ms=2300, result=None)),
        ])
        self.runner.dismiss_result(f, opened)
        self.driver.key.assert_not_called()
        self.driver.click.assert_not_called()

    def test_rank_excludes_rainbow_for_both_hybrids(self):
        stock = {key: 1 for key in r.NAMES}
        for k in (0, 1, 3, 4, 5):
            self.assertEqual(self.rule.card_for(k, stock), COMMON)
            self.assertIsNone(self.rule.card_for(k, {r.RAINBOW: 1}))
        self.assertEqual(self.rule.card_for(2, stock), r.RAINBOW)
        self.assertIsNone(self.rule.card_for(2, {ODD: 12}))
        self.assertEqual(replace(self.rule, rainbow=False).card_for(2, stock), COMMON)
        rule = replace(self.rule, cards=(1000003, FANCY))
        self.assertEqual(rule.card_for(0, stock), FANCY)
        self.assertEqual(rule.card_for(0, {1000003: 1}), 1000003)
        self.assertTrue(rule.reason({r.RAINBOW: 2}))

    def test_family_and_area(self):
        self.assertEqual(r.family(500051), r.family(500052))
        self.assertNotEqual(r.family(500051), r.family(DRAGON))
        rare = replace(FIRST, entity=2, rarity=5, z=8)
        outside = replace(SHINY, z=70, obj=502)
        self.assertEqual(self.runner.select(self.f, scan(FIRST, rare, outside))[0], rare)
        self.assertEqual(self.runner.select(self.f, scan(FIRST, rare, SHINY)), (SHINY, r.RAINBOW))
        with self.assertRaisesRegex(RuntimeError, "稀有度"):
            self.runner.select(self.f, scan(replace(FIRST, rarity=-1)))

    def test_battle_roster_tracks_individuals_across_partial_scans(self):
        other = replace(FIRST, obj=777, entity=12, z=19)
        idle = replace(other, entity=13, slot=1, z=2)
        runner = c.Catcher(self.driver, self.options, Mock(), monitor=True, reserved={777})
        f = replace(self.f, attackers={other.entity}, locked=0)
        runner.pending_throws[FIRST.entity] = c.Throw(FIRST, COMMON, 0)
        sample = scan(FIRST, idle, other)
        self.assertEqual(runner.select(f, sample)[0], other)
        partial = replace(f, attackers=set(), scanned=False)
        self.assertEqual(runner.select(partial, sample)[0], other)
        self.assertIsNone(runner.select(partial, scan(idle, replace(other, obj=778)))[0])
        self.assertEqual(runner.select(partial, replace(sample, engaged={other.entity}))[0], other)
        self.assertIsNone(runner.select(replace(partial, in_battle=False), sample)[0])

    def test_battle_throws_at_second_individual_before_first_result(self):
        first = replace(FIRST, side=0, up=0)
        other = replace(first, entity=2, obj=777, z=7)
        runner = c.Catcher(self.driver, self.options, Mock(), monitor=True)
        runner.inputs = Mock()
        runner.guard_attack = Mock(return_value=False)
        f = replace(self.f, attackers={first.entity, other.entity}, locked=0)
        runner.sample = Mock(side_effect=[
            (f, scan(first, other, aimed=actor.entity, ms=ms))
            for actor, ms in [(first,930), (first,1050), (other,1100), (other,1150)]
        ])
        runner.throw = Mock()
        with patch.object(c, "time", Sim(f)), self.assertRaises(StopIteration):
            runner.capture_all(c.rotation.DEFAULT)
        self.assertEqual(runner.throw.call_count, 2)
        self.assertEqual(set(runner.pending_throws), {first.entity, other.entity})

    def test_new_combatant_joins_single_station_while_navigation_lags(self):
        first = replace(FIRST, side=0, up=0)
        other = replace(first, entity=2, pet=500051, obj=777, group=900, z=7)
        idle = replace(other, entity=3, slot=1, z=1)
        rules = r.active([r.Rule((first.key, other.key), enabled=True)])
        runner = c.Catcher(Mock(spot=SPOT), rules, Mock(), monitor=True, reserved={777})
        runner.inputs = Mock()
        runner.throw = Mock()
        frame = replace(self.f, in_battle=False, locked=0, attackers=set(), groups={FIRST.obj:(FIRST.group,"1","L")})
        busy = replace(first, busy=1)
        runner.sample = Mock(side_effect=[
            (frame, scan(first, idle, aimed=first.entity, ms=930)),
            (frame, scan(first, idle, aimed=first.entity, ms=1050)),
            (frame, replace(scan(busy, other, idle, aimed=other.entity, ms=1100), engaged={other.entity})),
            (replace(frame, in_battle=True), scan(busy, other, idle, aimed=other.entity, ms=1150)),
        ])
        with patch.object(c, "time", Sim(frame)), self.assertRaises(StopIteration):
            runner.capture_all()
        self.assertEqual(runner.throw.call_count, 2)
        self.assertEqual(list(runner.pending_throws), [first.entity, other.entity])
        self.assertIsNotNone(runner.pending_throws[first.entity].busy_at)

    def test_absent_lock_gives_new_combatant_a_turn_before_first_throw(self):
        first = replace(FIRST, side=0, up=0)
        other = replace(first, entity=2, obj=777, z=7, side=1)
        runner = c.Catcher(self.driver, self.options, Mock(), monitor=True)
        runner.inputs = Mock()
        runner.throw = Mock()
        clock = Sim(self.f)
        def sample():
            clock.sleep(.06)
            if clock.t > 1.15:
                raise StopIteration
            actors = (first, other) if clock.t > .25 else (first,)
            return replace(self.f, attackers={other.entity}), scan(*actors, aimed=0, ms=round(clock.t*1000))
        runner.sample = sample
        with patch.object(c, "time", clock), self.assertRaises(StopIteration):
            runner.capture_all()
        self.assertIn(other.entity, runner.tracked)
        runner.throw.assert_not_called()

    def test_misses_rotate_between_actors_despite_retained_aim(self):
        first = replace(FIRST, side=0, up=0)
        other = replace(first, entity=2, obj=777, z=7)
        runner = c.Catcher(self.driver, self.options, Mock(), monitor=True, reserved={777})
        frame = replace(self.f, attackers={other.entity}, locked=0)
        s = scan(first, other, aimed=first.entity)
        runner.pending_throws[first.entity] = c.Throw(first, COMMON, 0)
        runner.reconcile(frame, s, .41, STOCK)
        self.assertEqual(runner.select(frame, s, first.entity)[0], other)
        runner.pending_throws[other.entity] = c.Throw(other, COMMON, .45)
        runner.reconcile(frame, s, .86, STOCK)
        self.assertEqual(runner.select(frame, replace(s, aimed=other.entity), other.entity)[0], first)

    def test_miss_waits_four_tenths_from_release_then_reaims_even_with_lock(self):
        runner = self.runner
        clock = Sim(self.f)
        first = replace(FIRST, side=0, up=0, screen_offset=0)
        events = []
        def throw():
            clock.sleep(.065)
            events.append(("release", clock.t))
            if len(events) >= 5:
                raise StopIteration
        def turn(x, y):
            self.assertNotEqual((x, y), (0, 0))
            events.append(("turn", clock.t))
        def sample():
            self.assertLess(clock.t, 2)
            return self.f, scan(first, ms=round(clock.t*1000))
        runner.sample = sample
        runner.throw = throw
        runner.inputs.turn.side_effect = turn
        with patch.object(c, "time", clock), self.assertRaises(StopIteration):
            runner.capture_all()
        self.assertEqual([key for key, _ in events], ["release","turn","release","turn","release"])
        for i in (1, 3):
            self.assertGreaterEqual(events[i][1] - events[i-1][1], .4)
            self.assertLess(events[i][1] - events[i-1][1], .42)
            self.assertGreater(events[i+1][1] - events[i][1], .065)

    def test_late_hit_before_four_tenths_never_marks_a_miss(self):
        runner = self.runner
        runner.pending_throws[FIRST.entity] = c.Throw(FIRST, COMMON, 0)
        runner.reconcile(self.f, scan(FIRST), .399, STOCK)
        runner.reconcile(self.f, scan(replace(FIRST, busy=1)), .4, STOCK)
        self.assertIn(FIRST.entity, runner.pending_throws)
        self.assertFalse(runner.reaim or runner.misses or runner.retry_shots)

    def test_settings_roundtrip(self):
        with TemporaryDirectory() as d:
            path = Path(d) / "rules.json"
            self.assertEqual(r.load(path), [])
            r.save([self.rule], path)
            self.assertEqual(r.load(path), [self.rule])
            self.assertTrue(self.rule.reason(STOCK, [self.rule]))
            with self.assertRaises(ValueError):
                r.save([self.rule, self.rule], path)
            self.assertEqual(r.active([replace(self.rule, enabled=False)]), {})

    def test_ui_stock_and_multi_pick(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as d:
            page = CatchPage(path=Path(d) / "rules.json")
            page.add()
            picker = Targets(page, ())
            picker.search.setText("驮驮龙")
            for k in ((DRAGON, "特殊"), (DRAGON, "普通"), (r.family(500051), "特殊")):
                picker.checks[k].setChecked(True)
            selected = picker.selected()
            self.assertEqual(set(selected), {(DRAGON, 0)} | {
                (p, i) for p in (DRAGON, r.family(500051)) for i in range(1, len(r.RARITIES))
            })
            page.update_item(0, targets=selected)

            def box(col):
                return page.grid.cellWidget(0, col).findChild(QCheckBox)

            self.assertFalse(box(4).isEnabled())
            page.set_frame(replace(self.f, cards={k: 0 for k in STOCK}))
            self.assertTrue(box(2).isEnabled())
            self.assertFalse(box(4).isEnabled())
            page.set_frame(self.f)
            self.assertTrue(box(2).isEnabled())
            box(2).click()
            box(4).click()
            self.assertTrue(r.load(page.path)[0].enabled)
            self.assertTrue(r.load(page.path)[0].rainbow)
            page.update_item(0, cards=(FANCY,))
            self.assertFalse(r.load(page.path)[0].enabled)
            page.remove(0)
            self.assertEqual(r.load(page.path), [])
            picker.close()
            page.close()
            page.deleteLater()
            app.sendPostedEvents(None, QEvent.DeferredDelete)
            app.processEvents()

    def test_capture_defense_never_counters(self):
        self.runner.inputs.held = set()
        self.f.forward = (0, 0, 1)
        watch = self.runner.watch = Mock()
        watch.sample.side_effect = ["parry", "dodge"]
        self.assertTrue(self.runner.guard_attack(self.f, 1))
        self.assertTrue(self.runner.guard_attack(self.f, 1.4))
        self.assertEqual(
            [v.args[0] for v in self.runner.inputs.press.call_args_list], ["right", ord("W"), vk.VK_LSHIFT]
        )
        released = [v.args[0] for v in self.runner.inputs.release.call_args_list]
        for key in ("right", ord("W"), vk.VK_LSHIFT):
            self.assertIn(key, released)

    def test_new_target_interrupts_battle(self):
        self.f.groups.clear()
        self.runner.feed = Mock()
        self.runner.feed.read.return_value = scan()
        self.runner.feed.read.return_value.active = False
        self.runner.check_battle(self.f)
        self.runner.feed.read.return_value = replace(scan(SHINY), active=0)
        with self.assertRaises(c.CapturePending):
            self.runner.check_battle(self.f)

    def test_no_rainbow_interrupts_battle_without_regular_card_fallback(self):
        self.f.groups[FIRST.obj] = (FIRST.group, "11", "L")
        empty = STOCK | {r.RAINBOW: 0}
        self.runner.feed = Mock()
        self.runner.feed.read.return_value = replace(scan(FIRST, SHINY, stock=empty), active=0)
        with self.assertRaisesRegex(c.RainbowEmpty, "闪光驮驮龙，"):
            self.runner.check_battle(self.f)
        self.runner.inputs.press.assert_not_called()
        for kind in (1, 3, 4, 5):
            target = replace(SHINY, rarity=kind)
            self.assertEqual(
                self.runner.select(self.f, scan(target, stock=empty)), (target, COMMON)
            )
        options = r.active(r.Rules([self.rule], any_special=True))
        with self.assertRaises(c.RainbowEmpty):
            c.choose(SPOT, options, scan(SHINY, stock=empty), self.f, set())

    def test_empty_rainbow_exits_aim_before_one_confirmed_pause(self):
        self.f.groups[SHINY.obj] = (SHINY.group, "01", "L")
        runner = self.runner
        empty = scan(SHINY, stock=STOCK | {r.RAINBOW: 0})
        closed = replace(empty, active=0)
        runner.sample = Mock(side_effect=[(self.f, s) for s in (closed, empty, empty, closed)])
        runner.feed = Mock()
        runner.throw = Mock()
        events = []
        self.driver.key.side_effect = events.append
        runner.inputs.clear.side_effect = lambda: events.append("release")
        with patch("world_map.MapLabels") as labels, patch.object(tracker, "log"):
            labels.return_value.wait_page.return_value = True
            with (
                self.assertRaisesRegex(RuntimeError, "游戏已暂停"),
                tracker.sweep_session(self.driver),
                runner,
            ):
                runner.opened = True
                runner.capture_all()
            self.assertEqual(events, ["release", ord("G"), vk.VK_ESCAPE])
            runner.throw.assert_not_called()
            self.assertEqual(
                [x.args[1] for x in labels.return_value.wait_page.call_args_list],
                ["pageMainCity", "pageMainMenu"],
            )

    def test_empty_rainbow_does_not_toggle_back_on_unconfirmed_pause(self):
        with patch("world_map.MapLabels") as labels, patch.object(tracker, "log"):
            for from_menu, pages, presses in [
                (False, [False], 0),
                (False, [True, False], 1),
                (True, [False, True, True, True, False], 2),
            ]:
                self.driver.key.reset_mock()
                labels.return_value.wait_page.side_effect = pages
                with (
                    self.assertRaisesRegex(RuntimeError, "未确认游戏暂停"),
                    tracker.sweep_session(self.driver, from_menu),
                ):
                    raise c.RainbowEmpty(SHINY.key)
                self.assertEqual(
                    [x.args[0] for x in self.driver.key.call_args_list], [vk.VK_ESCAPE] * presses
                )

    def test_last_rainbow_only_pauses_if_shiny_remains_after_throw(self):
        empty = STOCK | {r.RAINBOW: 0}
        for caught in (False, True):
            sim = Sim(self.f)
            runner = c.Catcher(self.driver, self.options, Mock())
            runner.inputs = Mock()
            runner.throw = Mock()
            runner.guard_attack = Mock(return_value=False)
            runner.scroll = Mock()

            def sample(sim=sim, runner=runner, caught=caught):
                self.assertLess(sim.t, 4)
                thrown = runner.throw.called
                gone = caught and thrown
                self.f.groups[SHINY.obj] = (SHINY.group, "00" if gone else "01", "L")
                snapshot = scan(
                    *(() if gone else (SHINY,)),
                    card=r.RAINBOW,
                    aimed=SHINY.entity,
                    stock=empty if thrown else STOCK,
                    ms=round(sim.t * 1000),
                )
                return self.f, snapshot

            runner.sample = sample
            with patch.object(c, "time", sim):
                if caught:
                    runner.capture_all()
                else:
                    with self.assertRaises(c.RainbowEmpty):
                        runner.capture_all()
            runner.throw.assert_called_once()
            runner.scroll.assert_not_called()

    def family_pair(self, source="C"):
        spot = next(
            p
            for p in model.spawn_groups().values()
            if p.world == 101 and p.object_id == 6100064 and p.group_id == 6314
        )
        first, second = (
            replace(
                FIRST,
                obj=p.object_id,
                group=p.group_id,
                slot=p.slot,
                pet=p.pet,
                entity=94134 + p.slot,
                rarity=5 if p.slot == 1 else 0,
                x=p.x,
                y=p.y,
                z=p.z,
            )
            for p in spot.sites
        )
        self.assertEqual(second.key, (500518, 5))
        self.driver.spot = spot
        runner = c.Catcher(self.driver, r.active([r.Rule((second.key,), enabled=True)]), Mock())
        runner.inputs = Mock()
        runner.throw = Mock()
        runner.weaken = Mock()
        f = replace(
            self.f,
            world=101,
            scene=101,
            x=spot.x,
            y=spot.y,
            z=spot.z,
            groups={spot.object_id: (spot.group_id, "11", source)},
            rarities={spot.object_id: "05"},
            locked=first.entity,
            foes={first.entity: (first.obj, first.group, first.slot)},
        )
        return runner, f, first, second

    def test_airborne_cached_second_sibling_waits_for_landing_then_resamples(self):
        runner, f, first, second = self.family_pair()
        sim = Sim(f)
        partial = replace(scan(first), world=101, active=0)
        complete = replace(scan(first, second), world=101, active=0)
        over = replace(f, mount=1, y=f.y + 55)
        gap = replace(f, groups={}, rarities={})
        runner.sample = Mock(side_effect=[(over, partial), (gap, partial), (f, complete)])
        with patch.object(c, "time", sim):
            self.assertTrue(runner.pending())
            self.assertEqual(sim.t, 0)
            sim.sleep(4)
            self.assertTrue(runner.pending())
        self.assertGreater(sim.t, 4)
        self.assertEqual(runner.select(f, complete), (second, COMMON))
        runner.inputs.press.assert_not_called()

    def test_missing_or_wrong_live_sibling_never_reaches_combat(self):
        runner, f, first, second = self.family_pair("L")
        for mobs in [(first,), (first, replace(second, rarity=0)), (replace(second, slot=0),)]:
            with self.subTest(mobs=mobs):
                sim = Sim(f)
                runner.unsynced_since = None
                runner.sample = Mock(return_value=(f, replace(scan(*mobs), active=0, world=101)))
                with (
                    patch.object(c, "time", sim),
                    patch.object(tracker, "Battle") as battle,
                    patch.object(c, "Watch") as watch,
                    self.assertRaisesRegex(RuntimeError, "第 2 只 缺少捕捉采样|第 [12] 只.*不一致.*保护"),
                ):
                    tracker.fight_site(self.driver, (), runner)
                self.assertGreaterEqual(sim.t, c.SYNC_TIMEOUT)
                battle.assert_not_called()
                watch.assert_not_called()
                runner.inputs.press.assert_not_called()

    def test_battle_releases_immediately_and_only_unprotects_a_cleared_slot(self):
        runner, f, first, _ = self.family_pair()
        runner.feed = Mock()
        runner.feed.read.return_value = replace(scan(first), world=101, active=0)
        sim = Sim(f)
        with patch.object(c, "time", sim):
            with self.assertRaises(c.CapturePending):
                runner.check_battle(f)
            self.assertEqual(sim.t, 0)
            f.rarities.clear()
            with self.assertRaises(c.CapturePending):
                runner.check_battle(f)
            f.groups[first.obj] = (first.group, "10", "L")
            runner.check_battle(f)
            self.assertFalse(runner.protected)

    def test_conflicting_rarity_inside_capture_cannot_throw_or_weaken(self):
        runner, f, first, second = self.family_pair()
        sim = Sim(f)
        f.rarities[first.obj] = "00"
        runner.sample = lambda: (
            f,
            replace(scan(first, second, aimed=second.entity, ms=round(sim.t * 1000)), world=101),
        )
        with patch.object(c, "time", sim), self.assertRaisesRegex(RuntimeError, "稀有度"):
            runner.capture_all()
        runner.throw.assert_not_called()
        runner.weaken.assert_not_called()

    def test_rare_actor_seen_before_catalogue_then_hidden_stays_protected(self):
        runner, f, first, second = self.family_pair()
        f.rarities[first.obj] = "00"
        partial = replace(scan(first), world=101, active=0)
        complete = replace(scan(first, second), world=101, active=0)
        self.assertTrue(runner.resampling(f, complete))
        self.assertTrue(runner.resampling(f, partial))
        f.rarities[first.obj] = "05"
        self.assertFalse(runner.resampling(f, complete))
        self.assertEqual(runner.select(f, complete), (second, COMMON))

    def test_switch_resync_of_unselected_pair_can_continue_battle(self):
        runner, f, first, second = self.family_pair()
        f.rarities[first.obj] = "00"
        second = replace(second, rarity=0)
        runner.feed = Mock()
        runner.feed.read.side_effect = ValueError("捕捉角色或地图数据未同步")
        runner.sample = Mock(return_value=(f, replace(scan(first, second), world=101, active=0)))
        runner.check_battle(f)
        runner.sample.assert_called_once_with()
        self.assertFalse(runner.protected)

    def test_capture_health_can_only_fill_in_the_confirmed_lock(self):
        runner, f, first, second = self.family_pair()
        f.rarities[first.obj] = "00"
        second = replace(second, rarity=0, total_hp=520, max_hp=1200)
        runner.battle_scan = Mock(return_value=(f, replace(scan(first, second), active=0)))
        f.locked = second.entity
        f.foes = {f.locked: (first.obj, first.group, first.slot)}
        runner.check_battle(f)
        self.assertIsNone(f.target_hp)
        f.foes[f.locked] = (second.obj, second.group, second.slot)
        runner.check_battle(f)
        self.assertEqual(f.target_hp, (f.locked, 520))

    def test_skip_plan_when_all_captured(self):
        catcher = Mock()
        catcher.run.return_value = True
        with (
            patch.object(tracker, "remaining", return_value=0),
            patch.object(tracker, "log"),
            patch.object(tracker, "Battle") as battle,
        ):
            self.assertTrue(tracker.fight_site(self.driver, (), catcher))
            battle.assert_not_called()

    def test_moving_target_opens_g_before_fine_aim(self):
        sim = Sim(self.f)
        self.runner.sample = Mock(side_effect=[
            (self.f, replace(scan(FIRST, ms=12*i), active=False, aimed=0)) for i in range(40)
        ])
        self.runner.throw = Mock()
        with patch.object(c, "time", sim), self.assertRaises(StopIteration):
            self.runner.capture_all()
        self.driver.key.assert_called_once_with(ord("G"))
        self.runner.throw.assert_not_called()

    def test_moving_target_stays_assisted_without_camera_corrections(self):
        runner = self.runner
        samples = [
            scan(replace(FIRST, side=side, screen_offset=abs(side) / 10), ms=ms)
            for ms, side in [(1000, 0.35), (1040, -0.2), (1080, 0.42), (1120, -0.3)]
        ]
        runner.sample = Mock(side_effect=[(self.f, s) for s in samples])
        runner.throw = Mock(side_effect=StopIteration)
        with patch.object(c, "time", Sim(self.f)), self.assertRaises(StopIteration):
            runner.capture_all()
        runner.throw.assert_called_once()
        self.assertEqual(runner.sample.call_count, 4)
        runner.inputs.turn.assert_not_called()

    def test_assist_restarts_after_defense_lost_lock_or_scan_gap(self):
        target = replace(FIRST, screen_offset=0.031)
        for interrupt in ("defense", "lost", "gap", "reject"):
            with self.subTest(interrupt=interrupt):
                runner = c.Catcher(self.driver, self.options, Mock())
                runner.inputs = Mock()
                runner.throw = Mock(side_effect=StopIteration)
                runner.guard_attack = Mock(side_effect=[False, False, interrupt == "defense"] + [False]*4)
                samples = [scan(target, ms=t) for t in (1000, 1060, 1120, 1180, 1240, 1300, 1360)]
                if interrupt == "lost":
                    samples[2] = replace(samples[2], aimed=SHINY.entity)
                elif interrupt == "reject":
                    samples[2] = replace(samples[2], reject=1)
                elif interrupt == "gap":
                    samples[2:] = [replace(s, ms=s.ms + 200) for s in samples[2:]]
                runner.sample = Mock(side_effect=[(self.f, s) for s in samples])
                with patch.object(c, "time", Sim(self.f)), self.assertRaises(StopIteration):
                    runner.capture_all()
                runner.throw.assert_called_once()
                self.assertEqual(runner.sample.call_count, 5 if interrupt == "gap" else 6)

    def test_aim_then_depleted_card_retry_then_clear(self):
        sim = Sim(self.f)
        runner = self.runner
        runner.scroll = Mock()
        shots = []
        runner.throw = Mock(side_effect=lambda: shots.append(sim.t))
        stock = STOCK.copy()

        def sample():
            n = runner.throw.call_count
            ms = round(sim.t * 1000)
            if n == 0:
                s = scan(FIRST, aimed=FIRST.entity if ms >= 120 else SHINY.entity, ms=ms)
            elif n == 1:
                stock[COMMON] = 0
                s = scan(FIRST, stock=stock, card=ODD, ms=ms)
            else:
                stock[ODD] = 2
                self.f.groups[4500170] = (5086, "00", "L")
                s = scan(stock=stock, card=ODD, ms=ms)
            return self.f, s

        runner.sample = sample
        with patch.object(c, "time", sim):
            runner.capture_all()
        self.assertEqual(runner.throw.call_count, 2)
        runner.inputs.turn.assert_called()
        self.assertFalse(runner.tracked)
        self.assertGreaterEqual(shots[1] - shots[0], c.MISS_RETRY_SECONDS)
        self.assertGreaterEqual(sim.t - shots[1], 1.35)
        self.assertEqual(runner.select(self.f, scan(FIRST)), (None, None))
        new = replace(FIRST, entity=FIRST.entity + 10)
        self.assertEqual(runner.select(self.f, scan(new))[0], new)
        self.f.groups[FIRST.obj] = (FIRST.group, "11", "L")
        self.assertEqual(runner.select(self.f, scan(FIRST))[0], FIRST)

    def test_frozen_timestamp_stops_without_throwing(self):
        sim = Sim(self.f)
        self.runner.throw = Mock()
        self.runner.sample = lambda: (self.f, scan(FIRST))
        with patch.object(c, "time", sim), self.assertRaisesRegex(RuntimeError, "采样时间未更新"):
            self.runner.capture_all()
        self.assertLess(sim.t, model.RECOVERY_SECONDS + 1)
        self.runner.throw.assert_not_called()

    def test_no_blind_throw_or_attack_when_last_card_used(self):
        sim = Sim(self.f)
        self.runner.throw = Mock()
        self.runner.sample = lambda: (self.f, scan(FIRST, stock={k: 0 for k in STOCK}))
        with patch.object(c, "time", sim), self.assertRaisesRegex(RuntimeError, "用完"):
            self.runner.capture_all()
        self.runner.throw.assert_not_called()

    def test_disappearance_and_spending_need_group_confirmation(self):
        sim = Sim(self.f)
        self.runner.throw = Mock()

        def sample():
            ms = round(sim.t * 1000)
            if self.runner.throw.called:
                return self.f, scan(ms=ms, stock=STOCK | {COMMON: 0})
            return self.f, scan(FIRST, ms=ms)

        self.runner.sample = sample
        with patch.object(c, "time", sim), self.assertRaisesRegex(RuntimeError, "尚未确认"):
            self.runner.capture_all()
        self.runner.throw.assert_called_once()
