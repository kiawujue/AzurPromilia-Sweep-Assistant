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
        self.lib = tasks.library(100, book.NAME, host.pet)
        self.lib.save("北侧", [500001])
        self.t = tasks.Tasks(host, self.tmp / "tasks.json")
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
            tasks.start.assert_called_once_with(None, pause_only=True, scheduled=True)
            t.tick()
            self.assertEqual(t.phase, "waiting")
            now.return_value = 30
            t.tick()
            self.assertEqual(tasks.start.call_count, 1)
            now.return_value = 31
            t.tick()
            tasks.start.assert_called_with(None, resume_only=True)
            t.tick()
            self.assertEqual(t.phase, "refresh")
            t.tick()
            tasks.start.assert_called_with(None, pause_only=True, scheduled=True)
            self.assertEqual(t.round, 3)
            t.tick()
            now.return_value = 61
            t.tick()
            tasks.start.assert_called_with(None, resume_only=True)
            t.tick()
            host.frame.groups[500001] = (3, "1", "L")
            t.tick()
            self.assertEqual(tasks.start.call_count, 5)
            self.assertTrue(tasks.start.call_args.kwargs["scheduled"])
            self.assertEqual(tasks.start.call_args.kwargs["sweep"], [500001])

    def test_stop_during_interval_requests_pause_once(self):
        self.t.active = True
        self.t.stopping = False
        tasks.start.side_effect = None
        self.t.stop()
        self.t.stop()
        tasks.start.assert_called_once_with(None, pause_only=True)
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
            tasks.start.assert_called_with(None, pause_only=True, scheduled=True)
            t.tick()
            self.assertFalse(t.active)
            self.assertIn("已跳过 1 项", t.status.text())

    def test_escape_while_waiting_stops_before_resume(self):
        t = self.t
        self.host.nav = QWidget()
        t.active, t.stopping, t.phase, t.due = True, False, "waiting", 0
        tasks.start.side_effect = None
        with (
            patch("tasks.win32api.GetAsyncKeyState", return_value=1),
            patch("tasks.finished", return_value=True),
            patch("tasks.win32process.GetExitCodeProcess", return_value=0),
        ):
            t.tick()
            t.tick()
        self.assertFalse(t.active)
        tasks.start.assert_called_once_with(None, pause_only=True)
        self.assertIn("已停止任务", t.status.text())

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
        self.assertEqual(t.items, [[100, book.NAME, 500206, None]])
        self.assertTrue(t.add_panel.isVisible())
        t.world.setCurrentIndex(1)
        t.search.setText("木兜兜")
        self.assertEqual(t.pet.currentData(), 500516)
        t.mode.setCurrentIndex(1)
        self.assertEqual(t.pet.count(), 1)
        self.assertEqual(t.chosen.text(), "森浮浮族")
        t.apply_button.click()
        self.assertEqual(t.items[1], [101, book.FAMILY, 500518, None])
        self.assertTrue(t.main.isVisible())
        self.assertFalse(t.empty.isVisible())
        self.assertTrue(any(not v.pixmap().isNull() for v in self.row(1).findChildren(QLabel)))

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
        self.assertEqual(t.items, [[100, 0, 500001, self.lib.selected]])
        t.edit(0)
        t.world.setCurrentIndex(1)
        t.mode.setCurrentIndex(1)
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

    def test_drag_arrows_and_delete_edit_only_this_draft(self):
        t = self.t
        a, b, c = [100, 0, 500001, None], [100, 0, 500206, None], [101, 3, 500518, None]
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
