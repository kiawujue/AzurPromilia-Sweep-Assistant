from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import daily_chests as daily
import chests


class DailyTests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(daily, "DATA", Path(self.enterContext(TemporaryDirectory()))))
        self.base = daily.Board(100, {}, {})
        self.a, self.b, self.c = list(self.base.boxes)[:3]
        self.boxes = {i: replace(box, id=i) for i,box in enumerate(list(self.base.boxes.values())[:3],1)}

    def test_transfer_stops_at_first_chest_even_when_only_seventh_is_active(self):
        from types import SimpleNamespace
        for world in (100, 101):
            boxes = list(daily.Board(world, {}, {}).boxes.values())
            active = replace(boxes[6], id=7)
            board = daily.Board(world, {7:active}, {(world,b.id):b for b in boxes[:2]})
            # An edited first corridor must still retain its bends and transfer.
            board.shape.edges[1].insert(0,.5,200)
            legs = board.route(False)
            chart = SimpleNamespace()
            board.display(chart, legs)
            self.assertEqual(len(legs), 1)
            self.assertEqual(set(chart.transfers), {boxes[0].id})
            dashed, solid = chart.overview
            self.assertTrue(dashed[1])
            self.assertFalse(solid[1])
            self.assertEqual(boxes[0].distance(dashed[0][-1]), 0)
            self.assertEqual(dashed[0] + solid[0][1:], legs[0].recording.points)

    def test_nearby_pad_and_inactive_global_coexist(self):
        from types import SimpleNamespace
        base = daily.Board(101, {}, {})
        chart = SimpleNamespace()
        base.display(chart, base.route(False))
        self.assertEqual(chart.nodes, base.nodes)
        self.assertIn(1010010, chart.nodes)
        self.assertEqual(len(chart.landing_paths),16)
        for node, paths in chart.landing_paths.items():
            self.assertTrue(all(p[0].distance(chart.nodes[node]) == 0 for p in paths))
            self.assertTrue(all(p[0].flat(p[-1]) <= 150 for p in paths))
        endpoints = [p[-1] for p in chart.landing_paths[1010010]]
        self.assertEqual([i for i,b in enumerate(base.boxes.values(),1)
                          if any(b.distance(p) < .01 for p in endpoints)], [6,7,30,31,32])
        boxes = list(base.boxes.values())
        for avoid in (False,True):
            board = daily.Board(101, {7:replace(boxes[6], id=7)}, {})
            legs = board.route(avoid)
            board.display(chart, legs)
            self.assertEqual(legs[0].node, 1010010)
            self.assertEqual(len(chart.dim_paths), len(board.neighbors))
            self.assertEqual(set(chart.transfers), {boxes[6].id})
            self.assertEqual(len(chart.overview), 1)
        active = {i:replace(boxes[i-1],id=i) for i in (1,7,8,15,26,32,45)}
        legs = daily.Board(101,active,{}).route(True)
        self.assertCountEqual([l.spot.line for l in legs], active.keys())
        self.assertGreater(sum(l.node is not None for l in legs), 1)

    def test_legacy_zero_chest_radius_and_automatic_connections(self):
        path = daily.DATA / "routes" / "chest-radii.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text("[120, 0]", "utf8")
        self.assertEqual(daily.read_pad_radius(), 120)
        self.assertEqual(len(daily.Board(101, {}, {}).entries[1010010]), 2)
        from chest_graph import ChestGraph
        for radius in (120, 0):
            daily.save_pad_radius(radius)
            for world in (100, 101):
                board = daily.Board(world, {}, {})
                for avoid in (False, True):
                    board.route(avoid)
                    self.assertEqual(len(board.neighbors), len(board.boxes) - 1)
                    self.assertEqual(set(board.shortest()), set(board.boxes))
                    self.assertEqual(set(board.shortest(next(iter(board.boxes)))), set(board.boxes))
                    self.assertEqual(ChestGraph(board, []).reachable(), set(board.boxes))
                    if radius == 0:
                        self.assertEqual(sum(map(len, board.entries.values())), 1)

    def test_reconnect_without_reinstating_deleted_edge(self):
        a, b = next(iter(self.base.neighbors))
        doc = daily.read(100)
        doc["network"] = {"removed": [[a, b]], "vertices": {}, "edges": []}
        board = daily.Board(100, {}, {}, data=doc)
        self.assertNotIn(b, board.network[a])
        self.assertEqual(set(board.shortest(a)), set(board.boxes))

    def test_fresh_route_matches_exhaustive_orders(self):
        import itertools
        import sweep
        for world in (100,101):
            base = daily.Board(world,{},{})
            for ids in [(1,3,6,7,30,31), (2,9,14,21,38,45)]:
                live = {i:replace(list(base.boxes.values())[i-1],id=i) for i in ids}
                board = daily.Board(world,live,{})
                legs = board.route(True)
                self.assertCountEqual([leg.spot.line for leg in legs], ids)
                keys = list(board.active)
                # Independent all-pairs distances via Floyd-Warshall.
                dist = {(a,b):0 if a==b else float("inf") for a in board.boxes for b in board.boxes}
                length = lambda p: sum(sweep.moving(x,y) for x,y in itertools.pairwise(p))
                for a,links in board.network.items():
                    for b,path in links.items():
                        dist[a,b] = length(path)
                for k in board.boxes:
                    for i in board.boxes:
                        for j in board.boxes:
                            dist[i,j] = min(dist[i,j],dist[i,k]+dist[k,j])
                warp = {k:min(sweep.RECORDING_TRANSFER_SECONDS+length(p)+dist[a,k]
                              for entries in board.entries.values() for a,p in entries.items()) for k in keys}
                expected = min(warp[o[0]]+sum(min(warp[b],dist[a,b]) for a,b in itertools.pairwise(o))
                               for o in itertools.permutations(keys))
                self.assertAlmostEqual(sum(l.seconds for l in legs),expected)

    def test_maps_without_game(self):
        for w,n in [(100,47),(101,50)]:
            board = daily.Board(w,{}, {})
            self.assertEqual(board.route(False), [])
            self.assertEqual(len(board.dim_paths()), len(board.neighbors))
            self.assertEqual(len(board.boxes), n)

    def test_shortcut_and_global(self):
        live = {i:self.boxes[i] for i in (1,3)}
        route = chests.legs_for(100, live, {}, False)
        self.assertEqual([step.spot.line for step in route], [1,3])
        self.assertFalse(any(self.boxes[2].distance(p) < .01 for p in route[1].recording.points))
        shape = self.base.build(self.a,self.c)
        shape.edges[0].insert(0,.5,222)
        daily.save(shape)
        daily.save(self.base.build(self.a,self.b))
        board = daily.Board(100, live, {})
        self.assertEqual(len(board.links), 2)
        route = board.route(False)
        self.assertEqual(board.used, {daily.shortcut(self.a,self.c)})
        self.assertIn(222,[p.y for p in route[1].recording.points])
        board = daily.Board(100,self.boxes,{})
        self.assertEqual([l.spot.line for l in board.route(False)], [1,2,3])
        self.assertNotIn(daily.shortcut(self.a,self.c), board.used)
        board = daily.Board(100,live,{(100,2):self.boxes[2]})
        self.assertEqual(board.claimed, {self.b})
        self.assertEqual([l.spot.line for l in board.route(True)],[1,3])

    def test_graph_matches_preview_and_worker_after_rewire(self):
        from chest_graph import ChestGraph
        base = daily.Board(101,{}, {})
        target = list(base.boxes.values())[5]
        live = {6:replace(target,id=6)}
        board = daily.Board(101, live,{})
        legs = board.route(False)
        shape = ChestGraph(board,legs)
        edge = next(e for e in shape.edges if e.key == ("p1010010",target.id))
        start,end = edge.knots
        shape.cut(edge,0)
        via = shape.place((start.x+end.x)/2+3,(start.z+end.z)/2)
        shape.connect(start)
        shape.connect(via)
        shape.connect(via)
        shape.connect(end)
        via.y = 265
        shape.save_network()
        saved = daily.Board(101,live,{})
        preview = saved.route(False)
        self.assertIn(via.point(),preview[0].recording.points)
        self.assertEqual(preview,chests.legs_for(101,live,{},False))
        again = ChestGraph(saved,preview)
        self.assertFalse(again.modified())
        self.assertEqual(again.vertices[0].point(),via.point())
        again.vertices[0].y += 3
        again.update({again.vertices[0]})
        again.save_network()
        self.assertIn(again.vertices[0].point(),chests.legs_for(101,live,{},False)[0].recording.points)

    def test_graph_disconnection_undo_and_reset(self):
        from chest_graph import ChestGraph
        board = daily.Board(100,self.boxes,{})
        shape = ChestGraph(board,board.route(False))
        for a,b,e,i in list(shape.lines()):
            if self.a in (a.line,b.line):
                shape.cut(e,i)
        with self.assertRaisesRegex(ValueError,"断点"):
            shape.save_network()
        shape.reset()
        self.assertFalse(shape.modified())
        shape.undo()
        self.assertTrue(shape.cuts)
        shape.reset()
        edge = next(e for e in shape.edges if len(e.knots)>1)
        v = shape.insert_on_line(edge,0,.5,155)
        shape.select([v])
        v.z += 2
        shape.update()
        shape.save_network()
        self.assertEqual(len(daily.read(100)["network"]["vertices"]),1)

    def test_graph_uses_actual_fallback_segments(self):
        from chest_graph import ChestGraph
        for world in (100,101):
            base = daily.Board(world,{},{})
            live = {i:replace(b,id=i) for i,b in enumerate(base.boxes.values(),1)}
            board = daily.Board(world,live,{})
            legs = board.route(True)
            shape = ChestGraph(board,legs)
            from itertools import pairwise
            actual = {frozenset(pair) for e in shape.edges for pair in pairwise(e.points)}
            self.assertFalse(shape.active_paths - actual)

    def test_shortcut_wire_and_save(self):
        from chest_graph import ShortcutGraph
        s = ShortcutGraph(self.base.build(self.a,self.c))
        e = s.edges[0]
        a,b = e.knots
        s.cut(e,0)
        v = s.place(a.x+2,a.z+3)
        for k in (a,v,v,b):
            s.connect(k)
        s.save_network()
        live = {i:self.boxes[i] for i in (1,3)}
        self.assertIn(v.point(),daily.Board(100,live,{}).route(False)[1].recording.points)

    def test_moved_approach_keeps_real_pickup(self):
        from chest_graph import ChestGraph
        box = self.boxes[1]
        board = daily.Board(100,{1:box},{})
        shape = ChestGraph(board,board.route(False))
        station = next(e.knots[-1] for e in shape.edges if e.knots[-1].line==self.a)
        station.x += 2
        station.y += 1
        shape.update({station})
        shape.save_network()
        for radius in (150,180):
            daily.save_pad_radius(radius)
            again = daily.Board(100,{1:box},{})
            leg = again.route(False)[0]
            self.assertEqual(leg.spot,box.point)
            self.assertEqual(leg.recording.points[-1],station.point())
