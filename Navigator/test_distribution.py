from dataclasses import replace
from math import hypot
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

import app
import model
import routes
from records import History
from test_demo import opened


class DistributionTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.areas = list(model.spawn_groups().values())
        cls.fire = next(s for s in cls.areas if s.object_id == 4500143)

    def setUp(self):
        self.f = replace(
            opened(), mode="play", groups={4500143: (5407, "110", "C")}, groups_ready=True
        )

    def test_map_match(self):
        points = model.wiki_points()
        self.assertEqual(len(points), 1514)
        hits = set()
        for s in self.areas:
            for p in s.sites:
                if not p.rate:
                    continue
                x, _, z = p.center
                d, k = min(
                    (hypot(x - a, z - b), k)
                    for k, (a, b, rate) in points.items()
                    if k[:2] == (p.world, p.pet) and rate == p.rate
                )
                self.assertLessEqual(d, 0.24)
                hits.add(k)
        self.assertEqual(hits, {k for k in points if model.allowed(k[0], k[1])})
        self.assertEqual(len(hits), 1511)
        self.assertEqual(sum(s.kind == "Wiki" and s.y is None for s in self.areas), 10)
        self.assertFalse(any(s.world == 101 and 500001 in s.forms for s in self.areas))

    def test_coordinate_binding(self):
        a = next(s for s in self.areas if s.object_id == 4500038)
        p, q = model.singles(a)
        self.assertAlmostEqual(p.x, -220.776, places=3)
        self.assertAlmostEqual(q.x, -219.174, places=3)
        self.assertNotEqual(p.y, q.y)
        self.assertEqual(model.target(q.line), q)
        self.assertNotEqual(routes.filename(q), routes.filename(p))
        self.assertEqual(routes.binding(a), [[a.world, a.pet, a.line, a.x, a.y, a.z]] * 2)
        self.assertEqual(
            len({p.line for s in self.areas for p in model.singles(s)}),
            sum(len(s.sites) for s in self.areas),
        )

    def test_history(self):
        with TemporaryDirectory() as d:
            path = Path(d) / "refresh.json"
            h = History(path)
            h.observe(self.f)
            h.observe(replace(self.f, groups={4500143: (5407, "???", "C")}))
            h.observe(replace(self.f, world=101, scene=101, groups={4500143: (5407, "000", "L")}))
            h.flush()
            h = History(path)
            self.assertIn("未刷满  2/3", h.previous(self.fire))
            self.assertIn("未刷新", h.previous(model.singles(self.fire)[2]))
            self.assertIn("已刷新", h.previous(model.singles(self.fire)[1]))
            self.assertIsNone(model.alive(self.fire, None))
            self.assertEqual(model.refresh_text(self.fire, None), "未知")
            self.assertIn("未刷新", h.previous(replace(self.fire, world=101)))

    def test_roaming(self):
        f = model.parse(
            "1\nP\t100\t0\t1\t2\t1920\t1080\tplay\n"
            "G\t200940\t3230\t1\tC\nBORN\t200940\t294.29\t205.31\t-44.92\n"
            "GROUPS\t100\t1\nEND\t100"
        )
        pts = [s for s in self.areas if s.pet == 500220 and s.world == 100]
        self.assertEqual(len(pts), 10)
        self.assertEqual(sum(model.alive(s, f) for s in pts), 1)
        active = next(s for s in pts if model.alive(s, f))
        self.assertEqual(model.located(active, f).y, 205.31)
        self.assertIsNone(model.alive(active, replace(f, born={})))

    def test_sort_and_center(self):
        from PySide6.QtCore import QPointF

        from chart import normalized

        q = QApplication.instance() or QApplication([])
        with (
            patch.object(app, "read", return_value=self.f),
            patch.object(app, "game_pid", return_value=1),
        ):
            u = app.App()
            try:
                u.by_family.click()
                u.search.setText("汐灵偶")
                path = u.path.copy()
                transfers = u.transfers.copy()
                self.assertGreaterEqual(len(path), 10)
                for reverse in (False, True):
                    if reverse:
                        u.places.horizontalHeader().sectionClicked.emit(0)
                    rows = [(not s.members, path.index(s.line) + 1) for s in u.chart.spots]
                    self.assertEqual(
                        rows,
                        sorted(rows, key=lambda pair: (pair[0], -pair[1] if reverse else pair[1])),
                    )
                for reverse in (False, True):
                    u.places.horizontalHeader().sectionClicked.emit(1)
                    counts = [int(u.places.item(i, 1).text()) for i in range(len(path))]
                    self.assertEqual(counts, sorted(counts, reverse=reverse))
                self.assertEqual(u.path, path)
                self.assertEqual(u.transfers, transfers)
                u.chart.resize(400, 450)
                for i, s in enumerate(u.chart.spots):
                    number = path.index(s.line) + 1
                    self.assertIn(f"第 {number} 站", u.places.item(i, 4).toolTip())
                    u.places.selectRow(i)
                    u.places.cellClicked.emit(i, 1)
                    box = u.chart.bounds()
                    pos = box.topLeft() + normalized(u.world, s.x, s.z) * box.width()
                    self.assertLess((pos - QPointF(200, 225)).manhattanLength(), 0.01)
                    self.assertEqual(u.chart.selected, s)
            finally:
                u.close()
                q.processEvents()

    def test_views(self):
        q = QApplication.instance() or QApplication([])
        with (
            patch.object(app, "read", return_value=self.f),
            patch.object(app, "game_pid", return_value=1),
        ):
            u = app.App()
            try:
                u.search.setText("火灵仔")
                u.by_name.click()
                self.assertEqual(u.places.item(0, 2).text(), "未刷满")
                self.assertEqual(u.places.item(0, 1).text(), "2")
                u.by_family.click()
                i = next(i for i, s in enumerate(u.chart.spots) if s.object_id == 4500143)
                self.assertEqual(u.places.item(i, 1).text(), "3")
                self.assertEqual(
                    u.places.item(i, 0).text(), f"群居{u.path.index(u.chart.spots[i].line) + 1}"
                )
                self.assertEqual(u.places.item(i, 2).text(), "未刷满")
                self.assertEqual(u.pet, 500007)
                self.assertIn("族", u.title.text())
                u.by_name.click()
                self.f.groups[4500143] = (5407, "000", "L")
                u.poll()
                self.assertEqual(u.places.item(0, 2).text(), "未刷新")
                self.f.groups.clear()
                u.poll()
                self.assertIn("上次", u.status_line.text())
                self.assertEqual(u.places.item(0, 2).text(), "未刷新")
                u.views.button(0).click()
                u.search.setText("汐灵偶")
                self.assertEqual(u.places.rowCount(), 4)
                u.search.setText("炎灼角羊")
                self.assertEqual(u.places.rowCount(), 8)
                u.search.setText("水灵偶")
                self.assertEqual(sum(s.object_id == 4500076 for s in u.chart.spots), 1)
                self.f.groups[4500076] = (5179, "101", "C")
                u.poll()
                self.assertEqual(
                    next(s.group_id for s in u.chart.spots if s.object_id == 4500076), 5179
                )
                u.search.setText("拉加野猪")
                u.places.selectRow(next(i for i, s in enumerate(u.chart.spots) if s.y is None))
                self.assertTrue(u.sweep_hint.text())
                self.assertNotIn(u.spot, u.chart.route)
            finally:
                u.close()
                q.processEvents()
