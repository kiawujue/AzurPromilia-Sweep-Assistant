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

    def test_display_numbers_follow_legs_not_global_map_numbers(self):
        from types import SimpleNamespace
        board = daily.Board(100, self.boxes, {})
        legs = list(reversed(board.route(False)))
        chart = SimpleNamespace()
        board.display(chart, legs)
        self.assertEqual([chart.daily_numbers[l.spot.line] for l in legs], [1,2,3])
        keys = {b.id:k for k,b in board.active.items()}
        self.assertEqual([s.line for s in chart.spots[:3]], [keys[l.spot.line] for l in legs])
        self.assertEqual([chart.chest_numbers[s.line] for s in chart.route], [1,2,3])
        self.assertFalse(chart.inactive.intersection(chart.chest_numbers))
        frozen = chart.daily_numbers.copy()
        board.display(chart, legs[1:], run_numbers=frozen)
        self.assertEqual(list(chart.daily_numbers.values()), [2,3])

    def test_unspawned_pins_hidden_and_claimed_not_numbered(self):
        from types import SimpleNamespace
        board = daily.Board(100, {2:self.boxes[2]}, {(100,1):self.boxes[1]})
        chart = SimpleNamespace()
        board.display(chart, board.route(False))
        self.assertEqual([s.line for s in chart.spots], [self.b, self.a])
        self.assertEqual(chart.ignored, {self.a})
        self.assertEqual(chart.chest_numbers, {self.b:1})
        overlay = SimpleNamespace(nodes={}, spots=[])
        board.display(overlay, (), overlay=True)
        self.assertEqual([s.line for s in overlay.spots], [-self.a])
        self.assertFalse(overlay.chest_numbers)
        self.assertFalse(overlay.landing_paths)

    def test_valley_15_uses_live_spawn_instead_of_estimate(self):
        pin = list(self.base.boxes.values())[14]
        box = replace(pin, id=10001135, x=-14.82, y=121.30, z=-624.61, kind="ChestSilver")
        board = daily.Board(100, {box.id:box}, {})
        leg, = board.route(True)
        self.assertEqual(board.live_numbers(), {box.id:1})
        self.assertNotIn(box.id, board.route_aliases)
        self.assertEqual(leg.spot, box.point)
        self.assertLess(leg.recording.points[-1].distance(box), .01)
        self.assertEqual(board.restart(box.id)[1].points, leg.recording.points)
        # A different floor or an explicitly surveyed live position must
        # never borrow the old estimate, even if the old approach is shorter.
        high = replace(box,y=box.y+8)
        self.assertFalse(daily.Board(100, {high.id:high}, {}).route_aliases)
        with patch.object(daily.terrain_routes, "has_endpoint", return_value=True):
            self.assertFalse(daily.Board(100, {box.id:box}, {}).route_aliases)

    def test_no_relay_or_fixed_roof_stops_on_direct_legs(self):
        pins = list(self.base.boxes)
        for i,j in ((1,9),(11,12),(12,11),(22,23),(23,24),(35,36),(36,37),(41,42)):
            a,b = pins[i-1],pins[j-1]
            with self.subTest(start=i,end=j):
                cost,pad,first,path = self.base.shortest(a)[b]
                self.assertIsNone(pad)
                self.assertEqual(first,b)
                self.assertEqual(len(path),2)
                self.assertEqual(path[0].distance(self.base.boxes[a]),0)
                self.assertEqual(path[-1].distance(self.base.boxes[b]),0)
                self.assertAlmostEqual(cost,daily.sweep.moving(*path))
                self.assertTrue(self.base.pending(path))

    def test_valley_35_and_42_match_measured_spawns(self):
        tr = daily.terrain_routes
        for number, xyz in ((35, (385.20, 154.15, -393.35)), (42, (426.86, 153.52, 20.03))):
            with self.subTest(number=number):
                pin = list(self.base.boxes.values())[number-1]
                self.assertNotIn(pin.id, self.base.estimated)
                self.assertEqual(pin.kind, "ChestSilver")
                self.assertEqual(tuple(round(v, 2) for v in (pin.x, pin.y, pin.z)), xyz)
                live = replace(pin, id=number)
                board = daily.Board(100, {live.id:live}, {})
                leg, = board.route(True)
                self.assertEqual(board.live_numbers(), {live.id:1})
                self.assertEqual(leg.spot, live.point)
                self.assertTrue(chests.in_key_range(live, leg.recording.points[-1]))
                self.assertLess(leg.recording.points[-1].distance(tr.landing(100, live)), .01)
                self.assertTrue(leg.recording.pending_terrain)

    def test_valley_45_does_not_reuse_a_platform_stop(self):
        pin = list(self.base.boxes.values())[44]
        self.assertIn(pin.id, self.base.estimated)
        self.assertAlmostEqual(pin.y, 240.73, places=2)
        stop = daily.terrain_routes.landing(100, pin)
        self.assertTrue(chests.in_key_range(pin, stop))
        self.assertEqual(stop.distance(pin),0)
        stop = daily.XYZ(pin.x,pin.y,pin.z)
        self.assertEqual(self.base.entries[1001001][pin.id][-1], stop)
        for path in self.base.network[pin.id].values():
            self.assertEqual(path[0], stop)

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
        self.assertEqual(vertices, 0)

    def test_stale_obstruction_does_not_suppress_live_or_extra_targets(self):
        extra = replace(self.boxes[2], id=1234567, x=self.boxes[2].x + 7)
        stops = {**self.boxes,extra.id:extra}
        with patch.object(daily.terrain_routes,"obstructed",return_value=True):
            board = daily.Board(100,stops,{})
            for avoid in (True,False):
                legs = board.route(avoid)
                self.assertCountEqual([leg.spot.line for leg in legs],stops)
                self.assertFalse(board.fallback)
                self.assertTrue(all(leg.recording.pending_terrain for leg in legs))

    def test_no_generated_geometry_keeps_the_box_pending(self):
        with patch.object(daily.terrain_routes,"known",return_value=False):
            board = daily.Board(100,self.boxes,{})
            legs = board.route(False)
            self.assertEqual(len(legs),3)
            for leg in legs:
                self.assertTrue(leg.recording.pending_terrain)
                self.assertEqual(len(leg.recording.points),2)

    def test_balcony_preview_and_retries_use_the_actual_endpoint(self):
        from chest_graph import ChestGraph
        box = list(self.base.boxes.values())[35]
        board = daily.Board(100,{box.id:box},{})
        legs = board.route(False)
        pin = ChestGraph(board,legs).catalogue[box.id]
        self.assertEqual(pin.distance(box),0)
        self.assertEqual(legs[0].recording.points[-1],pin)
        pad,flight = board.restart(box.id)
        self.assertEqual(flight.points,legs[0].recording.points)
        alternate,other = board.restart(box.id,excluded={pad})
        self.assertNotEqual(alternate,pad)
        self.assertEqual(other.points[-1],pin)
        for path in board.network[box.id].values():
            self.assertEqual(path[0],pin)

    def test_transfer_skips_first_chest_when_only_seventh_is_active(self):
        from types import SimpleNamespace
        for world in (100, 101):
            boxes = list(daily.Board(world, {}, {}).boxes.values())
            active = replace(boxes[6], id=7)
            board = daily.Board(world, {7:active}, {(world,b.id):b for b in boxes[:2]})
            # An unrelated edit must not affect the new direct route.
            board.shape.edges[1].insert(0,.5,200)
            legs = board.route(False)
            chart = SimpleNamespace()
            board.display(chart, legs)
            self.assertEqual(len(legs), 1)
            self.assertEqual(set(chart.transfers), {boxes[6].id})
            self.assertEqual(len(chart.overview),1)
            self.assertEqual(len(legs[0].recording.points),2)
            self.assertEqual(legs[0].recording.points[-1].distance(active),0)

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
            for start,end in paths:
                self.assertAlmostEqual(start.distance(end), min(
                    end.distance(base.nodes[n]) for n,links in base.entries.items() if links))
        self.assertEqual(sum(map(len,chart.landing_paths.values())),len(base.boxes))
        boxes = list(base.boxes.values())
        for avoid in (False,True):
            board = daily.Board(101, {7:replace(boxes[6], id=7)}, {})
            legs = board.route(avoid)
            board.display(chart, legs)
            self.assertEqual(legs[0].node, board.origins[boxes[6].id])
            self.assertEqual(len(chart.dim_paths), len(board.neighbors))
            self.assertEqual(set(chart.transfers), {boxes[6].id})
            self.assertEqual(len(chart.overview), 1)
        active = {i:replace(boxes[i-1],id=i) for i in (1,7,8,15,26,32,45)}
        legs = daily.Board(101,active,{}).route(True)
        self.assertCountEqual([l.spot.line for l in legs], active.keys())
        self.assertGreater(sum(l.node is not None for l in legs), 1)

    def test_shorter_restarts_win_even_for_small_savings(self):
        from itertools import pairwise
        # Whichever cluster is visited first, reloading saves < 181.5 m.
        # Ignore the locked pad directly on the third chest.
        nodes = {k:replace(n, unlocked=False) for k,n in self.base.nodes.items()}
        a,b,c = list(nodes)[:3]
        for k,x in [(a,0),(b,130),(c,110)]:
            nodes[k] = replace(nodes[k], x=x, y=200, z=2500, unlocked=k!=c)
        boxes = {i:replace(self.boxes[1],id=i,x=x,y=200,z=2500)
                 for i,x in enumerate([1,11,110], 1)}
        legs = daily.Board(100,boxes,{},nodes).route(False)
        self.assertCountEqual([l.node for l in legs],[a,None,b])
        self.assertEqual(next(l.node for l in legs if l.spot.line==3), b)
        self.assertAlmostEqual(sum(p.distance(q) for l in legs
                                   for p,q in pairwise(l.recording.points)),31)

    def test_legacy_zero_chest_radius_and_automatic_connections(self):
        path = daily.DATA / "routes" / "chest-radii.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text("[120, 0]", "utf8")
        self.assertFalse(hasattr(daily, "read_pad_radius"))
        self.assertEqual(len(daily.Board(101, {}, {}).entries[1010010]), 50)
        from chest_graph import ChestGraph
        for radius in (120, 0):
            (daily.DATA / "routes").mkdir(exist_ok=True)
            (daily.DATA / "routes" / "chest-radii.json").write_text(str(radius), "utf8")
            for world in (100, 101):
                board = daily.Board(world, {}, {})
                for avoid in (False, True):
                    board.route(avoid)
                    self.assertFalse(board.neighbors)
                    reachable = {k for k, b in board.boxes.items() if not avoid or not chests.in_boss_zone(b)}
                    self.assertEqual(set(board.shortest()), reachable)
                    self.assertEqual(set(board.shortest(next(iter(board.boxes)))), reachable)
                    self.assertEqual(ChestGraph(board, []).reachable(), set(board.boxes))
                    if radius == 0:
                        self.assertEqual(sum(map(len, board.candidates.values())),len(board.boxes))

    def test_reconnect_without_reinstating_deleted_edge(self):
        a, b = self.a,self.b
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
                live = {i:replace(list(base.boxes.values())[i-1],id=i,kind="ChestSilver") for i in ids}
                board = daily.Board(world,live,{})
                legs = board.route(True)
                expected_ids = [i for i in ids if not chests.in_boss_zone(live[i])]
                self.assertCountEqual([leg.spot.line for leg in legs], expected_ids)
                keys = list(board.active)
                # Independent Floyd-Warshall over the ground and the
                # different verified heights at each chest. Only a pickup
                # requires reaching its ground node.
                import numpy as np
                from collections import Counter, defaultdict
                levels = defaultdict(set)
                costs = []
                # A path can also switch to an independently generated
                # corridor at an identical 3D vertex, never mid-walk.
                def air_indices(path):
                    launch = daily.terrain_routes.walk_out(world, path)
                    landing = daily.terrain_routes.walk_in(world, path)
                    return range(1 if launch is None else launch + 1,
                                 len(path)-1 if landing is None else landing + 1)
                shared = Counter(p[i] for graph in (board.network, board.entries)
                                 for links in graph.values() for p in links.values() for i in air_indices(p))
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
                    cuts = [(i,points[i]) for i in air_indices(points) if shared[points[i]]>1]
                    stops = [(first,start), *cuts, (last-1,end)]
                    for (i,u),(j,v) in itertools.pairwise(stops):
                        seconds = sum(sweep.moving(x,y) for x,y in itertools.pairwise(points[i:j+1]))
                        costs.append((u, v, seconds, points not in board.pending_paths))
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
                moving = sum(sweep.moving(a,b) for leg in legs for a,b in itertools.pairwise(leg.recording.points))
                self.assertAlmostEqual(moving,expected)
                self.assertAlmostEqual(sum(l.seconds for l in legs),moving + sum(
                    sweep.RECORDING_TRANSFER_SECONDS for l in legs if l.node is not None))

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
        self.assertEqual(path[-1].distance(goal),0)
        self.assertLess(path[-1].distance(goal), 2.0)
        self.assertEqual(legs[0].spot, goal.point)
        self.assertEqual(legs[0].node, board.origins[boxes[49].id])
        self.assertGreater(min(p.flat(boxes[8]) for p in path), 12)
        for i in (9,10,49):
            self.assertGreater(min(p.distance(boxes[i-1]) for p in path), 3)
        self.assertTrue(legs[0].recording.pending_terrain)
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
        self.assertEqual(len(flight.points),2)
        self.assertFalse(flight.edited)
        self.assertNotIn(boxes[22].id, board.active)
        self.assertEqual(flight.points[-1].distance(live[26]),0)
        other, _ = board.restart(26,excluded={pad})
        self.assertNotEqual(other,pad)

    def test_stall_filters_shared_edges_and_offset_pads_before_pricing(self):
        from following import XYZ
        board = self.base
        key = self.a
        nodes = list(board.nodes)[:3]
        a, b, c = (board.nodes[n] for n in nodes)
        target = XYZ(0,10,30)
        gate = XYZ(0,10,20)
        board.network = {key:{}}
        board.entries = {
            a.id:{key:(XYZ(a.x,a.y,a.z),gate,target)},
            b.id:{key:(XYZ(b.x,b.y,b.z),XYZ(6000,10,10),target)},
            c.id:{key:(XYZ(0,10,10),target)},
        }
        blocked = {daily.terrain_routes.key(gate,target)}
        board.stalled_pads.add(b.id)
        board.stalled_edges.update(blocked)
        # Only the expensive pad is valid. Earlier stalls are soft exclusions.
        pad, flight = board.restart(key, blocked=blocked)
        self.assertEqual(pad, b.id)
        self.assertFalse(board.uses_blocked_edge(flight.points,blocked))
        with self.assertRaises(chests.RetrySegment):
            board.restart(key, excluded={b.id}, blocked=blocked)
        self.assertEqual(board.restart(key,excluded={b.id})[0], a.id)

    def test_locked_or_excluded_pads_do_not_reappear_in_direct_plans(self):
        first = self.base.shortest()[self.a][1]
        nodes = dict(self.base.nodes)
        nodes[first] = replace(nodes[first],unlocked=False)
        board = daily.Board(100,self.boxes,{},nodes=nodes)
        self.assertFalse(board.entries[first])
        second = board.restart(1)[0]
        self.assertNotEqual(first,second)
        self.assertNotIn(board.restart(1,excluded={second})[0],(first,second))

    def test_cleared_walk_approaches_are_absent_on_entries_exits_and_restarts(self):
        tr = daily.terrain_routes
        boxes = list(daily.Board(101, {}, {}).boxes.values())
        live = {n: replace(box, id=n) for n, box in enumerate(boxes, 1)}
        board = daily.Board(101, live, {}, avoid=True)
        keys = {number: key for key, number in board.numbers.items()}
        for number in (10, 26):
            key = keys[number]
            incoming = [links[key] for graph in (board.entries, board.network)
                        for links in graph.values() if key in links]
            outgoing = list(board.network[key].values())
            self.assertTrue(incoming and outgoing)
            self.assertTrue(all(tr.walk_in(101, path) is None for path in incoming))
            self.assertTrue(all(tr.walk_out(101, path) is None for path in outgoing))
            _, restart = board.restart(number)
            self.assertIsNone(tr.walk_in(101, restart.points))
            blocked = {tr.key(*path) for path in incoming}
            with self.assertRaises(chests.RetrySegment):
                board.restart(number, blocked=blocked)

    def test_inactive_walk_in_relay_keeps_the_shared_air_gate(self):
        board = daily.Board(100,{}, {})
        a,b,c = (list(board.boxes)[i-1] for i in (41,38,39))
        start,gate,foot,pin,end = (daily.XYZ(*v) for v in (
            (0,20,0),(12,20,0),(12,15,0),(15,15,0),(24,20,0)))
        p,q = (start,gate,foot,pin),(pin,foot,gate,end)
        board.walk_gates[p] = None,(gate,p[2:])
        board.walk_gates[q] = 1,None
        meta = {"walk_in":{daily.terrain_routes.key(gate,foot):[15,15,0]}}
        self.enterContext(patch.object(daily.terrain_routes,"catalog",return_value=meta))
        board.network = {a:{b:p}, b:{c:q}, c:{}}
        paths = board.shortest(a)
        self.assertEqual(paths[b][3],p)
        gate = daily.terrain_routes.walk_in(100,p)
        self.assertEqual(paths[c][3].count(p[gate]),1)
        self.assertNotIn(p[-1],paths[c][3])
        self.assertNotIn(p[gate+1],paths[c][3])
        self.assertEqual(paths[c][3][-1],q[-1])

    def test_city_transit_does_not_insert_31_into_29_to_32(self):
        tr = daily.terrain_routes
        pins = list(daily.Board(101, {}, {}).boxes.values())
        live = {n: replace(pins[n-1], id=n) for n in (29, 32)}
        board = daily.Board(101, live, {}, avoid=True)
        a, relay, target = (pins[n-1].id for n in (29, 31, 32))
        routes = board.shortest(a)
        stop = tr.landing(101, board.boxes[relay])
        self.assertTrue(chests.in_key_range(board.boxes[relay], stop))
        self.assertEqual(routes[relay][3][-1].distance(stop),0)
        transit = routes[target][3]
        self.assertTrue(all(p.distance(stop) > .01 for p in transit))
        self.assertIsNone(board.junctions)
        self.assertLess(transit[-1].distance(tr.landing(101, board.boxes[target])), .01)

    def test_live_entity_on_a_different_floor_overrides_the_city_estimate(self):
        pin = list(daily.Board(101, {}, {}).boxes.values())[12]
        live = replace(pin, id=117, y=pin.y-9, kind="ChestEnemies")
        board = daily.Board(101, {live.id:live}, {})
        self.assertEqual(board.active[pin.id], live)
        self.assertEqual(board.boxes[pin.id].y, live.y)
        self.assertNotIn(live.id, board.route_aliases)

    def test_legacy_radius_does_not_force_a_relay(self):
        boxes = list(daily.Board(101,{},{}).boxes.values())
        for radius,active in ((100,[44]), (100,[39,44]), (12,[44])):
            (daily.DATA / "routes").mkdir(exist_ok=True)
            (daily.DATA / "routes" / "chest-radii.json").write_text(str(radius), "utf8")
            live = {i:replace(boxes[i-1],id=i) for i in active}
            board = daily.Board(101,live,{})
            start,end = board.entries[1010005][boxes[43].id]
            self.assertEqual(start.distance(board.nodes[1010005]),0)
            self.assertEqual(end.distance(boxes[43]),0)
            self.assertCountEqual([leg.spot.line for leg in board.route(False)],active)

    def test_legacy_shortcuts_never_replace_current_network(self):
        live = {i:self.boxes[i] for i in (1,3)}
        baseline = daily.Board(100,self.boxes,{}).route(False)
        route = chests.legs_for(100, live, {}, False)
        self.assertEqual([step.spot.line for step in route], [1,3])
        self.assertFalse(any(self.boxes[2].distance(p) < .01 for p in route[1].recording.points))
        shape = self.base.build(self.a,self.c)
        shape.edges[0].insert(0,.5,222)
        daily.save(shape)
        daily.save(self.base.build(self.a,self.b))
        board = daily.Board(100, live, {})
        self.assertFalse(board.links)
        automatic = board.route(False)
        self.assertNotIn(daily.shortcut(self.a,self.c), board.used)
        self.assertEqual(automatic,route)
        self.assertNotIn(222,[p.y for p in automatic[1].recording.points])
        board = daily.Board(100,self.boxes,{})
        self.assertEqual(board.route(False),baseline)
        self.assertCountEqual([l.spot.line for l in baseline],[1,2,3])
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

    def test_shortest_reuses_two_air_junctions_without_landing(self):
        from following import XYZ
        from itertools import pairwise
        import sweep
        b = self.base
        a,p,q,r,s,t,u,v,z = (XYZ(x,22,0) for x in range(9))
        pad = (a,p,q,XYZ(2,22,40))
        mid = (XYZ(2,22,-40),q,r,s,t,u,XYZ(6,22,-60))
        tail = (XYZ(6,22,60),u,v,z)
        b.network = {1:{},2:{3:mid},3:{},4:{5:tail},5:{}}
        b.entries = {77:{1:pad}}
        b.checked_paths = {pad,mid,tail}
        cost,node,first,path = b.shortest()[5]
        self.assertEqual((node,first,path),(77,1,(a,p,q,r,s,t,u,v,z)))
        self.assertFalse(b.pending(path))
        self.assertAlmostEqual(cost,sweep.RECORDING_TRANSFER_SECONDS + 8/sweep.CRUISE_SPEED)
        self.assertLessEqual(set(pairwise(path)),set(pairwise(pad))|set(pairwise(mid))|set(pairwise(tail)))
        self.assertNotIn(5,b.shortest(blocked={daily.terrain_routes.key(s,t)}))
        self.assertIn(5,b.shortest(blocked={daily.terrain_routes.key(q,pad[-1])}))
        self.assertNotIn(5,b.shortest(excluded={77}))
        self.assertNotIn(1,b.shortest(4))
        b.checked_paths.remove(mid)
        b.checked_routes.clear()
        self.assertTrue(b.pending(b.shortest()[5][3]))

    def test_junctions_exclude_other_floors_ground_walks_and_manual_lines(self):
        from following import XYZ
        b = self.base
        p,gate,foot,q = XYZ(0,20,0), XYZ(3,20,0), XYZ(3,12,0), XYZ(7,12,0)
        path = (p,gate,foot,q)
        b.entries = {77:{1:path}}
        b.walk_gates[path] = None,(gate,path[1:])
        for shared,manual,accepted in ((foot,False,False), (replace(gate,y=22),False,False),
                                        (gate,True,False), (gate,False,True)):
            with self.subTest(point=shared,manual=manual):
                outgoing = (XYZ(12,20,3),shared,XYZ(22,20,3))
                b.network = {1:{},2:{3:outgoing},3:{}}
                b.manual_segments = {(p,gate)} if manual else set()
                self.assertEqual(3 in b.shortest(),accepted)

    def test_preview_and_worker_ignore_obsolete_rewire(self):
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
        self.assertNotIn(via.point(),preview[0].recording.points)
        self.assertEqual(preview,legs)
        self.assertEqual(preview,chests.legs_for(101,live,{},False))
        again = ChestGraph(saved,preview)
        self.assertFalse(again.modified())
        self.assertNotIn(via.point(),[v.point() for v in again.vertices])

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

    def test_legacy_shortcut_cannot_insert_unverified_waypoint(self):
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
        self.assertNotIn(v.point(),daily.Board(100,live,{}).route(False)[1].recording.points)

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
            (daily.DATA / "routes").mkdir(exist_ok=True)
            (daily.DATA / "routes" / "chest-radii.json").write_text(str(radius), "utf8")
            again = daily.Board(100,{1:box},{})
            leg = again.route(False)[0]
            self.assertEqual(leg.spot,box.point)
            self.assertNotEqual(leg.recording.points[-1],station.point())
            self.assertLess(leg.recording.points[-1].distance(again.route_contact(self.a,box)),.01)
