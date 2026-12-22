"""Offline checks for the two Region Bosses overlays and spawn matching."""

import json
from collections import Counter
from dataclasses import replace
from unittest import TestCase

from model import BASE, BOSSES, spawn_groups, waypoints
from region_bosses import REGION_BOSSES, boss_for, get_icon


class RegionBossTests(TestCase):
    def test_all_markers_have_one_group_and_icon(self):
        rows = json.loads((BASE / "groups.json").read_text("utf8"))
        expected = {
            (w, obj, gid): (x, y, z, pets[0])
            for w, obj, gid, kind, x, y, z, _, pets in rows
            if kind == 99013 and w in (100, 101)
        }
        actual = {}
        for boss in REGION_BOSSES.values():
            self.assertFalse(get_icon(boss).isNull())
            actual[boss.world, boss.object_id, boss.group_id] = boss.x, boss.y, boss.z, boss.pet
        self.assertEqual(actual, expected)
        self.assertEqual(Counter(b.world for b in REGION_BOSSES.values()), {100: 15, 101: 12})

    def test_original_teleports_remain_the_only_warp_ids(self):
        self.assertEqual({k for k in REGION_BOSSES if k > 0}, set(BOSSES))
        for k, pin in BOSSES.items():
            self.assertEqual(REGION_BOSSES[k].wiki, pin.wiki)
            self.assertEqual(REGION_BOSSES[k].world, pin.world)
        for nodes in waypoints().values():
            self.assertFalse(nodes.keys() & (REGION_BOSSES.keys() - BOSSES.keys()))

    def test_same_form_nearby_is_not_a_boss(self):
        spots = list(spawn_groups().values())
        matched = [s for s in spots if boss_for(s)]
        self.assertEqual(len(matched), 26)
        self.assertEqual(
            {boss_for(s).id for s in matched}, {b.id for b in REGION_BOSSES.values() if b.pet}
        )
        spot = next(s for s in matched if s.pet == 500024)
        self.assertTrue(
            any(s.world == spot.world and s.pet == spot.pet and not boss_for(s) for s in spots)
        )
        self.assertIsNone(boss_for(replace(spot, object_id=99999)))
        self.assertIsNone(boss_for(replace(spot, group_id=99999)))
        self.assertIsNone(boss_for(replace(spot, world=101)))
        self.assertIsNone(boss_for(replace(spot, pet=500053)))
        wiki = replace(spot, object_id=0, group_id=0, y=None, x=spot.x + 0.15)
        self.assertEqual(boss_for(wiki), boss_for(spot))
        self.assertIsNone(boss_for(replace(wiki, x=spot.x + 1)))
