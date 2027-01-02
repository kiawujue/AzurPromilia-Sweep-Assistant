"""Test direct pickup movement without live input or a game session."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, call, patch

import airpath
import chests
import eggs
from test_combat import state


class PickupRecoveryTests(TestCase):
    def setUp(self):
        self.top = replace(state(), world=101, mode="play", top_page="pageMainCity",
                           x=0, y=101.1, z=0, forward=(0, 0, 1), mount=0,
                           grounded=True, walk_enabled=True, locked=0, in_battle=False,
                           foot_sweep=True, surface_nav=True, motion_ms=1000)
        self.box = chests.Chest(101, 5, "ChestEnemies", 0, 100, 0)
        self.egg = eggs.Egg(101, 5, "EggRare", 0, 100, 0)
        self.mover = Mock(zones=())
        self.now = 0
        self.enterContext(patch.object(chests.time, "monotonic", side_effect=lambda: self.now))

    def hovering(self, pickup):
        frame = replace(self.top, mount=6, grounded=False, mount_feet=(1.45,102.6,0),
                        mount_speed=0, motion_ms=1300)
        sample = chests.Sample(1300, 5, {5:pickup.box}, set())
        feed = Mock()
        feed.sample.return_value = sample
        mover = chests.Collector(feed, True, Mock()).mover(Mock())
        mover.pickup, mover.pickup_feed = pickup, feed
        mover.keys = Mock()
        mover.dismount = Mock(return_value=self.top)
        pickup.hover = (1000, 1.45, 0)
        return mover, frame, sample

    def test_wall_prompt_does_not_stop_approach_or_authorize_dismount(self):
        for pickup in (chests.PickupInput(self.box, 1), eggs.EggInput(self.egg, 1)):
            mover, f, sample = self.hovering(pickup)
            mover._approaching = True
            self.assertFalse(mover._prompt_tick(f))
            mover.keys.assert_not_called()
            self.assertTrue(mover.fixed_interaction(replace(f, mount_feet=(11,102,0))))
            self.assertFalse(mover.fixed_interaction(replace(f, mount_feet=(14,102,0))))
            # Only the open side of #10001258 fits, regardless of sample order.
            def probe(frame, points, mode):
                if mode == "BESIDE":
                    return frame, []
                if mode == "PERCH":
                    if len(points) == 3:
                        return frame, []
                    self.assertEqual(len(points), 50)
                    return frame, [p for p in points[1:-1] if p.x < -.4 and p.z < -.9]
                self.assertEqual(mode, "SHORTCUT")
                start, end = points
                self.assertLess(end.x, -.4)
                self.assertLess(end.z, -.9)
                return frame, airpath.PassagePlan((start, chests.XYZ(1,106,-4), end))
            mover.passage_query = Mock(side_effect=probe)
            mover.track_chest_path = Mock(return_value=f)
            pickup.land(mover, f, sample)
            mover.dismount.assert_not_called()
            mover.d.key.assert_not_called()
            path = mover.track_chest_path.call_args.args[0]
            self.assertEqual(len(path.points), 3)
            self.assertTrue(path.surveyed)
            end = path.end
            safe = replace(f, mount_feet=(end.x,end.y,end.z), motion_ms=1500)
            pickup.hover = (1300,end.x,end.z)
            mover.passage_query = Mock(return_value=(safe, [end]))
            self.assertIs(pickup.land(mover, safe, sample), self.top)
            allowed = mover.dismount.call_args.kwargs["only_if"]
            self.assertTrue(allowed(safe))
            self.assertFalse(allowed(f))
            self.assertFalse(allowed(replace(safe, mount_speed=2)))
            mover.d.key.assert_not_called()

    def test_cart_uses_verified_side_beyond_normal_radius_and_rechecks_after_flight(self):
        pickup = chests.PickupInput(self.box, 8)
        mover, f, sample = self.hovering(pickup)
        def probe(frame, points, mode):
            if mode == "PERCH":
                return frame, []
            if mode == "BESIDE":
                request = airpath.Passage(frame, points, kind=mode)
                request.deadline = float("inf")
                bits = "".join("1" if p.x > 2.6 else "0" for p in points[1:-1])
                answer = replace(frame, airpath=request.token+" BESIDE "+bits)
                return frame, request.check(answer)
            self.assertEqual(mode, "SHORTCUT")
            return frame, airpath.PassagePlan(tuple(points))
        mover.passage_query = Mock(side_effect=probe)
        mover.track_chest_path = Mock(return_value=f)
        pickup.land(mover, f, sample)
        mover.dismount.assert_not_called()
        end = mover.track_chest_path.call_args.args[0].end
        self.assertGreater(end.x, 2.6)
        self.assertLessEqual(end.flat(self.box), 3.5)
        safe = replace(f, mount_feet=(end.x,106.5,end.z), motion_ms=1700)
        pickup.hover = (1400,end.x,end.z)
        self.assertFalse(pickup.can_land(safe, sample))
        self.assertIs(pickup.land(mover, safe, sample), self.top)
        allowed = mover.dismount.call_args.kwargs["only_if"]
        self.assertTrue(allowed(safe))
        self.assertFalse(allowed(f))
        self.assertFalse(allowed(replace(safe, mount_speed=1)))
        mover.d.key.assert_not_called()
        self.assertFalse(pickup.ready_on_foot(self.top, sample))
        self.assertTrue(pickup.ready_on_foot(self.top, replace(sample, ms=2000)))

    def test_mimic_uses_current_low_hover_from_either_side_only_with_fresh_support(self):
        for sign in (-1, 1):
            pickup = chests.PickupInput(self.box, 2)
            mover, f, sample = self.hovering(pickup)
            sole = (1.677*sign, 99.2, -2.036*sign)
            f = replace(f, mount_feet=sole)
            pickup.hover = (1000, sole[0], sole[2])
            def check(frame, points, mode):
                self.assertEqual(mode, "BESIDE")
                request = airpath.Passage(frame, points, kind=mode)
                request.deadline = float("inf")
                return frame, request.check(replace(frame, airpath=request.token+" BESIDE 1"))
            mover.passage_query = Mock(side_effect=check)
            self.assertIs(pickup.land(mover, f, sample), self.top)
            self.assertTrue(mover.dismount.call_args.kwargs["only_if"](f))
            self.assertFalse(pickup.can_land(f, sample))

    def test_mimic_surveys_full_area_and_tries_another_height_if_route_blocked(self):
        pickup = chests.PickupInput(self.box, 2)
        mover, f, sample = self.hovering(pickup)
        batches = []
        def check(frame, points, mode):
            if len(points) == 3 or mode == "PERCH":
                return frame, []
            if mode == "BESIDE":
                batch = points[1:-1]
                batches.append(batch)
                self.assertEqual(len({round(p.flat(self.box),3) for p in batch}), 48)
                self.assertEqual({(p.x>0,p.z>0) for p in batch},
                                 {(True,True),(False,False),(True,False),(False,True)})
                return frame, [p for p in batch if p.x < -2 and p.z > .4]
            self.assertEqual(mode, "SHORTCUT")
            if len(batches) == 1:
                raise airpath.QueryError("blocked")
            return frame, airpath.PassagePlan(tuple(points))
        mover.passage_query = Mock(side_effect=check)
        mover.track_chest_path = Mock(return_value=f)
        pickup.land(mover, f, sample)
        self.assertEqual(len(batches), 2)
        self.assertNotEqual(batches[0][0].y, batches[1][0].y)
        self.assertGreater(batches[0][0].flat(batches[1][0]), .1)
        self.assertIn(mover.track_chest_path.call_args.args[0].end, batches[1])
        mover.dismount.assert_not_called()

    def test_rejection_codes_are_diagnostic_only(self):
        mover, f, sample = self.hovering(chests.PickupInput(self.box, 2))
        start = chests.XYZ(*f.mount_feet)
        request = airpath.Passage(f, [start]*8+[chests.XYZ(0,100,0)], kind="BESIDE")
        request.deadline = float("inf")
        self.assertEqual(request.check(replace(f,airpath=request.token+" BESIDE GHZDWBM")), [])
        self.assertIn("下降受阻 1", request.landing_rejections)
        with self.assertRaises(airpath.QueryError):
            request.check(replace(f,airpath=request.token+" BESIDE GHZDW?1"))

    def test_blocked_turn_uses_checked_slide_and_reprobes_before_landing(self):
        pickup = eggs.EggInput(self.egg, 1)
        mover, f, sample = self.hovering(pickup)
        out = replace(f, mount_feet=(4,102.6,0))
        mover.passage_query = Mock(side_effect=[(f, []), (f,[chests.XYZ(1.4,102.6,0)]),
            airpath.QueryError("launch"), (f,(1,chests.XYZ(*f.mount_feet)))])
        mover.slide_exit = Mock(return_value=out)
        self.assertIs(pickup.land(mover, f, sample), out)
        self.assertEqual([c.args[-1] for c in mover.passage_query.call_args_list],
                         ["PERCH", "PERCH", "SHORTCUT", "EXIT"])
        mover.slide_exit.assert_called_once()
        self.assertIsNone(pickup.hover)
        mover.dismount.assert_not_called()

    def test_no_floor_timeout_or_obsolete_target_never_dismounts(self):
        pickup = chests.PickupInput(self.box, 1)
        mover, f, sample = self.hovering(pickup)
        mover.passage_query = Mock(return_value=(f, []))
        with self.assertRaisesRegex(chests.RetrySegment, "有支撑"):
            pickup.land(mover, f, sample)
        self.assertIsNone(mover.retry_watch)
        mover.passage_query.return_value = f, [chests.XYZ(*f.mount_feet)]
        mover.pickup_feed.sample.return_value = replace(sample, complete={5})
        pickup.land(mover, f, sample)
        self.now = 21
        with self.assertRaisesRegex(chests.RetrySegment, "超时"):
            pickup.land(mover, f, sample)
        mover.dismount.assert_not_called()
        mover.d.key.assert_not_called()

    def test_perch_reply_cannot_include_target_or_unchecked_positions(self):
        mover, f, _ = self.hovering(eggs.EggInput(self.egg, 1))
        start = chests.XYZ(*f.mount_feet)
        probes = [start, start, chests.XYZ(-1.4,102.6,0), chests.XYZ(0,100,0)]
        q = airpath.Passage(f, probes, kind="PERCH")
        q.deadline = float("inf")
        self.assertEqual(q.check(replace(f,airpath=q.token+" PERCH 01")), [probes[2]])
        for msg in ("PERCH 101", "PADS 11", "PERCH x0"):
            with self.assertRaises(airpath.QueryError):
                q.check(replace(f,airpath=q.token+" "+msg))

    def test_mimic_coasts_into_core_then_nudges_out_and_rechecks_before_t(self):
        p = chests.PickupInput(self.box, 5)
        sample = chests.Sample(1000, 5, {5:self.box}, set())
        self.mover.dismount.return_value = self.top
        def step(stamp, gap, speed=0):
            f = replace(self.top, mount=6, grounded=False, motion_ms=stamp,
                        mount_feet=(gap, 103.86, 0), mount_speed=speed)
            p.approach_landing(self.mover, f, replace(sample, ms=stamp))
            return f
        step(1000, 1.76, 3)
        step(1100, 1.15)
        core = step(1200, .72)
        self.mover.keys.assert_any_call({ord("D")})
        step(1500, 1.0)
        step(1700, 1.4)
        step(1800, 1.43)
        self.mover.dismount.assert_not_called()
        stable = step(1900, 1.42)
        self.mover.dismount.assert_called_once()
        allowed = self.mover.dismount.call_args.kwargs["only_if"]
        self.assertTrue(allowed(stable))
        self.assertFalse(allowed(core))
        self.assertFalse(allowed(replace(stable, mount_speed=3)))
        self.assertFalse(allowed(replace(stable, mount_feet=(2.1, 101, 0))))

    def test_core_including_exact_centre_moves_out_not_down(self):
        for x in (0, .8, -.8):
            p = chests.PickupInput(self.box, 1)
            sample = chests.Sample(1000, 5, {5:self.box}, set())
            frame = replace(self.top, mount=6, mount_feet=(x, 101, 0), mount_speed=0)
            p.approach_landing(self.mover, frame, sample)
            self.mover.dismount.assert_not_called()
            self.assertEqual(self.mover.keys.call_args_list[-2], call({ord("D" if x >= 0 else "A")}))
            self.mover.keys.assert_called_with()

    def test_sixth_mimic_turns_walks_and_only_presses_f_on_selection(self):
        # At 0.96 m and +0.37 m the previous approach skipped walking entirely.
        beside = replace(self.top, x=-.96, y=100.37, seq=1)
        aligned = replace(beside, forward=(1, 0, 0), seq=2)
        arrived = replace(aligned, x=-.55, seq=3)
        self.mover.next.side_effect = [aligned, arrived, replace(arrived, seq=4)]
        commands = []
        self.mover.d.turn.side_effect = lambda dx: commands.append("turn")
        self.mover.keys.side_effect = lambda held=(): commands.append("W" if held else "up")
        self.mover.d.key.side_effect = lambda key: commands.append(chr(key))
        sample = chests.Sample(1000, 0, {5:self.box}, set())
        feed = Mock()
        feed.sample.side_effect = [sample, replace(sample, ms=1100, ready=7),
                                   replace(sample, ms=1300, ready=5),
                                   replace(sample, ms=1450, active={}, complete={5})]
        collector = chests.Collector(feed, True, Mock())
        with patch("chests.landing_preview"), patch("chests.remember_station"):
            self.assertTrue(collector.collect(self.mover, beside, self.box, (),
                                              chests.PickupInput(self.box, 6)))
        self.assertEqual([c for c in commands if c != "up"], ["turn", "W", "F"])
        self.assertEqual(commands[commands.index("F")-1], "up")
        self.mover.d.transfer.assert_not_called()
        self.mover.board.assert_not_called()

    def walk(self, pickup, times, *, x=0, z=-.96, last=None):
        walk = last or chests.PickupWalk(pickup)
        for t in times:
            self.now = t
            frame = replace(self.top, x=x, y=100, z=z, seq=100+int(t*1000))
            sample = chests.Sample(frame.seq, 0, {5:pickup.box}, set())
            walk.step(self.mover, frame, sample)
        return walk

    def jumps(self):
        return self.mover.keys.call_args_list.count(call({ord("W"), chests.vk.VK_SPACE}))

    def test_egg_jumps_after_two_seconds_not_before_and_only_once(self):
        pickup = eggs.EggInput(self.egg, 1)
        w = self.walk(pickup, [0, .4, .8, 1, 1.5, 1.99])
        self.assertEqual(self.jumps(), 0)
        self.walk(pickup, [2], last=w)
        self.assertEqual(self.jumps(), 1)
        self.walk(pickup, [2.1, 3, 4.1, 6], last=w)
        self.assertEqual(self.jumps(), 1)
        self.mover.keys.assert_called_with()
        self.mover.d.key.assert_not_called()

    def test_egg_walk_jump_land_then_f_on_fresh_selection(self):
        self.mover.pickup = eggs.EggInput(self.egg, 1)
        beside = replace(self.top, y=100, z=-.96, seq=0)
        feed = Mock()
        def read(frame):
            return eggs.Sample(1000 + frame.seq*100, 5 if frame.seq >= 21 else 0, {5:self.egg}, set())
        def advance(after, **kwargs):
            seq = after + 1
            self.assertLessEqual(seq, 22)
            self.now = seq / 10
            return replace(beside, seq=seq, grounded=seq != 21)
        feed.sample.side_effect = read
        self.mover.d.wait.side_effect = advance
        with patch("eggs.finish_animation", return_value=beside) as finish:
            self.assertIs(eggs._collect(self.mover, feed, self.egg, 1, beside), beside)
        self.assertEqual(self.jumps(), 1)
        self.mover.d.key.assert_called_once_with(ord("F"))
        self.assertEqual(self.mover.pickup.last_press, 3200)
        self.mover.keys.assert_called_with()
        finish.assert_called_once()

    def test_motion_restarts_egg_watch_and_prompt_cancels_jump(self):
        pickup = eggs.EggInput(self.egg, 1)
        w = self.walk(pickup, [0, .5, 1])
        self.walk(pickup, [1.5, 2, 3.49], z=-.65, last=w)
        self.assertEqual(self.jumps(), 0)
        self.now = 3.5
        w.step(self.mover, replace(self.top, seq=9000, z=-.65, y=100),
               chests.Sample(4000, 5, {5:self.egg}, set()))
        self.mover.keys.assert_called_with()
        self.assertEqual(self.jumps(), 0)
        self.walk(pickup, [3.6, 4, 5], z=-.65, last=w)
        self.assertEqual(self.jumps(), 0)

    def test_never_jump_for_mimic_or_after_pressing_f(self):
        for pickup in (chests.PickupInput(self.box, 1), eggs.EggInput(self.egg, 1, last_press=10)):
            self.walk(pickup, [0, .4, .8, 1.2, 1.6, 2, 2.4, 3])
            self.assertEqual(self.jumps(), 0)

    def test_no_input_on_unsafe_or_stale_pickup(self):
        for pickup in (chests.PickupInput(self.box, 1), eggs.EggInput(self.egg, 1)):
            w = chests.PickupWalk(pickup)
            sample = chests.Sample(1000, 0, {5:pickup.box}, set())
            for changes in ({"grounded":False}, {"walk_enabled":False}, {"in_battle":True},
                            {"network_wait":True}, {"world":100}, {"mount":6}):
                w.step(self.mover, replace(self.top, **changes), sample)
            w.step(self.mover, self.top, replace(sample, active={}))
            w.step(self.mover, self.top, replace(sample, complete={5}))
        self.mover.d.pause.assert_not_called()
        self.mover.d.turn.assert_not_called()
        self.mover.d.key.assert_not_called()

    def test_direct_approach_uses_full_timeout_and_releases_w_on_cancel(self):
        for pickup in (chests.PickupInput(self.box, 1), eggs.EggInput(self.egg, 1)):
            w = self.walk(pickup, [0, 1, 2, 3, 5, 8, 10, 11.9])
            with self.assertRaises(chests.PickupStalled):
                self.walk(pickup, [12], last=w)
            self.mover.keys.assert_called_with()
        self.mover.d.pause.side_effect = RuntimeError("停止")
        with self.assertRaisesRegex(RuntimeError, "停止"):
            self.walk(chests.PickupInput(self.box, 1), [0], z=0)
        self.mover.keys.assert_called_with()
