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
            self.assertEqual(commands[0], {vk.VK_SPACE})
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
                f = replace(state(), seq=i, forward=(0, 0, 1), x=0, y=0, z=z)
                target, yaw = b.target(f, b.locate(f, 0), False)
                self.assertEqual(yaw, None if z == 5 else 0)
                self.assertIs(t.follow_view(f, target, yaw), f)
            t.d.turn.assert_not_called()
            t.follow_view(f, path[2], math.radians(30))
            t.follow_view(f, path[2], math.radians(30))
            t.d.turn.assert_called_once_with(60)
            keys.assert_not_called()

    @patch.object(travel.background, "enabled", True)
    def test_background_curves_do_not_pan_while_moving(self):
        t = travel.Travel(Mock(), Mock())
        target = XYZ(4, 0, 12)
        with patch.object(t, "align_route") as align, patch.object(t, "keys") as keys:
            for mount in (0, 6):
                f = replace(state(), forward=(0, 0, 1), mount=mount)
                t.held = {ord("W")}
                for angle in (12, 30, -45, 59):
                    self.assertIs(t.follow_view(f, target, math.radians(angle)), f)
                t.d.turn.assert_not_called()
                keys.assert_not_called()
                align.assert_not_called()
                t.follow_view(f, target, math.radians(90))
                align.assert_called_once()
                align.reset_mock()
                t.held.clear()
                t.follow_view(f, target, math.radians(30))
                align.assert_called_once()
                align.reset_mock()

    def test_hairpin_does_not_jump_to_return_leg(self):
        path = Path([XYZ(x, 0, 0) for x in [0, 1, 2, 15, 14, 4, 0]])
        self.assertEqual(len(path.points), 3)
        self.assertEqual(path.locate(XYZ(1, 0, 0), 0, joining=True), 1)
        self.assertEqual(path.locate(XYZ(14, 0, 0), 12), 15)
        self.assertEqual(path.target(XYZ(12, 0, 0), 12, True)[0], XYZ(15, 0, 0))
        self.assertEqual(path.target(XYZ(15, 0, 0), 15, True)[1], -math.pi / 2)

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

    def test_battle_rejoin_stays_on_same_leg(self):
        path = Path([XYZ(0, 100, 0), XYZ(6, 100, 0), XYZ(6, 100, 10), XYZ(0, 100, 10)])
        f = replace(state(), x=3, y=100, z=10, in_battle=False)
        self.assertEqual(path.locate(f, 0, joining=True), 3)
        upper = Path([XYZ(0, 100, 0), XYZ(1, 115, 0)])
        self.assertEqual(upper.locate(replace(f, y=115), 0, joining=True), 0)
        t = travel.Travel(Mock(), Mock(), transit=True, after_battle=True)
        with (
            patch.object(t, "keys"),
            patch.object(t, "next", side_effect=[replace(f, x=5), f, f, f]) as nxt,
        ):
            self.assertEqual(t.rejoin(path, f), (3, f))
            self.assertEqual(nxt.call_count, 4)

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

    def test_boost_and_corner_braking(self):
        t = travel.Travel(Mock(), Mock())
        f = replace(state(), mount=2, forward=(0, 0, 1), boost_ready=True)
        path = Path([XYZ(0, 0, 0), XYZ(0, 0, 45), XYZ(70, 0, 45)])
        with patch.object(t, "keys"):
            for now, ready, s in [
                (0, True, 0),
                (3, True, 1),
                (4, False, 2),
                (5, True, 3),
                (7, False, 4),
                (9, True, 40),
            ]:
                t.replay_speed(replace(f, boost_ready=ready), {ord("W")}, path.straight(s), now)
        self.assertEqual(path.straight(40), 5)
        self.assertEqual(t.d.key.call_count, 2)
        t.d.key.assert_called_with(vk.VK_SHIFT)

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
