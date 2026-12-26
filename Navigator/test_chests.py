"""Offline chest, navigation and menu scenarios. Never start a game worker."""

from dataclasses import replace
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import win32con as vk
from PySide6.QtWidgets import QApplication, QCheckBox

import boss_avoid
import chest_routes
import chests
import launch
from chest_page import ChestPage
from test_combat import state


class ChestTests(TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.frame = replace(
            state(),
            world=101,
            x=0,
            y=100,
            z=-1,
            locked=0,
            in_battle=False,
            forward=(0, 0, 1),
            motion_ms=1000,
            grounded=True,
            top_page="pageMainCity",
        )
        self.box = chests.Chest(101, 5, "ChestSilver", 0, 100, 1)
        self.remote = replace(self.box, world=100)
        self.sample = chests.Sample(1000, 5, {5: self.box}, set(), {5: self.remote}, floor=True)
        self.feed = Mock()
        self.daily = chests.Daily(self.tmp)
        self.collector = chests.Collector(self.feed, True, Mock(), self.daily)
        self.mover = Mock()
        self.mover.next.side_effect = lambda f: f

    def test_daily_refresh_follows_preview_and_marks_pickups(self):
        import daily_chests
        self.enterContext(patch.object(daily_chests,"DATA",self.tmp))
        for world in (100,101):
            base = daily_chests.Board(world,{},{})
            boxes = list(base.boxes.values())
            stops = {i:replace(boxes[i-1],id=i) for i in (1,3,6,7,30,31)}
            route = daily_chests.Board(world,stops,{}).route(True)
            sample = replace(self.sample,active=stops)
            frame = replace(self.frame,world=world)
            self.collector.snapshot = Mock(return_value=(frame,sample))
            self.collector.collect = Mock(return_value=True)
            self.collector.after_pickup = Mock()
            driver = Mock(mixed=None)
            driver.prepare_opener.return_value = frame
            with patch("chests.ChestTravel") as travel, patch("home_idle.checkpoint") as home:
                travel.return_value.fly.return_value = frame
                self.assertEqual(self.collector.run(driver,world,stops),len(stops))
                self.assertEqual(home.call_count, len(stops))
            picked = [c.args[2].id for c in self.collector.collect.call_args_list]
            self.assertEqual(picked,[leg.spot.line for leg in route])
            self.assertEqual([c.args[2] for c in driver.transfer.call_args_list],
                             [leg.node for leg in route if leg.node])
            self.assertFalse(chests.remaining(stops,self.daily.read()))

    def test_scan_visits_both_maps_including_boss_landings(self):
        import model
        import tracker

        driver = Mock()
        current = self.frame
        def wait(predicate, *args, **kwargs):
            nonlocal current
            current = replace(current, seq=current.seq+15, group_start=current.seq+1,
                              groups_ready=True, groups={1: (1, "1", "C")})
            self.assertTrue(predicate(current))
            return current
        def transfer(spot, f, node):
            nonlocal current
            self.assertEqual(f, current)
            current = replace(f, world=spot.world, scene=spot.world, x=spot.x, z=spot.z)
            return current
        driver.wait.side_effect = wait
        driver.transfer.side_effect = transfer
        with patch("tracker.log"), patch("home_idle.checkpoint", return_value=None) as home:
            tracker.scan_maps(driver, progress=self.tmp / "progress.json")
        nodes = [c.args[2] for c in driver.transfer.call_args_list]
        self.assertEqual(home.call_count, len(nodes))
        self.assertCountEqual(nodes, [k for w in (101, 100) for k in model.transfer_nodes(w)])
        for world in (101, 100):
            pins = model.transfer_nodes(world)
            path = [pins[k] for k in nodes if k in pins]
            self.assertEqual(path, tracker.scan_order(reversed(list(pins.values()))))
            for corner, point in ((min, path[0]), (max, path[-1])):
                x, z = corner(p.x for p in path), corner(p.z for p in path)
                self.assertEqual(point, min(path, key=lambda p: (p.x-x)**2 + (p.z-z)**2))
        self.assertTrue(set(model.BOSSES) <= set(nodes))
        self.assertFalse(set(nodes) & model.BORDERS)

    def test_scan_drag_shortens_first_attempt_only(self):
        import tracker

        driver = object.__new__(tracker.Driver)
        driver.move = Mock()
        driver.pause = Mock()
        def drag(fast, previous=None):
            driver.scanning_map = fast
            driver.pause.reset_mock()
            with patch("tracker.drag_start", return_value=(100, 100)), patch("tracker.Inputs") as inputs, \
                    patch("tracker.time.sleep") as sleep:
                driver.drag(self.frame, 300, 200, previous)
                inputs.return_value.clear.assert_called_once()
                driver.move.assert_called_with(self.frame, 400, 300)
                return sum(c.args[0] for c in driver.pause.call_args_list + sleep.call_args_list)
        self.assertLess(drag(True), drag(False))
        self.assertEqual(drag(True, (100, 100)), drag(False, (100, 100)))

    def test_scan_can_leave_on_first_complete_landing(self):
        import tracker
        import model

        frame = self.frame
        node = next(iter(model.transfer_nodes(frame.world).values()))
        driver = Mock()
        driver.wait.side_effect = [frame]
        def transfer(spot, first, pin):
            self.assertTrue(driver.scanning_map)
            return replace(first, scene=first.world, seq=first.seq+6, group_start=first.seq+2,
                           groups_ready=True, groups={1: (1, "1", "C")})
        driver.transfer.side_effect = transfer
        with patch("tracker.log"), patch("tracker.transfer_nodes", side_effect=lambda w: (
            {node.id: node} if w == frame.world else {}
        )):
            tracker.scan_maps(driver, progress=self.tmp / "quick.json")
        self.assertFalse(driver.scanning_map)
        driver.wait.assert_called_once()

    def test_daily_scan_resumes_interrupted_follow_after_boss(self):
        import tracker
        import model

        path = self.tmp / "progress.json"
        frame = self.frame
        nodes = list(model.transfer_nodes(frame.world).values())
        normal = next(n for n in nodes if n.id not in model.BOSSES)
        boss = min((n for n in nodes if n.id in model.BOSSES), key=lambda n: n.z)
        last = next(n for n in nodes if n.id not in (normal.id, boss.id))
        driver = Mock()
        driver.transfer.return_value = frame
        driver.wait.side_effect = [frame, frame, frame, RuntimeError("stop")]
        with patch("tracker.log"), patch("tracker.transfer_nodes", side_effect=lambda w: (
            {n.id: n for n in (normal, boss, last)} if w == frame.world else {}
        )):
            with self.assertRaisesRegex(RuntimeError, "stop"):
                tracker.scan_maps(driver, progress=path)
            driver.transfer.reset_mock()
            driver.wait.side_effect = None
            driver.wait.return_value = frame
            tracker.scan_maps(driver, daily=True, progress=path)
            order = tracker.scan_order([normal, boss, last])
            self.assertIn(boss, order[:2])
            self.assertEqual([c.args[2] for c in driver.transfer.call_args_list], [order[-1].id])
            driver.transfer.reset_mock()
            self.assertEqual(tracker.scan_maps(driver, daily=True, progress=path), tracker.EMPTY_SWEEP)
            driver.transfer.assert_not_called()
            tracker.scan_maps(driver, progress=path)
            self.assertEqual(driver.transfer.call_count, 3)

    def test_completion_requires_confirmed_pickups(self):
        driver = Mock()
        self.collector.snapshot = Mock(return_value=(self.frame, replace(self.sample, remote={})))
        self.collector.run = Mock(return_value=0)
        with patch("model.read", return_value=self.frame):
            chests.run_worlds(driver, self.collector)
            self.assertFalse(self.daily.finished())
            self.daily.mark(self.box)
            chests.run_worlds(driver, self.collector)
            self.assertTrue(self.daily.finished())
            self.collector.snapshot.return_value = self.frame, replace(
                self.sample, remote={}, active={8: replace(self.box, id=8)}
            )
            chests.run_worlds(driver, self.collector)
            self.assertFalse(self.daily.finished())

    def test_recovered_edges_do_not_bridge_distant_chests(self):
        path = self.tmp / "route.json"
        self.enterContext(patch("chest_routes.filename", return_value=path))
        near = replace(self.box, id=27)
        far = replace(self.box, id=44, x=1500)
        end = replace(self.box, id=45, x=80)
        data = {
            "chest_layout": {"start": None, "stops": [[1, 0, 100, 1, 333]]},
            "chest_history": [{
                "chest_layout": {"start": None, "stops": [
                    [2, 1500, 100, 1, 444], [3, 0, 100, 1, None], [4, 80, 100, 1, None],
                ]},
                "curves": {"n444-2": [], "s3-4": [[40, 105, 1, [0, 0], [0, 0]]]},
            }],
        }
        chest_routes.sharing.write_json(path, data)
        boxes = {b.id: b for b in (near, far, end)}
        legs, _ = chest_routes.saved_layout(101, boxes, {333, 444})
        self.assertEqual([(l.spot.line, l.node) for l in legs],
                         [(27, 333), (45, None), (44, 444)])
        bound = chest_routes.bind_geometry(data, [l.spot for l in legs])
        self.assertIn("s27-45", bound["curves"])
        del boxes[27]
        legs, _ = chest_routes.saved_layout(101, boxes, {333, 444})
        self.assertEqual([(l.spot.line, l.node) for l in legs], [(44, 444)])

    def test_saved_curves_survive_rotating_daily_positions(self):
        import model
        self.enterContext(patch("sweep.drawing", return_value=self.tmp / "route.json"))
        self.enterContext(patch("chest_routes.DATA", self.tmp))
        nodes = {333: model.Node(333, 0, 0, 100, -1, "起点")}
        def shape_for(box, height):
            legs = [chests.sweep.Leg(box.point, 0, 333)]
            result = chest_routes.geometry(101, legs, nodes, None)
            result.edges[0].insert(0, 0.5, height)
            chest_routes.save_geometry(result)
        shape_for(self.box, 107)
        shape_for(replace(self.box, x=50), 113)
        for x, height in ((0, 107), (50, 113)):
            today = replace(self.box, x=x, id=999)
            legs, origin = chest_routes.saved_layout(101, {999: today}, nodes)
            shape = chest_routes.geometry(101, legs, nodes, origin)
            self.assertEqual(shape.edges[0].knots[1].y, height)
            self.assertEqual(legs[0].spot.line, 999)

    def test_missing_stop_is_a_bend_and_manual_daily_edits_win(self):
        import model
        self.enterContext(patch("sweep.drawing", return_value=self.tmp / "route.json"))
        self.enterContext(patch("chest_routes.DATA", self.tmp))
        nodes = {333: model.Node(333, 0, 0, 100, -1, "起点")}
        end = replace(self.box, x=15, id=6)
        legs = [chests.sweep.Leg(self.box.point, 0, 333), chests.sweep.Leg(end.point, 0, None)]
        day_one = chest_routes.geometry(101, legs, nodes, None)
        day_one.edges[1].insert(0, 0.5, 123)
        chest_routes.save_geometry(day_one)
        def load(extra=False):
            today = replace(end, id=789)
            boxes = {789: today}
            if extra:
                boxes[88] = replace(self.box, id=88, x=40)
            legs, start = chests.route_layout(101, boxes, nodes, False)
            return chest_routes.geometry(101, legs, nodes, start)
        current = load()
        self.assertEqual(len(current.edges), 1)
        self.assertFalse(current.changed(current.edges[0]))
        edge = current.execution_edges()[0]
        self.assertEqual([k.line for k in edge.knots], [None, None, None, 789])
        self.assertEqual(edge.knots[-2].y, 123)
        for height, extra in ((130, False), (140, False), (150, True)):
            old = load(extra).old_draft()
            old.edges[0].knots[-2].y = height
            old.edges[0].rebuild()
            self.assertTrue(old.can_save())
            chest_routes.save_geometry(old)
        self.assertEqual(load(True).execution_edges()[0].knots[-2].y, 150)
        self.assertEqual(load().execution_edges()[0].knots[-2].y, 140)
        old = load().old_draft()
        old.restore_version(0)
        self.assertEqual(old.edges[0].knots[-2].y, 130)
        chest_routes.save_geometry(old)
        current = load()
        self.assertEqual(current.execution_edges()[0].knots[-2].y, 130)
        current.edges[0].insert(0, 0.5, 180)
        chest_routes.save_geometry(current)
        after = load()
        self.assertEqual(after.execution_edges()[0].knots[1].y, 180)
        self.assertEqual(after.old_draft().edges[0].knots[-2].y, 130)
        after.reset()
        chest_routes.save_geometry(after)
        self.assertEqual(load().execution_edges()[0].knots[-2].y, 130)

    def test_decode_two_maps_and_reject_stale_or_unsynced_data(self):
        line = "101,101,1000,5,1;5,ChestSilver,0,100,1,1;9,Chest,0,0,0,0;3,Chest,1,0,0,-1;8,Ore,1,1,1,1|100;5,ChestSilver,0,100,1,1"
        collected = {(101, 9): chests.Chest(101, 9, "Chest", 0, 0, 0)}
        self.assertEqual(chests.decode(line, self.frame), replace(self.sample, complete={9}, collected=collected))
        for f in (
            replace(self.frame, world=100),
            replace(self.frame, current=9),
            replace(self.frame, motion_ms=2000),
        ):
            with self.assertRaises(ValueError):
                chests.decode(line, f)
        self.assertIsNone(chests.decode("101,101,1000,0|", self.frame).remote)
        self.assertEqual(chests.decode("101,101,1000,0|100", self.frame).remote, {})

    def test_history_survives_restart_and_resets_at_midnight(self):
        today = date(2026, 12, 20)

        def now():
            return today

        store = chests.Daily(self.tmp, now)
        store.mark(self.box)
        store.mark(self.box)
        saved = chests.Daily(self.tmp, now).read()
        self.assertEqual(saved, {(101, 5): self.box})
        self.assertEqual(chests.remaining(self.sample.active, saved), {})
        self.assertEqual(chests.remaining(self.sample.remote, saved), self.sample.remote)
        today = date(2026, 12, 21)
        self.assertFalse(store.read())
        self.assertTrue((self.tmp / "2026-12-20.json").exists())

    def test_chest_is_kept_inside_arena_and_neighboring_boss_still_avoided(self):
        zone, other = boss_avoid.zones_for(101)[:2]
        box = replace(self.box, x=zone.x, y=zone.y, z=zone.z)
        self.assertTrue(boss_avoid.unsafe(box.point))
        self.assertNotIn(zone, chests.approach_zones(box.point))
        self.assertIn(other, chests.approach_zones(box.point))
        legs = chests.legs_for(101, {5: box}, {}, True)
        self.assertEqual([leg.spot.title for leg in legs], ["银宝箱"])
        self.assertFalse(boss_avoid.contains(replace(box, x=zone.x + 14.1), zone))
        self.assertTrue(boss_avoid.contains(replace(box, x=zone.x + 13.9), zone))
        self.assertFalse(boss_avoid.contains(replace(box, y=zone.top), zone))

    def test_terrace_aligns_before_descent_and_retries_only_verified_pads(self):
        f = replace(self.frame, mount=6, x=-3, y=112, z=1)
        a = chests.PickupApproach(self.box, ())
        a.configure(f, "EDGE;2.1,0,1;2.7,0,1;0,-2.1,0")
        self.assertEqual(a.steer(f, a.progress), {ord("D")})
        above = replace(f, x=2.1)
        self.assertEqual(a.steer(above, a.progress), {vk.VK_CONTROL})
        self.assertTrue(a.retry(above))
        self.assertAlmostEqual(a.pad.z, -1.1)
        self.assertFalse(a.retry(above))

    def test_terrace_pulses_then_rechecks_drift_before_ctrl(self):
        f = replace(self.frame, mount=6, x=6, y=112, z=1)
        a = chests.PickupApproach(self.box, ())
        a.configure(f, "EDGE;2.1,0,1")
        keys = a.steer(f, a.progress)
        a.apply(self.mover, keys, f)
        self.assertEqual(keys, {ord("A")})
        self.assertLessEqual(self.mover.d.pause.call_args.args[0], 0.26)
        self.mover.keys.assert_called_with()
        now = a.coast[0]
        over = replace(f, x=2.1)
        self.assertEqual(a.steer(over, now + 0.03), set())
        past = replace(f, x=0.5)
        self.assertEqual(a.steer(past, now + 0.12), set())
        self.assertEqual(a.steer(past, now + 0.3), {ord("D")})
        self.assertEqual(a.steer(over, now + 0.5), {vk.VK_CONTROL})

    def test_terrace_no_repeated_corrections_after_entering(self):
        f = replace(self.frame, mount=6, y=138, x=2.1, z=1)
        a = chests.PickupApproach(self.box, ())
        a.configure(f, "EDGE;2.1,0,1;0,-2.1,1")
        self.assertEqual(a.steer(f, a.progress), {vk.VK_CONTROL})
        self.assertEqual(a.steer(replace(f, x=0, z=-1.1), a.progress + 0.2), {vk.VK_CONTROL})

    def test_ground_check_restarts_after_drift_or_missing_floor(self):
        gate = chests.Touchdown()
        f = replace(self.frame, mount=6)
        for ms, x, hit in [
            (1000, 0, True),
            (1250, 1, True),
            (1500, 1, False),
            (1620, 1, True),
            (1850, 1, True),
        ]:
            self.assertFalse(gate.check(replace(f, x=x), replace(self.sample, ms=ms, floor=hit)))
        self.assertTrue(gate.released)
        self.assertTrue(gate.check(replace(f, x=1), replace(self.sample, ms=1970, floor=True)))

    def landing_samples(self):
        return [replace(self.sample, ms=t, floor=True, ready=0) for t in (600, 850)]

    def test_below_terrace_recovers_height_before_moving(self):
        f = replace(self.frame, mount=6, y=97, x=5)
        a = chests.PickupApproach(self.box, ())
        a.configure(f, "EDGE;2.1,0,1")
        self.assertEqual(a.steer(f, a.progress), {vk.VK_SPACE})

    def test_mounted_descent_then_first_prompt_then_confirmation(self):
        near = replace(self.frame, mount=1)
        high = replace(near, y=113.5, z=-4)
        self.feed.sample.side_effect = [
            replace(self.sample, ready=0),
            *self.landing_samples(),
            self.sample,
            self.sample,
            replace(self.sample, ms=1120),
            replace(self.sample, ms=1240, complete={5}, active={}),
        ]
        self.mover.next.side_effect = [near] * 6
        self.assertTrue(self.collector.collect(self.mover, high, self.box, ()))
        self.mover.keys.assert_any_call({vk.VK_CONTROL})
        self.mover.d.key.assert_called_once_with(ord("F"))
        self.mover.dismount.assert_not_called()

    def test_centered_at_box_height_waits_for_stable_ground(self):
        centered = replace(self.frame, mount=6, z=1)
        self.mover.next.side_effect = [replace(centered, mode="map")]
        self.feed.sample.return_value = replace(self.sample, ready=0)
        self.assertFalse(self.collector.collect(self.mover, centered, self.box, ()))
        self.mover.keys.assert_any_call(set())
        self.mover.plunge.assert_not_called()
        self.mover.d.key.assert_not_called()

    def test_above_box_steers_outward_without_ctrl_plunge_or_f(self):
        for height in (113.5, 180):
            self.mover.reset_mock()
            centered = replace(self.frame, mount=1, z=1, y=height)
            self.mover.next.side_effect = [replace(centered, mode="map")]
            self.feed.sample.return_value = replace(self.sample, ready=0)
            self.assertFalse(self.collector.collect(self.mover, centered, self.box, ()))
            self.mover.keys.assert_any_call({ord("D")})
            self.mover.plunge.assert_not_called()
            self.mover.d.key.assert_not_called()

    def test_prompt_prioritizes_pickup_above_height_gate(self):
        f = replace(self.frame, mount=6, x=2, z=1, y=104.1)
        self.mover.next.return_value = f
        self.feed.sample.side_effect = [
            replace(self.sample, floor=False),
            replace(self.sample, active={}, complete={5}),
        ]
        self.assertTrue(self.collector.collect(self.mover, f, self.box, ()))
        self.mover.d.key.assert_called_once_with(ord("F"))
        self.mover.d.turn.assert_not_called()
        self.mover.plunge.assert_not_called()

    def test_airborne_target_prompt_presses_f_without_turn_or_w(self):
        f = replace(self.frame, mount=6, x=2, z=1, y=103)
        self.mover.next.return_value = f
        self.feed.sample.side_effect = [
            replace(self.sample, ms=ms, floor=False) for ms in (1000, 1250, 1500)
        ] + [replace(self.sample, ms=1700, active={}, complete={5})]
        self.assertTrue(self.collector.collect(self.mover, f, self.box, ()))
        self.mover.keys.assert_any_call()
        self.mover.hold.assert_not_called()
        self.mover.d.turn.assert_not_called()
        self.mover.d.key.assert_called_once_with(ord("F"))
        self.assertFalse(
            any(c.args and ord("W") in c.args[0] for c in self.mover.keys.call_args_list)
        )

    def test_drift_or_low_altitude_cancels_t_at_last_check(self):
        high = replace(self.frame, mount=1, y=160, z=-4)
        for changed in (replace(high, z=1), replace(high, y=113.5), replace(high, in_battle=True)):
            driver = Mock(spot=self.box.point)
            driver.wait.return_value = changed
            mover = chests.ChestTravel(driver, Mock(), transit=True)
            mover.next = Mock(return_value=high)
            self.assertEqual(mover.plunge(high, self.box), changed)
            driver.key.assert_not_called()

    def test_high_arrival_dismounts_then_one_click_then_waits_for_f(self):
        driver = Mock(spot=self.box.point)
        mover = chests.ChestTravel(driver, Mock(), transit=True)
        high = replace(self.frame, mount=1, y=305, z=-4)
        driver.wait.side_effect = [high, replace(high, mount=0, grounded=False)]
        driver.key.return_value = 0.0
        mover.hold = Mock()
        mover.keys = Mock()
        mover.cancel_landing = Mock(side_effect=lambda f, *_: f)
        mover.board = Mock(side_effect=AssertionError("unexpected remount"))
        mover.next = Mock(
            side_effect=[
                high,
                replace(self.frame, y=302, z=-4, grounded=False),
                replace(self.frame, y=170, grounded=False),
                self.frame,
                self.frame,
                self.frame,
                self.frame,
            ]
        )
        self.feed.sample.side_effect = [
            replace(self.sample, ready=0),
            replace(self.sample, ready=0),
            self.sample,
            replace(self.sample, ms=1150),
            replace(self.sample, ms=1300, complete={5}, active={}),
        ]
        with patch("travel.time.monotonic", return_value=0.105):
            self.assertTrue(self.collector.collect(mover, high, self.box, ()))
        driver.pause.assert_called_once()
        self.assertAlmostEqual(driver.pause.call_args.args[0] + 0.105, 0.85)
        self.assertEqual([c.args[0] for c in driver.key.call_args_list], [ord("T"), "left", ord("F")])

    def test_plunge_taps_only_after_ground_report_before_f(self):
        driver = Mock(spot=self.box.point)
        mover = chests.ChestTravel(driver, Mock(), transit=True)
        high = replace(self.frame, mount=1, y=150, z=-4)
        air = replace(high, mount=0, grounded=False)
        low_air = replace(self.frame, y=100.4, grounded=False)
        landed = replace(self.frame, grounded=True)
        events = []
        mover.dismount = Mock(return_value=air)
        mover.next = Mock(side_effect=[high, air, low_air, landed, landed, landed, landed, landed])

        def tap(key, duration):
            self.assertGreaterEqual(mover.next.call_count, 4)
            self.assertLessEqual(duration, 0.26)
            events.append(key)

        mover.hold = Mock(side_effect=tap)
        mover.keys = Mock(
            side_effect=lambda keys=(): (
                events.append(ord("W")) if ord("W") in keys and ord("W") not in events else None
            )
        )
        driver.key.side_effect = events.append
        self.feed.sample.side_effect = [
            replace(self.sample, ready=0),
            replace(self.sample, ready=0),
            self.sample,
            replace(self.sample, ms=1300, complete={5}, active={}),
        ]
        self.assertTrue(self.collector.collect(mover, high, self.box, ()))
        self.assertEqual(events, ["left", ord("A"), ord("D"), ord("W"), ord("F")])

    def test_no_taps_on_roof_missing_ground_or_interruption(self):
        mover = chests.ChestTravel(Mock(spot=self.box.point), Mock(), transit=True)
        mover.hold = Mock()
        ground = replace(self.frame, grounded=True)
        for f in (
            replace(ground, grounded=None),
            replace(ground, grounded=False),
            replace(ground, y=108),
            replace(ground, mount=1),
            replace(ground, in_battle=True),
            replace(ground, current=500),
        ):
            mover.cancel_landing(f, self.box, self.frame.current)
        mover.hold.assert_not_called()
        mover.next = Mock(return_value=replace(ground, grounded=False))
        mover.cancel_landing(ground, self.box, self.frame.current)
        mover.hold.assert_called_once()

    def test_blocked_ctrl_flies_aside_then_descends_then_collects(self):
        high = replace(self.frame, mount=1, y=106, z=-4)
        side = replace(high, x=5, z=1)
        lower = replace(side, y=100)
        near = replace(lower, x=2, forward=(-1, 0, 0))
        self.mover.next.side_effect = [high, side, lower] + [near] * 7
        self.mover.board.return_value = high
        self.feed.sample.side_effect = (
            [replace(self.sample, ready=0)] * 3
            + [replace(self.sample, ms=t, ready=0, floor=True) for t in (300, 400, 500, 750)]
            + [
                replace(self.sample, ms=1000, floor=True),
                replace(self.sample, ms=1120, floor=True),
                replace(self.sample, ms=1240, active={}, complete={5}),
            ]
        )
        times = iter([0, 0, 0, 0, 2, 2, 2, 2, 2, 2, 2] + [3.1] * 50)
        with patch("chests.time.monotonic", side_effect=lambda: next(times)):
            self.assertTrue(self.collector.collect(self.mover, high, self.box, ()))
        moves = [c.args[0] for c in self.mover.keys.call_args_list if c.args and c.args[0]]
        self.assertEqual(moves[:3], [{vk.VK_CONTROL}, {ord("D"), ord("W")}, {vk.VK_CONTROL}])
        self.mover.plunge.assert_not_called()
        self.mover.d.key.assert_called_once_with(ord("F"))

    def test_side_approach_is_bounded_and_avoids_boss(self):
        f = replace(self.frame, z=1, mount=1)
        approach = chests.PickupApproach(self.box, [boss_avoid.Zone(5, 100, 1, radius=2)])
        self.assertTrue(approach.retry(f))
        self.assertEqual(approach.attempt, 2)
        self.assertTrue(approach.retry(f))
        self.assertTrue(approach.retry(f))
        self.assertFalse(approach.retry(f))

    def test_plunge_blocked_by_roof_remounts_and_flies_aside(self):
        high = replace(self.frame, mount=1, y=135, z=-4)
        roof = replace(high, mount=0, y=110)
        self.mover.plunge.return_value = roof
        self.mover.board.return_value = replace(roof, mount=1)
        self.mover.next.side_effect = [replace(roof, mode="map")]
        self.feed.sample.return_value = replace(self.sample, ready=0)
        self.assertFalse(self.collector.collect(self.mover, high, self.box, ()))
        self.mover.board.assert_called_once_with(roof)
        self.mover.keys.assert_any_call({ord("D"), ord("W")})
        self.mover.plunge.assert_called_once()
        self.mover.d.key.assert_not_called()

    def test_already_landed_does_not_attack(self):
        driver = Mock(spot=self.box.point)
        mover = chests.ChestTravel(driver, Mock(), transit=True)
        mover.dismount = Mock(return_value=self.frame)
        high = replace(self.frame, mount=1, y=160, z=-4)
        mover.hold = Mock()
        mover.next = Mock(side_effect=[high, replace(self.frame, grounded=True)])
        mover.plunge(high, self.box)
        mover.hold.assert_not_called()
        driver.key.assert_not_called()

    def test_no_interaction_for_other_prompts_or_lost_lock_on_chest(self):
        for sample in (
            None,
            replace(self.sample, ready=7),
            replace(self.sample, ready=-2),
            replace(self.sample, ready=-1),
        ):
            self.feed.sample.side_effect = [sample, replace(self.sample, active={})]
            self.assertFalse(
                self.collector.collect(self.mover, replace(self.frame, mount=1), self.box, ())
            )
        self.mover.d.key.assert_not_called()

    def test_combat_interrupts_pickup_dismounts_and_finishes_before_f(self):
        battle = replace(self.frame, mount=1, in_battle=True)
        idle = replace(battle, in_battle=False)
        driver = Mock(spot=self.box.point)
        mover = chests.ChestTravel(driver, Mock(), transit=True)
        foot = replace(battle, mount=0)
        mover.dismount = Mock(return_value=foot)
        mover.keys = Mock()
        mover.battle_check = Mock(return_value=idle)
        mover.next = Mock(side_effect=[battle] + [idle] * 5)
        self.assertTrue(mover.needs_battle(battle))

        def verify(key):
            self.assertEqual(key, ord("F"))
            mover.battle_check.assert_called_once_with(foot)
            self.assertEqual(self.feed.sample.call_count, 4)

        driver.key.side_effect = verify
        self.feed.sample.side_effect = [
            replace(self.sample, ready=-1),
            *self.landing_samples(),
            replace(self.sample, ms=1150),
            replace(self.sample, ms=1300),
            replace(self.sample, ms=1450, complete={5}, active={}),
        ]
        self.assertTrue(self.collector.collect(mover, self.frame, self.box, ()))
        driver.key.assert_called_once()
        mover.dismount.assert_called_once()
        self.assertTrue(mover.dismount.call_args.kwargs["for_combat"])
        self.assertNotIn({vk.VK_SPACE}, [c.args[0] for c in mover.keys.call_args_list if c.args])

    def test_mimic_delayed_dismount_waits_without_toggling_again(self):
        hit = replace(self.frame, mount=6, in_battle=True)
        foot = replace(hit, mount=0)
        driver = Mock(spot=self.box.point)
        driver.wait.side_effect = [hit, TimeoutError(), foot]
        driver.finish_chest_battle.return_value = self.frame
        mover = self.collector.mover(driver)
        mover.keys = Mock()
        self.assertIs(mover.finish_battle(hit), self.frame)
        driver.key.assert_called_once_with(ord("T"))
        driver.finish_chest_battle.assert_called_once_with(self.collector.plan, foot)

    def test_mimic_immediately_after_f_suspends_confirmation_until_fight_ends(self):
        battle = replace(self.frame, seq=2, in_battle=True)
        quiet = replace(self.frame, seq=3)
        mover = self.mover
        events = []
        mover.d.key.side_effect = lambda key: events.append(key)
        mover.next.side_effect = [battle]

        def finish(frame):
            self.assertEqual(frame, battle)
            self.assertEqual(self.feed.sample.call_count, 1)
            events.append("battle")
            return quiet

        mover.finish_battle.side_effect = finish
        self.feed.sample.side_effect = [
            self.sample,
            replace(self.sample, ms=1400, complete={5}, active={}),
        ]
        self.assertTrue(self.collector.collect(mover, self.frame, self.box, ()))
        self.assertEqual(events, [ord("F"), "battle"])

    def local_route(self, driver, legs=None):
        driver.prepare_opener.return_value = self.frame
        legs = legs or [chests.sweep.Leg(self.box.point, 0, None)]
        self.enterContext(patch("chest_routes.library", return_value=SimpleNamespace(selected="recording")))
        self.enterContext(patch("daily_chests.supports", return_value=False))
        self.enterContext(patch("chests.route_layout", return_value=(legs, self.frame)))

    def test_mounted_mimic_dismounts_lands_locks_and_attacks_before_confirmation(self):
        import combat
        import model
        import tracker
        from test_combat import Sim

        riding = replace(self.frame, mount=6)
        hit = replace(riding, mount=1, in_battle=True, scanned=True, foes={}, attackers={94401},
                      monsters={94401: model.Monster(94401, 0, 0, 100, 1)})
        sim = Sim(hit)
        driver = Mock(spot=self.box.point, interrupted=0)
        driver.finish_chest_battle.side_effect = lambda plan, f: tracker.Driver.finish_chest_battle(driver, plan, f)
        driver.prepare_opener.side_effect = lambda plan, f, **kwargs: f
        rot = chests.rotation
        self.collector.plan = rot.Plan((), (rot.Step(rot.XIAOYU, "attack"),), rot.End("timer", 1))
        mover = self.collector.mover(driver)
        mover.keys = Mock()
        events = []

        def press(key):
            events.append(key)
            if key == ord("T"):
                sim.f = replace(sim.f, mount=0, grounded=False)
            elif key == "left":
                self.assertTrue(sim.f.grounded)
                self.assertEqual(sim.f.locked, 94401)
                sim.f = replace(sim.f, locked=0, in_battle=False, monsters={}, attackers=set())

        def wait(predicate=lambda f: True, *args, **kwargs):
            sim.sleep(0.1)
            sim.f.motion_ms += 200
            if sim.f.mount == 0 and not sim.f.grounded and sim.f.motion_ms > 1600:
                self.assertFalse(predicate(sim.f))
                sim.f = replace(sim.f, grounded=True, motion_ms=sim.f.motion_ms + 200)
            self.assertTrue(predicate(sim.f))
            return sim.f

        driver.wait.side_effect = wait
        driver.key.side_effect = sim.on_press = press
        self.feed.sample.side_effect = [self.sample, replace(self.sample, ms=1600, complete={5}, active={})]
        with (
            patch("combat.Inputs", return_value=sim),
            patch("combat.time", sim),
            patch("combat.Battle.observe", side_effect=lambda: sim.f),
            patch("tracker.log"),
        ):
            self.assertTrue(self.collector.collect(mover, riding, self.box, ()))
        self.assertEqual(events, [ord("F"), ord("T"), "middle", "left"])
        self.assertTrue(driver.prepare_opener.call_args.kwargs["confirmed_idle"])
        self.assertFalse(sim.held)

    def test_delayed_enemy_on_last_box_uses_saved_plan_after_confirmed_pickup(self):
        driver = Mock(spot=self.box.point)
        self.local_route(driver)
        hit = replace(self.frame, seq=3, in_battle=True)
        driver.wait.return_value = hit
        driver.finish_chest_battle.return_value = self.frame
        self.collector.snapshot = Mock(return_value=(self.frame, self.sample))
        self.collector.collect = Mock(return_value=True)
        self.collector.plan = replace(chests.rotation.DEFAULT, break_time=1.2)
        with patch("chest_routes.recorded", return_value=[]):
            count = self.collector.run(driver, 101, {5: self.box})
        self.assertEqual(count, 1)
        self.assertEqual(self.daily.read(), {(101, 5): self.box})
        driver.finish_chest_battle.assert_called_once_with(self.collector.plan, hit)
        self.assertFalse(driver.wait.call_args.args[0](self.frame))
        self.assertTrue(driver.wait.call_args.args[0](hit))
        driver.key.assert_not_called()

    def test_flight_interrupt_fights_then_remounts_for_same_chest(self):
        driver = Mock(spot=self.box.point)
        mover = self.collector.mover(driver)
        mover.flying = True
        riding = replace(self.frame, mount=6)
        hit = replace(riding, in_battle=True, seq=2)
        foot = replace(hit, mount=0)
        driver.wait.return_value = hit
        mover.dismount = Mock(return_value=foot)
        driver.finish_chest_battle.return_value = self.frame
        mover.restore_ride = Mock(return_value=riding)
        self.assertEqual(mover.next(riding), riding)
        driver.finish_chest_battle.assert_called_once_with(self.collector.plan, foot)
        mover.restore_ride.assert_called_once_with(self.frame, initial=True)
        self.assertTrue(mover.flying)

    def test_turn_then_release_w_when_prompt_appears(self):
        back = replace(self.frame, mount=6, forward=(0, 0, -1))
        aligned = replace(back, seq=back.seq + 1, forward=(0, 0, 1))
        events = []
        clock = [0]
        held = set()

        def keys(desired=()):
            held.clear()
            held.update(desired)

        def sample(f):
            ms = next(stamps)
            clock[0] = ms / 1000
            if ms == 2000:
                return replace(self.sample, ms=ms, active={}, complete={5})
            return replace(self.sample, ms=ms, ready=5 if ms >= 1300 else 0)

        stamps = iter([600, 850, 1000, 1100, 1300, 1500, 1620, 1700, 2000])
        self.feed.sample.side_effect = sample
        self.mover.next.side_effect = lambda f: aligned if events else back
        self.mover.keys.side_effect = keys
        self.mover.d.turn.side_effect = lambda dx: events.append("turn")
        self.mover.d.key.side_effect = lambda k: events.append((clock[0], chr(k), ord("W") in held))
        with patch("chests.time.monotonic", side_effect=lambda: clock[0]):
            self.assertTrue(self.collector.collect(self.mover, back, self.box, ()))
        self.assertEqual(
            events,
            ["turn", (1.3, "F", False)],
        )
        self.assertFalse(held)

    def test_other_prompt_after_w_blocks_interaction(self):
        self.feed.sample.side_effect = [
            replace(self.sample, ready=0),
            replace(self.sample, ready=7, ms=1250),
            replace(self.sample, active={}, complete={5}, ms=1350),
        ]
        self.assertTrue(self.collector.collect(self.mover, self.frame, self.box, ()))
        self.mover.keys.assert_any_call({ord("W")})
        self.mover.d.key.assert_not_called()

    def test_near_chest_without_prompt_never_presses_f(self):
        self.feed.sample.side_effect = [
            *(replace(self.sample, ready=0, ms=t) for t in (1000, 1000, 1100, 1250, 1400, 1500)),
            replace(self.sample, ms=1800, active={}, complete={5}),
        ]
        self.assertTrue(self.collector.collect(self.mover, self.frame, self.box, ()))
        self.mover.d.key.assert_not_called()
        self.mover.d.scroll_interaction.assert_not_called()
        self.mover.board.assert_not_called()
        self.mover.keys.assert_any_call({ord("W")})

    def test_final_approach_uses_the_selected_interaction_only(self):
        driver = Mock(spot=self.box.point)
        mover = self.collector.mover(driver)
        mover.flying = True
        mover.pickup = chests.PickupInput(self.box, 1)
        mover.pickup_feed = self.feed
        frame = replace(self.frame, mount=6)
        with patch.object(chests.Travel, "next", return_value=frame):
            for ready in (0, -2, 7):
                self.feed.sample.return_value = replace(self.sample, ready=ready)
                mover.next(frame)
            driver.key.assert_not_called()
            driver.scroll_interaction.assert_not_called()
            self.feed.sample.return_value = replace(self.sample, selected=0, choices=(5, 0))
            mover.next(frame)
            driver.key.assert_called_once_with(ord("F"))
            driver.scroll_interaction.assert_not_called()

    def test_scroll_one_row_at_a_time_and_wait_for_selected_chest(self):
        def menu(ms, index):
            ready = 5 if index == 2 else 0
            line = f"101,101,{ms},{ready},1,{index},0,0,5;5,ChestSilver,0,100,1,1"
            return chests.decode(line, replace(self.frame, motion_ms=ms))

        self.feed.sample.side_effect = [
            menu(1000, 0), menu(1000, 0), menu(1300, 0), menu(1350, 1),
            menu(1400, 2), menu(1650, 2), menu(1750, 2),
            replace(self.sample, ms=1800, active={}, complete={5}),
        ]
        self.assertTrue(self.collector.collect(self.mover, self.frame, self.box, ()))
        self.assertEqual([c.args for c in self.mover.d.scroll_interaction.call_args_list], [(-1,), (-1,)])
        self.mover.d.key.assert_called_once_with(ord("F"))

    def test_scroll_up_then_chest_disappears_or_selection_is_invalid(self):
        pickup = chests.PickupInput(self.box, 1)
        for header in ("1000,0,1,2,0,5,0", "1300,0,1,1,0,0", "1700,5,1,0,0,5", "2000,5,1,-1,5"):
            line = f"101,101,{header};5,ChestSilver,0,100,1,1"
            f = replace(self.frame, motion_ms=int(header.split(",")[0]))
            pickup.press(self.mover, chests.decode(line, f))
        self.mover.d.scroll_interaction.assert_called_once_with(1)
        self.mover.d.key.assert_not_called()

    def test_repeat_stops_when_another_prompt_appears(self):
        self.feed.sample.side_effect = [
            *self.landing_samples(),
            self.sample,
            self.sample,
            replace(self.sample, ms=1300, ready=7),
            replace(self.sample, ms=1600, ready=-2),
            replace(self.sample, ms=1900, active={}, complete={5}),
        ]
        self.assertTrue(
            self.collector.collect(self.mover, replace(self.frame, mount=1), self.box, ())
        )
        self.mover.d.key.assert_called_once_with(ord("F"))

    def test_post_interaction_requires_three_distinct_absences(self):
        self.feed.sample.side_effect = [
            *self.landing_samples(),
            self.sample,
            replace(self.sample, ms=1100),
            *(replace(self.sample, ms=t, active={}) for t in (1200, 1200, 1300, 1400)),
        ]
        self.assertTrue(
            self.collector.collect(self.mover, replace(self.frame, mount=1), self.box, ())
        )
        self.assertEqual(self.feed.sample.call_count, 8)
        self.mover.d.key.assert_called_once_with(ord("F"))

    def test_nearby_first_and_only_cross_map_transfer_needed(self):
        driver = Mock()
        driver.prepare_opener.side_effect = lambda plan, frame, **kwargs: frame
        self.enterContext(patch("chest_routes.library", return_value=SimpleNamespace(selected="recording")))

        def nearby_route(world, boxes, *args, **kwargs):
            return [chests.sweep.Leg(boxes[5].point, 0, None)], None

        self.enterContext(patch("daily_chests.supports", return_value=False))
        self.enterContext(patch("chests.route_layout", side_effect=nearby_route))
        dest = replace(self.frame, world=100)
        other = replace(self.sample, active={5: self.remote}, remote={})
        home = (self.frame, self.sample)
        away = (dest, other)
        self.collector.snapshot = Mock(side_effect=[home, home, home, away, away])
        self.collector.collect = Mock(return_value=True)
        with patch("model.read", return_value=self.frame), patch("chests.ChestTravel"):
            chests.run_worlds(driver, self.collector)
        self.assertEqual([c.args[0].world for c in driver.transfer.call_args_list], [100])
        self.assertEqual(self.daily.read(), {(101, 5): self.box, (100, 5): self.remote})
        driver.transfer.reset_mock()
        self.collector.snapshot = Mock(side_effect=[home, home])
        with patch("model.read", return_value=self.frame):
            chests.run_worlds(driver, self.collector)
        driver.transfer.assert_not_called()

    def test_first_miss_walks_then_retries_after_delayed_ack_check(self):
        mover = chests.ChestTravel(Mock(spot=self.box.point), Mock(), transit=True)
        step = replace(self.frame, z=self.frame.z - 3)
        riding = replace(step, mount=6)
        mover.keys = Mock()
        mover.mount = Mock(side_effect=[self.frame, riding])
        mover.next = Mock(side_effect=[self.frame, step])
        self.assertEqual(mover.board(self.frame), riding)
        mover.keys.assert_any_call({ord("S")})
        self.assertEqual(mover.mount.call_count, 2)
        self.assertEqual(mover.mount.call_args.args[0], step)

    def test_delayed_mount_ack_does_not_walk(self):
        mover = chests.ChestTravel(Mock(spot=self.box.point), Mock(), transit=True)
        mover.mount = Mock(return_value=self.frame)
        mover.next = Mock(return_value=replace(self.frame, mount=6))
        mover.step_clear = Mock()
        self.assertTrue(mover.board(self.frame).mounted)
        mover.step_clear.assert_not_called()

    def test_live_combat_does_not_block_chest_route_selection(self):
        driver = Mock()
        hit = replace(self.frame, in_battle=True, locked=96250)
        self.feed.sample.return_value = self.sample

        def wait(ready, **kwargs):
            self.assertTrue(ready(hit))
            return hit

        driver.wait.side_effect = wait
        self.assertEqual(self.collector.snapshot(driver), (hit, self.sample))
        driver.finish_chest_battle.assert_not_called()

    def test_chest_recovers_while_locked_and_never_marks_a_blocked_pickup(self):
        driver = Mock()
        self.local_route(driver)
        hit = replace(self.frame, in_battle=True, locked=96250)
        driver.prepare_segment_retry.return_value = hit
        self.collector.snapshot = Mock(return_value=(self.frame, self.sample))
        self.collector.collect = Mock(side_effect=chests.RetrySegment("受阻"))
        with patch("chests.ChestTravel") as travel:
            self.assertEqual(self.collector.run(driver, 101, {5: self.box}), 0)
            travel.return_value.finish_battle.assert_not_called()
        self.assertEqual(driver.transfer.call_count, 2)
        self.assertTrue(all(c.args[1] is hit for c in driver.transfer.call_args_list))
        self.assertEqual(self.collector.collect.call_count, 2)
        self.assertFalse(self.daily.read())

    def test_stalled_mimic_after_confirmed_pickup_escapes_without_collecting_twice(self):
        driver = Mock()
        self.local_route(driver)
        hit = replace(self.frame, in_battle=True, locked=96250)
        driver.prepare_segment_retry.return_value = hit
        self.collector.snapshot = Mock(return_value=(self.frame, self.sample))
        self.collector.collect = Mock(return_value=True)
        self.collector.after_pickup = Mock(side_effect=chests.RetrySegment("宝箱怪无法接近"))
        self.assertEqual(self.collector.run(driver, 101, {5: self.box}), 1)
        self.collector.collect.assert_called_once()
        driver.transfer.assert_called_once()
        self.assertIs(driver.transfer.call_args.args[1], hit)
        self.assertEqual(self.daily.read(), {(101, 5): self.box})

    def test_two_misses_trigger_one_transfer_and_resume_same_box(self):
        driver = Mock()
        driver.prepare_opener.return_value = self.frame
        target = replace(self.box, z=65)
        sample = replace(self.sample, active={5: target})
        landing = replace(self.frame, x=15, z=target.z)
        self.collector.snapshot = Mock(
            side_effect=[(self.frame, sample), (self.frame, sample), (landing, sample)]
        )
        self.collector.collect = Mock(return_value=True)
        with (
            patch("chests.transfer_nodes", return_value={333: landing}),
            patch("chest_routes.library", return_value=SimpleNamespace(selected="recording")),
            patch("daily_chests.supports", return_value=False),
            patch("chests.route_layout", return_value=([chests.sweep.Leg(target.point, 0, 333)], None)),
            patch.object(
                chests.ChestTravel,
                "mount",
                side_effect=[self.frame] * 2,
            ) as mount,
            patch.object(chests.ChestTravel, "step_clear", return_value=self.frame) as walk,
            patch.object(
                chests.ChestTravel, "lift_off", return_value=replace(landing, mount=6, y=landing.y + 3)
            ) as lift,
            patch.object(chests.ChestTravel, "next", return_value=self.frame),
            patch.object(chests.ChestTravel, "approach", return_value=landing) as approach,
            patch.object(chests.ChestTravel, "keys"),
        ):
            self.assertEqual(self.collector.run(driver, 101, {5: target}, landed=333), 1)
        self.assertEqual(mount.call_count, 2)
        lift.assert_not_called()
        approach.assert_called_once_with(landing, target.point, keep_mount=True)
        walk.assert_called_once()
        driver.transfer.assert_called_once()
        self.assertEqual(driver.transfer.call_args.args[0], target.point)
        self.assertEqual(self.collector.collect.call_args.args[2], target)
        self.assertEqual(self.daily.read(), {(101, 5): target})

    def test_pickup_rejoins_saved_line_on_foot_and_preserves_bend(self):
        box = replace(self.box, id=6, x=8, z=18)
        boxes = {5: self.box, 6: box}
        section = SimpleNamespace(points=[self.box.point, chests.XYZ(0, 100, 18), box.point])
        legs = [chests.sweep.Leg(self.box.point, 0, None), chests.sweep.Leg(box.point, 0, None, section)]
        sample = replace(self.sample, active=boxes)
        off = replace(self.frame, x=9, z=8, forward=(-1, 0, 0))
        near = replace(off, x=0, forward=(0, 0, 1))
        turn = replace(near, z=18, forward=(1, 0, 0))
        end = replace(turn, x=8)
        self.collector.snapshot = Mock(side_effect=[(self.frame, sample), (off, sample)])
        self.collector.strict = self.collector.avoid = False
        self.collector.collect = Mock(return_value=True)
        self.collector.after_pickup = Mock()
        driver = Mock()
        driver.prepare_opener.return_value = self.frame
        with (
            patch("chest_routes.library", return_value=SimpleNamespace(selected="recording")),
            patch("daily_chests.supports", return_value=False),
            patch("chests.route_layout", return_value=(legs, None)),
            patch.object(chests.ChestTravel, "keys") as keys,
            patch.object(chests.ChestTravel, "follow_view", side_effect=lambda f, *_: f),
            patch.object(chests.ChestTravel, "next", side_effect=[
                off, off, near, replace(near, z=14), turn, end,
            ]),
            patch.object(chests.ChestTravel, "restore_ride", side_effect=AssertionError("early mount")),
            patch("chests.route_preview.Navigation.for_chest") as nav,
        ):
            self.assertEqual(self.collector.run(driver, 101, boxes), 2)
        self.assertEqual(next(c.args[0] for c in keys.call_args_list if c.args), {ord("W")})
        guide, along = nav.return_value.advance.call_args_list[0].args
        self.assertEqual(guide.at(along), chests.XYZ(0, 100, 8))
        self.assertIn(chests.XYZ(0, 100, 18), guide.points)
        self.assertIs(self.collector.collect.call_args.args[1], end)

    def test_chest_rejoin_mounts_for_long_leg_only_after_reaching_line(self):
        goal = replace(self.box.point, z=80)
        off = replace(self.frame, x=9, z=10, forward=(-1, 0, 0))
        near = replace(off, x=1, forward=(0, 0, 1))
        riding = replace(near, mount=6, y=105)
        end = replace(riding, x=0, z=80)
        mover = chests.ChestTravel(Mock(spot=goal), Mock(), transit=True)
        mover.rejoin_route = True
        mover.keys = Mock()
        mover.follow_view = lambda f, *_: f
        mover.next = Mock(side_effect=[off, off, near, end])
        mover.restore_ride = Mock(return_value=riding)
        self.assertIs(mover.fly(off, goal, (), [self.box.point, goal]), end)
        mover.restore_ride.assert_called_once_with(near, initial=True)
        self.assertFalse(mover.rejoin_route)

    def test_chest_rejoin_keeps_existing_mount(self):
        goal = replace(self.box.point, z=18)
        off = replace(self.frame, x=9, z=8, mount=6, forward=(-1, 0, 0))
        near = replace(off, x=0, forward=(0, 0, 1))
        end = replace(near, z=18)
        mover = chests.ChestTravel(Mock(spot=goal), Mock(), transit=True)
        mover.rejoin_route = True
        mover.keys = Mock()
        mover.follow_view = lambda f, *_: f
        mover.next = Mock(side_effect=[off, off, near, end])
        mover.restore_ride = mover.dismount = Mock(side_effect=AssertionError("mount changed"))
        self.assertIs(mover.fly(off, goal, (), [self.box.point, goal]), end)
        self.assertEqual(next(c.args[0] for c in mover.keys.call_args_list if c.args), {ord("W")})

    def test_chest_rejoin_stops_at_live_prompt(self):
        driver = Mock(spot=self.box.point)
        driver.wait.return_value = self.frame
        mover = chests.ChestTravel(driver, Mock(), transit=True)
        mover.rejoin_route = True
        mover.pickup = chests.PickupInput(self.box, 1)
        mover.pickup_feed = self.feed
        self.feed.sample.return_value = self.sample
        mover.keys = Mock()
        mover.restore_ride = Mock(side_effect=AssertionError("unexpected mount"))
        line = [chests.XYZ(0, 100, -50), self.box.point]
        self.assertIs(mover.fly(self.frame, self.box.point, (), line), self.frame)
        driver.key.assert_called_once_with(ord("F"))
        self.assertFalse(mover.flying)

    def test_short_ground_leg_does_not_mount_even_after_transfer(self):
        mover = chests.ChestTravel(Mock(spot=self.box.point), Mock(), transit=True)
        mover.board = Mock(side_effect=AssertionError)
        mover.lift_off = Mock(side_effect=AssertionError)
        mover.approach = Mock(return_value=self.frame)
        goal = replace(self.box.point, z=15)
        for mover.departure in (False, True):
            mover.fly(self.frame, goal, ())
            mover.approach.assert_called_with(self.frame, goal, keep_mount=True)

    def test_collect_on_foot_approaches_without_remount(self):
        self.feed.sample.side_effect = [
            replace(self.sample, ready=0), self.sample, replace(self.sample, complete={5}),
        ]
        start = replace(self.frame, z=-12, mount=0)
        self.assertTrue(self.collector.collect(self.mover, start, self.box, ()))
        self.mover.board.assert_not_called()
        self.mover.sprint.assert_called_once()
        self.mover.d.key.assert_called_once_with(ord("F"))

    def test_short_steep_leg_mounts_before_navigation(self):
        mover = chests.ChestTravel(Mock(spot=self.box.point), Mock(), transit=True)
        idle = replace(self.frame, mount=6)
        mover.mount = Mock(return_value=idle)
        mover.approach = Mock(return_value=idle)
        goal = replace(self.box.point, z=8, y=self.frame.y + 12)
        mover.fly(self.frame, goal, ())
        mover.mount.assert_called_once_with(self.frame)
        mover.approach.assert_called_once_with(idle, goal, keep_mount=True)
        battle = replace(self.frame, in_battle=True)
        mover.mount.side_effect = [battle, idle]
        mover.battle_check = Mock(return_value=self.frame)
        mover.fly(self.frame, goal, ())
        mover.battle_check.assert_called_once_with(battle)
        self.assertEqual(mover.approach.call_count, 2)

    def test_one_frame_mount_loss_does_not_resummon(self):
        driver = Mock(spot=self.box.point)
        mover = chests.ChestTravel(driver, Mock(), transit=True)
        mover.flying = True
        mover.board = Mock()
        riding = replace(self.frame, mount=6)
        driver.wait.side_effect = [self.frame, riding]
        self.assertEqual(mover.next(riding), riding)
        mover.board.assert_not_called()

    def test_landing_near_chest_finishes_on_foot_after_mount_loss(self):
        driver = Mock(spot=self.box.point)
        mover = chests.ChestTravel(driver, Mock(), transit=True)
        mover.flying = True
        mover.leg_goal = replace(self.box.point, z=12)
        mover.board = Mock(side_effect=AssertionError)
        driver.wait.return_value = self.frame
        self.assertEqual(mover.next(replace(self.frame, mount=6)), self.frame)
        hit = replace(self.frame, in_battle=True)
        mover.finish_battle = Mock(return_value=self.frame)
        self.assertEqual(mover.resume_leg(hit), self.frame)
        mover.finish_battle.assert_called_once_with(hit)

    def test_mount_loss_during_ascent_requires_remount_before_motion(self):
        riding = replace(self.frame, mount=6)
        mover = chests.ChestTravel(Mock(spot=self.box.point), Mock(), transit=True)
        mover.departure = True
        mover.lift_off = Mock(return_value=self.frame)
        mover.mount = Mock(return_value=riding)
        mover.approach = Mock(return_value=riding)
        goal = replace(self.box.point, z=35)
        mover.fly(riding, goal, ())
        mover.mount.assert_called_once_with(self.frame)
        mover.approach.assert_called_once_with(riding, goal, keep_mount=True)

    def test_deviation_rejoins_planned_order_instead_of_reordering_boxes(self):
        boxes = {i: replace(self.box, id=i, z=z) for i, z in [(1, 30), (2, 8), (3, 15)]}
        legs = chests.plan(boxes, {}, False, self.frame)
        self.assertEqual([l.spot.line for l in legs], [2, 3, 1])
        sample = replace(self.sample, active=boxes)
        start = (self.frame, sample)
        moved = (replace(self.frame, z=31), sample)
        self.collector.snapshot = Mock(side_effect=[start, moved, moved])
        self.collector.collect = Mock(return_value=True)
        driver = Mock()
        self.local_route(driver, legs)
        with patch("chests.ChestTravel"):
            self.collector.run(driver, 101, boxes)
        self.assertEqual([c.args[2].id for c in self.collector.collect.call_args_list], [2, 3, 1])

    def test_system_edit_and_user_recording_reach_driver(self):
        self.enterContext(patch("chest_routes.DATA", self.tmp))
        self.enterContext(patch("system_path.filename", return_value=self.tmp / "shape.json"))
        nodes = {333: SimpleNamespace(x=0, y=100, z=-1, id=333)}
        self.enterContext(patch("chests.transfer_nodes", return_value=nodes))
        self.collector.snapshot = Mock(return_value=(self.frame, self.sample))
        self.collector.collect = Mock(return_value=False)
        legs = chests.plan(self.sample.active, {}, False, self.frame)
        shape = chest_routes.geometry(101, legs, {}, self.frame)
        draft = shape.draft()
        knot = draft.edges[0].insert(0, 0.5, 107)
        knot.x = 3
        self.assertFalse(shape.changed(shape.edges[0]))
        self.enterContext(patch("chest_routes.filename", return_value=draft.file))
        chest_routes.save_geometry(draft)
        with patch("chests.ChestTravel") as mock:
            self.collector.run(Mock(), 101, self.sample.active)
            self.assertTrue(any(p.y == 107 for p in mock.return_value.fly.call_args.args[3]))
        capture = chest_routes.Recording(self.frame, 101, nodes, self.sample.active)
        capture.observe(replace(self.frame, x=3, z=0, motion_ms=1100))
        capture.observe(replace(self.frame, z=1, motion_ms=1200))
        capture.checkpoint()
        book = chest_routes.library(101)
        book.save("露台", capture.document())
        self.assertEqual(chest_routes.library(100).selected, "system")
        with patch("chests.ChestTravel") as mock:
            driver = Mock()
            driver.prepare_opener.return_value = self.frame
            self.collector.run(driver, 101, self.sample.active)
            driver.transfer.assert_called_once_with(self.box.point, self.frame, 333)
            self.assertEqual(mock.return_value.fly.call_args.args[3][1].x, 3)
        with self.assertRaises(ValueError):
            chest_routes.recorded(book, {5: replace(self.box, x=90)}, nodes)
        book.delete(book.selected)
        self.assertEqual(chest_routes.library(101).selected, "system")

    def test_page_edits_and_records(self):
        app = QApplication.instance() or QApplication([])
        self.enterContext(patch("chest_routes.DATA", self.tmp))
        self.enterContext(patch("system_path.filename", return_value=self.tmp / "shape.json"))
        nodes = {333: SimpleNamespace(x=0, y=100, z=-1, id=333)}
        self.enterContext(patch("chest_page.transfer_nodes", return_value=nodes))
        host = SimpleNamespace(
            frame=self.frame,
            worker=None,
            tasks=None,
            timer=Mock(),
            stop=Mock(),
            boss_settings=SimpleNamespace(avoid=False),
        )
        host.preview_check = QCheckBox()
        host.strict_check = QCheckBox()
        host.queue_preview = host.toggle_preview = host.toggle_strict = host.add_height_input = Mock()
        self.feed.file = self.tmp / "sample.txt"
        self.enterContext(patch("chest_routes.filename", return_value=self.tmp / "shape.json"))
        page = ChestPage(host)
        self.addCleanup(page.close)
        page.feed = self.feed
        page.daily = self.daily
        self.feed.sample.return_value = self.sample
        page.refresh()
        page.edit()
        self.assertTrue(page.chart.editing)
        self.assertFalse(page.save_button.isEnabled())
        page.chart.shape.edges[0].insert(0, 0.5, 108)
        page.chart.edited.emit()
        self.assertTrue(page.save_button.isEnabled())
        page.tick()
        page.save()
        self.assertFalse(page.save_button.isEnabled())
        self.assertEqual(page.chart.shape.edges[0].knots[1].y, 108)
        page.edit()
        page.adjust("reset")
        page.cancel()
        self.assertEqual(page.chart.shape.edges[0].knots[1].y, 108)
        page.record()
        self.assertFalse(page.save_button.isEnabled())
        host.frame = replace(self.frame, z=1, motion_ms=1200)
        page.tick()
        page.mark()
        self.assertTrue(page.save_button.isEnabled())
        page.name.setText("默认路径")
        self.assertFalse(page.save_button.isEnabled())
        page.name.setText("我的路径")
        self.assertTrue(page.save_button.isEnabled())
        page.save()
        self.assertFalse(page.save_button.isEnabled())
        self.assertFalse(page.busy())
        self.assertIn(5, page.chart.tracks)
        self.assertFalse(page.edit_btn.isEnabled())
        app.processEvents()

    def test_scan_launch_is_not_a_stationary_test(self):
        with (
            patch.object(launch, "game_pid", return_value=1),
            patch.object(launch, "is_elevated", return_value=False),
            patch.object(launch, "LOG", self.tmp / "out.log"),
            patch.object(launch, "CANCEL", self.tmp / "stop"),
            patch.object(launch.shell, "ShellExecuteEx", return_value={"hProcess": 123}) as run,
        ):
            self.assertEqual(launch.start(None, scheduled=True, scan_maps=True, daily_scan=True), 123)
        args = run.call_args.kwargs["lpParameters"]
        self.assertIn("--scan-maps", args)
        self.assertIn("--daily-scan", args)
        self.assertIn("--scheduled", args)
        self.assertNotIn("--test", args)

    def test_launch_dispatches_to_chests_only(self):
        token = "a" * 32
        with (
            patch.object(launch, "game_pid", return_value=1),
            patch.object(launch, "is_elevated", return_value=False),
            patch.object(launch, "LOG", self.tmp / "out.log"),
            patch.object(launch, "CANCEL", self.tmp / "stop"),
            patch.object(launch.shell, "ShellExecuteEx", return_value={"hProcess": 123}) as run,
        ):
            self.assertEqual(launch.start(None, chest_route=token, avoid_boss=True), 123)
        args = run.call_args.kwargs["lpParameters"]
        self.assertIn("--chests " + token, args)
        self.assertIn("--avoid-boss", args)
        self.assertNotIn("--test", args)

    def test_page_map_selection_does_not_limit_sweep_or_edit_path(self):
        app = QApplication.instance() or QApplication([])
        host = SimpleNamespace(
            frame=self.frame,
            worker=None,
            tasks=None,
            stop=Mock(),
            running=Mock(),
            ready_reason=lambda world: "",
            boss_settings=SimpleNamespace(avoid=True),
        )
        host.preview_check = QCheckBox()
        host.strict_check = QCheckBox()
        host.queue_preview = host.toggle_preview = host.toggle_strict = host.add_height_input = Mock()
        self.feed.file = self.tmp / "sample.txt"
        page = ChestPage(host)
        self.addCleanup(page.close)
        page.feed = self.feed
        page.daily = self.daily
        self.feed.sample.return_value = self.sample
        page.refresh()
        self.assertTrue(page.go.isEnabled())
        self.assertEqual(page.left_count(), 2)
        page.tabs.button(100).click()
        app.processEvents()
        self.assertEqual(len(page.chart.inactive), 47)
        self.assertIn(self.remote.point, page.chart.route)
        self.assertFalse(page.chart.editing)
        page.chart.picked.emit(47)
        self.assertEqual(page.list.currentRow(), 47)
        self.assertEqual(page.chart.selected, self.remote.point)
        host.frame = replace(self.frame, mode="map")
        page.tick()
        self.assertFalse(page.go.isEnabled())
        self.assertEqual(page.left_count(), 2)
        host.frame = self.frame
        self.feed.sample.return_value = replace(self.sample, complete={5}, active={})
        page.tick()
        self.assertEqual(self.daily.read(), {(101, 5): self.box})
        with patch("launch.start", return_value=Mock()) as start:
            page.go.click()
        start.assert_called_once_with(None, chest_route=self.feed.file.stem, avoid_boss=True)
        host.running.assert_called_once_with(True)
