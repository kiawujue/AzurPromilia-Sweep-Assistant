"""Exercise checkbox gestures with Qt events, including one commit per drag."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox

import app
import catch_rules as rules
import sweep
from catch_page import Cards, CatchPage, Targets
from editor import Editor
from test_combat import state


def drag(first, last, point=None, *, retrace=False):
    # Send the move to the press receiver, as with a native mouse grab.
    if point is None:
        point = QPoint(3, 4)
    end = first.mapFromGlobal(last.mapToGlobal(point))
    QTest.mousePress(first, Qt.LeftButton, pos=point)
    QTest.mouseMove(first, end)
    if retrace:
        QTest.mouseMove(first, point)
    QTest.mouseRelease(first, Qt.LeftButton, pos=point if retrace else end)


class CheckGestures(TestCase):
    def setUp(self):
        self.qt = QApplication.instance() or QApplication([])
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "test.json"

    def show(self, widget):
        widget.setAttribute(Qt.WA_DontShowOnScreen)
        widget.show()
        self.qt.processEvents()

        def dispose():
            widget.close()
            widget.deleteLater()
            self.qt.sendPostedEvents(None, QEvent.DeferredDelete)
            self.qt.processEvents()

        self.addCleanup(dispose)
        return widget

    def test_target_cell_edges_and_swipes(self):
        picker = self.show(Targets(None, ()))
        cell = picker.grid.cellWidget
        QTest.mouseClick(cell(0, 1), Qt.LeftButton, pos=QPoint(3, 4))
        self.assertEqual(len(picker.selected()), 1)
        drag(cell(0, 2), cell(0, 1), retrace=True)
        self.assertEqual(len(picker.selected()), 6)
        drag(cell(0, 2), cell(0, 1))
        self.assertFalse(picker.selected())
        drag(cell(0, 2).findChild(QCheckBox), cell(3, 2).findChild(QCheckBox))
        self.assertEqual(len(picker.selected()), 4 * 5)

    def test_card_whitespace_disabled_and_keyboard(self):
        page = self.show(CatchPage(path=self.path))
        picker = self.show(Cards(page, ()))
        boxes = list(picker.checks.values())
        boxes[1].setEnabled(False)
        point = QPoint(boxes[0].width() - 3, 6)
        drag(boxes[0], boxes[-1], point)
        self.assertFalse(boxes[1].isChecked())
        self.assertEqual(len(picker.selected()), len(boxes) - 1)
        drag(boxes[-1], boxes[0], point)
        self.assertFalse(picker.selected())
        QTest.keyClick(boxes[0], Qt.Key_Space)
        self.assertTrue(boxes[0].isChecked())

    def test_rules_save_once_and_recheck_duplicate_targets(self):
        page = CatchPage(path=self.path)
        page.resize(1050, 700)
        page.stock = {k: 1 for k in rules.NAMES}
        a, b = list(rules.FAMILIES)[:2]
        page.commit([rules.Rule(((p, rules.SHINY),)) for p in (a, a, b)])
        self.show(page)
        cell = page.grid.cellWidget
        with patch.object(rules, "save", wraps=rules.save) as save:
            drag(cell(0, 4), cell(2, 4))
            self.assertEqual(save.call_count, 1)
            self.assertEqual([r.enabled for r in rules.load(self.path)], [True, False, True])
            self.qt.processEvents()
            drag(cell(0, 2), cell(2, 2))
            self.assertEqual(save.call_count, 2)
            self.assertTrue(all(r.rainbow for r in rules.load(self.path)))

    def test_defense_options(self):
        e = self.show(Editor(None, state(), self.path))
        e.defend.setChecked(False)
        e.auto_break.setChecked(False)
        drag(e.defend, e.auto_break)
        self.assertTrue(e.defend.isChecked() and e.auto_break.isChecked())
        self.assertTrue(e.counter_time.isEnabled())
        drag(e.auto_break, e.defend)
        self.assertFalse(e.defend.isChecked() or e.auto_break.isChecked())
        self.assertFalse(e.counter_time.isEnabled())

    def test_ignore_replans_once(self):
        with (
            patch.object(
                sweep, "drawing", side_effect=lambda w, p, v: self.path.parent / f"{w}-{p}-{v}.json"
            ),
            patch.object(app, "read", return_value=state()),
            patch.object(app, "game_pid", return_value=1),
        ):
            u = app.App()
            u.search.setText("迅狼")
            self.show(u)
            u.timer.stop()
            lines = {s.line for s in u.chart.spots[:3]}
            self.assertTrue(lines.issubset(u.path))
            with patch.object(u, "solve", wraps=u.solve) as solve:
                drag(u.places.cellWidget(0, 5), u.places.cellWidget(2, 5))
                self.assertEqual(solve.call_count, 1)
                self.assertTrue(lines.isdisjoint(u.path))
