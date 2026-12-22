"""Pure geometry tests for a single leg, independent of the game or Qt."""

import math
from dataclasses import replace
from itertools import pairwise
from pathlib import Path as File
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import boss_avoid
import model
import route_book as book
import sweep
from boss_avoid import Blocked, Zone, contains, crosses, detour, distance
from following import XYZ, Path
from routes import Point, Route


class BossAvoidTests(TestCase):
    area = Zone(0, 100, 0, radius=30, height=25, name="首领甲")

    def assert_safe(self, route, zones):
        for p, q in pairwise(route):
            for z in zones:
                self.assertFalse(crosses(p, q, z), (p, q, z))

    def test_both_distant_and_high_paths_keep_original_coordinates(self):
        z = self.area
        for y, offset in [(100, 50), (125, 0), (200, -10), (100, 30)]:
            a, b = XYZ(-80, y, offset), XYZ(80, y, offset)
            self.assertEqual(detour([a, b], [z]), [a, b])
            self.assertEqual(distance(a, b, [z]), 160)
        self.assertTrue(contains((0, 124, 0), z))
        self.assertFalse(contains((0, 125, 0), z))

    def test_single_boss_uses_shorter_arc_for_preview_and_execution(self):
        a, b = XYZ(-80, 100, -8), XYZ(80, 105, -8)
        zones = [self.area, Zone(500, 300, 100)]
        with patch("boss_avoid._search", side_effect=AssertionError):
            path = detour([a, b], zones)
            cost = distance(a, b, zones)
        self.assertGreater(len(path), 2)
        self.assertEqual(path[0], a)
        self.assertEqual(path[-1], b)
        self.assertTrue(all(p.z < -8 for p in path[1:-1]))
        self.assertTrue(all(p.y <= q.y for p, q in pairwise(path)))
        self.assert_safe(path, zones)
        self.assert_safe(Path(path).points, zones)
        self.assertGreater(cost, a.distance(b))
        self.assertLess(cost, 170)
        self.assertAlmostEqual(cost, sum(p.distance(q) for p, q in pairwise(path)))

    def test_side_boss_blocks_original_preferred_detour(self):
        a, b = XYZ(-70, 100, 5), XYZ(70, 100, 5)
        side = Zone(0, 100, 40)
        first = detour([a, b], [self.area])
        self.assertFalse(crosses(a, b, side))
        self.assertTrue(any(crosses(p, q, side) for p, q in pairwise(first)))
        path = detour([a, b], [self.area, side])
        self.assertTrue(all(p.z < 0 for p in path[1:-1]))
        self.assert_safe(path, [self.area, side])

    def test_adjacent_and_overlapping_circles_have_one_clear_passage(self):
        zones = [self.area, Zone(40, 100, 0), Zone(115, 100, -2)]
        path = detour([(-80, 102, 0), (185, 100, 4)], zones)
        self.assert_safe(path, zones)
        self.assert_safe(Path(path).points, zones)
        self.assertTrue(all(p.x < q.x for p, q in pairwise(path)))
        self.assertLess(sum(p.distance(q) for p, q in pairwise(path)), 286)

    def test_descending_too_soon_and_ascending_too_late(self):
        high, low = XYZ(-60, 156, 0), XYZ(60, 100, 0)
        # Above the boss at the centre, below the threshold near the far rim.
        for a, b in [(high, low), (low, high)]:
            self.assertTrue(crosses(a, b, self.area))
            path = detour([a, b], [self.area])
            self.assert_safe(path, [self.area])
            self.assertEqual([p.z for p in path], [0, 0, 0])
            self.assertLessEqual(max(p.y for p in path), high.y)
        direct = [XYZ(-60, 201, 0), low]
        self.assertEqual(detour(direct, [self.area]), direct)

    def test_vertical_and_low_destination(self):
        above = (0, 135, 0)
        inside = (0, 95, 0)
        self.assertTrue(crosses(above, inside, self.area))
        self.assertFalse(crosses(above, (0, 130, 0), self.area))
        for points in [[above, inside], [inside]]:
            with self.assertRaisesRegex(Blocked, "首领甲"):
                detour(points, [self.area])
        self.assertEqual(distance(above, inside, [self.area]), math.inf)
        self.assertEqual(distance(inside, above, [self.area]), 40)
        path = detour([above, (70, 100, 0)], [self.area])
        self.assertGreaterEqual(path[1].x, 30)
        self.assertGreaterEqual(path[1].y, 125)
        self.assert_safe(path, [self.area])

    def test_transfer_inside_escapes_without_approaching_boss(self):
        landing = SimpleNamespace(x=-20, y=100, z=0)
        self.assertEqual(distance(landing, (-80, 100, 0), [self.area]), 60)
        path = detour([landing, (80, 100, 0)], [self.area])
        self.assertLessEqual(path[1].x, landing.x)
        self.assertFalse(contains(path[1], self.area))
        self.assert_safe(path[1:], [self.area])

    def test_escape_between_two_bosses(self):
        zones = [Zone(-12, 0, 0, radius=30), Zone(12, 0, 0, radius=30)]
        path = detour([(0, 0, 0), (100, 0, 0)], zones)
        self.assertAlmostEqual(path[1].x, 0)
        self.assertGreater(abs(path[1].z), 27)
        self.assert_safe(path[1:], zones)

    def test_curve_keeps_safe_anchors_and_source_data(self):
        data = [(-120, 100, 30), (-60, 100, 10), (0, 110, 10), (60, 105, 10), (80, 105, 0)]
        original = data.copy()
        route = detour(data, iter([self.area]))
        self.assertEqual(data, original)
        self.assertEqual(route[:2], [XYZ(*p) for p in data[:2]])
        self.assertEqual(route[-2:], [XYZ(*p) for p in data[-2:]])
        self.assert_safe(route, [self.area])
        self.assertEqual(detour(data, []), [XYZ(*p) for p in data])
        self.assertEqual(detour([], [self.area]), [])

    def test_invalid_position_never_becomes_an_air_shortcut(self):
        for y in [None, math.nan, math.inf]:
            self.assertEqual(distance((0, y, 0), (80, 10, 5), [self.area]), math.inf)
            with self.assertRaises(Blocked):
                detour([(0, y, 0), (80, 10, 5)], [self.area])
        with self.assertRaises(ValueError):
            Zone(0, 0, 0, -1)

    def test_real_boss_centres_and_nearby_spawns_on_both_maps(self):
        from region_bosses import boss_for

        spots = list(model.spawn_groups().values())
        for world, obj in [(100, 4500091), (101, 4500006)]:
            zones = boss_avoid.zones_for(world)
            bosses = [s for s in spots if s.world == world and boss_for(s)]
            self.assertTrue(bosses)
            self.assertTrue(all(boss_avoid.unsafe(s) for s in bosses))
            self.assertEqual(sweep.system_path(bosses, {}, avoid_boss=True), [])
            nearby = next(s for s in spots if s.world == world and s.object_id == obj)
            self.assertIsNone(boss_for(nearby))
            self.assertEqual(boss_avoid.unsafe(nearby), world == 100)
            high = replace(nearby, y=max(z.top for z in zones) + 10)
            self.assertFalse(boss_avoid.unsafe(high))

    def test_each_evolution_stage_exempts_only_its_own_boss(self):
        from region_bosses import REGION_BOSSES

        for boss in REGION_BOSSES.values():
            zones = boss_avoid.zones_for(boss.world)
            self.assertTrue(boss_avoid.unsafe(boss))
            self.assertEqual(boss_avoid.zones_for(boss.world, -1), zones)
            if not boss.pet:
                self.assertTrue(boss_avoid.unsafe(boss, 500057))
                continue
            for pet in model.FORMS[boss.pet]["chain"]:
                with self.subTest(boss=boss.id, pet=pet):
                    self.assertFalse(boss_avoid.unsafe(boss, pet))
                    self.assertEqual(
                        boss_avoid.zones_for(boss.world, pet),
                        tuple(z for z in zones if z.name != boss.name),
                    )
            self.assertTrue(boss_avoid.unsafe(boss))

    def test_same_family_stop_inside_arena_and_unrelated_stop(self):
        spots = list(model.spawn_groups().values())
        related = next(s for s in spots if s.world == 100 and s.object_id == 4500091)
        unrelated = next(s for s in spots if s.world == 101 and s.object_id == 4500006)
        # The real frog is 23 m away and now outside the avoidance radius.
        self.assertFalse(boss_avoid.unsafe(unrelated))
        zone = min(boss_avoid.zones_for(101), key=unrelated.dist)
        unrelated = replace(unrelated, x=zone.x + 10, y=zone.y, z=zone.z)
        self.assertTrue(boss_avoid.unsafe(related))
        self.assertFalse(boss_avoid.unsafe(related, related.pet))
        self.assertTrue(boss_avoid.unsafe(unrelated, unrelated.pet))
        legs = sweep.system_path([related], avoid_boss=True)
        self.assertEqual([leg.spot for leg in legs], [related])
        self.assertFalse(sweep.system_path([related], avoid_boss=True, include_boss=False))
        self.assertTrue(sweep.system_path([related], avoid_boss=False, include_boss=False))
        self.assertFalse(sweep.system_path([unrelated], avoid_boss=True))

    def test_transfer_costs_apply_exemption_only_for_one_family(self):
        boss = model.BOSSES[1001002]
        a = model.Spot(100, 500057, "猪古力", "w", 1, boss.x - 40, boss.y, boss.z)
        b = replace(a, line=2, pet=boss.pet, x=boss.x + 40)
        nodes = {1: model.Node(1, 0, b.x, b.y, b.z + 58, "传送点")}

        def warps(second, include_boss=True):
            legs = sweep.plan(
                None,
                [a, second],
                preview_nodes=nodes,
                fixed_order=True,
                avoid_boss=True,
                include_boss=include_boss,
            )
            return [leg.node for leg in legs]

        self.assertEqual(warps(b), [1, None])
        self.assertEqual(warps(b, include_boss=False), [1, 1])
        self.assertEqual(warps(replace(b, pet=500001)), [1, 1])


