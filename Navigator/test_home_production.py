import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

import home_production as p
import tracker
from home_inventory import Inventory
from home_page import defaults


class WorkshopTests(TestCase):
    def test_leave_hatchery_with_changing_queue_labels(self):
        import home_idle
        driver = Mock()
        visit = home_idle.Visit(driver, None, Mock())
        ui = p.Workshop(visit)
        sample = SimpleNamespace(top_page=p.PRODUCT, in_battle=False)
        target = SimpleNamespace(top_page=p.MANAGER, in_battle=False)
        visit.labels_now = Mock(side_effect=[
            ("1", p.PRODUCT, [("@back", 20, 10), ("egg1", 55, 70)]),
            ("2", p.PRODUCT, [("@back", 24, 10), ("egg2", 55, 71)]),
            ("3", p.PRODUCT, [("@back", 24, 10), ("egg3", 55, 73)]),
            ("4", p.MANAGER, [("@grid", 20, 35)]),
        ])
        with patch.object(home_idle, "read", side_effect=[sample, sample, sample, target]):
            ui.close_page(p.PRODUCT, p.MANAGER)
        driver.key.assert_called_once_with(p.win32con.VK_ESCAPE)
        self.assertEqual(visit.labels_now.call_count, 4)

    def test_background_quantity_uses_focused_editor_and_checks_result(self):
        visit = Mock()
        ui = p.Workshop(visit)
        page = "pageHomeCropBox"
        base = [("@deposit", 1, 1)]
        ui.view = Mock(return_value=("frame", base + [("x1", 7, 8)]))

        def observe(predicate, timeout):
            focused = base + [("@focused", 7, 8), ("x1", 7, 8)]
            if predicate(page, focused):
                self.assertFalse(predicate(p.PRODUCT, focused))
            else:
                self.assertFalse(predicate(page, base + [("x1", 7, 8)]))
                self.assertTrue(predicate(page, base + [("x100", 7, 8)]))

        visit.observe.side_effect = observe
        with patch.object(p.background, "channel") as channel:
            self.assertTrue(ui.background_count(page, 100, "@deposit"))
            channel.send.assert_called_once_with("quantity", 100, 1, 1)
        visit.click.assert_called_once_with("frame", (7, 8), delay=0.15)
        visit.driver.key.assert_not_called()

    def test_daily_deposit_with_immediate_use_and_worker_refresh(self):
        name = "普通金麦种子"

        def stock(bag, box):
            inv = Inventory({name: bag}, [], {})
            inv.seed_slots = {1: (name, 1, box)} if box else {}
            return inv

        with TemporaryDirectory() as folder:
            worker = p.farm.Rotation(folder)
            display = p.farm.Rotation(folder)
            seed = p.farm.Seed(name, 300, 0, "按缺口补种", 100)
            self.assertFalse(worker.record(seed, stock(300, 0)))
            self.assertFalse(worker.record(seed, stock(299, 1)))
            self.assertTrue(worker.record(seed, stock(200, 99)))
            self.assertTrue(display.rollover())
            self.assertEqual(display.totals["金麦"], 100)
            self.assertFalse(display.rollover())

    def test_seed_drag_brakes_and_ignores_stale_count(self):
        ui = Mock()
        f = SimpleNamespace(width=1920)
        base = [("@seedList", 943, 966)]
        ui.view.side_effect = [
            (f, base + [("@seed826", 1200, 966)]),
            (f, base + [("@seed826=普通丰盈玉米种子", 513, 966)]),
        ]
        ui.v.observe.return_value = (
            f,
            [("=普通丰盈玉米种子", 500, 400), ("@deposit", 500, 600)],
        )
        seed = p.farm.Seed("普通丰盈玉米种子", 826, 0, "均衡轮种", 100)
        self.assertTrue(p.farm.open_seed(ui, "pageHomeCropBox", seed))
        ui.v.driver.drag_list.assert_called_once_with(
            f, (943, 966), 595, horizontal=True
        )
        ui.v.click.assert_called_once_with(f, (513, 966), delay=0.1)

    def test_seed_adjust_withdraws_then_redeposits_and_stops(self):
        a, b = "普通红茄种子", "卓越金麦种子"
        cfg = dict(defaults(), master=True, buildings=[0])

        def stock(placed):
            bag = {a: 2, b: 20, "普通金麦面粉": 600}
            for name, qty in placed:
                bag[name] -= qty
            inv = Inventory(bag, [], {})
            inv.fields = 16
            inv.seed_slots = {i: (n, p.farm.stars(n), q)
                              for i, (n, q) in enumerate(placed, 1)}
            return inv

        old = stock([(b, 4), (a, 2)])
        taken = stock([(a, 2)])
        final = stock([(a, 2), (b, 16)])
        ui = Mock()
        ui.v.stock.side_effect = [old, old, taken, taken, taken, final, final]
        key = "@take1:3:4=" + b
        labels = ["@highOn", "@highOff", key]

        def observe(accept, **kwargs):
            rows = [(labels.pop(0), 5, 6)]
            self.assertTrue(accept("pageHomeCropBox", rows))
            return None, rows

        ui.v.observe.side_effect = observe
        ui.view.return_value = (None, [("=" + b, 1, 1), ("x16", 2, 2), ("@deposit", 3, 3)])
        rot = p.farm.Rotation()
        with patch.object(p.farm, "open_seed", return_value=True), patch.object(p.background, "enabled", True):
            p.farm.adjust(ui, cfg, rot)
        self.assertFalse(labels)
        self.assertEqual(ui.v.click.call_count, 3)
        ui.background_count.assert_called_once_with("pageHomeCropBox", 16, "@deposit")
        self.assertEqual(rot.totals, {"金麦": 16})
        self.assertIsNone(p.farm.next_seed(lambda: final, cfg, rot))

    def test_changed_stack_never_clicks_minus(self):
        ui = Mock()
        inv = Inventory({}, [], {})
        inv.seed_slots = {1: ("普通派派种子", 1, 7)}
        ui.v.stock.return_value = inv
        step = p.farm.Seed("普通派派种子", 0, 8, "撤回", -8, slot=1)
        self.assertFalse(p.farm.withdraw(ui, "pageHomeCropBox", step, lambda: True))
        ui.v.stock.assert_not_called()
        inv.seed_slots[1] = ("普通金麦种子", 1, 7)
        step = p.farm.Seed("普通金麦种子", 0, 8, "撤回", -8, slot=1)
        self.assertIsNone(p.farm.withdraw(ui, "pageHomeCropBox", step, lambda: True))
        ui.v.click.assert_not_called()

    def test_replenish_four_in_one_visit(self):
        pg = "pageHomeCropBox"
        ui = Mock()
        ui.v.observe.return_value = (SimpleNamespace(top_page=p.CENTER), [])
        names = ["普通" + n + "种子" for n in ("红茄", "派派", "丰盈玉米", "金麦")]

        def stock(n):
            inv = Inventory(dict.fromkeys(names[n:], 10), [], {})
            inv.seed_slots = {i + 1: (k, 1, 10) for i, k in enumerate(names[:n])}
            return inv

        ui.v.stock.side_effect = [stock(k) for i in range(4) for k in (i, i, i + 1)] + [
            stock(4)
        ]
        ui.view.side_effect = [(None, [])] + [
            (None, [("=" + name, 1, 1), ("x10", 2, 2), ("@deposit", 3, 3)])
            for name in names
        ]
        rotation = p.farm.Rotation()
        with patch.object(p.farm, "open_seed", return_value=True):
            p.farm.replenish(ui, dict(defaults(), master=True, buildings=[0]), rotation)
        self.assertEqual(sum(rotation.totals.values()), 40)
        self.assertEqual(
            ui.tap.call_args_list,
            [call(p.CENTER, "@farm"), call("pageHomeCropPet", "@seeds")]
            + [call(pg, "@max")] * 4
            + [call(pg, "@back"), call("pageHomeCropPet", "@back")],
        )
        self.assertEqual(ui.v.click.call_count, 4)

    def test_same_stock_herbs_keep_existing_slots(self):
        job = p.Job(1600023, 6, 1, {"汁石": 4, "曼德龙草": 5, "水霖花": 5})
        inv = Inventory({"汁石": 3615, "曼德龙草": 8, "水霖花": 8}, [], {6: "炼金台"})
        rows = [
            (k, 1, 1)
            for k in (
                "=祖灵之雨",
                "@start",
                "x1",
                "!8/5",
                "!8/5",
                "!3615/4",
                "@mat1=水霖花",
                "@mat2=曼德龙草",
                "@mat3=汁石",
            )
        ]
        ui = p.Workshop(Mock())
        ui.station = 6
        ui.view = Mock(return_value=("frame", rows))
        ui.choose = Mock()
        self.assertTrue(ui.prepare(job, inv))
        ui.choose.assert_not_called()
        rows[-2] = ("@mat2=余烬菇", 1, 1)
        self.assertFalse(p.matches(job, rows, inv, verified=True))
        self.assertEqual(p.slot_targets(job, rows), {1: "水霖花", 2: "曼德龙草"})

    def test_mill_quality_queue_and_four_largest_batches(self):
        cfg = dict(defaults(), master=True, mill=[400301, 400401, 400601])
        bag = {
            "普通狼椒": 1350,
            "优质狼椒": 898,
            "普通派派": 709,
            "优质红茄": 611,
            "优质派派": 546,
        }
        queues = []

        def snapshot():
            return Inventory.parse(
                "|".join(
                    [
                        "HOME",
                        "B~14~磨坊~4~15362",
                        *(f"{k}~{q}" for k, q in bag.items()),
                        *queues,
                        "END",
                    ]
                )
            )

        inv = snapshot()
        for index, (pid, count) in enumerate(
            [(400301, 450), (400302, 299), (400601, 236), (400402, 203)]
        ):
            job = p.next_job(cfg, inv, p.mill.Cycle(), set(), set())
            self.assertEqual((job.pid, job.count), (pid, count))
            raw, cost = next(iter(job.costs.items()))
            bag[raw] -= cost * count
            queues.extend(
                [f"Q~14~{index}~{p.mill.BASE[pid]}~0~{count}~1", f"M~14~{index}~{raw}"]
            )
            after = snapshot()
            self.assertTrue(p.confirmed(job, inv, after))
            inv = after
        self.assertEqual(inv.in_progress["优质狼椒粉"], 299)
        self.assertIsNone(p.next_job(cfg, inv, p.mill.Cycle(), set(), set()))

    def test_hatch_clicks_each_reward_on_open_then_advances_only_after_queue_change(self):
        ui = Mock()

        def frame(page):
            return SimpleNamespace(
                top_page=page, in_battle=False, width=1920, height=1080
            )

        product = frame(p.PRODUCT)

        def stock(n):
            return Inventory(
                {},
                [(11, j, 710021, 1, 0, 4) for j in range(n)],
                {11: "孵化桩"},
                building_ids={11: 9228},
            )

        with self.assertRaisesRegex(RuntimeError, "第一格"):
            p.hatch.collect_first(
                ui, product, [("@secondBasket", 438, 667)], 11, stock(2), lambda: True
            )

        rows = [
            ("@building9228", 2, 3),
            ("@firstBasket", 438, 567),
            ("@secondBasket", 438, 667),
        ]
        ui.v.observe.return_value = product, rows
        ui.v.stock.return_value = stock(2)
        clock = 0
        times = []

        def pause(seconds):
            nonlocal clock
            clock += seconds

        def click(*args, **kwargs):
            if not kwargs["verify"](current()):
                return False
            times.append(clock)
            pause(0.06)
            return True

        ui.v.driver.pause.side_effect = pause
        ui.v.driver.click.side_effect = click

        def pending():
            if clock < 0.3:
                return 2
            return 1 if len(times) < 5 or clock < times[4] + 0.3 else 0

        ui.v.reader.read.side_effect = lambda: stock(pending())
        ui.v.labels_now.side_effect = lambda: (
            str(clock),
            p.PRODUCT,
            rows if pending() else rows[:1],
        )

        def current():
            if clock < 0.14 or 0.38 < clock < 0.58:
                return product
            if clock < 0.38:
                return frame("pageExclusive")
            return frame("pageGetPet") if clock < 1.8 else product

        with (
            patch.object(p.hatch, "read", side_effect=current),
            patch.object(p.hatch.time, "monotonic", side_effect=lambda: clock),
        ):
            result = p.hatch.run(ui, stock(2), {"order": [2]}, lambda: True)
        self.assertEqual(result.free_slots(11), 4)
        clicks = ui.v.driver.click.call_args_list
        self.assertEqual(
            [c.args[0].top_page for c in clicks],
            [p.PRODUCT, "pageExclusive", "pageGetPet", "pageGetPet", p.PRODUCT],
        )
        self.assertLess(times[1] - 0.14, 0.05)
        self.assertLess(times[2] - 0.58, 0.05)
        self.assertGreaterEqual(times[3] - times[2], p.hatch.REWARD_RETRY)
        self.assertGreaterEqual(times[4], 1.8)
        self.assertLess(times[4] - 1.8, 0.06)
        ui.v.driver.key.assert_called_once_with(p.hatch.win32con.VK_ESCAPE)
        for c in clicks:
            expected = (438, 567) if c.args[0].top_page == p.PRODUCT else (960, 1015)
            self.assertEqual(c.args[1], expected)
            self.assertEqual(c.kwargs["rapid"], c.args[0].top_page != p.PRODUCT)
        ui.v.stock.assert_called_once()
        ui.tap.assert_not_called()

    def test_hatch_never_clicks_through_to_an_incubating_egg(self):
        ui = Mock()
        product = SimpleNamespace(
            top_page=p.PRODUCT, in_battle=False, width=1920, height=1080
        )
        rows = [("@building9228", 2, 3), ("@firstBasket", 438, 567)]
        running = (11, 12, 710021, 0, 1, 1)
        done = (11, 13, 710021, 1, 0, 4)

        def stock(*jobs):
            return Inventory({}, jobs, {11: "孵化桩"}, building_ids={11: 9228})

        before, after = stock(done, running), stock(running)
        clock = 0

        def pause(seconds):
            nonlocal clock
            clock += seconds

        ui.v.driver.pause.side_effect = pause
        ui.v.driver.click.return_value = True
        ui.v.labels_now.side_effect = lambda: (
            str(clock),
            p.PRODUCT,
            rows if clock < 0.45 else rows[:1],
        )
        ui.v.reader.read.side_effect = lambda: before if clock < 0.15 else after
        with (
            patch.object(p.hatch, "read", return_value=product),
            patch.object(p.hatch.time, "monotonic", side_effect=lambda: clock),
        ):
            result = p.hatch.collect_first(ui, product, rows, 11, before, lambda: True)
        self.assertEqual(result.slots[11], (1, 0))
        # The first click already collected the egg. The icon is stale.
        self.assertEqual(ui.v.driver.click.call_count, 1)

        # The icon can disappear before the inventory sample changes, too.
        clock = 0
        ui.v.driver.click.reset_mock()
        ui.v.labels_now.side_effect = lambda: (
            str(clock),
            p.PRODUCT,
            rows if clock < 0.15 else rows[:1],
        )
        ui.v.reader.read.side_effect = lambda: before if clock < 0.45 else after
        with (
            patch.object(p.hatch, "read", return_value=product),
            patch.object(p.hatch.time, "monotonic", side_effect=lambda: clock),
        ):
            p.hatch.collect_first(ui, product, rows, 11, before, lambda: True)
        self.assertEqual(ui.v.driver.click.call_count, 1)

        # A slow acknowledgement must never repeat a slot click.
        ui.v.driver.click.reset_mock()
        ui.v.labels_now.side_effect = lambda: (str(clock), p.PRODUCT, rows)
        ui.v.reader.read.side_effect = lambda: before
        with (
            patch.object(p.hatch, "read", return_value=product),
            patch.object(p.hatch.time, "monotonic", side_effect=lambda: clock),
            self.assertRaisesRegex(RuntimeError, "未确认领取完成"),
        ):
            p.hatch.collect_first(ui, product, rows, 11, before, lambda: True)
        self.assertEqual(ui.v.driver.click.call_count, 1)

        # A confirmation dialog between presses must never receive the second click.
        ui.v.driver.click.reset_mock()
        dialog = SimpleNamespace(
            top_page="pageCommonTip", in_battle=False, width=1920, height=1080
        )
        with (
            patch.object(p.hatch, "read", side_effect=[product, dialog, dialog]),
            patch.object(p.hatch.time, "monotonic", side_effect=lambda: clock),
            self.assertRaisesRegex(RuntimeError, "pageCommonTip"),
        ):
            p.hatch.collect_first(ui, product, rows, 11, before, lambda: True)
        self.assertEqual(ui.v.driver.click.call_count, 1)
        ui.v.driver.key.assert_not_called()

    def test_missed_hatch_click_reopens_same_station_once_before_retry(self):
        product = SimpleNamespace(top_page=p.PRODUCT, in_battle=False, width=1920, height=1080)
        rows = [("@building9228", 2, 3), ("@firstBasket", 438, 567)]
        done = (11, 3, 710021, 1, 0, 4)
        running = (11, 4, 710021, 0, 1, 3)

        def stock(*items):
            return Inventory({}, items, {11: "孵化桩"}, building_ids={11: 9228})

        before, after = stock(done, running), stock(running)
        for receipt in ("second", "late", "never", "changed", "other_changed", "late_after_reopen"):
            with self.subTest(receipt=receipt):
                ui = Mock()
                clock = 0
                clicks = []

                def pause(seconds):
                    nonlocal clock
                    clock += seconds

                def click(f, point, **kwargs):
                    self.assertTrue(kwargs["verify"](f))
                    self.assertFalse(kwargs["rapid"])
                    clicks.append((clock, ui.manager.call_count))
                    return True

                def snapshot():
                    if receipt == "second" and len(clicks) == 2:
                        return after
                    if ui.manager.called and receipt == "late":
                        return after
                    if ui.manager.called and receipt == "changed":
                        return stock((11, 4, 710021, 1, 0, 4))
                    if ui.manager.called and receipt == "other_changed":
                        return stock(done, (11, 5, 710021, 0, 1, 3))
                    if ui.v.observe.call_count == 2 and receipt == "late_after_reopen":
                        return after
                    return before

                ui.v.observe.return_value = product, rows
                ui.v.driver.pause.side_effect = pause
                ui.v.driver.click.side_effect = click
                ui.v.labels_now.side_effect = lambda: (
                    str(clock), p.PRODUCT, rows[:1] if snapshot() is after else rows
                )
                ui.v.reader.read.side_effect = snapshot
                ui.v.stock.side_effect = snapshot
                with (patch.object(p.hatch, "read", return_value=product),
                      patch.object(p.hatch.time, "monotonic", side_effect=lambda: clock)):
                    result, confirmed = p.hatch.claim_ready(ui, 11, before, lambda: True)
                ui.manager.assert_called_once()
                ui.locate.assert_called_once_with("PageHomeBuildingManager", "#11", "@grid")
                self.assertEqual(confirmed, receipt in ("late", "second", "late_after_reopen"))
                self.assertEqual(result.slots[11][1], 0 if confirmed else 1)
                self.assertLess(clock, 10)
                self.assertEqual([n for _, n in clicks], [0, 1] if receipt in ("second", "never") else [0])
                if len(clicks) == 2:
                    self.assertGreaterEqual(clicks[1][0] - clicks[0][0], p.hatch.CLAIM_ACK_SECONDS)

    def test_no_hatch_without_white_card(self):
        ui = Mock()
        inv = Inventory({}, [], {11: "孵化桩"}, building_ids={11: 9228})
        inv.eggs = (p.hatch.eggs.Egg(522, 2, "普通的丰壤奇波蛋", False, frozenset()),)
        p.hatch.run(ui, inv, {"order": [2]}, lambda: True)
        ui.manager.assert_not_called()

    def test_mixed_dish_uses_displayed_grade_and_all_four_ingredients(self):
        job = p.Job(9101005, 27, 8, p.cook.ingredients(9101005, (5, 5, 4, 5)))
        self.assertEqual(p.output_pid(job), 9101004)
        self.assertEqual(
            p.material_slots(job),
            ["臻品玉米粉", "臻品红茄酱", "完美狼椒粉", "臻品糖心包菜"],
        )
        inv = Inventory(
            dict(zip(p.material_slots(job), (48, 33, 62, 57))), [], {27: "料理铺"}
        )
        rows = [
            (k, i, 1)
            for i, k in enumerate(
                (
                    "=完美暖洋洋炖菜",
                    "@start",
                    "x8",
                    "!48/16",
                    "!33/32",
                    "!62/16",
                    "!57/16",
                )
            )
        ]
        self.assertTrue(p.matches(job, rows, inv, verified=True))
        self.assertFalse(p.matches(job, rows[:-1], inv, verified=True))
        inv.bag["完美狼椒粉"] = 1
        self.assertFalse(p.matches(job, rows, inv, verified=True))

    def test_same_counts_require_name_confirmation(self):
        visit = Mock()
        ui = p.Workshop(visit)
        ui.tap = Mock()
        choices = [("?8/5", 625, 437), ("?8/5", 772, 437), ("@choices", 953, 437)]
        ui.view = Mock(
            side_effect=[
                ("f", choices + [("=" + name, 695, 535)])
                for name in ("余烬菇", "曼德龙草", "水霖花")
            ]
        )
        ui.choose(
            2, "水霖花", Inventory({"曼德龙草": 8, "水霖花": 8}, [], {6: "炼金台"})
        )
        self.assertEqual(
            visit.click.call_args_list,
            [call("f", (625, 437), delay=0.1), call("f", (772, 437), delay=0.1)],
        )
        self.assertEqual(
            ui.tap.call_args_list, [call(p.PRODUCT, "@swap2"), call(p.PICKER, "@use")]
        )

    def test_replan_before_click_and_confirm_once(self):
        cfg = dict(defaults(), master=True, priority=[302001])

        def stock(n, rows=()):
            return Inventory({"软木": n}, rows, {1: "工作台"})

        visit = Mock()
        visit.stock.side_effect = [
            stock(6, [(1, 4, 302001, 1, 0, 4)]),
            stock(3),
            stock(0, [(1, 5, 302001, 0, 1, 1)]),
        ]

        with (
            TemporaryDirectory() as directory,
            patch.object(p, "DATA", Path(directory)),
            patch.object(p, "Workshop") as ui,
        ):
            (p.DATA / "home_preview.json").write_text(json.dumps(cfg), encoding="utf8")
            ui.return_value.collect_slots.return_value = stock(3)
            ui.return_value.view.return_value = (
                "frame",
                [("=软木板", 0, 0), ("x1", 1, 1), ("@start", 2, 3)],
            )
            p.produce(visit, stock(6))
            self.assertEqual(
                [c.args[0].count for c in ui.return_value.prepare.call_args_list],
                [2, 1],
            )
        visit.collect.assert_not_called()
        ui.return_value.collect_slots.assert_called_once()
        visit.click.assert_called_once_with("frame", (2, 3), delay=0, rapid=True)

    def test_finish_dish_batches_before_collecting_other_stations(self):
        cfg = dict(
            defaults(),
            master=True,
            priority=[9101801],
            dish_multi={"9101801": [9101803]},
        )
        costs = p.PRODUCTS[9101803][6]
        buildings = {27: "料理铺", 18: "工作台", 1: "工作台"}

        def stock(batches, finished):
            queues = [(n, 7, 302001, 1, 0, 4) for n in finished]
            queues += [(27, j, 9101803, 0, 50, 1) for j in range(batches)]
            bag = {k: q * (100 - 50 * batches) for k, q in costs.items()}
            return Inventory(bag, queues, buildings)

        def recipe(available, count):
            keys = ["=卓越金麦腿扒千层", "@start", f"x{count}"]
            keys += [f"!{available * q}/{count * q}" for q in costs.values()]
            return "frame", [(key, 1, 2) for key in keys]

        visit = Mock()
        visit.reader.read.return_value = None
        both = (18, 1)
        final = stock(2, both)
        visit.stock.side_effect = [
            stock(0, (18,)),  # The ingredients are selected.
            stock(0, both),  # A second station finishes during quantity entry.
            stock(1, both),
            final,
        ]
        with (
            TemporaryDirectory() as directory,
            patch.object(p, "DATA", Path(directory)),
            patch.object(p, "Workshop") as workshop,
        ):
            (p.DATA / "home_preview.json").write_text(json.dumps(cfg), encoding="utf8")
            ui = workshop.return_value
            ui.view.side_effect = [recipe(100, 1), recipe(100, 50), recipe(50, 50)]
            ui.collect_slots.return_value = stock(2, ())
            p.produce(visit, stock(0, ()))
        ui.prepare.assert_called_once()
        ui.enter_count.assert_called_once()
        self.assertEqual(visit.click.call_count, 2)
        ui.collect_slots.assert_called_once_with(final)
        ui.back.assert_called_once()

    def test_deferred_collection_cannot_supply_materials_or_free_slots(self):
        cfg = dict(defaults(), master=True, priority=[302001])
        buildings = {27: "工作台", 18: "工作台"}
        done = [(18, 7, 302001, 1, 0, 4)]

        def plan(inv):
            return p.next_job(
                cfg, inv, p.mill.Cycle(), set(), set(), [27], working_station=27
            )

        inv = Inventory({"软木": 6}, done, buildings)
        self.assertEqual(plan(inv), p.Job(302001, 27, 2, {"软木": 3}))
        inv.bag["软木"] = 0
        inv.pending["软木"] = 6
        inv.total["软木"] = 6
        self.assertIsNone(plan(inv))
        full = done + [(27, k, 302001, 0, 1, 1) for k in range(4)]
        self.assertIsNone(
            plan(Inventory({"软木": 6}, full, buildings, capacities={27: 4, 18: 1}))
        )
        self.assertIsNone(
            plan(Inventory({"软木": 6}, done + [(27, 8, 302001, 1, 0, 4)], buildings))
        )

    def test_repeat_max_until_below_start(self):
        cfg = dict(
            defaults(), master=True, priority=[302001], thresholds={"302001": 100}
        )

        def stock(n):
            queues = [(1, j, 302001, 0, 500, 1) for j in range(n)]
            return Inventory({"软木": 3021 - 1500 * n}, queues, {1: "工作台"})

        visit = Mock()
        visit.stock.side_effect = [stock(0), stock(1), stock(2)]
        visit.reader.read.return_value = None
        with (
            TemporaryDirectory() as directory,
            patch.object(p, "DATA", Path(directory)),
            patch.object(p, "Workshop") as ui,
        ):
            (p.DATA / "home_preview.json").write_text(json.dumps(cfg), encoding="utf8")
            ui.return_value.view.return_value = (
                "frame",
                [("=软木板", 0, 0), ("x500", 1, 1), ("@start", 2, 3)],
            )
            p.produce(visit, stock(0))
            self.assertEqual(visit.click.call_count, 2)
            self.assertEqual(visit.stock.call_count, 3)
            ui.return_value.prepare.assert_called_once()
            ui.return_value.back.assert_called_once()
            ui.return_value.collect_slots.assert_not_called()

    def test_only_new_finished_slots_claim_in_manager(self):
        visit = Mock(claimed_slots=set())
        ui = p.Workshop(visit)
        ui.in_manager = True
        ui.station = 1
        ui.close_page = Mock()
        ui.view = Mock(return_value=("frame", [("@claim", 93, 900)]))
        partial = Inventory({}, [(1, 3, 302001, 1, 3, 3)], {1: "工作台"})
        done = Inventory({}, [(1, 3, 302001, 4, 0, 4)], {1: "工作台"})
        visit.stock.side_effect = [done, partial]
        ui.collect_slots(partial)
        visit.claim.assert_not_called()
        ui.collect_slots(done)
        ui.collect_slots(done)
        ui.close_page.assert_called_once_with(p.PRODUCT, p.MANAGER)
        visit.claim.assert_called_once_with("frame", (93, 900), "@claim")

    def test_stale_queue_does_not_claim(self):
        visit = Mock(claimed_slots=set())
        ui = p.Workshop(visit)
        ui.in_manager = True
        visit.stock.return_value = Inventory({}, [], {1: "工作台"})
        ui.collect_slots(Inventory({}, [(1, 3, 302001, 4, 0, 4)], {1: "工作台"}))
        visit.claim.assert_not_called()

    def test_building_grid_tracks_visible_rows_and_sweeps_in_one_direction(self):
        grid = p.BuildingGrid()
        stock = SimpleNamespace(capacities=dict.fromkeys(range(1, 29), 4))
        def rows(first):
            return [(f"#{first+i}", 80 * (i % 4), 100 * (i // 4)) for i in range(8)]
        grid.observe(list(reversed(rows(1))))
        self.assertEqual(grid.order(stock), list(range(1, 29)))
        grid.observe(rows(5))
        self.assertEqual(grid.order(stock, 10, [1])[:3], [10, 5, 6])
        self.assertLess(grid.order(stock).index(28), grid.order(stock).index(1))
        grid.observe(rows(13))
        grid.observe(rows(9))
        order = grid.order(stock)
        self.assertEqual(order[:8], list(range(9, 17)))
        self.assertLess(order.index(8), order.index(17))
        self.assertEqual(sorted(order), list(range(1, 29)))

    def test_grid_prefers_visible_recipe_but_never_spends_an_earlier_reservation(self):
        cfg = dict(defaults(), master=True, priority=[306001, 302001])
        inv = Inventory({"尘石": 1500, "软木": 3000}, [], {28: "熔炼铺", 1: "工作台"})
        grid = p.BuildingGrid()
        grid.observe([("#1", 1, 1)])
        job = p.next_job(cfg, inv, p.mill.Cycle(), set(), set(), grid.order(inv))
        self.assertEqual((job.station, job.pid), (1, 302001))
        cfg["priority"] = [302001, 301002]
        inv = Inventory({"软木": 1501}, [], {1: "熔炉", 28: "工作台"})
        job = p.next_job(cfg, inv, p.mill.Cycle(), set(), set(), grid.order(inv))
        self.assertEqual((job.station, job.pid), (28, 302001))

    def test_fill_active_smelter_before_switching_to_furnace(self):
        cfg = dict(defaults(), master=True, priority=[306001])
        cycle = p.mill.Cycle()
        buildings = {9: "熔炉", 28: "熔炼铺"}
        for used in range(5):
            busy = [(28, j, 304005, 0, 1, 1) for j in range(used)]
            inv = Inventory({"尘石": 3000}, busy, buildings)
            job = p.next_job(cfg, inv, cycle, set(), set(), preferred=[28])
            self.assertEqual(job.station, 28 if used < 4 else 9)

    def test_refill_new_slot_before_other_furnace(self):
        cfg = dict(defaults(), master=True, priority=[306001])
        buildings = {9: "熔炉", 28: "熔炼铺"}
        busy = [(28, j, 304005, 0, 1, 1) for j in range(3)]
        before = Inventory({"尘石": 3}, busy + [(28, 4, 304005, 2, 0, 4)], buildings)
        free = Inventory({"尘石": 3}, busy, buildings)
        full = Inventory({}, busy + [(28, 5, 306001, 0, 1, 1)], buildings)
        visit = Mock()
        visit.stock.side_effect = [free, full]
        with (
            TemporaryDirectory() as directory,
            patch.object(p, "DATA", Path(directory)),
            patch.object(p, "Workshop") as ui,
        ):
            (p.DATA / "home_preview.json").write_text(json.dumps(cfg), encoding="utf8")
            ui.return_value.collect_slots.return_value = free
            ui.return_value.view.return_value = (
                "frame",
                [("=尘石砖", 0, 0), ("x1", 1, 1), ("@start", 2, 3)],
            )
            p.produce(visit, before)
            ui.return_value.collect_slots.assert_called_once_with(before)
            ui.return_value.prepare.assert_called_once_with(
                p.Job(306001, 28, 1, {"尘石": 3}), free
            )
            visit.click.assert_called_once()

    def test_largest_new_harvest_replaces_pending_slot_across_workers(self):
        cfg = dict(defaults(), master=True, wait_mill=True, mill=[400301, 400601],
                   mill_start=20, priority=[9101005])
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cycle.json"
            p.mill.Cycle(path).update(cfg, Inventory({"普通狼椒": 141}, [], {14: "磨坊"}))
            inv = Inventory({"普通狼椒": 141, "普通派派": 589}, [], {14: "磨坊"})
            cycle = p.mill.Cycle(path)
            job = p.next_job(cfg, inv, cycle, set(), set())
            self.assertEqual((job.pid, job.count), (400601, 196))
            self.assertEqual(cycle.slots_left, 1)
            new = Inventory({"普通狼椒": 141, "普通派派": 1}, [(14, 7, 400601, 0, 196, 1)], {14: "磨坊"})
            self.assertIsNone(p.next_job(cfg, new, p.mill.Cycle(path), set(), set()))

    def test_mill_cutoff_survives_new_worker(self):
        cfg = dict(defaults(), priority=[9100101], mill=[400101], wait_mill=True)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "batch.json"

            def step(raw, queues):
                cycle = p.mill.Cycle(path)
                inv = Inventory(
                    {"普通金麦": raw, "普通金麦面粉": 660},
                    queues,
                    {14: "磨坊", 27: "料理铺"},
                )
                cycle.update(cfg, inv)
                return cycle

            self.assertEqual(step(1800, []).unstarted, 600)
            cycle = step(2100, [(14, 10, 400101, 25, 475, 3)])
            self.assertEqual((cycle.unstarted, cycle.deferred), (500, 200))
            self.assertTrue(step(1800, [(14, 11, 400101, 100, 0, 4)]).waiting)
            self.assertFalse(step(2400, []).waiting)
            self.assertEqual(step(2400, []).unstarted, 800)
            cfg["wait_mill"] = False
            self.assertFalse(step(2400, []).waiting)
            self.assertEqual(json.loads(path.read_text("utf8")), {})

    def test_global_mill_gate_prevents_small_jobs_and_home_entry(self):
        from home_idle import work_reason

        cfg = dict(defaults(), master=True, mill=[400301], mill_start=100)
        inv = Inventory({"普通狼椒": 297, "优质狼椒": 297}, [], {14: "磨坊"})
        cycle = p.mill.Cycle()
        self.assertFalse(work_reason(cfg, inv, cycle))
        self.assertIsNone(p.next_job(cfg, inv, cycle, set(), set()))
        inv.bag["优质狼椒"] = 450
        self.assertTrue(work_reason(cfg, inv, cycle))
        self.assertEqual(p.next_job(cfg, inv, cycle, set(), set()).count, 150)

    def test_material_minimum_allows_max_but_a_higher_floor_uses_input(self):
        cfg = dict(
            defaults(),
            master=True,
            priority=[800005],
            material_limits={"800005": {"硬木板": 5, "空铁锭": 5}},
        )
        inv = Inventory({"硬木板": 50, "空铁锭": 50}, [], {21: "工作室"})
        rows = [(k, 1, 1) for k in ("=旋转小马音乐盒", "@start", "x1", "@max")]
        ui = p.Workshop(Mock())
        ui.station = 21
        ui.view = Mock(return_value=("frame", rows))
        ui.enter_count = Mock(return_value=True)

        def plan():
            return p.next_job(cfg, inv, p.mill.Cycle(), set(), set())

        job = plan()
        self.assertEqual(job.count, 10)
        self.assertTrue(ui.prepare(job, inv))
        ui.v.click.assert_called_once()
        ui.enter_count.assert_not_called()
        cfg["material_limits"]["800005"]["硬木板"] = 6
        job = plan()
        self.assertEqual(job.count, 8)
        self.assertTrue(ui.prepare(job, inv))
        ui.enter_count.assert_called_once_with(job, rows)
        ui.v.click.assert_called_once()
        cfg["thresholds"]["800005"] = 9
        self.assertIsNone(plan())

    def test_optional_ingredients_dishes_and_stock_targets_respect_reserves(self):
        cfg = dict(
            defaults(),
            master=True,
            priority=[301002, 9100101, 501001],
            dish_multi={"9100101": [9100101]},
            material_limits={
                "301002": {"软木": 99},
                "9100101": {"普通金麦面粉": 30},
            },
            below={"501001": 50},
        )
        inv = Inventory(
            {
                "软木": 100,
                "硬木": 40,
                "普通金麦面粉": 60,
                "普通的星结卡": 20,
                "细碎的星结之辉": 200,
            },
            [(4, 1, 501001, 10, 15, 3)],
            {9: "熔炉", 27: "料理铺", 4: "共鸣石台"},
        )
        batches = {}
        p.dispatch(cfg, inventory=inv, batches=batches)
        self.assertEqual(batches[301002], (9, 40, {"硬木": 1}))
        self.assertEqual(batches[9100101], (27, 5, {"普通金麦面粉": 6}))
        self.assertEqual(p.cook.servings(9100101, cfg, inv.bag), 5)
        self.assertEqual(batches[501001][1], 50)

    def test_low_star_card_starts_max_instead_of_typing_the_difference(self):
        pid = 501009
        cfg = dict(defaults(), master=True, priority=[pid], below={str(pid): 200})
        bag = {"无瑕的星结卡": 199, "细碎的星结之辉": 2000, "云棉布": 150, "镜铁锭": 100}
        rows = [(k, 1, 1) for k in ("=无瑕的星结卡", "@start", "x1", "@max")]
        ui = p.Workshop(Mock())
        ui.station = 4
        ui.view = Mock(return_value=("frame", rows))
        ui.enter_count = Mock(return_value=True)

        def plan(queues=()):
            inv = Inventory(bag, queues, {4: "共鸣石台"})
            return inv, p.next_job(cfg, inv, p.mill.Cycle(), set(), set())

        inv, job = plan()
        self.assertEqual(job.count, 50)
        self.assertTrue(ui.prepare(job, inv))
        ui.v.click.assert_called_once()
        ui.enter_count.assert_not_called()
        self.assertIsNone(plan([(4, 1, pid, 0, 1)])[1])
        self.assertIsNone(plan([(4, 1, pid, 1, 0)])[1])
        # A retry of a missed MAX must not fall back to typing.
        self.assertTrue(ui.set_count(job, inv, "frame", rows))
        self.assertFalse(ui.set_count(job, inv, "frame", rows[:-1]))
        ui.enter_count.assert_not_called()
        cfg["material_limits"] = {str(pid): {"镜铁锭": 10}}
        inv, gated = plan()
        self.assertEqual(gated.count, 45)
        self.assertTrue(ui.prepare(gated, inv))
        ui.enter_count.assert_called_once_with(gated, rows)
        bag["无瑕的星结卡"] = 200
        self.assertIsNone(plan()[1])

    def test_mill_enters_only_surplus_wheat_even_for_orders(self):
        from home_idle import work_reason

        cfg = dict(defaults(), master=True, mill=[400101], mill_wheat_reserve=400)
        inv = Inventory({"普通金麦": 700}, [], {14: "磨坊"})
        job = p.next_job(cfg, inv, p.mill.Cycle(), set(), set())
        self.assertEqual(job, p.Job(400101, 14, 100, {"普通金麦": 3}))
        ui = p.Workshop(Mock())
        ui.station = 14
        rows = [
            (k, 1, 1)
            for k in (
                "=普通金麦面粉",
                "@start",
                "@mat1=普通金麦",
                "x1",
                "!700/3",
                "@max",
            )
        ]
        ui.view = Mock(return_value=("frame", rows))
        ui.enter_count = Mock(return_value=True)
        self.assertTrue(ui.prepare(job, inv))
        ui.enter_count.assert_called_once_with(job, rows)
        ui.v.click.assert_not_called()
        low = Inventory({"普通金麦": 400}, [], {14: "磨坊"})
        self.assertFalse(work_reason(cfg, low, p.mill.Cycle()))
        with patch.object(p.orders, "shortages", return_value={"普通金麦面粉": 500}):
            cfg["orders"] = True
            self.assertEqual(p.order_job(cfg, inv, set()).count, 100)
            self.assertIsNone(p.order_job(cfg, low, set()))

    def test_mill_uses_new_max_for_eligible_material(self):
        cfg = dict(
            defaults(), master=True, wait_mill=True, mill=[400301], priority=[9101005]
        )
        cycle = p.mill.Cycle()
        cycle.update(cfg, Inventory({"优质狼椒": 888}, [], {14: "磨坊"}))
        inv = Inventory({"优质狼椒": 898}, [], {14: "磨坊"})
        job = p.next_job(cfg, inv, cycle, set(), set())
        self.assertEqual(job.count, 299)
        ui = p.Workshop(Mock())
        ui.station = 14
        rows = [
            (k, 1, 1)
            for k in ("=优质狼椒粉", "@start", "@mat1=优质狼椒", "x1", "!898/3", "@max")
        ]
        ui.view = Mock(return_value=("frame", rows))
        ui.enter_count = Mock(return_value=True)
        self.assertTrue(ui.prepare(job, inv))
        ui.enter_count.assert_not_called()
        ui.v.click.assert_called_once_with("frame", (1, 1), delay=0.08)

    def test_replace_quantity_without_deleting_last_digit(self):
        visit = Mock()
        ui = p.Workshop(visit)
        ui.view = Mock()
        ui.tap = Mock()
        job = p.Job(400302, 14, 296, {"优质狼椒": 3})
        with patch.object(p, "Inputs") as controls:
            self.assertTrue(ui.enter_count(job, [("x500", 1, 1)]))
            controls.return_value.press.assert_called_once_with(p.win32con.VK_CONTROL)
            controls.return_value.clear.assert_called_once()
        self.assertEqual(
            visit.driver.key.call_args_list,
            [call(ord(k)) for k in "A296"] + [call(p.win32con.VK_RETURN)],
        )

    def test_dish_base_id_requires_matching_ingredients(self):
        job = p.Job(9101004, 27, 21, p.cook.ingredients(9101004, (4,) * 4))
        before = Inventory({}, [], {27: "料理铺"})
        raw = "HOME|软木~1|B~27~料理铺~4|Q~27~2~9101001~0~21~1|"
        raw += (
            "".join(f"C~27~2~{name}~{cost}|" for name, cost in job.costs.items())
            + "END"
        )
        self.assertTrue(p.confirmed(job, before, Inventory.parse(raw)))
        self.assertFalse(
            p.confirmed(
                job, before, Inventory.parse(raw.replace("完美玉米粉", "普通玉米粉"))
            )
        )

    def test_shared_plan_and_queue_confirmation(self):
        cfg = dict(defaults(), master=True, priority=[302001])

        def inventory(q):
            return Inventory({"软木": 1501}, q, {1: "工作台"})

        before = inventory([])
        job = p.next_job(cfg, before, p.mill.Cycle(), set(), set())
        self.assertEqual((job.station, job.count), (1, 500))
        self.assertIsNone(p.next_job(cfg, before, p.mill.Cycle(), {job.pid}, set()))
        self.assertFalse(p.confirmed(job, before, before))
        after = inventory([(1, 4, 302001, 1, 499, 3)])
        self.assertTrue(p.confirmed(job, before, after))
        self.assertFalse(p.confirmed(job, after, after))
        self.assertIsNone(
            p.next_job(
                cfg,
                inventory([(1, 4, 302001, 500, 0, 4)]),
                p.mill.Cycle(),
                set(),
                set(),
            )
        )

    def test_rounded_stock_and_wrong_recipe(self):
        job = p.Job(301002, 9, 500, {"软木": 1})
        inv = Inventory({"软木": 24187, "硬木": 51000}, [], {9: "熔炉"})
        rows = [(x, 1, 2) for x in ("=木炭", "@start", "x500", "!2.4万/500")]
        self.assertTrue(p.matches(job, rows, inv))
        for i in range(len(rows)):
            self.assertFalse(p.matches(job, rows[:i] + rows[i + 1 :], inv))
        inv.bag["硬木"] = 24001
        self.assertFalse(p.matches(job, rows, inv))

    def test_drag_then_click_new_position(self):
        visit = Mock()
        ui = p.Workshop(visit)
        f = SimpleNamespace(height=1080)
        visit.observe = Mock(
            side_effect=[
                (f, [("@grid", 831, 536), ("#8", 100, 40)]),
                (f, [("@grid", 831, 536), ("#21", 323, 553)]),
            ]
        )
        self.assertTrue(ui.locate(p.MANAGER, "#21", "@grid"))
        visit.driver.drag_list.assert_called_once_with(f, (831, 536), -302, None)
        visit.click.assert_called_once_with(f, (323, 553))

    def test_drag_releases_mouse_on_interruption(self):
        f = SimpleNamespace(
            top_page=p.MANAGER, width=1920, height=1080, in_battle=False
        )
        d = Mock()
        d.move.side_effect = [None, RuntimeError("stop")]
        with (
            patch.object(tracker, "read", return_value=f),
            patch.object(tracker, "Inputs") as inputs,
        ):
            with self.assertRaisesRegex(RuntimeError, "stop"):
                tracker.Driver.drag_list(d, f, (831, 536), -518)
            inputs.return_value.clear.assert_called_once()

    def test_inertia_stop_is_a_separate_press_in_the_gutter(self):
        f = SimpleNamespace(
            top_page=p.MANAGER, width=1920, height=1080, in_battle=False
        )
        d = Mock()
        with (
            patch.object(tracker, "read", return_value=f),
            patch.object(tracker, "Inputs") as inputs,
            patch.object(tracker.time, "sleep"),
        ):
            tracker.Driver.drag_list(d, f, (831, 536), -605, (844, 536))
            self.assertEqual(
                inputs.return_value.method_calls,
                [call.press("left"), call.clear(), call.press("left"), call.clear()],
            )
        d.move.assert_called_with(f, 844, 536)

    def test_horizontal_pullback_keeps_one_press_in_both_directions(self):
        f = SimpleNamespace(
            top_page=p.dining.TABLE, width=1920, height=1080, in_battle=False
        )
        for dx in (-880, 880):
            d = Mock()
            with (
                patch.object(tracker, "read", return_value=f),
                patch.object(tracker, "Inputs") as inputs,
                patch.object(tracker.time, "sleep"),
            ):
                tracker.Driver.drag_list(d, f, (960, 960), dx, horizontal=True)
                self.assertEqual(
                    inputs.return_value.method_calls, [call.press("left"), call.clear()]
                )
            xs = [c.args[1] for c in d.move.call_args_list]
            self.assertEqual(xs[-1] - xs[0], dx)
            self.assertLess((xs[-1] - xs[-2]) * dx, 0)
            self.assertTrue(all(c.args[2] == 960 for c in d.move.call_args_list))

    def test_offscreen_material_hint_only_drags_then_uses_fresh_position(self):
        ui = Mock()
        frame = SimpleNamespace(width=1920)
        key = "?440/1"
        base = [("@rail", 551, 1355), ("@choices", 953, 437)]
        before = base + [
            ("@travel", 0, 521),
            ("?5138/1", 625, 437),
            ("?12427/1", 1214, 437),
            ("~" + key, 1803, 437),
        ]
        after = base + [("@travel", 494, 27), (key, 1309, 437)]
        ui.view.side_effect = [(frame, before), (frame, after)]
        views = p.home_strip.scan(ui, p.PICKER, "@choices", lambda k: k == key)
        self.assertIsNone(p.button(next(views)[1], key))
        self.assertEqual(p.button(next(views)[1], key), (1309, 437))
        ui.v.driver.drag_list.assert_called_once_with(
            frame, (953.5, 437), -521, horizontal=True
        )
        self.assertFalse(p.home_strip.settled(before, after))
