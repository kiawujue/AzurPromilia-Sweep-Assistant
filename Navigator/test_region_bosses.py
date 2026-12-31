"""Offline checks for the two Region Bosses overlays and spawn matching."""

import json
from collections import Counter
from dataclasses import replace
from unittest import TestCase

from model import BASE, BOSSES, BOSS_LANDINGS, BOSS_MAP_PINS, spawn_groups, waypoints
from region_bosses import REGION_BOSSES, boss_for, get_icon


class RegionBossTests(TestCase):
    def test_daily_heads_refresh_with_family_policy_and_no_static_teleports(self):
        import model
        from boss_avoid import zones_for
        from unittest.mock import patch
        with patch.dict(model.DAILY_BOSSES, {}, clear=True):
            base = zones_for(100,500053)
            frame = "1\nP\t100\t1\t2\t3\t1920\t1080\tplay\nDAILY_HEADS\t{}\nGROUPS\t100\t0\nEND\t100"
            f = model.parse(frame.format("10001218,9107,500053,-366.6,131.24,-115.4;10001219,9105,0,2,3,4"))
            first, second = model.DAILY_BOSSES[100]
            self.assertEqual((first.name,second.name),("钻山蜥","未知气息·头目"))
            self.assertEqual(len(zones_for(100,500053)),len(base)+1)
            self.assertIn(first.name, [z.name for z in zones_for(100)])
            spot, = model.daily_spots().values()
            self.assertEqual(model.target(spot.line),spot)
            self.assertEqual(boss_for(spot),first)
            self.assertEqual(model.site_count(spot,f),1)
            from boss_settings import Policy
            self.assertTrue(Policy(include=False).blocked(spot))
            self.assertFalse(Policy(include=True,avoid=True).blocked(spot))
            self.assertNotIn(first.id, model.transfer_nodes(100))
            self.assertFalse(get_icon(first).isNull())
            self.assertEqual(model.site_count(spot, model.parse(frame.format("-"))),0)
            self.assertFalse(model.daily_spots())
            self.assertEqual(zones_for(100,500053),base)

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

    def test_teleport_markers_and_measured_arrivals(self):
        self.assertEqual({k for k in REGION_BOSSES if k > 0}, set(BOSS_MAP_PINS))
        self.assertEqual(BOSS_MAP_PINS[1001003].name, "角斗蜥")
        self.assertEqual(REGION_BOSSES[1001003].wiki, "o9bua7")
        self.assertEqual(set(BOSSES), set(BOSS_LANDINGS))
        for k, pin in BOSS_MAP_PINS.items():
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
