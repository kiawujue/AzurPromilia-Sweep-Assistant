"""Replay the transition from a mounted interaction to an owner-bound catch."""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

import catch_rules as rules
import catching
import chests
import model
import route_book
from test_catching import FIRST, COMMON, STOCK, scan
from test_combat import Sim, state


class MimicTests(TestCase):
    def setUp(self):
        self.box = chests.Chest(100, 10001269, "ChestEnemies", 0, 0, 3, rarity=0)
        self.target = replace(FIRST, pet=rules.MIMIC, obj=self.box.id, group=3861, screen_offset=.003)
        t = self.target
        self.frame = replace(state(), world=100, seq=51, x=0, y=0, z=0, mount=6, scanned=True,
                             motion_ms=1000, top_page="pageMainCity", locked=0, in_battle=False,
                             groups={}, foes={t.entity: (t.obj, t.group, t.slot)},
                             monsters={t.entity: model.Monster(t.entity, t.pet, t.x, t.y, t.z)},
                             local_rarities={t.entity: 0})
        self.before = replace(self.frame, seq=50, foes={}, monsters={}, local_rarities={})
        self.driver = Mock(spot=self.box.point)
        self.collector = chests.Collector(Mock(), True, Mock(), Mock())
        self.mover = self.collector.mover(self.driver)
        self.mover.keys = Mock()
        self.rule = rules.Rule((t.key,), (COMMON,), enabled=True)
        self.sample = chests.Sample(1000, self.box.id, {self.box.id: self.box}, set())

    def pickup(self, box=None, *rows):
        with patch.object(rules, "load", return_value=rules.Rules(rows or [self.rule])):
            p = self.collector.pickup_input(box or self.box, 1)
        self.mover.pickup = p
        return p

    def test_synchronized_and_remote_rows_remain_the_same_route_identity(self):
        line = f"100,{self.frame.current},1000,0;{self.box.id},ChestEnemies,0,0,3,1"
        for code in range(6):
            s = chests.decode(line + f",{code}|101;51,ChestEnemies,0,1,2,1,-1", self.frame)
            self.assertEqual(s.active[self.box.id], self.box)
            self.assertEqual(s.active[self.box.id].rarity, code)
            self.assertIsNone(s.remote[51].rarity)
        self.assertIsNone(chests.decode(line, self.frame).active[self.box.id].rarity)
        with self.assertRaises(ValueError):
            chests.decode(line + ",6", self.frame)

    def test_only_explicit_matches_stay_mounted_and_task_can_enable_disabled_rule(self):
        row = replace(self.rule, enabled=False)
        self.assertFalse(rules.mimic_options(rules.Rules([row], any_special=True)))
        self.assertTrue(self.pickup(self.box, row).on_foot)
        self.collector.task_ids = [row.uid]
        self.assertFalse(self.pickup(self.box, row).on_foot)
        self.assertTrue(self.pickup(replace(self.box, rarity=2), row).on_foot)
        self.assertFalse(row.enabled)
        p = self.pickup(replace(self.box, rarity=None), row)
        p.press(self.mover, replace(self.sample, active={self.box.id: replace(self.box, rarity=1)}), self.before)
        self.assertTrue(p.on_foot)
        self.driver.key.assert_not_called()

    def test_battle_first_and_receipt_first_both_capture_once(self):
        for battle in [True, False]:
            p = self.pickup()
            frame = replace(self.frame, in_battle=battle)
            self.driver.wait.return_value = frame
            p.press(self.mover, self.sample, self.before)
            self.driver.key.assert_called_with(ord("F"))
            self.assertTrue(p.awaiting_mimic)
            self.assertFalse(p.inside_mimic_core(0))
            self.assertIsNone(p.spawned(replace(frame, foes={self.target.entity: (999, 3861, 0)})))
            self.assertIsNone(p.spawned(replace(frame, local_rarities={})))
            with patch.object(catching, "capture_mimic") as capture, patch.object(self.mover, "dismount") as land:
                if battle:
                    self.mover.finish_battle(frame)
                self.collector.after_pickup(self.mover)
                self.collector.after_pickup(self.mover)
                capture.assert_called_once_with(self.driver, self.box, frame, self.target.entity,
                                                {self.target.key: self.rule}, self.mover.log)
                land.assert_not_called()
                self.assertTrue(p.mimic.cleared)

    def test_mismatched_live_rarity_does_not_throw(self):
        p = self.pickup()
        p.press(self.mover, self.sample, self.before)
        with patch.object(catching, "capture_mimic") as capture:
            p.capture_spawn(self.mover, replace(self.frame, local_rarities={self.target.entity: 5}))
            capture.assert_not_called()
        self.assertFalse(p.awaiting_mimic)
        self.assertFalse(p.mimic.cleared)

    def test_rainbow_special_cannot_target_neighbour_even_with_global_enabled(self):
        t = replace(self.target, rarity=rules.SHINY)
        neighbour = replace(t, entity=73, obj=t.obj + 1)
        opts = rules.mimic_options(rules.Rules([rules.Rule((t.key,), rainbow=True, enabled=True)],
                                              any_special=True))
        self.driver.spot = replace(self.box.point, pet=t.pet, object_id=t.obj, group_id=t.group)
        c = catching.MimicCatcher(self.driver, opts, Mock(), t.entity)
        self.assertEqual(c.select(self.frame, scan(neighbour)), (None, None))
        self.assertEqual(c.select(self.frame, scan(neighbour, t)), (t, rules.RAINBOW))
        with self.assertRaises(catching.RainbowEmpty):
            c.select(self.frame, scan(t, stock=STOCK | {rules.RAINBOW: 0}))

    def test_full_mounted_throw_without_static_group_mask(self):
        t = self.target
        clock = Sim(self.frame)
        stock = STOCK | {COMMON: 0}
        initial = scan(t)
        steps = [replace(initial, active=0), initial, initial]
        def sample(*args):
            if steps:
                clock.sleep(.12)
                stamp = round(clock.t * 1000)
                return replace(self.frame, motion_ms=stamp), replace(steps.pop(0), ms=stamp)
            clock.sleep(.15)
            empty = replace(self.frame, monsters={}, foes={}, local_rarities={})
            return empty, replace(scan(stock=stock), active=0, ms=int(clock.t * 1000))
        previous = self.driver.spot
        with (patch.object(catching, "time", clock), patch.object(catching, "Inputs"),
              patch.object(catching, "CatchFeed"), patch.object(catching.MimicCatcher, "sample", sample),
              patch.object(catching.MimicCatcher, "throw") as throw):
            catching.capture_mimic(self.driver, self.box, self.frame, t.entity, {t.key: self.rule}, Mock())
        throw.assert_called_once()
        self.assertIs(self.driver.spot, previous)

    def test_single_form_labels_and_evolution_families(self):
        self.assertEqual(rules.FAMILIES[rules.MIMIC], "宝箱怪")
        for pet, title in rules.FAMILIES.items():
            form = model.FORMS[pet]
            self.assertEqual(title, form["name"] + ("族" if len(form["chain"]) > 1 else ""))
            self.assertEqual(route_book.title(pet, route_book.FAMILY), title)