class AvoidPlanningTests(TestCase):
    def setUp(self):
        self.zone = Zone(0, 100, 0, radius=30)
        self.enterContext(patch.object(boss_avoid, "zones_for", return_value=(self.zone,)))
        self.target = model.Spot(100, 500001, "test", "w", 1, 40, 100, 0, object_id=1, group_id=1)
        self.low = replace(self.target, line=2, x=0, object_id=2)
        self.first = model.Node(1, 0, -40, 100, 0, "近")
        self.second = model.Node(2, 0, 40, 100, 90, "远")
        self.nodes = {1: self.first, 2: self.second}

    def test_longer_straight_line_can_be_shorter_after_avoidance(self):
        self.assertEqual(sweep.system_path([self.target], self.nodes)[0].node, 1)
        safe = sweep.system_path([self.target], self.nodes, avoid_boss=True)
        self.assertEqual(safe[0].node, 2)
        self.assertAlmostEqual(safe[0].seconds, (90 + sweep.TRANSFER_MARGIN) / sweep.CRUISE_SPEED)

    def test_warp_comparison_uses_detour_between_stations(self):
        start = replace(self.target, x=-40, line=3, object_id=3)
        nodes = {2: replace(self.second, z=65)}
        route = [start, self.target]
        default = sweep.plan(None, route, preview_nodes=nodes, fixed_order=True)
        self.assertEqual([leg.node for leg in default], [2, None])
        safe = sweep.plan(None, route, preview_nodes=nodes, fixed_order=True, avoid_boss=True)
        self.assertEqual([leg.node for leg in safe], [2, 2])
        airborne = [replace(s, y=140) for s in route]
        high = sweep.plan(None, airborne, preview_nodes=nodes, fixed_order=True, avoid_boss=True)
        self.assertEqual([leg.node for leg in high], [2, None])

    def test_recording_duration_changes_without_writing_back(self):
        points = [Point(-40, 100, 0, True), Point(0, 100, 0, True), Point(40, 100, 0, True)]
        recording = Route(1, points.copy())
        frame = SimpleNamespace(nodes=self.nodes)
        plain = sweep.plan(frame, [self.target], recordings={1: recording})[0]
        safe = sweep.plan(frame, [self.target], recordings={1: recording}, avoid_boss=True)[0]
        self.assertGreater(safe.seconds, plain.seconds)
        self.assertIs(safe.recording, recording)
        self.assertEqual(recording.points, points)

    def test_cache_and_manual_ignores_stay_independent(self):
        tmp = File(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(book, "CACHE", tmp / "plans"))
        self.enterContext(patch.object(book, "transfer_nodes", return_value=self.nodes))
        self.enterContext(patch.object(book, "ignore_file", return_value=tmp / "manual.json"))
        catalog = {1: self.target, 2: self.low}
        original, _ = book.prepare(catalog, None, worlds=[100])
        avoided, _ = book.prepare(catalog, None, worlds=[100], existing=original, avoid_boss=True)
        with patch.object(sweep, "system_path", side_effect=AssertionError("cache miss")):
            restored, _ = book.prepare(catalog, None, worlds=[100], existing=avoided)
            warm, _ = book.prepare(catalog, None, worlds=[100], avoid_boss=True)
        self.assertEqual(restored, original)
        self.assertEqual(warm, avoided)
        for mode in (book.NAME, book.FAMILY):
            entry = next(iter(avoided[100, mode].values()))
            self.assertEqual(entry.spots, list(catalog.values()))
            self.assertEqual(entry.ignored, set())
            self.assertEqual([leg.spot for leg in entry.legs], [self.target])
            self.assertEqual(len(next(iter(original[100, mode].values())).legs), 2)
        manual = {self.target.line}
        disabled = book.compute(list(catalog.values()), None, manual, self.nodes, avoid_boss=True)
        self.assertEqual(disabled.legs, [])
        self.assertEqual(manual, {self.target.line})
        self.assertFalse((tmp / "manual.json").exists())

    def test_cache_depends_on_zone_size_and_landing_coordinates(self):
        tmp = File(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(book, "CACHE", tmp))
        first = book.compute([self.target], None, set(), self.nodes, avoid_boss=True)
        with patch.object(boss_avoid, "zones_for", return_value=(replace(self.zone, radius=8),)):
            narrow = book.compute([self.target], None, set(), self.nodes, avoid_boss=True)
        moved = self.nodes | {1: replace(self.first, x=35)}
        near = book.compute([self.target], None, set(), moved, avoid_boss=True)
        self.assertEqual(len({first.key, narrow.key, near.key}), 3)
        self.assertEqual([e.legs[0].node for e in (first, narrow, near)], [2, 1, 1])
