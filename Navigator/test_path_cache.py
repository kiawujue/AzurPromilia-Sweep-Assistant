"""Fixed station caching across workers, restarts and map changes."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import airpath
from boss_avoid import Zone
from following import XYZ
from model import Frame, Node, Spot
import path_cache as cache
from sweep_network import Survey, persistent_leg


class CacheTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(airpath, "SWEEP", self.root/"movement"))
        self.enterContext(patch.object(airpath, "REQUEST", self.root/"request"))
        self.f = Frame(1, 100, 0, 0, 0, 1280, 720, "play", mount=6)
        self.goal = Spot(100, 500714, "蓝角刺", "固定", 1, 20, 0, 0)
        self.node = Node(9, 0, 0, 0, 0, "起点")
        self.chart = SimpleNamespace(world=100, overview=None, route=[self.goal], transfers={1:self.node})

    def leg(self, world=100, start=XYZ(0,0,0), goal=None, walk=False, radius=6, zones=()):
        return cache.Leg(world, start, goal or self.goal, walk, radius, zones)

    def save(self, world=100):
        leg = self.leg(world)
        leg.sample = "0 0 0 10 4 0 20 3.2 0"
        leg.save()
        return leg

    def test_match_world_pose_destination_mode_and_avoidance(self):
        self.save()
        self.assertTrue(self.leg(start=XYZ(.5,0,0)).hit)
        self.assertFalse(self.leg(world=101).hit)
        self.assertFalse(self.leg(start=XYZ(0,3,0)).hit)
        self.assertFalse(self.leg(goal=replace(self.goal, y=5)).hit)
        self.assertFalse(self.leg(walk=True).hit)
        self.assertFalse(self.leg(radius=4).hit)
        self.assertFalse(self.leg(zones=(Zone(10,0,0),)).hit)
        for sample in ("0 nan 0 20 3 0", "0 0 0 100 0 0", "1 2", "1 2 3 "*490):
            leg = self.leg(world=101)
            leg.sample = sample
            leg.save()
            self.assertFalse(self.leg(world=101).hit)

    def test_clear_does_not_restore_in_flight_or_touch_settings(self):
        setting = self.root/"ignored-100.json"
        setting.write_text("keep")
        old = self.save()
        self.save(101)
        cache.clear([100])
        old.save()
        self.assertFalse(self.leg().hit)
        self.assertTrue(self.leg(101).hit)
        self.assertEqual(setting.read_text(), "keep")

    def test_only_fixed_sweep_and_non_daily_boss_legs(self):
        for kind in ("固定", "条件", "普通BOSS", "精英BOSS"):
            self.assertTrue(cache.fixed(replace(self.goal, kind=kind)))
        for kind in ("日常BOSS", "随机", "Wiki", "ChestSilver", "ChestEnemies", "EggPlain", "扫图"):
            p = replace(self.goal, kind=kind)
            self.assertFalse(persistent_leg(self.chart, None, self.node, p))
            self.assertFalse(persistent_leg(self.chart, None, p, self.goal))
        self.assertFalse(cache.fixed(replace(self.goal, roaming=True)))
        special = SimpleNamespace(kind="特殊奇波捕捉", point=self.goal)
        regular = SimpleNamespace(kind="奇波扫荡", point=self.goal)
        self.chart.links = [SimpleNamespace(stop=special, node=self.node), SimpleNamespace(stop=regular, node=None)]
        self.assertFalse(persistent_leg(self.chart, 0, self.node, self.goal))
        self.assertFalse(persistent_leg(self.chart, 1, self.goal, self.goal))
        self.chart.links[1].node = self.node
        self.assertTrue(persistent_leg(self.chart, 1, self.node, self.goal))

    def survey(self, reply):
        plan = Survey()
        plan.step(self.chart, self.f)
        plan.ready = 0
        plan.step(self.chart, self.f)
        self.f.airpath = plan.pending[0] + " NETWORK|" + reply
        plan.step(self.chart, self.f)
        return plan

    def test_complete_preview_reused_until_cleared(self):
        self.survey("0 3 0 20 3 0/0 0 0 20 0 0")
        other = Survey()
        self.assertTrue(other.step(self.chart, self.f)["1"][1])
        other.ready = 0
        other.step(self.chart, self.f)
        self.assertIsNone(other.pending)
        cache.clear([100])
        self.assertIsNone(other.step(self.chart, self.f)["1"])

    def test_shifted_departure_joins_only_matching_station_preview(self):
        self.survey("0 3 0 20 3 0/0 0 0 20 0 0")
        for walk in (False, True):
            def lookup(anchor=self.node, zones=()):
                return cache.Leg(100, XYZ(-5,0,0), self.goal, walk, 7, zones, anchor=anchor)
            leg = lookup()
            self.assertTrue(leg.hit and leg.preview and leg.join)
            self.assertEqual(cache.decode(leg.hit)[0].y, 0 if walk else 3)
            self.assertFalse(lookup(replace(self.node, x=2)).hit)
            self.assertFalse(lookup(zones=(Zone(10,0,0),)).hit)
            leg.discard()
            self.assertTrue(lookup().hit)

    def test_seven_metre_arrival_can_join_legacy_drive(self):
        self.save()
        leg = cache.Leg(100, XYZ(-6,0,0), self.goal, False, 7, (), anchor=self.node)
        self.assertTrue(leg.hit and leg.join and not leg.preview)
        self.assertFalse(cache.Leg(100, XYZ(-6,0,0), self.goal, False, 7, ()).hit)

    def test_partial_preview_only_requests_missing_path_after_restart(self):
        self.survey("0 3 0 20 3 0/-")
        other = Survey()
        self.assertTrue(other.step(self.chart, self.f)["1"][0])
        other.ready = 0
        other.step(self.chart, self.f)
        self.assertTrue(airpath.REQUEST.read_text().endswith(" | W"))

    def test_dynamic_preview_never_reaches_disk(self):
        self.chart.route = [replace(self.goal, kind="日常BOSS")]
        self.survey("0 3 0 20 3 0/0 0 0 20 0 0")
        self.assertFalse(list(self.root.glob("*.sqlite3")))
        self.assertIsNone(Survey().step(self.chart, self.f)["1"])

    def test_scheduled_mixed_previews_restore_all_fixed_pairings(self):
        from mixed_sweep import Stop
        from task_paths import Link
        from itertools import product
        for src, dest in product(("奇波扫荡", "BOSS 扫荡"), repeat=2):
            cache.clear([100])
            a = replace(self.goal, kind="精英BOSS" if src=="BOSS 扫荡" else "固定")
            b = replace(self.goal, x=40, line=2, kind="普通BOSS" if dest=="BOSS 扫荡" else "条件")
            self.chart.overview = []
            self.chart.links = [
                Link("first", Stop(src,a,1,None,False), [self.node,a], self.node, True),
                Link("second", Stop(dest,b,2,None,False), [a,b], None, True),
            ]
            self.survey("0 3 0 20 3 0/0 0 0 20 0 0|20 3 0 40 3 0/20 0 0 40 0 0")
            restored = Survey().step(self.chart, self.f)
            self.assertTrue(all(restored["s1"][:2]), (src, dest))

    def test_button_clears_selected_map_or_all_and_cancels_safely(self):
        from PySide6.QtWidgets import QApplication, QMessageBox
        from chart import Chart
        app = QApplication.instance() or QApplication([])
        chart = Chart()
        button = chart.cache_button()
        self.assertEqual(button.text(), "清空路径缓存")
        self.save()
        self.save(101)
        for text, remains in (("取消", (True, True)), ("当前地图", (False, True)), ("全部地图", (False, False))):
            def choose(box):
                next(b for b in box.buttons() if b.text() == text).click()
            with patch.object(QMessageBox, "exec", choose), patch.object(QMessageBox, "information"):
                button.click()
            self.assertEqual(tuple(bool(self.leg(w).hit) for w in (100,101)), remains)
        chart.close()
        app.processEvents()
