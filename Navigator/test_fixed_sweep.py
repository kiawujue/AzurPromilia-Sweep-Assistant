"""Offline movement replay. No real keyboard, game profile or active reader."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import win32con as vk

import airpath
import route_preview
import tracker
from fixed_sweep import FixedTravel, Request, distance
from following import XYZ
from model import Frame
from test_catching import SPOT


class FixedSweepTests(TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(airpath, "SWEEP", folder / "request"))
        self.enterContext(patch.object(route_preview, "LIVE", folder / "route"))
        self.enterContext(patch.object(route_preview, "TARGET", folder / "target"))
        self.enterContext(patch("win32api.keybd_event", side_effect=AssertionError("real keyboard")))
        self.f = Frame(1, 100, 0, 0, 0, 1280, 720, "play", forward=(1, 0, 0),
                       in_battle=False, mount=0, groups_ready=True)
        self.driver = Mock(spot=SPOT, departing=False)
        self.mover = FixedTravel(self.driver, Mock(), transit=True)
        self.mover.station_state = lambda f: True
        self.events, self.requests = [], []
        self.driver.key.side_effect = lambda key: self.events.append(chr(key))
        self.driver.pause.side_effect = lambda delay: self.events.append(round(delay, 3))
        self.driver.wait.return_value = self.f

        def mount(f):
            self.events.append("mount")
            return replace(f, mount=6)

        def hold(keys=()):
            self.mover.held = set(keys)
            if ord("W") in keys:
                self.mover.used_forward = True
            self.events.append(tuple(sorted(keys)))

        self.mover.mount = mount
        self.mover.keys = hold

    def stream(self, *frames):
        it = iter(frames)

        def read(f):
            token, world, mode, *_ = airpath.SWEEP.read_text().split()
            self.requests.append((token, mode))
            x, status = next(it)
            return replace(f, seq=f.seq + 1, x=x, airpath=token + " " + status)
        self.mover.next = read

    def test_positive_cached_count_can_walk_before_target_entity_loads(self):
        # Same two nearby firefly pins as the scheduled run.
        from model import spawn_groups
        pins = list(spawn_groups().values())
        here = next(p for p in pins if p.world == 100 and p.object_id == 6101597)
        goal = next(p for p in pins if p.world == 100 and p.object_id == 6101263 and p.group_id == 5239)
        f = replace(self.f, x=here.x, y=here.y, z=here.z, scanned=True,
                    groups={goal.object_id: (goal.group_id, "1", "C")})
        read = self.mover.station_state = tracker.station_status(goal, local_only=True)
        self.assertIsNone(read(f))
        self.assertTrue(read.for_walk(f))
        self.assertIsNone(read.for_walk(replace(f,groups={goal.object_id:(5239,"0","C")})))
        self.assertIsNone(read.for_walk(replace(f,groups={})))
        self.assertFalse(tracker.station_status(goal, progress=Mock(cleared=lambda *_: True)).for_walk(f))
        self.stream((goal.x, "DONE"))
        self.mover.go(f, goal)
        self.assertEqual(self.requests[0][1], "FIXEDW")
        self.assertNotIn("mount", self.events)

    def test_cached_count_can_dismount_only_after_ground_route_is_verified(self):
        goal = replace(SPOT, x=21,y=0,z=0,world=100)
        f = replace(self.f, mount=6,scanned=True,groups={
            goal.object_id: (goal.group_id,"1"*goal.capacity,"C")})
        self.mover.station_state = tracker.station_status(goal)
        self.driver.wait.return_value = replace(f, mount=0)
        self.stream((0,"DISMOUNT"), (17,"DONE"))
        self.mover.go(f,goal)
        self.assertEqual([mode for _,mode in self.requests], ["FIXEDT","FIXEDT"])
        self.assertEqual(self.events.count("T"), 1)

    def launch_case(self, gap, *attempts):
        from travel import MountUnavailable
        self.driver.cleared_launch = replace(SPOT, world=100, x=gap, y=0, z=0)
        self.mover.mount = Mock(side_effect=[MountUnavailable("位置碰撞"), *attempts])
        self.enterContext(patch("fixed_sweep.transfer_nodes",return_value={}))
        self.enterContext(patch("fixed_sweep.recovery_node",return_value=23))
        self.driver.wait.side_effect = lambda *a, **kw: (
            replace(self.f, x=56) if self.driver.transfer.called else self.f)
        return replace(SPOT, world=100, x=60, y=0, z=0)

    def test_launch_failure_at_six_metres_transfers_directly_to_next_stop(self):
        goal = self.launch_case(6)
        self.mover.go(self.f, goal)
        self.driver.transfer.assert_called_once_with(goal, self.f, 23)
        self.mover.mount.assert_called_once()
        self.assertFalse(self.requests)
        self.assertIsNone(self.driver.cleared_launch)

    def test_outside_six_returns_on_world_route_and_retries_once(self):
        goal = self.launch_case(6.01, replace(self.f, mount=6, x=6))
        self.stream((1,"MOVE 0 0 W 0 - 0"),(6,"DONE"),(55,"DONE"))
        with patch.object(self.mover,"check_walk",return_value=None) as check:
            self.mover.go(self.f,goal)
        self.assertEqual(check.call_args.kwargs["return_goal"], XYZ(6.01,0,0))
        self.assertEqual([m for _,m in self.requests],["FIXEDW","FIXEDW","FIXEDA"])
        self.assertEqual(self.mover.mount.call_count,2)
        self.assertEqual(self.mover.mount.call_args.args[0].x,6)
        self.driver.transfer.assert_not_called()

    def test_failed_second_takeoff_transfers_without_a_third_attempt(self):
        from travel import MountUnavailable
        goal = self.launch_case(12, MountUnavailable("再次上骑失败"))
        self.stream((12,"DONE"))
        self.mover.go(self.f,goal)
        self.assertEqual(self.mover.mount.call_count,2)
        self.driver.transfer.assert_called_once_with(goal, self.f, 23)
        self.assertFalse(airpath.SWEEP.exists())

    def test_blocked_walk_back_renews_deadline_before_transfer(self):
        from travel import SectionBlocked
        goal = self.launch_case(29.3)
        self.driver.deadline = 106  # Only six seconds left to open the map and load.
        self.mover.walk_back_to_launch = Mock(side_effect=SectionBlocked("回靠步行路线不完整或受阻"))
        deadlines = []
        self.driver.transfer.side_effect = lambda *_: deadlines.append(self.driver.deadline)
        with patch("fixed_sweep.time.monotonic", return_value=100):
            self.mover.go(self.f, goal)
        self.mover.walk_back_to_launch.assert_called_once()
        self.assertEqual(deadlines, [280])

    def test_failed_double_jump_returns_to_transfer_not_mount_at_wall(self):
        from travel import RetrySegment
        goal = self.launch_case(13)
        self.stream((0,"MOVE 0 0 W 0 - 0"))
        with patch("travel.WalkWatch.check",return_value=True), patch.object(
                self.mover,"jump_obstacle",side_effect=RetrySegment("二段跳仍受阻")) as jump:
            self.mover.go(self.f,goal)
        self.assertEqual(jump.call_args.kwargs["return_goal"], XYZ(13,0,0))
        self.mover.mount.assert_called_once()
        self.driver.transfer.assert_called_once()
        self.assertFalse(airpath.SWEEP.exists())

    def test_blocked_mount_and_stalled_walk_run_two_space_taps_then_transfer(self):
        # Exercise Travel.mount, WalkWatch and the shared two-stage jump on stationary samples.
        self.f = replace(self.f, grounded=True, surface_nav=True, foot_sweep=True,
                         mount_permission="space", walk_enabled=True, top_page="pageMainCity")
        goal = self.launch_case(13)
        del self.mover.mount
        clock = [0.0]
        def tick(f):
            clock[0] += .11
            self.assertLess(clock[0], 5)
            response = ""
            if airpath.SWEEP.exists():
                token, _, mode, *_ = airpath.SWEEP.read_text().split()
                self.assertEqual(mode,"FIXEDW")
                response = token + " MOVE 0 0 W 0 - 0"
            return replace(f, seq=f.seq+1, airpath=response)
        self.mover.next = tick
        with patch("travel.time.monotonic",side_effect=lambda:clock[0]):
            self.mover.go(self.f, goal)
        self.assertEqual(self.events.count((vk.VK_SPACE,ord("W"))),2)
        self.driver.transfer.assert_called_once_with(goal, self.f, 23)
        self.assertFalse(self.mover.held)
        self.assertFalse(airpath.SWEEP.exists())

    def test_unreachable_origin_transfers_without_flying_back(self):
        goal = self.launch_case(14)
        self.stream((0,"NO_WALK"))
        self.mover.go(self.f,goal)
        self.assertEqual([m for _,m in self.requests],["FIXEDW"])
        self.mover.mount.assert_called_once()
        self.driver.transfer.assert_called_once()

    def test_late_confirmation_cancels_walk_back_and_transfer(self):
        goal = self.launch_case(12)
        self.driver.wait.side_effect = [replace(self.f, mount=6), replace(self.f, x=55)]
        self.stream((55,"DONE"))
        self.mover.go(self.f,goal)
        self.assertEqual([m for _,m in self.requests],["FIXEDA"])
        self.mover.mount.assert_called_once()
        self.driver.transfer.assert_not_called()

    def test_persistent_stall_allows_recovery_after_two_local_replans(self):
        f = replace(self.f, mount=6)
        errors = iter(("接入未完成", "未能继续前进", "接入未完成"))
        def read(prev):
            if not airpath.SWEEP.exists():
                return prev
            token = airpath.SWEEP.read_text().split()[0]
            self.requests.append(token)
            return replace(prev, seq=prev.seq+1, airpath=token + " ERR " + next(errors))
        self.mover.next = read
        from travel import FlightStalled
        with self.assertRaisesRegex(FlightStalled, "重算两次"):
            self.mover.go(f, XYZ(75,0,0))
        self.assertEqual(len(set(self.requests)), 3)
        self.driver.transfer.assert_not_called()

    def test_displacement_watch_runs_on_fixed_walking_routes(self):
        self.stream((0, "MOVE 0 0 W 0 - 0"),(30, "DONE"))
        with patch.object(self.mover,"check_walk",return_value=None) as watch:
            self.mover.go(self.f, XYZ(35,0,0))
        watch.assert_called_once()

    def test_fixed_world_until_seven_meters(self):
        self.stream((1, "WAIT"), (2, "MOVE 1 -3 W 0 - 0"), (28, "DONE"))
        self.mover.go(self.f, XYZ(35, 0, 0))
        self.assertEqual({mode for _, mode in self.requests}, {"FIXEDW"})
        self.assertEqual(len(set(self.requests)), 1)
        self.driver.turn.assert_called_once_with(1, 3)
        self.assertNotIn("mount", self.events)
        self.assertNotIn("T", self.events)
        self.assertFalse(airpath.SWEEP.exists())

    def test_far_always_air_and_stop_even_with_pending_route(self):
        self.stream((1, "MOVE 0 0 W 0 - 0"), (30, "WAIT"))
        self.mover.go(self.f, XYZ(36, 0, 0))
        self.assertEqual([m for _, m in self.requests], ["FIXEDA"] * 2)
        self.assertEqual([e for e in self.events if isinstance(e, str)], ["mount", "W", "T"])
        self.assertEqual(self.events[self.events.index("W")-2], ())

    def test_world_gap_switches_once_to_air(self):
        self.stream((0, "NO_WALK"), (15, "DONE"))
        self.mover.go(self.f, XYZ(20, 0, 0))
        self.assertEqual([m for _, m in self.requests], ["FIXEDW", "FIXEDA"])
        self.assertEqual(self.events.count("mount"), 1)
        self.assertEqual(self.events.count("T"), 1)

    def test_airborne_empty_pair_then_near_live_station(self):
        f = replace(self.f, mount=6)
        f = replace(f, scanned=True)
        self.stream((8, "MOVE 0 0 W 0 - 0"), (8, "DISMOUNT"), (12, "DONE"))
        self.mover.station_state = lambda v: None if v.seq == 1 else False
        f = self.mover.go(f, XYZ(12, 0, 0))
        self.assertTrue(self.mover.flown_past)
        f = self.mover.go(f, XYZ(15, 0, 0))
        self.assertTrue(self.mover.flown_past)
        self.assertTrue(f.mounted)
        self.assertNotIn("T", self.events)
        self.mover.station_state = lambda v: True
        self.mover.go(f, XYZ(18, 0, 0))
        self.assertEqual([m for _, m in self.requests], ["FIXEDA", "FIXEDT", "FIXEDT"])
        self.assertEqual(self.events.count("T"), 1)

    def test_live_mounted_station_validates_walk_and_keeps_path(self):
        self.stream((0, "DISMOUNT"), (3, "MOVE 0 0 W 0 - 0"), (15, "DONE"))
        self.mover.go(replace(self.f, mount=6), XYZ(20,0,0))
        self.assertEqual(len(set(self.requests)), 1)
        self.assertEqual(self.requests[0][1], "FIXEDT")
        self.assertLess(self.events.index("T"), self.events.index((ord("W"),)))

    def test_live_mounted_no_world_falls_back_without_early_dismount(self):
        self.stream((0, "NO_WALK"), (15, "DONE"))
        self.mover.go(replace(self.f, mount=6), XYZ(20,0,0))
        self.assertEqual([mode for _, mode in self.requests], ["FIXEDT", "FIXEDA"])
        self.assertEqual(self.events.count("T"), 1)
        self.assertNotIn("mount", self.events)

    def test_special_capture_requires_confirmation_but_keeps_its_arrival_policy(self):
        self.mover.station_state = None
        self.mover.walk_state = lambda v: None
        self.stream((16, "DONE"))
        self.mover.go(replace(self.f, scanned=True), XYZ(20,0,0))
        self.assertEqual([mode for _,mode in self.requests], ["FIXEDA"])
        self.assertNotIn("T", self.events)
        self.mover.walk_state = lambda v: True
        self.stream((0, "DISMOUNT"), (17, "DONE"))
        self.mover.go(replace(self.f, mount=6), XYZ(20,0,0))
        self.assertEqual([mode for _,mode in self.requests][-2:], ["FIXEDT","FIXEDT"])
        self.assertEqual(self.events.count("T"), 1)

    def test_no_walk_when_unconfirmed_on_foot(self):
        self.mover.station_state = lambda f: None
        self.stream((15, "DONE"))
        self.mover.go(replace(self.f, scanned=True), XYZ(20,0,0))
        self.assertEqual([mode for _, mode in self.requests], ["FIXEDA"])
        self.assertNotIn("T", self.events)
        self.assertFalse(self.mover.flown_past)

    def test_lost_confirmation_while_planning_stays_airborne(self):
        self.mover.station_state = lambda v: True if v.seq == 1 else None
        self.stream((0, "DISMOUNT"), (15, "DONE"))
        self.mover.go(replace(self.f, mount=6, scanned=True), XYZ(20,0,0))
        self.assertEqual([mode for _, mode in self.requests], ["FIXEDT", "FIXEDA"])
        self.assertNotIn("T", self.events)

    def test_schedule_overlay_only_changes_at_actual_type_boundary(self):
        from chests import Chest
        self.driver.mixed = Mock(enabled=True, previous_point=None)
        self.mover.station_state = None
        overlays = []
        def read(f):
            overlays.append(route_preview.LIVE.read_text("utf8"))
            token = airpath.SWEEP.read_text().split()[0]
            return replace(f, seq=f.seq+1, airpath=token + " DONE")
        self.mover.next = read
        a = replace(SPOT, world=100,x=20,y=0,z=0)
        box = Chest(100,1,"ChestSilver",20,0,0).point
        for goal in (a,replace(a,line=999),box,replace(box,kind="ChestEnemies"),a):
            self.mover.go(replace(self.f,mount=6),goal)
        self.assertEqual([s.splitlines()[2] for s in overlays],
                         ["Q normal","Q normal","Q mixed","Q normal","Q mixed"])

    def test_live_engagement_uses_foot_cylinder(self):
        from fixed_sweep import inside_kibo
        for x,y,expected in ((7,10,True),(7.01,5,False),(0,10.01,False),(7,-2,True),
                             (0,-2.01,False),(7.01,-2,False),(0,0,True)):
            f = replace(self.f, mount=6, mount_feet=(x,y,SPOT.z))
            self.assertEqual(inside_kibo(f, SPOT), expected)
        f = replace(self.f, mount=6, mount_feet=(6,10,SPOT.z))
        self.mover.go(f, SPOT)
        self.assertEqual(self.events.count("T"), 1)
        self.assertFalse(airpath.SWEEP.exists())

    def test_height_counts_and_entry_uses_hero_feet(self):
        f = replace(self.f, mount=6, y=9, mount_feet=(0, 7, 0))
        self.assertEqual(distance(f, XYZ(0, 0, 0)), 7)
        self.mover.go(f, XYZ(0, 1, 0))
        self.assertEqual(self.events.count("T"), 1)
        self.assertFalse(airpath.SWEEP.exists())

    def test_path_test_confirms_ground_then_dismounts_before_moving(self):
        self.mover.route_test = True
        self.mover.station_state = None
        self.mover.test_origin = XYZ(0, 0, 0)
        self.stream((0, "WAIT"), (0, "DISMOUNT"), (1, "MOVE 0 0 W 0 - 0"), (35, "DONE"))
        result = self.mover.go(replace(self.f, mount=6, y=3.2), XYZ(35, 0, 0))
        self.assertFalse(result.mounted)
        self.assertEqual(len(set(self.requests)), 1)
        self.assertEqual(self.requests[0][1], "FIXEDT")
        self.assertEqual(self.events.count("T"), 1)
        self.assertLess(self.events.index("T"), self.events.index((ord("W"),)))
        self.assertNotIn("mount", self.events)

    def test_path_test_missing_world_stays_on_mount_for_air(self):
        self.mover.route_test = True
        self.mover.station_state = None
        self.stream((0, "NO_WALK"), (15, "DONE"))
        self.mover.go(replace(self.f, mount=6), XYZ(15, 0, 0))
        self.assertEqual([mode for token,mode in self.requests], ["FIXEDT", "FIXEDA"])
        self.assertNotIn("T", self.events)

    def test_unconfirmed_group_never_dismounts(self):
        f = replace(self.f, mount=6, world=SPOT.world, groups_ready=False)
        self.mover.station_state = tracker.station_status(SPOT)
        self.mover.go(f, XYZ(0, 0, 0))
        self.assertFalse(self.mover.flown_past)
        self.assertNotIn("T", self.events)

    def test_pose_only_departure_waits_for_confirmed_walk(self):
        self.mover.station_state = lambda v: True if v.scanned else None
        self.driver.wait.return_value = replace(self.f, seq=2, scanned=True)
        self.stream((4, "MOVE 0 0 W 0 - 0"), (14, "DONE"))
        self.mover.go(self.f, XYZ(20,0,0))
        self.assertEqual([mode for _,mode in self.requests], ["FIXEDW", "FIXEDW"])
        self.assertNotIn("mount", self.events)

    def test_empty_before_handoff_does_not_move_or_change_origin(self):
        self.driver.mixed = Mock(enabled=True, previous_point=SPOT)
        self.mover.station_state = lambda v: v.seq == 1
        self.stream((0, "DISMOUNT"))
        self.mover.go(replace(self.f, mount=6),replace(SPOT,world=100,x=25,y=0,z=0))
        self.assertTrue(self.mover.flown_past)
        self.assertIs(self.driver.mixed.previous_point, SPOT)
        self.assertNotIn("T", self.events)
        self.assertNotIn((ord("W"),), self.events)

    def test_mixed_empty_host_still_has_live_child(self):
        host = replace(SPOT, line=10)
        child = replace(SPOT, line=11, object_id=SPOT.object_id + 1)
        mixed = object.__new__(tracker.MixedSweep)
        mixed.config = {"chains": {"10": {"before": [[10, "host"]], "after": [[11, "child"]],
                                           "departures": []}}}
        mixed.attempted = set()
        mixed.by_line = {11: (child, None, None)}
        mixed.regular_stop = Mock(return_value=tracker.Stop("奇波扫荡", child, 11, None, False))
        f = replace(self.f, world=child.world, groups={
            host.object_id: (host.group_id, "0" * host.capacity, "L"),
            child.object_id: (child.group_id, "1" * child.capacity, "L")})
        self.assertTrue(mixed.pending_chain([host], f))
        f.groups[child.object_id] = (child.group_id, "0" * child.capacity, "L")
        self.assertFalse(mixed.pending_chain([host], f))

    def test_capture_keeps_mount_instead_of_short_walk_or_radius_dismount(self):
        self.mover.keep_for_capture = True
        f = replace(self.f, mount=6)
        self.stream((14, "DONE"))
        self.assertTrue(self.mover.go(f, XYZ(20, 0, 0)).mounted)
        self.mover.walk_state, self.mover.station_state = self.mover.station_state, None
        self.stream((17, "DONE"))
        self.assertTrue(self.mover.go(f, XYZ(20, 0, 0)).mounted)
        self.assertEqual([m for _, m in self.requests], ["FIXEDA", "FIXEDA"])
        self.assertNotIn("T", self.events)

    def test_capture_does_not_override_empty_station(self):
        self.mover.keep_for_capture = True
        self.mover.station_state = lambda f: False
        self.assertTrue(self.mover.go(replace(self.f, mount=6), XYZ(6, 0, 0)).mounted)
        self.assertTrue(self.mover.flown_past)
        self.assertNotIn("T", self.events)

    def test_failed_connector_does_not_rebuild_or_discard_preview(self):
        import path_cache
        from travel import SectionBlocked
        self.mover.cache_route = self.mover.keep_for_capture = True
        origin = self.mover.cache_origin = replace(SPOT, kind="固定", x=3, y=0, z=0)
        goal = replace(origin, x=20)
        name = path_cache.preview_name((100, True, (), None, "3.000 0.000 0.000 20.000 0.000 0.000"))
        path_cache.store(100, 0, [(name, "air", "3 3.2 0 20 3.2 0")])
        f = replace(self.f, mount=6)
        self.stream((0, "ERR join"))
        with self.assertRaisesRegex(SectionBlocked, "接入"):
            self.mover.go(f, goal)
        self.assertEqual(len(self.requests), 1)
        req = Request(f, goal, 7, (), cache=True, anchor=origin)
        self.assertIn(" | J 3.000 3.200", airpath.SWEEP.read_text())
        req.close()
        self.stream((0, "MOVE 0 0 Space 0 - 0 JOIN"), (4, "MOVE 0 0 W 0 - 0 JOIN"), (13, "DONE"))
        self.assertTrue(self.mover.go(f, goal).mounted)
        self.assertEqual(len(set(self.requests[1:])), 1)
        self.assertIn((vk.VK_SPACE,), self.events)
        self.assertEqual(sum("主动接线" in call.args[0] for call in self.mover.log.call_args_list), 1)
        self.assertNotIn("T", self.events)

    def test_cache_completed_air_and_walk_then_replan_a_rejected_route_once(self):
        self.mover.cache_route = True
        self.mover.keep_for_capture = True
        for mount, end in ((6, 3.2), (0, 0)):
            goal = replace(SPOT, kind="固定", x=20, y=0, z=0)
            f = replace(self.f, mount=mount)
            sample = f"0 0 0 9 {end} 0 20 {end} 0"
            self.stream((1, "MOVE 0 0 W 0 - 0 | "+sample), (15, "DONE"))
            self.mover.go(f, goal)
            req = Request(f, goal, 7, (), cache=True)
            self.assertIn(" | 0.000 0.000 0.000 9.000", airpath.SWEEP.read_text())
            req.close()
            self.stream((0, "ERR cache"), (1, "MOVE 0 0 W 0 - 0 | "+sample.replace("9 ", "8 ")), (15, "DONE"))
            self.mover.go(f, goal)
            req = Request(f, goal, 7, (), cache=True)
            self.assertIn("8.000", req.leg.hit)
            req.close()
        self.assertNotIn("T", self.events)

    def test_scheduler_reuses_mixed_flight_and_excludes_dynamic_endpoints(self):
        from itertools import product
        from task_paths import Link
        mix = self.driver.mixed = object.__new__(tracker.MixedSweep)
        mix.config, mix.by_line = {}, {}
        mix.insert = Mock(return_value=self.f)
        mix.empty_before_departure = Mock(return_value=False)
        self.enterContext(patch.object(tracker, "zones_for", return_value=()))
        self.enterContext(patch.object(tracker, "capture_settings", return_value=[]))
        self.enterContext(patch.object(tracker, "station_status", return_value=lambda f: True))
        self.enterContext(patch.object(tracker, "log"))
        self.driver.capture_only = False
        start = replace(self.f, mount=6)
        self.driver.wait.return_value = start
        self.enterContext(patch.object(FixedTravel, "dismount", return_value=self.f))
        fixed = ("固定", "精英BOSS")
        for src, dest in product((*fixed, "日常BOSS"), repeat=2):
            a = replace(SPOT, kind=src, x=0, y=0, z=0)
            b = replace(SPOT, kind=dest, x=60, y=0, z=0)
            stop = tracker.Stop("奇波扫荡" if dest == "固定" else "BOSS 扫荡", b, 2, None, False)
            link = Link("mixed", stop, [a,b], None, True)
            seen = []
            def next_frame(mover, f):
                text = airpath.SWEEP.read_text()
                token = text.split()[0]
                if f.seq == 1:
                    seen.append(text.partition(" | ")[2])
                    reply = " MOVE 0 0 - 0 - 0"
                    if seen[-1] == "-":
                        reply += " | 0 0 0 60 3.2 0"
                    return replace(f, seq=2, x=1, airpath=token+reply)
                return replace(f, seq=3, x=55, airpath=token+" DONE")
            with patch.object(FixedTravel, "next", next_frame):
                for _ in range(2):
                    mix.previous_point, mix.previous_dynamic = a, src == "日常BOSS"
                    mix.attempted = set()
                    mix.fly_links(self.mover, start, [link], None, False)
            if src in fixed and dest in fixed:
                self.assertIn("60.000", seen[-1], (src,dest))
            else:
                self.assertEqual(seen, ["", ""], (src,dest))

    def test_live_mask_at_six_meters_without_capture_still_dismounts(self):
        f = replace(self.f, world=SPOT.world, mount=6,
                    groups={SPOT.object_id: (SPOT.group_id, "1" * SPOT.capacity, "L")})
        self.mover.station_state = tracker.station_status(SPOT)
        self.mover.capture_check = Mock(side_effect=AssertionError("late handoff"))
        self.mover.go(f, XYZ(6, 0, 0))
        self.assertEqual(self.events.count("T"), 1)
        self.assertFalse(airpath.SWEEP.exists())

    def test_unknown_and_cleared_are_distinct(self):
        read = tracker.station_status(SPOT, local_only=True)
        f = replace(self.f, world=SPOT.world, groups={})
        self.assertIsNone(read(f))
        f.groups[SPOT.object_id] = (SPOT.group_id, "0" * SPOT.capacity, "C")
        self.assertIsNone(read(f))
        f.groups[SPOT.object_id] = (SPOT.group_id, "0" * SPOT.capacity, "L")
        self.assertIs(read(f), False)

    def test_timed_adjust_preserves_w_and_vertical_is_held(self):
        self.mover.intent("MOVE 0 0 W,LeftCtrl 45 W 0".split())
        self.assertEqual(self.events, [(vk.VK_CONTROL, 87), .045, (87,)])
        self.mover.intent("MOVE 0 0 Space 0 - 1".split())
        self.assertEqual(self.events[-1], (vk.VK_SPACE,))
        self.assertEqual(self.events.count("W"), 1)

    def test_chest_label_uses_map_number_without_active_suffix(self):
        from chests import Chest
        for kind, title in (("ChestSilver", "日常宝箱1"), ("ChestEnemies", "宝箱怪1")):
            goal = Chest(100, 988, kind, 20, 0, 0).point
            request = Request(self.f, goal, 4, (), chest_number=1)
            self.assertIn(f"M fixed:end H {route_preview.xyz(goal)} {title}", request.overlay)
            self.assertEqual(route_preview.TARGET.read_text(), "-")
            request.close()

    def test_active_station_shape_and_pickup_handoff(self):
        from fixed_sweep import landing_preview
        from chests import Chest
        from eggs import Egg
        f = replace(self.f,mount=6)
        goal = XYZ(25,17,-3)
        station = Request(f,goal,7,(),mixed=True)
        self.assertIn("G fixed\nQ mixed\n",station.overlay)
        self.assertIn("Z C 25.000 17.000 -3.000 7 10",station.overlay)
        station.close()
        for box in (Egg(100,7,"EggPlain",25,17,-3), Chest(100,7,"ChestEnemies",25,17,-3),
                    Chest(100,7,"ChestSilver",25,17,-3)):
            request = Request(f,box.point,4,(),chest_number=1)
            radius = 1.8 if isinstance(box, Egg) else 2
            zone = f"Z C 25.000 17.000 -3.000 {radius} 5"
            if box.kind == "ChestEnemies":
                zone += " 0.8"
                self.assertIn(zone, route_preview.nearby_zones("100", [box.point]))
            self.assertEqual(zone in request.overlay,box.kind!="ChestSilver")
            request.close()
            with landing_preview(box,1):
                if box.kind=="ChestSilver":
                    self.assertFalse(route_preview.LIVE.exists())
                else:
                    self.assertIn(zone, route_preview.LIVE.read_text("utf8"))
            self.assertFalse(route_preview.LIVE.exists())

    def test_late_response_ignored_and_other_request_not_erased(self):
        first = Request(self.f, XYZ(25, 0, 0), 6, ())
        second = Request(self.f, XYZ(31, 0, 0), 6, ())
        f = replace(self.f, airpath=first.token + " DONE")
        self.assertEqual(second.read(f), ["WAIT"])
        first.close()
        self.assertTrue(airpath.SWEEP.read_text().startswith(second.token))
        second.close()
