"""Offline scheduled home tests. No game input or real reader is used."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import win32con

import home_idle as idle
from home_inventory import Inventory
from home_mill import Cycle
from home_page import defaults


def frame(page, battle=False):
    return SimpleNamespace(
        top_page=page, world=101, network_wait=False, network_tip=False,
        in_battle=battle,
        width=1920,
        height=1080,
        seq=12,
        mode="play",
        capture_active=False,
    )


class IdleTests(TestCase):
    def test_only_enter_with_enough_materials_and_an_available_station(self):
        cfg = dict(defaults(), master=True, priority=[800001], thresholds={"800001": 2})
        cycle = Cycle()

        def stock(remaining):
            return Inventory(
                {"软木板": 5},
                [(1, 5, 302001, 5, remaining, 3 if remaining else 4)],
                {1: "工作台"},
                capacities={1: 1},
                building_ids={1: 901},
            )

        inv = stock(0)
        self.assertIn("苗鸡木雕 × 2", idle.work_reason(cfg, inv, cycle))
        self.assertEqual(inv.bag["软木板"], 5)
        self.assertEqual(inv.pending["软木板"], 5)
        self.assertEqual(inv.free_slots(1), 0)
        self.assertFalse(idle.work_reason(cfg, stock(1), cycle))
        self.assertFalse(
            idle.work_reason(dict(cfg, disabled_groups=["工艺"]), inv, cycle)
        )
        cfg.update(orders=True, thresholds={"800001": 3})
        self.assertFalse(idle.work_reason(cfg, inv, cycle))

    def test_previewing_last_flour_does_not_release_real_mill_checkpoint(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        checkpoint = folder / "cycle.json"
        cycle = Cycle(checkpoint)
        cfg = dict(
            defaults(),
            master=True,
            priority=[9100101],
            dish_multi={"9100101": [9100101]},
            mill=[400101],
            wait_mill=True,
        )
        stations = {14: "磨坊", 5: "烹饪锅"}
        ready = (14, 10, 400101, 6, 0, 4)
        busy = (14, 11, 400101, 0, 100, 1)
        self.assertFalse(
            idle.work_reason(cfg, Inventory({}, [ready, busy], stations), cycle)
        )
        inv = Inventory({}, [ready], stations)
        self.assertIn("金麦面包", idle.work_reason(cfg, inv, cycle))
        self.assertTrue(cycle.waiting)
        self.assertTrue(json.loads(checkpoint.read_text("utf8"))["jobs"])
        self.assertEqual(inv.free_slots(14), 3)

    def test_sweep_checks_combat_slots_and_return_before_next_leg(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(idle, "DATA", folder))
        path = folder / "home_preview.json"
        cfg = dict(defaults(), master=True, priority=[302001])
        path.write_text(json.dumps(cfg))
        driver = Mock(deadline=100, auto_resume=True)
        check = idle.HomeCheck(driver, Mock())
        visit = check.visit = Mock(reader=True)
        world = frame(idle.WORLD)
        read = self.enterContext(patch.object(idle, "read", return_value=world))
        self.enterContext(patch.object(idle, "HomeLabels"))
        produce = self.enterContext(patch("home_production.produce"))
        read.return_value = frame(idle.WORLD, True)
        check.check("交战")
        visit.stock.assert_not_called()
        busy = [(1, j, 302001, 1, 4, 3) for j in range(4)]
        visit.stock.return_value = Inventory({"软木": 300}, busy, {1: "工作台"})
        read.return_value = world
        check.check("满格")
        visit.stock.return_value = Inventory({"软木": 300}, busy[:3], {1: "工作台"})
        battle = frame(idle.WORLD, True)
        read.side_effect = [world, battle, battle]
        check.check("复核时进入战斗")
        driver.finish_before_pause.assert_called_once_with(battle)
        driver.key.assert_not_called()
        read.side_effect = None
        check.check("空位")
        driver.resume_menu.assert_called_once()
        self.assertTrue(driver.auto_resume)
        self.assertIs(produce.call_args.args[1], visit.collect.return_value)
        visit.stock.return_value = Inventory(
            {}, busy[:3] + [(1, 4, 302001, 5, 0, 4)], {1: "工作台"}
        )
        check.check("整格待收但无材料")
        self.assertEqual(driver.resume_menu.call_count, 1)
        visit.stock.return_value = Inventory(
            {"软木": 300}, busy[:3] + [(1, 4, 302001, 5, 0, 4)], {1: "工作台"}
        )
        check.check("整格待收且可补产")
        self.assertEqual(driver.resume_menu.call_count, 2)
        cfg["master"] = False
        path.write_text(json.dumps(cfg))
        check.check("已关闭")
        self.assertEqual(driver.key.call_count, 2)

    def test_last_instant_battle_cancels_home_click_and_finishes_before_retry(self):
        driver = Mock()
        menu, battle = frame(idle.MENU), frame(idle.MENU, True)
        check = idle.HomeCheck(driver, Mock())
        visit = check.visit
        visit.observe = Mock(return_value=(menu, [("家园中枢", 100, 200)]))
        visit.hub = Mock()
        events = []
        def click(f, point, verify):
            if verify(battle if not events else menu):
                events.append("click")
                return True
            return False
        driver.click.side_effect = click
        driver.finish_before_pause.side_effect = lambda f: events.append(("fight", f))
        with patch.object(check, "_check", side_effect=lambda *a, **kw: visit.enter()):
            check.check("第 6 站")
        self.assertEqual(events, [("fight", battle), "click"])
        visit.hub.assert_called_once()

    def test_home_entry_battle_after_escape_stops_before_labels(self):
        menu = self.snap(idle.MENU, 13, in_battle=True)
        driver = self.menu_sequence([menu])
        check = idle.HomeCheck(driver, Mock())
        with (patch.object(idle, "read", return_value=frame(idle.WORLD)),
              patch.object(idle, "HomeLabels") as labels,
              self.assertRaises(idle.EntryBattle)):
            check.execute(None, idle=False)
        driver.key.assert_called_once_with(win32con.VK_ESCAPE)
        labels.assert_not_called()
        driver.click.assert_not_called()

    def test_only_stable_labels_are_clicked(self):
        driver = Mock()
        labels = Mock()
        labels.file.stat.return_value.st_mtime = 10
        labels.file.read_text.side_effect = [
            "1|pageMainMenu|家园中枢,101,301",
            "2|pageMainMenu|家园中枢,102,301",
            "3|pageMainMenu|家园中枢,102,301",
            "4|pageHomeCenterNew|建筑管理,4,4|货品出售,7,7",
            "5|pageHomeCenterNew|建筑管理,4,4|货品出售,7,7",
        ]
        with (
            patch("home_idle.time.time", return_value=10),
            patch(
                "home_idle.read",
                side_effect=[frame(idle.MENU)] * 3 + [frame(idle.CENTER)] * 2,
            ),
        ):
            idle.Visit(driver, labels, Mock()).enter()
        driver.click.assert_called_once()
        self.assertEqual(driver.click.call_args.args[1], (102, 301))

    def menu_sequence(self, *batches):
        driver = Mock(deadline=100, auto_resume=True)
        pending = iter(batches)
        def wait(predicate, *, after, timeout_error, msg, **options):
            batch = next(pending)
            if isinstance(batch, Exception):
                raise batch
            for f in batch:
                if f.seq != after and predicate(f):
                    return f
            raise timeout_error(msg)
        driver.wait.side_effect = wait
        return driver

    def snap(self, page, seq, **fields):
        f = frame(page)
        f.seq = seq
        vars(f).update(fields)
        return f

    def test_missed_escape_then_stable_world_retries_and_enters_once(self):
        w, m = idle.WORLD, idle.MENU
        driver = self.menu_sequence([self.snap(w,13)], [self.snap(w,14),self.snap(w,15)],
                                    [self.snap(m,16)])
        check = idle.HomeCheck(driver, Mock())
        check.visit = Mock()
        with (patch.object(idle, "read", side_effect=[frame(w),frame(m)]),
              patch.object(idle, "HomeLabels"), patch("home_production.produce") as produce):
            check.execute(None, idle=False)
        self.assertEqual(driver.key.call_count, 2)
        driver.pause.assert_called_once_with(.25)
        check.visit.enter.assert_called_once()
        produce.assert_called_once()
        self.assertTrue(driver.auto_resume)

    def test_late_menu_is_not_toggled_closed(self):
        driver = self.menu_sequence([self.snap(idle.WORLD,13)], [self.snap(idle.MENU,14)])
        current = idle.escape_page(driver,frame(idle.WORLD),idle.menu_ready,"家园", Mock())
        self.assertEqual(current.top_page,idle.MENU)
        driver.key.assert_called_once_with(win32con.VK_ESCAPE)

    def test_wrong_page_stale_battle_network_or_capture_never_retries(self):
        for change in (dict(top_page="pageOther"),dict(seq=14),dict(in_battle=True),
                       dict(network_tip=True),dict(capture_active=True),dict(mode="busy")):
            with self.subTest(change=change):
                later = self.snap(idle.WORLD,15)
                vars(later).update(change)
                driver = self.menu_sequence([self.snap(idle.WORLD,13)], [self.snap(idle.WORLD,14),later])
                with self.assertRaisesRegex(idle.HomePageTimeout,"页面"):
                    idle.escape_page(driver,frame(idle.WORLD),idle.menu_ready,"家园", Mock(),
                                     timeout_error=idle.HomePageTimeout)
                driver.key.assert_called_once_with(win32con.VK_ESCAPE)

    def test_two_missed_escapes_skip_production_and_continue_route(self):
        w = idle.WORLD
        driver = self.menu_sequence([self.snap(w,13)],[self.snap(w,14),self.snap(w,15)],[self.snap(w,16)])
        check = idle.HomeCheck(driver, Mock())
        current = self.snap(w,18)
        with (patch.object(idle,"read",side_effect=[frame(w),self.snap(w,17),current]),
              patch.object(idle,"HomeLabels") as labels, patch("home_production.produce") as produce):
            self.assertIs(check.execute(None,idle=False),current)
        labels.assert_not_called()
        produce.assert_not_called()
        self.assertEqual(driver.key.call_count,2)
        self.assertTrue(driver.auto_resume)
        self.assertGreater(check.retry_after,0)
        self.assertIn("打开暂停菜单超时", str(check.log.call_args_list))

    def test_stop_and_world_changes_never_trigger_another_escape(self):
        for outcome in (RuntimeError("用户已停止"),[self.snap(idle.WORLD,14,world=100)]):
            driver = self.menu_sequence([self.snap(idle.WORLD,13)],outcome)
            check = idle.HomeCheck(driver, Mock())
            with (patch.object(idle,"read",return_value=frame(idle.WORLD)),
                  self.assertRaisesRegex(RuntimeError,"用户已停止|地图已变化")):
                check.execute(None,idle=False)
            driver.key.assert_called_once_with(win32con.VK_ESCAPE)
            self.assertTrue(driver.auto_resume)

    def test_inventory_reconnect_does_not_replay_claim(self):
        driver = Mock()
        visit = idle.Visit(driver, None, Mock())
        old = visit.reader = Mock()
        old.read.return_value = None
        with (patch.object(idle.time,"monotonic",side_effect=[0,1,4.1,4.2]),
              patch.object(idle,"SnapshotReader") as fresh):
            self.assertIs(visit.stock(confirming=True),fresh.return_value.read.return_value)
        old.close.assert_called_once()
        fresh.assert_called_once()
        driver.click.assert_not_called()
        driver.key.assert_not_called()

    def test_interval_rechecks_late_battle_before_home(self):
        menu = frame(idle.MENU, True)
        driver = Mock(pause_targets=None)
        driver.wait.side_effect = [menu, frame(idle.WORLD), frame(idle.MENU)]
        with patch.object(idle, "HomeCheck") as home:
            idle.run(driver, True, Mock())
        driver.finish_before_pause.assert_called_once_with(menu)
        driver.key.assert_called_once_with(win32con.VK_ESCAPE)
        home.return_value.check.assert_called_once_with("定时检测", idle=True)

    def test_interval_skips_home_if_battle_state_still_unclear(self):
        for battle in (True, None):
            with self.subTest(battle=battle):
                menu = frame(idle.MENU, battle)
                driver, log = Mock(pause_targets=None), Mock()
                driver.wait.side_effect = lambda ready, **kw: next(f for f in [menu] if ready(f))
                with patch.object(idle, "HomeCheck") as home:
                    idle.run(driver, True, log)
                home.assert_not_called()
                self.assertFalse(idle.menu_ready(menu))
                self.assertEqual(driver.wait.call_count, 2 if battle else 1)
                driver.release_inputs.assert_called_once()
                driver.key.assert_not_called()
                driver.click.assert_not_called()
                self.assertIn("跳过本次家园", str(log.call_args_list))

    def test_battle_flag_on_opening_menu_requires_cleanup_before_next_pause(self):
        driver = Mock(pause_targets=None)
        menu = self.snap(idle.MENU, 13, in_battle=True)
        frames = iter([frame(idle.WORLD), menu, self.snap(idle.WORLD, 21), self.snap(idle.MENU, 22)])
        driver.wait.side_effect = lambda ready, **kw: next(f for f in frames if ready(f))
        actions = []
        driver.key.side_effect = lambda key: actions.append(key)
        driver.finish_before_pause.side_effect = lambda f: actions.append(("fight", f))
        idle.run(driver, False, Mock())
        self.assertEqual(actions, [win32con.VK_ESCAPE, ("fight", menu), win32con.VK_ESCAPE])
        self.assertEqual(driver.wait.call_count, 4)

    def test_paused_menu_rejects_network_capture_and_loading_then_checks_home(self):
        driver = Mock()
        clean = self.snap(idle.MENU, 18)
        pending = [self.snap(idle.MENU, 13, network_wait=True),
                   self.snap(idle.MENU, 14, network_tip=True),
                   self.snap(idle.MENU, 15, capture_active=True),
                   self.snap(idle.MENU, 16, mode="loading"),
                   self.snap(idle.WORLD, 17, in_battle=True)]
        def wait(ready, **kw):
            for blocked in pending:
                self.assertFalse(ready(blocked))
            self.assertTrue(ready(clean))
            return clean
        driver.wait.side_effect = wait
        with patch.object(idle, "HomeCheck") as home:
            idle.run(driver, True, Mock())
        home.return_value.check.assert_called_once_with("定时检测", idle=True)
        driver.key.assert_not_called()

    def test_return_from_idle_home_keeps_paused_menu_with_battle_flag(self):
        driver = self.menu_sequence([self.snap(idle.MENU, 13, in_battle=True)])
        visit = idle.Visit(driver, None, Mock())
        visit.hub = Mock(return_value=(frame(idle.CENTER), []))
        visit.leave(idle=True)
        driver.key.assert_called_once_with(win32con.VK_ESCAPE)
        driver.resume_menu.assert_not_called()

    def test_idle_recovery_recognizes_two_paused_frames_even_with_battle_flag(self):
        driver = Mock()
        check = idle.HomeCheck(driver, Mock())
        with patch.object(idle, "read", side_effect=[
                self.snap(idle.MENU, 13, in_battle=True), self.snap(idle.MENU, 14, in_battle=True)]):
            self.assertIsNone(check.recover(True))
        driver.key.assert_not_called()
        driver.resume_menu.assert_not_called()

    def test_pause_once_after_combat(self):
        driver = Mock()
        frames = iter([frame(idle.WORLD, True), frame(idle.WORLD), frame(idle.MENU)])
        driver.wait.side_effect = lambda check, **kw: next(
            f for f in frames if check(f)
        )
        idle.pause_game(driver)
        driver.key.assert_called_once_with(win32con.VK_ESCAPE)
        self.assertEqual(driver.wait.call_count, 2)

    def test_already_paused_does_not_resume(self):
        driver = Mock()
        driver.wait.return_value = frame(idle.MENU)
        idle.run(driver, False, Mock())
        driver.key.assert_not_called()
        driver.click.assert_not_called()

    def test_entry_claim_and_return(self):
        driver = Mock()
        menu = frame(idle.MENU)
        hub = frame(idle.CENTER)
        driver.wait.return_value = menu
        driver.click.side_effect = lambda f, point, verify: verify(f)
        rows = [("建筑管理", 10, 110), ("货品出售", 10, 220)]
        ready = rows + [("@building", 378, 734), ("@ranch", 1661, 875)]
        before = SimpleNamespace(completed={1})
        after = SimpleNamespace(completed=set())
        with (
            patch.object(idle, "HomeLabels"),
            patch.object(idle.Visit, "stock", side_effect=[before, after]),
            patch("home_production.produce") as produce,
            patch.object(
                idle.Visit,
                "observe",
                side_effect=[
                    (menu, [("家园中枢", 580, 995)]),
                    (hub, ready),
                    (hub, ready),
                    (frame(idle.REWARDS), []),
                    (hub, ready),
                    (hub, ready),
                    (frame(idle.REWARDS), []),
                    (hub, ready),
                    (hub, rows),
                ],
            ),
        ):
            driver.deadline = 100
            idle.HomeCheck(driver, Mock()).execute(None, idle=True)
        produce.assert_called_once()
        self.assertIs(produce.call_args.args[1], after)
        self.assertEqual(
            [c.args[1] for c in driver.click.call_args_list],
            [(580, 995), (378, 734), (1661, 875)],
        )
        self.assertEqual(
            [c.args[0] for c in driver.key.call_args_list], [win32con.VK_ESCAPE] * 3
        )

    def test_reward_retries_escape_only_while_open(self):
        driver = Mock()
        visit = idle.Visit(driver, Mock(), Mock())
        reward = (frame(idle.REWARDS), [("@close", 300, 100)])
        hub = frame(idle.CENTER)
        visit.observe = Mock(side_effect=[reward, reward, (hub, [])])
        visit.claim(hub, (30, 20), "@building")
        driver.click.assert_called_once()
        driver.pause.assert_called_once_with(0.16)
        self.assertEqual(
            [c.args[0] for c in driver.key.call_args_list], [win32con.VK_ESCAPE] * 2
        )

    def replay(self, visit, pages):
        samples = [(str(i), top, rows) for i, (top, rows) in enumerate(pages)]
        visit.labels_now = Mock(side_effect=samples)
        self.enterContext(
            patch.object(idle, "read", side_effect=[frame(t) for t, _ in pages])
        )

    def test_level_up_after_reward_then_ranch_and_fresh_inventory(self):
        driver = Mock()
        visit = idle.Visit(driver, None, Mock())
        before = SimpleNamespace(completed={1})
        after = SimpleNamespace(completed=set())
        visit.stock = Mock(side_effect=[before, after])
        hub = [("建筑管理", 10, 20), ("货品出售", 10, 40)]
        building = (idle.CENTER, hub + [("@building", 100, 200)])
        ranch = (idle.CENTER, hub + [("@ranch", 400, 300)])
        rewards = (idle.REWARDS, [])
        level = (idle.LEVEL_UP, [("@levelHint", 960, 930)])
        # Observed order: first Esc still shows rewards, next one opens the upgrade.
        self.replay(
            visit,
            [building] * 2
            + [rewards] * 3
            + [level] * 2
            + [ranch] * 4
            + [rewards]
            + [(idle.CENTER, hub)] * 2,
        )
        self.assertIs(visit.collect(), after)
        self.assertEqual(
            [call.args[1] for call in driver.click.call_args_list],
            [(100, 200), (960, 930), (400, 300)],
        )
        verify = driver.click.call_args_list[1].kwargs["verify"]
        self.assertFalse(verify(frame(idle.CENTER)))
        self.assertFalse(verify(frame(idle.LEVEL_UP, True)))
        self.assertTrue(verify(frame(idle.LEVEL_UP)))
        self.assertEqual(driver.key.call_count, 3)
        self.assertEqual(visit.claimed_slots, {1})

    def test_upgrade_over_manager_rewards_and_delayed_close_button(self):
        driver = Mock()
        visit = idle.Visit(driver, None, Mock())
        manager = "PageHomeBuildingManager"
        level = (idle.LEVEL_UP, [])
        ready = (idle.LEVEL_UP, [("@levelClose", 420, 300)])
        self.replay(
            visit,
            [level] * 2 + [ready] * 4 + [(idle.REWARDS, [])] + [(manager, [])] * 2,
        )
        visit.claim(frame(manager), (20, 90), "@claim")
        self.assertEqual(
            [call.args[1] for call in driver.click.call_args_list],
            [(20, 90), (420, 300)],
        )
        self.assertEqual(driver.key.call_count, 3)

    def test_late_upgrade_and_transient_frame_never_escape_the_hub(self):
        driver = Mock()
        visit = idle.Visit(driver, None, Mock())
        hub = (idle.CENTER, [("建筑管理", 10, 20), ("货品出售", 10, 40)])
        level = (idle.LEVEL_UP, [])
        self.replay(visit, [hub, level, hub, level, level, hub, hub])
        visit.hub()
        driver.key.assert_called_once_with(win32con.VK_ESCAPE)
        driver.click.assert_not_called()

    def test_stuck_level_up_is_bounded(self):
        driver = Mock()
        visit = idle.Visit(driver, None, Mock())
        self.replay(visit, [(idle.LEVEL_UP, [])] * 20)
        with self.assertRaisesRegex(RuntimeError, "升级弹窗"):
            visit.hub()
        self.assertEqual(driver.key.call_count, 8)

    def test_new_completion_defers_to_manager(self):
        visit = idle.Visit(Mock(), Mock(), Mock())
        visit.stock = Mock(
            side_effect=[SimpleNamespace(completed=s) for s in (set(), {1}, set())]
        )
        visit.hub = Mock(
            return_value=(
                frame(idle.CENTER),
                [("@building", 20, 30), ("@ranch", 90, 80)],
            )
        )
        visit.claim = Mock()
        visit.collect()
        self.assertEqual(
            [c.args[2] for c in visit.claim.call_args_list],
            ["@building", "@ranch"],
        )

    def test_only_ranch_available_with_no_completed_production(self):
        visit = idle.Visit(Mock(), Mock(), Mock())
        visit.stock = Mock(return_value=SimpleNamespace(completed=set()))
        visit.hub = Mock(return_value=(frame(idle.CENTER), [("@ranch", 90, 80)]))
        visit.claim = Mock()
        visit.collect()
        self.assertEqual([c.args[2] for c in visit.claim.call_args_list], ["@ranch"])

    def test_ambiguous_or_changed_page(self):
        driver = Mock()
        visit = idle.Visit(driver, Mock(), Mock())
        visit.observe = Mock(
            return_value=(frame(idle.MENU), [("家园中枢", 1, 2), ("家园中枢", 2, 3)])
        )
        with self.assertRaises(RuntimeError):
            visit.enter()
        driver.click.assert_not_called()
        driver.click.side_effect = lambda f, point, verify: verify(
            frame(idle.MENU, True)
        )
        with self.assertRaises(RuntimeError):
            visit.click(frame(idle.MENU), (1, 2))

    def test_home_page_timeout_returns_to_route_without_resubmitting(self):
        driver = Mock(deadline=100,auto_resume=True)
        check = idle.HomeCheck(driver,Mock())
        check.visit = Mock()
        pages = [None, "pageProduct", "pageProduct", "pageProduct", "pageProduct",
                 "PageHomeBuildingManager", "PageHomeBuildingManager", idle.CENTER,
                 idle.CENTER, idle.MENU, idle.MENU]
        frames = [frame(page) for page in pages]
        for seq,f in enumerate(frames,30):
            f.seq = seq
        with (patch.object(idle,"HomeLabels"),patch.object(idle,"read",side_effect=[frame(idle.WORLD),*frames]),
              patch("home_production.produce",side_effect=idle.HomePageTimeout("页面未知")) as produce):
            self.assertIs(check.execute(None,idle=False), driver.resume_menu.return_value)
        driver.resume_menu.assert_called_once_with(frames[-1])
        self.assertEqual([c.args for c in driver.key.call_args_list],[(win32con.VK_ESCAPE,)]*4)
        driver.click.assert_not_called()
        produce.assert_called_once()
        self.assertTrue(driver.auto_resume)
        self.assertGreater(check.retry_after,0)

    def test_missing_home_labels_reconnect_once_and_use_two_fresh_frames(self):
        driver = Mock()
        visit = idle.Visit(driver,Mock(),Mock())
        clock = iter(i/10 for i in range(80))
        restart = visit.restart_labels = Mock()
        visit.labels_now = Mock(side_effect=[None]*10+[("1",idle.CENTER,[]),("2",idle.CENTER,[])])
        with (patch.object(idle,"read",return_value=frame(idle.CENTER)),
              patch.object(idle.time,"monotonic",side_effect=clock)):
            self.assertEqual(visit.observe(lambda t,r: t==idle.CENTER)[0].top_page,idle.CENTER)
        restart.assert_called_once()
        driver.key.assert_not_called()
        driver.click.assert_not_called()

    def test_escape_does_not_send_cleanup_keys(self):
        driver = Mock()
        driver.wait.return_value = frame(idle.MENU)
        with (
            patch.object(idle, "HomeLabels") as labels,
            patch.object(idle.Visit, "enter", side_effect=RuntimeError("Esc 已停止")),
            self.assertRaisesRegex(RuntimeError, "Esc"),
        ):
            driver.deadline = 100
            idle.HomeCheck(driver, Mock()).execute(None, idle=True)
        driver.key.assert_not_called()
        self.assertEqual(driver.release_inputs.call_count, 2)
        labels.return_value.close.assert_called_once()
