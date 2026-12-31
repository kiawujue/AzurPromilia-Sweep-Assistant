"""Flight control and verified ground handoffs. No game or input devices required."""

from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import airpath
import ground_route
import route_preview
import travel
from following import XYZ
from model import Frame

START = XYZ(0., 10., 0.)
END = XYZ(0., 10., 60.)
W = ord("W")
UP = travel.vk.VK_SPACE
DOWN = travel.vk.VK_CONTROL


def mounted(**kwargs):
    f = Frame(1, 100, 0, 10, 0, 1920, 1080, "play", in_battle=False, mount=6,
              mount_feet=(0, 10, 0), mount_below=2.5, foot_sweep=True, surface_nav=True,
              forward=(0, 0, 1), mount_speed=9, motion_ms=100)
    return replace(f, **kwargs)


class HeightTests(TestCase):
    def test_lost_vertical_hold_restarts_once_then_requires_sustained_stillness(self):
        # Station 5 at -112.035,127.202,-445.585 was frozen for 12.1 s.
        for sign, key in ((1, UP), (-1, DOWN)):
            here = XYZ(-112.035,127.202,-445.585)
            gate = replace(here, y=here.y+sign*4.71)
            goal = replace(gate, z=gate.z+22.)
            path = travel.Path([here,gate,goal], preserve=True)
            window = airpath.FlightWindow(path, path.length, ())
            window.safe = path.length
            window.check = Mock(return_value=True)
            window.wall_contact = Mock(return_value=None)
            window.round_ahead = window.redirect = Mock(return_value=None)
            frame = mounted(x=here.x,y=here.y,z=here.z,mount_feet=(here.x,here.y,here.z),
                            motion_ms=1000,mount_speed=0,top_page="pageMainCity")
            mover = travel.Travel(Mock(spot=goal,interrupted=0),Mock(),transit=True)
            mover.pan_route = Mock(return_value=0.)
            actions = []
            now = 1.
            def step(f):
                nonlocal now
                now += .1
                self.assertLess(now, 7.)
                return replace(f,seq=f.seq+1,motion_ms=f.motion_ms+100)
            def keys(desired=()):
                if mover.held != set(desired):
                    actions.append(set(desired))
                mover.held = set(desired)
            mover.keys, mover.next = keys, step
            mover.replay_speed = lambda f,desired,*args: keys(desired)
            with (patch("travel.time.monotonic",side_effect=lambda:now),
                  patch("travel.background.enabled",True),
                  patch("travel.background.channel.resume_motion") as resume):
                with self.assertRaisesRegex(travel.ChestFlightStalled, "脚底位移不足"):
                    mover.track_chest_path(path,frame,0,window=window)
            self.assertGreaterEqual(now,4.)
            self.assertEqual(actions,[{key},set(),{key},set()])
            window.check.assert_not_called()
            window.wall_contact.assert_not_called()
            window.redirect.assert_not_called()
            window.round_ahead.assert_not_called()
            resume.assert_not_called()
            mover.d.transfer.assert_not_called()

    def test_stillness_uses_xyz_and_fresh_ticks_instead_of_distance_to_vertex(self):
        watch = travel.FlightStillness()
        for axis in ("x","y","z"):
            for i in range(80):
                current = mounted(motion_ms=i*100, **{axis: i*.1})
                self.assertLess(watch.observe(current,{87}),1.)
        for i in range(30):
            self.assertLess(watch.observe(current,{87}),1.)
        self.assertEqual(watch.observe(current,set()),0.)
        for i in range(31):
            seconds = watch.observe(mounted(x=.05*(i%2),motion_ms=i*100),{87})
        self.assertEqual(seconds,3.)
        self.assertEqual(watch.observe(mounted(motion_ms=5000),{87}),0.)

    def test_stalled_shaft_skips_blocked_side_and_checks_both_new_chords(self):
        gate = XYZ(0,15,0)
        path = travel.Path([START,gate],preserve=True)
        window = airpath.FlightWindow(path,path.length,())
        hit = airpath.Obstruction((START,gate),0,path.length,"VERTICAL")
        f = mounted(mount_speed=0)
        mover = travel.Travel(Mock(spot=gate),Mock())
        mover.keys = Mock()
        mover.next = Mock(return_value=f)
        mover.passage_query = Mock(side_effect=[(f,airpath.Inspection("HIT",2,"LINE")),
                                                (f,airpath.Inspection("CLEAR",2))])
        _, plan = mover.repair_flight(window,hit,f,0,terminal=True)
        left,right = mover.passage_query.call_args_list
        self.assertEqual([left.args[2],right.args[2]],["SWEEP","SWEEP"])
        self.assertNotEqual(left.args[1][1],right.args[1][1])
        self.assertEqual(plan.flight, right.args[1])
        self.assertEqual((plan.flight[0],plan.flight[-1]),(START,gate))

    def test_camera_limit_splits_long_grade_on_the_clear_side_of_the_ledge(self):
        bottom,top = XYZ(512.5,177.5,320.5),XYZ(490.,272.,330.)
        climb = ground_route.flight_grades([bottom,top])
        self.assertEqual(len(climb), 3)
        self.assertEqual((climb[0],climb[-1]),(bottom,top))
        self.assertEqual(bottom.flat(climb[1]),0.)
        self.assertGreater(climb[1].y,bottom.y)
        self.assertAlmostEqual((top.y-climb[1].y)/top.flat(bottom),1.65)
        self.assertEqual(ground_route.flight_grades([top,bottom]),climb[::-1])
        self.assertEqual(ground_route.flight_grades(climb),climb)
        short = [START,XYZ(1.5,24.,0.),XYZ(1.5,18.,0.),END]
        self.assertEqual(ground_route.flight_grades(short), short)

    def test_column_holds_both_directions_until_single_release(self):
        for sign, key in ((1, UP), (-1, DOWN)):
            with self.subTest(sign=sign):
                control = travel.FlightMotion()
                goal = XYZ(0, 10+sign*30, 0)
                for i in range(28):
                    t = i*.1
                    f = mounted(y=10+i*sign, motion_ms=100+100*i)
                    control.observe(f, t)
                    keys = {key}
                    control.trim_altitude(f, keys, START, goal, t, column=True)
                    self.assertEqual(keys, {key} if i <= 26 else set())
                for i, offset in enumerate((27.9, 28.6, 29.1, 29.4), 28):
                    f = mounted(y=10+sign*offset, motion_ms=100+100*i)
                    control.observe(f, i*.1)
                    keys = {key}
                    control.trim_altitude(f, keys, START, goal, i*.1, column=True)
                    self.assertEqual(keys, set())

    def test_drift_trims_do_not_cancel_direction_or_reverse_at_vertex(self):
        for sign, key, opposite in ((1, UP, DOWN), (-1, DOWN, UP)):
            control = travel.FlightMotion()
            for t in (0., .10, .21, .42):
                keys = {W, key}
                control.trim_altitude(mounted(y=10-1.4*sign), keys, START, END, t)
                self.assertEqual(keys, {W, key} if t < .2 else {W})
            for t in (.54, .71, .85, 1.):
                keys = {W, opposite}
                control.trim_altitude(mounted(y=10+1.4*sign), keys, END, XYZ(10,10,70), t)
                self.assertEqual(keys, {W} if t < 1. else {W, opposite})

    def test_ramp_keeps_closing_measured_height_deficit_without_reversing(self):
        for sign,key in ((1,UP),(-1,DOWN)):
            motion = travel.FlightMotion()
            motion.step_start = mounted()
            motion.vz,motion.vertical = 10.,sign*2.
            goal = XYZ(0,10+sign*22,60)
            for t in (0.,.12,.24,.36,.48):
                keys = {W,key}
                motion.trim_altitude(mounted(y=10-sign*1.5),keys,START,goal,t)
                self.assertEqual(keys,{W,key} if t<.38 else {W})

    def test_correct_grade_is_not_a_flat_overshoot(self):
        for rise in (0., 24.):
            motion = travel.FlightMotion()
            motion.step_start = mounted()
            motion.vz, motion.vertical = 10., 4.
            keys = {W, UP}
            motion.trim_altitude(mounted(y=9.), keys, START, XYZ(0,10+rise,60), 1.)
            self.assertEqual(keys, {W, UP} if rise else {W})

    def test_unresponsive_or_disturbed_ride_does_not_rearm_stale_buttons(self):
        motion = travel.FlightMotion()
        motion.step_start = mounted(mount_speed=6.)
        current = mounted(motion_ms=210, mount_speed=4.)
        for f in (replace(current, in_battle=True), replace(current, motion_ms=100),
                  replace(current, swimming=True), replace(current, walk_enabled=False)):
            self.assertFalse(motion.resume_needed(f, {W}, {W}, stalled=True))
        self.assertFalse(motion.resume_needed(current, {W, UP}, {W}))
        self.assertTrue(motion.resume_needed(current, {W}, {W}))
        self.assertFalse(motion.resume_needed(current, {W}, {W}, stalled=True))


