"""Manual map pins have their own selection, lifetime and player distance."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from chart import Chart
from model import Frame, Spot, parse, transfer_nodes, waypoints
from waypoint import Waypoint


class WaypointTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "waypoint.status"
        self.pin = Waypoint(self.path)
        self.spot = Spot(100, 500001, "迅狼", "固定", 42, 3, 12, 4)
        self.hero = Frame(1, 100, 0, 0, 0, 1920, 1080, "play")

    def test_live_distance_and_unknown_height(self):
        self.pin.select(self.spot)
        self.assertEqual(self.pin.distance(), "等待定位")
        self.pin.observe(self.hero)
        self.assertEqual(self.pin.distance(), "13.0 m")
        self.pin.observe(replace(self.hero, mode="map", y=12))
        self.assertEqual(self.pin.distance(), "5.0 m")
        self.pin.select(replace(self.spot, y=None))
        self.pin.observe(self.hero)
        self.assertEqual(self.pin.distance(), "水平 5.0 m")
        self.pin.observe(replace(self.hero, world=101))
        self.assertEqual(self.pin.distance(), "跨地图")

    def test_publish_replace_renew_disconnect_and_invalid_position(self):
        self.pin.select(replace(self.spot, y=None, name="迅狼\n幼体"), 3)
        self.pin.sync(False)
        self.assertFalse(self.path.exists())
        with patch("waypoint.time.monotonic", side_effect=[1, 1.2, 2.2, 2.3]):
            self.pin.sync(True)
            first = self.path.read_text("utf8")
            self.assertEqual(first.partition(" ")[2], "100 3.000 - 4.000 迅狼 幼体 #3")
            self.pin.sync(True)
            self.assertEqual(first, self.path.read_text("utf8"))
            self.pin.sync(True)
            self.assertNotEqual(first, self.path.read_text("utf8"))
            self.pin.select(self.spot)
            self.pin.sync(True)
            self.assertIn("3.000 12.000 4.000 迅狼", self.path.read_text("utf8"))
        self.pin.sync(False)
        self.assertFalse(self.path.exists())
        self.pin.sync(True)
        self.pin.select(replace(self.spot, x=float("nan")))
        self.pin.sync(True)
        self.assertFalse(self.path.exists())
        self.assertIsNone(self.pin.spot)

    def test_chart_pick_drag_and_expand(self):
        qt = QApplication.instance() or QApplication([])
        chart = Chart(self.pin)
        self.addCleanup(chart.close)
        chart.setAttribute(Qt.WA_DontShowOnScreen)
        chart.resize(600, 580)
        chart.pet = self.spot.pet
        chart.spots = chart.route = [self.spot]
        chart.show()
        qt.processEvents()
        chart.grab()
        pos = chart.hover[0][0].toPoint()
        QTest.mousePress(chart, Qt.LeftButton, pos=pos)
        QTest.mouseRelease(chart, Qt.LeftButton, pos=pos * 2)
        self.assertIsNone(self.pin.spot)
        QTest.mouseClick(chart, Qt.LeftButton, pos=chart.numbers[0][0].toPoint())
        self.assertEqual(self.pin.name, "迅狼 #1")
        blank = QPoint(45, 75)
        QTest.mousePress(chart, Qt.LeftButton, pos=blank)
        QTest.mouseRelease(chart, Qt.LeftButton, pos=blank + QPoint(50, 50))
        self.assertIs(self.pin.spot, self.spot)
        self.pin.observe(self.hero)
        self.assertIn("13.0 m", chart.cancel_pin.toolTip())
        chart.cancel_pin.click()
        self.assertIsNone(self.pin.spot)

        def pick_expanded():
            view = chart.expanded
            try:
                view.grab()
                QTest.mouseClick(view, Qt.LeftButton, pos=view.hover[0][0].toPoint())
            finally:
                view.window().close()

        QTimer.singleShot(0, pick_expanded)
        chart.enlarge()
        self.assertEqual(self.pin.spot, self.spot)
        self.assertTrue(chart.cancel_pin.isVisible())

        def dismiss_expanded():
            view = chart.expanded
            try:
                view.grab()
                QTest.mouseClick(view, Qt.LeftButton, pos=blank)
            finally:
                view.window().close()

        chart.selected = self.spot
        QTimer.singleShot(0, dismiss_expanded)
        chart.enlarge()
        self.assertIsNone(self.pin.spot)
        self.assertIsNone(chart.selected)
        self.assertFalse(chart.cancel_pin.isVisible())

    def test_pin_errors_do_not_mask_route_errors(self):
        frame = parse("2\nP\t100\t0\t0\t0\t1920\t1080\tmap\nPINERR\tpoint\nPREVIEWERR\troute\nEND\t100")
        self.assertEqual((frame.pin_error, frame.preview_error), ("point", "route"))

    def test_building_and_landing_are_distinct_with_no_route(self):
        qt = QApplication.instance() or QApplication([])
        chart = Chart(self.pin)
        self.addCleanup(chart.close)
        chart.setAttribute(Qt.WA_DontShowOnScreen)
        chart.resize(600, 600)
        chart.show()
        qt.processEvents()
        key = 1000012
        building = waypoints()[100][key]
        pad = transfer_nodes(100)[key]
        chart.center_position(pad.x, pad.z, 16)
        chart.nodes = {key: pad}
        chart.grab()
        for pos, expected in ((chart.transfer_hits[0][0], building), (chart.landing_hits[0][0], pad)):
            QTest.mouseClick(chart, Qt.LeftButton, pos=pos.toPoint())
            spot = self.pin.spot
            self.assertEqual((spot.x, spot.y, spot.z), (expected.x, expected.y, expected.z))
