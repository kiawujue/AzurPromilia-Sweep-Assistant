import math
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

import win32con as vk

import model
import routes
import safe_route
import travel
from boss_avoid import Zone
from following import XYZ, Path
from system_path import Edge, Knot
from test_combat import state


class MotionTests(TestCase):
    def test_dense_curve_looks_ahead_instead_of_chasing_centimetre_samples(self):
        # A Bézier endpoint without a handle has several short, almost
        # collinear segments. A small sideways drift must not pin the rider.
        edge = Edge("bend", [
            Knot(0, 165, 0),
            Knot(-10.2, 169, 0.52, (3.69, -1.68), (-3.69, 1.68)),
            Knot(-18.5, 170, 8.45),
        ], False)
        edge.rebuild()
        path = travel.cruise_path(Path(edge.points, preserve=True, edited=True), 210)
        self.assertLess(path.marks[1], 0.05)
        self.assertFalse(any(path.corner(i) for i in range(1, 8)))
        off_course = XYZ(2.5, 210, 0)
        s = path.locate(off_course, 0)
        target, yaw = path.target(off_course, s, True)
        self.assertLess(target.x, -3)
        self.assertIsNotNone(yaw)

    def test_edited_turn_tolerates_horizontal_drift_but_requires_height(self):
        points = [XYZ(0, 100, 0), XYZ(10, 100, 0), XYZ(10, 100, 12)]
        route = safe_route.flight(points[0], points, 100, False, zones=(), edited=True)
        path = travel.cruise_path(Path(route.points, edited=route.edited), 100)
        f = XYZ(11, 101, -2.4)
        self.assertGreaterEqual(path.locate(f, 7), 10)
        self.assertGreater(path.target(f, 7, True)[0].z, 0)
        self.assertLess(path.locate(replace(f, y=96), 7), 10)
        self.assertLess(path.locate(replace(f, z=-4), 7), 10)
        manual = travel.cruise_path(Path(points), 100)
        self.assertLess(manual.locate(f, 7), 10)
        diversion = safe_route.flight(
            points[0], points, 100, False, zones=[Zone(5, 100, 0, radius=2)], edited=True
        )
        self.assertFalse(diversion.edited)

    def test_dragon_takeoff_behind_transfer_pin(self):
        # Node 1000004 lands 10.8 m behind the start of this uphill curve.
        edge = Edge(
            "dragon",
            [
                Knot(443.442, 105.171, -106.851, warp=True),
                Knot(609.584, 183.1, -23.606, (-20.667, -13.105), (20.667, 13.105)),
                Knot(637.4, 222, 11.12),
            ],
            True,
        )
        edge.rebuild()
        original = edge.points
        for mount in (0, 1, 6):
            start = replace(
                state(), x=437.53, y=104.77, z=-115.88, mount=mount, forward=(0.55, 0, 0.835)
            )
            air = replace(start, mount=6, y=106.57)
            high = replace(air, y=109.2)
            level = replace(air, y=111.8)
            t = travel.Travel(Mock(), Mock(), transit=True)
            with (
                patch.object(t, "restore_ride", return_value=air) as launch,
                patch.object(t, "keys") as keys,
                patch.object(t, "next", side_effect=[high, level, RuntimeError("sample")]),
                self.assertRaisesRegex(RuntimeError, "sample"),
            ):
                t.replay(edge, start)
            self.assertEqual(launch.call_count, int(mount == 0))
            commands = [call.args[0] for call in keys.call_args_list]
            # This departure has horizontal runway. Start climbing and
            # moving in one state instead of hovering over the old pin.
            self.assertEqual(commands[0], {ord("W"), vk.VK_SPACE})
            self.assertIn(ord("W"), commands[1])
            self.assertTrue(all(vk.VK_CONTROL not in command for command in commands))
            self.assertEqual(edge.points, original)

    def test_takeoff_joins_steep_descent_and_keeps_endpoint(self):
        start = XYZ(0, 100, 0)
        end = XYZ(0, 30, 100)
        original = Path([start, end])
        path, s = travel.takeoff_path(original, 0, 106)
        self.assertEqual(original.at(0), start)
        self.assertEqual(path.end, end)
        self.assertEqual(path.at(0).y, 106)
        for z in range(1, 9):
            s = path.locate(XYZ(0, 106, z), s)
        self.assertAlmostEqual(s, 8)
        self.assertLess(path.at(s + 1.6).y, 106)
        self.assertAlmostEqual(next(p.y for p in path.points if p.z == 30), 79)

    def test_lua_motion_and_checkpoint(self):
        f = model.parse(
            "1\nP\t100\t1\t2\t3\t1920\t1080\tplay\nV\t0\t0\t1\t0\t0\nMOTION\t1000\nMARK\t1\t1000\t1\t2\t3\t0\nEND\t100"
        )
        points = []
        for sample in (
            f,
            f,
            replace(f, motion_ms=1100),
            replace(f, motion_ms=1300, mount=2, y=2.1),
            replace(f, motion_ms=1400, mount=2, y=2.04),
        ):
            routes.append_sample(points, routes.sample(sample, points))
        self.assertEqual(len(points), 3)
        self.assertEqual(f.mark, (1, 1000, 1, 2, 3, 0))
        self.assertEqual([p.vertical for p in points[-2:]], [1, -1])
        self.assertTrue(points[1].flying)
        self.assertFalse(
            hasattr(
                routes.Point.read(
                    {"x": 1, "y": 2, "z": 3, "riding": False, "shift": True, "shift_presses": 1}
                ),
                "shift",
            )
        )

    def test_turn_in_place_and_old_route(self):
        f = replace(state(), forward=(0, 0, 1), motion_ms=20)
        pts = [routes.sample(f, [])]
        routes.append_sample(pts, routes.sample(replace(f, forward=(1, 0, 0), motion_ms=140), pts))
        self.assertEqual(len(pts), 1)
        self.assertEqual(pts[0].view, (1, 0, 0))
        self.assertTrue(pts[0].valid_motion())
        self.assertFalse(replace(pts[0], view=(0, 0, 0)).valid_motion())
        self.assertFalse(replace(pts[0], view=(float("nan"), 0, 0)).valid_motion())
        self.assertIsNone(routes.Point.read({"x": 0, "y": 0, "z": 0, "riding": False}).view)

    def test_course_ignores_recorded_view_and_mount(self):
        path = [routes.Point(0, 0, i, False) for i in range(8)]
        edited = [replace(p, view=(1, 0, 0), riding=True, flying=True, mount=2) for p in path]
        a, b = Path(path), Path(edited)
        self.assertEqual(a.points, b.points)
        self.assertEqual(a.duration(), b.duration())
        self.assertEqual(len(b.points), 2)
        t = travel.Travel(Mock(), Mock())
        with patch.object(t, "keys") as keys:
            for i, z in enumerate((0, 4, 2, 5)):
                f = replace(state(), seq=i, forward=(0, 0, 1), x=0, y=0, z=z, locked=0)
                target, yaw = b.target(f, b.locate(f, 0), False)
                self.assertEqual(yaw, None if z == 5 else 0)
                self.assertIs(t.follow_view(f, target, yaw), f)
            t.d.turn.assert_not_called()
            t.follow_view(f, path[2], math.radians(30))
            t.follow_view(f, path[2], math.radians(30))
            t.d.turn.assert_called_once()
            self.assertAlmostEqual(t.d.turn.call_args.args[0] * .1, 30, delta=2)
            keys.assert_not_called()

    @patch.object(travel.background, "enabled", True)
    def test_background_curves_keep_panning_without_releasing_w(self):
        target = XYZ(4, 0, 12)
        for mount in (0, 6):
            t = travel.Travel(Mock(), Mock())
            t.held = {ord("W")}
            t.keys = Mock()
            t.align_route = Mock()
            for seq,angle in enumerate((12,30,-45,59,90,-6)):
                f = replace(state(), seq=seq, forward=(0,0,1), locked=0, mount=mount)
                with patch("travel.time.monotonic",return_value=seq*.2):
                    for _ in range(2):
                        self.assertIs(t.follow_view(f, target, math.radians(angle)), f)
                self.assertEqual(t.d.turn.call_count,seq+1)
                self.assertGreater(t.d.turn.call_args.args[0]*angle,0)
            t.keys.assert_not_called()
            t.align_route.assert_not_called()
            self.assertEqual(t.held,{ord("W")})

    def test_hairpin_does_not_jump_to_return_leg(self):
        path = Path([XYZ(x, 0, 0) for x in [0, 1, 2, 15, 14, 4, 0]])
        self.assertEqual(len(path.points), 3)
        self.assertEqual(path.locate(XYZ(1, 0, 0), 0, joining=True), 1)
        self.assertEqual(path.locate(XYZ(14, 0, 0), 12), 15)
        self.assertEqual(path.target(XYZ(12, 0, 0), 12, True)[0], XYZ(15, 0, 0))
        self.assertEqual(path.target(XYZ(15, 0, 0), 15, True)[1], -math.pi / 2)

    def test_line_contact_can_advance_over_multiple_gates_without_visiting_them(self):
        points = [XYZ(0,10,0),XYZ(0,10,10),XYZ(15,10,10),XYZ(15,20,30)]
        path = Path(points,preserve=True,strict=True,vertices=points)
        station = path.locate(XYZ(15,15,20), 4)
        self.assertAlmostEqual(station,25+math.hypot(5,10))
        self.assertLess(path.locate(XYZ(15,22,20),4),path.marks[1])
        self.assertLess(path.locate(XYZ(0,10,18),4),path.marks[1])
        self.assertLess(path.locate(XYZ(15,15,20),4,stop_at=2),path.marks[1])
        self.assertIsNone(path.forward_contact(XYZ(0,10,3),station))

    def test_line_contact_on_vertical_leg_uses_actual_height(self):
        points = [XYZ(0,10,0),XYZ(0,10,10),XYZ(0,30,10),XYZ(12,30,10)]
        path = Path(points,strict=True,preserve=True,vertices=points)
        self.assertAlmostEqual(path.locate(XYZ(.1,19,10),6),19)
        self.assertAlmostEqual(path.locate(XYZ(8,30,10),19),38)
        self.assertIsNone(path.forward_contact(XYZ(8,10,10),6))

    def test_sprint_contact_between_readings_does_not_bridge_a_teleport(self):
        points = [XYZ(0,10,0),XYZ(0,10,10),XYZ(15,10,10)]
        path = Path(points,strict=True,preserve=True,vertices=points)
        a = replace(state(),x=6,y=10,z=8,mount=6,in_battle=False,motion_ms=1500)
        b = replace(a,z=12,motion_ms=1660)
        self.assertEqual(path.locate(b,7,previous=a),16)
        for invalid in (replace(a,motion_ms=1000), replace(a,motion_ms=1655),
                        replace(a,current=9), replace(a,mount=0), replace(a,world=-1)):
            self.assertIsNone(path.forward_contact(b,7,previous=invalid))

    def test_repeated_pans_follow_changed_pitch_on_same_edge_without_dropping_w(self):
        t = travel.Travel(Mock(),Mock(),transit=True)
        t.held = {87}
        t.keys = Mock()
        points = [XYZ(0,10,0),XYZ(0,50,40)]
        for i in range(7):
            f = replace(state(),mount=6,x=0,y=10+i,z=i,forward=(0,0,1),seq=i,locked=0)
            t.pan_route(f,0.,i*.2,points=points)
        self.assertEqual(t.d.turn.call_count,7)
        for cmd in t.d.turn.call_args_list:
            self.assertLess(cmd.args[1],-350)
        t.pan_route(replace(f,locked=9,seq=10),0.,2,points=points)
        self.assertEqual(t.d.turn.call_count,7)
        t.keys.assert_not_called()

    def test_short_steep_climb_summons_even_if_recorded_on_foot(self):
        start = replace(state(), x=0, y=100, z=0, forward=(0, 0, 1))
        air = replace(start, y=106, mount=2)
        t = travel.Travel(Mock(), Mock())
        t.spot = Mock(y=106)
        t.spot.dist.return_value = 0
        with (
            patch.object(t, "keys"),
            patch.object(t, "next", return_value=air),
            patch.object(t, "restore_ride", return_value=air) as summon,
            patch.object(t, "dismount", return_value=replace(air, mount=0)),
        ):
            t.replay(
                routes.Route(1, [routes.Point(0, y, 0, False) for y in range(100, 107)]), start
            )
        summon.assert_called_once_with(start, initial=True)

    def test_battle_rejoin_uses_nearest_segment_even_after_a_turn(self):
        path = Path([XYZ(0, 100, 0), XYZ(6, 100, 0), XYZ(6, 100, 10), XYZ(0, 100, 10)])
        f = replace(state(), x=3, y=100, z=10, in_battle=False)
        self.assertEqual(path.locate(f, 0, joining=True), 19)
        upper = Path([XYZ(0, 100, 0), XYZ(1, 115, 0)])
        self.assertEqual(upper.locate(replace(f, y=115), 0, joining=True), 0)
        t = travel.Travel(Mock(), Mock(), transit=True, after_battle=True)
        with (
            patch.object(t, "keys"),
            patch.object(t, "next", side_effect=[replace(f, x=5), f, f, f]) as nxt,
            patch.object(t, "restore_ride", return_value=replace(f, mount=6)) as ride,
        ):
            self.assertEqual(t.rejoin(path, f), (19, f))
            self.assertEqual(nxt.call_count, 4)
            ride.assert_not_called()

    def test_flat_projection_ignores_height_and_keeps_first_crossing(self):
        path = Path([XYZ(0, 10, 0), XYZ(0, 110, 0), XYZ(60, 190, 0),
                     XYZ(60, 190, 10), XYZ(30, 0, 0)], preserve=True)
        self.assertEqual(path.nearest_flat(XYZ(0, 1000, 0)), 0)
        self.assertEqual(path.nearest_flat(XYZ(30, 0, 0)), 150)
        self.assertEqual(path.nearest_flat(XYZ(30, -300, -6)), 150)
        self.assertEqual(path.at(150), XYZ(30, 150, 0))

    def test_inserted_capture_rejoins_nearest_unfinished_line(self):
        path = Path([XYZ(0, 0, 0), XYZ(50, 0, 0), XYZ(50, 0, 30)], preserve=True)
        self.assertEqual(path.nearest_flat(XYZ(48, 70, 12), minimum=5), 62)
        self.assertEqual(path.nearest_flat(XYZ(4, 0, 1), minimum=20), 20)

    def test_walk_to_line_before_mount_and_keep_next_corner(self):
        start = replace(state(), x=30, y=1, z=-9, in_battle=False, forward=(0, 0, 1))
        near = replace(start, z=-2, y=12)
        air = replace(near, mount=6, y=18)
        end = replace(air, x=40, z=10, y=100)
        t = travel.Travel(Mock(), Mock(), transit=True, after_battle=True)
        t.live_start = True
        t.navigation = Mock()
        route = safe_route.Flight([XYZ(0, 100, 0), XYZ(40, 100, 0), XYZ(40, 100, 10)], False)
        events = []
        frames = [start, start, near, replace(end, x=35, z=0), replace(end, z=0), end]

        def summon(f, *, initial):
            self.assertTrue(initial)
            self.assertIs(f, near)
            events.append("mount")
            return air

        with (
            patch.object(t, "keys", side_effect=lambda keys=(): events.append(set(keys))),
            patch.object(t, "next", side_effect=frames),
            patch.object(t, "follow_view", side_effect=lambda f, *_: f),
            patch.object(t, "restore_ride", side_effect=summon),
            patch.object(t, "approach", side_effect=AssertionError("direct shortcut")),
        ):
            self.assertIs(t.replay(route, start), end)
        self.assertLess(events.index({ord("W")}), events.index("mount"))
        guide = t.navigation.advance.call_args_list[1].args[0]
        self.assertEqual(guide.points, [XYZ(30, 100, 0), XYZ(40, 100, 0), XYZ(40, 100, 10)])
        self.assertEqual(route.points[0], XYZ(0, 100, 0))

    def test_already_near_route_walks_remaining_short_leg(self):
        f = replace(state(), x=1, y=5, z=2.9, in_battle=False, forward=(1, 0, 0))
        t = travel.Travel(Mock(), Mock(), transit=True, after_battle=True)
        t.live_start = True
        route = routes.Route(1, [XYZ(-90, 80, 0), XYZ(9, 5, 0)])
        with (
            patch.object(t, "keys") as keys,
            patch.object(t, "next", side_effect=[f, f, replace(f, x=9, z=0)]),
            patch.object(t, "restore_ride", side_effect=AssertionError("unexpected mount")),
            patch.object(t, "follow_view", side_effect=lambda f, *_: f),
        ):
            self.assertFalse(t.replay(route, f).mounted)
            self.assertNotIn({ord("S")}, [c.args[0] for c in keys.call_args_list if c.args])

    def test_short_walk_after_return_to_line_uses_ground_thresholds(self):
        start = replace(state(), x=0, y=0, z=-10, in_battle=False, forward=(0, 0, 1))
        near = replace(start, z=0, forward=(1, 0, 0))
        end = replace(near, x=42)
        route = safe_route.Flight([XYZ(0, 0, 0), XYZ(42, 3.2, 0)], False)
        t = travel.Travel(Mock(), Mock(), transit=True, after_battle=True)
        t.live_start = True
        frames = [start, start, near, *(replace(near, x=x) for x in range(6, 42, 6)), end]
        with (
            patch.object(t, "keys") as keys,
            patch.object(t, "next", side_effect=frames),
            patch.object(t, "restore_ride", side_effect=AssertionError("unexpected mount")),
            patch.object(t, "follow_view", side_effect=lambda f, *_: f),
        ):
            self.assertIs(t.replay(route, start), end)
            keys.assert_any_call({ord("W")})

    def test_rejoin_mounts_for_distance_height_or_long_detour(self):
        f = replace(state(), x=0, y=0, z=0, in_battle=False)
        for tail in (
            [XYZ(43, 0, 0)],
            [XYZ(8, 4, 0)],
            [XYZ(8, -4, 0)],
            [XYZ(0, 0, 25), XYZ(5, 0, 0)],
            [XYZ(5, 8, 0), XYZ(10, 0, 0)],
        ):
            t = travel.Travel(Mock(), Mock(), transit=True, after_battle=True)
            path = Path([XYZ(0, 0, 0), *tail], preserve=True)
            with (
                self.subTest(tail=tail),
                patch.object(t, "keys"),
                patch.object(t, "next", return_value=f),
                patch.object(t, "restore_ride", return_value=replace(f, mount=6)) as ride,
            ):
                self.assertTrue(t.rejoin(path, f)[1].mounted)
                ride.assert_called_once_with(f, initial=True)

    def test_background_ground_rejoin_holds_direction_before_shift(self):
        f = replace(state(), x=3, z=-10, y=20, in_battle=False, forward=(0, 0, 1), grounded=True)
        path = Path([XYZ(0, 20, 0), XYZ(10, 20, 0)])
        t = travel.Travel(Mock(), Mock(), transit=True, after_battle=True)
        frames = [f, f] + [replace(f, seq=f.seq + i, z=f.z + 0.6 * i) for i in range(1, 13)]
        with (
            patch.object(travel.background, "enabled", True),
            patch.object(travel.background.channel, "last_turn", -10),
            patch.object(travel.background.channel, "replace_keys") as send,
            patch.object(t, "next", side_effect=frames),
            patch.object(travel, "time") as clock,
        ):
            clock.monotonic.side_effect = [i / 10 for i in range(20)]
            t.rejoin(path, f)
        w = ord("W")
        states = [c.args[1] for c in send.call_args_list if c.args[1]]
        self.assertEqual(states[:4], [{w}] * 4)
        self.assertIn({w, vk.VK_SHIFT}, states)
        self.assertEqual(states[-1], {w})
        self.assertFalse(t.held)

    def test_blocked_return_double_jumps_without_summoning_off_route(self):
        f = replace(state(), x=3, z=-10, y=20, in_battle=False, forward=(0, 0, 1), grounded=True)
        path = Path([XYZ(0, 90, 0), XYZ(10, 90, 0)])
        t = travel.Travel(Mock(), Mock(), transit=True, after_battle=True)

        def keys(codes=()):
            t.held = set(codes)

        with (
            patch.object(t, "keys", side_effect=keys) as inputs,
            patch.object(t, "next", side_effect=lambda prev: replace(prev, seq=prev.seq + 1)),
            patch.object(travel.time, "monotonic", side_effect=[0, 0.2, 0.6, 1.0]),
            patch.object(t, "mount", side_effect=AssertionError("mounted off route")),
            self.assertRaisesRegex(travel.RetrySegment, "二段跳"),
        ):
            t.rejoin(path, f)
        self.assertEqual(sum(vk.VK_SPACE in c.args[0] for c in inputs.call_args_list if c.args), 2)
        self.assertFalse(t.held)

    def test_walk_to_high_route_does_not_cross_boss_on_ground(self):
        f = replace(state(), x=3, z=-10, y=20, in_battle=False, forward=(0, 0, 1))
        path = Path([XYZ(0, 90, 0), XYZ(10, 90, 0)])
        t = travel.Travel(Mock(), Mock(), transit=True, after_battle=True)
        t.zones = [Zone(3, 20, -5, radius=2)]
        with (
            patch.object(t, "keys") as keys,
            patch.object(t, "next", side_effect=[f, f]),
            patch.object(t, "mount") as mount,
            self.assertRaisesRegex(travel.RetrySegment, "BOSS"),
        ):
            t.rejoin(path, f)
        mount.assert_not_called()
        self.assertFalse(any(c.args for c in keys.call_args_list))

    def test_flight_overshoot(self):
        path = Path([XYZ(i * 0.4, i * 0.2, 0) for i in range(20)])
        self.assertAlmostEqual(path.locate(XYZ(2.4, 1.2, 0), 0), math.hypot(2.4, 1.2))
        self.assertEqual(path.locate(XYZ(0, 0, 0), 3), 3)

    def test_resume_approach_ignores_recorded_mount(self):
        foot = replace(state(), mount=0, forward=(1, 0, 0))
        goal = replace(foot, x=foot.x + 30)
        t = travel.Travel(Mock(), Mock(), transit=True, after_battle=True)
        for mount in (0, 1, 2, 5, 6):
            p = routes.sample(replace(goal, mount=mount), [])
            with (
                patch.object(t, "rejoin", return_value=(0, foot)),
                patch.object(t, "restore_ride") as summon,
                patch.object(t, "approach", return_value=goal) as approach,
                patch.object(t, "keys"),
                patch.object(t, "next", return_value=goal),
            ):
                t.replay(routes.Route(1, [p]), foot)
            summon.assert_not_called()
            approach.assert_called_once_with(foot, XYZ(p.x, p.y, p.z), keep_mount=False)

    def test_altitude_extrema_retained(self):
        heights = [104.584, 106.33, 107.274, 107.303, 106.89, 104]
        pts = [XYZ(i * 0.8, y, 0) for i, y in enumerate(heights)]
        path = Path(pts)
        self.assertGreater(max(p.y for p in path.points), 107)
        self.assertEqual(path.end, pts[-1])

    def test_short_flat_segment_runs_then_brakes(self):
        t = travel.Travel(Mock(), Mock())
        f = replace(state(), x=0, y=0, z=0, forward=(0, 0, 1))
        pts = [routes.Point(0, 0, i, True, True, view=(1, 0, 0)) for i in range(21)]
        frames = [replace(f, z=i, seq=f.seq + i) for i in range(1, 22)]
        with (
            patch.object(t, "next", side_effect=frames),
            patch.object(t, "restore_ride") as summon,
            patch.object(t, "keys") as keys,
        ):
            t.replay(routes.Route(1, pts), f)
        summon.assert_not_called()
        t.d.turn.assert_not_called()
        self.assertEqual(keys.call_args_list[0].args[0], {ord("W")})
        self.assertEqual(keys.call_args_list[-2].args[0], {ord("W")})

    def test_braking_drift_is_corrected_before_arrival(self):
        t = travel.Travel(Mock(), Mock())
        f = replace(state(), x=0, y=0, z=0, forward=(0, 0, 1))
        pts = [XYZ(0, 0, 0), XYZ(0, 0, 5)]
        end = replace(f, z=5)
        coast = replace(f, z=8)
        with (
            patch.object(t, "keys") as keys,
            patch.object(t, "next", side_effect=[end, coast, end, end]),
        ):
            self.assertEqual(t.replay(routes.Route(1, pts), f), end)
        self.assertIn({ord("S")}, [c.args[0] for c in keys.call_args_list if c.args])
        t.d.turn.assert_not_called()

    def test_rejoin_remount_does_not_dive_back_to_ground_pin(self):
        ground = replace(state(), x=0, y=10, z=-2.7, mount=0, in_battle=False, forward=(0, 0, 1))
        rider = replace(ground, mount=6, y=13.7, mount_floor=False)
        gate, goal = XYZ(0, 13.75, 6), XYZ(0, 15.5, 24)
        route = safe_route.Flight([XYZ(0, 10, 0), gate, goal], False)
        t = travel.Travel(Mock(), Mock(), transit=True, after_battle=True)
        t.auto_terrain = True
        with (patch.object(t, "rejoin", return_value=(0, rider)),
              patch.object(t, "next", side_effect=StopIteration),
              patch.object(t, "replay_speed") as steer, self.assertRaises(StopIteration)):
            t.follow_leg(ground, goal, route)
        self.assertIn(ord("W"), steer.call_args.args[1])
        self.assertNotIn(vk.VK_CONTROL, steer.call_args.args[1])

    def test_short_or_rejoining_flight_never_boosts(self):
        t = travel.Travel(Mock(), Mock(), transit=True)
        t.held = {87}
        f = replace(state(), mount=6, forward=(0,0,1), boost_ready=True,
                    mount_speed=9., sprint_duration=2., in_battle=False, locked=0)
        with patch.object(t, "keys") as apply:
            for distance, joining in [(6,True),(14,False),(55,True),(44,False)]:
                t.replay_speed(f,{87},distance,0,rejoining=joining)
                apply.assert_called_with({87})
            t.replay_speed(f,{87},55,0)
            apply.assert_called_with({87,vk.VK_SHIFT})
        t.d.key.assert_not_called()

    def test_steep_and_sideways_flight_keeps_direction_and_skips_boost(self):
        f = replace(state(), mount=6, forward=(0,-.5,.866), boost_ready=True,
                    mount_speed=8.,in_battle=False,locked=0)
        for direction in travel.DIRECTIONS:
            with self.subTest(direction=direction):
                t = travel.Travel(Mock(), Mock(), transit=True)
                chord = set(map(ord, direction)) | {vk.VK_SPACE}
                t.held = set(chord)
                with patch.object(t, "keys") as apply:
                    t.replay_speed(f, chord, 80, 1)
                    apply.assert_called_with(chord)
                    t.d.key.assert_not_called()

    def test_air_runway_ends_before_steep_dive_or_sharp_turn(self):
        points = [XYZ(0, 30, 0), XYZ(0, 27, 10), XYZ(0, 20, 32)]
        for stop in (XYZ(0, 9, 32), XYZ(0, 10, 36), XYZ(35, 20, 32)):
            path = Path([*points, stop], preserve=True)
            self.assertAlmostEqual(path.straight(0, airborne=True), 32)
            self.assertLess(path.straight(0), 10)

    def test_boost_and_corner_braking(self):
        t = travel.Travel(Mock(), Mock())
        f = replace(state(), mount=6, forward=(0,0,1),boost_ready=True,
                    mount_speed=9.,in_battle=False,sprint_duration=2.,locked=0)
        path = Path([XYZ(0,0,0),XYZ(0,0,105),XYZ(70,0,105)])
        t.held = {87}
        applied = []
        def drive(keys):
            t.held = set(keys)
            applied.append(set(keys))
        with patch.object(t, "keys", side_effect=drive):
            for now,ready,s in [(0,True,0),(.11,True,1),(1,False,10),
                                (3,True,35),(4,False,45),(8,True,100)]:
                t.replay_speed(replace(f,boost_ready=ready),{87},path.straight(s),now)
        self.assertEqual(path.straight(100),5)
        self.assertEqual([i for i,c in enumerate(applied) if vk.VK_SHIFT in c],[0,3])
        self.assertTrue(all(87 in chord for chord in applied))
        t.d.key.assert_not_called()

    def test_shape_and_markers_survive_simplification(self):
        a = XYZ(0, 0, 0)
        b = XYZ(8, 0, 0)
        c = XYZ(8, 5, 0)
        d = XYZ(8, 5, 9)
        path = Path([a, a, XYZ(0.05, 0, 0), b, b, c, d, d])
        self.assertEqual(path.points, [a, b, c, d])
        self.assertEqual(path.target(a, 5, True)[0], b)
        self.assertEqual(path.target(b, 8, True)[0], c)
        self.assertEqual(path.at(10), XYZ(8, 2, 0))
        self.assertEqual(Path([a, a]).end, a)

    def test_vertical_correction(self):
        f = replace(state(), mount=2, forward=(0, 0, 1))
        p = routes.Point(f.x, f.y + 1, f.z, True, True)
        self.assertEqual(travel.recorded_flight(f, p, set()), {vk.VK_SPACE})
        self.assertEqual(travel.recorded_flight(f, replace(p, y=f.y - 1), set()), {vk.VK_CONTROL})
        self.assertFalse(travel.recorded_flight(f, replace(p, y=f.y), set()))