class FlightSafetyTests(TestCase):
    def setUp(self):
        self.path = travel.Path([START, END], strict=True, preserve=True)
        self.window = airpath.FlightWindow(self.path, self.path.length, ())
        self.addCleanup(self.window.close)

    def test_wall_requires_fresh_hits_at_one_position_and_reset_on_clear(self):
        with patch.object(airpath, "Passage") as probe:
            hit = airpath.Inspection("HIT", 1, "END")
            probe.return_value.check.return_value = hit
            def check(t, z=0.):
                return self.window.wall_contact(mounted(motion_ms=t, mount_feet=(0,10,z)), 1, 0.)
            for t in (0,120,120,240):
                self.assertIsNone(check(t))
            self.assertEqual(probe.call_args.args[1], (START, XYZ(0,10,2.25)))
            self.assertIsNone(check(400,.35))
            self.assertIsNone(check(550,.35))
            probe.return_value.check.return_value = airpath.Inspection("CLEAR",1,"")
            self.assertIsNone(check(700,.35))
            probe.return_value.check.return_value = hit
            for t in (850,1000,1150):
                self.assertIsNone(check(t,.35))
            obstruction = check(1300,.35)
            self.assertEqual(obstruction.contact,"LINE")
            self.assertIsNone(self.window.contact_probe)

    def test_turn_detour_restores_only_after_the_second_swept_chord(self):
        point = XYZ(0.,10.,20.)
        path = travel.Path([START,point,END], strict=True, preserve=True)
        window = airpath.FlightWindow(path,path.length,())
        self.addCleanup(window.close)
        window.safe = path.length
        f = mounted(z=21,mount_feet=(0,10,21))
        with patch.object(airpath.route_preview,"write"):
            window.redirect(f,1,19.99)
        self.assertGreater(len(window.targets),1)
        join = window.targets[0]
        reply = window.turn.token+" AHEAD 1 0 10 21 2.4 10 28"
        self.assertEqual(window.redirect(replace(f,airpath=reply),1,19.99),0.)
        self.assertEqual(window.path.points[1], XYZ(2.4,10.,28.))
        self.assertIsNone(window.resume(window.path.marks[1]))
        self.assertEqual(window.resume(window.path.marks[2]),join)
        self.assertIs(window.path,path)
        self.assertEqual(window.safe,path.length)

    def test_passed_vertex_preempts_far_repair_without_extending_clearance(self):
        corner = XYZ(0.,10.,20.)
        path = travel.Path([START,corner,END], strict=True, preserve=True)
        window = airpath.FlightWindow(path,path.length,())
        self.addCleanup(window.close)
        window.safe = 48.
        f = mounted(x=3.,z=21.,mount_feet=(3,10,21))
        window.rig = airpath.occupants(f)
        window.blocked = airpath.Obstruction((path.at(48.),END),48.,60.,"LINE")
        window.repair = previous = Mock()
        with patch.object(airpath.route_preview,"write"), patch("airpath.time.monotonic",return_value=4.):
            window.redirect(f,1,19.99)
            previous.close.assert_called_once()
            self.assertIsNone(window.blocked)
            self.assertEqual(window.turn.kind,"AHEAD")
            self.assertLessEqual(max(window.targets),48.)
            self.assertIs(window.check(f,19.99),True)
            self.assertIsNone(window.query)
            window.close_turn()
            self.assertIs(window.check(f,19.99),True)
            self.assertEqual(window.query.kind,"SWEEP")
            self.assertEqual(window.query.points[0],path.at(48.))
        self.assertEqual(window.safe,48.)

    def test_nearby_obstruction_keeps_priority_over_an_intercept(self):
        path = travel.Path([START,XYZ(0.,10.,20.),END], strict=True,preserve=True)
        window = airpath.FlightWindow(path,path.length,())
        self.addCleanup(window.close)
        window.safe = 30.
        window.blocked = hit = airpath.Obstruction((path.at(30.),END),30.,60.,"LINE")
        window.repair = Mock()
        window.redirect(mounted(x=3.,z=21.,mount_feet=(3,10,21)),1,19.99)
        self.assertIsNone(window.turn)
        self.assertIs(window.blocked,hit)
        window.repair.close.assert_not_called()

    def test_cut_inside_an_obstacle_repairs_only_the_local_approach(self):
        path = travel.Path([START,XYZ(0,20,40),XYZ(12,30,65),XYZ(32,34,75),XYZ(42,30,82)],
                           strict=True,preserve=True)
        window = airpath.FlightWindow(path,path.length,())
        self.addCleanup(window.close)
        window.safe = a = path.marks[2]
        window.blocked = airpath.Obstruction((path.at(a),path.at(a+6)),a,a+6,"END")
        with patch.object(airpath.route_preview,"write"):
            self.assertIsNone(window.repair_ahead(mounted(),4.,terminal=True))
        self.assertEqual(window.repair.kind,"MEND")
        self.assertEqual(window.repair.points[0],path.points[2])
        self.assertEqual(window.repair.points[-1],path.points[3])

    def test_mid_flight_resume_keeps_the_clear_bends_of_leg_38(self):
        points = [XYZ(556.5,169.5,-43.5),XYZ(568.5,181.5,-32.5),XYZ(598,204,-22),
                  XYZ(606,212,-22),XYZ(622,220,-14),XYZ(634,224,2),XYZ(637.4,219.909,11.12)]
        here = XYZ(573.587,191.888,-32.072)
        self.assertEqual(ground_route.remaining(points,here), [here,*points[2:]])
        self.assertIsNone(ground_route.remaining(points,XYZ(573.,80.,-32.)))

    def test_real_spawn_change_keeps_only_proven_approach(self):
        self.window.safe = 55.
        point = XYZ(3.,11.,62.)
        self.assertEqual(self.window.retarget(mounted(),9.,point),9.)
        self.assertEqual(self.window.safe,35.)
        self.assertEqual(self.window.path.points[-2:], [XYZ(0.,10.,35.),point])
        self.assertIsNone(self.window.original)

    def test_air_to_ground_plan_checks_source_clear_drop_and_exact_endpoint(self):
        goal = XYZ(0.,5.,30.)
        query = airpath.Passage(mounted(),(START,goal),kind="HYBRID")
        reply = "HYBRID 2 2 0 UNITY|0 10 0|0 7.82 21|0 5 21|0 5 30"
        plan = query.plan(reply)
        self.assertEqual(plan.source, "UNITY")
        self.assertEqual(plan.flight[-1].flat(plan.walk[0]),0.)
        self.assertEqual(plan.walk[-1],goal)
        for invalid in (reply.replace("UNITY","UNKNOWN"), reply.replace("7.82","8.82"),
                        reply.replace("5 30","5 29"), reply.replace("0 5 21","4 5 21")):
            with self.assertRaises(airpath.QueryError):
                query.plan(invalid)

    def test_landing_gate_above_ground_has_clearance_limits(self):
        goal = XYZ(0.,5.,30.)
        query = airpath.Passage(mounted(),(START,goal),kind="LAND")
        for x,y in ((0.,5.1),(3.,105.),(3.1,7.),(0.,105.1),(0.,4.9)):
            response = f"OK 2 0|0 10 0 START|{x} {y} 30 CLEAR"
            if x <= 3 and 5 < y <= 105:
                self.assertEqual(query.plan(response).flight[-1],XYZ(x,y,30.))
            else:
                with self.assertRaises(airpath.QueryError):
                    query.plan(response)


