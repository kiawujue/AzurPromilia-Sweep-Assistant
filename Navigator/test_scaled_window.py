from ctypes.wintypes import RECT
from unittest import TestCase

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from scaled_window import HEIGHT, WIDTH, ScaledWindow, constrain


class ScaleTests(TestCase):
    def scaled_app(self):
        from unittest.mock import patch

        import app
        from test_combat import default_plan_book, state

        self.qt = QApplication.instance() or QApplication([])
        self.enterContext(default_plan_book())
        self.enterContext(patch.object(app, "read", return_value=state()))
        self.enterContext(patch.object(app, "game_pid", return_value=1))
        ui = app.App()
        ui.timer.stop()
        view = ScaledWindow(ui)
        view.setAttribute(Qt.WA_DontShowOnScreen)
        self.addCleanup(view.close)
        self.addCleanup(ui.hide)
        view.show()
        return ui, view

    def test_scaled_editors_follow_scroll_and_click_visible_row(self):
        import catch_rules

        ui, view = self.scaled_app()
        view.resize(852, 510)
        surface = view.viewport()

        def mapped(widget, point):
            return view.mapFromScene(QPointF(widget.mapTo(ui, point)))

        def scroll(grid, first, over):
            bar = grid.verticalScrollBar()
            bar.setValue(0)
            self.qt.processEvents()
            y = first.y()
            pos = mapped(over, over.rect().center())
            wheel = QWheelEvent(
                QPointF(pos), QPointF(surface.mapToGlobal(pos)), QPoint(), QPoint(0, -120),
                Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False,
            )
            self.qt.sendEvent(surface, wheel)
            self.qt.processEvents()
            self.assertGreater(bar.value(), 0)
            self.assertLess(first.y(), y)
            bar.setValue(0)
            start = mapped(bar, QPoint(bar.width() // 2, 6))
            end = start + QPoint(0, 45)
            QTest.mousePress(surface, Qt.LeftButton, pos=start)
            QTest.mouseMove(surface, end)
            QTest.mouseRelease(surface, Qt.LeftButton, pos=end)
            self.qt.processEvents()
            self.assertGreater(bar.value(), 0)
            self.assertLess(first.y(), y)

        ui.switch_page(1)
        editor = ui.editor
        plan = editor.plan()
        editor.main.populate(plan.steps * 3)
        editor.loop.populate(plan.loop * 15)
        self.qt.processEvents()
        timeline = editor.sequence_scroll
        scroll(timeline, timeline.widget(), editor.main.fields[editor.main.rows[0]][1])
        for grid in (editor.main, editor.loop):
            combo = grid.fields[grid.rows[0]][1]
            action = combo.currentData()
            timeline.verticalScrollBar().setValue(grid.y())
            self.qt.processEvents()
            pos = mapped(combo, combo.rect().center())
            self.qt.sendEvent(surface, QWheelEvent(
                QPointF(pos), QPointF(surface.mapToGlobal(pos)), QPoint(), QPoint(0, -120),
                Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False,
            ))
            self.qt.processEvents()
            self.assertGreater(timeline.verticalScrollBar().value(), grid.y())
            self.assertEqual(combo.currentData(), action)
            row = next(i for i in grid.rows if 0 <= grid.rowViewportPosition(i)
                       + grid.y() - timeline.verticalScrollBar().value() < 120)
            self.assertEqual(grid.cellWidget(row, 0).y(), grid.rowViewportPosition(row))
            delay = grid.fields[row][4]
            QTest.mouseClick(surface, Qt.LeftButton, pos=mapped(delay, delay.rect().center()))
            self.assertIs(ui.focusWidget(), delay)

        ui.switch_page(2)
        ui.tasks.new()
        ui.tasks.items = [[ui.world, ui.mode, ui.pet, None]] * 18
        ui.tasks.render()
        queue = ui.tasks.steps
        scroll(queue, queue.itemWidget(queue.item(0)), queue.viewport())

        ui.switch_page(3)
        ui.catch_page.items = [catch_rules.Rule() for _ in range(15)]
        ui.catch_page.render()
        grid = ui.catch_page.grid
        scroll(grid, grid.cellWidget(0, 0), grid.viewport())

    def test_scaled_point_click_and_outside_dismissal(self):
        ui, view = self.scaled_app()
        view.resize(852, 510)
        self.qt.processEvents()

        def click(widget, point):
            pos = view.mapFromScene(QPointF(widget.mapTo(ui, point)))
            QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=pos)

        click(ui.places.viewport(), ui.places.visualItemRect(ui.places.item(0, 1)).center())
        self.assertEqual(ui.waypoint.spot, ui.chart.spots[0])
        click(ui.search, ui.search.rect().center())
        self.assertIsNotNone(ui.waypoint.spot)
        click(ui.route_note, ui.route_note.rect().center())
        self.assertIsNone(ui.waypoint.spot)
        self.assertEqual(ui.places.currentRow(), -1)

    def test_catalogue_tiles_follow_wheel_and_scrollbar(self):
        ui, view = self.scaled_app()
        qt = self.qt
        surface = view.viewport()
        grid = ui.pets
        bar = grid.verticalScrollBar()

        def mapped(widget, point):
            return view.mapFromScene(QPointF(widget.mapTo(ui, point)))

        for size in ((1420, 850), (852, 510)):
            view.resize(*size)
            qt.processEvents()
            bar.setValue(0)
            pos = mapped(grid.viewport(), grid.viewport().rect().center())
            wheel = QWheelEvent(
                QPointF(pos), QPointF(surface.mapToGlobal(pos)), QPoint(), QPoint(0, -120),
                Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False,
            )
            qt.sendEvent(surface, wheel)
            qt.processEvents()
            self.assertGreater(bar.value(), 0)
            self.assertEqual(grid.cellWidget(0, 0).y(), -bar.value())

            bar.setValue(0)
            start = mapped(bar, QPoint(bar.width() // 2, 10))
            end = start + QPoint(0, 80)
            QTest.mousePress(surface, Qt.LeftButton, pos=start)
            QTest.mouseMove(surface, end)
            QTest.mouseRelease(surface, Qt.LeftButton, pos=end)
            qt.processEvents()
            row = grid.rowAt(0) + 1
            self.assertGreater(row, 1)
            pet = ui.ids[row * grid.columnCount()]
            tile = ui.tiles[pet][0]
            self.assertEqual(tile.y(), grid.rowViewportPosition(row))
            QTest.mouseClick(surface, Qt.LeftButton, pos=mapped(tile, tile.rect().center()))
            self.assertEqual(ui.pet, pet)

    def test_all_edges_with_nonclient_frame(self):
        for edge in range(1, 9):
            for w, h in [(1800, 1030), (370, 200)]:
                with self.subTest(edge=edge, width=w):
                    rect = RECT(-100, 50, w - 100, h + 50)
                    constrain(rect, edge, (16, 39), 0.55)
                    width = rect.right - rect.left - 16
                    height = rect.bottom - rect.top - 39
                    self.assertAlmostEqual(height, width * HEIGHT / WIDTH, delta=1)
                    self.assertGreaterEqual(width, round(WIDTH * 0.55))
                    if edge in (1, 4, 7):
                        self.assertEqual(rect.right, w - 100)
                    else:
                        self.assertEqual(rect.left, -100)
                    if edge in (3, 4, 5):
                        self.assertEqual(rect.bottom, h + 50)
                    else:
                        self.assertEqual(rect.top, 50)

    def test_scaled_content_and_input(self):
        qt = QApplication.instance() or QApplication([])
        button = QPushButton("蓝色星原·扫荡助手")
        button.setCheckable(True)
        view = ScaledWindow(button)
        view.setAttribute(Qt.WA_DontShowOnScreen)
        view.show()
        self.addCleanup(view.close)
        for w, h in [(852, 510), (1200, 800), (1704, 1020)]:
            view.resize(w, h)
            qt.processEvents()
            qt.processEvents()
            self.assertAlmostEqual(view.height(), view.width() * HEIGHT / WIDTH, delta=1)
            self.assertEqual(button.size().toTuple(), (WIDTH, HEIGHT))
            self.assertEqual(view.transform().m11(), view.transform().m22())
            self.assertAlmostEqual(view.transform().m11() * WIDTH, view.width(), delta=2)
            button.setChecked(False)
            pos = view.mapFromScene(QPointF(WIDTH - 40, HEIGHT / 2))
            QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=pos)
            self.assertTrue(button.isChecked())
