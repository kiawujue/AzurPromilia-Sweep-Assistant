"""Regression checks for the terrain atlas, editable geometry and live-query ownership."""

import json
import math
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import airpath
import chests
import daily_chests
import route_preview
import safe_route
import sweep
import task_paths
import terrain_routes
import travel
from following import XYZ
from model import BASE, Spot, transfer_nodes
from system_path import Shape
from terrain_editor import TerrainEditor, TerrainSurvey, replace_segment, segments
from test_combat import state

A = XYZ(-705.440, 121.210, -126.600)
B = XYZ(-601.446, 149.874, -71.175)


def station(point, line):
    return SimpleNamespace(x=point.x, y=point.y, z=point.z, line=line, world=100, pet=None, title="点位")


def response(points, status="CLEAR"):
    rows = [f"OK {len(points)} 0"]
    for i, p in enumerate(points):
        rows.append(f"{route_preview.xyz(p)} {status if i else 'START'}")
    return "|".join(rows)


class TerrainTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.file = self.root / "system.json"
        self.enterContext(patch("system_path.filename", return_value=self.file))
        self.enterContext(patch.object(terrain_routes, "FOLDER", self.root))
        self.enterContext(patch.object(terrain_routes, "DISABLED", self.root / "disabled"))
        self.enterContext(patch.object(airpath, "REQUEST", self.root / "query"))
        self.enterContext(patch.object(airpath, "SWEEP", self.root / "sweep"))
        for func in (terrain_routes.additions, terrain_routes._read):
            func.cache_clear()
            self.addCleanup(func.cache_clear)
        self.frame = replace(state(), world=100, mode="play", airpath="READY", x=0, y=10, z=0)
        self.node = SimpleNamespace(id=44, x=0, y=10, z=0)

    def shape(self, a=A, b=B):
        return Shape(100, 500001, 0, [station(a, 9), station(b, 10)], {9: self.node})

    def draft(self):
        template = self.shape(XYZ(12, 10, 0), XYZ(55, 10, 0))
        return task_paths.catalogue_draft(template, {44: self.node}, {9: self.node})

    def fixture_atlas(self,paths,**metadata):
        self.enterContext(patch.object(terrain_routes,"catalog",return_value=dict(paths=paths,**metadata)))
        self.enterContext(patch.object(terrain_routes,"atlas",return_value=paths))

    def test_sweep_follows_final_bends_and_covers_exact_streaming_boundary(self):
        f = replace(self.frame, foot_sweep=True, mount=6, mount_feet=(0, 0, 0))
        path = travel.Path([XYZ(0, 0, 0), XYZ(12, 0, 0), XYZ(12, 3, 0),
                            XYZ(12, 3, 1), XYZ(212, 3, 1)], preserve=True)
        window = airpath.FlightWindow(path, path.length, ())
        self.addCleanup(window.close)
        self.assertFalse(window.check(f, 0))
        first = window.query
        self.assertEqual(first.points[:-1], tuple(path.points[:4]))
        self.assertEqual(first.points[-1], path.at(84))
        self.assertFalse(window.check(replace(f, airpath="stale CLEAR 4"), 0))
        self.assertTrue(window.check(replace(f, airpath=first.token+" CLEAR 4"), 0))
        self.assertTrue(window.check(f, 45))
        second = window.query
        self.assertEqual(second.points[0], first.points[-1])
        self.assertFalse(window.check(f, 79))
        obs = window.check(replace(f, airpath=second.token+" HIT 1 LINE"), 79)
        self.assertEqual(obs.edge, second.points)
        self.assertEqual(obs.at, 84)
        self.assertFalse(airpath.SWEEP.exists())
        f = replace(f, mount_entity=10001, mount_feet=(90, 3, 2))
        self.assertFalse(window.check(f, 79))
        self.assertEqual(window.query.points[0], XYZ(*f.mount_feet))

    def test_unloaded_or_incomplete_result_never_approves_a_leg(self):
        f = replace(self.frame, foot_sweep=True, mount=6, mount_feet=(0, 0, 0))
        path = travel.Path([XYZ(0, 0, 0), XYZ(2, 1, 0), XYZ(22, 3, 1)], preserve=True)
        window = airpath.FlightWindow(path, path.length, ())
        self.addCleanup(window.close)
        self.assertFalse(window.check(f, 0))
        q = window.query
        for bad in ("CLEAR 1", "CLEAR 3", "HIT 3 END", "UNKNOWN 0", "HIT 1"):
            with self.assertRaises(airpath.QueryError):
                q.check(replace(f, airpath=q.token+" "+bad))
        self.assertFalse(window.check(replace(f, airpath=q.token+" UNKNOWN 2"), 0))
        self.assertEqual(window.safe, path.marks[1])
        self.assertIsNone(window.query)

    def test_launch_gate_moves_with_landing_and_never_aims_back_at_original_pin(self):
        import ground_route
        points = [XYZ(-309.46,118.57,-200.26), XYZ(-309.46,124.07,-200.26),
                  XYZ(-318,132,-190), XYZ(-342,136,-186)]
        at = XYZ(-308.46,118.22,-195.74)
        self.assertIs(ground_route.launch_target(points), points[2])
        path = travel.Path(ground_route.departure(points, at), preserve=True, strict=True)
        self.assertTrue(path.column(1))
        self.assertEqual(path.points[1], XYZ(at.x,124.07,at.z))
        self.assertEqual(path.recovery_marks(XYZ(at.x,121.27,at.z),3.,1,path.length), ())
        self.assertEqual(points[1].x,-309.46)
        self.assertEqual(path.points[2:], points[2:])

    def test_early_right_angle_uses_only_checked_arc_and_preserves_tail(self):
        pts = [XYZ(0,10,0), XYZ(0,10,24), XYZ(26,13,24), XYZ(50,14,24)]
        path = travel.Path(pts, preserve=True, strict=True)
        f = replace(self.frame, mount=6, mount_feet=(0,10,3), foot_sweep=True)
        window = airpath.FlightWindow(path, path.length, ())
        self.addCleanup(window.close)
        window.safe = path.length-8
        self.assertIsNone(window.round_ahead(f,3.))
        first = window.arc_query
        self.assertEqual(first.kind,"SWEEP")
        self.assertIsNone(window.round_ahead(replace(f,airpath=first.token+" HIT 2 LINE"),4.))
        self.assertIs(window.path, path)
        second = window.arc_query
        self.assertLess(second.points[0].flat(pts[1]),first.points[0].flat(pts[1]))
        done = replace(f,airpath=second.token+f" CLEAR {len(second.points)-1}")
        self.assertEqual(window.round_ahead(done,5.),(90.,6.5))
        self.assertIsNone(window.arc_query)
        self.assertEqual(tuple(window.path.points[1:-2]),second.points)
        self.assertEqual(window.path.points[-2:],pts[-2:])
        self.assertEqual(window.path.at(5),path.at(5))
        self.assertAlmostEqual(window.path.length,window.end)
        self.assertAlmostEqual(window.end-window.safe,8)
        self.assertLess(window.path.length,path.length)
        self.assertEqual(path.points,pts)

    def test_blocked_or_late_arc_never_replaces_the_checked_corner(self):
        pts = [XYZ(0,0,0),XYZ(0,0,20),XYZ(20,0,20)]
        path = travel.Path(pts,preserve=True,strict=True)
        f = replace(self.frame,mount=6,mount_feet=(0,0,2),foot_sweep=True)
        for late in (False,True):
            window = airpath.FlightWindow(path,path.length,())
            self.addCleanup(window.close)
            window.safe = path.length
            window.round_ahead(f,2.)
            first = window.arc_query
            if late:
                window.round_ahead(replace(f,airpath=first.token+f" CLEAR {len(first.points)-1}"),15.)
            else:
                for _ in range(2):
                    window.round_ahead(replace(f,airpath=window.arc_query.token+" HIT 1 END"),3.)
            self.assertIsNone(window.arc_query)
            self.assertIs(window.path,path)

    def test_three_metre_turn_requires_clear_connection_and_refuses_unrelated_branches(self):
        a, b, c = XYZ(0,10,0), XYZ(12,10,0), XYZ(20,10,6)
        path = travel.Path([a,b,c], preserve=True, strict=True, strict_height=3.)
        f = replace(self.frame, x=14, y=11.6, z=.2, mount=6, tracking_feet=True,
                    mount_feet=(14,11.6,.2), foot_sweep=True, in_battle=False)
        self.assertTrue(path.passing_turn(f, 1))
        self.assertFalse(path.passing_turn(f, 2))
        self.assertFalse(path.passing_turn(replace(f, y=13.01), 1))
        self.assertFalse(travel.Path([a,b,a], preserve=True).passing_turn(f, 1))
        self.assertFalse(travel.Path([a,b,XYZ(12,20,0)], preserve=True).passing_turn(f, 1))
        window = airpath.FlightWindow(path, path.length, ())
        self.addCleanup(window.close)
        window.safe = path.length
        self.assertIsNone(window.redirect(f, 1, 11))
        self.assertEqual(window.turn.points[:2], (XYZ(*f.mount_feet), c))
        self.assertIsNone(window.redirect(replace(f, airpath=window.turn.token+" AHEAD 0"), 1, 11))
        self.assertIsNone(window.redirect(f, 1, 11))
        self.assertIsNone(window.turn)
        self.assertIs(window.path, path)
        window.denied = None
        window.redirect(f, 1, 11)
        answer = replace(f, airpath=window.turn.token+" AHEAD 1 14 11.6 .2")
        self.assertEqual(window.redirect(answer,1,11), 0)
        self.assertEqual(window.path.points, [XYZ(*f.mount_feet), c])
        self.assertEqual(window.safe, window.path.length)
        self.assertIsNone(window.resume(window.path.length-.001))
        self.assertEqual(window.resume(window.path.length), path.length)
        self.assertIs(window.path, path)
        self.assertEqual(path.points, [a,b,c])
        path.hover_stops = (b,)
        self.assertFalse(path.passing_turn(f, 1))

    def test_actual_crossing_of_the_shoulder_on_valley_41_does_not_orbit(self):
        a = XYZ(349.8344,213.694,-39.0144)
        b = XYZ(377.5692,212.1991,-36.3869)
        c = XYZ(563.86,154.04,55.92)
        path = travel.Path([a,b,c], preserve=True, strict=True, strict_height=3.)
        entering = XYZ(376.447,214.451,-35.789)
        crossed = XYZ(377.576,214.328,-35.743)
        self.assertTrue(path.passed_forward(entering,crossed,1))
        self.assertFalse(path.passed_forward(crossed,entering,1))
        self.assertFalse(path.passed_forward(replace(crossed,x=379),crossed,1))
        self.assertFalse(path.passed_forward(entering,replace(crossed,y=217),1))
        self.assertFalse(path.passed_forward(entering,crossed,2))
        self.assertFalse(path.passed_forward(None,crossed,1))
        path.hover_stops = (b,)
        self.assertFalse(path.passed_forward(entering,crossed,1))
        # The incoming and outgoing bearings straddle the +/-180 degree wrap.
        bend = travel.Path([XYZ(-2,0,8),XYZ(0,0,0),XYZ(-2,0,-8)], preserve=True)
        self.assertTrue(bend.passed_forward(XYZ(0,0,.7),XYZ(0,0,-.1),1))
        self.assertFalse(bend.passed_forward(XYZ(1,0,0),XYZ(0,0,-.1),1))

    def test_repair_ahead_keeps_checked_prefix_then_revalidates_tail(self):
        p = [XYZ(x,10,0) for x in (0,40,60,95,120)]
        path = travel.Path(p,preserve=True,strict=True,strict_height=3.)
        f = replace(self.frame, foot_sweep=True, mount=6, mount_feet=(4,10,0))
        window = airpath.FlightWindow(path,path.length,())
        self.addCleanup(window.close)
        self.assertFalse(window.check(f,4))
        self.assertIsInstance(window.check(replace(f,airpath=window.query.token+' HIT 2 LINE'),4),
                              airpath.Obstruction)
        self.assertIsNone(window.repair_ahead(f,4,terminal=True))
        self.assertIsNone(window.repair_ahead(f,6,terminal=True))
        reply = ' OPTIONS|RIGHT 3|40 10 0|50 10 -4|60 10 0|OVER 3|40 10 0|50 16 0|60 10 0'
        self.assertTrue(window.repair_ahead(replace(f,airpath=window.repair.token+reply),8,terminal=True))
        self.assertEqual(window.path.points,p[:2]+[XYZ(50,10,-4)]+p[2:])
        self.assertEqual(window.path.at(window.safe),p[2])
        self.assertEqual(path.points,p)
        self.assertTrue(window.check(f,30))
        self.assertEqual(window.query.points[0],p[2])
        self.assertEqual(window.query.points[1],p[3])

    def test_shallow_grade_holds_direction_and_uses_hysteresis_to_trim_height(self):
        a, b = XYZ(0,10,0), XYZ(0,10,50)
        path = travel.Path([a,b],preserve=True,strict=True,strict_height=3.)
        mover = chests.ChestTravel(SimpleNamespace(spot=None),lambda _:None)
        mover.pan_route = Mock(return_value=0)
        for sign,key in [(1,32),(-1,17)]:
            mover.held = {87}
            for error,expected in [(0,False),(.8,False),(1.2,True),(.7,True),(.2,False),(.9,False)]:
                f = replace(self.frame,forward=(0,0,1),mount=6,x=0,y=10-error*sign,z=25,
                            mount_floor=False,locked=False)
                keys = mover.steer_chest(f,path,path.points,1,.5,0,1,.5,tight=False)
                self.assertEqual(keys, {87,key} if expected else {87})
                self.assertEqual(travel.FlightView.guide_pitch(f,a,b,0),0.)
                mover.held = keys
            end = XYZ(0,10+sign*15,50)
            route = travel.Path([a,end],preserve=True,strict=True,strict_height=3.)
            on_line = replace(f,y=10+sign*7.5)
            behind = replace(on_line,y=on_line.y-sign)
            pitch = travel.FlightView.guide_pitch(on_line,a,end,0)
            self.assertAlmostEqual(pitch,math.degrees(math.atan(.3))*sign)
            self.assertEqual(travel.FlightView.guide_pitch(behind,a,end,pitch),pitch)
            self.assertEqual(mover.steer_chest(behind,route,route.points,1,.5,0,1,.5,tight=False),{87,key})

    def test_shallow_slopes_send_vertical_camera_input_while_holding_forward(self):
        a = XYZ(0,10,0)
        for sign in (-1,1):
            b = XYZ(0,10+sign*5,50)
            path = travel.Path([a,b],preserve=True,strict=True,strict_height=3.)
            driver = Mock(spot=None)
            mover = chests.ChestTravel(driver,Mock())
            mover.held = {87}
            f = replace(self.frame,forward=(0,0,1),mount=6,x=0,y=10+sign*2.5,z=25,
                        mount_floor=False,locked=False)
            keys = mover.steer_chest(f,path,path.points,1,.5,2.,1,.5,tight=False)
            self.assertEqual(keys,{87})
            dx,dy = driver.turn.call_args.args
            self.assertEqual(dx,0)
            self.assertAlmostEqual(-dy*.112,sign*math.degrees(math.atan(.1)),delta=.1)

    def test_shallow_lateral_error_turns_view_without_replacing_the_path(self):
        a, b, c = XYZ(0,10,0), XYZ(0,10,40), XYZ(12,10,56)
        path = travel.Path([a,b,c],preserve=True,strict=True,strict_height=3.)
        mover = chests.ChestTravel(SimpleNamespace(spot=None),lambda _:None)
        mover.held = {87}
        mover.pan_route = Mock(return_value=0.)
        for side in (-2.,2.):
            f = replace(self.frame, forward=(0,0,1), mount=6, x=side,y=10,z=34,
                        tracking_feet=True, mount_floor=False, locked=False)
            self.assertEqual(path.recovery_marks(f,34,1,path.length),())
            self.assertEqual(mover.steer_chest(f,path,path.points,1,.85,0,1,.5,tight=False), {87})
            yaw = mover.pan_route.call_args.args[1]
            self.assertLess(yaw*side,0.)
            self.assertLessEqual(abs(math.degrees(yaw)),22.)
            passed = replace(f,z=40.5)
            self.assertTrue(path.recovery_marks(passed,39,1,path.length))
        self.assertEqual(travel.FlightView.guide_yaw(XYZ(0,1,22),a,b),0.)
        self.assertIsNone(travel.FlightView.guide_yaw(a,a,XYZ(0,44,0)))

    def test_missed_valley_41_dock_never_restarts_the_outbound_tangent(self):
        # Actual first W after the mount coasted past the landing.
        goal = XYZ(563.86,148.54,55.92)
        yaw = math.radians(54.4)
        f = replace(self.frame, x=567.089,y=147.835,z=56.320,mount=6,mount_floor=False,
                    forward=(math.sin(yaw),0.,math.cos(yaw)))
        a = XYZ(531.4,164.5,39.7)
        path = travel.Path([a,goal],preserve=True,strict=True,strict_height=3.)
        self.assertIsNone(travel.FlightView.guide_yaw(f,a,goal))
        mover = chests.ChestTravel(SimpleNamespace(spot=None),lambda _:None)
        mover.pan_route = Mock(return_value=0.)
        keys = mover.steer_chest(f,path,path.points,1,1.,0,1,.5,tight=False)
        self.assertNotIn(ord('W'),keys)
        self.assertIn(ord('S'),keys)
        mover.pan_route.assert_not_called()

    def test_camera_tracks_signed_edge_slope_with_bounded_trim(self):
        a = XYZ(0,30,0)
        for sign in (1,-1):
            b = XYZ(0,30+12*sign,12)
            for x in (-2,0,2):
                f = XYZ(x,30+6*sign,6)
                self.assertAlmostEqual(travel.FlightView.guide_pitch(f,a,b,0),sign*45)
                off = XYZ(x,f.y-sign*3,6)
                self.assertAlmostEqual(travel.FlightView.guide_pitch(off,a,b,0),sign*51)
            end = XYZ(.0005,30+sign*10,12)
            path = travel.Path([a,b,end],preserve=True,strict=True,strict_height=3.)
            self.assertTrue(path.column(2))
            self.assertIsNone(travel.FlightView.guide_pitch(b,b,end,0))
            f = replace(self.frame,forward=(0,0,1),mount=6,x=b.x,y=b.y,z=b.z,mount_floor=False)
            mover = chests.ChestTravel(SimpleNamespace(spot=None),lambda _:None)
            mover.pan_route = Mock(return_value=0.)
            self.assertEqual(mover.steer_chest(f,path,path.points,2,0,0,1,.5,tight=False),
                             {travel.vk.VK_CONTROL if sign > 0 else travel.vk.VK_SPACE})

    def test_select_shortest_clear_direction_in_three_dimensions(self):
        f = replace(self.frame, foot_sweep=True, mount=6, mount_feet=(0, 10, 0))
        pts = XYZ(0, 10, 0), XYZ(20, 10, 0)
        q = airpath.Passage(f, pts, kind="OPTIONS")
        q.begin()
        self.addCleanup(q.close)
        options = "OPTIONS|OVER 3|0 10 0|10 23 0|20 10 0|LEFT 3|0 10 0|10 10 3|20 10 0"
        options += "|RIGHT 3|0 10 0|10 10 -5|20 10 0|UNDER 3|0 10 0|10 9 0|20 10 0"
        answer = q.check(replace(f, airpath=q.token+" "+options))
        self.assertEqual([name for name, _ in answer], ["UNDER", "LEFT", "RIGHT", "OVER"])
        self.assertAlmostEqual(answer[0][1].length, 2*math.sqrt(101))
        for wrong in ("10 nan 0", "10 0", "100000 0 3"):
            with self.assertRaises((TypeError, ValueError)):
                q.check(replace(f, airpath=q.token+" "+options.replace("10 9 0", wrong)))

    def test_air_first_and_confirmed_walking_bridge_only_as_fallback(self):
        f = replace(self.frame, foot_sweep=True, mount=6, mount_feet=(0, 1, 0), in_battle=False,
                    mount_speed=0, swimming=False)
        a, b = XYZ(0, 1, 0), XYZ(20, 1, 0)
        path = travel.Path([a,b], preserve=True)
        window = airpath.FlightWindow(path, path.length, ())
        hit = airpath.Obstruction((a, b), 0, path.length, "LINE")
        mover = chests.ChestTravel(SimpleNamespace(spot=None), lambda _: None)
        mover.next = Mock(return_value=f)
        mover.keys = Mock()
        q = airpath.Passage(f, (a,b), kind="CROSS")
        data = "CROSS 2 2 2|0 1 0|5 .32 0|5 0 0|15 0 0|15 .32 0|20 1 0"
        plan = q.plan(data)
        for bad in (data.replace("15 .32", "20 .32"), data.replace("5 .32", "5 4"),
                    data.replace("20 1", "21 1"), data.replace("2 2 2", "2 2 0")):
            with self.assertRaises(ValueError):
                q.plan(bad)
        mover.passage_query = Mock(side_effect=[airpath.QueryError("blocked"),
                                                airpath.QueryError("blocked"), (f, plan)])
        _, result = mover.repair_flight(window, hit, f, 0, terminal=False)
        self.assertEqual(result, plan)
        self.assertEqual([c.args[2] for c in mover.passage_query.call_args_list], ["OPTIONS", "MEND", "CROSS"])
        mover.passage_query = Mock(side_effect=airpath.QueryError("unloaded"))
        with self.assertRaises(airpath.QueryError):
            mover.repair_flight(window, hit, f, 0, terminal=False)
        self.assertEqual(mover.passage_query.call_count, 1)

    def test_both_atlases_and_verified_tree_corridor(self):
        for world in (100, 101):
            paths = terrain_routes.atlas(world)
            self.assertGreater(len(paths), 800)
            for key, raw in paths.items():
                values = list(map(float, key.split(",")))
                a, b = XYZ(*values[:3]), XYZ(*values[3:])
                points = terrain_routes.points(world, a, b)
                self.assertTrue(terrain_routes.known(world, a, b), key)
                self.assertFalse(terrain_routes.high_exit([a, *points, b]), key)
                self.assertEqual(len(raw), len(points))
        plan = airpath.parse((BASE / "validation/air-tree-9-10.txt").read_text())
        self.assertEqual(plan.confirmed, plan.length)
        self.assertAlmostEqual(plan.length, 129.89, places=2)
        self.assertGreater(max(p.y for p in plan.points), B.y + 8)
        self.assertEqual(len(self.shape().edges[1].knots),2)
        self.assertFalse(terrain_routes.verified(100,A,B))
        # A measured tree bypass belongs only to this synthetic survey.
        self.fixture_atlas({terrain_routes.key(A,B):[[p.x,p.y,p.z] for p in plan.points]})
        shape = self.shape()
        edge = shape.edges[1]
        self.assertFalse(shape.changed(edge))
        self.assertEqual(len(edge.knots), 10)
        for knot, p in zip(edge.knots[1:-1], plan.points, strict=True):
            self.assertLess(p.distance(knot), 0.001)
        self.assertFalse(shape.edits()["curves"])
        self.assertEqual(len(shape.edits(current_only=True)["curves"][edge.key]), 8)
        text, _ = route_preview.geometry(100, shape.source[0], {9: self.node}, shape)
        self.assertIn("P -649.619 152.500 -115.030", text)

    def test_regeneration_includes_saved_link_after_source_chest_was_claimed(self):
        from terrain_editor import Regeneration
        a,b = XYZ(-120,10,0),XYZ(120,10,0)
        points = [XYZ(-120,14,0),XYZ(-2,15,0),XYZ(3,14,0),XYZ(120,14,0)]
        terrain_routes.remember(100,a,b,points)
        pins = {terrain_routes.position(p) for p in (a,b)}
        chart = SimpleNamespace(world=100,shape=SimpleNamespace(terrain_pairs=(),chest_pins=pins))
        jobs = Regeneration().prepare(chart,replace(self.frame,in_battle=False))
        self.assertEqual([job[1][1] for job in jobs],[terrain_routes.key(a,b)])
        self.assertIn(points[1],jobs[0][-1])

    def test_legacy_regeneration_action_removed(self):
        import app
        self.assertFalse(hasattr(app.App, "regenerate_path"))
        self.assertFalse(hasattr(app.App, "toggle_terrain"))

    def test_regeneration_keeps_both_loaded_sections_of_one_corridor(self):
        from terrain_editor import Regeneration
        frame = replace(self.frame, in_battle=False)
        a,b = XYZ(-115,10,0), XYZ(115,10,0)
        middle = [XYZ(x,10,0) for x in (-110,-80,-25)]
        middle += [XYZ(0,10,60), XYZ(0,10,115), XYZ(10,10,60), XYZ(25,10,0), XYZ(80,10,0), XYZ(110,10,0)]
        terrain_routes.remember(100, a, b, middle)
        chart = SimpleNamespace(world=100, editing=False, chest_numbers={1:36},
                                shape=SimpleNamespace(terrain_pairs=[(a,b)]))
        regen = Regeneration()
        self.addCleanup(regen.cancel)
        jobs = regen.prepare(chart, frame)
        self.assertEqual(len(jobs), 2)
        regen.begin(chart, jobs)
        added = [XYZ(40,16,5), XYZ(-40,16,5)]
        for point in added:
            regen.tick(chart, frame)
            q = regen.query
            answer = response([q.start, point, q.goal])
            regen.tick(chart, replace(frame, airpath=q.token+" "+answer))
        self.assertEqual(regen.changed, 2)
        for point in added:
            self.assertIn(point, terrain_routes.corridor(100, a, b))

    def test_mounted_chest_regeneration_preserves_airborne_contact_at_both_ends(self):
        from terrain_editor import Regeneration
        west, box, east = list(daily_chests.Board(100, {}, {}).boxes.values())[34:37]
        pairs = [(west, box), (box, west), (east, box), (box, east)]
        paths = {terrain_routes.key(a,b):[[p.x+1,p.y+2,p.z] for p in (a,b)] for a,b in pairs}
        self.fixture_atlas(paths,mounted_stops={terrain_routes.position(box):[box.x,box.y+2,box.z]})
        stop = terrain_routes.mounted_stop(100, box)
        frame = replace(self.frame, in_battle=False, x=545.26, y=224.3, z=-338.18, mount=6)
        chart = SimpleNamespace(world=100, editing=False, chest_numbers={1:36},
                                shape=SimpleNamespace(terrain_pairs=pairs))
        regen = Regeneration()
        self.addCleanup(regen.cancel)
        jobs = regen.prepare(chart, frame)
        self.assertEqual(len(jobs), 4)
        regen.begin(chart, jobs)
        for i, (_, key, a, b, path) in enumerate(jobs):
            regen.tick(chart, frame)
            q = regen.query
            self.assertTrue(q.mounted_only)
            self.assertEqual(q.ground, (False, False))
            self.assertIn(stop, (q.start, q.goal))
            self.assertEqual(q.chest_ends, (q.start == stop, q.goal == stop))
            self.assertEqual(tuple(q.segment), path[slice(*key[3:])])
            self.assertEqual(regen.tick(chart, replace(frame, airpath=q.token+" KEEP")), i == 3)
            self.assertEqual(terrain_routes.survey_path(100, a, b), path)

    def test_close_mounted_turns_cannot_skip_the_entrance(self):
        from following import Path
        # Keep this sub-metre corner as a controller fixture. The current
        # balcony stop is outside it, so its approach no longer has to turn.
        points = [XYZ(545, 223.625, -341.25), XYZ(546.5, 224, -340.75),
                  XYZ(547, 224.25, -340.125), XYZ(549.89, 225, -340)]
        path = Path(points, strict=True, preserve=True, vertices=points[1:-1])
        path.hover_stops = (points[-1],)
        self.assertLess(points[-2].flat(points[-3]), 1.5)
        self.assertEqual(path.locate(points[-3], path.marks[-3]), path.marks[-3])
        self.assertEqual(path.target(points[-3], path.marks[-3], True)[0], points[-2])

    def test_regenerate_requires_explicit_start_and_stops_after_one_pass(self):
        from terrain_editor import Regeneration
        frame = replace(self.frame, in_battle=False)
        a, b = XYZ(0, 10, 0), XYZ(0, 10, 25)
        chart = SimpleNamespace(world=100, editing=False, chest_numbers={1: 36},
                                shape=SimpleNamespace(terrain_pairs=[(a, b)]))
        regen = Regeneration()
        self.addCleanup(regen.cancel)
        jobs = regen.prepare(chart, frame)
        self.assertFalse(regen.tick(chart, frame))
        self.assertIsNone(regen.query)
        regen.begin(chart, jobs)
        regen.tick(chart, frame)
        self.assertTrue(regen.query.mounted_only)
        self.assertIn(" 135 0", airpath.REQUEST.read_text())
        old = terrain_routes.corridor(100, a, b)
        self.assertTrue(regen.tick(chart, replace(frame, airpath=regen.query.token+" ERR blocked")))
        self.assertEqual(terrain_routes.corridor(100, a, b), old)
        self.assertFalse(terrain_routes.obstructed(100, a, b))
        self.assertIsNone(regen.owner)
        self.assertFalse(regen.tick(chart, frame))
        self.assertIsNone(regen.query)

    def test_regeneration_checks_saved_turns_even_without_chest_labels(self):
        from terrain_editor import Regeneration
        frame = replace(self.frame, in_battle=False, mount=6)
        a, b = XYZ(0,10,0), XYZ(0,10,25)
        terrain_routes.remember(100, a, b, [XYZ(0,14,0), XYZ(4,14,12), XYZ(0,14,25)])
        name = terrain_routes.key(a, b)
        saved = terrain_routes.survey_path(100, a, b)
        terrain_routes.finish_passage(100, name, saved)
        chart = SimpleNamespace(world=100, editing=False, chest_numbers={},
                                shape=SimpleNamespace(terrain_pairs=[(a,b)]))
        regen = Regeneration()
        self.addCleanup(regen.cancel)
        for answer in ("ERR unloaded", "ERR collision", "KEEP"):
            regen.begin(chart, regen.prepare(chart, frame))
            regen.tick(chart, frame)
            q = regen.query
            self.assertTrue(q.mounted_only)
            self.assertEqual(q.segment, saved)
            self.assertTrue(regen.tick(chart, replace(frame, airpath=q.token+" "+answer)))
            self.assertEqual(terrain_routes.survey_path(100, a, b), saved)
            hit = answer == "ERR collision"
            self.assertEqual(terrain_routes.obstructed(100, a, b), hit)
            self.assertEqual(regen.collisions, {name} if hit else set())
            self.assertEqual(terrain_routes.passage_done(100, name, saved), not hit)

    def test_unloaded_boundary_does_not_discard_the_valid_interior(self):
        from terrain_editor import Regeneration
        frame = replace(self.frame, in_battle=False, mount=6)
        a,b = XYZ(-130,10,0),XYZ(130,10,0)
        terrain_routes.remember(100,a,b,[XYZ(x,15,0) for x in (-130,-99,-50,0,50,90,130)])
        chart = SimpleNamespace(world=100,editing=False,shape=SimpleNamespace(terrain_pairs=[(a,b)]))
        regen = Regeneration()
        self.addCleanup(regen.cancel)
        regen.begin(chart,regen.prepare(chart,frame))
        regen.tick(chart,frame)
        full = regen.query.segment
        self.assertFalse(regen.tick(chart,replace(frame,airpath=regen.query.token+" ERR unloaded")))
        regen.tick(chart,frame)
        self.assertEqual(regen.query.segment,full[1:])
        self.assertTrue(regen.tick(chart,replace(frame,airpath=regen.query.token+" KEEP")))
        self.assertTrue(terrain_routes.passage_done(100,terrain_routes.key(a,b),full[1:]))
        self.assertFalse(terrain_routes.passage_done(100,terrain_routes.key(a,b),full))

    def test_chest_regeneration_sweeps_between_air_gates_and_keeps_both_walks(self):
        from terrain_editor import Regeneration

        frame = replace(self.frame, in_battle=False, mount=6)
        plan = airpath.parse("OK 7 0\n0 10 0 START\n0 10 5 BOARD\n0 17 5 CLEAR\n"
                             "0 18 18 CLEAR\n0 17 32 CLEAR\n0 10 32 LAND\n0 10 36 CLEAR")
        p = plan.prefix()
        a, b = p[0], p[-1]
        terrain_routes.remember_walk_in(100, plan)
        terrain_routes.remember(100, a, b, p[1:-1], contacts=(a,b))
        chart = SimpleNamespace(world=100, editing=False, shape=SimpleNamespace(terrain_pairs=[(a,b)]))
        regen = Regeneration()
        self.addCleanup(regen.cancel)
        middle = XYZ(4,18,18)
        for answer in ("KEEP", response([p[2],middle,replace(p[4],x=.005)]),
                       response([p[2],middle,p[4]])):
            regen.begin(chart,regen.prepare(chart,frame))
            regen.tick(chart,frame)
            q = regen.query
            self.assertTrue(q.mounted_only)
            self.assertEqual(q.ground, (False, False))
            self.assertEqual(tuple(q.segment), tuple(p[2:5]))
            self.assertTrue(regen.tick(chart,replace(frame,airpath=q.token+" "+answer)))
            saved = terrain_routes.corridor(100,a,b)
            self.assertEqual(terrain_routes.walk_out(100,saved),1)
            self.assertEqual(terrain_routes.walk_in(100,saved),4)
            self.assertTrue(terrain_routes.verified(100,a,b))
        self.assertEqual(saved, (*p[:3],middle,*p[4:]))

    def test_mounted_generation_refuses_unchecked_graph_chords(self):
        a, b = XYZ(0,10,0), XYZ(0,10,25)
        frame = replace(self.frame, mount=6)
        with airpath.LiveQuery(frame, b, origin=a, segment=(a,b), mounted_only=True) as query:
            for result in ("PENDING", response([a, b], "UNKNOWN")):
                with self.assertRaises(airpath.QueryError) as error:
                    query.check(replace(frame, airpath=query.token+" "+result))
                self.assertEqual(error.exception.code, "unloaded")

    def test_clear_roof_above_pickup_range_is_not_a_chest_dock(self):
        a, pin = XYZ(0,10,0), XYZ(0,10,25)
        roof, stop = XYZ(0,16,25), XYZ(1,13.5,25)
        frame = replace(self.frame, mount=6, in_battle=False)
        for reverse in (False, True):
            def order(x, y):
                return (y,x) if reverse else (x,y)
            start, end = order(a,roof)
            with airpath.LiveQuery(frame,end,origin=start,segment=(start,end),mounted_only=True,
                                   ground=(True,True),pins=order(a,pin),chest_ends=order(False,True)) as query:
                for reply in ("KEEP",response([start,end])):
                    with self.assertRaisesRegex(ValueError,"宝箱交互高度"):
                        query.check(replace(frame,airpath=query.token+" "+reply))
                result = query.check(replace(frame,airpath=query.token+" "+response(order(a,stop))))
                self.assertEqual(result.points[0 if reverse else -1].distance(stop),0)

    def test_bundled_hover_applies_only_to_the_flown_stop(self):
        tr = terrain_routes
        pin = XYZ(2, 10, 3)
        name = tr.position(pin)
        data = dict(body=3, hover_pins=[name], landings={name:[2, 14, 3]})
        cache = dict(paths={}, landing_revision={name:3})
        with (patch.object(tr, "catalog", return_value=data),
              patch.object(tr, "_read", return_value=cache)):
            self.assertEqual(tr.hover_stops(100), {name:XYZ(2, 14, 3)})
            with patch.dict(cache, landings={name:[2, 11, 5]}):
                self.assertEqual(tr.hover_stops(100), {})
            with patch.dict(data, landings={name:[2, 16, 3]}):
                self.assertEqual(tr.hover_stops(100), {})

    def test_old_high_chest_hover_never_replaces_the_pickup_floor(self):
        tr = terrain_routes
        a, chest = XYZ(0,10,0), XYZ(0,10,25)
        roof, pad = XYZ(0,16,25), XYZ(0,16,0)
        gates = [XYZ(0,20,0), XYZ(0,20,25)]
        # Ordinary stations still allow taller decks. Simulate a chest
        # written by an older version that did not check pickup height.
        tr.remember(100, a, chest, gates, contacts=(pad, roof))
        cache = tr._read(tr.cache_file(100), 100)
        cache["hover_pins"] = [tr.position(chest)]
        self.assertEqual(tr.landing(100,a), pad)
        self.assertEqual(tr.landing(100,chest), chest)
        self.assertNotIn(tr.position(chest), tr.hover_stops(100))
        self.assertFalse(tr.verified(100,a,chest))
        self.assertFalse(tr.remember(100, a, chest, gates, contacts=(pad, roof),
                                     chest_ends=(False,True)))
        stop = XYZ(1,14,25)
        self.assertTrue(tr.remember(100,a,chest,gates,contacts=(pad,stop),
                                    chest_ends=(False,True)))
        self.assertTrue(tr.verified(100,a,chest))
        self.assertEqual(tr.landing(100,chest),stop)

    def test_moving_a_shared_stop_invalidates_the_previous_line(self):
        tr = terrain_routes
        a, b, c = XYZ(0,10,0), XYZ(0,10,25), XYZ(0,10,50)
        tr.remember(100, a, b, [XYZ(0,15,0), XYZ(0,15,25)])
        self.assertTrue(tr.verified(100, a, b))
        stop = XYZ(2,13,25)
        tr.remember(100, b, c, [XYZ(2,16,25), XYZ(0,15,50)], contacts=(stop,c))
        self.assertTrue(tr.changed_contacts(100, tr.key(a, b)))
        self.assertFalse(tr.verified(100, a, b))
        self.assertTrue(tr.verified(100, b, c))
        tr.finish_passage(100, tr.key(a,b), tr.survey_path(100,a,b))
        self.assertTrue(tr.verified(100, a, b))

    def test_shortcut_credits_streaming_samples_without_saving_them_as_bends(self):
        a, b = XYZ(-90,10,0), XYZ(90,10,0)
        points = (a, XYZ(-90,18,0), XYZ(90,18,0), b)
        terrain_routes.remember(100,a,b,points[1:-1],partial=True)
        name = terrain_routes.key(a,b)
        self.assertGreater(len(terrain_routes.survey_path(100,a,b)),len(points))
        terrain_routes.finish_passage(100,name,points)
        self.assertTrue(terrain_routes.verified(100,a,b))
        self.assertEqual(terrain_routes.corridor(100,a,b),points)

    def test_ground_scan_uses_chest_flag_and_persists_measured_hover(self):
        from terrain_editor import Regeneration
        f = replace(self.frame, in_battle=False, mount=6)
        a, b = XYZ(0,10,0), XYZ(0,10,25)
        stop = XYZ(1,13.2,25)
        name = terrain_routes.position(b)
        chart = SimpleNamespace(world=100, editing=False, scan_ground=True,
                                shape=SimpleNamespace(terrain_pairs=[(a,b)], chest_pins={name}))
        r = Regeneration()
        self.addCleanup(r.cancel)
        r.begin(chart, r.prepare(chart,f))
        r.tick(chart,f)
        self.assertEqual(r.query.chest_ends, (False, True))
        self.assertIn(" 231 0", airpath.REQUEST.read_text())
        reply = response([a,XYZ(0,16,0),XYZ(2,13.3,20),stop])
        self.assertTrue(r.tick(chart,replace(f,airpath=r.query.token+" "+reply)))
        self.assertEqual(terrain_routes.hover_stops(100)[name], stop)
        self.assertEqual(terrain_routes.corridor(100,a,b)[-1], stop)

    def test_queued_mounted_lines_share_repaired_stop_and_keep_original_pin(self):
        from terrain_editor import Regeneration
        frame = replace(self.frame, in_battle=False, mount=6)
        a, b, c = XYZ(0,10,0), XYZ(0,10,25), XYZ(0,10,50)
        old, stop = XYZ(-2,10,25), XYZ(2,13,25)
        for x,y in ((a,b),(b,c)):
            terrain_routes.remember(100,x,y,[XYZ(0,15,x.z),XYZ(0,15,y.z)],
                                    contacts=(a,old) if x==a else (old,c))
        chart = SimpleNamespace(world=100, editing=False,
                                shape=SimpleNamespace(terrain_pairs=[(a,b),(b,c)]))
        r = Regeneration()
        self.addCleanup(r.cancel)
        r.begin(chart, r.prepare(chart,frame))
        r.tick(chart,frame)
        self.assertEqual(r.query.goal,old)
        self.assertEqual(r.query.pins,(a,b))
        self.assertIn(" 143 2 ",airpath.REQUEST.read_text())
        reply = response([a,XYZ(0,16,0),XYZ(2,16,25),stop])
        r.tick(chart,replace(frame,airpath=r.query.token+" "+reply))
        r.tick(chart,frame)
        self.assertEqual(r.query.start,stop)
        self.assertEqual(r.query.pins,(b,c))
        self.assertTrue(r.tick(chart,replace(frame,airpath=r.query.token+" KEEP")))
        self.assertEqual(terrain_routes.corridor(100,a,b)[-1],stop)
        self.assertEqual(terrain_routes.corridor(100,b,c)[0],stop)
        self.assertTrue(terrain_routes.verified(100,b,c))

    def test_walk_in_keeps_air_to_floor_handoff_only_on_the_checked_entry(self):
        plan = airpath.parse("OK 5 0\n0 20 0 START\n0 19 12 CLEAR\n"
                            "0 10 12 LAND\n0 10 18 CLEAR\n0 10 24 CLEAR")
        self.assertEqual(plan.walk_at, 2)
        path = plan.prefix()
        terrain_routes.remember_walk_in(100, plan)
        self.assertEqual(terrain_routes.walk_in(100, path), 1)
        self.assertIsNone(terrain_routes.walk_in(100, [*path[:-1], XYZ(0,19,24)]))
        self.assertIsNone(terrain_routes.walk_in(100, [path[0], XYZ(2,19,12), *path[2:]]))
        with self.assertRaises(ValueError):
            airpath.parse("OK 3 0\n0 15 0 START\n5 10 0 LAND\n0 10 6 CLEAR")

    def test_both_flights_land_before_saved_floor_corridor(self):
        plan = airpath.parse("OK 5 0\n0 20 0 START\n0 19 12 CLEAR\n"
                            "0 10 12 LAND\n0 10 18 CLEAR\n0 10 24 CLEAR")
        terrain_routes.remember_walk_in(100, plan)
        route = safe_route.Flight(plan.points, False)
        goal = Spot(100, 500001, "洞内目标", "固定", 11, 0, 10, 24)
        top = replace(self.frame, mount=6, z=12, y=19, forward=(0, 0, 1), in_battle=False)
        foot = replace(top, mount=0, grounded=True, y=10, seq=12)
        for kind in (travel.Travel, chests.ChestTravel):
            driver = Mock(spot=goal)
            mover = kind(driver, Mock(), transit=True)
            mover.auto_terrain = True
            mover.keys = Mock()
            mover.restore_ride = Mock(side_effect=AssertionError("remounted below the roof"))
            mover.dismount = Mock(return_value=replace(foot, y=17, seq=11, grounded=False))
            driver.wait.return_value = foot
            mover.next = Mock(side_effect=[replace(foot, z=18, seq=13), replace(foot, z=24, seq=14)])
            mover.follow_view = lambda frame, *_: frame
            with patch("airpath.LiveQuery", side_effect=AssertionError("in-flight query")):
                end = mover.follow_leg(top, goal, route)
            self.assertEqual((end.z, end.mount), (24, 0))
            mover.dismount.assert_called_once_with(walk_in=True)
            self.assertFalse(driver.wait.call_args.args[0](mover.dismount.return_value))
            self.assertTrue(driver.wait.call_args.args[0](foot))

    def test_measured_chest_feet_stop_at_air_gate_and_walk_the_final_bend(self):
        plan = airpath.parse("OK 5 0\n0 19 0 START\n0 19 12 CLEAR\n"
                            "0 10 12 LAND\n0 10 18 CLEAR\n6 10 18 CLEAR")
        terrain_routes.remember_walk_in(100, plan)
        goal = Spot(100, 0, "银宝箱", "宝箱", 10, 6, 10, 18)
        mover = chests.ChestTravel(Mock(spot=goal), Mock())
        mover.auto_terrain = True
        mover.keys = Mock()
        mover.navigation = Mock()
        top = replace(self.frame, mount=6, y=21.5, z=12, forward=(0,0,1),
                      mount_feet=(0,19,12), in_battle=False)
        foot = replace(top, mount=0, mount_feet=None, grounded=True, y=10)
        mover.dismount = Mock(return_value=foot)
        mover.board = Mock(side_effect=AssertionError("remounted in the tunnel"))
        mover.next = Mock(side_effect=[replace(foot,z=18), replace(foot,x=6,z=18)])
        with patch("airpath.LiveQuery", side_effect=AssertionError("in-flight query")):
            end = mover.follow_leg(top, goal, safe_route.Flight(plan.points,False))
        self.assertEqual((end.x, end.z, end.mount), (6,18,0))
        mover.dismount.assert_called_once()
        valid = mover.dismount.call_args.kwargs["only_if"]
        self.assertTrue(valid(top))
        self.assertFalse(valid(replace(top, mount_feet=(0,19,15))))
        self.assertFalse(valid(replace(top, in_battle=True)))
        path, s = mover.navigation.advance.call_args.args
        self.assertEqual(s, path.length)
        self.assertEqual(len(path.points), 5)
        self.assertFalse(mover.walking_corridor)

    def test_touching_gate_at_speed_still_checks_stop_before_walking(self):
        points = [XYZ(0,19,0), XYZ(5,19,0), XYZ(5,19,7), XYZ(5,10,7), XYZ(5,10,14)]
        path = travel.Path(points, preserve=True)
        mover = chests.ChestTravel(Mock(spot=points[-1], interrupted=0), Mock())
        f = replace(self.frame, mount=6, mount_feet=(5,19,5.8), motion_ms=0, in_battle=False,
                    forward=(0,0,1))
        at_gate = replace(f, mount_feet=(5,19,7), motion_ms=100, seq=f.seq+1)
        stopped = replace(at_gate, motion_ms=200, seq=f.seq+2)
        mover.keys = Mock()
        mover.next = Mock(side_effect=[at_gate, stopped])
        with patch.object(path, "forward_contact", side_effect=[None, path.marks[2], None]):
            self.assertIs(mover.follow_chest_path(path, f, 0, walk_gate=2), stopped)

    def test_city_ten_waits_for_neutral_input_and_mount_speed_at_the_walk_gate(self):
        # The incoming bend is only 1.65 m from the dismount. The game
        # reported 3.04 m/s while the foot displacement was already small.
        points = [XYZ(-144.417,251.242,599.813), XYZ(-145.27,250.323,598.74),
                  XYZ(-145.27,238.823,598.74), XYZ(-145.27,238.823,594.74)]
        path = travel.Path(points, preserve=True)
        for initial, held in ((3.04, set()), (.32, {ord("W"), ord("A")})):
            with self.subTest(speed=initial):
                mover = chests.ChestTravel(Mock(spot=points[-1], interrupted=0), Mock())
                mover.held = held
                mover.keys = Mock(side_effect=lambda keys=(): setattr(mover, "held", set(keys)))
                f = replace(self.frame, mount=6, mount_speed=initial, motion_ms=100,
                            mount_feet=(-144.906,250.574,599.594), in_battle=False, forward=(0,0,1))
                rolling = replace(f, seq=f.seq+1, motion_ms=210, mount_speed=2.0)
                stopped = replace(f, seq=f.seq+2, motion_ms=320, mount_speed=.1)
                mover.next = Mock(side_effect=[rolling, stopped])
                out = mover.follow_chest_path(path, f, 0, walk_gate=1)
                self.assertIs(out, stopped)
                self.assertFalse(mover.held)
                self.assertEqual(mover.next.call_count, 2)
                self.assertTrue(all(not call.args for call in mover.keys.call_args_list))

    def test_departure_and_landing_markers_round_trip_across_both_vertical_shafts(self):
        rows = ("OK 6 0\n0 10 0 START\n0 10 5 BOARD\n0 17 5 CLEAR\n0 32 5 CLEAR\n"
                "0 32 32 CLEAR\n0 17 32 CLEAR\n0 10 32 LAND\n0 10 36 CLEAR")
        plan = airpath.parse(rows)
        self.assertEqual((plan.board_at, plan.walk_at), (1,6))
        terrain_routes.remember_walk_in(100, plan)
        terrain_routes._read.cache_clear()
        for path in (plan.prefix(), plan.prefix()[::-1]):
            self.assertEqual(terrain_routes.walk_out(100, path), 1)
            self.assertEqual(terrain_routes.walk_in(100, path), 5)
        for bad in (rows.replace("0 17 5", "2 17 5"), rows.replace("0 17 5", "0 32 5"),
                    rows.replace("0 17 5 CLEAR", "0 17 5 BOARD"),
                    rows.replace("0 10 36 CLEAR", "0 10 36 BOARD")):
            with self.assertRaises(ValueError):
                airpath.parse(bad)

    def test_transfer_34_counters_excess_rise_but_keeps_the_next_uphill_leg(self):
        top = XYZ(293.936, 152.816, -338.38)
        next_bend = XYZ(275.5, 153.5, -331.5)
        moving = replace(self.frame, x=292.9, y=154.3, z=-338.6, mount=6, mount_floor=False)
        impulse = travel.FlightMotion()
        impulse.vertical = 9.6
        self.assertTrue(impulse.brake_rise(moving, top, next_bend))
        self.assertFalse(impulse.brake_rise(replace(moving, y=150.61), top, next_bend))
        self.assertFalse(impulse.brake_rise(moving, top, XYZ(275.5, 175, -331.5)))
        self.assertFalse(impulse.brake_rise(moving, top, XYZ(top.x, 165, top.z)))
        impulse.vertical = -2.0
        self.assertFalse(impulse.brake_rise(moving, top, next_bend))

    def test_reverse_landing_walks_out_before_summoning_the_mount(self):
        plan = airpath.parse("OK 5 0\n0 20 0 START\n0 19 12 CLEAR\n"
                            "0 10 12 LAND\n0 10 18 CLEAR\n0 10 24 CLEAR")
        terrain_routes.remember_walk_in(100, plan)
        path = list(reversed(plan.points))
        self.assertEqual(terrain_routes.walk_out(100, path), 2)
        self.assertIsNone(terrain_routes.walk_out(100, [XYZ(0,16,24), *path[1:]]))
        goal = Spot(100, 500001, "离开洞口", "固定", 12, 0, 20, 0)
        f = replace(self.frame, mount=0, grounded=True, z=24, seq=10,
                    forward=(0,0,-1), in_battle=False)
        foot = replace(f, z=12, seq=12)
        air = replace(f, z=12, y=13, seq=13, mount=6, grounded=False)
        for kind in (travel.Travel, chests.ChestTravel):
            mover = kind(Mock(spot=goal), Mock(), transit=True)
            mover.auto_terrain = True
            mover.rejoin_route = True
            mover.rejoin = Mock(side_effect=AssertionError("cut across the ground approach"))
            mover.keys, mover.sprint = Mock(), Mock()
            mover.restore_ride = Mock(return_value=air)
            climb = [replace(air,y=14+i,seq=14+i) for i in range(6)]
            depart = [replace(air,z=11-i,y=19+(i+1)/12,seq=20+i) for i in range(12)]
            mover.next = Mock(side_effect=[replace(f,z=18,seq=11), foot, *climb, *depart])
            mover.follow_view = lambda frame, *_: frame
            with patch("airpath.LiveQuery", side_effect=AssertionError("queried collision during playback")):
                if kind is chests.ChestTravel:
                    mover.dismount = Mock(return_value=f)
                    end = mover.fly(replace(f,mount=6,mount_feet=(0,10,24)), goal, (), path)
                    mover.dismount.assert_called_once()
                    self.assertTrue(mover.dismount.call_args.kwargs["walk_in"])
                else:
                    end = mover.follow_leg(f, goal, safe_route.Flight(path, False))
            self.assertLessEqual(end.z, 2.8)
            self.assertEqual(mover.sprint.call_count, 2)
            mover.restore_ride.assert_called_once_with(foot, initial=True)

    def test_old_drawings_cannot_replace_automatic_routes_or_change_the_file(self):
        expected = self.shape().geometry()
        data = {"heights": {"9": 140}, "curves": {}, "anchors": {}}
        self.file.write_text(json.dumps(data))
        shape = self.shape()
        self.assertTrue(shape.automatic)
        self.assertEqual(shape.geometry(),expected)
        self.assertEqual(json.loads(self.file.read_text()), data)
        recording = ({10: SimpleNamespace(points=[A, B])}, {"schema": 2})
        recorded = Shape(100, 500001, 0, [station(B, 10)], {10: 44}, recording=recording)
        self.assertFalse(recorded.automatic)
        self.assertEqual(recorded.edges[0].points, [A, B])
        self.file.unlink()
        terrain_routes.DISABLED.touch()
        self.assertEqual(len(self.shape().edges[1].knots), 2)

    def test_cave_roof_does_not_authorize_a_vertical_exit(self):
        a = XYZ(539.870, 130.323, -107.390)
        b = XYZ(542.852, 130.735, -102.379)
        self.assertTrue(terrain_routes.known(100, a, b))
        self.assertFalse(terrain_routes.points(100, a, b))
        terrain_routes.remember(100, a, b, [XYZ(a.x, a.y + 40, a.z), XYZ(b.x, b.y + 40, b.z)])
        shape = self.shape(a, b)
        self.assertEqual(shape.awaiting_terrain, {10})
        self.assertTrue(terrain_routes.high_exit(shape.edges[1].points))
        data, markers = route_preview.geometry(100, shape.source[0], {9: self.node}, shape)
        self.assertIn("待复查", data)
        self.assertNotIn("P ", data.split("G 10\n")[1])
        self.assertFalse(markers[10])
        mover = travel.Travel(Mock(), Mock(), transit=True)
        mover.auto_terrain = True
        mover.keys = Mock()
        mover.replay = Mock()
        with self.assertRaisesRegex(travel.RetrySegment, "洞内"):
            mover.follow_leg(replace(self.frame, airpath=""), b, shape.edges[1])
        mover.replay.assert_not_called()
        terrain_routes.remember(100, a, b, [XYZ(a.x, 135, a.z), XYZ(b.x, 135, b.z)])
        self.assertFalse(self.shape(a, b).awaiting_terrain)

    def test_caves_compare_real_exit_to_a_usable_surface_landing(self):
        nodes = transfer_nodes(100)
        pad = nodes[1000004]
        a,b = XYZ(pad.x+40,pad.y-15,pad.z), XYZ(pad.x+10,pad.y,pad.z)
        name = terrain_routes.key(a,b)
        via = [[a.x,a.y+5,a.z],[a.x,a.y+5,a.z+100],[b.x,b.y+5,b.z]]
        self.fixture_atlas({name:via,terrain_routes.key(pad,b):[]},passages={name:[pad.id]})
        measured = sweep.passage_cost(100,a,b,())
        self.assertGreater(measured*sweep.CRUISE_SPEED, a.distance(b)+90)
        self.assertTrue(terrain_routes.passage_guide(100,terrain_routes.corridor(100,a,b)))
        for enabled in (True,False):
            legs = [sweep.Leg(a,0,None),sweep.Leg(b,0,None)]
            sweep.compare_passages(legs,[replace(pad,unlocked=enabled)],())
            self.assertEqual(legs[-1].node,pad.id if enabled else None)
            if not enabled:
                self.assertAlmostEqual(legs[-1].seconds,measured)

    def test_cave_recheck_runs_off_page_and_never_erases_a_checked_bend(self):
        name = terrain_routes.key(XYZ(620,120,-147),XYZ(780,122,-147))
        self.fixture_atlas({name:[[620,125,-147],[640,127,-145],[780,127,-147]]},
                           passages={name:[1000004]})
        survey = TerrainSurvey()
        self.addCleanup(survey.close)
        frame = replace(self.frame, x=640, z=-147, in_battle=False)
        survey.tick(None, frame)
        self.assertIsNotNone(survey.query)
        self.assertEqual(survey.query.kind, "FIX")
        self.assertGreater(len(survey.query.segment), 2)
        self.assertIn(False, survey.query.ground)
        key = survey.key[1]
        before = terrain_routes.atlas(100)[key]
        survey.tick(None, replace(frame, airpath=survey.query.token + " KEEP"))
        self.assertEqual(terrain_routes.atlas(100)[key], before)
        self.assertNotIn(key, terrain_routes.additions(100))
        i, j = survey.key[3:]
        self.assertTrue(terrain_routes.passage_done(100, key, survey.path[i:j]))
        survey.retry.clear()
        self.assertNotIn(survey.key, [p[1] for p in survey.candidates(None, frame, 1)])

    def test_installed_link_is_not_resurveyed_when_a_rider_passes(self):
        a, b = XYZ(5, 10, 0), XYZ(45, 10, 0)
        name = terrain_routes.key(a, b)
        meta = {"paths": {name: []}, "body": 2}
        chart = SimpleNamespace(world=100, shape=SimpleNamespace(terrain_pairs=[(a, b)]))
        with (patch.object(terrain_routes, "catalog", return_value=meta),
              patch.object(terrain_routes, "atlas", return_value=meta["paths"])):
            survey = TerrainSurvey()
            self.assertFalse(list(survey.candidates(chart, self.frame, 0)))
            meta["local"] = [name]
            self.assertTrue(list(survey.candidates(chart, self.frame, 0)))
            self.assertTrue(terrain_routes.remember(100, a, b, ()))
            self.assertFalse(list(survey.candidates(chart, self.frame, 0)))

    def test_old_body_cache_cannot_restore_obsolete_bends_or_contacts(self):
        import json
        tr = terrain_routes
        a, b = XYZ(10, 10, 0), XYZ(75, 10, 0)
        name = tr.key(a, b)
        pins = {tr.position(a): [10, 11, 0]}
        meta = {"paths": {name: [[10, 18, 0], [75, 18, 0]]}, "body": 3, "landings": pins}
        old = dict(version=tr.VERSION, world=100, checked={name:2},
                   paths={name: [[10, 13, 0], [75, 13, 0]]},
                   landings={tr.position(a): [10, 16, 0]})
        tr.cache_file(100).write_text(json.dumps(old))
        with (patch.object(tr, "catalog", return_value=meta),
              patch.object(tr, "atlas", return_value=meta["paths"])):
            self.assertEqual([p.y for p in tr.corridor(100,a,b)], [11,18,18,10])
            self.assertTrue(tr.verified(100,a,b))
            self.assertTrue(tr.remember(100, a, b, [XYZ(10, 20, 0), XYZ(75, 20, 0)],
                                        contacts=(a,b)))
            tr.additions.cache_clear()
            tr._read.cache_clear()
            self.assertEqual([p.y for p in tr.corridor(100,a,b)], [10,20,20,10])
            self.assertTrue(tr.verified(100,a,b))

    def test_chest_8_both_approaches_avoid_the_obstructed_segments_despite_old_hints(self):
        tr = terrain_routes
        a, b = XYZ(774.58,203.92,952.38), XYZ(714.04,223.95,767.52)
        pad, relay = XYZ(676.233,291.457,1097.106), XYZ(708.02,228.28,960.20)
        direct, entry = tr.key(a,b), tr.key(pad,relay)
        stale = {direct:[[774.58002,209.42,952.38],[746,222,870],[714.03998,229.45,767.52002]],
                 entry:[[676.233,295.457,1097.106],[703.5,247.5,999.5],[706,246,994],
                        [708.02,232.28,960.2]]}
        old = dict(version=1, world=101, paths=stale, graph=dict.fromkeys(stale,3))
        tr.cache_file(101).write_text(json.dumps(old))
        for start,end in ((a,b),(pad,relay)):
            self.assertFalse(tr.bends(101,start,end))
            self.assertFalse(tr.verified(101,start,end))
            self.assertTrue(tr.generation_pending(101,tr.key(start,end)))
            self.assertNotIn(tr.key(start,end),tr.additions(101))
        self.assertEqual(json.loads(tr.cache_file(101).read_text()),old)

    def test_new_atlas_keeps_local_sweeps_and_current_graphs_for_pending_routes(self):
        tr = terrain_routes
        names = [tr.key(XYZ(0,10,z), XYZ(20,10,z)) for z in range(6)]
        data = dict(body=3, paths=dict.fromkeys(names,[]), refine=[names[0]])
        rows = {k:[[0,15,z],[20,15,z]] for z,k in enumerate(names)}
        old = dict(version=tr.VERSION, world=101, paths=rows, graph=dict.fromkeys(names[:5],3),
                   checked={names[5]:3}, contacts={names[1]:names[1]},
                   passage_edges={names[2]:["3/"+names[2]]})
        del data["paths"][names[3]]
        tr.cache_file(101).write_text(json.dumps(old))
        with patch.object(tr,"catalog",return_value=data):
            self.assertEqual(tr.additions(101),{k:v for k,v in rows.items() if k!=names[4]})

    def test_flown_route_supersedes_only_partial_graph_at_the_same_contacts(self):
        tr = terrain_routes
        a, b = XYZ(0,10,0), XYZ(20,10,0)
        name = tr.key(a,b)
        saved = [[0,17,0],[20,17,0]]
        partial = [[0,13,0],[20,13,0]]
        data = dict(body=3, paths={name:saved}, contacts={name:name})
        cache = dict(version=tr.VERSION, world=100, paths={name:partial},
                     graph={name:3}, contacts={name:name}, passage_edges={name:["3/"+name]})
        tr.cache_file(100).write_text(json.dumps(cache))
        with (patch.object(tr, "catalog", return_value=data),
              patch.object(tr, "atlas", return_value=data["paths"])):
            self.assertEqual(tr.bends(100,a,b), (XYZ(0,17,0), XYZ(20,17,0)))
            self.assertTrue(tr.verified(100,a,b))
            self.assertEqual(tr.additions(100)[name], partial)
            active = tr._read(tr.cache_file(100),100)
            active["landings"] = {tr.position(b):[21,10,0]}
            self.assertFalse(tr.verified(100,a,b))
            self.assertTrue(tr.changed_contacts(100,name))
            active.pop("landings")
            active["graph"].clear()
            active["checked"] = {name:3}
            self.assertEqual(tr.bends(100,a,b), (XYZ(0,13,0), XYZ(20,13,0)))
            self.assertTrue(tr.verified(100,a,b))
            active["blocked"] = {name:3}
            self.assertFalse(tr.verified(100,a,b))
        self.assertEqual(json.loads(tr.cache_file(100).read_text()),cache)

    def test_known_failed_sweep_requires_the_exact_bends_and_verified_contacts(self):
        tr = terrain_routes
        a, b = XYZ(0, 10, 0), XYZ(20, 10, 0)
        name = tr.key(a, b)
        old = [[0, 17, 0], [8, 17, 1], [20, 17, 0]]
        flown = [[0, 17, 0], [8, 14, 1], [20, 17, 0]]
        data = dict(body=3, paths={name:flown}, contacts={name:name}, superseded={name:old})
        cache = dict(version=tr.VERSION, world=100, paths={name:old},
                     checked={name:3}, contacts={name:name})
        tr.cache_file(100).write_text(json.dumps(cache))
        with (patch.object(tr, "catalog", return_value=data),
              patch.object(tr, "atlas", return_value=data["paths"])):
            self.assertEqual(tr.bends(100, a, b)[1], XYZ(8, 14, 1))
            self.assertTrue(tr.verified(100, a, b))
            with patch.dict(data, refine=[name]):
                self.assertTrue(tr.uses_local_path(100, name))
            with patch.dict(data, contacts={name:tr.key(a, XYZ(20, 11, 0))}):
                self.assertTrue(tr.uses_local_path(100, name))
            tr.additions(100)[name][1][1] = 16.5
            self.assertEqual(tr.bends(100, a, b)[1], XYZ(8, 16.5, 1))
        self.assertEqual(json.loads(tr.cache_file(100).read_text()), cache)

    def test_only_the_retired_stop_switches_to_the_matching_flown_approach(self):
        tr = terrain_routes
        a, b = XYZ(0, 10, 0), XYZ(20, 10, 0)
        name, pin = tr.key(a, b), tr.position(b)
        old = [21, 14.5, 0]
        stop = [20, 11, 0]
        data = dict(body=3, paths={name:[[0, 15, 0], [20, 15, 0]]}, landings={pin:stop},
                    contacts={name:tr.key(a, XYZ(*stop))}, superseded_landings={pin:old})
        cache = dict(version=tr.VERSION, world=100, paths={name:[[0, 17, 0], [21, 17, 0]]},
                     checked={name:3}, contacts={name:tr.key(a, XYZ(*old))},
                     landings={pin:old}, landing_revision={pin:3})
        tr.cache_file(100).write_text(json.dumps(cache))
        with (patch.object(tr, "catalog", return_value=data),
              patch.object(tr, "atlas", return_value=data["paths"])):
            self.assertEqual(tr.landing(100, b), XYZ(*stop))
            self.assertFalse(tr.uses_local_path(100, name))
            self.assertTrue(tr.verified(100, a, b))
            local = tr._read(tr.cache_file(100), 100)
            local["landings"][pin] = [21, 13, 0]
            self.assertEqual(tr.landing(100, b), XYZ(21, 13, 0))
            self.assertTrue(tr.uses_local_path(100, name))
            self.assertFalse(tr.verified(100, a, b))
            local["contacts"][name] = tr.key(a, XYZ(21, 13, 0))
            self.assertTrue(tr.verified(100, a, b))
        self.assertEqual(json.loads(tr.cache_file(100).read_text()), cache)

    def test_pending_remote_pairs_refresh_once_even_when_the_page_differs(self):
        a, b = XYZ(450, 10, 0), XYZ(500, 10, 0)
        name = terrain_routes.key(a, b)
        path = [XYZ(a.x, 14, 0), XYZ(b.x, 14, 0)]
        meta = {"refine": [name]}
        chart = SimpleNamespace(world=100, editing=False, shape=None)
        f = replace(self.frame, world=101, in_battle=False)
        survey = TerrainSurvey()
        self.addCleanup(survey.close)
        with (patch.object(terrain_routes, "catalog", return_value=meta),
              patch.object(terrain_routes, "atlas", return_value={name: [[450,14,0],[500,14,0]]})):
            survey.tick(chart, f)
            self.assertEqual(survey.query.kind, "GRAPH")
            reply = survey.query.token + " " + response(path, "UNKNOWN")
            self.assertTrue(survey.tick(chart, replace(f, airpath=reply)))
            self.assertFalse(terrain_routes.wants_graph(101, name))
            survey.retry.clear()
            survey.tick(chart, f)
            self.assertIsNone(survey.query)

    def test_remote_graph_keeps_nearby_clearance_pending_until_a_local_sweep(self):
        a, b = XYZ(450,10,0), XYZ(500,10,0)
        name = terrain_routes.key(a,b)
        path = [XYZ(450,15.5,0), XYZ(500,15.5,0)]
        meta = {"body":3, "refine":[name], "paths":{name:[]}}
        f = replace(self.frame, world=101, in_battle=False)
        survey = TerrainSurvey()
        self.addCleanup(survey.close)
        with (patch.object(terrain_routes, "catalog", return_value=meta),
              patch.object(terrain_routes, "atlas", return_value=meta["paths"])):
            survey.tick(None, f)
            reply = survey.query.token + " " + response(path, "UNKNOWN")
            self.assertTrue(survey.tick(None, replace(f,airpath=reply)))
            self.assertTrue(terrain_routes.generation_pending(101, name))
            self.assertFalse(terrain_routes.wants_graph(101, name))
            self.assertNotIn(name,terrain_routes._read(terrain_routes.cache_file(101),101)["checked"])
            f = replace(f, x=480)
            survey.tick(None,f)
            self.assertEqual(survey.query.kind,"FIX")
            self.assertTrue(survey.tick(None,replace(f,airpath=survey.query.token+" KEEP")))
            self.assertFalse(terrain_routes.generation_pending(101, name))
            self.assertFalse(terrain_routes.remember(101,a,b,path,verified=False))
            self.assertEqual(terrain_routes.points(101,a,b), ())

    def test_long_chest_link_requires_all_loaded_sections_before_completion(self):
        a, b = XYZ(0,10,0), XYZ(270,10,0)
        name = terrain_routes.key(a,b)
        meta = {"body":3,"local":[name],"paths":{name:[[0,17,0],[270,17,0]]}}
        chart = SimpleNamespace(world=101, editing=False, shape=SimpleNamespace(terrain_pairs=[(a,b)]))
        survey = TerrainSurvey()
        self.addCleanup(survey.close)
        with (patch.object(terrain_routes, "catalog", return_value=meta),
              patch.object(terrain_routes, "atlas", return_value=meta["paths"])):
            for x in (0,100,270):
                f = replace(self.frame, world=101, in_battle=False, x=x)
                survey.tick(chart,f)
                self.assertEqual(survey.query.kind,"FIX")
                self.assertTrue(all(p.flat(f) < 105 for p in survey.query.segment))
                survey.tick(chart,replace(f,airpath=survey.query.token+" KEEP"))
                self.assertEqual(terrain_routes.generation_pending(101, name), x != 270)
            self.assertEqual(len(terrain_routes.points(101,a,b)),2)
            self.assertFalse(list(survey.candidates(chart,f,0)))

    def test_provisional_chest_routes_are_revisited_without_opening_the_page(self):
        a, b = XYZ(488, 10, 0), XYZ(500, 10, 0)
        name = terrain_routes.key(a, b)
        with (patch.object(terrain_routes, "catalog", return_value={"provisional": [name]}),
              patch.object(terrain_routes, "atlas", return_value={})):
            self.assertEqual(list(terrain_routes.pending_pairs(101)), [(a, b)])
            terrain_routes.remember(101, a, b, [XYZ(488,14,0), XYZ(500,14,0)])
            self.assertFalse(list(terrain_routes.pending_pairs(101)))

    def test_chest_approach_and_return_share_the_cave_mouth(self):
        boxes = list(daily_chests.Board(100, {}, {}).boxes.values())
        self.assertAlmostEqual(boxes[38].y, 104.97, places=2)
        exits = {terrain_routes.position(boxes[i]):[517,138,-106] for i in (37,38)}
        gate = XYZ(517,138,-106)
        paths = {terrain_routes.key(a,b):[] for i in (37,38,40)
                 for a,b in ((boxes[i],gate),(gate,boxes[i]))}
        self.fixture_atlas(paths,exits=exits)
        for i in (37, 38):
            a, b = boxes[i].point, boxes[40].point
            for start, end in ((a, b), (b, a)):
                self.assertTrue(terrain_routes.known(100, start, end))
                path = terrain_routes.corridor(100, start, end)
                self.assertTrue(any(p.flat(XYZ(517, 138, -106)) < 0.05 for p in path))
                guide = terrain_routes.passage_guide(100, path)
                chunks = list(terrain_routes.sections(*guide))
                self.assertGreaterEqual(len(chunks), 2)
                self.assertIsNone(chunks[-1])
                self.assertTrue(any(chunk and chunk[-1].flat(XYZ(517, 138, -106)) < 0.05
                                    for chunk in chunks))
        self.assertEqual(len(terrain_routes.pieces(100, boxes[37], boxes[38])), 1)

    def test_new_shortcut_has_no_old_cave_corridor_and_checks_without_a_drag(self):
        from chest_graph import ShortcutGraph
        board = daily_chests.Board(100, {}, {})
        index = {n: key for key, n in board.numbers.items()}
        shape = ShortcutGraph(board.build(index[39], index[41]))
        self.assertEqual(len(shape.edges[0].knots),2)
        shape.fresh_shortcut = True
        chart = SimpleNamespace(world=100, shape=shape, editing=True, drag=None, edited=Mock())
        editor = TerrainEditor()
        self.addCleanup(editor.close)
        editor.observe(chart, self.frame, True)
        self.assertEqual(len(editor.pending), len(shape.edges[0].knots)-1)
        editor.due = 0
        editor.tick(replace(self.frame, in_battle=False))
        self.assertEqual(editor.query.kind, "FIX")
        editor.tick(replace(self.frame, in_battle=False, airpath=editor.query.token+" ERR blocked"))
        self.assertTrue(editor.blocked)
        self.assertTrue(editor.busy(chart, self.frame))

    def test_chest_pickup_and_transfer_keep_generated_bends_without_queries(self):
        box = chests.Chest(100, 5, "Chest", 45, 10, 0)
        points = [XYZ(0,10,0), XYZ(22,14,8), XYZ(45,10,0)]
        for transfer in (False, True):
            start = replace(self.frame, mount=6, in_battle=False, airpath="UNAVAILABLE")
            mover = chests.ChestTravel(Mock(spot=box.point), Mock(), transit=True)
            mover.departure = transfer
            mover.auto_terrain = True
            mover.rejoin_route = not transfer
            mover.keys, mover.replay = Mock(), Mock(return_value=start)
            with patch("airpath.LiveQuery", side_effect=AssertionError("unexpected query")):
                self.assertIs(mover.fly(start, box.point, (), points), start)
            self.assertEqual(mover.replay.call_args.args[0].points, points)
            mover.keys.assert_called_with()
            self.assertFalse(mover.flying)
            mover.replay.side_effect = travel.RetrySegment("lost movement")
            with self.assertRaises(travel.RetrySegment):
                mover.fly(start, box.point, (), points)
            mover.keys.assert_called_with()
            self.assertFalse(mover.following_vertices)

    def test_chest_dock_requires_a_fresh_specific_result(self):
        box = chests.Chest(100, 5, "Chest", 4, 0, 0)
        with airpath.LiveQuery(self.frame, box, dock=True) as q:
            self.assertIn(" DOCK ", airpath.REQUEST.read_text())
            valid = "EDGE;2.1,0,1;0,-2.7,0"
            f = replace(self.frame, airpath=q.token + " " + valid)
            self.assertEqual(q.check(f), valid)
            with self.assertRaises(airpath.QueryError):
                q.check(replace(f, x=1))
            for reply in ("ERR blocked", "EDGE;2.1,nan,1", "EDGE;30,0,1", "EDGE;0,2.7,4",
                          response([XYZ(0, 10, 0), XYZ(4, 10, 0)])):
                with self.assertRaises(ValueError):
                    q.check(replace(f, airpath=q.token + " " + reply))

    def test_chest_restart_labels_verified_ground_vertices(self):
        points = [XYZ(0,21,0), XYZ(1,20,4), XYZ(1,10,4),
                  XYZ(4,13,4), XYZ(7,10,4), XYZ(10,10,4)]
        spot = Spot(100, 0, "银宝箱", "宝箱", 12, 10, 10, 4)
        track = safe_route.Flight(points, True)
        self.assertTrue(terrain_routes.ground_jump(*points[2:5]))
        self.assertFalse(terrain_routes.ground_jump(points[2], XYZ(4,12,4), points[4]))
        text = "100\nG 12\nL 0\nP 4 6 9\nM 12:1 O 4 6 9 旧顶点\nG 13\nL 0\nP 5 6 7"
        with (patch.object(route_preview,"FLIGHT", self.root/"flight"),
              patch.object(terrain_routes,"walk_in",return_value=1),
              patch.object(terrain_routes,"walk_out",return_value=None)):
            with route_preview.chest_detour(spot, track, 31):
                preview, cursor = route_preview.with_flight(text, "12:3")
                self.assertEqual(cursor, "12:3")
                self.assertIn("下骑点", preview)
                self.assertIn("地面入口", preview)
                self.assertIn("二段跳", preview)
                self.assertNotIn("旧顶点", preview)
                self.assertTrue(preview.endswith("G 13\nL 0\nP 5 6 7"))
                self.assertIn("银宝箱31",preview)
            self.assertEqual(route_preview.with_flight(text, "-"),(text,"-"))

    def test_active_chest_publishes_final_path_even_if_chart_reorders_or_drops_it(self):
        from following import Path as Guide
        for name in ("CONTROL","TARGET","GEOMETRY","FLIGHT"):
            self.enterContext(patch.object(route_preview,name,self.root/name))
        spot = Spot(100,0,"银宝箱","宝箱",15,5,12,4)
        original = safe_route.Flight([A,B,XYZ(5,12,4)],True)
        nav = route_preview.Navigation.for_chest(15,original,spot=spot,number=48,transfer=True)
        points = [XYZ(0,11,0),XYZ(1,11,0),XYZ(1,14,0),XYZ(1,11,0),XYZ(5,12,4)]
        path = Guide(points,strict=True,preserve=True,vertices=points[1:-1])
        publisher = route_preview.Publisher()
        nav.advance(path,path.marks[2])
        # Simulate a refreshed chart without the worker's current chest.
        publisher.update(SimpleNamespace(daily_legs=[]),True,chest=True)
        self.assertEqual(route_preview.chest_chart_leg(100),(points,True,False))
        self.assertIsNone(route_preview.chest_chart_leg(101))
        self.assertEqual([r for r in publisher.text.splitlines() if r.startswith("P ")],
                         ["P "+route_preview.xyz(p) for p in points])
        self.assertNotIn(route_preview.xyz(B),publisher.text)
        self.assertIn("银宝箱48",publisher.text)
        self.assertTrue(publisher.header.endswith(" 15:3"))
        rev = publisher.revision
        nav.advance(path,path.marks[3])
        publisher.update_schedule(("",{}),True)
        self.assertEqual(publisher.revision,rev)
        self.assertTrue(publisher.header.endswith(" 15:end"))
        nav.select("-")
        self.assertIsNone(route_preview.active_chest())
        self.assertFalse(route_preview.FLIGHT.exists())

    def test_wild_chest_guide_is_separate_from_checked_section_and_cursor(self):
        from following import Path as Guide
        for name in ("CONTROL","TARGET","GEOMETRY","FLIGHT"):
            self.enterContext(patch.object(route_preview,name,self.root/name))
        start = XYZ(-384.625,166.983,-60.744)
        join = XYZ(-446.383,158.983,-43.952)
        spot = Spot(100,0,"银宝箱","宝箱",10001169,-729.770,116.760,33.100)
        pin = XYZ(spot.x,spot.y,spot.z)
        track = safe_route.Flight([start,pin],True,pending_terrain=True)
        nav = route_preview.Navigation.for_chest(spot.line,track,spot=spot,number=9,transfer=True)
        route_preview.write_chest_path(spot,track,9)
        self.assertEqual(route_preview.chest_chart_leg(100),([start,pin],False,True))
        self.assertIn("参考线",route_preview.active_chest()[1])
        path = Guide([start,join],strict=True,preserve=True)
        path.partial = path.surveyed = True
        nav.advance(path,0.)
        self.assertEqual(route_preview.chest_chart_leg(100),([start,join],False,False,[join,pin]))
        self.assertEqual(route_preview.active_chest()[2],f"{spot.line}:via")
        self.assertEqual(path.points,[start,join])
        final = Guide([join,pin],strict=True,preserve=True)
        final.surveyed = True
        nav.advance(final,0.)
        self.assertEqual(route_preview.chest_chart_leg(100),([join,pin],True,False))
        self.assertEqual(route_preview.active_chest()[2],f"{spot.line}:end")

    def test_rejoin_from_feet_does_not_jump_to_parallel_return_or_upper_floor(self):
        from following import Path as Guide
        points = [XYZ(0,10,0),XYZ(0,15,0),XYZ(0,15,20),XYZ(1,15,20),XYZ(1,15,0)]
        path = Guide(points,strict=True,preserve=True,vertices=points[1:-1])
        f = travel.flight_feet(replace(self.frame,mount=6,mount_feet=(1,10,1)))
        self.assertEqual(path.nearest_flat(f),0)
        f = travel.flight_feet(replace(self.frame,mount=6,mount_feet=(1,15,2)))
        self.assertLess(path.nearest_flat(f),path.marks[1])
        self.assertAlmostEqual(path.nearest_flat(f,path.marks[1]),path.marks[1]+2)

    def test_mounted_rejoin_corrects_lateral_drift_before_heading_to_next_bend(self):
        from following import Path as Guide
        points = [XYZ(0,10,0),XYZ(0,10,8),XYZ(10,10,8)]
        path = Guide(points,strict=True,preserve=True,vertices=points[1:-1])
        mover = chests.ChestTravel(Mock(spot=points[-1]),Mock())
        mover.auto_terrain = True
        mover.keys = Mock()
        mover.replay_speed = Mock()
        f = replace(self.frame, mount=6, in_battle=False, x=2.8, z=1, mount_feet=(2.8,10,1),forward=(0,0,1))
        near = replace(f,x=.3,mount_feet=(.3,10,1))
        mover.next = Mock(side_effect=[f,f,near])
        self.assertEqual(mover.rejoin(path,f),(1,near))
        self.assertEqual(mover.replay_speed.call_args.args[1],{ord("A")})

    def test_rejoin_after_balcony_pickup_tracks_the_exit_instead_of_turning_back(self):
        points = [XYZ(547.36, 223.625, -341.42), XYZ(545, 223.625, -341.25),
                  XYZ(535.2126, 223.74, -347.3023)]
        path = travel.Path(points, strict=True, preserve=True, vertices=points[1:-1])
        path.hover_stops = (points[0],)
        mover = chests.ChestTravel(Mock(spot=points[-1]), Mock())
        mover.auto_terrain = True
        mover.keys = Mock()
        mover.replay_speed = Mock()
        first = replace(self.frame, mount=6, in_battle=False, forward=(1, 0, 0),
                        x=547.996, z=-340.295, mount_feet=(547.996, 223.439, -340.295))
        moved = replace(first, x=546.943, z=-341.227, mount_feet=(546.943, 222.353, -341.227))
        # Only the new projection is within the 30 cm hover join radius.
        mover.next = Mock(side_effect=[first, first, moved])
        station, result = mover.rejoin(path, first)
        self.assertIs(result, moved)
        self.assertGreater(station, .4)
        self.assertLess(station, path.marks[1])
        self.assertLess(path.at(station).flat(moved), .3)
        self.assertGreater(points[0].flat(moved), .3)
        mover.replay_speed.assert_called_once()

    def test_close_mounted_rejoin_coasts_instead_of_circling_the_pin(self):
        points = [XYZ(0,10,0),XYZ(0,16,0),XYZ(0,16,30)]
        path = travel.Path(points,strict=True,preserve=True,vertices=points[1:-1])
        mover = chests.ChestTravel(Mock(spot=points[-1]),Mock())
        mover.auto_terrain = True
        mover.point_pan = Mock(side_effect=AssertionError("short join must keep the camera steady"))
        frame = replace(self.frame,mount=6,in_battle=False,x=1.8,z=0,mount_feet=(1.8,10,0),
                        motion_ms=1000,mount_speed=0.,forward=(0,0,1))
        samples = iter([(1.8,0.),(1.8,0.),(1.25,5.5),(.65,3.5)])
        presses = []
        def keys(desired=()):
            mover.held = set(desired)
        def sample(f):
            presses.append(mover.held.copy())
            x,speed = next(samples)
            return replace(f,x=x,mount_feet=(x,10,0),seq=f.seq+1,motion_ms=f.motion_ms+100,
                           mount_speed=speed)
        mover.next,mover.keys = sample,keys
        _,result = mover.rejoin(path,frame)
        self.assertAlmostEqual(result.x,.65)
        self.assertEqual(presses[-2:],[{ord('A')},set()])
        self.assertFalse(mover.held)

    def test_stale_flight_does_not_replace_a_different_route_cursor(self):
        text = "100\nG 3\nL 0\nP 1 1 1\nP 2 2 2\nM 3:end R 2 2 2 宝箱3"
        with patch.object(route_preview, "FLIGHT", self.root / "flight"):
            with route_preview.flight(station(A, 2), [A, B]):
                self.assertEqual(route_preview.with_flight(text, "3:end"), (text, "3:end"))
            with route_preview.flight(station(A, 3), [A, B]):
                updated, target = route_preview.with_flight(text, "-")
                self.assertEqual(target, "3:end")
                self.assertIn(route_preview.xyz(A), updated)
                self.assertNotIn("P 1 1 1", updated)
                self.assertIn("宝箱3", updated)

    def test_mounted_chest_rejoin_recreates_missing_input_before_timeout(self):
        points = [XYZ(0,10,0),XYZ(0,10,8),XYZ(10,10,8)]
        path = travel.Path(points,strict=True,preserve=True,vertices=points[1:-1])
        mover = chests.ChestTravel(Mock(spot=points[-1]),Mock())
        mover.auto_terrain = True
        mover.point_pan = Mock(return_value=0.)
        frame = replace(self.frame,mount=6,mount_feet=(2.8,10,1),in_battle=False,
                        walk_enabled=True,forward=(0,0,1),x=2.8,z=1)
        channel = Mock(pid=1,held=set())
        now = 0.
        def keys(desired=()):
            mover.held = channel.held = set(desired)
        def sample(f):
            nonlocal now
            now += .1
            self.assertLess(now,4)
            x = .3 if channel.send.called and ord("A") in mover.held else 2.8
            return replace(f,x=x,mount_feet=(x,10,1),seq=f.seq+1)
        mover.next,mover.keys = sample,keys
        with (patch("travel.background.enabled",True),patch("travel.background.channel",channel),
              patch("travel.time.monotonic",side_effect=lambda:now)):
            station,result = mover.rejoin(path,frame)
        self.assertAlmostEqual(station,1)
        self.assertAlmostEqual(result.x,.3)
        channel.send.assert_called_once_with("probe")
        self.assertFalse(mover.held)

    def test_survey_closes_in_home_and_does_not_request_an_atlas(self):
        survey = TerrainSurvey()
        survey.query = Mock()
        query = survey.query
        with patch.object(terrain_routes, "catalog") as catalog:
            survey.tick(None, replace(self.frame, world=6811, in_battle=False))
        query.close.assert_called_once()
        catalog.assert_not_called()

    def test_ground_query_for_generation_rejects_drift(self):
        f = replace(self.frame, mount=0, in_battle=False, grounded=True)
        drift = replace(f, x=4, z=1.2)
        goal = XYZ(20, 10, 0)
        with airpath.LiveQuery(f, goal, walk=True) as q, self.assertRaises(airpath.QueryError):
            q.check(replace(drift, airpath=q.token+" WALK"))

    def test_direct_approach_works_with_stale_query_errors(self):
        goal = Spot(100, 500001, "下层", "固定", 10, 20, 10, 0)
        mover = travel.Travel(Mock(spot=goal), Mock(), transit=True)
        mover.approach = Mock(return_value=self.frame)
        for message in ("", "UNAVAILABLE", "ERR floor", "ERR no_exit", "ERR timeout"):
            f = replace(self.frame, airpath=message)
            with patch("airpath.LiveQuery", side_effect=AssertionError("unexpected query")):
                self.assertIs(mover.follow_leg(f, goal, None), self.frame)
            mover.approach.assert_called_with(f, goal, keep_mount=True)
        self.assertFalse(airpath.REQUEST.exists())

    def test_short_detour_and_takeoff_have_distinct_endpoint_contracts(self):
        f = replace(self.frame, mount=0, grounded=True)
        goal = XYZ(14, 10, 0)
        with airpath.LiveQuery(f, goal, walk=True, detour=True) as q:
            self.assertIn(" HIKE ", airpath.REQUEST.read_text("utf8"))
            result = q.check(replace(f, airpath=q.token+" EXIT;7,10,5;14,10,0"))
            self.assertEqual(result, (XYZ(7,10,5), goal))
            for data in ("BOARD", "EXIT;14,14,0", "EXIT;13,10,1",
                         "EXIT;50,10,0;14,10,0", "EXIT;nan,10,0;14,10,0"):
                with self.subTest(data=data), self.assertRaises(ValueError):
                    q.check(replace(f, airpath=q.token+" "+data))
            with self.assertRaises(airpath.QueryError):
                q.check(replace(f, x=1.0, airpath=q.token+" EXIT;14,10,0"))
        with airpath.LiveQuery(f, goal, depart=True) as q:
            self.assertEqual(q.check(replace(f, airpath=q.token+" BOARD")), ())
            self.assertEqual(q.check(replace(f, airpath=q.token+" EXIT;6,10,0")), (XYZ(6,10,0),))
            with self.assertRaises(ValueError):
                q.check(replace(f, airpath=q.token+" EXIT;36,10,0"))

    def test_vertical_park_requires_live_mount_first_floor_and_bounded_walk(self):
        here = XYZ(0, 10, 0)
        rider = replace(self.frame, mount=6, mount_entity=15, in_battle=False)
        on_foot = replace(rider, mount=0, mount_entity=0, grounded=True, y=4)
        with self.assertRaises(ValueError):
            airpath.LiveQuery(on_foot, here, park=True)
        with self.assertRaises(ValueError):
            airpath.LiveQuery(rider, XYZ(0,10,1), park=True)
        with airpath.LiveQuery(rider, here, park=True) as q:
            self.assertIn(" PARK ", airpath.REQUEST.read_text("utf8"))
            reply = q.token+" PARK 4"
            self.assertEqual(q.check(replace(rider, airpath=reply)), XYZ(0,4,0))
            for data in ("PARK nan", "PARK 10", "PARK -3", "OPEN", "PARK 11"):
                with self.subTest(data=data), self.assertRaises(ValueError):
                    q.check(replace(rider, airpath=q.token+" "+data))
            with self.assertRaises(airpath.QueryError):
                q.check(replace(rider, x=0.5, airpath=reply))
        goal = XYZ(80,4,0)
        with airpath.LiveQuery(on_foot, goal, walk=True, detour=True, escape=True) as q:
            self.assertIn(" ESCAPE ", airpath.REQUEST.read_text("utf8"))
            self.assertEqual(q.check(replace(on_foot, airpath=q.token+" EXIT;40,4,15;80,4,0"))[-1], goal)
            with self.assertRaises(ValueError):
                q.check(replace(on_foot, airpath=q.token+" EXIT;40,4,60;80,4,0"))

    def test_transfer_boards_immediately_without_waiting_for_a_floor_signal(self):
        goal = Spot(100, 500001, "测试", "固定", 10, 95, 10, 0)
        pad = XYZ(0,10,0)
        leg = safe_route.Flight([pad,XYZ(0,15,0),XYZ(95,15,0),XYZ(95,10,0)], True)
        for reply in ("READY", "UNAVAILABLE", "", "ERR floor", "ERR no_exit", "ERR timeout"):
            f = replace(self.frame, mount=0, grounded=None, forward=(1,0,0), in_battle=False, airpath=reply)
            rider = replace(f, mount=6, y=10.4)
            driver = Mock(spot=goal)
            driver.wait.return_value = f
            mover = travel.Travel(driver, Mock(), transit=True)
            mover.strict = False
            mover.auto_terrain = mover.departure = True
            mover.report, mover.replay = Mock(), Mock(return_value=rider)
            mover.restore_ride = Mock(return_value=rider)
            mover.next = Mock(side_effect=AssertionError("waited for collision reply"))
            with patch("travel.water.active", return_value=None), patch("airpath.LiveQuery") as query:
                mover.navigate(leg)
            mover.restore_ride.assert_called_once_with(f, initial=True)
            mover.replay.assert_called_once_with(leg, rider)
            driver.wait.assert_called_once()
            query.assert_not_called()
            self.assertFalse(airpath.REQUEST.exists())
            self.assertFalse(mover.strict)

    def test_short_bent_walk_keeps_vertices_and_does_not_summon(self):
        f = replace(self.frame, mount=0, grounded=True, in_battle=False, forward=(0,0,1))
        goal = Spot(100, 500001, "步行", "固定", 10, 4, 10, 4)
        mover = travel.Travel(Mock(spot=goal), Mock(), transit=True)
        mover.auto_terrain = True
        mover.keys = Mock()
        mover.next = Mock(side_effect=[replace(f,z=4,forward=(1,0,0)),replace(f,x=4,z=4)])
        mover.restore_ride = Mock(side_effect=AssertionError("unexpected mount"))
        mover.follow_view = lambda frame, *_:frame
        leg = safe_route.Flight([XYZ(0,10,0),XYZ(0,10,4),XYZ(4,10,4)], False)
        with patch("airpath.LiveQuery", side_effect=AssertionError("unexpected query")):
            end = mover.follow_leg(f, goal, leg)
        self.assertEqual((end.x, end.z), (4,4))
        mover.keys.assert_called_with()

    def test_saved_route_never_stops_at_a_streaming_boundary(self):
        goal = Spot(100, 500001, "测试", "固定", 10, 130, 10, 0)
        points = [XYZ(0,10,0), XYZ(72,10,0), XYZ(130,14,0), XYZ(130,10,0)]
        leg = safe_route.Flight(points, False)
        mover = travel.Travel(Mock(spot=goal), Mock(), transit=True)
        mover.auto_terrain = True
        mover.strict = False
        start = replace(self.frame, mount=6, in_battle=False)
        end = replace(start, x=130, y=14)
        mover.replay = Mock(return_value=end)
        with patch("airpath.LiveQuery", side_effect=AssertionError("unexpected query")):
            self.assertIs(mover.follow_leg(start, goal, leg), end)
        mover.replay.assert_called_once_with(leg, start)
        self.assertFalse(mover.strict)
        self.assertFalse(mover.following_vertices)

    def test_background_camera_timeout_steers_without_transfer_on_sharp_turn(self):
        f = replace(self.frame, mount=6, locked=0, in_battle=False, forward=(0,0,1))
        mover = travel.Travel(Mock(), Mock(), transit=True)
        mover.keys = Mock()
        frames = iter(replace(f, seq=i) for i in range(1,48))
        mover.next = lambda _:next(frames)
        goal = XYZ(0,10,-20)
        with patch("background.enabled", True), patch("background.channel.send"):
            frame = mover.follow_view(f, goal, None)
            attempts = mover.d.turn.call_count
            self.assertGreater(attempts, 0)
            self.assertIs(mover.follow_view(frame, goal, None), frame)
            self.assertEqual(mover.d.turn.call_count, attempts)
        self.assertEqual(travel.toward(frame,goal), {ord("S")})

    def test_rider_error_is_bounded_on_each_axis_not_by_the_old_radius(self):
        a, b = XYZ(0, 0, 0), XYZ(10, 0, 0)
        self.assertTrue(airpath.within_track(a, b, XYZ(7, 1.4, 2.1)))
        self.assertFalse(airpath.within_track(a, b, XYZ(7, 1.5, 0)))
        self.assertFalse(airpath.within_track(a, b, XYZ(7, 0, 2.2)))
        self.assertTrue(airpath.within_track(a, XYZ(10, 10, 0), XYZ(2, 5.4, 0)))
        self.assertFalse(airpath.within_track(a, XYZ(0, 10, 0), XYZ(0, 11.5, 0)))

    def test_changing_mount_invalidates_a_clear_result(self):
        f = replace(self.frame, mount=6, mount_entity=15)
        goal = XYZ(12, 10, 0)
        with airpath.LiveQuery(f, goal, trace=[goal]) as q:
            with self.assertRaises(airpath.QueryError):
                q.check(replace(f, airpath=q.token+" KEEP", mount_entity=16))
            with self.assertRaises(airpath.QueryError):
                q.check(replace(f, airpath=q.token+" KEEP", current=f.current+1))
        with airpath.LiveQuery(f, goal, origin=XYZ(0,10,0), segment=(XYZ(0,10,0),goal)) as q:
            with self.assertRaises(airpath.QueryError):
                q.check(replace(f, airpath=q.token+" KEEP", current=f.current+1))

    def test_generated_diagonal_with_one_turn_survives_reload(self):
        a, b, c = XYZ(0,10,0), XYZ(20,14,6), XYZ(45,10,0)
        terrain_routes.remember(100,a,c,[b],contacts=(a,c))
        terrain_routes.additions.cache_clear()
        terrain_routes._read.cache_clear()
        self.assertEqual(terrain_routes.corridor(100,a,c), (a,b,c))
        self.assertTrue(terrain_routes.verified(100,a,c))

    def test_chest_continues_through_straight_vertex_and_descends_on_feet(self):
        points = [XYZ(0,14,0), XYZ(0,14,5), XYZ(0,14,16), XYZ(0,10,16)]
        mover = chests.ChestTravel(Mock(spot=points[-1]), Mock())
        mover.auto_terrain = True
        frames = [replace(self.frame, mount=6, in_battle=False, forward=(0,0,1),
                          y=y+2.5, z=z, mount_feet=(0,y,z), seq=i, motion_ms=200*i)
                  for i,(z,y) in enumerate([(0,14),(2,14),(4,14),(6,14),(8,14),(10,14),
                                           (12,14),(14,14),(15.5,14),(16,14),(16,14),(16,14),
                                           (16,12),(16,10),(16,10),(16,10)])]
        inputs = []
        mover.replay_speed = lambda f,keys,*args: inputs.append((f.seq,set(keys)))
        mover.keys = Mock()
        mover.next = Mock(side_effect=frames[1:])
        result = mover.follow_leg(frames[0],points[-1],safe_route.Flight(points,False))
        self.assertEqual(result.mount_feet,(0,10,16))
        self.assertTrue(all(keys == {ord("W")} for seq,keys in inputs if seq <= 3))
        self.assertIn({17},[keys for seq,keys in inputs if seq>=8])
        self.assertFalse(any(keys & travel.MOVE_DIRECTIONS for seq,keys in inputs if seq >= 8))
        mover.keys.assert_called_with()

    def test_chest_replay_starts_on_later_line_with_live_foot_progress(self):
        points = [XYZ(0,10,0),XYZ(0,10,10),XYZ(20,10,10),XYZ(20,10,60)]
        mover = chests.ChestTravel(Mock(spot=points[-1]),Mock())
        mover.auto_terrain = True
        mover.navigation = Mock()
        mover.approach = Mock(side_effect=AssertionError("returned to start"))
        mover.align_route = Mock(side_effect=AssertionError("aimed back at start"))
        mover.keys = Mock()
        mover.replay_speed = Mock()
        mover.next = Mock(side_effect=TimeoutError)
        f = replace(self.frame,mount=6,in_battle=False,locked=0,mount_feet=(20,10,40),
                    x=20,y=12.5,z=40,forward=(0,0,1))
        with self.assertRaises(TimeoutError):
            mover.follow_leg(f,points[-1],safe_route.Flight(points,False))
        self.assertAlmostEqual(mover.navigation.advance.call_args.args[1],60)
        self.assertEqual(mover.replay_speed.call_args.args[1],{87})

    def test_mixed_flight_adjusts_both_axes_on_climb_and_dive(self):
        for sign in (1,-1):
            points = [XYZ(0,40,0),XYZ(10,40+20*sign,10)]
            mover = travel.Travel(Mock(spot=points[-1]),Mock(),transit=True)
            mover.auto_terrain = True
            mover.next = Mock(side_effect=TimeoutError)
            mover.replay_speed = Mock()
            mover.keys = Mock()
            f = replace(self.frame,mount=6,x=0,y=40,z=0,locked=0,in_battle=False,
                        forward=(0,0,1),mount_feet=(0,37.5,0))
            with self.assertRaises(TimeoutError):
                mover.follow_leg(f,points[-1],safe_route.Flight(points,False))
            dx,dy = mover.d.turn.call_args.args
            self.assertGreater(dx,0)
            self.assertLess(sign*dy,-350)
            self.assertIn(87,mover.replay_speed.call_args.args[1])

    def test_live_start_does_not_connect_back_to_an_old_bend(self):
        points = [XYZ(0,10,0),XYZ(0,10,10),XYZ(20,10,10),XYZ(20,10,60)]
        mover = chests.ChestTravel(Mock(spot=points[-1]),Mock(),transit=True)
        mover.auto_terrain = mover.live_start = True
        f = replace(self.frame,mount=6,in_battle=False,locked=0,mount_feet=(20,10,30),
                    x=20,y=12.5,z=30,forward=(0,0,1))
        mover.follow_chest_path = Mock(return_value=f)
        route = safe_route.Flight(points,False)
        mover.follow_leg(f,points[-1],route)
        path = mover.follow_chest_path.call_args.args[0]
        self.assertEqual(path.points,[XYZ(20,10,30),points[-1]])
        self.assertEqual(len(route.points),4)

    def test_camera_can_carry_both_grades_but_flat_motion_needs_help(self):
        start = XYZ(0,14,0)
        for sign, control in ((1,32),(-1,17)):
            target = XYZ(0,14+sign*8,16)
            frame = replace(self.frame, mount=6, y=14, mount_floor=False, forward=(0,.5*sign,1))
            motion = travel.FlightMotion()
            keys = {87}
            motion.slope(frame,keys,start,target,0,.5,0)
            self.assertEqual(keys,{87})
            motion.vertical = sign*4
            motion.slope(replace(frame,z=8,y=14+4*sign),keys,start,target,8,.5,1)
            self.assertEqual(keys,{87})
            motion.vertical = 0
            motion.slope(replace(frame,z=10,y=14+4*sign),keys,start,target,8,.5,1.25)
            self.assertEqual(keys,{87,control})

    def test_camera_follows_steep_edges_in_motion_and_levels_on_exit(self):
        points = [XYZ(0,10,0),XYZ(0,27,10),XYZ(0,10,20),XYZ(0,10,26)]
        view = travel.FlightView()
        def frame(index, pitch):
            p = points[index]
            r = math.radians(pitch)
            return replace(self.frame,x=p.x,y=p.y,z=p.z,locked=0,mount=6,seq=index*200+pitch,
                           forward=(0,math.sin(r),math.cos(r)))
        dx,dy = view.aim(frame(0,0),points,1,0,at_rest=False)
        self.assertEqual(dx,0)
        self.assertAlmostEqual(-dy*.112,59.53,delta=.1)
        # Wait for late camera samples instead of stacking turns.
        self.assertEqual(view.aim(frame(0,10),points,1,.10,at_rest=False),(0,0))
        self.assertIsNone(view.aim(frame(0,60),points,1,.24,at_rest=False))
        self.assertGreater(view.aim(frame(1,60),points,2,1,at_rest=False)[1],800)
        self.assertGreater(view.aim(frame(1,-42),points,2,1.3,at_rest=False)[1],100)
        self.assertIsNone(view.aim(frame(1,-60),points,2,1.6,at_rest=False))
        self.assertAlmostEqual(view.aim(frame(2,-60),points,3,2,at_rest=False)[1]*.112,-60,delta=.1)

    def test_pitch_uses_remaining_slope_with_travel_limits(self):
        for rise,expected in ((6,32),(50,62),(-50,-62)):
            points = [XYZ(0,50,0),XYZ(0,50+rise,20)]
            frame = replace(self.frame,y=50,z=10,forward=(0,0,1),locked=0,mount=6)
            dx,dy = travel.FlightView().aim(frame,points,1,0,at_rest=False)
            self.assertEqual(dx,0)
            self.assertAlmostEqual(-dy*.112,expected,delta=.1)

    def test_steep_natural_flight_does_not_pulse_opposite_key(self):
        for sign in (1,-1):
            a,b = XYZ(0,30,0),XYZ(0,30+17*sign,10)
            frame = replace(self.frame,mount=6,mount_floor=False,y=30,forward=(0,.86*sign,.51))
            motion = travel.FlightMotion()
            keys = {87}
            motion.slope(frame,keys,a,b,0,.5,0)
            motion.vertical = 8.5*sign
            motion.slope(replace(frame,z=5,y=30+7.7*sign),keys,a,b,5,.5,1)
            self.assertEqual(keys,{87})
            motion.vertical = 0
            motion.slope(replace(frame,z=6,y=30+7.7*sign),keys,a,b,5,.5,1.3)
            self.assertEqual(keys,{87,32 if sign==1 else 17})

    def test_mount_turning_in_place_limits_vertical_lead_without_dropping_w(self):
        for sign,trim in ((1,17),(-1,32)):
            a,b = XYZ(0,30,0),XYZ(0,30+17*sign,10)
            frame = replace(self.frame,mount=6,mount_floor=False,y=30,forward=(0,.86*sign,.51))
            motion = travel.FlightMotion()
            keys = {87}
            motion.slope(frame,keys,a,b,0,.5,0)
            motion.vertical = 5.6*sign
            motion.slope(replace(frame,y=30+.82*sign,z=.04),keys,a,b,.3,.5,.28)
            self.assertEqual(keys,{87,trim})

    def test_final_ground_marker_stall_can_handoff_but_never_confirms_pickup(self):
        a,b = XYZ(0,15,0),XYZ(0,10,0)
        path = travel.Path([a,b],preserve=True,strict=True)
        mover = chests.ChestTravel(Mock(spot=b),Mock())
        mover.auto_terrain = True
        f = replace(self.frame, mount=6,mount_feet=(1.35,10.85,0),mount_floor=False,
                    in_battle=False,forward=(0,0,1),top_page="pageMainCity",
                    capture_active=False,break_ready=False,locked=0,motion_ms=0)
        box = chests.Chest(f.world,10001451,"ChestSilver",0,10,0)
        mover.pickup = chests.PickupInput(box,49)
        now = 0.
        def sample(raw):
            nonlocal now
            now += .125
            self.assertLess(now,5)
            return replace(raw,seq=raw.seq+1,motion_ms=int(now*1000))
        mover.keys = lambda desired=(): setattr(mover,"held",set(desired))
        mover.next = sample
        mover.pan_route = Mock(return_value=0.)
        with (patch("travel.background.enabled",False), patch("travel.time.monotonic",side_effect=lambda:now)):
            end = mover.follow_chest_path(path,f,0)
        self.assertEqual(end.mount_feet,f.mount_feet)
        self.assertEqual(mover.pickup.presses,0)
        mover.d.key.assert_not_called()
        self.assertFalse(mover.held)
        self.assertFalse(mover.at_pickup(replace(travel.flight_feet(f),in_battle=True)))
        self.assertFalse(mover.at_pickup(replace(travel.flight_feet(f),y=22)))
        mover.pickup.stop = b
        self.assertFalse(mover.at_pickup(travel.flight_feet(f)))

    def test_dead_descent_releases_then_retries_only_once(self):
        a,b = XYZ(0,25,0),XYZ(0,10,0)
        mover = chests.ChestTravel(Mock(spot=b),Mock())
        mover.auto_terrain = True
        f = replace(self.frame,mount=6,mount_feet=(0,25,0),mount_floor=False,
                    in_battle=False,forward=(0,0,1))
        now = 0
        presses = []
        def keys(desired=()):
            if set(desired) != mover.held:
                presses.append(set(desired))
            mover.held = set(desired)
        def sample(raw):
            nonlocal now
            now += .25
            return replace(raw,motion_ms=int(now*1000))
        mover.keys, mover.next = keys, sample
        with (patch("travel.time.monotonic",side_effect=lambda: now),
              self.assertRaisesRegex(chests.ChestFlightStalled,"下降受阻")):
            mover.follow_leg(f,b,safe_route.Flight([a,b],False))
        self.assertEqual(presses,[{17},set(),{17},set()])
        self.assertLessEqual(now,3.)

    def test_only_a_still_mount_with_fresh_identical_input_retries_early(self):
        base = replace(self.frame,mount=6,in_battle=False,walk_enabled=True,
                       mount_floor=False,mount_speed=0.,motion_ms=0)
        for mode in ("still","turn","moving","pushing","stale","swimming","battle"):
            with self.subTest(mode=mode):
                motion = travel.FlightMotion()
                responses = []
                for i in range(9):
                    f = replace(base,x=i*.02 if mode=="moving" else 0.,
                                seq=base.seq+i,motion_ms=0 if mode=="stale" else i*100,
                                mount_speed=9. if mode=="pushing" else 0.,
                                swimming=mode=="swimming",in_battle=mode=="battle")
                    motion.observe(f,i/10)
                    keys = {ord("A" if mode=="turn" and i>=4 else "W")}
                    responses.append(motion.lost_movement(f,keys))
                self.assertFalse(any(responses[:6]))
                self.assertEqual(responses[-1],mode=="still")

    def test_chest_launch_recreates_lost_background_input_and_reaches_gate(self):
        a, b = XYZ(0,10,0), XYZ(0,16.5,0)
        mover = chests.ChestTravel(Mock(spot=b, interrupted=0), Mock())
        mover.auto_terrain = mover.departure = True
        frame = replace(self.frame, mount=6, mount_feet=(0,10,0), in_battle=False,
                        mount_floor=False, forward=(0,0,1), motion_ms=0)
        channel = Mock(pid=1, held=set())
        inputs, now = [], 0
        recoveries = []
        channel.send.side_effect = lambda _: recoveries.append(now)
        def keys(desired=()):
            if set(desired) != mover.held:
                inputs.append(set(desired))
            mover.held = channel.held = set(desired)
        def sample(f):
            nonlocal now
            now += .125
            y = f.mount_feet[1]
            if channel.send.called and 32 in mover.held:
                y = min(b.y,y+.5)
            self.assertLess(now, 8)
            return replace(f, seq=f.seq+1, motion_ms=int(now*1000), mount_feet=(0,y,0))
        mover.next, mover.keys = sample, keys
        with (patch("travel.background.enabled",True), patch("travel.background.channel",channel),
              patch("travel.time.monotonic",side_effect=lambda:now)):
            result = mover.follow_leg(frame,b,safe_route.Flight([a,b],True))
        channel.send.assert_called_once_with("probe")
        self.assertLess(recoveries[0],1.25)
        self.assertEqual(inputs[:3], [{32},set(),{32}])
        self.assertFalse(mover.held)
        self.assertLessEqual(abs(result.mount_feet[1]-b.y),.5)

    def test_chest_walk_represses_lost_direction_after_landing_at_10(self):
        path = travel.Path([XYZ(-145.27,238.823,z) for z in (598.74,594.74,590.74)]
                           + [XYZ(x,238.823,590.74) for x in (-142.27,-139.27)], preserve=True)
        mover = chests.ChestTravel(Mock(spot=path.end), Mock())
        frame = replace(self.frame, world=101, mount=0, grounded=True, in_battle=False,
                        walk_enabled=True, forward=(0,0,-1), x=-145.337,y=238.869,z=598.913)
        channel = Mock(pid=1, held=set(), last_turn=-1.)
        mover.point_pan = Mock(return_value=0.)
        now, inputs = 0., []
        def keys(desired=()):
            mover.held = channel.held = set(desired)
        def sample(f):
            nonlocal now
            now += .125
            self.assertLess(now, 6)
            inputs.append(mover.held)
            x, z = f.x, f.z
            if channel.send.called and set() in inputs:
                if ord("W") in mover.held:
                    z = max(590.74, z-.55)
                if ord("A") in mover.held:
                    self.assertLess(z,592)
                    x += .55
            return replace(f, seq=f.seq+1, x=x,z=z)
        mover.next, mover.keys = sample, keys
        with (patch("travel.background.enabled", True), patch("travel.background.channel",channel),
              patch("travel.time.monotonic",side_effect=lambda:now)):
            result = mover.walk_corridor(frame, path, 0, len(path.points)-1)
        channel.send.assert_called_once_with("probe")
        self.assertEqual(inputs[inputs.index(set())+1], {ord("W")})
        self.assertLessEqual(path.end.flat(result), 1.1)
        self.assertFalse(mover.held)

    def test_chest_walk_retries_stay_bounded_and_skip_unsafe_states(self):
        path = travel.Path([XYZ(0,10,0), XYZ(0,10,5)], preserve=True)
        for change, retries in (({},2), (dict(grounded=False),0), (dict(swimming=True),0),
                                (dict(in_battle=True),0)):
            with self.subTest(change=change):
                frame = replace(self.frame, mount=0, grounded=True, in_battle=False,
                                walk_enabled=True, forward=(0,0,1))
                mover = chests.ChestTravel(Mock(spot=path.end), Mock())
                mover.point_pan = Mock(return_value=0.)
                mover.keys = lambda desired=(): setattr(mover, "held", set(desired))
                channel = Mock(pid=1, held=set())
                now = 0.
                def sample(f):
                    nonlocal now
                    now += .125
                    self.assertLessEqual(now, 3.625)
                    return replace(f, seq=f.seq+1)
                mover.next = sample
                with (patch("travel.background.enabled",True), patch("travel.background.channel",channel),
                      patch("travel.time.monotonic",side_effect=lambda:now),
                      self.assertRaises(chests.ChestFlightStalled) as failed):
                    mover.walk_corridor(replace(frame,**change), path, 0, 1)
                self.assertEqual(failed.exception.edge, tuple(path.points))
                self.assertEqual(channel.send.call_count, retries)
                self.assertFalse(mover.held)
                self.assertFalse(mover.walking_corridor)

    def test_grounded_chest_stall_walks_level_bends_and_boards_before_climb(self):
        points = [XYZ(0,10,0),XYZ(0,10,4),XYZ(4,10,4),XYZ(4,17,4)]
        mover = chests.ChestTravel(Mock(spot=points[-1], interrupted=0), Mock())
        mover.auto_terrain = True
        frame = replace(self.frame,mount=6,mount_feet=(0,10,0),mount_floor=True,
                        in_battle=False,forward=(0,0,1),motion_ms=0)
        foot = replace(frame,mount=0,mount_feet=None,grounded=True)
        exit_foot = replace(foot,x=4,z=4)
        mover.dismount = Mock(return_value=foot)
        mover.restore_ride = Mock(return_value=replace(frame,x=4,y=17,z=4,mount_feet=(4,17,4)))
        mover.keys = lambda desired=(): setattr(mover, "held", set(desired))
        now = 0
        def sample(f):
            nonlocal now
            now += .125
            self.assertLess(now,6)
            if not f.mounted:
                self.assertTrue(mover.walking_corridor)
                return replace(foot,z=4) if f.z == 0 else exit_foot
            return replace(f,seq=f.seq+1,motion_ms=int(now*1000))
        mover.next = sample
        with (patch("travel.background.enabled",False),patch("travel.time.monotonic",side_effect=lambda:now)):
            result = mover.follow_leg(frame,points[-1],safe_route.Flight(points,False))
        self.assertTrue(result.mounted)
        mover.dismount.assert_called_once()
        valid = mover.dismount.call_args.kwargs["only_if"]
        self.assertTrue(valid(frame))
        self.assertFalse(valid(replace(frame,mount_floor=False)))
        self.assertFalse(valid(replace(frame,swimming=True)))
        mover.restore_ride.assert_called_once_with(exit_foot,initial=True)
        self.assertFalse(mover.held)
        path = travel.Path(points,preserve=True)
        for flag in (False,None):
            self.assertIsNone(mover.grounded_chest_exit(replace(frame,mount_floor=flag),path,1))
        path.hover_stops = (points[1],)
        self.assertIsNone(mover.grounded_chest_exit(frame,path,1))

    def test_ground_fallback_stops_at_a_drop_and_releases_keys(self):
        path = travel.Path([XYZ(0,10,0), XYZ(0,10,7)], preserve=True)
        mover = chests.ChestTravel(Mock(spot=path.end), Mock())
        f = replace(self.frame,mount=0,grounded=True,forward=(0,0,1))
        mover.keys = lambda desired=(): setattr(mover, "held", set(desired))
        mover.next = Mock(return_value=replace(f, z=2, grounded=False))
        with self.assertRaises(chests.ChestFlightStalled) as failed:
            mover.walk_corridor(f, path, 0, 1, require_floor=True)
        self.assertEqual(failed.exception.edge, tuple(path.points))
        self.assertFalse(mover.held)
        self.assertFalse(mover.walking_corridor)

    def test_sideways_flight_does_not_assume_forward_camera_lift(self):
        motion = travel.FlightMotion()
        frame = replace(self.frame, mount=6, y=10, forward=(0,.6,.8))
        keys = {68}
        motion.slope(frame,keys,XYZ(0,10,0),XYZ(12,19,0),0,.5,0)
        self.assertEqual(keys,{68,32})

    def test_before_launch_camera_aims_once_for_the_outgoing_slope(self):
        for sign in (1,-1):
            points = [XYZ(0,10,0),XYZ(0,15,0),XYZ(0,15+10*sign,30)]
            mover = chests.ChestTravel(Mock(spot=points[-1]), Mock())
            mover.auto_terrain = True
            frame = replace(self.frame, mount=6, in_battle=False, mount_feet=(0,10,0),
                            forward=(0,0,1), locked=0)
            mover.keys = Mock()
            mover.next = Mock(side_effect=[replace(frame,seq=2),TimeoutError])
            mover.replay_speed = Mock()
            with self.assertRaises(TimeoutError):
                mover.follow_leg(frame,points[-1],safe_route.Flight(points,False))
            mover.d.turn.assert_called_once()
            dx,dy = mover.d.turn.call_args.args
            self.assertEqual(dx,0)
            self.assertLess(sign*dy,0)
            self.assertEqual(mover.replay_speed.call_args.args[1],{32})

    def test_boost_spike_does_not_reverse_a_correction_in_the_next_sample(self):
        motion = travel.FlightMotion()
        start, end = XYZ(0,10,0),XYZ(0,14,20)
        frame = replace(self.frame,mount=6,forward=(0,0,1),mount_floor=False)
        keys = {87}
        motion.slope(frame,keys,start,end,10,.5,0)
        self.assertIn(32,keys)
        motion.vertical = 6
        keys = {87}
        motion.slope(replace(frame,z=1,y=10.6),keys,start,end,10,.5,.10)
        self.assertEqual(keys,{87})
        motion.slope(replace(frame,z=4,y=12.4),keys,start,end,10,.5,.40)
        self.assertIn(17,keys)

    def test_run_on_uses_mount_speed_when_position_samples_are_noisy(self):
        motion = travel.FlightMotion()
        frame = replace(self.frame,mount=6,forward=(0,0,1))
        for i,z in enumerate((0,.8,2.1)):
            motion.observe(replace(frame,z=z,motion_ms=100*i,mount_speed=10.1),i/10,released=True)
        self.assertGreaterEqual(motion.run_on,.18)
        motion.observe(replace(frame,z=3,motion_ms=300,mount_speed=7),.3,released=True)
        self.assertEqual(motion.run_on,0)

    def test_cancel_auto_flight_does_not_count_a_moving_sample_as_a_stop(self):
        a,b = XYZ(0,10,0),XYZ(0,10,10)
        mover = chests.ChestTravel(Mock(spot=b),Mock())
        mover.auto_terrain = True
        positions = [*range(10),10,10,10]
        frames = [replace(self.frame,mount=6,in_battle=False,locked=0,forward=(0,0,1),
                          seq=i,motion_ms=100*i,mount_speed=10 if i<10 else 0,
                          mount_feet=(0,10,z)) for i,z in enumerate(positions)]
        mover.next = Mock(side_effect=frames[1:])
        with patch("travel.background.enabled",True), patch("travel.background.channel.replace_keys"):
            result = mover.follow_leg(frames[0],b,safe_route.Flight([a,b],False))
        mover.d.key.assert_called_once_with(ord("W"))
        self.assertGreater(result.seq,10)

    def test_brake_recovers_sustained_reverse_motion_once_before_resuming(self):
        a, b = XYZ(0,10,0), XYZ(0,10,10)
        mover = chests.ChestTravel(Mock(spot=b), Mock())
        mover.auto_terrain = True
        # Motion persists after the W tap. Reset the input channel once.
        positions = [*range(10), 8,7,6,5,4,3,3,3,4,5,6,7,8,9,9.5,9.95,10,10,10]
        frames = [replace(self.frame, mount=6, in_battle=False, locked=0, forward=(0,0,1),
                          walk_enabled=True, seq=i, motion_ms=100*i, mount_feet=(0,10,z),
                          mount_speed=10 if i <= 14 or 17 <= i <= 21 else 0)
                  for i,z in enumerate(positions)]
        mover.next = Mock(side_effect=frames[1:])
        channel = Mock(pid=1, held=set())
        with patch("travel.background.enabled", True), patch("travel.background.channel", channel):
            result = mover.follow_leg(frames[0], b, safe_route.Flight([a,b],False))
        channel.send.assert_called_once_with("probe")
        self.assertEqual([c.args[0] for c in mover.d.key.call_args_list], [ord("W")])
        self.assertGreaterEqual(result.seq, 25)
        self.assertFalse(mover.held)

    def test_brake_ignores_deceleration_direction_changes_and_unrelated_samples(self):
        for case in ("coast", "held", "side", "gap", "turn", "battle", "mount"):
            with self.subTest(case=case):
                motion = travel.FlightMotion()
                for i in range(6):
                    changed = i >= 3
                    f = replace(self.frame, mount=6, in_battle=case=="battle" and changed,
                                mount_entity=2 if case=="mount" and changed else 1,
                                x=i if case=="side" else 0, z=0 if case=="side" else -i,
                                forward=(0,0,-1 if case=="turn" and changed else 1),
                                motion_ms=100*i + (400 if case=="gap" and changed else 0),
                                mount_speed=10-i if case=="coast" else 10)
                    motion.observe(f, i/10)
                    self.assertFalse(motion.moving_after_brake(f, {ord("S")} if case=="held" else set()))

    def test_auto_flight_detection_uses_horizontal_speed_on_steep_dive(self):
        motion = travel.FlightMotion()
        frame = replace(self.frame,mount=6,forward=(0,-.883,.469))
        for i in range(3):
            motion.observe(replace(frame,z=.47*i,y=20-.88*i,motion_ms=100*i,
                                   mount_speed=4.7),i/10,released=True)
        self.assertGreaterEqual(motion.run_on,.18)
        motion.observe(replace(frame,z=1.3,y=17.6,motion_ms=300,mount_speed=3.7),.3,released=True)
        self.assertEqual(motion.run_on,0)

    def test_chest_slows_into_turn_and_changes_direction_without_recovery(self):
        end = XYZ(12,10,10)
        route = safe_route.Flight([XYZ(0,10,0),XYZ(0,10,10),end],False)
        mover = chests.ChestTravel(Mock(spot=end), Mock())
        mover.auto_terrain = True
        positions = [(0,z) for z in (0,2,4,4.94,5.28,5.6,6,7,8,9.6)]
        positions += [(x,10) for x in (2,4,6,8,10,12)]
        positions.append((12,10))  # wait for the mount to finish coasting
        frames = [replace(self.frame, mount=6, x=x, y=12.5, z=z, mount_feet=(x,10,z),
                          mount_speed=9.1, seq=i, motion_ms=200*i, in_battle=False,
                          boost_ready=True, forward=(0,0,1)) for i,(x,z) in enumerate(positions)]
        held = []
        def update(keys=()):
            mover.held = set(keys)
            held.append(mover.held)
        mover.keys = update
        mover.next = Mock(side_effect=frames[1:])
        mover.recover_slow = Mock(side_effect=AssertionError("normal braking"))
        with patch("travel.background.enabled",False):
            self.assertIs(mover.follow_leg(frames[0],end,route),frames[-1])
        self.assertIn({ord("W")},held)
        self.assertIn({ord("D")},held)
        self.assertFalse(any(keys & {17,32} for keys in held))
        mover.d.key.assert_not_called()

    def test_stationary_chest_flight_releases_controls_only_after_sustained_stall(self):
        end = XYZ(0,10,20)
        mover = chests.ChestTravel(Mock(spot=end), Mock())
        mover.auto_terrain = True
        mover.keys = Mock()
        f = replace(self.frame,mount=6,in_battle=False,forward=(0,0,1),mount_feet=(0,10,0))
        now = 0
        def sample(frame):
            nonlocal now
            now += 1
            if now > 13:
                self.fail("unbounded retry")
            return replace(frame,seq=now,motion_ms=1000*now)
        mover.next = sample
        route = safe_route.Flight([XYZ(0,10,0),end],False)
        with (patch("travel.time.monotonic",side_effect=lambda: now),
              patch("travel.background.enabled",False),
              self.assertRaises(chests.ChestFlightStalled)):
            mover.follow_leg(f,end,route)
        self.assertEqual(now,12)
        mover.keys.assert_called_with()

    def test_chest_boost_requires_nearly_level_runway_before_next_gate(self):
        end = XYZ(0,10,95)
        mover = chests.ChestTravel(Mock(spot=end),Mock())
        f = replace(self.frame,mount=6,mount_speed=9,boost_ready=True,in_battle=False,
                    forward=(0,0,1),mount_feet=(0,10,0))
        for distance,rise,safe,expected in [(12,0,95,False),(55,0,95,True),
                                             (55,4,95,False),(55,0,15,False)]:
            route = travel.Path([XYZ(0,10,0),XYZ(0,10+rise,distance),end],preserve=True)
            window = travel.FlightRoute(route,min(safe,route.length),None)
            self.assertEqual(mover.flight_runway(f,window,route,0,1)>=45,expected)

    def test_chest_36_advances_at_foot_plane_without_diving(self):
        from model import parse
        f = parse("1\nP\t100\t620.157\t235.670\t5.153\t1280\t720\tplay\n"
                  "V\t0\t0\t1\t6\t0\nMOUNT_FLOOR\t0\n"
                  "MOUNT_FEET\t620.234\t233.117\t5.550\nAIRPATH\tREADY\nFOOT_SWEEP\t1\nEND\t100")
        f.in_battle = False
        start = XYZ(618.650,238.720,5.810)
        bend = XYZ(620.150,233.220,5.810)
        end = XYZ(621.990,236.970,.099)
        mover = chests.ChestTravel(Mock(spot=end), Mock(), transit=True)
        mover.auto_terrain = True
        inputs = []
        mover.replay_speed = lambda frame,keys,*args: inputs.append(set(keys))
        mover.keys = Mock()
        final = replace(f, x=end.x, y=end.y+2.55, z=end.z, mount_feet=(end.x,end.y,end.z))
        mover.passage_query = Mock(return_value=(f,airpath.PassagePlan((XYZ(*f.mount_feet),bend,end))))
        mover.next = Mock(side_effect=[final])
        with patch("airpath.LiveQuery", side_effect=AssertionError("no live replanning")):
            self.assertIs(mover.follow_leg(f,end,safe_route.Flight([start,bend,end],False)),final)
        mover.passage_query.assert_called_once_with(f,[XYZ(*f.mount_feet),end],"SHORTCUT")
        self.assertEqual(len(inputs),1)
        self.assertNotIn(17,inputs[0])
        # The live sole is on the new ramp. Camera pitch supplies the
        # ascent until the measured height actually lags the grade.
        self.assertLess(mover.d.turn.call_args.args[1],0)
        self.assertNotIn(32,inputs[0])
        self.assertTrue(inputs[0] & travel.MOVE_DIRECTIONS)
        self.assertEqual(f.y,235.670)

    def test_mount_center_or_floor_flag_cannot_consume_foot_gate(self):
        from following import Path
        bend = XYZ(0,10,0)
        path = Path([XYZ(0,15,0),bend,XYZ(5,14,0)],strict=True,vertices=[bend])
        for feet in ((0,7.5,0),(0,12.5,0),(1.3,10,0)):
            source = replace(self.frame,mount=6,mount_floor=True,mount_feet=feet)
            f = travel.flight_feet(source)
            self.assertFalse(path.at_turn(bend,f))
            self.assertLess(path.locate(f,0),path.marks[1])

    def test_vertical_chest_flight_releases_horizontal_input_in_both_directions(self):
        for delta, key in ((10,32),(-10,17)):
            f = replace(self.frame, mount=6, mount_entity=15, in_battle=False, forward=(0,0,1))
            start, gate, goal = XYZ(0,10,0), XYZ(0,10+delta,0), XYZ(0,10+delta,20)
            mover = chests.ChestTravel(Mock(spot=goal), Mock(), transit=True)
            mover.auto_terrain = True
            inputs = []
            mover.replay_speed = lambda frame,keys,*args: inputs.append(set(keys))
            mover.keys = lambda keys=(): inputs.append(set(keys))
            mover.held = {ord("W")}
            mover.next = Mock(side_effect=TimeoutError)
            with self.assertRaises(TimeoutError), patch("airpath.LiveQuery",side_effect=AssertionError):
                mover.follow_leg(f, goal, safe_route.Flight([start,gate,goal],False))
            self.assertIn({key},inputs)
            self.assertFalse(any(keys & travel.MOVE_DIRECTIONS for keys in inputs))

    def test_slight_boarding_drift_keeps_vertical_launch_until_the_saved_gate(self):
        f = replace(self.frame, mount=6, mount_entity=15, in_battle=False, forward=(0,0,1))
        gate, goal = XYZ(0,14,0), XYZ(0,14,18)
        with airpath.LiveQuery(f, goal, trace=[goal]) as q:
            reply = q.token + " " + response([gate, goal])
            with self.assertRaises(airpath.QueryError):
                q.check(replace(f, x=0.55, airpath=reply))
        mover = travel.Travel(Mock(spot=goal), Mock(), transit=True)
        mover.auto_terrain = True
        held = []
        mover.keys = lambda keys=(): held.append(set(keys))
        mover.next = Mock(side_effect=[replace(f,y=13.3), replace(f,y=13.6,x=0.55),
                                      replace(f,y=14),replace(f,y=14,z=18)])
        leg = safe_route.Flight([XYZ(0,10,0),gate,goal], True)
        with patch("airpath.LiveQuery", side_effect=AssertionError("unexpected query")):
            self.assertEqual(mover.follow_leg(f, goal, leg).z, 18)
        self.assertEqual(held[0], {32})
        self.assertFalse(any(keys & travel.MOVE_DIRECTIONS for keys in held[:3]))
        self.assertFalse(held[-1])

    def test_chest_20_overshoots_the_lift_and_continues_along_the_next_ascent(self):
        start = XYZ(514.7,203.94,517.27)
        gate = XYZ(514.7,209.44,517.27)
        goal = XYZ(502,222,610)
        f = replace(self.frame, world=101, mount=6, in_battle=False,
                    x=513.8, y=218.4, z=518.4, forward=(0,0,1), motion_ms=200)
        mover = travel.Travel(Mock(spot=goal), Mock(), transit=True)
        mover.auto_terrain = True
        inputs = []
        mover.replay_speed = lambda frame,keys,*args: inputs.append(set(keys))
        mover.keys = Mock()
        mover.next = Mock(side_effect=TimeoutError)
        with self.assertRaises(TimeoutError), patch("airpath.LiveQuery",side_effect=AssertionError):
            mover.follow_leg(f,goal,safe_route.Flight([start,gate,goal],False))
        self.assertIn(ord("W"),inputs[0])
        self.assertNotIn(17,inputs[0])

    def test_cave_preview_waits_for_loaded_sweeps_even_when_coordinates_do_not_change(self):
        name = "167.300,129.515,-369.510,148.330,128.475,-400.860"
        a,b = terrain_routes.endpoints(name)
        self.fixture_atlas({name:[[a.x,a.y+4,a.z],[b.x,b.y+4,b.z]]},low_roofs=[name])
        shape = self.shape(a,b)
        def preview():
            return route_preview.geometry(100, shape.source[0], {9: self.node}, shape)[0].split("G 10")[-1]
        self.assertTrue(terrain_routes.awaiting_local(100,a,b))
        self.assertIn("L 4",preview())
        self.assertIn("待复查",preview())
        survey = TerrainSurvey()
        self.addCleanup(survey.close)
        frame = replace(self.frame,x=116,y=137,z=-383,in_battle=False)
        survey.tick(None,frame)
        self.assertEqual(survey.query.kind,"FIX")
        self.assertEqual(survey.key[1],name)
        points = [a,*terrain_routes.points(100,a,b),b]
        survey.tick(None, replace(frame,airpath=survey.query.token+" "+response(points,"UNKNOWN")))
        self.assertTrue(terrain_routes.awaiting_local(100,a,b))
        survey.retry.clear()
        survey.tick(None,frame)
        self.assertTrue(survey.tick(None,replace(frame,airpath=survey.query.token+" "+response(points))))
        self.assertFalse(terrain_routes.awaiting_local(100,a,b))
        self.assertNotIn("待复查",preview())
        self.assertNotIn("L 4",preview())

    def test_body_refresh_revisits_legacy_cache_even_with_the_same_geometry(self):
        a, b = XYZ(450,10,0), XYZ(500,10,0)
        name = terrain_routes.key(a,b)
        path = [XYZ(450,15,0), XYZ(500,15,0)]
        meta = {"refine":[name]}
        with (patch.object(terrain_routes,"catalog",return_value=meta),
              patch.object(terrain_routes,"atlas",return_value={})):
            terrain_routes.remember(101,a,b,path)
            self.assertFalse(terrain_routes.wants_graph(101,name))
            meta["body"] = 1
            self.assertTrue(terrain_routes.wants_graph(101,name))
            self.assertTrue(terrain_routes.remember(101,a,b,path))
            terrain_routes.additions.cache_clear()
            terrain_routes._read.cache_clear()
            self.assertFalse(terrain_routes.wants_graph(101,name))
            self.assertFalse(terrain_routes.remember(101,a,b,path))

    def test_precision_stops_at_the_checked_hover_not_at_the_pin(self):
        f = replace(self.frame, mount=6, mount_entity=15, in_battle=False)
        goal = XYZ(12, 10, 0)
        data = "OK 2 0|0 10 0 START|13 17 1 CLEAR|12 13.2 0 HOVER|12 10 0 CONTACT"
        with airpath.LiveQuery(f, goal) as q:
            plan = q.check(replace(f, airpath=q.token+" "+data))
        mover = travel.Travel(Mock(spot=goal), Mock(), transit=True)
        mover.auto_terrain = mover.strict = True
        end = replace(f, x=12, y=13.2)
        mover.replay = Mock(return_value=end)
        leg = safe_route.Flight([*plan.prefix(),plan.hover], False)
        with patch("airpath.LiveQuery", side_effect=AssertionError("unexpected query")):
            self.assertIs(mover.follow_leg(f, goal, leg), end)
        self.assertEqual(mover.replay.call_args.args[0].points[-1], XYZ(12, 13.2, 0))
        with self.assertRaises(ValueError):
            airpath.parse(data.replace("13.2", "9.2").replace("|", "\n"))

    def test_walk_in_plan_never_flies_to_ground_or_accepts_an_unchecked_drop(self):
        f = replace(self.frame, mount=6, mount_entity=15, in_battle=False)
        goal = XYZ(42, 4, 0)
        data = "OK 2 0|0 10 0 START|20 10 0 CLEAR|20 4 0 GROUND|33 4 3 GROUND|40 4 0 GROUND"
        with airpath.LiveQuery(f, goal) as q:
            plan = q.check(replace(f, airpath=q.token+" "+data))
        self.assertEqual(plan.prefix(), [XYZ(0,10,0), XYZ(20,10,0)])
        self.assertEqual(len(plan.ground), 3)
        for bad in ("UNKNOWN", "GROUND"):
            with self.assertRaises(ValueError):
                airpath.parse(data.replace("CLEAR", bad).replace("|", "\n"))
        at = replace(f, x=20)
        with airpath.LiveQuery(at, plan.ground[0], drop=True) as q:
            answer = replace(at, airpath=q.token+" LAND")
            self.assertEqual(q.check(answer), "LAND")
            with self.assertRaises(airpath.QueryError):
                q.check(replace(answer, x=20.6))

    def test_flight_coasts_to_a_gate_instead_of_chasing_it_both_ways(self):
        from win32con import VK_SPACE, VK_CONTROL
        # Actual takeoff above butterfly station 5. At 177 m the mount
        # still has enough momentum to reach 179.18 m after key release.
        flight = travel.FlightMotion()
        frame = replace(self.frame, mount=6, mount_floor=False)
        for ms, y in [(0, 175.18), (190, 175.53), (290, 176.09), (425, 177.00)]:
            frame = replace(frame, y=y, motion_ms=ms)
            flight.observe(frame, ms / 1000)
            keys = set()
            flight.pitch(frame, keys, 179.18, 1.1)
            self.assertEqual(keys, {VK_SPACE} if ms < 425 else set())
        # Already descending rapidly, do not compensate by holding Ctrl.
        flight.observe(replace(frame, y=175.8, motion_ms=545), 0.545)
        keys = set()
        flight.pitch(replace(frame, y=175.8), keys, 174.32, 1.1)
        self.assertFalse(keys)
        # A long pause discards the old rate.
        flight.observe(replace(frame, y=175.8, motion_ms=1100), 1.1)
        flight.pitch(replace(frame, y=175.8), keys, 174.32, 1.1)
        self.assertEqual(keys, {VK_CONTROL})

    def test_begin_steering_on_short_launch_when_upward_impulse_covers_the_gate(self):
        flight = travel.FlightMotion()
        gate = XYZ(90.59, 155.38, -330.06)
        for ms, y in ((0, 150.41), (121, 151.54)):
            f = replace(self.frame, mount=6, x=90.59, y=y, z=-330.06, motion_ms=ms)
            flight.observe(f, ms / 1000)
        self.assertTrue(flight.clears_launch(f, gate, short=True))
        self.assertFalse(flight.clears_launch(f, gate, short=False))
        flight.observe(replace(f, motion_ms=225), 0.225)
        self.assertFalse(flight.clears_launch(f, gate, short=True))

    def test_forward_flight_after_key_release_excludes_coasting_and_sideslip(self):
        def released(speeds, yaw=(0, 0, 1)):
            frame = replace(self.frame, mount=6, forward=yaw, z=0, motion_ms=0)
            motion = travel.FlightMotion()
            motion.observe(frame, 0)
            for i, speed in enumerate(speeds, 1):
                frame = replace(frame, z=frame.z + speed / 10, motion_ms=i * 100)
                motion.observe(frame, i / 10, released=True)
            return motion.free_flight
        self.assertGreaterEqual(released([7] * 6), 0.45)
        self.assertLess(released([10, 10, 8, 6, 4, 2]), 0.45)
        self.assertEqual(released([7] * 6, (1, 0, 0)), 0)

    def test_hold_direction_through_two_close_turns(self):
        # Station 6 to 4. The second bend is only 2.9 m past the first.
        points = [XYZ(-295.480, 174.236, 68.389), XYZ(-298.141, 174.258, 73.056),
                  XYZ(-298.907, 174.255, 75.882), XYZ(-280.604, 174.021, 92.207)]
        frames = [replace(self.frame, x=p.x, y=p.y, z=p.z, mount=6, in_battle=False,
                          forward=(0,0,1), motion_ms=i*100, seq=i)
                  for i, p in enumerate(points)]
        mover = travel.Travel(Mock(spot=points[-1]), Mock(), transit=True)
        mover.auto_terrain = True
        held = []
        mover.keys = lambda keys=(): held.append(set(keys))
        mover.next = Mock(side_effect=frames[1:])
        leg = safe_route.Flight(points, False)
        with patch("airpath.LiveQuery", side_effect=AssertionError("unexpected query")):
            mover.follow_leg(frames[0], points[-1], leg)
        self.assertGreaterEqual(len(held), 4)
        for keys in held[:3]:
            self.assertTrue(keys & travel.MOVE_DIRECTIONS)
        self.assertFalse(held[-1])
        crest = terrain_routes.flyby(XYZ(-280.937, 173.811, 92.644),
                                     XYZ(-277, 171.810, 60.05), XYZ(-295.534, 166.817, 68.485))
        self.assertAlmostEqual(crest.y, 177.31)

    def test_butterfly_steep_gate_accounts_for_grade_and_vertical_inertia(self):
        import win32con as vk

        # The last turn into station 8 looks shallow on the overhead map.
        a = XYZ(-306.56091, 182.28738, 62.24411)
        b = XYZ(-303.72186, 178.502, 35.20686)
        c = XYZ(-300.99799, 166.58299, 32.385)
        motion = travel.FlightMotion()
        motion.horizontal = 10
        self.assertFalse(motion.steep(a, b))
        self.assertTrue(motion.steep(b, c))
        frame = replace(self.frame, mount=6, y=10, mount_floor=False)
        for sign, key in ((1, vk.VK_SPACE), (-1, vk.VK_CONTROL)):
            motion.vertical = sign * 10
            keys = set()
            motion.pitch(frame, keys, 10 + sign*4.3, 1.1, column=True)
            self.assertNotIn(key, keys)
            motion.pitch(frame, keys, 10 + sign*5, 1.1, column=True)
            self.assertIn(key, keys)


    def test_butterfly_flyby_does_not_chase_a_ground_contact(self):
        goal = Spot(100, 500043, "小浮蝶", "固定", 3, -281.619, 165.846, 99.267)
        start = replace(self.frame, mount=6, in_battle=False, x=-280.781, y=172.696, z=92.370)
        mover = travel.Travel(Mock(spot=goal), Mock(), transit=True)
        mover.auto_terrain = mover.pass_through = True
        mover.next_station = XYZ(-280.604, 166.521, 92.207)
        end = XYZ(goal.x, start.y, goal.z)
        mover.replay = Mock(return_value=start)
        leg = safe_route.Flight([XYZ(start.x,start.y,start.z),end,XYZ(goal.x,goal.y,goal.z)], False)
        mover.follow_leg(start, goal, leg)
        self.assertEqual(mover.replay.call_args.args[0].points, leg.points[:-1])
        self.assertAlmostEqual(end.flat(start), 6.95, places=2)
        self.assertAlmostEqual(terrain_routes.flyby(start, replace(goal,y=180)).y, 184.5)
        self.assertAlmostEqual(terrain_routes.flyby(start, replace(goal,y=135)).y, 142.5)

    def test_pass_through_diagonal_ramps_skip_the_ground_pin(self):
        pin = XYZ(0,10,0)
        before = [A, XYZ(-6,13.75,0), pin]
        after = [pin, XYZ(6,14.5,0), B]
        mover = travel.Travel(Mock(), Mock(), transit=True)
        mover.auto_terrain = mover.pass_through = True
        mover.next_station = B
        rider = replace(self.frame, y=13.75, mount=6, in_battle=False)
        mover.replay = Mock(return_value=rider)
        with patch("airpath.LiveQuery", side_effect=AssertionError("unexpected query")):
            mover.follow_leg(rider, pin, safe_route.Flight(before,False))
            incoming = mover.replay.call_args.args[0].points
            mover.pass_through, mover.rejoin_route = False, True
            mover.follow_leg(rider,B,safe_route.Flight(after,False))
            outgoing = mover.replay.call_args.args[0].points
        self.assertEqual(incoming[-1], outgoing[0])
        self.assertEqual(incoming[-1],XYZ(0,13.75,0))
        self.assertEqual(outgoing[1:],after[1:])
        self.assertEqual(before[-1],pin)
        self.assertEqual(after[0],pin)

    def test_side_gates_and_manual_pins_are_not_trimmed_on_pass_through(self):
        start = replace(self.frame, mount=6, in_battle=False, x=-300.57, y=166.583, z=23.929)
        goal = XYZ(-352.614,154.278,58.399)
        mover = travel.Travel(Mock(spot=goal), Mock(), transit=True)
        mover.auto_terrain = mover.pass_through = True
        mover.next_station = A
        side = XYZ(-341.714,166.278,58.399)
        mover.replay = Mock(return_value=start)
        leg = safe_route.Flight([XYZ(start.x,start.y,start.z),side,goal], False)
        mover.follow_leg(start, goal, leg)
        mover.replay.assert_called_once_with(leg, start)
        mover.auto_terrain = False
        leg = safe_route.Flight([A,replace(goal, y=160),goal], False, edited=True)
        mover.follow_leg(start, goal, leg)
        mover.replay.assert_called_with(leg, start)

    def test_inactive_page_refits_nearby_routes_on_mount_change_then_resumes_map(self):
        a, b, c = XYZ(5,10,0), XYZ(45,10,0), XYZ(600,10,0)
        first, other = terrain_routes.key(a,b), terrain_routes.key(b,c)
        meta = {"refine":[other], "local":[first], "paths":{first:[],other:[]}}
        f = replace(self.frame, in_battle=False)
        survey = TerrainSurvey()
        self.addCleanup(survey.close)
        with (patch.object(terrain_routes,"catalog",return_value=meta),
              patch.object(terrain_routes,"atlas",return_value=meta["paths"])):
            survey.tick(None,f)
            self.assertEqual(survey.query.kind,"FIX")
            self.assertEqual(survey.key[1],first)
            first_token = survey.query.token
            f = replace(f, mount=6, mount_entity=9966, airpath=first_token+" KEEP")
            survey.tick(None,f)
            self.assertEqual(survey.query.kind,"FIX")
            self.assertNotEqual(first_token,survey.query.token)
            self.assertNotIn(first,terrain_routes.additions(100))
            survey.tick(None,replace(f,airpath=survey.query.token+" KEEP"))
            survey.tick(None,f)
            self.assertEqual(survey.query.kind,"GRAPH")
            self.assertEqual(survey.key[1],other)
            result = response([XYZ(45,15,0), XYZ(600,15,0)],"UNKNOWN")
            self.assertTrue(survey.tick(None,replace(f,airpath=survey.query.token+" "+result)))
            self.assertFalse(terrain_routes.wants_graph(100,other))
            # The distant graph still needs an independent sweep of the
            # loaded takeoff column, even with the editor closed.
            survey.tick(None,f)
            self.assertEqual(survey.query.kind, "FIX")
            self.assertEqual(survey.query.ground, (True,False))
            survey.tick(None,replace(f,airpath=survey.query.token+" KEEP"))
            self.assertTrue(terrain_routes.generation_pending(100, other))
            survey.tick(None,f)
            self.assertIsNone(survey.query)

    def test_air_preview_joins_shared_lifts_without_changing_editable_or_interaction_coordinates(self):
        from route_view import RouteView
        spots = [Spot(100, 500043, "浮蝶", "固定", i, *p) for i,p in enumerate([
            (-281.619,165.846,99.267), (-280.604,166.521,92.207), (-277,171.810,60.05)], 3)]
        origins = {3: transfer_nodes(100)[1001004]}
        self.fixture_atlas({terrain_routes.key(a,b):[[a.x,a.y+5,a.z],[b.x,b.y+5,b.z]]
                            for a,b in zip([origins[3],*spots],spots)})
        shape = Shape(100, 500043, 3, spots, origins)
        original = [e.points for e in shape.edges]
        preview = terrain_routes.cruise_paths(shape)
        self.assertEqual(len(preview[4]), 2)
        self.assertEqual(preview[3][-1], preview[4][0])
        self.assertEqual(preview[4][-1], preview[5][0])
        # The refreshed graph must leave room below the suspended rider.
        self.assertAlmostEqual(preview[4][-1].y, spots[1].y+5)
        self.assertEqual(preview[4][-1], terrain_routes.bends(100, spots[0], spots[1])[-1])
        view = SimpleNamespace(shape=shape, editing=False, showing_detours=False)
        self.assertEqual([p for p,k in list(RouteView.profile_parts(view))[1]], preview[4])
        text, marks = route_preview.geometry(100, spots, origins, shape)
        self.assertFalse(marks[4])
        self.assertNotIn("P " + route_preview.xyz(spots[1]), text)
        self.assertEqual([e.points for e in shape.edges], original)
        self.assertFalse(shape.modified())
        view.editing = True
        self.assertEqual(list(RouteView.profile_parts(view))[1][-1][0].y, spots[1].y)
        shape.edges[1].knots[-1].y += 0.25
        self.assertFalse(terrain_routes.cruise_paths(shape))

    def test_straight_edges_do_not_depend_on_the_planner_being_available(self):
        goal = Spot(100, 500001, "测试", "固定", 10, 55, 10, 0)
        mover = travel.Travel(Mock(spot=goal), Mock(), transit=True)
        mover.auto_terrain = True
        mover.replay = Mock(return_value=self.frame)
        route = safe_route.Flight([XYZ(0, 10, 0), XYZ(55, 10, 0)], False)
        with patch("airpath.LiveQuery", side_effect=AssertionError("unexpected query")):
            for status in ("", "UNAVAILABLE", "ERR timeout", "READY"):
                start = replace(self.frame, airpath=status)
                mover.follow_leg(start, goal, route)
                mover.replay.assert_called_with(route, start)
        self.assertFalse(airpath.REQUEST.exists())

    def test_saved_controller_follows_descents_and_restores_settings(self):
        spot = Spot(100, 500001, "测试", "固定", 10, 55, 10, 0)
        mover = travel.Travel(Mock(spot=spot), Mock(), transit=True)
        mover.strict, mover.strict_height, mover.combat_radius = False, 3.0, 15
        mover.auto_terrain = True

        def follow(route, frame):
            self.assertTrue(mover.following_vertices and mover.strict)
            self.assertLessEqual(mover.strict_height, 1.1)
            self.assertEqual(mover.combat_radius, 15)
            self.assertEqual(route.points[1].y, 6)
            raise travel.RetrySegment("interrupted")

        mover.replay = follow
        leg = safe_route.Flight([XYZ(0, 10, 0), XYZ(25, 6, 8), XYZ(55, 10, 0)], False)
        with self.assertRaises(travel.RetrySegment):
            mover.follow_leg(self.frame,spot,leg)
        self.assertFalse(mover.following_vertices)
        self.assertEqual((mover.strict, mover.strict_height, mover.combat_radius), (False, 3.0, 15))

    def test_legacy_edge_cannot_override_new_generated_geometry(self):
        s = self.shape()
        baseline = s.geometry()
        knot = s.edges[0].insert(0, 0.4, 155)
        knot.move_handle("right", 4, -2)
        s.update({knot})
        s.save()
        self.assertNotEqual(s.geometry(),baseline)
        self.assertEqual(self.shape().geometry(),baseline)
        self.assertEqual(set(json.loads(self.file.read_text())["curves"]), {s.edges[0].key})

    def test_wire_repair_and_cut_offsets_undo_together(self):
        shape = self.draft()
        e = shape.edges[1]
        v = e.insert(0, 0.5, 14)
        a, b = e.knots[0], e.knots[-1]
        shape.cuts.add((e.key, 1))
        shape.wires.append((v, b))
        shape.checkpoint()
        path = [a, XYZ(20, 20, 6), v]
        replace_segment(shape, (a, v, e, 0), airpath.parse(response(path).replace("|", "\n")))
        self.assertIn((e.key, 2), shape.cuts)
        path = [v, XYZ(43, 11, -7), b]
        replace_segment(shape, (v, b, None, 0), airpath.parse(response(path).replace("|", "\n")))
        self.assertEqual(len(shape.wires), 2)
        self.assertIs(shape.wires[0][1], shape.wires[1][0])
        self.assertEqual(len(shape.vertices), 1)
        shape.undo()
        self.assertEqual(shape.cuts, {(e.key, 1)})
        self.assertEqual(len(shape.wires), 1)
        self.assertEqual(len(shape.vertices), 0)

    def make_editor(self, profile=False):
        chart = SimpleNamespace(shape=self.draft(), editing=True, profile=profile, expanded=None,
                                drag=None, edited=Mock(), world=100)
        editor = TerrainEditor()
        self.addCleanup(editor.close)
        chart.edited.emit.side_effect = lambda: editor.observe(chart, self.frame, True)
        chart.edited.emit()
        return chart, editor

    def reply(self, editor, answer):
        token = editor.query.token
        editor.tick(replace(self.frame, airpath=token + " " + answer))

    def test_both_views_repair_shared_vertex_and_undo_one_gesture(self):
        for profile in (False, True):
            with self.subTest(profile=profile):
                c, editor = self.make_editor(profile)
                original = c.shape.geometry()
                e = c.shape.edges[1]
                c.shape.checkpoint()
                p = e.insert(0, 0.5, -5 if profile else 10)
                p.z = 0 if profile else 6
                c.shape.update({p})
                c.drag = ("height" if profile else "vertex", p, None, True)
                c.edited.emit()
                self.assertEqual(len(editor.pending), 2)
                editor.due = 0
                editor.tick(self.frame)
                self.assertIsNone(editor.query)
                c.drag = None
                editor.tick(self.frame)
                self.assertIn(" FIX ", airpath.REQUEST.read_text())
                self.assertGreater(len(editor.query.segment), 2)
                shifted = XYZ(p.x, 15, -6)
                self.reply(editor, response([e.knots[0], XYZ(21, 19, -5), shifted]))
                self.assertEqual(p.point(), shifted)
                self.assertEqual(len(editor.pending), 1)
                editor.tick(self.frame)
                self.assertEqual(editor.query.start, shifted)
                self.reply(editor, "KEEP")
                self.assertFalse(editor.pending)
                self.assertIn("碰撞检查通过", editor.note)
                self.assertEqual(len(e.knots), 4)
                self.assertTrue(c.shape.modified())
                c.shape.undo()
                c.edited.emit()
                self.assertFalse(editor.pending)
                self.assertEqual(c.shape.geometry(), original)

    def test_cancel_old_token_and_do_not_mutate_after_undo(self):
        c, editor = self.make_editor()
        k = c.shape.edges[-1].knots[-1]
        c.shape.checkpoint()
        k.y += 3
        c.shape.update({k})
        c.edited.emit()
        editor.due = 0
        editor.tick(self.frame)
        stale = editor.query.token
        k.y += 4
        c.shape.update({k})
        c.edited.emit()
        self.assertFalse(airpath.REQUEST.exists())
        editor.due = 0
        editor.tick(self.frame)
        editor.tick(replace(self.frame, airpath=stale + " ERR blocked"))
        self.assertEqual(k.y, 17)
        self.reply(editor, "ERR blocked")
        self.assertFalse(c.shape.modified())
        self.assertIn("撤销", editor.note)
        self.assertFalse(editor.pending)
        self.assertFalse(airpath.REQUEST.exists())

    def test_remote_edits_are_rechecked_when_loaded(self):
        c, editor = self.make_editor()
        k = c.shape.edges[-1].knots[-1]
        c.shape.checkpoint()
        k.y += 4
        c.shape.update({k})
        c.edited.emit()
        editor.due = 0
        editor.tick(self.frame)
        self.reply(editor, "PENDING")
        self.assertIn("待加载", editor.note)
        editor.deferred = dict.fromkeys(editor.deferred, 0)
        editor.tick(replace(self.frame, x=500))
        self.assertIsNone(editor.query)
        editor.tick(self.frame)
        self.assertTrue(editor.query)
        self.reply(editor, "KEEP")
        self.assertEqual(segments(c.shape).keys(), editor.last)
        self.assertFalse(editor.pending)
        self.assertFalse(editor.deferred)

    def test_movement_and_delayed_obstruction_do_not_undo_new_edits(self):
        c, editor = self.make_editor()
        k = c.shape.edges[-1].knots[-1]
        c.shape.checkpoint()
        k.y += 4
        c.shape.update({k})
        c.edited.emit()
        editor.due = 0
        editor.tick(self.frame)
        self.reply(editor, "ERR moved")
        self.assertEqual(k.y, 14)
        self.assertTrue(editor.deferred)
        self.assertFalse(editor.busy(c, self.frame))
        editor.deferred = dict.fromkeys(editor.deferred, 0)
        editor.tick(self.frame)
        self.reply(editor, "ERR blocked")
        self.assertTrue(editor.busy(c, self.frame))
        self.assertEqual(k.y, 14)
        k.y += 3
        c.shape.update({k})
        c.edited.emit()
        editor.due = 0
        editor.tick(self.frame)
        self.reply(editor, "KEEP")
        self.assertFalse(editor.busy(c, self.frame))
        self.assertEqual(k.y, 17)

    def test_deferred_curve_survives_a_saved_draft_but_not_cancellation(self):
        c, editor = self.make_editor()
        edge = c.shape.edges[1]
        c.shape.checkpoint()
        v = edge.insert(0, 0.5, 12)
        v.z += 4
        c.shape.update({v})
        c.edited.emit()
        editor.due = 0
        for _ in range(2):
            editor.tick(self.frame)
            self.reply(editor, "PENDING")
        self.assertIsNone(terrain_routes.drawing(100, edge.points))
        editor.saved(c)
        editor.close()
        terrain_routes._read.cache_clear()
        guide = terrain_routes.drawing(100, edge.points)
        self.assertEqual(guide["pending"], [0, 1])
        self.assertEqual(guide["ends"][-1], len(edge.points) - 1)
        parts = list(terrain_routes.sections(edge.points, guide))
        self.assertEqual(parts[0][-1], v.point())
        self.assertIsNone(parts[-1])
        terrain_routes.remember(100, A, B, [XYZ(A.x, 125, A.z), XYZ(B.x, 155, B.z)])
        terrain_routes._read.cache_clear()
        c.edited.emit()
        self.assertEqual(len(editor.deferred), 2)
        self.assertEqual(len(c.shape.unchecked), 2)
        editor.tick(self.frame)
        self.reply(editor, "KEEP")
        self.assertEqual(len(editor.deferred), 1)
        # Saving an unchanged geometry must commit its updated check state.
        editor.saved(c)
        editor.close()
        terrain_routes._read.cache_clear()
        self.assertEqual(terrain_routes.drawing(100, edge.points)["pending"], [1])
        c.edited.emit()
        editor.tick(self.frame)
        self.reply(editor, "KEEP")
        editor.saved(c)
        editor.close()
        c.edited.emit()
        self.assertFalse(editor.deferred)
        self.assertFalse(terrain_routes.drawing(100, edge.points)["pending"])
        self.assertIsNone(terrain_routes.drawing(100, c.shape.edges[0].points))
        outstanding = list(edge.points)
        v.z += 3
        c.shape.update({v})
        c.edited.emit()
        editor.close()
        self.assertIsNone(terrain_routes.drawing(100, edge.points))
        self.assertTrue(terrain_routes.drawing(100, outstanding))

    def test_delayed_shared_vertex_repair_drops_stale_block_on_its_other_side(self):
        c, editor = self.make_editor()
        edge = c.shape.edges[1]
        c.shape.checkpoint()
        v = edge.insert(0, 0.5, 12)
        v.z += 4
        c.shape.update({v})
        c.edited.emit()
        editor.due = 0
        for _ in range(2):
            editor.tick(self.frame)
            self.reply(editor, "PENDING")
        editor.deferred = dict.fromkeys(editor.deferred, 0)
        editor.tick(self.frame)
        self.reply(editor, "ERR blocked")
        self.assertTrue(editor.blocked)
        editor.tick(self.frame)
        shifted = XYZ(v.x, 15, -6)
        self.reply(editor, response([shifted, XYZ(45, 17, -4), edge.knots[-1]]))
        self.assertEqual(v.point(), shifted)
        self.assertFalse(editor.blocked)
        self.assertFalse(editor.deferred)
        self.assertEqual(len(editor.pending), 1)
        editor.tick(self.frame)
        self.assertEqual(editor.query.goal, shifted)
        self.reply(editor, "KEEP")
        self.assertFalse(editor.busy(c, self.frame))
        self.assertFalse(c.shape.unchecked)

    def test_edited_waypoint_is_reached_before_descent(self):
        goal = Spot(100, 500001, "测试", "固定", 10, 55, 10, 0)
        mover = travel.Travel(Mock(spot=goal), Mock(), transit=True)
        p = [XYZ(0, 10, 0), XYZ(20, 8, 14), XYZ(55, 10, 0)]
        mover.drawing = (p, {"ends": [1, 2], "ground": True})
        mover.strict = False
        start = replace(self.frame, mount=6, in_battle=False)
        end = replace(start, x=55, y=10)
        leg = safe_route.Flight(p,False,edited=True)
        mover.replay = Mock(return_value=end)
        with patch("airpath.LiveQuery", side_effect=AssertionError("unexpected query")):
            self.assertIs(mover.follow_leg(start, goal, leg), end)
        mover.replay.assert_called_once_with(leg, start)
        self.assertEqual(mover.replay.call_args.args[0].points, p)
        self.assertFalse(mover.strict)

    def test_lua_trace_keeps_the_exact_curve_on_clear_segments(self):
        path = [XYZ(8, 12, 5), XYZ(24, 8, 7), XYZ(50, 10, 0)]
        with airpath.LiveQuery(self.frame, path[-1], trace=path) as q:
            self.assertIn(" TRACE ", airpath.REQUEST.read_text())
            frame = replace(self.frame, airpath=q.token + " KEEP")
            self.assertEqual(q.check(frame).prefix(), [q.start, *path])
            with self.assertRaises(airpath.QueryError):
                q.check(replace(frame, x=50))

    def test_direct_survey_replaces_a_longer_graph_candidate(self):
        chart = SimpleNamespace(shape=self.shape(XYZ(12, 10, 0), XYZ(55, 10, 0)), world=100, editing=False)
        survey = TerrainSurvey()
        self.addCleanup(survey.close)
        survey.tick(chart, self.frame)
        q = survey.query
        terrain_routes.remember(100, q.start, q.goal, [XYZ(0, 15, 0), XYZ(12, 15, 0)])
        self.assertTrue(survey.tick(chart, replace(self.frame, airpath=q.token + " KEEP")))
        self.assertTrue(terrain_routes.known(100, q.start, q.goal))
        self.assertFalse(terrain_routes.points(100, q.start, q.goal))

    def test_reverse_corridor_is_only_a_hint_until_this_direction_is_surveyed(self):
        a, b = XYZ(3, 10, 0), XYZ(45, 10, 0)
        bends = [XYZ(3, 14, 0), XYZ(12, 16, -7), XYZ(45, 14, 0)]
        terrain_routes.remember(100, a, b, bends)
        self.assertFalse(terrain_routes.points(100, b, a))
        self.assertEqual(terrain_routes.points(100, b, a, return_hint=True), tuple(reversed(bends)))
        self.assertFalse(terrain_routes.known(100, b, a))
        terrain_routes.remember(100, b, a, ())
        self.assertTrue(terrain_routes.known(100, b, a))
        self.assertFalse(terrain_routes.points(100, b, a, return_hint=True))
        self.assertEqual(terrain_routes.points(100, a, b), tuple(bends))

    def test_graph_validates_each_lift_independently(self):
        b = XYZ(120, 10, 0)
        with airpath.LiveQuery(self.frame, b, origin=self.node, graph=True) as q:
            for h, k in ((4, 4), (5, 13), (13, 5), (8.5, 8.5), (18, 18), (25, 25)):
                path = response([XYZ(0, 10+h, 0), XYZ(120, 10+k, 0)], status="UNKNOWN")
                self.assertEqual(q.check(replace(self.frame, airpath=q.token + " " + path)).confirmed, 0)
            for h, k in ((3, 13), (5, 12), (30, 4)):
                path = response([XYZ(0, 10+h, 0), XYZ(120, 10+k, 0)], status="UNKNOWN")
                with self.assertRaises(ValueError):
                    q.check(replace(self.frame, airpath=q.token + " " + path))

    def test_survey_uses_an_independent_cache_and_leaves_draft_alone(self):
        chart = SimpleNamespace(shape=self.shape(XYZ(12, 10, 0), XYZ(55, 10, 0)), world=100, editing=False)
        survey = TerrainSurvey()
        self.addCleanup(survey.close)
        survey.tick(chart, self.frame)
        query = survey.query
        self.assertEqual(query.kind, "FIX")
        result = response([query.start, XYZ(0, 16, 0), XYZ(5, 21, 4), XYZ(12, 16, 0), query.goal])
        self.assertTrue(survey.tick(chart, replace(self.frame, airpath=query.token + " " + result)))
        self.assertEqual(len(terrain_routes.points(100, query.start, query.goal)), 3)
        self.assertFalse(self.file.exists())
        chart.editing = True
        survey.tick(chart, self.frame)
        self.assertIsNone(survey.query)
        self.assertFalse(airpath.REQUEST.exists())

    def test_unknown_graph_is_not_a_movement_permit(self):
        b = XYZ(120, 10, 0)
        path = response([XYZ(0, 15.5, 0), XYZ(120, 15.5, 0)], status="UNKNOWN")
        with airpath.LiveQuery(self.frame, b, origin=self.node, graph=True) as q:
            plan = q.check(replace(self.frame, airpath=q.token + " " + path))
            self.assertEqual(plan.confirmed, 0)
            self.assertEqual(len(plan.prefix()), 1)
        with airpath.LiveQuery(self.frame, b) as q:
            with self.assertRaises(ValueError):
                q.check(replace(self.frame, airpath=q.token + " " + path))
            airpath.REQUEST.write_text("owned-by-next-query", "utf8")
        self.assertEqual(airpath.REQUEST.read_text(), "owned-by-next-query")