class GroundApproachTests(TestCase):
    def setUp(self):
        self.frame = mounted(mount=0,mount_feet=None,grounded=True,swimming=False,walk_enabled=True)
        self.pin = XYZ(0,10,3.09)
        self.mover = travel.Travel(Mock(),Mock(),transit=True)
        self.mover.spawn_pin = SimpleNamespace(confirmed=True,point=self.pin)
        self.mover.ground_destination = self.pin
        self.mover.keys = Mock()

    def test_short_launch_run_dashes_after_forward_motion_and_releases_before_mount(self):
        for kind in ("open", "corridor", "join"):
            with self.subTest(kind=kind):
                mover = travel.Travel(Mock(), Mock(), transit=True)
                idle = replace(self.frame,mount_permission="idle",z=0.,motion_ms=1000)
                goal = XYZ(0,10,6.1)
                path = travel.Path([START,goal,XYZ(0,21,6.1)],preserve=True)
                now = 1.
                events = []
                def step(frame):
                    nonlocal now
                    now += .1
                    self.assertLess(now,4.)
                    return replace(frame,seq=frame.seq+1,motion_ms=frame.motion_ms+100,
                                   z=frame.z+(.45 if W in mover.held else 0.))
                def board(f,**kwargs):
                    self.assertFalse(mover.held)
                    return replace(f,mount=6)
                mover.restore_ride = board
                mover.next = step
                mover.align_route = lambda f,*a,**kw: f
                mover.pan_route = Mock(side_effect=AssertionError("already aligned"))
                with (patch("travel.background.enabled",True),
                      patch("travel.background.channel.last_turn",-10.),
                      patch("travel.background.channel.replace_keys",
                            side_effect=lambda old,new: events.append(set(new))),
                      patch("travel.time.monotonic",side_effect=lambda:now)):
                    if kind == "open":
                        mover.walk_corridor(idle,path,0,1,optional=True,boarding=True)
                    elif kind == "corridor":
                        mover.walk_to_launch(idle,path,1)
                    else:
                        mover.rejoin(travel.Path(path.points[1:],preserve=True),idle)
                self.assertEqual(next(x for x in events if x),{W})
                self.assertIn({W,travel.vk.VK_SHIFT},events)
                self.assertNotIn({travel.vk.VK_SHIFT},events)
                self.assertFalse(mover.held)

    def test_near_side_tiny_step_is_not_swallowed_by_the_walk_radius(self):
        self.mover.sprint = Mock()
        self.mover.direction = Mock(return_value={W})
        reached = replace(self.frame,z=.2)
        self.mover.next = Mock(return_value=reached)
        got = self.mover.walk_surface(self.frame,(START,XYZ(0,10,.31)))
        self.assertIs(got,reached)
        self.mover.sprint.assert_called_once()
        self.mover.keys.assert_called_with()

    def test_align_only_to_first_actual_walk_after_short_mesh_vertices(self):
        f = self.frame
        self.mover.align_route = Mock(return_value=f)
        self.mover.sprint = self.mover.direction = Mock()
        self.mover.next = Mock(return_value=replace(f,z=.3))
        pts = [START,XYZ(0,10,.88),XYZ(0,10,1.77),self.pin]
        self.mover.walk_surface(f,pts)
        self.assertEqual(self.mover.align_route.call_args.args[1],pts[2])
        self.assertEqual(self.mover.align_route.call_count,1)

    def test_displaced_short_walk_reacquires_ground_without_summoning(self):
        stopped = replace(self.frame,z=-2.7,walk_enabled=False)
        free = replace(stopped,walk_enabled=True)
        line = (XYZ(0,10,-2.7),self.pin)
        self.mover.next = Mock(side_effect=[stopped,free])
        self.mover.walk_corridor = Mock(side_effect=[travel.SurfaceBlocked(stopped),self.frame])
        self.mover.passage_query = Mock(return_value=(free,("DIRECT",line)))
        self.assertIs(self.mover.walk_surface(self.frame,[START,self.pin]),self.frame)
        self.mover.passage_query.assert_called_once_with(free,line,"WALKTO")
        self.assertIs(self.mover.walk_corridor.call_args.args[0],free)

    def test_blocked_short_walk_checks_alternate_side_without_mounting(self):
        f = replace(self.frame,monsters={1:XYZ(-1,10,.3)})
        self.mover.next = Mock(return_value=f)
        result = replace(f,z=.6)
        self.mover.walk_corridor = Mock(side_effect=[travel.SurfaceBlocked(f),result])
        self.mover.restore_ride = Mock()
        self.mover.passage_query = Mock(side_effect=[
            airpath.QueryError("blocked"), (f,("DIRECT",(START,XYZ(-2.2,10,0),XYZ(0,10,.8))))])
        self.assertIs(self.mover.walk_surface(f,[START,self.pin]),result)
        a,b = self.mover.passage_query.call_args_list
        self.assertEqual(a.args[1][1].x,2.2)
        self.assertEqual(b.args[1][1].x,-2.2)
        self.assertIs(b.args[1][-1],self.pin)
        self.mover.restore_ride.assert_not_called()

    def test_mixed_live_flight_keeps_other_legs_and_connects_unloaded_remainder(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        with TemporaryDirectory() as tmp, patch.object(route_preview, "FLIGHT", Path(tmp)/"f"), \
                patch.object(route_preview, "TARGET", Path(tmp)/"t"):
            nav = route_preview.Navigation.for_station(321)
            nav.pin = SimpleNamespace(point=END, confirmed=True, station=SimpleNamespace(world=100))
            line = travel.Path([START, XYZ(0, 12, 26)])
            line.partial = True
            nav.advance(line, 0.)
            base = "100\nG s0\nL 4\nP 0 10 0\nP 0 10 60\nM s0:end P 0 10 60 目标\nG s1\nL 4\nP 0 10 60\nP 0 10 75"
            view, target = route_preview.with_flight(base, "-", {"321":"s0:end"})
            self.assertIn("G s0\nL 0", view)
            self.assertIn("L 4\nP 0.000 12.000 26.000\nP 0.000 10.000 60.000", view)
            self.assertTrue(view.endswith("G s1\nL 4\nP 0 10 60\nP 0 10 75"))
            self.assertIn("M " + target + " ", view)
            nav.select("-")
            self.assertFalse(route_preview.FLIGHT.exists())

    def test_preview_keeps_ground_pin_separate_and_clears_it_without_a_path(self):
        nav = route_preview.Navigation.__new__(route_preview.Navigation)
        nav.current,nav.markers,nav.path = None,{},None
        nav.pin = self.mover.spawn_pin
        line = travel.Path([START,XYZ(0,15,3)])
        body = route_preview.ground_geometry("a",line,self.pin)
        self.assertIn("a:via P 0.000 15.000 3.000",body)
        self.assertIn("a:end O 0.000 10.000 3.090",body)
        nav.begin(2)
        self.assertIsNone(nav.pin)
