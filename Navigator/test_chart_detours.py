"""Local render tests for the optional post-planning detour geometry."""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtWidgets import QApplication

from chart import Chart, normalized
from following import XYZ
from model import Node, Spot
from region_bosses import REGION_BOSSES
from system_path import Edge, Knot


class DetourPreviewTests(TestCase):
    def setUp(self):
        self.qt = QApplication.instance() or QApplication([])
        c = self.chart = Chart()
        c.resize(640, 640)
        c.setAttribute(Qt.WA_DontShowOnScreen)
        c.avoid_boss = True
        c.pet = 500001
        c.spots = [
            Spot(100, c.pet, "迅狼", "固定", i, x, 120, 0) for i, x in enumerate((-50, 50, 300), 1)
        ]
        c.route = [c.spots[0], XYZ(-950, 0, -950), *c.spots[1:]]
        c.transfers = {1: Node(1, 0, -100, 120, 0, "A"), 3: Node(2, 0, 250, 120, 0, "B")}
        # Deliberately out of insertion order. The middle leg makes a 200 m detour.
        c.detours = {
            3: [XYZ(250, 120, 0), XYZ(300, 120, 0)],
            1: [XYZ(-100, 120, 0), XYZ(-50, 120, 0)],
            2: [XYZ(-50, 120, 0), XYZ(-50, 220, 100), XYZ(50, 220, 100), XYZ(50, 120, 0)],
        }
        c.show()
        self.qt.processEvents()

    def tearDown(self):
        self.chart.close()
        self.chart.deleteLater()
        self.qt.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_plan_view_fit_and_expanded_view(self):
        c = self.chart
        c.tracks = {1: SimpleNamespace(points=[XYZ(990, 120, 990)])}
        c.fit_path()
        box = c.bounds()
        self.assertGreater(c.zoom, 3)
        for pts in c.detours.values():
            for pt in pts:
                self.assertTrue(
                    c.rect().contains(
                        (box.topLeft() + normalized(100, pt.x, pt.z) * box.width()).toPoint()
                    )
                )
        with patch.object(c, "paint_leg", wraps=c.paint_leg) as paint:
            c.grab()
            self.assertEqual(
                [(call.args[2], call.args[3]) for call in paint.call_args_list],
                [(c.detours[i], i in c.transfers) for i in (1, 2, 3)],
            )
        c.expanded = Chart()
        c.redraw()
        self.assertTrue(c.expanded.avoid_boss)
        self.assertEqual(list(c.expanded.detour_legs()), list(c.detour_legs()))
        c.expanded.deleteLater()

    def test_height_uses_real_distance_without_counting_teleports(self):
        c = self.chart
        c.set_profile(True)
        parts = list(c.profile_parts())
        self.assertEqual(
            [[v for v, _ in part] for part in parts], [c.detours[i] for i in (1, 2, 3)]
        )
        self.assertTrue(parts[0][0][1].warp and parts[2][0][1].warp)
        self.assertIsNone(parts[1][0][1])
        c.grab()
        self.assertGreater(c.yrange[1], 220)
        ratios = [(k.line, (q.x() - c.plot.left()) / c.plot.width()) for q, k, _ in c.hit_items]
        self.assertEqual(ratios, [(1, 0.125), (2, 0.875), (3, 1.0)])

    def test_related_badge_stays_visible_without_danger_overlay_in_both_views(self):
        c = self.chart
        c.spots, c.route, c.transfers, c.detours = [], [], {}, {}
        c.expanded = Chart()
        c.expanded.resize(640, 640)
        try:
            for boss_id, pet in ((1001002, 500057), (1011001, 500576)):
                boss = REGION_BOSSES[boss_id]
                for view in (c, c.expanded):
                    view.set_world(boss.world)
                    view.center_on(boss)
                c.include_boss = True
                c.avoid_boss = False
                base = c.grab().toImage()
                box = c.bounds()
                point = box.topLeft() + normalized(boss.world, boss.x, boss.z) * box.width()
                sample = (point + QPointF(0, 5)).toPoint()
                c.avoid_boss = True
                c.pet = 500001
                self.assertNotEqual(c.grab().toImage().pixel(sample), base.pixel(sample))
                self.assertIn("绕行半径", c.boss_hint(point))
                self.assertIn("绕开其他 BOSS", c.boss_hint(point))
                c.pet = pet
                c.redraw()
                for view in (c, c.expanded):
                    self.assertEqual(view.world, boss.world)
                    self.assertEqual(view.pet, pet)
                    self.assertEqual(view.grab().toImage().pixel(sample), base.pixel(sample))
                    self.assertIn("同族", view.boss_hint(point))
                    self.assertNotIn("绕行半径", view.boss_hint(point))
                    self.assertEqual(
                        {b.id for _, _, b in view.boss_hits},
                        {b.id for b in REGION_BOSSES.values() if b.world == boss.world},
                    )
                c.include_boss = False
                c.redraw()
                for view in (c, c.expanded):
                    self.assertFalse(view.include_boss)
                    self.assertNotEqual(view.grab().toImage().pixel(sample), base.pixel(sample))
                    self.assertIn("绕行半径", view.boss_hint(point))
                    self.assertNotIn("可直接经过", view.boss_hint(point))
        finally:
            c.expanded.deleteLater()
            c.expanded = None

    def test_disable_hides_previous_detour_even_before_redraw(self):
        c = self.chart
        self.assertTrue(c.showing_detours)
        c.avoid_boss = False
        self.assertTrue(c.detours)
        self.assertFalse(c.showing_detours)
        with patch.object(c, "paint_leg") as paint:
            c.grab()
            paint.assert_not_called()
        c.set_profile(True)
        self.assertFalse(c.showing_detours)

    def test_edit_preserves_source_geometry(self):
        c = self.chart
        edge = Edge("n1-1", [Knot(-100, 120, 0, warp=True), Knot(-50, 120, 0, line=1)], True)
        edge.rebuild()
        c.shape = SimpleNamespace(edges=[edge], active=None, selection=set(), movable_stops=True)
        self.assertEqual(len(list(c.profile_parts())), 3)
        c.editing = True
        c.grab()
        self.assertTrue(c.segments)
        self.assertIs(next(c.profile_parts())[-1][1], edge.knots[-1])
        self.assertFalse(c.showing_detours)
        c.editing = False
        self.assertTrue(c.showing_detours)
        c.detours.clear()
        self.assertFalse(c.showing_detours)
