"""Task editing and automatic routes with a small offline route book."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QLabel,
    QMessageBox,
    QPushButton,
    QWidget,
)

import model
import route_book as book
import sweep
import tasks


class TaskEditorTests(TestCase):
    def setUp(self):
        self.qt = QApplication.instance() or QApplication([])
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("tasks.LOG", self.tmp / "tracking.log"))
        self.enterContext(patch("launch.LOG", self.tmp / "tracking.log"))
        self.enterContext(
            patch.object(
                sweep, "drawing", side_effect=lambda w, p, m: self.tmp / f"s-{w}-{p}-{m}.json"
            )
        )
        self.enterContext(
            patch.object(tasks, "start", side_effect=AssertionError("unexpected launch"))
        )
        host = self.host = QWidget()
        host.world, host.mode, host.pet = 100, book.NAME, 500001
        host.frame = model.Frame(1, 100, 0, 0, 0, 1920, 1080, "play", top_page="pageMainMenu", in_battle=False)
        host.home_active = False
        host.pools = {w: model.transfer_nodes(w) for w in model.WORLDS}
        host.book = {}
        for w, pets in ((100, (500001, 500206)), (101, (500516, 500518))):
            for m in [book.NAME, book.FAMILY]:
                entries = host.book[w, m] = {}
                for p in pets:
                    pet = book.FORMS[p]["chain"][-1] if m == book.FAMILY else p
                    spot = model.Spot(
                        w, pet, book.title(pet, m), "w", pet, 0, 0, 0, object_id=pet, group_id=3
                    )
                    entries[pet] = book.Entry(
                        [spot], set(), [sweep.Leg(spot, 1, next(iter(host.pools[w])))]
                    )
        self.t = tasks.Tasks(host, self.tmp / "tasks.json")
        self.t.new_button.click()
        host.setAttribute(Qt.WA_DontShowOnScreen)
        host.resize(1000, 520)
        self.t.resize(host.size())
        host.show()
        self.qt.processEvents()
        self.addCleanup(self.dispose)

    def dispose(self):
        self.host.close()
        self.host.deleteLater()
        self.qt.sendPostedEvents(None, QEvent.DeferredDelete)

    def row(self, i):
        return self.t.steps.itemWidget(self.t.steps.item(i))

    def test_task_rule_picker_saved_ids_launch_and_isolation(self):
        rules = tasks.catch_rules
        t = self.t
        t.name.setText("局部捕捉")
        t.items = [[0, tasks.SCAN, 0, "follow"]]
        self.host.ready_reason = lambda world, **opts: None
        self.host.frame.mode = "play"
        self.host.frame.top_page = "pageMainCity"
        rows = rules.Rules([rules.Rule(((500206, 0),), name="普通"),
                            rules.Rule(((500206, rules.SHINY),), rainbow=True, name="纯闪光")])
        def select(dialog):
            for box in dialog.checks.values():
                box.click()
            dialog.accept()
            return dialog.result()
        with patch.object(rules, "load", return_value=rows), patch.object(tasks.TaskRulePicker, "exec", select):
            t.rule_button.click()
            ids = [r.uid for r in rows]
            self.assertEqual(t.draft()["capture_rules"], ids)
            self.assertTrue(t.save())
            self.assertFalse(any(r.enabled for r in rows))
            self.assertEqual(tasks.Tasks(self.host, t.file).capture_ids, ids)
            self.assertEqual(tasks.unpack_task(self.host, tasks.task_document(self.host, t.draft()), [])[0]["capture_rules"], ids)
            t.load(-1)
            self.assertNotIn("capture_rules", t.draft())
            t.load(0)
            tasks.start.side_effect = None
            with patch("tasks.background.stop_pressed", return_value=False):
                t.run()
            self.assertEqual(tasks.start.call_args.kwargs["capture_rules"], ids)

    def test_daily_scan_and_finished_chests_skip_before_launch(self):
        from chests import Daily

        t = self.t
        self.host.frame = model.Frame(1, 100, 0, 0, 0, 1920, 1080, "play")
        self.host.ready_reason = lambda world, **opts: None
        t.name.setText("每日刷新")
        t.show_add()
        t.step_type.setCurrentIndex(t.step_type.findData(tasks.SCAN))
        t.frequency.setCurrentIndex(t.frequency.findData("daily"))
        t.append()
        self.assertEqual(t.items, [[0, tasks.SCAN, 0, "daily"]])
        t.edit(0)
        self.assertEqual(t.frequency.currentData(), "daily")
        t.cancel_edit()
        t.items.insert(0, [0, tasks.CHESTS, 0, None])
        Daily(self.tmp / "routes" / "chests").set_finished(True)
        tasks.start.side_effect = None
        with (
            patch("tasks.win32api.GetAsyncKeyState", return_value=0),
            patch("tasks.finished", return_value=True),
            patch("tasks.win32process.GetExitCodeProcess", return_value=0),
        ):
            t.run()
            self.assertTrue(tasks.start.call_args.kwargs["scan_maps"])
            self.assertFalse(t.done_today(t.items[1]))
            self.assertTrue(tasks.start.call_args.kwargs["daily_scan"])
            import json
            t.file.with_name("map-scan-daily.json").write_text(json.dumps({
                "day": tasks.date.today().isoformat(), "nodes": sorted(tasks.scan_nodes())
            }), "utf8")
            t.tick()
            t.tick()
            self.assertFalse(t.active)
            self.assertTrue(t.done_today(t.items[1]))
            self.assertFalse(t.done_today([0, tasks.SCAN, 0, "follow"]))
            tasks.start.reset_mock()
            t.run()
            tasks.start.assert_not_called()
            self.assertFalse(t.active)
            with patch("tasks.date") as day:
                day.today.return_value.isoformat.return_value = "2099-01-01"
                self.assertFalse(t.done_today(t.items[1]))

    def test_idle_editor_and_run(self):
        t = self.t
        t.name.setText("挂机测试")
        for permanent in (False, True):
            t.open_picker(None)
            t.step_type.setCurrentIndex(t.step_type.findData(tasks.IDLE))
            t.idle_fields[1].setValue(0)
            self.assertFalse(t.apply_button.isEnabled())
            t.idle_fields[2].setValue(5)
            t.idle_mode.setCurrentIndex(int(permanent))
            t.append()
        expected = [[0, tasks.IDLE, 0, 5], [0, tasks.IDLE, 0, 0]]
        self.assertEqual(t.items, expected)
        doc = tasks.task_document(self.host, t.draft())
        self.assertEqual(tasks.unpack_task(self.host, doc, [])[0]["items"], expected)
        self.assertFalse(tasks.valid_step([0, tasks.IDLE, 0, -1]))
        signals = QSignalSpy(t.home_interval)
        with patch("tasks.monotonic", return_value=1) as clock, patch("tasks.background.stop_pressed", return_value=False):
            t.run()
            self.assertEqual(t.phase, "idling")
            self.assertEqual(t.due, 6)
            clock.return_value = 6
            t.tick()
            self.assertEqual(t.pos, 1)
            self.assertIsNone(t.due)
            clock.return_value = 66
            t.tick()
            t.tick()
            self.assertEqual(signals.count(), 1)
            self.assertTrue(t.active)
            t.stop()
            self.assertFalse(t.active)
            tasks.start.assert_not_called()

    def test_idle_restores_game_once_and_never_in_background(self):
        t = self.t
        self.host.game_pid = 88
        t.name.setText("挂机前台测试")
        t.items = [[0, tasks.IDLE, 0, 0]]
        with (
            patch("tasks.background.enabled", False),
            patch("tasks.background.stop_pressed", return_value=False),
            patch("tasks.game_window", return_value=42) as window,
            patch("tasks.win32process.GetWindowThreadProcessId", return_value=(1, 88)),
            patch("tasks.win32gui") as gui,
        ):
            gui.IsIconic.return_value = True
            gui.GetForegroundWindow.side_effect = [1, 42]
            t.run()
            t.next_home_check = 0
            t.tick()
            t.stop()
            with patch("tasks.background.enabled", True):
                t.run()
                t.stop()
            window.assert_called_once_with(88)
            gui.ShowWindow.assert_called_once_with(42, tasks.win32con.SW_RESTORE)
            gui.SetForegroundWindow.assert_called_once_with(42)

    def test_idle_pauses_before_countdown_then_runs_home(self):
        t = self.t
        t.name.setText("挂机暂停测试")
        t.items = [[0, tasks.IDLE, 0, 120]]
        self.host.frame.top_page = "pageMainCity"
        self.host.home_active = True
        from unittest.mock import MagicMock
        self.host.home_page = MagicMock()
        self.host.home_page.cfg = {"master": True, "idle_seconds": 5}
        with (patch("tasks.start") as start, patch("tasks.finished",return_value=True),
              patch("tasks.win32process.GetExitCodeProcess",return_value=0),
              patch("tasks.background.stop_pressed",return_value=False),
              patch("tasks.monotonic",return_value=1) as clock):
            t.run()
            self.assertEqual(t.phase,"idle_pause")
            self.assertTrue(start.call_args.kwargs["idle_pause"])
            clock.return_value=6
            self.host.frame.top_page="pageMainMenu"
            t.tick()
            self.assertEqual(t.due,126)
            self.assertEqual(t.phase,"idle_home")
            self.assertTrue(start.call_args.kwargs["idle_home"])
            t.tick()
            self.assertEqual(t.phase,"idling")
            self.assertEqual(start.call_count,2)
            clock.return_value = 10
            t.tick()
            self.assertEqual(start.call_count, 2)
            clock.return_value = 11
            t.tick()
            self.assertEqual(start.call_count,3)
            t.tick()
            t.stop()

    def test_home_check_returns_to_round_wait_without_resetting_due_time(self):
        from unittest.mock import MagicMock
        t = self.t
        self.host.home_active = True
        self.host.home_page = MagicMock()
        self.host.home_page.cfg = {"master": True, "idle_seconds": 5}
        t.active, t.stopping, t.worker = True, False, None
        t.round, t.task_started = 2, 0
        t.interval.setValue(90)
        with (patch("tasks.start") as start, patch("tasks.finished",return_value=True),
              patch("tasks.win32process.GetExitCodeProcess",return_value=0),
              patch("tasks.background.stop_pressed",return_value=False),
              patch("tasks.monotonic",return_value=1) as clock):
            t.begin_interval()
            clock.return_value=5
            t.tick()
            start.assert_not_called()
            clock.return_value=6
            t.tick()
            self.assertEqual(t.phase,"idle_home")
            self.assertTrue(start.call_args.kwargs["idle_home"])
            t.tick()
            self.assertEqual(t.phase,"waiting")
            self.assertEqual(t.due,91)
            self.assertEqual(t.next_home_check,11)
            t.active=False

    def test_idle_interval(self):
        t = self.t
        t.name.setText("挂机循环")
        t.items = [[0, tasks.IDLE, 0, 10]]
        t.kind.setCurrentIndex(1)
        t.rounds.setValue(2)
        t.interval.setValue(90)
        signals = QSignalSpy(t.home_interval)
        with patch("tasks.monotonic", return_value=0) as clock, patch("tasks.background.stop_pressed", return_value=False):
            t.run()
            for sec in [10, 70, 71, 100, 101, 111]:
                clock.return_value = sec
                t.tick()
            self.assertFalse(t.active)
            self.assertEqual([signals.at(i)[0] for i in range(signals.count())], ["轮次等待", "轮次到期"])
            tasks.start.assert_not_called()

    def test_round_limit_counts_complete_passes_and_survives_export(self):
        t = self.t
        t.name.setText("循环测试")
        t.kind.setCurrentIndex(1)
        t.items = [[0, tasks.SCAN, 0, "follow"]]
        self.assertEqual(t.rounds.text(), "∞")
        t.rounds.setValue(2)
        doc = tasks.task_document(self.host, t.draft())
        task, _ = tasks.unpack_task(self.host, doc, [])
        self.assertEqual(task["rounds"], 2)
        t.data = [task]
        t.load(0)
        self.assertEqual(t.rounds.value(), 2)
        t.items *= 2
        t.round, t.pos, t.skipped, t.dispatched = 1, 0, 0, True
        with patch.object(t, "menu_worker") as menu:
            t.next_item()
            menu.assert_not_called()
            t.next_item()
            menu.assert_called_once_with("pausing")
            menu.reset_mock()
            t.next_item()
            menu.assert_not_called()
            t.next_item()
            menu.assert_called_once_with("finishing")
            self.assertEqual(t.round, 2)
        t.rounds.setValue(0)
        self.assertEqual(t.rounds.text(), "∞")
        doc["task"]["rounds"] = -1
        with self.assertRaises(ValueError):
            tasks.unpack_task(self.host, doc, [])

    def test_skip_empty_once_then_recheck_after_loop_interval(self):
        t, host = self.t, self.host
        host.nav = QWidget()
        host.ready_reason = lambda world: None
        host.catalog = {500001: host.book[100, book.NAME][500001].spots[0]}
        host.frame = model.Frame(
            1, 100, 0, 0, 0, 1920, 1080, "play", groups_ready=True, groups={500001: (3, "0", "L")}
        )
        t.name.setText("自动跳过")
        t.items = [[100, book.NAME, 500001, None]]
        with (
            patch("tasks.win32api.GetAsyncKeyState", return_value=0),
            patch("tasks.monotonic", return_value=1) as now,
            patch("tasks.finished", return_value=True),
            patch("tasks.win32process.GetExitCodeProcess", return_value=0),
        ):
            t.run()
            self.assertFalse(t.active)
            self.assertIn("已跳过 1 项", t.status.text())
            tasks.start.assert_not_called()
            tasks.start.side_effect = None
            t.kind.setCurrentIndex(1)
            t.interval.setValue(30)
            t.run()
            self.assertTrue(t.active)
            self.assertEqual(t.round, 2)
            tasks.start.assert_called_once_with(None, pause_only=True, scheduled=True, task_started=t.task_started,
                                             combat_targets=[(500001, None, False, True)])
            t.tick()
            self.assertEqual(t.phase, "waiting")
            now.return_value = 30
            t.tick()
            self.assertEqual(tasks.start.call_count, 1)
            now.return_value = 31
            t.tick()
            tasks.start.assert_called_with(None, resume_only=True, task_started=t.task_started)
            t.tick()
            self.assertEqual(t.phase, "refresh")
            t.tick()
            tasks.start.assert_called_with(None, pause_only=True, scheduled=True, task_started=t.task_started,
                                             combat_targets=[(500001, None, False, True)])
            self.assertEqual(t.round, 3)
            t.tick()
            now.return_value = 61
            t.tick()
            tasks.start.assert_called_with(None, resume_only=True, task_started=t.task_started)
            t.tick()
            host.frame.groups[500001] = (3, "1", "L")
            t.tick()
            self.assertEqual(tasks.start.call_count, 5)
            self.assertTrue(tasks.start.call_args.kwargs["scheduled"])
            self.assertEqual(tasks.start.call_args.kwargs["sweep"], [500001])

    def test_stop_during_interval_requests_pause_once(self):
        self.t.active = True
        self.t.task_started = 123
        self.t.stopping = False
        tasks.start.side_effect = None
        self.t.stop()
        self.t.stop()
        tasks.start.assert_called_once_with(None, pause_only=True, task_started=123)
        self.assertTrue(self.t.stopping)

    def test_once_skips_consecutive_empty_items_and_late_worker_check(self):
        t, host = self.t, self.host
        host.nav = QWidget()
        host.ready_reason = lambda world: None
        host.catalog = {p: entry.spots[0] for p, entry in host.book[100, book.NAME].items()}
        host.frame = model.Frame(
            1, 100, 0, 0, 0, 1920, 1080, "play", groups_ready=True,
            groups={p: (3, "0", "L") for p in host.catalog},
        )
        t.name.setText("连续空路径")
        t.items = [[100, book.NAME, p, None] for p in host.catalog]
        with (
            patch("tasks.win32api.GetAsyncKeyState", return_value=0),
            patch("tasks.finished", return_value=True),
            patch("tasks.win32process.GetExitCodeProcess", side_effect=[tasks.EMPTY_SWEEP, 0, 0]),
        ):
            t.run()
            self.assertFalse(t.active)
            self.assertIn("已跳过 2 项", t.status.text())
            tasks.start.assert_not_called()
            tasks.start.side_effect = None
            host.frame.groups = {p: (3, "1", "L") for p in host.catalog}
            t.run()
            self.assertEqual(tasks.start.call_args.kwargs["pet"], 500001)
            t.tick()
            self.assertEqual(tasks.start.call_args.kwargs["pet"], 500206)
            t.tick()
            tasks.start.assert_called_with(None, pause_only=True, scheduled=True, task_started=t.task_started,
                                           combat_targets=[(500001, None, False, True), (500206, None, False, True)])
            t.tick()
            self.assertFalse(t.active)
            self.assertIn("已跳过 1 项", t.status.text())

    def test_escape_while_waiting_stops_before_resume(self):
        t = self.t
        self.host.nav = QWidget()
        t.active, t.stopping, t.phase, t.due = True, False, "waiting", 0
        t.task_started = 123
        tasks.start.side_effect = None
        with (
            patch("tasks.win32api.GetAsyncKeyState", return_value=1),
            patch("tasks.finished", return_value=True),
            patch("tasks.win32process.GetExitCodeProcess", return_value=0),
        ):
            t.tick()
            t.tick()
        self.assertFalse(t.active)
        tasks.start.assert_called_once_with(None, pause_only=True, task_started=123)
        self.assertIn("已停止任务", t.status.text())

    def test_unique_steps_and_family_scope(self):
        t = self.t
        other = self.host.book[101, book.FAMILY]
        other[500001] = other[500518]
        t.show_add()
        self.assertFalse(hasattr(t, "mode"))
        t.more.click()
        self.assertEqual(t.items, [[100, book.FAMILY, 500001, None]])
        t.search.setText("伶牙狼")
        self.assertFalse(t.apply_button.isEnabled())
        t.world.setCurrentIndex(t.world.findData(101))
        self.assertEqual(t.pet.currentData(), 500001)
        t.more.click()
        for kind in (tasks.SCAN, tasks.CHESTS, tasks.SPECIAL):
            idx = t.step_type.findData(kind)
            t.step_type.setCurrentIndex(idx)
            t.more.click()
            self.assertFalse(t.step_type.model().item(idx).isEnabled())
            t.step_type.setCurrentIndex(idx)
            t.append()
            self.assertEqual(sum(x[1] == kind for x in t.items), 1)
        t.cancel_edit()
        t.edit(0)
        self.assertEqual(t.pet.currentData(), 500001)
        t.world.setCurrentIndex(t.world.findData(101))
        self.assertNotEqual(t.pet.currentData(), 500001)
        t.cancel_edit()
        t.edit(4)
        self.assertTrue(t.apply_button.isEnabled())
        t.world.setCurrentIndex(0)
        t.append()
        self.assertEqual(len(t.items), 5)
        self.assertEqual(t.items[4][0], 0)

    def test_legacy_steps_migrate_without_overwriting_until_save(self):
        import json
        old = [[100, book.NAME, 500092, "former"], [100, book.FAMILY, 500001, None],
               [0, tasks.SCAN, 0, "daily"], [0, tasks.SCAN, 0, "follow"]]
        raw = json.dumps([dict(name="old", repeat=False, interval=5, items=old)])
        self.t.file.write_text(raw, "utf8")
        editor = tasks.Tasks(self.host, self.t.file)
        self.assertEqual(editor.items, [[100, book.FAMILY, 500001, None], old[2]])
        self.assertEqual(self.t.file.read_text("utf8"), raw)
        self.assertTrue(editor.save())
        self.assertEqual(next(self.tmp.glob("tasks.*.bak")).read_text("utf8"), raw)

    def test_filter_both_catalogues_and_add_consecutively(self):
        t = self.t
        self.assertTrue(t.empty.isVisible())
        t.add_button.click()
        t.search.setText("不匹配")
        self.assertTrue(t.no_match.isVisible())
        self.assertFalse(t.apply_button.isEnabled())
        self.assertFalse(t.more.isEnabled())
        t.search.setText("驮驮龙")
        self.assertEqual(t.pet.currentData(), 500206)
        self.assertFalse(t.preview.pixmap().isNull())
        t.more.click()
        self.assertEqual(t.items, [[100, book.FAMILY, 500206, None]])
        self.assertTrue(t.add_panel.isVisible())
        t.world.setCurrentIndex(1)
        t.search.setText("木兜兜")
        self.assertEqual(t.pet.currentData(), 500518)
        self.assertEqual(t.pet.count(), 1)
        self.assertEqual(t.chosen.text(), "森浮浮族")
        t.apply_button.click()
        self.assertEqual(t.items[1], [101, book.FAMILY, 500518, None])
        self.assertTrue(t.main.isVisible())
        self.assertFalse(t.empty.isVisible())
        self.assertTrue(any(not v.pixmap().isNull() for v in self.row(1).findChildren(QLabel)))

    def test_special_legacy_world_and_shared_family(self):
        import json
        t = self.t
        self.host.book[101, book.FAMILY][500001] = self.host.book[100, book.FAMILY][500001]
        config = tasks.catch_rules.task_cards()
        config["overrides"] = {"500001": 1000001, "500092": 1000001}
        data = [dict(name="old", repeat=False, interval=5, items=[[101, tasks.SPECIAL, 0, config]])]
        t.file.write_text(json.dumps(data), "utf8")
        restored = tasks.Tasks(self.host, t.file)
        self.assertEqual(restored.items, [[0, tasks.SPECIAL, 0, config]])
        restored.edit(0)
        self.assertTrue(restored.world.isHidden())
        self.assertEqual(restored.cards.grid.rowCount(), 3)
        self.assertEqual(restored.cards.config(), config)

    def test_flawless_global_and_family_cards_round_trip(self):
        rules = tasks.catch_rules
        panel = tasks.TaskCards(self.t, {500001, 500518}, rules.task_cards())
        panel.default.setCurrentIndex(panel.default.findData(rules.FLAWLESS))
        local = panel.choices[500518]
        local.setCurrentIndex(local.findData(rules.FLAWLESS))
        config = panel.config()
        self.assertEqual(config["card"], rules.FLAWLESS)
        self.assertEqual(config["overrides"], {str(p): rules.FLAWLESS for p in (500516, 500517, 500518)})
        restored = tasks.TaskCards(self.t, {500001, 500518}, config)
        self.assertEqual(restored.default.currentData(), rules.FLAWLESS)
        self.assertEqual(restored.choices[500518].currentData(), rules.FLAWLESS)
        stock = {rules.FLAWLESS: 3, rules.RAINBOW: 9}
        self.assertEqual(rules.StationRules(config).card_for_actor(500001, stock), rules.FLAWLESS)
        config["card"] = rules.task_cards()["card"]
        self.assertEqual(rules.StationRules(config).card_for_actor(500516, stock), rules.FLAWLESS)

    def test_inline_cards_group_all_forms_and_keep_legacy_settings(self):
        t = self.t
        t.show_add()
        t.world.setCurrentIndex(t.world.findData(101))
        t.step_type.setCurrentIndex(t.step_type.findData(tasks.SPECIAL))
        panel = t.cards
        self.assertTrue(t.world.isHidden())
        self.assertEqual(panel.grid.rowCount(), 3)
        for choice in (panel.default, *panel.choices.values()):
            self.assertGreaterEqual(choice.findData(tasks.catch_rules.FLAWLESS), 0)
            self.assertEqual(choice.findData(tasks.catch_rules.RAINBOW), -1)
        self.assertEqual([panel.grid.horizontalHeaderItem(i).text() for i in range(3)],
                         ["奇波种族", "幻彩抓闪光", "种族用卡"])
        for row, family in enumerate(panel.choices):
            self.assertIs(panel.grid.cellWidget(row, 2), panel.choices[family])
            self.assertIs(panel.grid.cellWidget(row, 1), panel.rainbow[family].parentWidget())
        panel.rainbow[500518].click()
        self.assertEqual(t.card_config["rainbow_families"], [500518])
        self.assertFalse(panel.rainbow[500001].isChecked())
        row = list(panel.choices).index(500518)
        self.assertEqual(panel.grid.item(row, 0).text(), "森浮浮族")
        panel.search.setText("木兜兜")
        self.assertFalse(panel.grid.isRowHidden(row))
        panel.search.setText("500516")
        self.assertTrue(panel.grid.isRowHidden(row))
        panel.choices[500518].setCurrentIndex(1)
        config = panel.config()
        self.assertEqual(set(config["overrides"]), {"500516", "500517", "500518"})
        self.assertIn("1 个种族", tasks.card_summary(config))
        config["overrides"].pop("500516")
        legacy = tasks.TaskCards(t, {500518}, config)
        self.assertEqual(legacy.config(), config)
        legacy.choices[500518].setCurrentIndex(0)
        self.assertFalse(legacy.config()["overrides"])

    def test_boss_sweep_types_persist_and_launch_as_one_cross_map_step(self):
        t, host = self.t, self.host
        host.boss_settings = tasks.Policy()
        host.ready_reason = lambda world, **kwargs: None
        host.frame.top_page = "pageMainCity"
        t.name.setText("双图首领")
        t.show_add()
        t.step_type.setCurrentIndex(t.step_type.findData(tasks.BOSS))
        for box in t.boss_checks.values():
            box.click()
        self.assertFalse(t.apply_button.isEnabled())
        t.boss_checks["daily"].click()
        t.boss_checks["elite"].click()
        t.append()
        t.mixed.setChecked(True)
        self.assertTrue(t.save())
        self.assertEqual(tasks.Tasks(host, t.file).items, [[0, tasks.BOSS, 0, ["elite", "daily"]]])
        t.edit(0)
        self.assertFalse(t.boss_checks["normal"].isChecked())
        t.cancel_edit()
        tasks.start.side_effect = None
        with (patch("tasks.win32api.GetAsyncKeyState", return_value=0),
              patch("tasks.finished", return_value=True),
              patch("tasks.win32process.GetExitCodeProcess", return_value=0)):
            t.run()
            params = tasks.start.call_args.kwargs
            self.assertTrue(params["scheduled"])
            self.assertEqual(params["boss_types"], ["elite", "daily"])
            self.assertEqual(params["mixed"]["stops"], [])
            self.assertNotIn("boss_types", params["mixed"])
            t.tick()
            t.tick()
            self.assertFalse(t.active)

    def test_egg_types_persist_and_launch_without_opening_egg_page(self):
        t, host = self.t, self.host
        host.ready_reason = lambda world, **kwargs: None
        host.frame.top_page = "pageMainCity"
        t.name.setText("两图捡蛋")
        t.show_add()
        t.step_type.setCurrentIndex(t.step_type.findData(tasks.EGGS))
        for box in t.egg_checks.values():
            box.click()
        self.assertFalse(t.apply_button.isEnabled())
        t.egg_checks["EggRare"].click()
        t.egg_checks["EggSpecial"].click()
        t.append()
        self.assertTrue(t.save())
        kinds = ["EggRare", "EggSpecial"]
        self.assertEqual(tasks.Tasks(host, t.file).items, [[0, tasks.EGGS, 0, kinds]])
        for invalid in ([], ["ChestEnemies"], [None], ["EggRare", "EggRare"]):
            self.assertFalse(tasks.valid_step([0, tasks.EGGS, 0, invalid]))
        t.edit(0)
        self.assertEqual([k for k,v in t.egg_checks.items() if v.isChecked()], kinds)
        t.cancel_edit()
        tasks.start.side_effect = None
        with (patch("tasks.win32api.GetAsyncKeyState", return_value=0),
              patch("tasks.finished", return_value=True),
              patch("tasks.win32process.GetExitCodeProcess", return_value=0)):
            t.run()
            params = tasks.start.call_args.kwargs
            self.assertTrue(params["scheduled"])
            self.assertEqual(params["egg_route"], ("scheduled",tuple(kinds)))
            t.tick()
            t.tick()
            self.assertFalse(t.active)

    def test_all_orders_mix_boss_chest_and_kibo_without_dropping_stops(self):
        from itertools import permutations
        from types import SimpleNamespace
        import chests, route_overview as overview, sweep_network, route_preview
        t, host = self.t, self.host
        host.chest_page = None
        host.boss_settings = SimpleNamespace(avoid=True)
        host.kibo = SimpleNamespace(by_world={})
        host.catalog = {p:e.spots[0] for p,e in host.book[100, book.NAME].items()}
        boss = [0,tasks.BOSS,0,["elite"]]
        chest = [0,tasks.CHESTS,0,None]
        kibo = [100,book.NAME,500001,None]
        t.mixed.setChecked(True)
        t.task_started, t.round = 123, 1
        self.enterContext(patch.object(t,"done_today",return_value=False))
        self.enterContext(patch("chests.Daily.read",return_value={}))
        self.enterContext(patch("daily_chests.cached",return_value=({5:chests.Chest(100,5,"ChestEnemies",1,0,1)},{})))
        import eggs
        egg = [0,tasks.EGGS,0,["EggSpecial"]]
        self.enterContext(patch("eggs.cached",return_value={
            6:eggs.Egg(100,6,"EggSpecial",2,0,2), 7:eggs.Egg(100,7,"EggPlain",3,0,3)}))
        for items in permutations([boss,chest,kibo,egg]):
            t.items = list(items)
            groups, errors = overview.schedule(host,t.items,100,mixed=True)
            self.assertFalse(errors)
            chart = SimpleNamespace(world=100,redraw=lambda:None)
            count = overview.render(chart,groups,30,nodes=host.pools[100],single=True)
            self.assertGreater(count,0)
            self.assertCountEqual([l.stop.kind for l in chart.links],["BOSS 扫荡"]*5+["奇波扫荡","野生宝箱","奇波蛋扫荡"])
            self.assertEqual(len(list(sweep_network.anchors(chart))),8)
            self.assertEqual(len(route_preview.schedule_geometry(chart)[1]),8)
            for i,item in enumerate(items):
                t.pos = i
                plan = t.mixed_plan([500001] if item==kibo else ())
                self.assertEqual(bool(plan.get("boss_types")),boss in items[i+1:])
                self.assertEqual(bool(plan.get("chests")),chest in items[i+1:])
                self.assertEqual(plan.get("egg_types"), egg[3] if egg in items[i+1:] else None)
                self.assertEqual(bool(plan["stops"]),kibo in items[i+1:])

    def test_mixed_schedule_inline_cards_and_dispatch(self):
        t, host = self.t, self.host
        host.ready_reason = lambda world, **kwargs: None
        host.boss_settings = tasks.Policy()
        host.frame = state = model.Frame(1, 100, 0, 0, 0, 1920, 1080, "play")
        host.catalog = {p: e.spots[0] for p, e in host.book[100, book.NAME].items()}
        t.name.setText("组合任务")
        t.show_add()
        t.step_type.setCurrentIndex(t.step_type.findData(tasks.CHESTS))
        t.more.click()
        t.step_type.setCurrentIndex(t.step_type.findData(tasks.SPECIAL))
        self.assertTrue(t.apply_button.isEnabled())
        panel = t.cards
        self.assertFalse(panel.isWindow())
        self.assertEqual(set(panel.choices), set(host.catalog) | {500518})
        self.assertFalse(state.rarities)
        self.assertTrue(all(c.currentData() is None for c in panel.choices.values()))
        panel.default.setCurrentIndex(1)
        panel.choices[500001].setCurrentIndex(1)
        panel.auto.click()
        self.assertFalse(panel.choices[500001].isEnabled())
        self.assertTrue(panel.rainbow[500001].isEnabled())
        panel.rainbow[500001].click()
        panel.auto.click()
        t.append()
        t.show_add()
        t.append()
        self.assertTrue(t.save())
        self.assertEqual(t.items[1][3]["overrides"], {"500001": 1000001, "500092": 1000001})
        self.assertEqual(tasks.Tasks(host, t.file).items, t.items)
        t.edit(1)
        self.assertTrue(t.cards.rainbow[500001].isChecked())
        self.assertFalse(t.cards.rainbow[500518].isChecked())
        t.cancel_edit()
        tasks.start.side_effect = None
        with (
            patch("tasks.win32api.GetAsyncKeyState", return_value=0),
            patch("tasks.finished", return_value=True),
            patch("tasks.win32process.GetExitCodeProcess", return_value=0),
        ):
            t.run()
            self.assertEqual(tasks.start.call_args.kwargs["chest_route"], "scheduled")
            t.tick()
            payload = tasks.start.call_args.kwargs["special_task"]
            self.assertEqual(payload["cards"], t.items[1][3])
            self.assertEqual(set(payload["routes"]), {"100", "101"})
            self.assertTrue(all(payload["routes"].values()))
            t.tick()
            self.assertEqual(tasks.start.call_args.kwargs["pet"], host.pet)
            t.tick()
            t.tick()
            self.assertFalse(t.active)

    def test_special_after_scan_or_before_eggs_and_idle_boundary(self):
        from types import SimpleNamespace
        from records import SpecialRoutes
        t, host = self.t, self.host
        t.task_started, t.round = 123, 1
        host.boss_settings = tasks.Policy()
        host.kibo = SimpleNamespace(by_world={}, display={})
        host.catalog = {e.spots[0].line: e.spots[0] for w in model.WORLDS
                        for e in host.book[w, book.NAME].values()}
        t.mixed.setChecked(True)
        cards = tasks.catch_rules.task_cards()
        t.items = [[0, tasks.SCAN, 0, "daily"], [0, tasks.SPECIAL, 0, cards],
                   [0, tasks.EGGS, 0, ["EggRare"]], [0, tasks.IDLE, 0, 10], [0, tasks.CHESTS, 0, None]]
        t.pos = 0
        self.assertEqual(t.mixed_plan()["special"]["cards"], cards)
        t.pos = 1
        self.assertFalse(t.check_new_specials(False))
        t.pos = 2
        self.assertEqual(t.mixed_plan()["special"]["cards"], cards)
        radar = SpecialRoutes(self.tmp / "special-routes.json", [123, 1])
        f = model.Frame(15, 100, 0, 0, 0, 1920, 1080, "play", groups_ready=True, markers={500001: None})
        radar.observe(f)
        tasks.start.side_effect = None
        t.stopping = False
        self.assertTrue(t.check_new_specials(False))
        job = tasks.start.call_args.kwargs["special_task"]
        self.assertTrue(job["only_new"])
        self.assertEqual(job["markers"], {"100": {500001: None}})
        self.assertFalse(t.check_new_specials(False))
        t.pos = 4
        self.assertNotIn("special", t.mixed_plan())

    def test_scan_after_special_dispatches_once_before_continuing_queue(self):
        from types import SimpleNamespace
        from records import SpecialRoutes
        t, host = self.t, self.host
        host.frame.top_page = "pageMainCity"
        host.ready_reason = lambda world, **opts: None
        host.kibo = SimpleNamespace(by_world={}, display={})
        host.catalog = {e.spots[0].line: e.spots[0] for w in model.WORLDS
                        for e in host.book[w, book.NAME].values()}
        t.name.setText("落地后复核")
        row = tasks.catch_rules.Rule(((500206, 2),), rainbow=True)
        t.set_capture_rules([row.uid])
        self.enterContext(patch.object(tasks.catch_rules, "load", return_value=tasks.catch_rules.Rules([row])))
        t.items = [[0, tasks.SPECIAL, 0, tasks.catch_rules.task_cards()],
                   [0, tasks.SCAN, 0, "follow"], [0, tasks.BOSS, 0, ["daily"]]]
        t.mixed.setChecked(False)
        tasks.start.side_effect = None
        with (patch("tasks.win32api.GetAsyncKeyState", return_value=0),
              patch("tasks.finished", return_value=True),
              patch("tasks.win32process.GetExitCodeProcess", return_value=0),
              patch("route_overview.schedule", return_value=([], []))):
            t.run()
            self.assertIn("special_task", tasks.start.call_args.kwargs)
            self.assertNotIn("capture_rules", tasks.start.call_args.kwargs)
            t.tick()
            job = tasks.start.call_args.kwargs
            self.assertTrue(job["scan_maps"])
            radar = SpecialRoutes(self.tmp / "special-routes.json", job["itinerary"]["special_round"])
            radar.observe(model.Frame(15, 100, 0, 0, 0, 1920, 1080, "play",
                                      groups_ready=True, markers={500001: None}))
            t.tick()
            self.assertTrue(tasks.start.call_args.kwargs["special_task"]["only_new"])
            self.assertNotIn("capture_rules", tasks.start.call_args.kwargs)
            self.assertEqual(t.pos, 1)
            t.tick()
            self.assertEqual(tasks.start.call_args.kwargs["boss_types"], ["daily"])
            self.assertEqual(tasks.start.call_args.kwargs["capture_rules"], [row.uid])
            self.assertEqual(t.pos, 2)
            t.tick()
            self.assertTrue(tasks.start.call_args.kwargs["pause_only"])
            t.tick()
            self.assertFalse(t.active)
            self.assertEqual(tasks.start.call_count, 5)

    def test_radius_change_persists_without_an_editor_or_saved_points(self):
        t = self.t
        t.name.setText("距离")
        t.show_add()
        t.apply_button.click()
        t.mixed.click()
        t.radius.setValue(5)
        self.assertTrue(t.save())
        self.assertEqual(t.data[0]["radius"], 5)
        self.assertNotIn("path_edits", t.data[0])
        self.assertNotIn("pins", t.data[0])
        self.assertFalse(hasattr(t, "radius_decision"))

    def test_mixed_radius_500_survives_restart_and_import(self):
        t = self.t
        t.name.setText("远距离")
        t.show_add()
        t.apply_button.click()
        t.mixed.click()
        t.radius.selectAll()
        QTest.keyClicks(t.radius, "500")
        QTest.keyClick(t.radius, Qt.Key_Return)
        self.assertEqual(t.radius.maximum(), 500)
        self.assertTrue(t.save())
        reopened = tasks.Tasks(self.host, self.tmp / "tasks.json")
        self.assertEqual(reopened.radius.value(), 500)
        doc = tasks.task_document(self.host, reopened.data[0])
        self.assertEqual(tasks.unpack_task(self.host, doc, [])[0]["radius"], 500)
        doc["task"]["radius"] = 501
        with self.assertRaises(ValueError):
            tasks.unpack_task(self.host, doc, [])

    def test_mixed_sweep_is_per_task_and_keeps_distance(self):
        t = self.t
        self.assertFalse(t.mixed.isChecked())
        self.assertTrue(t.radius.isEnabled())
        self.assertEqual(t.radius.text(), "30")
        self.assertEqual(t.radius.buttonSymbols(), tasks.QSpinBox.NoButtons)
        self.assertEqual(t.radius_unit.text(), "米")
        self.assertFalse(hasattr(t, "route_mode"))
        t.name.setText("混合")
        t.show_add()
        t.apply_button.click()
        t.radius.selectAll()
        QTest.keyClicks(t.radius, "42")
        QTest.keyClick(t.radius, Qt.Key_Return)
        self.assertEqual(t.radius.value(), 42)
        self.assertFalse(t.mixed.isChecked())
        t.mixed.click()
        self.assertEqual(t.radius.text(), "42")
        self.assertTrue(t.save())
        t.new()
        self.assertFalse(t.mixed.isChecked())
        t.load(0)
        self.assertTrue(t.mixed.isChecked())
        self.assertEqual(t.radius.value(), 42)
        self.assertFalse(hasattr(t, "route_mode"))
        self.assertFalse(t.save_button.isEnabled())

    def test_manual_order_drives_worker_and_insertions_even_when_mixed(self):
        from dataclasses import replace
        from types import SimpleNamespace
        import json

        t, host = self.t, self.host
        host.ready_reason = lambda *a, **kw: None
        host.frame.top_page = "pageMainCity"
        host.kibo = SimpleNamespace(by_world={})
        host.boss_settings = tasks.Policy()
        host.catalog = {}
        manual = []
        for pet, x in zip(host.book[100, book.FAMILY], (150, 2)):
            entry = host.book[100, book.FAMILY][pet]
            point = replace(entry.spots[0], x=x)
            entry.spots[0] = point
            entry.legs[0] = sweep.Leg(point, 1, next(iter(host.pools[100])))
            host.catalog[point.line] = point
            manual.append([100, book.FAMILY, pet, None])
        t.name.setText("手动排序")
        t.items = manual.copy()
        tasks.start.side_effect = None
        with (patch("tasks.win32api.GetAsyncKeyState", return_value=0),
              patch("tasks.finished", return_value=True),
              patch("tasks.win32process.GetExitCodeProcess", return_value=0)):
            for mixed in (True, False):
                tasks.start.reset_mock()
                t.mixed.setChecked(mixed)
                t.run()
                expected = manual
                self.assertEqual(t.items, manual)
                self.assertEqual(t.execution_items, expected)
                self.assertEqual(json.loads(t.file.read_text("utf8"))[0]["items"], manual)
                self.assertEqual(tasks.start.call_args.kwargs["pet"], expected[0][2])
                if mixed:
                    plan = tasks.start.call_args.kwargs["mixed"]
                    self.assertEqual([s[0] for s in plan["stops"]], [expected[1][2]])
                else:
                    self.assertNotIn("mixed", tasks.start.call_args.kwargs)
                t.tick()
                self.assertEqual(tasks.start.call_args.kwargs["pet"], expected[1][2])
                t.tick()
                t.tick()
                self.assertFalse(t.active)
                self.assertEqual(t.execution_items, manual)

    def test_priority_applies_to_whole_route_including_other_tasks_before_first_target(self):
        from types import SimpleNamespace
        import route_overview as overview
        import task_paths

        t, host = self.t, self.host
        pad = model.Node(1000004, 0, 0, 0, 0, "起点")
        north = model.Node(1000015, 0, -200, 0, 400, "北面")
        host.pools = {100: {p.id: p for p in (pad, north)}}
        host.kibo = SimpleNamespace(by_world={})
        host.boss_settings = tasks.Policy()
        water = model.Spot(100, 500098, "水岩卫", "固定", 1, 100, 0, 0, object_id=1, group_id=1)
        cat = model.Spot(100, 500118, "落星猫", "固定", 2, 40, 0, 0, object_id=2, group_id=2)
        other = model.Spot(100, 500118, "落星猫", "固定", 3, -180, 0, 400, object_id=3, group_id=3)
        host.catalog = {p.line: p for p in (water, cat, other)}
        host.book[100, book.FAMILY] = {
            water.pet: book.Entry([water], set(), [sweep.Leg(water, 1, pad.id)]),
            cat.pet: book.Entry([cat, other], set(), [sweep.Leg(cat, 1, pad.id), sweep.Leg(other, 1, north.id)]),
        }
        t.items = [[100, book.FAMILY, p.pet, None] for p in (water, cat)]
        t.task_started, t.round, t.pos = 123, 1, 0
        t.radius.setValue(10)
        t.mixed.setChecked(True)

        def preview():
            groups, errors = overview.schedule(host, t.items, 100, mixed=True)
            self.assertFalse(errors)
            links = task_paths.layout(groups, 10, single=True, nodes=host.pools[100])
            return [(link.node.id if link.node else None, link.stop.ident) for link in links]

        self.assertEqual(preview(), [(pad.id, 2), (None, 1), (north.id, 3)])
        plan = t.mixed_plan([1])
        self.assertEqual(plan["visit_order"], [1])
        chain = plan["chains"]["1"]
        self.assertEqual(chain["node"], pad.id)
        self.assertEqual([line for line, _ in chain["before"]], [2, 1])
        self.assertFalse(chain["departures"])
        self.assertIn(2, [row[0] for row in plan["stops"]])
        t.reorder(1, 0)
        self.assertEqual(preview()[0], (north.id, 3))
        t.reorder(0, 1)
        t.items.insert(1, [0, tasks.IDLE, 0, 30])
        self.assertEqual(preview(), [(pad.id, 1), (north.id, 3), (pad.id, 2)])
        self.assertFalse(t.mixed_plan([1])["stops"])

    def test_save_requires_a_changed_complete_task(self):
        t = self.t
        self.assertFalse(t.save_button.isEnabled())
        t.name.setText("巡回")
        self.assertFalse(t.save_button.isEnabled())
        t.show_add()
        t.apply_button.click()
        self.assertTrue(t.save_button.isEnabled())
        t.save_button.click()
        self.assertFalse(t.save_button.isEnabled())
        t.kind.setCurrentIndex(1)
        self.assertTrue(t.save_button.isEnabled())
        t.kind.setCurrentIndex(0)
        self.assertFalse(t.save_button.isEnabled())
        t.name.setText("巡回  ")
        self.assertFalse(t.save_button.isEnabled())
        t.name.setText("新任务")
        self.assertTrue(t.save_button.isEnabled())
        t.remove(0)
        self.assertFalse(t.save_button.isEnabled())
        t.load(0)
        self.assertFalse(t.save_button.isEnabled())

    def test_edit_existing_step_in_place_and_cancel(self):
        t = self.t
        t.name.setText("巡回")
        t.show_add()
        t.apply_button.click()
        self.assertTrue(t.save())
        original = t.file.read_bytes()
        edit = next(b for b in self.row(0).findChildren(QPushButton) if b.text() == "编辑")
        edit.click()
        self.assertFalse(hasattr(t, "route"))
        self.assertTrue(t.more.isHidden())
        t.search.setText("驮驮龙")
        self.assertIsNotNone(t.pet.currentItem())
        t.search.setText("迅狼")
        self.assertIsNotNone(t.pet.currentItem())
        t.world.setCurrentIndex(1)
        t.cancel_edit()
        self.assertEqual(t.items, [[100, book.FAMILY, 500001, None]])
        t.edit(0)
        t.world.setCurrentIndex(1)
        t.apply_button.click()
        self.assertEqual(t.items, [[101, book.FAMILY, 500518, None]])
        self.assertEqual(t.file.read_bytes(), original)
        self.assertTrue(t.save())
        self.assertEqual(tasks.Tasks(self.host, t.file).items, t.items)

    def test_edit_switch_to_valley_settles_near_grid_wrap_boundary(self):
        t = self.t
        # 42 families fit in five rows of nine, but need six rows of eight.
        entries = self.host.book[100, book.FAMILY]
        for pet, form in book.FORMS.items():
            if len(entries) == 42:
                break
            if form["chain"][-1] == pet:
                entries.setdefault(pet, next(iter(entries.values())))
        t.items = [[101, book.FAMILY, 500518, None]]
        t.edit(0)
        for width, height in [(1408, 780), (1138, 870), (1000, 520)]:
            with self.subTest(width=width, height=height):
                t.world.setCurrentIndex(t.world.findData(101))
                t.resize(width, height)
                for _ in range(6):
                    self.qt.processEvents()
                t.world.setCurrentIndex(t.world.findData(100))
                for _ in range(8):
                    self.qt.processEvents()
                self.assertEqual(t.pet.count(), 42)
                changes = QSignalSpy(t.pet.verticalScrollBar().rangeChanged)
                for _ in range(10):
                    self.qt.processEvents()
                self.assertEqual(changes.count(), 0)
                self.assertTrue(
                    t.pet.viewport().rect().intersects(t.pet.visualItemRect(t.pet.currentItem()))
                )
                self.assertFalse(hasattr(t,"route"))

    def test_import_legacy_task_discards_recording_and_points_but_keeps_target(self):
        old = dict(name="旧任务",repeat=False,interval=1,
                   items=[[100,book.FAMILY,500001,"北侧"]],pins={"a":2},path_edits={"p":[1]})
        doc = dict(format="kibo.schedule",version=1,task=old,routes={"北侧":[123]})
        task, plans = tasks.unpack_task(self.host,doc,[])
        self.assertEqual(task["items"],[[100,book.FAMILY,500001,None]])
        self.assertFalse(plans)
        self.assertNotIn("pins",task)
        self.assertNotIn("path_edits",task)
        self.assertEqual(old["items"][0][-1],"北侧")
        self.assertEqual(tasks.task_document(self.host,old)["task"],task)

    def test_old_precision_is_ignored_for_all_steps(self):
        from fixed_sweep import FixedTravel
        from unittest.mock import Mock
        t = self.t
        t.items = [[100,3,500001,None], [0,tasks.CHESTS,0,None]]
        t.name.setText("旧任务")
        self.assertTrue(t.save())
        t.data[0]["precision"] = [False, True]
        t.new()
        t.load(0)
        self.assertNotIn("precision", t.draft())
        self.assertNotIn("precision", tasks.automatic_task(t.data[0]))
        mover = FixedTravel(Mock(), Mock(), transit=True)
        self.assertTrue(mover.strict)
        self.assertEqual(mover.strict_height, 3.0)

    def test_drag_arrows_and_delete_edit_only_this_draft(self):
        t = self.t
        a, b, c = [100, 3, 500001, None], [100, 3, 500206, None], [101, 3, 500518, None]
        t.items = [a, b, c]
        t.name.setText("路线")
        t.save()
        self.qt.processEvents()
        grip = next(v for v in self.row(0).findChildren(QLabel) if v.toolTip() == "拖动调整顺序")
        target = grip.rect().center() + QPoint(0, 168)
        QTest.mousePress(grip, Qt.LeftButton)
        QTest.mouseMove(grip, target)
        self.assertTrue(t.steps.marker.isVisible())
        QTest.mouseRelease(grip, Qt.LeftButton, pos=target)
        self.assertEqual(t.items, [b, c, a])
        next(b for b in self.row(2).findChildren(QPushButton) if b.toolTip() == "上移").click()
        self.assertEqual(t.items, [b, a, c])
        next(b for b in self.row(0).findChildren(QPushButton) if b.toolTip() == "移除").click()
        self.assertEqual(t.items, [a, c])
        self.assertEqual(t.data[0]["items"], [a, b, c])

    def test_switching_task_can_cancel_or_save_unsaved_changes(self):
        t = self.t
        for name in ("白天", "夜间"):
            t.new()
            t.name.setText(name)
            t.show_add()
            t.apply_button.click()
            self.assertTrue(t.save())
        t.name.setText("晚上")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Cancel):
            t.list.setCurrentRow(0)
        self.assertEqual(t.list.currentRow(), 1)
        self.assertEqual(t.name.text(), "晚上")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Save):
            t.list.setCurrentRow(0)
        self.assertEqual(t.index, 0)
        self.assertEqual(t.name.text(), "白天")
        self.assertEqual(t.data[1]["name"], "晚上")
