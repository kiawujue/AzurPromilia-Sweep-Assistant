import unittest
from unittest.mock import Mock

import home_dining as d
import home_mill
import home_production as p
from home_inventory import Inventory
from home_page import defaults


class TableTests(unittest.TestCase):
    def setUp(self):
        self.rule = d.settings(
            {"enabled": True, "below": 20000, "bake": True, "foods": ["红果"]}
        )
        self.inv = Inventory(
            {"普通金麦": 2400, "优质金麦": 800},
            [],
            {27: "料理铺", 5: "烹饪锅", 20: "烹饪锅"},
        )

    def test_table_batches(self):
        cfg = dict(
            defaults(),
            master=True,
            priority=[302001],
            dining=self.rule,
            _satiety=(14500, 32700),
        )
        self.inv.bag["软木"] = 300
        self.inv.buildings["工作台"].append(1)
        self.inv.capacities[1] = 4
        job = p.next_job(cfg, self.inv, home_mill.Cycle(), set(), set())
        self.assertEqual((job.station, job.count, job.costs), (5, 100, {"普通金麦": 4}))
        self.inv.in_progress[d.NAME] = 90
        self.inv.pending[d.NAME] = 10
        self.assertIsNone(d.cake_job(self.rule, self.inv, 14500, 32700, 55))
        self.assertEqual(d.cake_job(self.rule, self.inv, 14499, 32700, 55), (5, 100))
        self.assertIsNone(d.cake_job(self.rule, self.inv, 10000, 10000, 55))

    def test_cake_can_spend_all_reserved_wheat(self):
        cfg = dict(
            defaults(), master=True, mill=[400101], mill_wheat_reserve=400,
            dining=self.rule, _satiety=(14500, 32700),
        )
        inv = Inventory({"普通金麦": 400}, [], {14: "磨坊", 5: "烹饪锅"})
        self.assertFalse(home_mill.plan(cfg, inv.bag, 4, inv))
        job = p.next_job(cfg, inv, home_mill.Cycle(), set(), set())
        self.assertEqual(job, p.Job(d.CAKE, 5, 100, {"普通金麦": 4}))

    def test_only_white_and_pot(self):
        self.inv.bag[d.WHEAT] = 3
        self.assertIsNone(d.cake_job(self.rule, self.inv, 0, 32700, 55))
        self.inv.bag[d.WHEAT] = 404
        self.inv.buildings["烹饪锅"] = []
        self.assertIsNone(d.cake_job(self.rule, self.inv, 0, 32700, 55))

    def test_closed_panels_read_snapshot_and_skip(self):
        inv = Inventory.parse(
            "HOME|红果~10|B~1~工作台~4|T~28075~32700|H~12|S~1~2~34~优质狼椒种子|END"
        )
        self.assertEqual(inv.seed_slots, {1: ("优质狼椒种子", 2, 34)})
        ui = Mock()
        self.assertEqual(d.refill(ui, self.rule, inv), (inv, (28075, 32700)))
        inv.satiety = (12, 32700)
        inv.bag.clear()
        self.assertEqual(d.refill(ui, self.rule, inv), (inv, (12, 32700)))
        self.assertIsNone(d.cake_job(self.rule, inv, *inv.satiety, 55))
        ui.tap.assert_not_called()

    def test_none_available(self):
        ui = Mock()
        ui.v.observe.return_value = (None, [("@level10", 0, 0), ("@cap32700", 0, 0)])
        self.assertEqual(d.refill(ui, self.rule, self.inv), (self.inv, (10, 32700)))
        ui.v.click.assert_not_called()

    def test_one_stack(self):
        ui = Mock()
        self.inv.bag["红果"] = 60
        first = (
            None,
            [("@level19999", 0, 0), ("@cap32700", 0, 0), ("@food306000", 13, 25)],
        )
        ui.v.observe.side_effect = [
            first,
            (None, [("@level20119", 0, 0), ("@cap32700", 0, 0)]),
        ]
        ui.view.return_value = first
        ui.v.stock.return_value = Inventory({}, [], {})
        self.assertEqual(d.refill(ui, self.rule, self.inv)[1], (20119, 32700))
        ui.v.click.assert_called_once_with(None, (13, 25))

    def test_zero_wheat_does_not_block_other_work(self):
        self.inv.bag.pop(d.WHEAT)
        ui = Mock()
        ui.v.observe.return_value = (None, [("@level100", 0, 0), ("@cap32700", 0, 0)])
        inv, levels = d.refill(ui, self.rule, self.inv)
        cfg = dict(defaults(), master=True, dining=self.rule, _satiety=levels)
        self.assertIsNone(p.next_job(cfg, inv, home_mill.Cycle(), set(), set()))
        ui.v.click.assert_not_called()
        ui.v.hub.assert_called_once()
        inv.bag["软木"] = 300
        inv.buildings["工作台"].append(1)
        inv.capacities[1] = 4
        cfg["priority"] = [302001]
        self.assertEqual(
            p.next_job(cfg, inv, home_mill.Cycle(), set(), set()).pid, 302001
        )

    def test_food_priority(self):
        rule = d.settings(
            {
                "foods": ["红果", "普通小份波波饼", "晶幽莓"],
                "ranks": {"红果": 3, "晶幽莓": 2, "普通小份波波饼": 1},
            }
        )
        self.inv.bag.update({"红果": 10, "晶幽莓": 5})
        self.assertEqual(d.candidates(rule, self.inv), ["晶幽莓", "红果"])
        self.inv.bag[d.NAME] = 1
        self.assertEqual(d.candidates(rule, self.inv)[0], d.NAME)

    def test_strong_herbs(self):
        for strong in (n for n in d.FOODS if n.startswith("强效的")):
            base = strong.removeprefix("强效的")
            self.assertEqual(d.GROUPS[base], [base, strong])
            self.inv.bag.update({base: 1, strong: 2})
            for selected in ([base], [strong], [base, strong]):
                rule = d.settings({"foods": selected, "ranks": {base: 5, strong: 2}})
                self.assertEqual(rule["foods"], [base])
                self.assertEqual(rule["ranks"], {base: 2})
                self.assertEqual(d.candidates(d.settings(rule), self.inv), selected)
            rule = d.settings({})
            rule["foods"].append(base)
            self.assertEqual(d.candidates(d.settings(rule), self.inv), [base, strong])

    def test_dish_grades_and_migration(self):
        r = d.settings(
            {
                "foods": ["完美小份波波饼", "优质小份波波饼"],
                "ranks": {"完美小份波波饼": 4, "优质小份波波饼": 2},
            }
        )
        self.assertEqual(r["ranks"], {"小份波波饼": 2})
        self.inv.bag.update(
            {"普通小份波波饼": 5, "优质小份波波饼": 1, "完美小份波波饼": 3}
        )
        self.assertEqual(
            d.candidates(d.settings(r), self.inv), ["优质小份波波饼", "完美小份波波饼"]
        )
        r["grades"]["小份波波饼"] = []
        self.assertFalse(d.candidates(d.settings(r), self.inv))
