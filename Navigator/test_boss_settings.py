"""Offline checks for boss choices, their scope and cached sweep planning."""

import json
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import boss_avoid
import model
import route_book as book
import sweep
from boss_settings import Policy, Settings, has_boss

TARGET = (100, book.NAME, 500024)
OTHERS = (
    (100, book.FAMILY, 500024),
    (100, book.NAME, 500023),
    (101, book.NAME, 500024),
)


class SettingsTests(TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.tmp / "avoid-boss.json"
        self.settings = Settings(self.path)

    def test_include_is_local_avoid_is_global(self):
        self.assertEqual(self.settings.get(*TARGET), Policy(True, False))
        self.assertFalse(self.path.exists())
        self.settings.set(*TARGET, Policy(False, False))
        self.settings.set(*OTHERS[1], Policy(False, True))
        restored = Settings(self.path)
        self.assertTrue(restored.avoid)
        self.assertEqual(restored.get(*TARGET), Policy(False, True))
        self.assertEqual(restored.get(*OTHERS[0]), Policy(True, True))
        self.assertEqual(restored.get(*OTHERS[1]), Policy(False, True))
        self.assertEqual(restored.get(*OTHERS[2]), Policy(True, True))
        restored.set_avoidance(False)
        self.assertFalse(restored.avoid)
        self.assertEqual(restored.get(*TARGET), Policy(False, False))
        self.assertEqual(restored.get(*OTHERS[0]), Policy())
        restored.set(*TARGET, Policy())
        saved = json.loads(self.path.read_text("utf8"))
        self.assertEqual(saved["items"], {"100/0/500023": False})
        self.assertEqual(Settings(self.path).get(*OTHERS[1]), Policy(False, False))

    def test_preview_does_not_write_or_modify_existing_choices(self):
        self.settings.set(*TARGET, Policy(False, False))
        before = self.path.read_bytes()
        preview = self.settings.with_avoidance(True)
        self.assertEqual(preview.get(*TARGET), Policy(False, True))
        self.assertEqual(self.settings.get(*TARGET), Policy(False, False))
        self.assertEqual(self.path.read_bytes(), before)
        self.settings.set(*TARGET, Policy())
        self.assertEqual(preview.get(*TARGET), Policy(False, True))

    def test_legacy_global_false_keeps_sweeping_without_avoidance(self):
        self.path.write_text("false", encoding="utf8")
        self.assertEqual(Settings(self.path).get(*TARGET), Policy(True, False))

    def test_legacy_global_true_survives_local_changes(self):
        self.path.write_text("true", encoding="utf8")
        settings = Settings(self.path)
        self.assertEqual(settings.get(*TARGET), Policy(False, True))
        self.assertEqual(self.path.read_text("utf8"), "true")
        settings.set(*TARGET, Policy(True, True))
        restored = Settings(self.path)
        self.assertEqual(restored.get(*TARGET), Policy(True, True))
        for key in OTHERS:
            self.assertEqual(restored.get(*key), Policy(False, True))
        restored.set_avoidance(False)
        self.assertEqual(Settings(self.path).get(*OTHERS[0]), Policy(False, False))

    def test_corrupt_file_not_overwritten_by_later_changes(self):
        self.settings.set(*TARGET, Policy(False, False))
        data = json.loads(self.path.read_text("utf8"))
        for damaged in (
            "{",
            "1",
            '{"schema":1,"schema":1}',
            json.dumps(dict(data, schema=2)),
            json.dumps(dict(data, default_include=1)),
            json.dumps(dict(data, avoid="false")),
            json.dumps(dict(data, items={"100/0/500024": 0})),
            json.dumps(dict(data, items={"100/2/500024": True})),
            json.dumps(dict(data, items={"101/3": False})),
        ):
            with self.subTest(file=damaged):
                self.path.write_text(damaged, "utf8")
                self.assertRaises(ValueError, Settings, self.path)
                self.assertRaises(ValueError, self.settings.set_avoidance, True)
                self.assertRaises(ValueError, self.settings.set, *TARGET, Policy())
                self.assertEqual(self.path.read_text("utf8"), damaged)
                self.assertEqual(self.settings.get(*TARGET), Policy(False, False))

    def test_failed_replace_preserves_previous_state_and_cleans_pending_file(self):
        self.settings.set_avoidance(True)
        before = self.path.read_bytes()
        with patch.object(Path, "replace", side_effect=PermissionError):
            self.assertRaises(PermissionError, self.settings.set, *TARGET, Policy(False, False))
            self.assertRaises(PermissionError, self.settings.set_avoidance, False)
        self.assertEqual(list(self.tmp.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.settings.get(*TARGET), Policy(True, True))

    def test_invalid_changes_are_rejected_before_writing(self):
        policy = Policy()
        with self.assertRaises(FrozenInstanceError):
            policy.include = False
        self.assertRaises(ValueError, Policy, 1, True)
        self.assertRaises(ValueError, self.settings.set_avoidance, 0)
        self.assertRaises(ValueError, self.settings.set, *TARGET, None)
        for key in ((999, 0, 1), (100, 2, 1), (101, 3, 0), (100, 0, False)):
            self.assertRaises(ValueError, self.settings.set, *key, policy)
        self.assertFalse(self.path.exists())


class PlanningTests(TestCase):
    @classmethod
    def setUpClass(cls):
        spots = list(model.spawn_groups().values())
        cls.boss = next(s for s in spots if s.world == 100 and s.object_id == 201079)
        cls.foreign = next(s for s in spots if s.world == 100 and s.object_id == 200507)
        cls.remote = next(s for s in spots if s.world == 101 and s.object_id == 200293)
        # Two ordinary targets, one beside its own boss and one near a foreign boss.
        cls.near_own = replace(cls.boss, object_id=101, line=1, x=cls.boss.x + 2)
        cls.near_other = replace(
            cls.near_own,
            object_id=102,
            line=2,
            x=cls.foreign.x + 2,
            y=cls.foreign.y,
            z=cls.foreign.z,
        )

    def setUp(self):
        tmp = Path(self.enterContext(TemporaryDirectory()))
        self.settings = Settings(tmp / "settings.json")
        self.enterContext(patch.object(book, "CACHE", tmp / "plans"))
        self.enterContext(patch.object(book, "ignore_file", return_value=tmp / "ignore.json"))
        self.spots = [self.boss, self.near_own, self.near_other]
        self.catalog = {s.line: s for s in [*self.spots, self.remote]}
        self.nodes = model.transfer_nodes(100)

    def test_all_four_combinations_filter_different_stops(self):
        expected = {
            Policy(True, False): {self.boss.line, 1, 2},
            Policy(False, False): {1, 2},
            Policy(True, True): {self.boss.line, 1},
            Policy(False, True): set(),
        }
        keys = set()
        for policy, lines in expected.items():
            with self.subTest(policy=policy):
                filtered = {s.line for s in self.spots if not policy.blocked(s)}
                self.assertEqual(filtered, lines)
                entry = book.compute(self.spots, None, set(), self.nodes, policy=policy)
                self.assertEqual(entry.policy, policy)
                self.assertEqual(entry.ignored, set())
                self.assertEqual({leg.spot.line for leg in entry.legs}, lines)
                keys.add(entry.key)
        self.assertEqual(len(keys), 4)
        legacy = book.compute(self.spots, None, {1}, self.nodes, avoid_boss=True)
        self.assertEqual(legacy.policy, Policy(False, True))
        self.assertFalse(legacy.legs)
        self.assertEqual(legacy.ignored, {1})

    def test_boss_presence_depends_on_world_and_family(self):
        self.assertTrue(has_boss(100, self.boss.pet))
        self.assertTrue(has_boss(100, self.boss.chain[0]))
        self.assertFalse(has_boss(101, self.boss.pet))
        self.assertTrue(has_boss(101, self.remote.chain[0]))
        self.assertFalse(has_boss(100, self.remote.pet))
        self.assertFalse(has_boss(100, None))

    def test_shared_target_uses_active_sweep_family_for_exemption(self):
        policy = Policy(True, True)
        moved = replace(self.foreign, x=self.boss.x + 80, z=self.boss.z, y=self.boss.y + 100)
        self.assertTrue(policy.blocked(moved, self.boss.pet))
        self.assertFalse(policy.blocked(moved, self.foreign.pet))
        self.assertFalse(policy.blocked(self.near_own))
        self.assertTrue(policy.blocked(self.near_own, self.foreign.pet))
        self.assertTrue(policy.blocked(self.near_other))
        self.assertFalse(policy.blocked(self.near_other, self.foreign.chain[0]))
        self.assertTrue(Policy(False, True).blocked(self.near_other, self.foreign.pet))

    def test_crossing_own_boss_changes_route_even_with_unchanged_stops(self):
        target = replace(self.near_own, x=self.boss.x + 45)
        node = model.Node(1, 0, self.boss.x - 45, self.boss.y, self.boss.z, "起点")
        nodes = {1: node}
        direct = book.compute([target], None, set(), nodes, policy=Policy(True, True))
        detour = book.compute([target], None, set(), nodes, policy=Policy(False, True))
        self.assertEqual(direct.spots, detour.spots)
        self.assertNotEqual(direct.key, detour.key)
        self.assertGreater(detour.legs[0].seconds, direct.legs[0].seconds)
        with patch.object(sweep, "system_path", side_effect=AssertionError("cache miss")):
            legacy = book.compute([target], None, set(), nodes, avoid_boss=True)
        self.assertEqual(detour, legacy)

    def test_prepare_preserves_independent_world_and_mode_entries(self):
        old, _ = book.prepare(self.catalog, None, settings=self.settings)
        self.settings.set(*TARGET, Policy(False, False))
        local, _ = book.prepare(self.catalog, None, existing=old, settings=self.settings)
        self.assertEqual(len(old[100, book.NAME][500024].legs), 3)
        self.assertEqual(len(local[100, book.NAME][500024].legs), 2)
        self.assertIs(local[100, book.FAMILY][500024], old[100, book.FAMILY][500024])
        self.assertIs(local[101, book.NAME][500082], old[101, book.NAME][500082])
        preview = self.settings.with_avoidance(True)
        global_book, _ = book.prepare(self.catalog, None, existing=local, settings=preview)
        self.assertEqual(len(global_book[100, book.NAME][500024].legs), 0)
        self.assertEqual(len(global_book[100, book.FAMILY][500024].legs), 2)
        self.assertEqual(global_book[101, book.NAME][500082].policy, Policy(True, True))
        self.assertFalse(self.settings.avoid)
        self.settings.set_avoidance(True)
        with patch.object(sweep, "system_path", side_effect=AssertionError("cache miss")):
            warm, _ = book.prepare(self.catalog, None, settings=self.settings)
            self.assertEqual(global_book, warm)

    def test_signature_uses_the_actual_exempt_family_and_zone_geometry(self):
        nodes = self.nodes
        active = Policy(True, True)
        same = replace(self.near_own, y=1000)
        other = replace(same, pet=self.foreign.pet)
        first = book.compute([same], None, set(), nodes, policy=active)
        second = book.compute([other], None, set(), nodes, policy=active)
        self.assertNotEqual(first.key, second.key)
        zones = boss_avoid.zones_for(100, same.pet)
        changed = (replace(zones[0], height=51), *zones[1:])
        with patch.object(boss_avoid, "zones_for", return_value=changed):
            new = book.compute([same], None, set(), nodes, policy=active)
        self.assertNotEqual(first.key, new.key)

    def test_same_route_can_reuse_legs_without_reverting_policy(self):
        catalog = {1: self.near_own}
        old, _ = book.prepare(catalog, None, worlds=[100], settings=self.settings)
        self.settings.set(*TARGET, Policy(False, False))
        with patch.object(sweep, "system_path", side_effect=AssertionError("cache miss")):
            current, _ = book.prepare(
                catalog, None, worlds=[100], existing=old, settings=self.settings
            )
        self.assertEqual(current[100, book.NAME][500024].policy, Policy(False, False))
        self.assertEqual(old[100, book.NAME][500024].policy, Policy())
