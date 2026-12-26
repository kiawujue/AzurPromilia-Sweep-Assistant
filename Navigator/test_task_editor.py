"""Task editing with a small offline route book and a temporary named path."""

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
        self.lib = tasks.library(100, book.FAMILY, host.pet)
        self.lib.save("北侧", [500001])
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
            tasks.start.assert_called_once_with(None, pause_only=True, scheduled=True, task_started=t.task_started)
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
            tasks.start.assert_called_with(None, pause_only=True, scheduled=True, task_started=t.task_started)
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
            tasks.start.assert_called_with(None, pause_only=True, scheduled=True, task_started=t.task_started)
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

    def test_radius_change_offers_cancel_keep_and_delete(self):
        from route_overview import Leg
        from test_mixed_sweep import stop
        import task_paths

        t = self.t
        t.name.setText("距离")
        t.show_add()
        t.apply_button.click()
        t.mixed.click()
        pad = model.Node(1000004, 0, 0, 0, 0, "起点")
        a, b = stop(1, 100, 0), stop(2, 50, 20)
        groups = [[Leg(s, pad, [pad, s.point])] for s in (a, b)]
        self.enterContext(patch("route_overview.schedule", side_effect=lambda h,i,w,**kw: (groups if w==100 else [], [])))
        links = list(task_paths.layout(groups, 30))
        shape = task_paths.shape_for(100, links, {})
        shape.edges[0].insert(0, .5, 8)
        t.path_edits = task_paths.save_links(links, shape, {})
        with patch.object(t, "radius_decision", side_effect=["cancel", "keep", "delete"]) as ask:
            t.radius.setValue(5)
            self.assertEqual(t.radius.value(), 30)
            t.radius.setValue(5)
            self.assertEqual(t.radius.value(), 5)
            self.assertTrue(t.save())
            self.assertIn(links[0].key, t.link_keys(t.items, 5))
            self.assertIn(links[0].key, t.path_edits)
            t.radius.setValue(6)
            self.assertEqual(ask.call_count, 3)
            self.assertFalse(t.path_edits)
            self.assertFalse(t.pins)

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
        t.route.setCurrentIndex(1)
        t.apply_button.click()
        self.assertTrue(t.save())
        original = t.file.read_bytes()
        edit = next(b for b in self.row(0).findChildren(QPushButton) if b.text() == "编辑")
        edit.click()
        self.assertEqual(t.route.currentData(), self.lib.selected)
        self.assertTrue(t.more.isHidden())
        t.search.setText("驮驮龙")
        self.assertIsNone(t.route.currentData())
        t.search.setText("迅狼")
        self.assertEqual(t.route.currentData(), self.lib.selected)
        t.world.setCurrentIndex(1)
        t.cancel_edit()
        self.assertEqual(t.items, [[100, book.FAMILY, 500001, self.lib.selected]])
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
                self.assertTrue(t.route.isVisible())

    def test_replace_missing_route_inline_and_reject_invalid_one(self):
        t = self.t
        t.show_add()
        t.route.setCurrentIndex(1)
        t.apply_button.click()
        old = self.lib.selected
        self.lib.delete(old)
        self.lib.save("错误站点", [123])
        t.render()
        t.edit(0)
        self.assertFalse(t.apply_button.isEnabled())
        self.assertIn("已删除", t.notice.text())
        self.assertEqual(t.route.currentData(), old)
        t.cancel_edit()
        choice = self.row(0).findChild(QComboBox, "rowRoute")
        self.assertTrue(choice.property("missing"))
        choice.setCurrentIndex(1)
        choice.activated.emit(1)
        self.assertEqual(t.items[0][3], old)
        self.assertEqual(choice.currentData(), old)
        choice.setCurrentIndex(0)
        choice.activated.emit(0)
        self.assertIsNone(t.items[0][3])
        self.assertFalse(self.row(0).findChild(QComboBox, "rowRoute").property("missing"))

    def test_navigation_tracks_steps(self):
        t = self.t
        a,b = [100,3,500001,None], [0,tasks.CHESTS,0,None]
        t.items = [a,b]
        t.name.setText("精密导航")
        t.set_precise(a, False)
        t.set_precise(b, True)
        self.assertTrue(t.save())
        t.new()
        t.load(0)
        self.assertEqual(t.draft()["precision"], [False,True])
        t.items.reverse()
        self.assertEqual(t.draft()["precision"], [True,False])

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
