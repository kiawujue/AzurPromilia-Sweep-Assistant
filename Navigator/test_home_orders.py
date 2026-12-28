from unittest import TestCase
from unittest.mock import Mock

import home_orders as orders
import home_production as production
from home_inventory import Inventory
from home_page import defaults


def board(*items, quota=3):
    records = [f"ORDER~{key}~{item}~1~{name}" for key, item, name in items]
    return Inventory.parse(
        "|".join(
            [
                "HOME",
                "B~21~工作室",
                "硬木板~2",
                f"ORDERS~4102444800~{quota}~{len(items)}",
                *records,
                "END",
            ]
        )
    )


class DailyOrders(TestCase):
    def test_order_respects_both_product_conditions(self):
        cfg = dict(defaults(), master=True, orders=True, priority=[800005],
                   thresholds={"800005": 4}, below={"800005": 3})
        inv = Inventory({"旋转小马音乐盒": 2, "硬木板": 15, "空铁锭": 20}, [], {21:"工作室"})
        inv.orders = {"order": [(1, "旋转小马音乐盒", 8)]}
        inv.order_end = 4102444800
        self.assertIsNone(production.order_job(cfg, inv, set()))
        inv.bag["硬木板"] = 20
        self.assertEqual(production.order_job(cfg, inv, set()).count, 4)
        inv.in_progress["旋转小马音乐盒"] = 1
        self.assertIsNone(production.order_job(cfg, inv, set()))

    def test_refresh_both_ores_and_submit_replacement(self):
        a = board(("1_4", 303008, "闪硝矿"))
        b = board(("1_6", 303005, "苍火黄矿"), quota=2)
        c = board(("1_8", 1, "硬木板"), quota=1)
        done = board(quota=1)
        ui = Mock()
        ui.v.stock.side_effect = [a, b, c, done, done]
        cards = iter(["1_4", "1_6", "1_8"])

        def read(predicate, timeout):
            key = next(cards)
            rows = [
                ("@order" + key, 5, 5),
                ("@refresh" + key, 1, 3),
                ("@submit" + key, 2, 4),
            ]
            self.assertTrue(predicate(orders.BOARD, rows))
            return "frame", rows

        ui.v.observe.side_effect = read
        self.assertEqual(orders.process(ui, lambda: True).orders, {})
        self.assertEqual(
            [c.args[1] for c in ui.v.click.call_args_list], [(1, 3), (1, 3), (2, 4)]
        )

    def test_no_refresh_or_outdated_board(self):
        ore = board(("a", 303005, "苍火黄矿"), quota=0)
        ore.bag["苍火黄矿"] = 5
        self.assertIsNone(orders.action(ore))
        self.assertFalse(orders.shortages(ore))
        old = board(("b", 1, "硬木板"))
        old.order_end = 1
        self.assertIsNone(orders.action(old))
        self.assertIsNone(
            Inventory.parse(
                "HOME|B~21~工作室|硬木板~2|ORDERS~4102444800~3~2|END"
            ).orders
        )

    def test_order_then_cake_even_while_mill_waits(self):
        d = production.dining
        inv = Inventory(
            {"旋转小马音乐盒": 22, "硬木板": 5, "空铁锭": 5, d.WHEAT: 800},
            [],
            {21: "工作室", 5: "烹饪锅", 27: "料理铺", 14: "磨坊"},
        )
        inv.satiety = (0, 32700)
        inv.orders = {"order": [(1, "旋转小马音乐盒", 23)]}
        inv.order_end = 4102444800
        cfg = dict(
            defaults(),
            master=True,
            orders=True,
            priority=[9100101],
            mill=[400101],
            wait_mill=True,
            dining=d.settings({"enabled": True, "bake": True, "below": 5000}),
        )
        cycle = production.mill.Cycle()
        cycle.update(cfg, inv)
        self.assertTrue(cycle.waiting)

        def next_job():
            return production.next_job(cfg, inv, cycle, set(), set(), preferred=[27])

        job = next_job()
        self.assertTrue(job.for_order)
        self.assertEqual((job.station, job.count), (21, 1))
        inv.in_progress["旋转小马音乐盒"] = 1
        self.assertFalse(orders.shortages(inv))
        self.assertEqual(next_job(), production.Job(d.CAKE, 5, 100, {d.WHEAT: 4}))
        inv.in_progress[d.NAME] = 100
        self.assertNotEqual(next_job().pid, d.CAKE)
        inv.in_progress.clear()
        cfg["disabled_groups"] = ["烹饪", "工艺"]
        self.assertIn(next_job().pid, production.mill.BASE)
