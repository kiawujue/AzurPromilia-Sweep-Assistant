from ctypes.wintypes import RECT
from unittest import TestCase

from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from scaled_window import HEIGHT, WIDTH, ScaledWindow, constrain


class ScaleTests(TestCase):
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
