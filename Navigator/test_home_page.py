from datetime import date
from fractions import Fraction
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import home_cooking as cook
import home_eggs as eggs
import home_farm as farm
import home_mill as mill
from home_inventory import Inventory, ProductionReview
from home_items import INDEX, Field, art
from home_page import (
    PRODUCTS,
    SAMPLE,
    HomePage,
    alternatives,
    balanced_batch,
    capacity,
    defaults,
    dispatch,
    slot_summary,
)
from home_sample import PRODUCT_STATS


class PreviewTests(TestCase):
    def test_uncheck_closes_rank_gap_and_descending_drag_inserts(self):
        qt = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "settings.json")
            a, b, c, d = page.ids[:4]
            for p in (a, b, c, d):
                page.table.item(page.ids.index(p), 0).setCheckState(Qt.Checked)
            page.table.item(page.ids.index(b), 0).setCheckState(Qt.Unchecked)
            self.assertEqual(page.ranks, {a:1, c:2, d:3})
            page.sort_by(1)
            self.assertEqual(page.ids[:3], [d, c, a])
            page.drag_rows(0, 2)
            self.assertEqual(page.ids[:3], [c, a, d])
            self.assertEqual(page.cfg["priority"], [d, a, c])
            self.assertEqual(page.ranks, {d:1, a:2, c:3})
            page.reorder(d, 3)
            self.assertEqual(page.ranks, {a:1, c:2, d:3})
            page.close()
            other = HomePage(page.path)
            self.assertEqual(other.ids[:3], [a, c, d])
            other.close()
            qt.processEvents()

    def test_material_field_clamps_on_commit_and_allows_multidigit_typing(self):
        qt = QApplication.instance() or QApplication([])
        field = Field()
        field.setRange(15, 999999999)
        field.setKeyboardTracking(False)
        field.setValue(90)
        for text, expected in (("1",15), ("120",120), ("0",15)):
            field.selectAll()
            QTest.keyClicks(field, text)
            QTest.keyClick(field, Qt.Key_Return)
            self.assertEqual(field.value(), expected)
        field.close()
        qt.processEvents()

    def test_both_start_conditions_and_strict_stock_boundary(self):
        for pid, material, cost, building in (
            (302002, "硬木", 3, "工作室"), (501001, "细碎的星结之辉", 2, "共鸣石台")
        ):
            key = str(pid)
            cfg = dict(defaults(), priority=[pid], thresholds={key:5}, below={key:10})
            inv = Inventory({material:5*cost, PRODUCTS[pid][1]:6}, [(1,1,pid,1,3)], {1:building})
            self.assertIn("未低于", dispatch(cfg, inventory=inv)[pid])
            cfg["below"][key] = 11
            self.assertIn("× 5", dispatch(cfg, inventory=inv)[pid])
            inv.bag[material] -= 1
            self.assertEqual(dispatch(cfg, inventory=inv)[pid], "材料不足")

    def test_mill_shared_stock_cutoff_does_not_change_raw_priority(self):
        cfg = dict(defaults(), mill=[400101,400201], mill_starts={"400101":100},
                   below={"400101":101})
        inv = Inventory({"普通金麦":2100,"优质金麦":600,"普通新月薯":1800,
                         "优质金麦面粉":100}, [], {14:"磨坊"})
        jobs = mill.plan(cfg, inv.bag, 5, inv)
        self.assertEqual([(b.pid,b.count) for b in jobs], [(400101,500),(400201,500),(400201,100)])
        cfg["below"]["400101"] = 100
        self.assertTrue(all(b.pid == 400201 for b in mill.plan(cfg, inv.bag, 4, inv)))
        cfg["below"]["400101"] = 0
        inv.bag["普通金麦"] = inv.bag["优质金麦"] = 297
        self.assertTrue(all(b.pid == 400201 for b in mill.plan(cfg, inv.bag, 4, inv)))

    def test_mill_global_and_individual_conditions_round_trip(self):
        qt = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "settings.json")
            page.choose("磨坊")
            page.mill_start.setValue(20)
            page.mill_below.setValue(200)
            for col, value in ((5, 60), (6, 0)):
                page.table.cellWidget(page.ids.index(400101), col).findChild(Field).setValue(value)
            page.close()
            other = HomePage(page.path)
            self.assertEqual(mill.minimum(other.cfg, 400101), 60)
            self.assertEqual(mill.stock_limit(other.cfg, 400101), 0)
            self.assertEqual(mill.minimum(other.cfg, 400201), 20)
            self.assertEqual(mill.stock_limit(other.cfg, 400201), 200)
            other.close()
            qt.processEvents()

    def test_dining_priority_then_combined_stock(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "cfg.json")
            page.inventory = Inventory({"红果": 25, "强效的余烬菇": 20, "余烬菇": 12}, [], {})
            page.tabs["奇波餐桌"].click()
            self.assertEqual(page.ids[:2], ["余烬菇", "红果"])
            for name in ["清月果", "红果"]:
                page.table.item(page.ids.index(name), 0).setCheckState(Qt.Checked)
            self.assertEqual(page.ids[:3], ["清月果", "红果", "余烬菇"])
            page.reorder("红果", 1)
            self.assertEqual(page.ids[:3], ["红果", "清月果", "余烬菇"])
            page.close()
            app.processEvents()

    def test_seed_selection_only_and_failed_seed_does_not_block_rotation(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "cfg.json")
            inv = Inventory({"普通金麦种子": 800, "普通红茄种子": 310}, [], {})
            inv.seed_slots = {}
            page.inventory = inv
            page.tabs["耕作小屋"].click()
            self.assertEqual(len(page.slot_bar), 12)
            self.assertEqual(page.cfg["farm"]["below"], 0)
            page.farm_below.setValue(20)
            self.assertEqual(page.cfg["farm"]["below"], 20)
            self.assertFalse(
                any(not f.isHidden() for f in page.detail_scroll.findChildren(Field))
            )
            self.assertTrue(
                all(
                    page.table.cellWidget(i, 7) is None for i in range(len(page.plants))
                )
            )
            page.group_switches["耕作小屋"].click()
            page.master.click()
            chosen = farm.next_seed(
                lambda: inv, page.cfg, page.rotation, {"普通金麦种子"}
            )
            self.assertEqual(chosen.name, "普通红茄种子")
            self.assertGreater(chosen.quantity, 0)
            self.assertEqual(chosen.quantity, 310)
            page.group_switches["工艺"].click()
            saved = HomePage(page.path)
            self.assertFalse(saved.group_switches["工艺"].isChecked())
            self.assertTrue(saved.group_switches["耕作小屋"].isChecked())
            self.assertEqual(saved.cfg["farm"], page.cfg["farm"])
            saved.close()
            page.close()
            app.processEvents()

    def test_idle_interval_saved(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "cfg.json")
            self.assertEqual(page.idle_interval.value(), 60)
            page.idle_interval.setValue(5)
            other = HomePage(page.path)
            self.assertEqual(other.cfg["idle_seconds"], 5)
            page.close()
            other.close()
            app.processEvents()

    def test_only_completed_queues_free_a_slot_after_claim(self):
        raw = (
            "HOME|硬木板~10|B~21~工作室~4|Q~21~1~302002~70~0~4"
            "|Q~21~2~302002~182~318~3|Q~21~3~302002~0~500~1"
            "|Q~21~4~302002~8~0~2|Q~21~1~302002~70~0~4|END"
        )
        inv = Inventory.parse(raw)
        self.assertEqual(inv.free_slots(21), 0)
        self.assertEqual(inv.free_slots(21, after_collection=True), 1)
        self.assertEqual(inv.pending["硬木板"], 260)
        after = Inventory.parse(
            "HOME|硬木板~270|B~21~工作室~4|Q~21~2~302002~0~318~3|Q~21~3~302002~0~500~1|Q~21~4~302002~0~1~2|END"
        )
        self.assertEqual(after.free_slots(21), 1)
        self.assertEqual(after.free_slots(21, after_collection=True), 1)
        self.assertEqual(after.total, inv.total)
        small = Inventory.parse("HOME|硬木板~10|B~21~工作室~2|Q~21~1~302002~0~0~0|END")
        self.assertEqual(small.free_slots(21, after_collection=True), 1)

    def test_building_slots_and_preceding_reservations(self):
        app = QApplication.instance() or QApplication([])
        inv = Inventory(
            SAMPLE.bag,
            [(21, i, 302002, 50, 0, 4) for i in (1, 2)]
            + [(21, 3, 302002, 10, 90, 3), (21, 4, 302002, 0, 100, 1)],
            {1: "工作台", 19: "工作台", 21: "工作室"},
        )
        self.assertEqual(
            slot_summary(inv, [1, 19]), "当前空位 8 格 · 工作中 0 格 · 待收获 0 格"
        )
        self.assertEqual(
            slot_summary(inv, [21]),
            "当前空位 0 格 · 工作中 2 格 · 待收获 2 格\n收获后预计空位 2 格",
        )
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "cfg.json")
            page.inventory = inv
            page.cfg["priority"] = [800001, 800021]
            page.pid = 800021
            page.fill()
            self.assertIn("工作台 #01", page.outcome.text())
            self.assertIn("本项可用 7 格", page.station_labels["工作台"][3].text())
            page.cfg["priority"].reverse()
            page.fill()
            self.assertTrue(page.station_labels["工作台"][3].isHidden())
            page.pid = 800005
            page.fill()
            self.assertEqual(list(page.station_labels), ["工作室"])
            page.close()
            app.processEvents()

    def test_egg_filter_and_white_cards(self):
        for flash in (5, 6):
            for extra in (0, 3, 7, 9, 11, 4, 8, 10, 12):
                traits = frozenset([flash, extra] if extra else [flash])
                egg = eggs.Egg(1, 2, "蛋", False, traits)
                self.assertEqual(bool(egg.reason(True)), extra not in (4, 8, 10, 12))
                self.assertFalse(egg.reason(False))
        inv = Inventory.parse(
            "HOME|普通的星结卡~2|珍贵的星结卡~100|B~11~孵化桩~1|B~22~孵化桩~1|B~30~孵化桩~1|Q~11~8~710021~1~0~4|EGGS~5|E~1~2~蛋~0~|E~2~3~蛋~0~5,8|E~3~4~蛋~0~?|E~4~4~蛋~1~|E~5~2~蛋~0~1|END"
        )
        rule = eggs.settings({"order": [4, 3, 2]})
        jobs = eggs.plan(inv, rule)[2]
        self.assertEqual([(n, e.guid) for n, e in jobs], [(22, 2), (30, 1)])
        inv.bag[eggs.WHITE_CARD] = 1
        self.assertEqual(len(eggs.plan(inv, rule)[2]), 1)
        inv.bag[eggs.WHITE_CARD] = 0
        self.assertFalse(eggs.plan(inv, rule)[2])

    def test_egg_rank_controls(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "cfg.json")
            page.choose("孵蛋")
            self.assertEqual(page.stations.count(), 0)
            self.assertEqual(page.table.cellWidget(0, 1).findChild(Field).text(), "-")
            for q in [2, 4]:
                page.table.item(page.ids.index(q), 0).setCheckState(Qt.Checked)
            self.assertEqual(page.egg_ranks, {2: 1, 4: 2})
            page.table.cellWidget(1, 1).findChild(Field).setValue(1)
            self.assertEqual(page.cfg["eggs"]["order"], [4, 2])
            page.drag_rows(0, 1)
            self.assertEqual(page.cfg["eggs"]["order"], [2, 4])
            page.flash_box.click()
            page.choose("工艺")
            self.assertFalse(page.ranks)
            other = HomePage(page.path)
            self.assertEqual(page.cfg["eggs"], other.cfg["eggs"])
            self.assertFalse(other.cfg["eggs"]["skip_flash"])
            page.close()
            other.close()
            app.processEvents()

    def test_cooking_weights(self):
        self.assertEqual(
            cook.distribution(9100905, (1, 5)), {3: Fraction(1, 3), 4: Fraction(2, 3)}
        )
        self.assertEqual(
            cook.distribution(9100805, (5, 4)), {4: Fraction(1, 2), 5: Fraction(1, 2)}
        )
        total = 0
        for pid, slots in cook.SLOTS.items():
            for grade in range(1, 6):
                self.assertEqual(
                    cook.ingredients(pid, (grade,) * slots),
                    PRODUCTS[pid + grade - 1][6],
                )
                self.assertEqual(cook.distribution(pid, (grade,) * slots), {grade: 1})
            for mix in product(range(1, 6), repeat=slots):
                total += 1
                odds = cook.distribution(pid, mix)
                self.assertEqual(sum(odds.values()), 1)
                self.assertTrue(min(mix) <= min(odds) <= max(odds) <= max(mix))
        self.assertEqual(total, 2380)

    def test_mill_cutoff_with_new_harvest(self):
        cfg = dict(defaults(), priority=[9100101], mill=[400101])
        cycle = mill.Cycle()

        def step(raw, flour, queues):
            inv = Inventory(
                {"普通金麦": raw, "普通金麦面粉": flour},
                queues,
                {14: "磨坊", 27: "料理铺"},
            )
            cycle.update(cfg, inv)
            plan = dispatch(cfg, inventory=inv, cycle=cycle)
            return plan[9100101], mill.plan(cfg, cycle.stock(inv.bag), 1)

        note, orders = step(1800, 60, [])
        self.assertEqual(note, "等待磨坊出料")
        self.assertEqual(orders[0].count, 500)
        # 500 batches consumed 1500 wheat while a harvest added another 1800.
        note, orders = step(2100, 60, [(14, 10, 400101, 25, 475, 3)])
        self.assertEqual((cycle.unstarted, cycle.deferred), (500, 200))
        self.assertEqual(orders[0].count, 500)
        note, orders = step(1800, 560, [(14, 11, 400101, 100, 0, 4)])
        self.assertEqual(note, "等待磨坊出料")
        self.assertFalse(orders)
        note, orders = step(2400, 660, [])
        self.assertEqual(note, "#27  × 50")
        self.assertEqual(orders[0].count, 500)
        self.assertEqual(cycle.deferred, 800)
        note, _ = step(2400, 360, [(27, 8, 9100101, 0, 50, 3)])
        self.assertEqual(note, "等待磨坊出料")
        self.assertEqual(cycle.unstarted, 800)
        cfg["wait_mill"] = False
        note, _ = step(2400, 360, [])
        self.assertEqual(note, "#27  × 50")

    def test_multi_grade_resources_and_slots(self):
        base = 9100801
        cfg = defaults()
        cfg["priority"] = [base]
        cfg["dish_multi"] = {str(base): [base, base + 4, base + 3, base + 4]}
        cook.group_dishes(cfg, {})
        bag = {name: 200 for p in range(base, base + 5) for name in PRODUCTS[p][6]}
        bag["白糖"] = 65
        inv = Inventory(bag, [], {27: "料理铺"})
        left = {}
        plan = dispatch(cfg, inventory=inv, remaining_stock=left)
        self.assertEqual(list(plan), [base + 4, base + 3, base])
        self.assertEqual(plan[base + 4], "#27  × 50")
        self.assertEqual(plan[base + 3], "#27  × 15")
        self.assertEqual(left["白糖"], 0)
        self.assertEqual(cook.servings(base, cfg, bag), 65)
        cfg["thresholds"][str(base)] = 16
        self.assertEqual(cook.servings(base, cfg, bag), 65)
        self.assertEqual(dispatch(cfg, inventory=inv)[base + 3], "材料不足")
        inv.capacities[27] = 1
        inv.bag["白糖"] = 150
        self.assertEqual(dispatch(cfg, inventory=inv)[base + 3], "等待空位")
        inv.bag["臻品红茄酱"] = 0
        self.assertEqual(dispatch(cfg, inventory=inv)[base + 3], "#27  × 50")

    def test_multi_grade_dish_checks_both_conditions_between_slots(self):
        base = 9100801
        cfg = dict(defaults(), priority=[base], dish_multi={str(base): [base, base+4]},
                   thresholds={str(base): 10}, below={str(base): 55})
        cook.group_dishes(cfg, {})
        bag = {name: 200 for p in range(base, base+5) for name in PRODUCTS[p][6]}
        bag[PRODUCTS[base][1]] = 3
        bag[PRODUCTS[base+4][1]] = 2
        inv = Inventory(bag, [], {27: "料理铺"})
        plan = dispatch(cfg, inventory=inv)
        self.assertIn("× 50", plan[base+4])
        self.assertIn("未低于", plan[base])
        cfg["below"][str(base)] = 56
        self.assertIn("× 50", dispatch(cfg, inventory=inv)[base])
        inv.bag["白糖"] = 59
        self.assertEqual(dispatch(cfg, inventory=inv)[base], "材料不足")

    def test_multi_grade_settings(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "settings.json")
            page.tabs["烹饪"].click()
            page.wait_mill_box.click()
            p = next(p for p in page.ids if cook.BASE.get(p) == 9100801)
            page.table.item(page.ids.index(p), 0).setCheckState(Qt.Checked)
            self.assertFalse(hasattr(page, "multi_button"))
            page.grade_checks[9100801].click()
            page.grade_buttons[3].click()
            page.strategy_buttons["yield"].click()
            self.assertEqual(page.cfg["priority"], [9100804])
            self.assertEqual(list(page.plan), [9100805, 9100804, 9100803, 9100802])
            self.assertEqual(cook.mode(9100805, page.cfg), "safe")
            page.save()
            other = HomePage(page.path)
            self.assertEqual(other.cfg, page.cfg)
            self.assertEqual(other.plan, page.plan)
            for p in (9100805, 9100803, 9100802):
                page.grade_checks[p].click()
            self.assertEqual(list(page.plan), [9100804])
            page.close()
            other.close()
            app.processEvents()

    def test_cooking_forecast_shared_inputs(self):
        base = 9100801
        cfg = dict(
            defaults(),
            priority=[base],
            dish_multi={str(base): [base]},
            cooking={
                str(base): {"mode": "manual", "grades": [2, 2]},
                str(base + 1): {"mode": "yield"},
            },
        )
        bag = {"普通红茄酱": 200, "普通狼椒粉": 100, "优质狼椒粉": 100, "白糖": 100}
        self.assertEqual(cook.mode(base, cfg), "safe")
        self.assertEqual(cook.forecast(base, cfg, bag)[0][base], 50)
        cfg["dish_multi"][str(base)].append(base + 1)
        amounts, _ = cook.forecast(base, cfg, bag)
        self.assertEqual((amounts[base], amounts[base + 1]), (75, 25))
        cfg["dish_multi"][str(base)] = [base + 1]
        bag["优质狼椒粉"] = 98
        amounts, _ = cook.forecast(base, cfg, bag)
        self.assertEqual(amounts[base], Fraction(49, 2))
        self.assertEqual(cook.rounded(amounts[base + 1]), 25)
        self.assertEqual(bag["普通红茄酱"], 200)
        bag.update({"普通狼椒粉": 200, "优质狼椒粉": 100})
        cfg["dish_multi"][str(base)].append(base)
        self.assertEqual(cook.forecast(base, cfg, bag)[0][base], 75)
        cfg["dish_multi"][str(base)] = [base]
        self.assertEqual(cook.forecast(base, cfg, bag)[0][base], 100)

    def test_project_mill_once(self):
        cfg = dict(defaults(), priority=[9100801], mill=[400301], wait_mill=True)
        cycle = mill.Cycle()

        def snapshot(n):
            inv = Inventory(
                {"普通狼椒": n, "普通狼椒粉": 5, "普通红茄": 600},
                [(14, 1, 400301, 10, 20)],
                {14: "磨坊"},
            )
            cycle.update(cfg, inv)
            return mill.projected_stock(cfg, inv, cycle)

        for n in (1800, 2100):
            projected = snapshot(n)
            self.assertEqual(projected["普通狼椒粉"], 35 + n // 3)
            self.assertEqual(projected["普通红茄酱"], 0)
        cfg["wait_mill"] = False
        self.assertEqual(snapshot(2100)["普通狼椒粉"], 15)

    def test_safe_forecast_with_mill_toggle(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "settings.json")
            base = 9101001
            page.cfg["mill"] = [400401]
            page.cfg["wait_mill"] = False
            page.cfg["dish_targets"][str(base)] = base
            page.cfg["priority"] = [base]
            page.cfg["thresholds"][str(base)] = 50
            page.inventory = Inventory(
                {
                    "普通玉米粉": 300,
                    "普通红茄酱": 333,
                    "普通狼椒粉": 300,
                    "普通糖心包菜": 300,
                    "普通红茄": 519,
                    "卓越红茄酱": 400,
                },
                [],
                {14: "磨坊", 27: "料理铺"},
            )
            page.choose("烹饪")
            page.pid = base
            page.fill()
            self.assertEqual(page.expected[base], 83)
            self.assertEqual(page.expected[base + 1], 0)
            page.wait_mill_box.click()
            self.assertEqual(page.expected[base], 126)
            self.assertIn("83 → 126", page.expected_labels[base].text())
            self.assertEqual(page.table.item(page.ids.index(base), 4).text(), "126")
            self.assertIn("等待磨坊", page.plan[base])
            page.group_switches["磨坊"].click()
            self.assertFalse(page.wait_mill_box.isEnabled())
            self.assertEqual(page.expected[base], 83)
            self.assertEqual(page.table.item(page.ids.index(base), 4).text(), "83")
            page.group_switches["磨坊"].click()
            self.assertEqual(page.expected[base], 126)
            page.wait_mill_box.click()
            self.assertEqual(page.expected[base], 83)
            page.close()
            app.processEvents()

    def test_optional_material_filters(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "settings.json")
            page.inventory = Inventory({"软木": 60, "硬木": 300}, [], {9: "熔炉"})
            page.choose("熔炼")
            page.table.item(page.ids.index(301002), 0).setCheckState(Qt.Checked)
            page.choice_fields["硬木"][0].click()
            self.assertIn("软木", page.plan[301002])
            self.assertEqual(capacity(PRODUCTS[301002], page.cfg, page.inventory), 60)
            page.choice_fields["软木"][0].click()
            self.assertIn("勾选", page.plan[301002])
            page.save()
            other = HomePage(page.path)
            self.assertEqual(other.cfg["material_order"]["301002"], [])
            page.close()
            other.close()
            app.processEvents()
        cfg = dict(
            defaults(),
            priority=[1600023],
            material_order={"1600023": ["余烬菇", "水霖花"]},
        )
        inv = Inventory(
            {"汁石": 500, "余烬菇": 55, "曼德龙草": 500, "水霖花": 100},
            [],
            {6: "炼金台", 4: "共鸣石台"},
        )
        self.assertEqual(
            capacity(PRODUCTS[1600023], cfg, inv), 11 * PRODUCTS[1600023][4]
        )
        self.assertNotIn("曼德龙草", dispatch(cfg, inventory=inv)[1600023])
        cfg["material_order"]["1600023"].pop()
        self.assertEqual(capacity(PRODUCTS[1600023], cfg, inv), 0)
        self.assertIn("勾选", dispatch(cfg, inventory=inv)[1600023])

    def test_cooking_preview(self):
        qt = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "settings.json")
            page.tabs["烹饪"].click()
            page.wait_mill_box.click()
            pid = 9100805
            self.assertEqual(len(page.ids), 49)
            old = next(p for p in page.ids if cook.BASE.get(p) == 9100801)
            page.table.item(page.ids.index(old), 0).setCheckState(Qt.Checked)
            page.grade_buttons[0].click()
            self.assertFalse(page.strategy_buttons)
            self.assertIn("期望产量", page.expected_labels[9100801].text())
            page.grade_buttons[4].click()
            self.assertEqual(page.pid, pid)
            self.assertEqual(page.cfg["priority"], [pid])
            self.assertEqual(page.ranks[pid], 1)
            page.strategy_buttons["yield"].click()
            self.assertEqual(page.current_mix(pid), (5, 4))
            self.assertIn("16", page.plan[pid])
            page.strategy_buttons["manual"].click()
            self.assertEqual(len(page.grade_boxes), 2)
            page.chance_input.setValue(51)
            self.assertIn("概率不足", page.plan[pid])
            page.chance_input.setValue(50)
            page.material_limit(pid, "完美狼椒粉", 63)
            self.assertIn("门槛", page.plan[pid])
            page.material_limit(pid, "完美狼椒粉", 0)
            page.grade_boxes[1].setCurrentIndex(4)
            self.assertIn("材料不足", page.plan[pid])
            page.grade_boxes[1].setCurrentIndex(3)
            page.save()
            other = HomePage(page.path)
            self.assertEqual(other.cfg, page.cfg)
            self.assertIn("16", other.plan[pid])
            page.close()
            other.close()
            qt.processEvents()

    def test_material_limits_and_preference(self):
        cfg = defaults()
        cfg["priority"] = [303004]
        self.assertIn("勾选", dispatch(cfg)[303004])
        cfg["material_order"] = {"303004": ["水元素微粒", "地元素微粒"]}
        self.assertIn("水元素微粒", dispatch(cfg)[303004])
        cfg["material_limits"] = {"303004": {"水元素微粒": 2485}}
        self.assertIn("地元素微粒", dispatch(cfg)[303004])
        cfg["material_limits"]["303004"]["尘石"] = 1728
        self.assertEqual(dispatch(cfg)[303004], "材料未达门槛")
        cfg["material_limits"]["303004"]["尘石"] = 1727
        self.assertEqual(dispatch(cfg)[303004], "材料未达门槛")
        cfg["material_limits"]["303004"]["尘石"] = 15
        self.assertIn("115", dispatch(cfg)[303004])
        cfg["priority"] = [160002]
        cfg["material_order"]["160002"] = ["火元素微粒", "水元素微粒"]
        cfg["below"] = {"160002": 200}
        self.assertIn("未低于", dispatch(cfg)[160002])
        cfg["below"]["160002"] = 5000
        self.assertIn("火元素微粒", dispatch(cfg)[160002])

    def test_particle_balance(self):
        common, rare = alternatives(160002), alternatives(160009)
        fire, dark = "火元素微粒", "暗元素微粒"
        self.assertEqual(
            (common[fire], common[dark], rare[fire], rare[dark]), (3, 1, 10, 3)
        )
        self.assertEqual(
            balanced_batch(rare, {fire: 1008, dark: 1003}, 1000, 500), (dark, 1)
        )
        self.assertEqual(
            balanced_batch(rare, {fire: 1009, dark: 1000}, 1000, 500), (None, 0)
        )
        self.assertEqual(
            balanced_batch(common, {fire: 1012, dark: 1012}, 1000, 500), (dark, 12)
        )
        self.assertEqual(
            balanced_batch(common, {fire: 1020, dark: 1019}, 1000, 4), (fire, 1)
        )
        inv = Inventory(
            {fire: 1020, dark: 1001}, [], {12: "元素石炉"}, {"光元素微粒": 5000}
        )
        cfg = dict(
            defaults(),
            priority=[160009],
            particle_balance={"160009": {"enabled": True, "floor": 1000}},
        )
        remaining = {}
        self.assertEqual(
            dispatch(cfg, inventory=inv, remaining_stock=remaining)[160009],
            "#12  × 2 · 火元素微粒",
        )
        self.assertEqual(remaining[fire], 1000)
        self.assertEqual(capacity(PRODUCTS[160009], cfg, inv), 2)

    def test_balance_panel_and_minimum(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "cfg.json")
            page.tabs["元素石炉"].click()
            page.table.item(page.ids.index(303004), 0).setCheckState(Qt.Checked)
            field = next(
                f
                for f in page.findChildren(Field)
                if f.accessibleName() == "尘石开工门槛"
            )
            self.assertEqual((field.minimum(), field.value()), (15, 15))
            page.choice_fields["地元素微粒"][0].click()
            page.balance_box.click()
            self.assertFalse(page.choice_fields)
            page.balance_input.setValue(7000)
            self.assertIn("冰元素微粒", page.plan[303004])
            page.save()
            other = HomePage(page.path)
            self.assertEqual(other.cfg, page.cfg)
            page.balance_box.click()
            self.assertTrue(page.choice_fields["地元素微粒"][0].isChecked())
            self.assertIn("地元素微粒", page.plan[303004])
            page.close()
            other.close()
            app.processEvents()

    def test_dynamic_furnace_order_uses_products(self):
        cfg = dict(
            defaults(),
            priority=[160002, 160003],
            material_order={"160002": ["火元素微粒"], "160003": ["冰元素微粒"]},
        )

        def make(queued):
            return Inventory(
                {
                    "地元素微粒": 1,
                    "水元素微粒": 30,
                    "火元素微粒": 300,
                    "冰元素微粒": 3000,
                },
                [(12, 4, 160002, queued, 10, 3)],
                {12: "元素石炉"},
                {"地元素微粒": 1000, "水元素微粒": 1000},
                {12: 2},
            )

        self.assertTrue(dispatch(cfg, inventory=make(0))[160002].startswith("#12"))
        after = dispatch(cfg, inventory=make(50))
        self.assertTrue(after[160003].startswith("#12"))
        self.assertEqual(after[160002], "等待空位")

    def test_material_total_follows_start_amount(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "cfg.json")
            page.choose("工艺")
            row = page.ids.index(302002)
            page.table.setCurrentCell(row, 2)
            self.assertEqual(page.material_totals["硬木"][0].text(), "共计消耗 3 个")
            page.table.cellWidget(row, 5).findChild(Field).setValue(500)
            self.assertEqual(
                page.material_totals["硬木"][0].text(), "共计消耗 1,500 个"
            )
            for group in ("共鸣", "元素石炉"):
                page.choose(group)
                self.assertTrue(page.material_totals)
            page.choose("磨坊")
            self.assertFalse(page.material_totals)
            page.close()
            app.processEvents()

    def test_start_amount_clamp_and_autosave(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "cfg.json")
            page.setAttribute(Qt.WA_DontShowOnScreen, app.platformName() != "offscreen")
            page.resize(1300, 800)
            page.show()
            app.processEvents()
            page.tabs["烹饪"].click()
            pid = page.ids[0]
            field = page.table.cellWidget(0, 5).findChild(Field)
            self.assertEqual(field.maximum(), 50)
            field.setFocus()
            app.processEvents()
            field.selectAll()
            QTest.keyClicks(field, "999")
            self.assertEqual(field.text(), "999")
            page.search.setFocus()
            app.processEvents()
            self.assertEqual(page.cfg["thresholds"][str(pid)], 50)
            page.master.click()
            other = HomePage(page.path)
            self.assertTrue(other.cfg["master"])
            self.assertEqual(other.cfg["thresholds"][str(pid)], 50)
            page.close()
            other.close()
            app.processEvents()

    def test_element_controls_and_zoom(self):
        qt = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "settings.json")
            page.setAttribute(Qt.WA_DontShowOnScreen)
            page.resize(1200, 800)
            page.show()
            page.tabs["元素石炉"].click()
            self.assertEqual(len(page.ids), 16)
            self.assertNotIn(1800001, PRODUCTS)
            page.table.item(page.ids.index(303004), 0).setCheckState(Qt.Checked)
            self.assertEqual(page.furnace_ranks[303004], 1)
            self.assertNotIn(303004, page.ranks)
            self.assertIsNone(page.table.cellWidget(0, 1))
            qt.processEvents()
            controls = page.choice_fields
            controls["地元素微粒"][0].click()
            controls["水元素微粒"][0].click()
            controls["水元素微粒"][1].setValue(1)
            self.assertEqual(controls["地元素微粒"][1].value(), 2)
            self.assertIn("水元素微粒", page.plan[303004])
            page.material_limit(303004, "水元素微粒", 2485)
            self.assertIn("地元素微粒", page.plan[303004])
            controls["地元素微粒"][0].click()
            self.assertIn("未达", page.plan[303004])
            view = page.table.viewport()
            event = QWheelEvent(
                QPoint(50, 50),
                QPoint(),
                QPoint(),
                QPoint(0, -120),
                Qt.NoButton,
                Qt.ControlModifier,
                Qt.NoScrollPhase,
                False,
            )
            qt.sendEvent(view, event)
            self.assertEqual(page.table.rowHeight(0), 60)
            page.table.scrollToBottom()
            qt.processEvents()
            for row in range(page.table.rowCount() - 4, page.table.rowCount()):
                for column in (5, 6):
                    widget = page.table.cellWidget(row, column)
                    rect = page.table.visualItemRect(page.table.item(row, column))
                    self.assertLessEqual(
                        abs(widget.geometry().center().y() - rect.center().y()), 1
                    )
            self.assertEqual(page.table.horizontalHeaderItem(5).text(), "起做")
            self.assertEqual(page.table.horizontalHeaderItem(6).text(), "低于起做")
            page.table.cellWidget(0, 6).findChild(Field).setValue(5000)
            self.assertEqual(page.cfg["below"]["303004"], 5000)
            page.save()
            other = HomePage(page.path)
            self.assertEqual(other.table.card_size, 56)
            self.assertEqual(other.cfg, page.cfg)
            self.assertEqual(other.plan, page.plan)
            page.close()
            other.close()

    def test_workbench_and_furnace_share_softwood(self):
        cfg = defaults()
        cfg["priority"] = [302001, 301001]
        for wood, expected, left in [(1505, "材料不足", 5), (1506, "#12  × 1", 0)]:
            with self.subTest(wood=wood):
                inv = Inventory.parse(
                    f"HOME|软木~{wood}|B~1~工作台~4~42|B~12~元素石炉~4~73|END"
                )
                remaining = {}
                plan = dispatch(cfg, inventory=inv, remaining_stock=remaining)
                self.assertEqual(plan[302001], "#01  × 500")
                self.assertEqual(plan[301001], expected)
                self.assertEqual(remaining["软木"], left)
                self.assertEqual(inv.bag["软木"], wood)

    def test_mid_step_collection_and_replan(self):
        from unittest.mock import Mock, call

        def snapshot(count, queue):
            return Inventory.parse(f"HOME|青铜锭~{count}|B~1~工作台~1~42|{queue}END")

        ready = snapshot(20, "Q~1~11~304006~50~0~4|")
        again = snapshot(70, "Q~1~12~304006~2~0~4|")
        after = snapshot(72, "")
        ui = Mock()
        ui.read_stable.side_effect = [ready, again, after]
        review = ProductionReview()
        review.submitted.add(800018)
        cfg = defaults()
        cfg["priority"] = [800018, 800021]

        def plan(inv, done):
            return dispatch(
                dict(cfg, priority=[p for p in cfg["priority"] if p not in done]),
                inventory=inv,
            )

        self.assertEqual(review.before_step(ui, plan), {800021: "#01  × 18"})
        self.assertEqual(
            [c for c in ui.method_calls if c != call.out_of_combat()],
            [call.read_stable(), call.return_to_hub(), call.collect_all()] * 2
            + [call.read_stable()],
        )
        ui.read_stable.side_effect = [ready, ready]
        self.assertIsNone(review.before_step(ui, plan))
        ui.out_of_combat.return_value = False
        self.assertIsNone(review.before_step(ui, plan))
        self.assertEqual(ui.collect_all.call_count, 3)

    def test_live_pause_and_resume(self):
        from unittest.mock import Mock

        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "test.json")
            page.session = Mock(owned=True)
            page.cfg["master"] = True
            page.cfg["priority"] = [800021]
            page.reader = Mock()
            page.reader.read.side_effect = [
                Inventory.parse("HOME|青铜锭~20|B~1~工作台~1|Q~1~3~304006~50~0~4|END"),
                Inventory.parse("HOME|青铜锭~70|B~1~工作台~1|END"),
                ValueError(),
            ]
            page.show()
            page.poll_snapshot()
            self.assertEqual(page.plan[800021], "等待一键收获")
            page.poll_snapshot()
            self.assertEqual(page.plan[800021], "#01  × 17")
            page.poll_snapshot()
            self.assertEqual(page.plan[800021], "等待复核")
            self.assertIsNone(page.reader)
            page.close()
            app.processEvents()

    def test_stock_claim_is_counted_once(self):
        cfg = defaults()
        cfg["priority"] = [800021]
        cfg["material_limits"] = {"800021": {"青铜锭": 69}}
        before = Inventory.parse(
            "HOME|青铜锭~20|B~1~工作台|Q~2~1~304006~50~450|Q~2~2~304006~0~500|END"
        )
        after = Inventory.parse("HOME|青铜锭~70|B~1~工作台|END")
        self.assertEqual(before.text("青铜锭"), "20+50")
        self.assertEqual(before.total, after.total)
        self.assertIn("门槛", dispatch(cfg, inventory=before)[800021])
        self.assertIn("门槛", dispatch(cfg, inventory=after)[800021])
        cfg["material_limits"]["800021"]["青铜锭"] = 66
        self.assertIn("门槛", dispatch(cfg, inventory=before)[800021])
        self.assertEqual(dispatch(cfg, inventory=after)[800021], "#01  × 1")
        cfg["material_limits"]["800021"]["青铜锭"] = 70
        self.assertIn("门槛", dispatch(cfg, inventory=before)[800021])

    def test_element_limits_are_independent(self):
        cfg = defaults()
        cfg["priority"] = [160002, 160003]
        cfg["material_order"] = {"160002": ["火元素微粒"], "160003": ["火元素微粒"]}
        raw = "HOME|地元素微粒~850|水元素微粒~850|火元素微粒~5000|B~12~元素石炉|L~地元素微粒~1000|L~水元素微粒~2000|Q~12~1~160002~20~29|END"
        inv = Inventory.parse(raw)
        self.assertEqual(inv.total["地元素微粒"], 870)
        self.assertEqual(inv.room("地元素微粒"), 1)
        plan = dispatch(cfg, inventory=inv)
        self.assertEqual(plan[160002], "#12  × 1 · 火元素微粒")
        self.assertEqual(plan[160003], "#12  × 500 · 火元素微粒")
        cfg["below"] = {"160002": 870}
        self.assertIn("未低于", dispatch(cfg, inventory=inv)[160002])
        full = Inventory.parse(raw.replace("~20~29", "~50~0"))
        self.assertIn("90%", dispatch(cfg, inventory=full)[160002])
        full.limits.clear()
        self.assertIn("未读到上限", dispatch(cfg, inventory=full)[160002])

    def test_salt_and_resonance_triggers(self):
        cfg = dict(
            defaults(), priority=[9100101], mill=[mill.SALT], below={"400701": 100}
        )
        inv = Inventory(
            {"盐": 60, "尘石": 9000}, [(14, 1, mill.SALT, 10, 30)], {14: "磨坊"}
        )
        cycle = mill.Cycle()
        cycle.update(cfg, inv)
        self.assertEqual(cycle.unstarted, 0)
        self.assertEqual(mill.plan(cfg, inv.bag, 3, inv), [])
        self.assertEqual(mill.projected_stock(cfg, inv, cycle)["盐"], 100)
        cfg["below"]["400701"] = 101
        cycle.update(cfg, inv)
        self.assertEqual(cycle.unstarted, 500)
        self.assertEqual([b.count for b in mill.plan(cfg, inv.bag, 3, inv)], [500])
        self.assertEqual(mill.projected_stock(cfg, inv, cycle)["盐"], 600)
        cfg["below"]["400701"] = 601
        self.assertEqual([b.count for b in mill.plan(cfg, inv.bag, 3, inv)], [500, 500])
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "settings.json")
            page.inventory = Inventory(
                {"普通的星结卡": 40, "细碎的星结之辉": 40, "盐": 60, "尘石": 9000},
                [(4, 1, 501001, 10, 0)],
                {4: "共鸣石台", 14: "磨坊"},
            )
            page.choose("磨坊")
            page.table.item(page.ids.index(mill.SALT), 0).setCheckState(Qt.Checked)
            page.salt_field.setValue(60)
            self.assertFalse(page.mill_orders)
            page.salt_field.setValue(61)
            self.assertEqual(len(page.mill_orders), 1)
            page.choose("共鸣")
            self.assertEqual(page.table.horizontalHeaderItem(5).text(), "起做")
            self.assertEqual(page.table.horizontalHeaderItem(6).text(), "低于起做")
            page.table.item(page.ids.index(501001), 0).setCheckState(Qt.Checked)
            field = page.table.cellWidget(page.ids.index(501001), 6).findChild(Field)
            field.setValue(50)
            self.assertIn("未低于", page.plan[501001])
            field.setValue(1000)
            self.assertIn("× 20", page.plan[501001])
            self.assertEqual(page.ranks[501001], 1)
            page.save()
            other = HomePage(page.path)
            self.assertEqual(other.cfg["below"], {"400701": 61, "501001": 1000})
            page.close()
            other.close()
            app.processEvents()

    def test_mill_start_per_grade_per_slot_and_cooking(self):
        cfg = dict(defaults(), mill=[400101], mill_start=100, wait_mill=True, priority=[9100101])
        inv = Inventory({"普通金麦": 1797, "优质金麦": 297, "臻品金麦": 300}, [], {14:"磨坊",27:"料理铺"})
        cycle = mill.Cycle()
        cycle.update(cfg, inv)
        self.assertEqual([b.count for b in mill.plan(cfg,inv.bag,4)], [500,100])
        self.assertEqual(cycle.unstarted,600)
        projected = mill.projected_stock(cfg,inv,cycle)
        self.assertEqual(projected["普通金麦面粉"],500)
        self.assertEqual(projected["优质金麦面粉"],0)
        self.assertEqual(projected["臻品金麦面粉"],100)
        remaining = Inventory({"普通金麦":297,"优质金麦":297}, [], {14:"磨坊",27:"料理铺"})
        cycle.update(cfg,remaining)
        self.assertFalse(cycle.waiting)
        self.assertFalse(mill.plan(cfg,remaining.bag,4))
        cfg["mill_start"]=99
        cycle.update(cfg,remaining)
        self.assertEqual(cycle.unstarted,198)

    def test_wheat_reserve_per_grade_and_mill_cycle(self):
        cfg = dict(
            defaults(), priority=[9100101], mill=[400101], mill_start=100,
            wait_mill=True, mill_wheat_reserve=400,
        )
        buildings = {14: "磨坊", 27: "料理铺"}
        inv = Inventory({"普通金麦": 2200, "优质金麦": 600}, [], buildings)
        cycle = mill.Cycle()
        cycle.update(cfg, inv)
        self.assertEqual(cycle.unstarted, 800)
        planned = mill.plan(cfg, cycle.stock(inv.bag), 4, inv)
        self.assertEqual(
            [(b.pid, b.count) for b in planned],
            [(400101, 500), (400102, 200), (400101, 100)],
        )
        projected = mill.projected_stock(cfg, inv, cycle)
        self.assertEqual(projected["普通金麦面粉"], 600)
        self.assertEqual(projected["普通金麦"], 400)
        self.assertEqual(inv.bag["普通金麦"], 2200)
        # A harvest may top up the final slot but cannot add another slot.
        more = Inventory({"普通金麦": 4000}, [], buildings)
        cycle.update(cfg, more)
        self.assertEqual(cycle.unstarted, 1000)
        self.assertEqual(cycle.deferred, 200)
        self.assertEqual(
            [b.count for b in mill.plan(cfg, cycle.stock(more.bag), 4)], [500, 500]
        )
        low = Inventory({"普通金麦": 699}, [], buildings)
        cycle.update(cfg, low)
        self.assertFalse(cycle.waiting)
        self.assertFalse(mill.plan(cfg, low.bag, 4))
        self.assertEqual(mill.projected_stock(cfg, low, cycle)["普通金麦面粉"], 0)
        cfg["mill_wheat_reserve"] = 399
        cycle.update(cfg, low)
        self.assertEqual(cycle.unstarted, 100)

    def test_wheat_reserve_field_updates_preview_and_saves(self):
        qt = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "settings.json")
            page.inventory = Inventory({"普通金麦": 700}, [], {14: "磨坊"})
            page.choose("磨坊")
            page.table.item(page.ids.index(400101), 0).setCheckState(Qt.Checked)
            self.assertEqual(page.wheat_field.value(), 3)
            page.wheat_field.setValue(400)
            self.assertEqual(page.table.item(page.ids.index(400101), 4).text(), "100")
            self.assertEqual([b.count for b in page.mill_orders], [100])
            other = HomePage(page.path)
            self.assertEqual(other.cfg["mill_wheat_reserve"], 400)
            page.wheat_field.setValue(800)
            self.assertFalse(page.mill_orders)
            page.wheat_field.setValue(3)
            self.assertEqual([b.count for b in page.mill_orders], [233])
            self.assertEqual(mill.wheat_reserve({"mill_wheat_reserve": 3}), 0)
            other.close()
            page.close()
            qt.processEvents()

    def test_global_mill_start_field(self):
        qt = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder)/"settings.json")
            page.inventory = Inventory({"普通金麦":300},[],{14:"磨坊"})
            page.cfg["mill"]=[400101]
            page.choose("磨坊")
            page.show()
            qt.processEvents()
            field = page.mill_start
            self.assertTrue(field.isVisible())
            self.assertEqual(field.value(),1)
            field.setValue(100)
            self.assertEqual([b.count for b in page.mill_orders],[100])
            field.setFocus()
            field.selectAll()
            QTest.keyClicks(field,"999")
            page.search.setFocus()
            qt.processEvents()
            self.assertEqual(field.value(),500)
            self.assertFalse(page.mill_orders)
            page.choose("工艺")
            self.assertTrue(field.isHidden())
            other=HomePage(page.path)
            self.assertEqual(other.mill_start.value(),500)
            other.close()
            page.close()
            qt.processEvents()

    def test_mill_all_grades(self):
        cfg = {"mill": [400101, 400201], "thresholds": {"400101": 500}}
        orders = mill.plan(
            cfg, {"普通金麦": 1503, "臻品金麦": 960, "完美新月薯": 240}, 5
        )
        self.assertEqual(
            [(b.pid, b.count) for b in orders],
            [(400101, 500), (400105, 320), (400204, 80), (400101, 1)],
        )
        self.assertEqual(mill.plan(cfg, {}, 0), [])
        qt = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "settings.json")
            page.tabs["磨坊"].click()
            self.assertEqual(len(page.ids), 7)
            page.table.item(0, 0).setCheckState(Qt.Checked)
            self.assertFalse(page.ranks)
            self.assertEqual(page.table.cellWidget(0, 5).findChild(Field).value(), 1)
            self.assertEqual(page.table.cellWidget(0, 6).findChild(Field).value(), 0)
            self.assertFalse(page.table.manual_order)
            self.assertFalse(page.mill_orders)
            page.inventory = Inventory(SAMPLE.bag, [], {14: "磨坊"})
            page.fill()
            self.assertTrue(page.mill_orders)
            page.save()
            other = HomePage(page.path)
            self.assertEqual(page.cfg["mill"], other.cfg["mill"])
            page.close()
            other.close()
            qt.processEvents()

    def test_slots_and_eligibility(self):
        cfg = defaults()
        cfg["priority"] = [302002, 800021]
        self.assertEqual(dispatch(cfg)[302002], "等待空位")
        after = Inventory(
            SAMPLE.total, [], {1: "工作台", 21: "工作室"}, capacities={1: 4, 21: 2}
        )
        plan = dispatch(cfg, inventory=after)
        self.assertEqual(plan[302002], "#21  × 500")
        self.assertEqual(plan[800021], "#01  × 50")
        cfg["priority"] = [302002, 800005, 800008]
        self.assertEqual(dispatch(cfg, inventory=after)[800008], "等待空位")

    def test_reservations_and_threshold(self):
        cfg = defaults()
        after = Inventory(SAMPLE.total, [], {1: "工作台"})
        cfg["priority"] = [800018, 800002]
        self.assertEqual(dispatch(cfg, inventory=after)[800002], "材料不足")
        cfg["thresholds"]["800018"] = 26
        self.assertEqual(dispatch(cfg, inventory=after)[800002], "#01  × 25")

    def test_returned_seeds_recheck_and_reserve(self):
        cfg = {"master": True, "buildings": [0]}
        bag = {"普通金麦种子": 400, "卓越金麦种子": 5, "优质金麦种子": 3}
        full = Inventory(bag, [], {})
        full.seed_slots = {i: ("?", 1, 5) for i in range(1, 13)}
        rotation = farm.Rotation()
        self.assertIsNone(farm.next_seed(lambda: full, cfg, rotation))
        full.seed_slots = {1: ("普通金麦种子", 3, 8)}
        self.assertIsNone(farm.next_seed(lambda: full, cfg, rotation))
        full.seed_slots = {1: ("卓越金麦种子", 3, 8)}
        step = farm.next_seed(lambda: full, cfg, rotation)
        self.assertEqual(
            (step.name, step.quantity, step.new_slot), ("卓越金麦种子", 5, False)
        )
        free = Inventory({"普通金麦种子": 400, "优质金麦种子": 3}, [], {})
        free.seed_slots = {}
        step = farm.next_seed(lambda: free, cfg, rotation)
        self.assertEqual(
            (step.name, step.quantity, step.new_slot), ("优质金麦种子", 3, True)
        )
        self.assertIsNone(
            farm.next_seed(lambda: full, dict(cfg, master=False), rotation)
        )
        self.assertIsNone(farm.next_seed(lambda: Inventory(bag, [], {}), cfg, rotation))
        parsed = Inventory.parse("HOME|普通金麦种子~500|B~1~工作台|H~12|S~1~5~3~?|END")
        self.assertEqual(parsed.seed_slots, {1: ("?", 5, 3)})

    def test_daily_seed_record(self):
        day = date(2026, 12, 25)
        with TemporaryDirectory() as folder:
            old = Path(folder) / "2026-12-25.json"
            old.write_text(
                '{"basis":"deposits","added":{"金麦":500},"planted":{"金麦":42}}',
                "utf8",
            )
            rot = farm.Rotation(folder, lambda: day)
            self.assertFalse(rot.totals)
            name = "普通金麦种子"
            before = Inventory({name: 500}, [], {})
            before.seed_slots = {}
            after = Inventory({name: 400}, [], {})
            after.seed_slots = {1: (name, 1, 100)}
            for snap in [before, after]:
                farm.next_seed(
                    lambda snap=snap: snap, {"master": True, "buildings": [0]}, rot
                )
            self.assertFalse(rot.totals)
            rot.record(farm.Seed(name, 500, 0, "补种", 100), after)
            self.assertIn('"金麦":42', old.read_text("utf8"))
            restored = farm.Rotation(folder, lambda: day)
            self.assertEqual(restored.totals, {"金麦": 100})
            day = date(2026, 12, 26)
            restored.rollover()
            self.assertFalse(restored.totals)

    def test_capacity_uses_all_claimable_materials(self):
        inv = Inventory(
            {"青铜锭": 800, "地元素微粒": 750, "火元素微粒": 900},
            [(2, 1, 304006, 200, 100)],
            {2: "熔炉"},
        )
        cfg = defaults()
        self.assertEqual(capacity(PRODUCTS[800021], cfg, inv), 250)
        self.assertEqual(inv.text("青铜锭"), "800+200")
        self.assertEqual(inv.text("软木"), "0")
        self.assertEqual(inv.text("地元素微粒"), "750")
        inv.bag["青铜锭"] = 0
        self.assertEqual(inv.text("青铜锭"), "0+200")
        self.assertEqual(capacity(PRODUCTS[160003], cfg, inv), 0)
        cfg["material_order"] = {"160003": ["地元素微粒"]}
        self.assertEqual(capacity(PRODUCTS[160003], cfg, inv), 250)
        cfg["material_order"]["160003"].append("火元素微粒")
        self.assertEqual(capacity(PRODUCTS[160003], cfg, inv), 550)

    def test_seed_rotation(self):
        bag = {"普通" + k + "种子": 500 for k in farm.ROTATION + farm.PRIORITY}
        inv = Inventory(bag, [], {})
        inv.seed_slots = {}
        steps = [s for s in farm.schedule(inv, {}).rows if s.quantity]
        self.assertEqual(len(steps), 7)
        self.assertEqual(sum(s.quantity for s in steps), 1048)
        self.assertEqual([farm.crop(s.name) for s in steps[:2]], ["红茄", "派派"])
        self.assertTrue(all(0 < s.quantity <= s.bag for s in steps))
        new = Inventory(
            {
                "普通丰盈玉米种子": 500,
                "普通金麦种子": 500,
                "普通新月薯种子": 500,
                "普通玉米粉": 1,
                "普通金麦": 3,
            },
            [],
            {},
        )
        new.seed_slots = {i: (f"其他{i}种子", 1, 20) for i in range(1, 8)}
        rows = farm.schedule(new, {}).rows
        self.assertEqual([s.name for s in rows if s.quantity], ["普通新月薯种子"])
        self.assertEqual(sum(s.new_slot for s in rows), 1)

    def test_farm_counts_stew_and_lasagna_once_across_qualities(self):
        cfg = dict(
            defaults(),
            master=True,
            buildings=[0],
            priority=[9101005, 9101001, 9101803],
            mill_wheat_reserve=400,
            farm={"kinds": 2},
        )
        seeds = {"普通" + k + "种子": 300 for k in farm.DEFAULT_CROPS}
        bag = seeds | {
            "普通金麦": 580,
            "普通丰盈玉米": 179,
            "优质丰盈玉米": 1,
            "优质玉米粉": 1,
            "臻品红茄酱": 120,
            "普通派派粉": 40,
            "普通派派": 120,
            "普通糖心包菜": 10,
            "完美糖心包菜": 4,
            "卓越新月薯泥": 48,
            "普通狼椒粉": 32,
        }
        inv = Inventory(bag, [(14, 7, 400401, 40, 20, 3)], {14: "磨坊"})
        inv.seed_slots = {}
        supply = farm.supplies(inv, cfg)
        self.assertEqual(
            {k: v.rounds for k, v in supply.items()},
            {
                "红茄": 45,
                "派派": 20,
                "丰盈玉米": 30,
                "金麦": 10,
                "新月薯": 12,
                "狼椒": 16,
                "糖心包菜": 7,
            },
        )
        rotation = farm.Rotation()
        rotation.totals["糖心包菜"] = 10000
        self.assertEqual(
            farm.next_seed(lambda: inv, cfg, rotation).name, "普通糖心包菜种子"
        )
        inv.seed_slots[1] = ("普通糖心包菜种子", 1, 100)
        step = farm.next_seed(lambda: inv, cfg, rotation)
        self.assertEqual(step.quantity, 300)
        self.assertFalse(any(s.slot for s in farm.schedule(inv, cfg).rows))

        inv = Inventory(bag | {"臻品红茄酱": 0, "普通派派粉": 0, "普通派派": 0}, [], {})
        inv.seed_slots = {}
        rows = farm.schedule(inv, cfg).rows
        self.assertEqual(
            [farm.crop(s.name) for s in rows if s.quantity][:2], ["红茄", "派派"]
        )

    def test_live_seed_yield_and_return_duration(self):
        inv = Inventory.parse(
            "HOME|普通金麦种子~500|B~14~磨坊~4|F~92~1000~1000|"
            "Y~1~金麦~1~900~4~2000~1000~2000|Y~2~金麦~2~900~4~1500~2000~0|"
            "G~1~10|H~12|S~1~1~10~普通金麦种子|END"
        )
        spec = farm.growth(inv, "金麦")
        self.assertEqual(spec.seconds, 810)
        self.assertAlmostEqual(spec.same_grade, 3.28)
        self.assertEqual((spec.returned, spec.promoted), (.1, .2))
        plan = farm.schedule(inv, {})
        # Ten stored seeds and only future returns for the ten already planted.
        full = (810 + .2 * 810 / .8) / .9
        self.assertAlmostEqual(plan.base_hours, 10 * 810 / 92 / 3600)
        self.assertAlmostEqual(plan.hours, (20 * full - 10 * 810) / 92 / 3600)
        self.assertAlmostEqual(plan.after_hours, (102 * full - 10 * 810) / 92 / 3600)
        self.assertEqual(plan.rows[0].quantity, 82)
        self.assertLess(plan.after_hours, 1)

    def test_inventory_precedes_grade_and_duration(self):
        inv = Inventory({"臻品金麦种子": 2000, "普通丰盈玉米种子": 2000,
                         "卓越丰盈玉米种子": 1, "优质金麦面粉": 600}, [], {})
        inv.seed_slots = {}
        inv.fields = 10
        expected = [("卓越丰盈玉米种子", 1), ("普通丰盈玉米种子", 4), ("臻品金麦种子", 5)]
        self.assertEqual(farm.schedule(inv, {}).target, expected)
        inv.growth_reduction = 1000
        self.assertEqual(farm.schedule(inv, {}).target, expected)
        inv.fields = 0
        self.assertFalse(farm.schedule(inv, {}).target)

    def test_seed_threshold_and_reserve_for_returns(self):
        inv = Inventory({"普通金麦种子": 5000}, [], {})
        inv.fields = 10
        cfg = {"farm": {"below": 5, "selected": ["金麦"]}}
        inv.seed_slots = {1: ("普通金麦种子", 1, 5)}
        self.assertFalse(farm.schedule(inv, cfg).rows[0].quantity)
        inv.seed_slots[1] = ("普通金麦种子", 1, 4)
        step = farm.schedule(inv, cfg).rows[0]
        self.assertEqual((step.quantity, step.new_slot), (6, False))
        inv.seed_slots = {i: (f"其他{i}种子", 1, 20) for i in range(1, 9)}
        plan = farm.schedule(inv, cfg)
        self.assertTrue(plan.warning)
        self.assertFalse(any(s.quantity for s in plan.rows))

    def test_healthy_queue_ignores_returns_and_inventory_inversions(self):
        inv = Inventory({"普通新月薯种子": 50, "普通金麦面粉": 600}, [], {})
        inv.fields = 10
        inv.seed_slots = {1: ("普通金麦种子", 1, 5), 2: ("卓越金麦种子", 3, 1)}
        self.assertFalse(any(s.quantity for s in farm.schedule(inv, {}).rows))
        inv.seed_slots[1] = ("普通金麦种子", 1, 3)
        self.assertTrue(any(s.quantity for s in farm.schedule(inv, {}).rows))

    def test_full_deposit_never_withdraws_protected_stacks(self):
        inv = Inventory({"普通红茄种子": 70, "优质派派种子": 9, "普通派派种子": 50}, [], {})
        inv.fields = 10
        inv.seed_slots = {1: ("普通金麦种子", 1, 8), 2: ("普通狼椒种子", 1, 4),
                          3: ("卓越红茄种子", 3, 2), 4: ("普通派派种子", 1, 99)}
        for goal in (0, 1, 168):
            cfg = {"farm": {"selected": ["金麦", "红茄", "派派"], "hours": goal}}
            plan = farm.schedule(inv, cfg)
            self.assertEqual(dict(plan.target)["普通派派种子"], 149)
            self.assertEqual(dict(plan.target)["普通红茄种子"], 70)
            self.assertEqual(dict(plan.target)["优质派派种子"], 9)
            self.assertFalse(any(s.slot in (2, 3, 4) for s in plan.rows))
        self.assertFalse(any(s.slot for s in farm.changes(inv, [], {"红茄", "派派"})))

    def test_manual_hours_and_retry_interval(self):
        inv = Inventory({"普通金麦种子": 500}, [], {})
        inv.seed_slots = {}
        inv.fields = 10
        cfg = {"master": True, "buildings": [0], "farm": {"hours": 3.5}}
        plan = farm.schedule(inv, cfg)
        self.assertGreaterEqual(plan.after_hours, 3.5)
        self.assertLess(plan.after_hours, 3.55)
        self.assertLess(plan.after_base, 3.5)
        inv.seed_slots = {1: ("普通金麦种子", 1, plan.target[0][1] - 1)}
        self.assertFalse(any(s.quantity for s in farm.schedule(inv, cfg).rows))
        inv.seed_slots = {}
        from unittest.mock import patch
        with TemporaryDirectory() as folder:
            rot = farm.Rotation(folder)
            with patch.object(farm.time, "time", return_value=100):
                rot.start_visit(cfg)
            with patch.object(farm.time, "time", return_value=156):
                self.assertIsNone(farm.next_seed(lambda: inv, cfg, farm.Rotation(folder)))
            with patch.object(farm.time, "time", return_value=1001):
                self.assertTrue(farm.next_seed(lambda: inv, cfg, farm.Rotation(folder)))

    def test_farm_hour_setting_saved_and_zero_restores_auto(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "farm.json")
            page.choose("耕作小屋")
            page.farm_hours.setValue(4.5)
            self.assertFalse(page.farm_below.isEnabled())
            other = HomePage(page.path)
            self.assertEqual(other.farm_hours.value(), 4.5)
            other.farm_hours.setValue(0)
            self.assertTrue(other.farm_below.isEnabled())
            other.close()
            page.close()
            app.processEvents()

    def test_script_only_daily_deposits_are_read_only(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "farm.json")
            inv = Inventory({"普通丰盈玉米种子": 300}, [], {})
            inv.seed_slots = {}
            page.inventory = inv
            page.tabs["耕作小屋"].click()
            page.show()
            app.processEvents()
            corn = page.plants.index("丰盈玉米")
            self.assertIsNone(page.table.cellWidget(corn, 5))
            self.assertFalse(page.table.item(corn, 5).flags() & Qt.ItemIsEditable)
            self.assertEqual(page.table.item(corn, 5).text(), "0")
            worker = farm.Rotation(page.path.parent / "home_farm_daily")
            worker.record(farm.Seed("普通丰盈玉米种子", 435, 0, "补种", 135), inv)
            page.check_farm_day()
            self.assertEqual(page.table.item(corn, 5).text(), "135")
            page.close()

    def test_farm_table_shows_weighted_order_and_costs(self):
        qt = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "farm.json")
            page.cfg["priority"] = [9101005, 9101805]
            inv = Inventory(
                {
                    "普通金麦种子": 150,
                    "普通丰盈玉米种子": 150,
                    "普通红茄种子": 100,
                    "普通金麦面粉": 60,
                    "臻品玉米粉": 60,
                    "普通红茄酱": 100,
                },
                [],
                {},
            )
            inv.seed_slots = {}
            page.inventory = inv
            page.choose("耕作小屋")
            wheat, corn, tomato = (
                page.plants.index(c) for c in ("金麦", "丰盈玉米", "红茄")
            )
            self.assertLess(wheat, tomato)
            self.assertLess(tomato, corn)
            self.assertEqual(page.table.item(wheat, 6).text(), "10 轮")
            self.assertEqual(page.table.item(corn, 6).text(), "30 轮")
            self.assertIn("红茄酱 × 4", page.table.item(tomato, 6).toolTip())
            self.assertEqual(page.table.item(wheat, 4).text(), "+24")
            self.assertEqual(page.table.item(tomato, 4).text(), "+100")
            page.close()
            qt.processEvents()

    def test_farm_checkbox_covers_all_grades(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "farm.json")
            inv = Inventory({"普通红茄种子": 50, "臻品红茄种子": 5}, [], {})
            inv.seed_slots = {}
            page.inventory = inv
            page.tabs["耕作小屋"].click()
            i = page.plants.index("红茄")
            self.assertEqual(page.table.item(i, 4).text(), "+55")
            self.assertIn("臻品红茄种子  +5", page.table.item(i, 4).toolTip())
            self.assertIn("小时", page.box_after.text())
            QTest.mouseClick(
                page.table.viewport(),
                Qt.LeftButton,
                pos=page.table.visualItemRect(page.table.item(i, 0)).center(),
            )
            self.assertEqual(page.table.item(i, 4).text(), "—")
            self.assertFalse(any(s.quantity for s in page.seed_rows))
            page.save()
            other = HomePage(page.path)
            self.assertNotIn("红茄", other.cfg["farm"]["selected"])
            page.close()
            other.close()
            app.processEvents()

    def test_controls_and_save(self):
        qt = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "sample.json")
            for tab in page.tabs.values():
                tab.click()
            self.assertEqual(page.group, "奇波餐桌")
            self.assertEqual(len(page.foods), 68)
            page.inventory = Inventory({"余烬菇": 4, "强效的余烬菇": 8}, [], {})
            page.search.setText("强效的余烬菇")
            self.assertEqual(page.ids, ["余烬菇"])
            self.assertEqual(page.table.item(0, 3).text(), "12")
            page.search.setText("普通小份波波饼")
            self.assertEqual(
                [page.table.horizontalHeaderItem(i).text() for i in range(4)],
                ["选择", "优先级", "料理", "库存"],
            )
            self.assertEqual(page.table.item(0, 2).data(Qt.UserRole + 2), "小份波波饼")
            page.show()
            qt.processEvents()
            self.assertFalse(page.table.grab().isNull())
            page.table.item(0, 0).setCheckState(Qt.Checked)
            self.assertEqual(page.cfg["dining"]["foods"], ["小份波波饼"])
            page.dining_grade("小份波波饼", "普通小份波波饼", False)
            page.search.clear()
            page.inventory = Inventory(
                {"普通小份波波饼": 10, "优质小份波波饼": 20, "红果": 25}, [], {}
            )
            page.fill()
            self.assertEqual(page.ids[:2], ["小份波波饼", "红果"])
            self.assertEqual(page.table.item(0, 3).text(), "30")
            page.sort_by(3)
            self.assertEqual(page.ids[0], "小份波波饼")
            page.sort_by(3)
            self.assertEqual(page.ids[-1], "小份波波饼")
            page.sort_by(1)
            self.assertEqual(page.ids[0], "小份波波饼")
            page.inventory = SAMPLE
            page.tabs["耕作小屋"].click()
            self.assertEqual(len(set(page.plants)), page.table.rowCount())
            self.assertEqual(page.plants.count("脆心红萝"), 1)
            self.assertEqual(
                page.table.item(page.plants.index("脆心红萝"), 2).text(), "97"
            )
            page.building(0, True)
            page.tabs["工艺"].click()
            page.master.click()
            page.orders.click()
            page.search.setText("苗鸡木雕")
            page.table.item(0, 0).setCheckState(Qt.Checked)
            page.table.cellWidget(0, 5).findChild(Field).setValue(15)
            page.table.cellWidget(0, 1).findChild(Field).setValue(4)
            page.search.clear()
            page.all_groups.click()
            self.assertEqual(page.ids, [800001])
            self.assertEqual(page.ranks[800001], 4)
            page.save()
            other = HomePage(page.path)
            self.assertEqual(other.cfg, page.cfg)
            self.assertEqual(other.cfg["thresholds"]["800001"], 15)
            self.assertIn(0, other.cfg["buildings"])
            page.close()
            other.close()
            qt.processEvents()

    def test_local_priority(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "settings.json")
            for group, p in [("工艺", 800001), ("烹饪", 9103501), ("工艺", 800005)]:
                page.choose(group)
                page.table.item(page.ids.index(p), 0).setCheckState(Qt.Checked)
            self.assertEqual(page.ranks, {800001: 1, 9103501: 1, 800005: 2})
            page.reorder(800005, 1)
            self.assertEqual(page.cfg["priority"], [800005, 9103501, 800001])
            self.assertEqual(page.ranks[9103501], 1)
            page.all_groups.click()
            page.drag_rows(page.ids.index(800001), page.ids.index(9103501))
            self.assertEqual(page.ranks[800001], 2)
            page.drag_rows(page.ids.index(800001), page.ids.index(800005))
            self.assertEqual(page.ranks, {800001: 1, 9103501: 1, 800005: 2})
            page.save()
            other = HomePage(page.path)
            self.assertEqual(other.ranks, page.ranks)
            page.close()
            other.close()
            app.processEvents()

    def test_drag_then_enter_duplicate_rank(self):
        qt = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "settings.json")
            page.setAttribute(Qt.WA_DontShowOnScreen)
            page.resize(1300, 800)
            page.show()
            qt.processEvents()
            table = page.table
            first = page.ids[:3]

            def point(i, j=2):
                return table.visualItemRect(table.item(i, j)).center()

            QTest.mousePress(table.viewport(), Qt.LeftButton, pos=point(0))
            QTest.mouseMove(table.viewport(), point(2))
            QTest.mouseRelease(table.viewport(), Qt.LeftButton, pos=point(2))
            self.assertEqual(page.ids[:3], first[1:] + first[:1])
            rank = table.cellWidget(2, 1).findChild(Field)
            rank.setFocus()
            rank.selectAll()
            QTest.keyClicks(rank, "1")
            QTest.keyClick(rank, Qt.Key_Return)
            qt.processEvents()
            self.assertEqual(page.ids[:3], first)
            self.assertEqual(len(page.ranks), len(set(page.ranks.values())))
            QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=point(1, 0))
            self.assertIn(first[1], page.cfg["priority"])
            for prod in PRODUCTS.values():
                for name in [prod[1], *prod[-1]]:
                    self.assertEqual(art(name)[0].isNull(), name not in INDEX, name)
            page.close()

    def test_sort_and_clear(self):
        qt = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            page = HomePage(Path(folder) / "settings.json")
            page.setAttribute(Qt.WA_DontShowOnScreen)
            page.resize(1300, 800)
            page.show()
            qt.processEvents()
            table = page.table

            def check_quality(ids):
                stars = [PRODUCT_STATS[k][2] for k in ids]
                self.assertEqual(stars, sorted(stars, reverse=True))

            check_quality(page.ids)
            self.assertFalse(page.ranks)
            pid = page.ids[4]
            field = table.cellWidget(4, 1).findChild(Field)
            self.assertEqual(field.text(), "-")
            field.setFocus()
            field.selectAll()
            QTest.keyClicks(field, "12")
            QTest.keyClick(field, Qt.Key_Return)
            self.assertEqual(page.ranks[pid], 12)
            self.assertEqual(page.ids[0], pid)
            page.sort_by(3)
            values = [PRODUCT_STATS[k][3] for k in page.ids]
            self.assertEqual(values, sorted(values, reverse=True))
            page.sort_by(2)
            self.assertEqual(page.ids[0], pid)
            check_quality(page.ids[1:])
            QTest.keyClick(table.cellWidget(0, 1).findChild(Field), Qt.Key_Delete)
            self.assertFalse(page.ranks)
            check_quality(page.ids)
            self.assertEqual(set(PRODUCT_STATS), set(PRODUCTS))
            for k, (limit, now, _, _) in PRODUCT_STATS.items():
                self.assertEqual(limit, PRODUCTS[k][3])
                self.assertTrue(0 <= now <= limit)
            page.close()
