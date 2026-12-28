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

    def test_live_replacement_uses_one_pin_and_keeps_another_floor(self):
        old = self.boxes[1]
        live = replace(old, id=101)
        upper = replace(old, id=102, y=old.y+12)
        board = daily.Board(100, {101:live, 102:upper}, {(100,1):old})
        self.assertEqual(board.active[self.a], live)
        self.assertNotIn(self.a, board.claimed)
        self.assertEqual(board.extra, {102:upper})
        self.assertTrue(all(a != b for a,b in board.terrain_pairs.values()))

    def test_splice_shared_tunnel_without_connecting_unchecked_edges(self):
        from following import XYZ
        from itertools import pairwise
        a, b, c, d, e = (XYZ(i, 10, 1) for i in range(5))
        upper = XYZ(c.x,15,c.z)
        raw = (a,b,c,d,c,b,e,upper)
        simple = daily.terrain_routes.erase_loops(raw)
        self.assertEqual(simple,(a,b,e,upper))
        self.assertLessEqual(set(pairwise(simple)),set(pairwise(raw)))
        self.assertEqual(daily.terrain_routes.erase_loops((a,c,upper,e)), (a,c,upper,e))

    def test_daily_overlay_and_navigation_use_the_same_generated_vertices(self):
        from types import SimpleNamespace
        import route_preview as preview
        board = daily.Board(100, self.boxes, {})
        legs = board.route(True)
        chart = SimpleNamespace(world=100, daily_legs=legs, trace=None, editing=False,
                                daily_numbers=board.live_numbers(), nodes=board.nodes)
        for name in ("CONTROL", "GEOMETRY", "TARGET", "FLIGHT"):
            self.enterContext(patch.object(preview, name, daily.DATA / name))
        publisher = preview.Publisher()
        publisher.update(chart, True, chest=True)
        vertices = 0
        for leg in legs:
            line = leg.spot.line
            nav = preview.Navigation.for_chest(line, leg.recording)
            self.assertEqual(nav.vertices, leg.recording.points[1:-1])
            vertices += len(nav.vertices)
            for i, p in enumerate(nav.vertices, 1):
                self.assertIn(f"M {line}:{i} O {preview.xyz(p)} ", publisher.text)
            self.assertIn(f"M {nav.current} ", publisher.text)
        self.assertGreater(vertices, 0)

    def test_unreachable_pin_does_not_resurrect_a_rejected_global_chord(self):
        tr = daily.terrain_routes
        rejected = self.boxes[2]
        extra = replace(rejected, id=1234567, x=rejected.x + 7)
        stops = dict(self.boxes)
        stops[extra.id] = extra
        def obstructed(world, a, b):
            return any(p.flat(k) < .02 for k in (rejected, extra) for p in (a, b))
        with patch.object(tr, "obstructed", side_effect=obstructed):
            board = daily.Board(100, stops, {})
            self.assertTrue(board.system)
            for avoid in (True, False):
                legs = board.route(avoid)
                self.assertEqual({leg.spot.line for leg in legs}, {1, 3})
                self.assertIn(self.b, board.fallback)
                self.assertIn(extra.id, board.fallback)
                with self.assertRaises(chests.RetrySegment):
                    board.restart(2)
        self.assertIn(2, {leg.spot.line for leg in board.route(False)})

    def test_no_generated_geometry_keeps_the_box_pending(self):
        with patch.object(daily.terrain_routes, "known", return_value=False):
            board = daily.Board(100, self.boxes, {})
            self.assertEqual(board.route(True), [])
            self.assertTrue(board.terrain_pairs)
            self.assertEqual(board.fallback, set(board.active))

    def test_balcony_36_connects_both_neighbors_without_old_roof_drop(self):
        tr = daily.terrain_routes
        west, roof, east = list(self.base.boxes.values())[34:37]
        old = [[east.x, east.y+5.5, east.z], [roof.x, roof.y+13, roof.z]]
        bad = {tr.key(east, roof): old, tr.key(roof, east): old[::-1]}
        with patch.dict(tr.additions(100), bad):
            board = daily.Board(100, {}, {})
            stop = tr.mounted_stop(100, roof)
            self.assertLess(stop.flat(roof), 3)
            self.assertTrue(chests.in_key_range(roof, stop))
            for neighbor in (west, east):
                path = board.network[neighbor.id][roof.id]
                self.assertEqual(path, tr.corridor(100, neighbor, roof))
                self.assertEqual(path[::-1], board.network[roof.id][neighbor.id])
                self.assertEqual(path[1].flat(neighbor), 0)
                self.assertEqual(path[-1], stop)
                self.assertLess(abs(path[-2].y - stop.y), 1)
                self.assertFalse(any(p.flat(roof)<1 and p.y>roof.y+6 for p in path))
        with patch.object(tr, "obstructed", side_effect=lambda world, a, b: (
                tr.position(a) == tr.position(roof) or tr.position(b) == tr.position(roof))):
            blocked = daily.Board(100, {}, {})
            self.assertFalse(blocked.network[roof.id])

    def test_balcony_stop_is_shared_by_preview_and_both_flight_directions(self):
        from chest_graph import ChestGraph
        box = list(self.base.boxes.values())[35]
        board = daily.Board(100, {5: replace(box, id=5)}, {})
        legs = board.route(True)
        self.assertEqual(legs[0].recording.points[-1], daily.terrain_routes.mounted_stop(100, box))
        shape = ChestGraph(board, legs)
        self.assertEqual(shape.catalogue[box.id], daily.terrain_routes.mounted_stop(100, box))
        for path in board.network[box.id].values():
            self.assertEqual(path[0], daily.terrain_routes.mounted_stop(100, box))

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
        self.assertEqual(sorted(base.numbers[k] for k in base.entries[1010010]), [6,7,30,31,32])
        self.assertEqual([i for i,b in enumerate(base.boxes.values(),1)
                          if any(daily.terrain_routes.landing(101,b).distance(p) < .01
                                 for p in endpoints)], [6,7,30,31,32])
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
                # Independent Floyd-Warshall over the ground and the
                # different verified heights at each chest. Only a pickup
                # requires reaching its ground node.
                import numpy as np
                from collections import defaultdict
                levels = defaultdict(set)
                costs = []
                def side(k, pin, gate):
                    levels[k].add(pin.y)
                    y = gate.y if gate.flat(pin) <= .02 and .25 < gate.y-pin.y <= 28.02 else pin.y
                    levels[k].add(y)
                    return k, y
                def link(a, b, points):
                    start = side(a, points[0], points[1]) if a is not None else None
                    end = side(b, points[-1], points[-2])
                    first = int(start is not None and start[1] != points[0].y)
                    last = len(points) - int(end[1] != points[-1].y)
                    seconds = sum(sweep.moving(x,y) for x,y in itertools.pairwise(points[first:last]))
                    if a is None:
                        seconds += sweep.RECORDING_TRANSFER_SECONDS
                    costs.append((start, end, seconds, points not in board.pending_paths))
                for a, links in board.network.items():
                    for b, path in links.items():
                        link(a, b, path)
                for entries in board.entries.values():
                    for key, path in entries.items():
                        link(None, key, path)
                for key, heights in levels.items():
                    for h, j in itertools.permutations(heights, 2):
                        costs.append(((key, h), (key, j), abs(j-h)/sweep.CRUISE_SPEED, True))
                node = {v:i for i,v in enumerate(dict.fromkeys(x for row in costs for x in row[:2]))}
                # Compute two independent transitive closures. A known
                # clear leg takes precedence, then minimise flight distance.
                matrix = np.full((2,len(node),len(node)), np.inf)
                for view in matrix:
                    np.fill_diagonal(view, 0)
                for a,b,d,checked in costs:
                    i,j = node[a],node[b]
                    matrix[0,i,j] = min(matrix[0,i,j], d)
                    if checked:
                        matrix[1,i,j] = min(matrix[1,i,j], d)
                for k in range(len(node)):
                    matrix = np.minimum(matrix, matrix[:,:,k,None] + matrix[:,None,k,:])
                ground = {k:node[k,daily.terrain_routes.landing(world,board.boxes[k]).y] for k in keys}
                def best(i,b):
                    end = ground[b]
                    for table in matrix[::-1]:
                        distance = min(table[node[None],end], table[i,end])
                        if np.isfinite(distance):
                            return distance
                    return np.inf
                warp = {k:best(node[None],k) for k in keys}
                dist = {(a,b):best(ground[a],b) for a in keys for b in keys}
                expected = min(warp[o[0]]+sum(dist[a,b] for a,b in itertools.pairwise(o))
                               for o in itertools.permutations(keys))
                self.assertAlmostEqual(sum(l.seconds for l in legs),expected)

    def test_maps_without_game(self):
        for w,n in [(100,47),(101,50)]:
            board = daily.Board(w,{}, {})
            self.assertEqual(board.route(False), [])
            self.assertEqual(len(board.dim_paths()), len(board.neighbors))
            self.assertEqual(len(board.boxes), n)

    def test_transit_pays_only_the_height_difference_and_keeps_manual_landings(self):
        from following import XYZ
        import sweep
        left, pin, end = XYZ(0,0,0), XYZ(10,0,0), XYZ(20,0,0)
        low, high = XYZ(10,4,0), XYZ(10,5.5,0)
        up, down = XYZ(0,4,0), XYZ(20,5.5,0)
        board = self.base
        one, two = (left,up,low,pin), (pin,high,down,end)
        board.network = {1:{2:one},2:{3:two},3:{}}
        board.entries = {77:{2:one}}
        self.assertEqual(board.shortest(1)[2][3], one)
        cost, _, _, path = board.shortest(1)[3]
        self.assertEqual(path, (left,up,low,high,down,end))
        self.assertAlmostEqual(cost*sweep.CRUISE_SPEED, 31)
        self.assertEqual(board.shortest()[3][3], path)
        board.manual_segments.add((pin,high))
        self.assertEqual(board.shortest(1)[3][3], one+two[1:])

    def test_relay_column_displays_height_change_without_adding_a_flight_stop(self):
        from chest_graph import show_relay_heights
        from following import XYZ
        a, pin, b = XYZ(0, 12, 0), XYZ(10, 6, 0), XYZ(20, 11, 0)
        high, low = XYZ(10, 12, 0), XYZ(10, 11.5, 0)
        graph = {(1, 2): (a, high, pin), (2, 3): (pin, low, b)}
        active = {frozenset((high, low))}
        show_relay_heights(graph, active, {(1, 2)})
        self.assertEqual(graph[1, 2], (a, high, pin))
        show_relay_heights(graph, active, set())
        self.assertEqual(graph[1, 2], (a, high, low, pin))
        self.assertEqual(graph[2, 3], (pin, low, b))
        self.assertEqual(active, {frozenset((high, low))})

    def test_flying_from_city_pad_to_50_skips_claimed_9_10_and_absent_49(self):
        from chest_graph import ChestGraph
        from itertools import pairwise
        boxes = list(daily.Board(101, {}, {}).boxes.values())
        goal = replace(boxes[49], id=1234)
        claimed = {(101, i):replace(boxes[i-1], id=i) for i in (9,10)}
        board = daily.Board(101, {goal.id:goal}, claimed)
        legs = board.route(True)
        self.assertEqual(len(legs), 1)
        path = legs[0].recording.points
        self.assertEqual(path[-1], daily.terrain_routes.landing(101, goal))
        self.assertLess(path[-1].distance(goal), 2.0)
        self.assertEqual(legs[0].spot, goal.point)
        self.assertEqual(legs[0].node, 1010007)
        self.assertGreater(min(p.flat(boxes[8]) for p in path), 12)
        for i in (9,10,49):
            self.assertGreater(min(p.distance(boxes[i-1]) for p in path), 3)
        self.assertTrue(any(p.y >= 290 for p in path))
        shape = ChestGraph(board, legs)
        graph = {frozenset(pair) for e in shape.edges for pair in pairwise(e.points)}
        self.assertFalse(shape.active_paths - graph)

    def test_recovery_prices_the_whole_city_pad_approach_not_a_box_to_box_tail(self):
        boxes = list(daily.Board(101, {}, {}).boxes.values())
        live = {i:replace(boxes[i-1], id=i) for i in (24,26)}
        board = daily.Board(101, live, {})
        board.route(True)
        pad, flight = board.restart(26)
        self.assertTrue(flight.transfer)
        self.assertEqual(pad,1010003)
        self.assertLess(flight.points[0].distance(board.nodes[pad]),.01)
        self.assertLess(flight.points[1].distance(board.nodes[pad]),12)
        self.assertFalse(flight.edited)
        self.assertNotIn(boxes[22].id, board.entries[pad])
        self.assertEqual(flight.points[-1],daily.terrain_routes.landing(101,live[26]))
        other, _ = board.restart(26,excluded={pad})
        self.assertNotEqual(other,pad)

    def test_measured_cave_entrance_and_foot_exit_obey_pad_radius(self):
        tr = daily.terrain_routes
        boxes = list(daily.Board(100,{},{}).boxes.values())
        live = {39: replace(boxes[38],id=39)}
        daily.save_pad_radius(100)
        board = daily.Board(100,live,{})
        leg, = board.route(True)
        self.assertEqual(leg.node,1000004)
        self.assertFalse(leg.recording.pending_terrain)
        path = leg.recording.points
        self.assertIn(daily.XYZ(517,138,-106), path)
        self.assertIn(daily.XYZ(564,140,-106), path)
        self.assertTrue(all(p.flat(boxes[37]) > 10 for p in path))
        self.assertEqual(tr.walk_in(100,path),len(path)-4)
        self.assertTrue(tr.ground_jump(*path[-3:]))
        self.assertEqual(tr.walk_out(100,path[::-1]),2)
        daily.save_pad_radius(50)
        board = daily.Board(100,live,{})
        self.assertNotIn(boxes[38].id,board.entries[1000004])

    def test_inactive_walk_in_relay_keeps_the_shared_air_gate(self):
        board = daily.Board(100,{}, {})
        a,b,c = (list(board.boxes)[i-1] for i in (41,38,39))
        p = daily.terrain_routes.corridor(100,board.boxes[a],board.boxes[b])
        q = daily.terrain_routes.corridor(100,board.boxes[b],board.boxes[c])
        board.network = {a:{b:p}, b:{c:q}, c:{}}
        paths = board.shortest(a)
        self.assertEqual(paths[b][3],p)
        gate = daily.terrain_routes.walk_in(100,p)
        self.assertEqual(paths[c][3].count(p[gate]),1)
        self.assertNotIn(p[-1],paths[c][3])
        self.assertNotIn(p[gate+1],paths[c][3])
        self.assertEqual(paths[c][3][-1],q[-1])

    def test_checked_overflight_uses_the_selected_relay_radius_and_excludes_active_relays(self):
        boxes = list(daily.Board(101,{},{}).boxes.values())
        for radius,active,expected in ((100,[44],True), (100,[39,44],False), (12,[44],False)):
            daily.save_pad_radius(radius)
            live = {i:replace(boxes[i-1],id=i) for i in active}
            board = daily.Board(101,live,{})
            self.assertEqual(boxes[43].id in board.entries[1010005],expected)
            if expected:
                self.assertTrue(all(p.flat(boxes[38]) > 20
                                    for p in board.entries[1010005][boxes[43].id]))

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

    def test_generated_branches_share_exact_approach_but_not_crossings(self):
        from chest_graph import ChestGraph
        from following import XYZ
        board = self.base
        a,b,c,d = list(board.boxes)[:4]
        p, q = XYZ(1,15,3), XYZ(1,15,4)
        def pos(k):
            box = board.boxes[k]
            return XYZ(box.x,box.y,box.z)
        graph = {(a,b):(pos(a),p,q,pos(b)), (b,c):(pos(b),q,p,pos(c)),
                 (c,d):(pos(c),q,pos(d))}
        with patch("chest_graph.segments",return_value=graph.items()):
            shape = ChestGraph(board, [])
        left, right, crossing = shape.edges[:3]
        self.assertIs(left.knots[1], right.knots[-2])
        self.assertIs(left.knots[2], right.knots[1])
        self.assertIsNot(left.knots[2], crossing.knots[1])

    def test_graph_matches_preview_and_worker_after_rewire(self):
        from chest_graph import ChestGraph
        base = daily.Board(101,{}, {})
        target = list(base.boxes.values())[5]
        live = {6:replace(target,id=6)}
        board = daily.Board(101, live,{})
        legs = board.route(False)
        shape = ChestGraph(board,legs)
        edge = next(e for e in shape.edges if e.key == ("p1010010",target.id))
        start,end = edge.knots[0], edge.knots[-1]
        for i in range(len(edge.knots) - 1):
            shape.cut(edge,i)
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
        existing = len(edge.knots) - 2
        v = shape.insert_on_line(edge,0,.5,155)
        shape.select([v])
        v.z += 2
        shape.update()
        shape.save_network()
        vertices = daily.read(100)["network"]["vertices"]
        self.assertEqual(len(vertices), existing + 1)
        self.assertIn([v.x, v.y, v.z], vertices.values())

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
        a,b = e.knots[0], e.knots[-1]
        for i in range(len(e.knots)-1):
            s.cut(e,i)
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
