"""Offline arrival planning for one spawn group occupying multiple locations."""

from dataclasses import replace
from unittest import TestCase

import catch_rules
import model
import tracker


def options(rarity):
    return catch_rules.active([catch_rules.Rule(((500518, rarity),), enabled=True)])


def view(spot, mask="1111", codes="0050", near=0):
    pos = spot.sites[near]
    return model.Frame(
        1,
        spot.world,
        pos.x,
        pos.y,
        pos.z,
        1920,
        1080,
        "play",
        scene=spot.world,
        groups_ready=True,
        groups={spot.object_id: (spot.group_id, mask, "L")},
        rarities={spot.object_id: codes},
    )


class SpreadSiteTests(TestCase):
    @classmethod
    def setUpClass(cls):
        groups = {
            (s.object_id, s.group_id): s for s in model.spawn_groups().values() if s.world == 101
        }
        cls.spread = groups[6100086, 6320]
        cls.close = groups[6100064, 6314]

    def assert_parts(self, parts, expected):
        self.assertIsInstance(parts, list)
        self.assertEqual([sorted(p.slot for p in part.sites) for part in parts], expected)
        for part in parts:
            self.assertIsInstance(part, model.Spot)
            for p in part.sites:
                self.assertEqual(p, self.spread.sites[p.slot])

    def assert_unchanged(self, spot, frame, rules):
        parts = tracker.station_parts(spot, frame, rules)
        self.assertEqual(parts, [spot])
        # run_sweep detects local detours by identity.
        self.assertIs(parts[0], spot)

    def test_rare_catch_precedes_nearby_group_and_anchors_on_exact_member(self):
        spot = self.spread
        f = view(spot)
        target = spot.sites[2]
        self.assertGreater(target.dist(f), 55)
        for rules in (options(5), options(0) | options(5)):
            with self.subTest(rules=rules):
                parts = tracker.station_parts(spot, f, rules)
                self.assert_parts(parts, [[2, 3], [0, 1]])
                anchor = parts[0]
                self.assertEqual((anchor.x, anchor.y, anchor.z), (target.x, target.y, target.z))
                self.assertEqual(model.site_count(anchor, f), 2)

    def test_distance_order_without_a_matching_rule(self):
        for near, expected in [(0, [[0, 1], [2, 3]]), (3, [[2, 3], [0, 1]])]:
            for rules in ({}, options(2)):
                with self.subTest(near=near, rules=rules):
                    f = view(self.spread, near=near)
                    self.assert_parts(tracker.station_parts(self.spread, f, rules), expected)

    def test_filtered_members_and_unrefreshed_slots_cannot_rejoin_the_route(self):
        spot = self.spread
        subset = replace(spot, members=spot.sites[:3])
        f = view(spot, mask="1011")
        self.assert_parts(tracker.station_parts(subset, f, options(5)), [[2], [0]])
        self.assert_parts(tracker.station_parts(spot, view(spot, mask="0011"), {}), [[2, 3]])
        by_name = model.encounter(spot, 500516, [])
        self.assert_parts(tracker.station_parts(by_name, view(spot), {}), [[1], [2]])

    def test_dead_rare_slot_has_no_priority(self):
        f = view(self.spread, mask="1101")
        self.assert_parts(tracker.station_parts(self.spread, f, options(5)), [[0, 1], [3]])

    def test_unknown_or_empty_group_keeps_original_stop(self):
        s = self.spread
        f = view(s)
        for frame in (
            view(s, mask="0000"),
            view(s, mask="????"),
            view(s, mask="11?1"),
            replace(f, groups={}),
            replace(f, groups_ready=False),
            replace(f, world=100, scene=100),
        ):
            with self.subTest(world=frame.world, ready=frame.groups_ready, groups=frame.groups):
                self.assert_unchanged(s, frame, options(5))

    def test_no_approach_to_uncertain_member_coordinates(self):
        s = self.spread
        for uncertain in (replace(s.sites[2], exact=False), replace(s.sites[2], y=None)):
            spot = replace(s, members=(*s.sites[:2], uncertain, s.sites[3]))
            self.assert_unchanged(spot, view(spot), options(5))

    def test_nearby_group_and_lock_range_boundary_are_unchanged(self):
        s = self.close
        self.assert_unchanged(s, view(s, "11", "00"), {})
        boundary = replace(
            s,
            members=tuple(
                replace(p, x=s.x + dx, y=s.y, z=s.z) for p, dx in zip(s.sites, (-12, 12))
            ),
        )
        self.assert_unchanged(boundary, view(boundary, "11", "05"), options(5))
