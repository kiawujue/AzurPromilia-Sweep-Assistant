from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import airpath
from following import XYZ
from sweep_network import Survey, anchors, decode, decorate


class PreviewTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(airpath, "REQUEST", root/"request"))
        self.enterContext(patch.object(airpath, "SWEEP", root/"movement"))
        self.frame = SimpleNamespace(world=100, mode="play", mounted=True, mount=6,
                                     x=0, z=0, airpath="READY")
        self.chart = SimpleNamespace(world=100, overview=None, route=[
            SimpleNamespace(x=x, y=0, z=0, line=i) for i,x in enumerate((12,77,90),1)
        ], transfers={1: XYZ(0,0,0), 3: XYZ(87,0,0)})
        self.plan = Survey()
        self.plan.step(self.chart, self.frame)
        self.plan.ready = 0
        self.out = ("NETWORK|0 3 0 6 8 3 12 3 0/0 0 0 12 0 0"
                    "|12 3 0 36 10 8 77 3 0/-|87 3 0 90 3 0/-")

    def test_all_air_near_world_and_transfer_breaks(self):
        self.assertEqual(self.plan.step(self.chart,self.frame),{"1":None,"2":None,"3":None})
        token,world,kind,limit,*pairs = airpath.REQUEST.read_text().split()
        self.assertEqual((world,kind,limit), ("100","NETWORK","35"))
        self.assertEqual([float(n) for n in pairs[::3]], [0,12,12,77,87,90])
        self.frame.airpath = token+" "+self.out
        routes = self.plan.step(self.chart,self.frame)
        self.assertEqual(routes["1"][0][1], XYZ(6,8,3))
        self.assertEqual([r[2] for r in routes.values()], [True,False,True])
        self.assertFalse(airpath.REQUEST.exists())
        self.plan.step(self.chart,self.frame)
        self.assertFalse(airpath.REQUEST.exists())

    def test_mixed_preview_hides_pending_chords_and_keeps_native_bends(self):
        import model
        import route_preview as view
        from sweep_network import live_points
        text = ("100\nG s0\nQ mixed\nL 2\nP 0 0 0\nP 12 0 0\nM s0:end K 12 0 0 目标"
                "\nG s1\nL 0\nP 12 0 0\nP 20 0 0\nG nearby\nZ C 12 0 0 6 10")
        waiting = decorate(text, {}, native_only=True)
        self.assertNotIn("\nP ", waiting)
        self.assertIn("Z C 12 0 0 6 10", waiting)
        results = {"s0": (*decode(self.out,3)[0],True)}
        marked = decorate(text,results,native_only=True)
        self.assertIn("Q mixed\nL 5\nP 0.000 3.000 0.000\nP 6.000 8.000 3.000",marked)
        self.assertIn("L 8", marked)
        self.assertNotIn("P 20 0 0",marked)
        with patch.object(view.Publisher,"publish_fixed",return_value=False), patch.object(view.Publisher,"publish") as send:
            view.Publisher.__new__(view.Publisher).update_schedule((text,{}),True,mixed=True)
            self.assertNotIn("\nP ",send.call_args.args[0])
            self.assertNotIn("G nearby",send.call_args.args[0])
        frame = model.parse("7\nP\t100\t0\t0\t0\t1920\t1080\tplay\nMIXEDPATH\t0 3 0 6 8 3 12 3 0\nEND\t100")
        self.assertEqual(live_points(frame.mixed_path), results["s0"][0])
        self.assertFalse(live_points("0 3 0 6 nan 3"))

    def test_display_native_corners_no_fake_walk_or_chest_replacement(self):
        legs = decode(self.out,3)
        text = ("100\nG 1\nL 0\nP 0 0 0\nP 12 0 0\nM 1:0 B 0 0 0 起点\nM 1:1 O 6 8 3 顶点"
                "\nM 1:end K 12 0 0 目标\nG box\nL 0\nP 5 9 3")
        marked = decorate(text,{"1":(*legs[0],True)})
        self.assertIn("L 5\nP 0.000 3.000 0.000\nP 6.000 8.000 3.000",marked)
        self.assertIn("L 8\n",marked)
        self.assertEqual([row for row in marked.splitlines() if row.startswith("M ")],
                         ["M 1:end K 12 0 0 目标"])
        self.assertTrue(marked.endswith("G box\nL 0\nP 5 9 3"))
        pending = decorate(text,{"1":None})
        self.assertNotIn("P 12 0 0",pending)
        self.assertNotIn("查询中",pending)
        missing = decorate(text,{"1":(*legs[2],True)})
        self.assertNotIn("步行未确认",missing)
        chest = decorate(text.replace("1:end K","1:end O"),{"1":(*legs[0],True)})
        self.assertNotIn("\nM ",chest)
        named = decorate(text.replace("1:end K","1:end H"),{"1":(*legs[0],True)})
        self.assertIn("M 1:end H 12 0 0 目标", named)
        self.assertIn("P 6.000 8.000 3.000",chest)
        self.assertNotIn("L 8",missing)

    def test_retry_missing_only_when_nearer(self):
        self.plan.step(self.chart,self.frame)
        token=self.plan.pending[0]
        self.frame.airpath=token+" "+self.out
        self.plan.step(self.chart,self.frame)
        self.frame.x=65
        self.plan.step(self.chart,self.frame)
        self.assertEqual(len(self.plan.pending[1]),1)
        self.assertIn("87.000",airpath.REQUEST.read_text())

    def test_cancel_cannot_delete_editor_or_movement_mailbox(self):
        self.plan.step(self.chart,self.frame)
        airpath.REQUEST.write_text("another request")
        airpath.SWEEP.write_text("worker")
        self.plan.cancel()
        self.plan.step(self.chart,self.frame)
        self.assertEqual(airpath.REQUEST.read_text(),"another request")
        self.assertEqual(airpath.SWEEP.read_text(),"worker")

    def test_mixed_survey_includes_chests_and_skips_map_scan(self):
        def link(kind):
            return SimpleNamespace(stop=SimpleNamespace(kind=kind,point=XYZ(4,0,0)),
                                   points=[XYZ(0,0,0),XYZ(4,0,0)])
        chart=SimpleNamespace(overview=[],links=[link("野生宝箱"),link("奇波扫荡"),link("一键扫图")])
        self.assertEqual(list(anchors(chart)),[(k,XYZ(0,0,0),XYZ(4,0,0)) for k in ("s0","s1")])

    def test_exemption_does_not_leak_to_next_leg_or_chest(self):
        import boss_avoid
        def link(enabled, kind, pet):
            point = SimpleNamespace(x=10, y=110, z=5, pet=pet)
            stop = SimpleNamespace(kind=kind, point=point, avoid=True, include_boss=enabled)
            return SimpleNamespace(stop=stop, points=[XYZ(0,100,0), point])
        self.chart.overview = []
        self.chart.links = [link(True,"奇波扫荡",500024), link(False,"奇波扫荡",500024),
                            link(False,"野生宝箱",0), link(True,"奇波扫荡",500149)]
        self.plan.step(self.chart,self.frame)
        zones = [key[2] for key, _ in self.plan.selected]
        self.assertEqual(zones[0], boss_avoid.zones_for(100,500024))
        self.assertLess(len(zones[0]), len(zones[1]))
        self.assertEqual(zones[1:], [boss_avoid.zones_for(100)] * 3)

    def test_mixed_chest_after_boss_allows_only_departure_from_that_arena(self):
        import boss_avoid
        from sweep_network import clear_path
        boss = XYZ(260.25, 269.63, 558.72)
        chest = XYZ(313.01, 270.36, 662.15)
        arena = boss_avoid.Zone(boss.x, boss.y, boss.z)
        other = boss_avoid.Zone(300, 270, 580)
        def link(kind, a, b, include=False):
            stop = SimpleNamespace(kind=kind, point=b, avoid=True, include_boss=include)
            return SimpleNamespace(stop=stop, points=[a, b], node=None)
        self.chart.overview = []
        self.chart.links = [
            link("BOSS 扫荡", XYZ(367, 227, 546), boss, True),
            link("野生宝箱", boss, chest),
        ]
        def zones(world, pet):
            return (other,) if pet == 7 else (arena, other)
        self.chart.links[0].stop.point = SimpleNamespace(x=boss.x, y=boss.y, z=boss.z, pet=7)
        with patch("boss_avoid.zones_for", side_effect=zones):
            self.plan.step(self.chart, self.frame)
            self.plan.ready = 0
            self.plan.step(self.chart, self.frame)
            token, batch, _ = self.plan.pending
            self.assertEqual([key[2] for key in batch], [(other,), (other,)])
            self.frame.airpath = token + " NETWORK|-/-|260.25 273 558.72 264 275 565 313.01 274 662.15/-"
            self.assertTrue(self.plan.step(self.chart, self.frame)["s1"][0])
            self.chart.links[1].node = boss
            self.assertIsNone(self.plan.step(self.chart, self.frame)["s1"])
            self.assertEqual(self.plan.selected[1][0][2], (arena, other))
        self.assertFalse(clear_path([boss, XYZ(261, 271, 560)], (other,), arena))
        self.assertFalse(clear_path([boss, XYZ(300, 270, 580), chest], (other,), arena))
        self.assertFalse(clear_path([boss, XYZ(260, 270, 530), chest], (other,), arena))

    def test_invalid_coordinates_rejected(self):
        with self.assertRaises(ValueError):
            decode("NETWORK|0 nan 3 1 2 3/-",1)

    def test_avoid_option_changes_cache_and_sends_boss_bends(self):
        import boss_avoid
        zone = boss_avoid.Zone(40,0,0,radius=8)
        self.chart.avoid_boss = True
        with patch("boss_avoid.zones_for",return_value=(zone,)):
            self.plan.step(self.chart,self.frame)
            self.plan.ready = 0
            self.plan.step(self.chart,self.frame)
        parts = airpath.REQUEST.read_text().split()
        self.assertEqual(parts[2:5],["NETWORKZ","35","1"])
        self.assertEqual(parts[15],"0")
        self.assertGreater(int(parts[22]),0)
        self.chart.avoid_boss = False
        self.plan.step(self.chart,self.frame)
        self.assertFalse(airpath.REQUEST.exists())

    def test_only_requery_crossing_leg_and_reject_unsafe_native_reply(self):
        import boss_avoid
        self.plan.step(self.chart, self.frame)
        self.frame.airpath = self.plan.pending[0] + " " + self.out
        original = self.plan.step(self.chart, self.frame)
        self.chart.avoid_boss = True
        # The straight chord misses this zone. A native bend enters it.
        zone = boss_avoid.Zone(36, 0, 8, radius=4)
        with patch("boss_avoid.zones_for", return_value=(zone,)):
            self.plan.step(self.chart, self.frame)
            self.plan.ready = 0
            actual = self.plan.step(self.chart, self.frame)
            token, batch, _ = self.plan.pending
            self.assertEqual(len(batch), 1)
            self.assertEqual(actual["1"], original["1"])
            self.assertEqual(actual["3"], original["3"])
            self.assertIsNone(actual["2"])
            self.frame.airpath = token + " NETWORK|" + self.out.split("|")[2]
            self.assertFalse(self.plan.step(self.chart, self.frame)["2"][0])

    def test_daily_chest_uses_live_ids_and_resets_at_each_transfer(self):
        points = self.chart.route
        legs = [SimpleNamespace(spot=p, node=n, recording=None) for p,n in zip(points,(1,None,3))]
        chart = SimpleNamespace(daily_legs=legs, nodes=self.chart.transfers, overview=[])
        self.assertEqual(list(anchors(chart)), list(anchors(self.chart)))
        legs[1].recording = SimpleNamespace(edited=True)
        self.assertEqual([k for k,_,_ in anchors(chart)], ["1","3"])
