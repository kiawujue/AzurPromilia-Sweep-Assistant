from contextlib import ExitStack
from dataclasses import replace
from itertools import pairwise, permutations
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import catch_rules
import catching
import chests
import model
import task_paths
import tracker
from following import XYZ
from mixed_sweep import Passage, Stop, connections, distance, shortest_chain, timed_legs
from sweep_progress import SweepProgress
from test_catching import COMMON, FIRST, PAIR, SHINY, scan
from test_combat import state


class EarlyClearTests(TestCase):
    def setUp(self):
        self.progress = SweepProgress(100, {FIRST.obj}, Mock())
        self.key = FIRST.obj, FIRST.group, FIRST.slot
        self.frame = replace(
            state(),
            groups={FIRST.obj: (FIRST.group, "11", "C")},
            rarities={FIRST.obj: "02"},
            foes={},
            locked=0,
            in_battle=True,
        )

    def test_confirmed_throw_clears_only_one_member(self):
        rule = catch_rules.Rule(tuple((FIRST.pet, k) for k in range(6)), enabled=True)
        driver = Mock(spot=PAIR, sweep_progress=self.progress)
        runner = catching.Catcher(driver, catch_rules.active([rule]), Mock())
        runner.pending_throws[FIRST.entity] = catching.Throw(FIRST, COMMON, 0, spent=True)
        zero = replace(self.frame, groups={FIRST.obj: (FIRST.group, "01", "L")})
        self.assertTrue(runner.reconcile(zero, scan(SHINY), 2, {}))
        self.assertFalse(self.progress.cleared(PAIR, self.frame))
        self.assertFalse(runner.conflict(self.frame, scan(SHINY)))
        self.assertIn("第 2 只", runner.conflict(self.frame, scan()))
        self.assertFalse(self.progress.cleared(PAIR, zero))
        self.progress.captured(SHINY, zero)
        self.assertTrue(self.progress.cleared(PAIR, self.frame))
        self.assertFalse(self.progress.cleared(PAIR, replace(self.frame, foes={9: self.key})))

    def test_aggro_only_is_not_a_kill(self):
        self.progress.observe(replace(self.frame, attackers={23}, foes={23: self.key}))
        self.assertTrue(self.progress.encountered(PAIR.sites[0]))
        self.assertFalse(self.progress.encountered(PAIR.sites[1]))
        self.assertFalse(self.progress.cleared(PAIR.sites[0], self.frame))
        self.progress.observe(replace(self.frame, groups={FIRST.obj: (FIRST.group, "01", "L")}))
        self.assertTrue(self.progress.cleared(PAIR.sites[0], self.frame))
        fresh = replace(self.frame, seq=50, groups={FIRST.obj: (FIRST.group, "11", "L")})
        self.assertFalse(self.progress.cleared(PAIR.sites[0], fresh))

    def test_splash_damage_needs_zero_not_a_scan_gap(self):
        self.progress.observe(replace(self.frame, foes={23: self.key}, monsters={23: Mock()}))
        self.progress.observe(replace(self.frame, groups={}))
        self.assertFalse(self.progress.encountered(PAIR.sites[0]))
        self.progress.observe(replace(self.frame, groups={FIRST.obj: (FIRST.group, "01", "C")}))
        self.assertTrue(self.progress.encountered(PAIR.sites[0]))
        self.assertFalse(self.progress.encountered(replace(PAIR.sites[0], world=101)))


def stop(i, x, z, y=0):
    return Stop("奇波扫荡", replace(PAIR, line=i, x=x, y=y, z=z), i, None, False)


class WiringTests(TestCase):
    def setUp(self):
        self.pad = model.Node(1000004, 0, 0, 0, 0, "起点")
        self.a, self.b = stop(1, 100, 0), stop(2, 180, 0)
        self.links = [
            *task_paths.split_links(self.a, [self.pad, self.a.point], [], self.pad),
            *task_paths.split_links(self.b, [self.a.point, self.b.point], []),
        ]
        self.shape = task_paths.shape_for(100, self.links, {})
        self.e, self.f = self.shape.edges
        self.p, self.x = self.e.knots
        self.y = self.f.knots[-1]

    def wire(self, a, b):
        self.shape.connect(a)
        self.shape.connect(b)

    def save(self):
        return task_paths.save_links(self.links, self.shape, {})

    def test_delete_knots_after_cut_and_reconnect(self):
        shape = self.shape
        a = shape.insert_on_line(self.e, 0, .4, 1)
        b = shape.insert_on_line(self.e, 1, .5, 1)
        shape.cut(self.e, 2)
        shape.select([a, self.x])
        shape.delete()
        self.assertEqual(self.e.knots, [self.p, b, self.x])
        self.assertEqual(shape.cuts, {(self.e.key, 1)})
        self.wire(b, self.x)
        shape.select([b])
        shape.delete()
        self.assertEqual(self.e.knots, [self.p, self.x])
        self.assertEqual(shape.degree(self.x), 2)
        self.assertNotIn(b, [k for a,b2,_,_ in shape.lines() for k in (a,b2)])
        shape.routes()
        shape.undo()
        self.assertEqual(len(shape.edges[0].knots), 3)

    def test_disconnected_station_and_broken_component(self):
        self.shape.cut(self.e, 0)
        with self.assertRaisesRegex(ValueError, "断点"):
            self.save()
        self.assertIn(self.x, self.shape.gaps)
        self.shape.undo()
        self.shape.cut(self.f, 0)
        with self.assertRaisesRegex(ValueError, "断点"):
            self.save()
        self.assertIn(self.shape.edges[1].knots[-1], self.shape.gaps)

    def test_only_nonstation_branches_may_be_discarded(self):
        v, w = self.shape.place(10, 30), self.shape.place(20, 45)
        self.wire(v, w)
        self.wire(self.p, v)
        self.wire(self.shape.place(30, 25), self.shape.place(45, 25))
        self.shape.place(34, 26)
        self.assertEqual(self.save(), {})
        self.assertFalse(self.shape.vertices)
        self.assertFalse(self.shape.wires)
        self.wire(self.y, self.shape.place(100, 40))
        with self.assertRaisesRegex(ValueError, "断点"):
            self.save()

    def test_transfer_style_ends_at_first_knot_even_on_a_curve(self):
        from route_view import display_legs
        from system_path import Edge, Knot

        edge = Edge("test", [self.p, Knot(40, 0, 5), self.x, self.y], True)
        edge.rebuild()
        raw = edge.points
        self.assertEqual(list(display_legs(edge, True, raw)), [(raw[:2], True), (raw[1:], False)])
        edge.knots[0].right = (15, 9)
        edge.rebuild()
        first, rest = display_legs(edge, True)
        self.assertTrue(first[1])
        self.assertFalse(rest[1])
        self.assertGreater(len(first[0]), 2)
        self.assertEqual(first[0][-1], edge.knots[1].point())
        self.assertEqual(rest[0], raw[1:])
        self.assertEqual(list(display_legs(edge, False)), [(edge.points, False)])
        self.assertEqual(list(display_legs(self.e, True)), [(self.e.points, True)])

    def test_transfer_replacement_degree_and_undo(self):
        self.shape.cut(self.e, 0)
        v, w = self.shape.place(25, 8), self.shape.place(50, 10)
        self.wire(self.p, v)
        self.wire(v, w)
        self.wire(w, self.x)
        for k in (v, w, self.x):
            self.shape.connect(k)
            self.assertIs(self.shape.pending, k)
            self.shape.connect(k)
            self.assertEqual(self.shape.degree(k), 2)
        edits = self.save()
        self.assertEqual(len(edits), 1)
        again = task_paths.shape_for(100, self.links, edits)
        self.assertEqual([k.x for k in again.edges[0].knots], [0, 25, 50, 100])
        self.shape.undo()
        self.assertEqual(len(self.shape.wires), 3)
        self.assertEqual(self.save(), edits)

    def test_multiway_branch_retraces_curve_without_repeating_station(self):
        third = stop(3, 100, 90)
        links = self.links + list(task_paths.split_links(third, [self.pad, third.point], [], self.pad))
        self.shape = task_paths.shape_for(100, links, {})
        first, second, last = self.shape.edges
        self.shape.cut(last, 0)
        self.shape.cut(second, 0)
        x = first.knots[-1]
        v = self.shape.place(130, 25)
        self.wire(x, v)
        self.wire(v, second.knots[-1])
        self.wire(x, last.knots[-1])
        self.assertEqual(self.shape.degree(x), 3)
        edits = task_paths.save_links(links, self.shape, {})
        again = task_paths.shape_for(100, links, edits)
        self.assertEqual([k.x for k in again.edges[-1].knots], [180, 130, 100, 100])
        self.assertTrue(all(k.vertex for k in again.edges[-1].knots[1:-1]))
        self.assertEqual(len(again.routes()), 3)
        self.assertEqual(task_paths.save_links(links, again, edits), edits)

    def test_vertex_branch_and_skipped_predecessor(self):
        from route_overview import Leg

        self.shape.cut(self.f, 0)
        self.shape.cut(self.e, 0)
        v = self.shape.place(60, 20)
        self.wire(self.p, v)
        self.wire(v, self.x)
        self.wire(v, self.y)
        self.assertEqual(self.shape.degree(v), 3)
        again = task_paths.shape_for(100, self.links, self.save())
        self.assertEqual([k.x for k in again.edges[1].knots], [100, 60, 180])
        other = model.Node(1000005, 0, 0, 0, 10, "另一传送点")
        extra = stop(3, 50, 5)
        groups = [
            [Leg(self.a, self.pad, [self.pad, self.a.point])],
            [Leg(extra, other, [other, extra.point]), Leg(self.b, None, [extra.point, self.b.point])],
        ]
        links = list(task_paths.layout(groups, 10))
        self.assertEqual(links[-1].points, [other, self.b.point])
        self.assertEqual(links[0].points[-1], links[1].points[0])
        self.assertEqual([l.stop.ident for l in links], [3, 1, 2])

    def test_rewired_draft_numbering_and_profile_match_saved_order(self):
        from route_view import RouteView
        self.shape.cut(self.e, 0)
        disconnected = list(self.shape.profile_edges())
        self.assertEqual(len(disconnected), 1)
        self.assertEqual(disconnected[0].knots, [self.x, self.y])
        with self.assertRaises(ValueError):
            self.shape.apply_lines()
        bend = self.shape.place(30, 13)
        self.wire(self.p, bend)
        self.wire(bend, self.y)
        order = task_paths.visit_order(self.links, self.shape)
        self.assertEqual(order, [1, 0])
        history = len(self.shape.history)
        view = Mock(showing_detours=False, shape=self.shape)
        parts = list(RouteView.profile_parts(view))
        self.assertEqual([part[-1][1] for part in parts], [self.y, self.x])
        self.assertIs(parts[0][1][1], bend)
        self.assertIs(parts[1][0][0], self.y)
        self.assertEqual(len(self.shape.history), history)
        bend.y = 15
        saved = task_paths.shape_for(100, self.links, self.save())
        self.assertEqual(task_paths.visit_order(self.links, saved), order)
        self.assertEqual([edge.knots[-1].line for edge in saved.profile_edges()], [2, 1])
        self.assertEqual(saved.edges[1].knots[1].y, 15)

    def test_rewire_station_order_and_multiple_pad_branches(self):
        self.shape.cut(self.e, 0)
        self.wire(self.p, self.y)
        edits = self.save()
        task_paths.validate_edits(edits)
        again = task_paths.shape_for(100, self.links, edits)
        self.assertIs(again.edges[0].knots[0], again.edges[1].knots[-1])
        self.assertTrue(again.edges[1].transfer)
        approaches = task_paths.approaches(self.links, again, edits)
        worker = Mock(
            chains={}, bases={1: "100:k1", 2: "100:k2"}, config={"edits": edits, "approaches": approaches}
        )
        ordered, transfers = tracker.MixedSweep.order(
            worker, [self.a.point, self.b.point], [self.pad.id, None], {self.pad.id: self.pad}
        )
        self.assertEqual(ordered, [self.b.point, self.a.point])
        self.assertEqual(transfers, [self.pad.id, None])
        self.assertEqual(task_paths.save_links(self.links, again, edits), edits)
        again.cut(again.edges[0], 0)
        again.connect(again.edges[1].knots[0])
        again.connect(again.edges[0].knots[-1])
        self.assertEqual(len(again.routes()), 2)

    def test_new_boss_transfer_and_discard_unattached_branch(self):
        boss = next(node for node in model.transfer_nodes(100).values() if node.id in model.BOSSES)
        nodes = {boss.id: boss, self.pad.id: self.pad}
        self.shape = task_paths.shape_for(100, self.links, {}, nodes)
        e = self.shape.edges[0]
        self.shape.cut(e, 0)
        start = self.shape.extra_pads[0]
        self.wire(start, e.knots[-1])
        self.wire(start, self.shape.place(50, 50))
        self.wire(start, self.shape.place(40, 40))
        self.assertEqual(self.shape.degree(start), 3)
        edits = self.save()
        self.assertEqual(len(edits), 1)
        again = task_paths.shape_for(100, self.links, edits, nodes)
        self.assertEqual(again.source_id(again.edges[0]), boss.id)
        self.assertEqual(task_paths.approaches(self.links, again, edits)[self.links[0].key], [boss.id, []])

    def test_unmixed_rejects_cross_species_including_wire_and_edge_interior(self):
        s = self.shape
        s.route_owners = {1: 0, 2: 1}
        s.cut(self.f, 0)
        self.wire(self.x, self.y)
        self.assertFalse(s.wires)
        self.assertIn("不同种族", s.notice)
        s.clear_pick()
        v = s.place(30, 12)
        self.wire(self.y, v)
        s.connect(v)
        s.branch_at(self.e, 0, 0.5, 1)
        self.assertEqual(len(self.e.knots), 2)
        s.connect(self.x)
        self.assertEqual(len(s.wires), 1)
        s.wires.append((self.x, v))
        with self.assertRaisesRegex(ValueError, "不同种族"):
            s.routes()
        s.wires.pop()
        s.clear_pick()
        self.wire(self.p, v)
        self.assertEqual(len(s.routes()), 2)

    def test_insertion_has_no_return_spur(self):
        extra = stop(3, 140, 5)
        links = list(task_paths.split_links(self.b, [self.a.point, self.b.point], [(0,[extra])]))
        self.assertEqual([l.points for l in links], [[self.a.point, extra.point], [extra.point, self.b.point]])

    def test_branch_inside_line_and_single_mode_limits(self):
        self.shape.cut(self.f, 0)
        self.shape.connect(self.y)
        self.shape.branch_at(self.e, 0, 0.4, 2)
        junction = self.e.knots[1]
        self.assertEqual((junction.x, junction.y), (40, 2))
        self.assertEqual(self.shape.degree(junction), 3)
        edits = self.save()
        branch = task_paths.shape_for(100, self.links, edits)
        self.assertEqual(branch.edges[1].knots[1].x, 40)
        self.assertEqual(len(branch.routes()), 2)
        single = task_paths.shape_for(100, self.links, edits, single=True)
        with self.assertRaisesRegex(ValueError, "分支"):
            single.routes()
        single = task_paths.shape_for(100, self.links, {}, single=True)
        single.connect(single.edges[0].knots[-1])
        self.assertIsNone(single.pending)
        single.branch_at(single.edges[0], 0, 0.5, 1)
        self.assertEqual(len(single.edges[0].knots), 2)

    def test_single_route_merges_different_landings_and_skips_return(self):
        from route_overview import Leg

        other = replace(self.pad, id=1000015, x=150)
        extra = stop(3, 60, 8)
        groups = [
            [Leg(self.a, self.pad, [self.pad, self.a.point], automatic=True)],
            [
                Leg(extra, other, [other, extra.point], automatic=True),
                Leg(self.b, None, [extra.point, self.b.point], automatic=True),
            ],
        ]
        lines = list(task_paths.layout(groups, 10, single=True))
        self.assertEqual(sum(bool(l.node) for l in lines), 1)
        self.assertCountEqual([l.stop.ident for l in lines], [1, 2, 3])
        self.assertTrue(all(l.planned and len(l.points) == 2 for l in lines))
        self.assertEqual(len(task_paths.shape_for(100, lines, {}, single=True).routes()), 3)
        self.assertEqual(sum(bool(l.node) for l in task_paths.layout(groups, 2, single=True)), 2)
        groups[1][0].automatic = False
        lines = list(task_paths.layout(groups, 10, single=True))
        self.assertEqual(lines[1].points, [extra.point, self.a.point])
        self.assertEqual(lines[-1].points, [other, self.b.point])

    def test_shared_pad_does_not_mix_an_independent_departure(self):
        from route_overview import Leg

        untouched = stop(4,0,160)
        original = [self.pad, XYZ(-20,18,50), XYZ(-9,12,120), untouched.point]
        extra = stop(3,60,4)
        groups = [
            [Leg(self.a,self.pad,[self.pad,self.a.point],automatic=True),
             Leg(untouched,self.pad,original,automatic=True)],
            [Leg(extra,self.pad,[self.pad,extra.point],automatic=True)],
        ]
        links = list(task_paths.layout(groups,10,single=True))
        self.assertTrue(any(link.mixed for link in links))
        saved = next(link for link in links if link.stop is untouched)
        self.assertEqual(saved.points,original)
        self.assertEqual(saved.node,self.pad)
        self.assertFalse(saved.planned or saved.mixed)
        self.assertNotIn("4",task_paths.worker_chains(links,{1,4},{}))

    def test_same_predecessor_retains_curve_in_mixed_run(self):
        from route_overview import Leg

        extra = stop(3,60,4)
        curve = [self.a.point, XYZ(125,14,12), self.b.point]
        groups = [
            [Leg(self.a,self.pad,[self.pad,self.a.point],automatic=True),
             Leg(self.b,None,curve,automatic=True)],
            [Leg(extra,self.pad,[self.pad,extra.point],automatic=True)],
        ]
        links = list(task_paths.layout(groups,10,single=True))
        self.assertEqual([link.stop.ident for link in links],[3,1,2])
        self.assertEqual(links[-1].points,curve)
        self.assertFalse(links[-1].mixed)
        self.assertTrue(links[-1].planned)

    def test_mix_uses_family_and_pickup_category(self):
        from mixed_sweep import mixed_leg
        from eggs import Egg
        first = self.a.point
        other = replace(first, pet=-700)
        with patch.dict(model.FORMS, {first.pet: {"chain":[first.pet,-700]}, -700: {"chain":[first.pet,-700]}}):
            self.assertFalse(mixed_leg(first, other))
        chest = chests.Chest(first.world, 7, "ChestSilver", 0,0,0).point
        egg = Egg(first.world, 8, "EggPlain", 1,0,1).point
        self.assertFalse(mixed_leg(self.pad, first))
        self.assertFalse(mixed_leg(chest, replace(chest,kind="ChestEnemies")))
        self.assertFalse(mixed_leg(egg, replace(egg,kind="EggSpecial")))
        self.assertTrue(mixed_leg(chest, egg))
        self.assertTrue(mixed_leg(egg, first))
        self.assertFalse(mixed_leg(egg, replace(first,world=first.world+1)))

    def test_mixed_color_only_at_type_boundary_in_edit_and_game_preview(self):
        from route_overview import Leg, render
        from route_preview import schedule_geometry
        from route_view import RouteView
        from PySide6.QtCore import QPointF

        extra, separate = stop(3, 60, 4), stop(4, 0, -160)
        extra.point = replace(extra.point, pet=-9001)
        groups = [
            [Leg(self.a, self.pad, [self.pad, self.a.point], automatic=True),
             Leg(self.b, None, [self.a.point, XYZ(125, 14, 12), self.b.point], automatic=True),
             Leg(separate, self.pad, [self.pad, separate.point], automatic=True)],
            [Leg(extra, self.pad, [self.pad, extra.point], automatic=True)],
        ]
        chart = Mock(world=100, editing=False)
        render(chart, groups, 10, nodes={self.pad.id: self.pad}, single=True)
        shape = chart.shape
        self.assertEqual([mixed for _, _, mixed in chart.overview], [False, True, False, False])
        self.assertFalse(chart.links[2].mixed)
        preview, _ = schedule_geometry(chart)
        self.assertEqual([s for s in preview.splitlines() if s.startswith('L ')], ['L 1', 'L 2', 'L 0', 'L 1'])
        self.assertNotIn("待复查",preview)
        self.assertIn("\nP ",preview)
        with patch("route_preview.terrain_routes.verified",return_value=True):
            preview, _ = schedule_geometry(chart)
        self.assertEqual([s for s in preview.splitlines() if s.startswith("L ")], ["L 1", "L 2", "L 0", "L 1"])
        chart.editing = True
        chart.paint_leg = Mock()
        RouteView.paint_curves(chart, Mock(), lambda p: QPointF(p.x, p.z))
        self.assertEqual(chart.mixed_keys, {"s1"})
        self.assertEqual(sum(bool(c.kwargs.get("mixed")) for c in chart.paint_leg.call_args_list),
                         len(shape.edges[1].samples))
        self.assertFalse(chart.paint_leg.call_args_list[-1].kwargs.get("mixed"))
        edge = shape.edges[2]
        shape.cut(edge, 0)
        shape.connect(edge.knots[0])
        shape.connect(edge.knots[1])
        preview, _ = schedule_geometry(chart)
        self.assertIn("L 1", preview)
        self.assertIn("L 0", preview)
        self.assertNotIn(shape.edges[-1].knots[-1], shape.mixed_knots())
        render(chart, groups, None, nodes={self.pad.id: self.pad})
        self.assertFalse(chart.shape.mixed_knots())

    def test_replan_inserted_stops_at_50m(self):
        from route_overview import Leg

        extra = stop(3, 60, 8)
        anchor = XYZ(61, 7, 8)
        bend = XYZ(30, 2, 3)
        groups = [
            [Leg(self.a, self.pad, [self.pad, XYZ(50, 1, 1), self.a.point], automatic=True)],
            [
                Leg(extra, self.pad, [self.pad, bend, anchor], automatic=True),
                Leg(self.b, None, [anchor, self.b.point], automatic=True),
            ],
        ]
        single = list(task_paths.layout(groups, 50, single=True))
        self.assertEqual([l.stop.ident for l in single], [3, 1, 2])
        self.assertTrue(all(l.planned for l in single))
        self.assertEqual(sum(bool(l.node) for l in single), 1)
        self.assertEqual(single[0].points, [self.pad, extra.point])
        self.assertEqual(single[1].points[0], extra.point)
        branch = list(task_paths.layout(groups, 50))
        self.assertEqual(sum(bool(l.node) for l in branch), 1)
        self.assertTrue(all(l.planned for l in branch))

    def test_time_chooses_continuous_flight_or_transfer(self):
        near = replace(self.pad, id=1000015, x=180)
        legs = timed_legs((self.a.point, self.b.point), (self.pad, near), False, False)
        self.assertIsNone(legs[1].node)
        far = replace(near, x=800)
        legs = timed_legs((self.a.point, replace(self.b.point, x=800)), (self.pad, far), False, False)
        self.assertIsNotNone(legs[1].node)


class MixedTests(TestCase):
    def test_worker_visits_later_task_on_approach_to_first_priority_target(self):
        from route_overview import Leg

        pad = model.Node(1000004, 0, 0, 0, 0, "起点")
        water = stop(2, 100, 0)
        cat = stop(1, 40, 0)
        groups = [[Leg(s, pad, [pad, s.point], automatic=True)] for s in (water, cat)]
        links = list(task_paths.layout(groups, 10, single=True, nodes={pad.id: pad}))
        self.cfg["chains"] = task_paths.worker_chains(links, {2}, {})
        self.mix.bind(100, {2: [pad, water.point]})
        self.mix.available = Mock(return_value=[cat])
        driver = Mock(capture_only=False)
        driver.wait.return_value = self.frame
        mover = Mock(d=driver, departure=True)
        trace = []

        def insert(driver, frame, extra, avoid):
            trace.append(extra.ident)
            return frame

        self.mix.insert = insert
        with patch.object(tracker, "Travel") as travel:
            travel.return_value.flown_past = False
            for _ in range(2):
                self.mix.prepare_leg(mover, self.frame, 2, water)
                trace.append(water.ident)
        # A recovery can repeat the primary leg without repeating its insertion.
        self.assertEqual(trace, [1, 2, 2])
        travel.return_value.run.assert_called_once()

    def test_shared_landing_uses_linear_runs_and_matching_worker_plan(self):
        from route_overview import Leg

        node = model.transfer_nodes(101)[1010005]
        # Landmark numbers from the original map, before the new visit order.
        labels = {
            655: 1,
            697: 2,
            604: 3,
            601: 4,
            607: 5,
            740: 6,
            775: 7,
            753: 8,
            675: 10,
            684: 11,
            757: 12,
            577: 13,
            659: 26,
            839: 27,
            733: 28,
        }
        points = {
            labels[round(s.x)]: s
            for s in model.spawn_groups().values()
            if s.world == 101
            and s.chain[-1] in (500181, 500098, 500118)
            and s.z < 300
            and round(s.x) in labels
        }
        groups = []
        for ids in ([5, 2, 8], [10, 11, 12, 3, 4, 13], [1, 26, 27, 6, 7, 28]):
            group = []
            prev = node
            for ident in ids:
                p = points[ident]
                group.append(
                    Leg(
                        Stop("奇波扫荡", p, ident, None, False),
                        node if prev is node else None,
                        [prev, p],
                        automatic=True,
                    )
                )
                prev = p
            groups.append(group)
        links = list(task_paths.layout(groups, 30))
        runs = []
        for link in links:
            if link.node:
                runs.append([])
                self.assertEqual(link.points[0], node)
            else:
                self.assertEqual(link.points[0], points[runs[-1][-1]])
            runs[-1].append(link.stop.ident)
        import sweep
        from mixed_sweep import leg_seconds, seconds

        reference = [[1, 26, 2, 3, 5, 4, 13], [12, 27], [10, 11, 6, 8, 7, 28]]

        def elapsed(paths):
            pad = XYZ(node.x, node.y, node.z)
            return sum(
                sweep.RECORDING_TRANSFER_SECONDS
                + seconds(pad, points[run[0]])
                + sum(leg_seconds(pad, points[a], points[b]) for a, b in pairwise(run))
                for run in paths
            )

        self.assertCountEqual([i for run in runs for i in run], list(points))
        self.assertLessEqual(elapsed(runs), elapsed(reference) + 1e-6)
        shape = task_paths.shape_for(101, links, {})
        self.assertEqual(len(shape.routes()), 15)
        self.assertTrue(all(shape.degree(e.knots[-1]) <= 2 for e in shape.edges))
        plan = task_paths.worker_chains(links, {2, 5, 8}, {})
        replay = []
        for spec in plan.values():
            if spec["node"]:
                replay.append([])
            replay[-1].extend(i for i, _ in spec["before"] + spec["after"])
            for pad, extras in spec["departures"]:
                self.assertEqual(pad, node.id)
                replay.append([i for i, _ in extras])
        self.assertEqual(replay, runs)
        # A distant fourth task shares this pad but has no eligible insertion.
        far = replace(points[1], x=node.x + 1000)
        extra = Leg(Stop("奇波扫荡", far, 99, None, False), node, [node, far], automatic=True)
        extended = list(task_paths.layout([*groups, [extra]], 30))
        self.assertEqual(extended[:-1], links)
        self.assertFalse(extended[-1].planned)
        self.assertEqual(extended[-1].points, [node, far])
        # Check that the worker visits each stop in preview order.
        self.cfg["chains"] = plan
        self.mix.bind(101, {i: [node, points[i]] for i in (5, 2, 8)})
        self.mix.available = Mock(return_value=[l.stop for l in links if l.stop.ident not in (2, 5, 8)])
        f = replace(self.frame, world=101)
        driver = Mock(capture_only=False)
        driver.wait.return_value = driver.transfer.return_value = f
        trace = []

        def insert(driver, frame, extra, *args, **kwargs):
            trace.append(extra.ident)
            return frame

        self.mix.insert = insert
        primary = {l.stop.ident: l.stop for l in links}
        with patch.object(tracker, "Travel", return_value=Mock(d=driver, zones=())) as travel:
            for ident in map(int, plan):
                _, flight = self.mix.prepare_leg(travel.return_value, f, ident, primary[ident])
                self.assertIsNone(flight)
                trace.append(ident)
                self.mix.finish_chain(driver, replace(points[ident], line=ident), False)
        self.assertEqual(trace, [i for run in runs for i in run])
        self.assertEqual(driver.transfer.call_count, sum(len(spec["departures"]) for spec in plan.values()))

    def test_distance_bends_optimal_edge_and_teleport(self):
        paths = {
            1: [XYZ(0, 0, 0), XYZ(80, 0, 0), XYZ(80, 0, 100)],
            2: [XYZ(0, 0, 20), XYZ(60, 0, 20)],
        }
        near = stop(1, 40, 17)
        self.assertFalse(connections(paths, [near], 2))
        self.assertEqual(connections(paths, [near, near], 25), {2: [(0, [near])]})
        self.assertEqual(connections(paths, [stop(3, 78, 40)], 3)[1][0][0], 1)
        p = Passage(10)
        f = replace(state(), x=0, y=0, z=17)
        self.assertIsNone(p.nearest(f, [near], set()))
        self.assertIsNone(p.nearest(replace(f, x=80), [near], set()))

    def test_air_radius_allows_descent_after_boss_but_walk_still_checks_height(self):
        from mixed_sweep import boss_pickups
        paths = {1: [XYZ(365.349, 237.114, -151.777), XYZ(300.86, 311.97, -21.82)]}
        first = replace(stop(44, 404.09, -128.02, 225.01), kind="奇波蛋扫荡")
        egg = replace(stop(46, 313.91, 110.86, 227.65), kind="奇波蛋扫荡")
        self.assertFalse(connections(paths, [egg], 100))
        batches = connections(paths, [egg, first], 150)[1]
        self.assertEqual(boss_pickups(paths[1], batches, 150), ([(0, [first])], [egg]))
        walk = {1: [XYZ(0, 0, 0), XYZ(15, 0, 0)]}
        high = stop(3, 8, 0, 80)
        self.assertFalse(connections(walk, [high], 150))
        self.assertTrue(connections(walk, [high], 150, air_only={1}))
        f = replace(self.frame, world=high.point.world, x=0, y=0, z=0, mount=0)
        self.assertIsNone(Passage(150).nearest(f, [high], set()))
        self.assertEqual(Passage(150).nearest(replace(f, mount=6), [high], set()), high)

    def test_boss_extension_rechecks_live_targets_and_runs_once(self):
        goal = stop(45, 300.86, -21.82, 311.97).point
        egg = replace(stop(46, 313.91, 110.86, 227.65), kind="奇波蛋扫荡")
        self.cfg["radius"] = 150
        self.mix.bind(goal.world, {45: [XYZ(365, 237, -152), goal]})
        self.mix.boss_line = 45
        f = replace(self.frame, world=goal.world, in_battle=False)
        with (patch.object(self.mix, "available", return_value=[egg]) as live,
              patch.object(self.mix, "insert", return_value=f) as insert):
            self.mix.plan(f)
            self.assertFalse(self.mix.assignments[45])
            self.assertEqual(self.mix.after_boss, [egg])
            live.return_value = []
            self.mix.continue_after_boss(None, f, goal)
            insert.assert_not_called()
            live.return_value = [egg]
            self.mix.continue_after_boss(None, f, goal)
            self.mix.continue_after_boss(None, f, goal)
            insert.assert_called_once_with(None, f, egg, True)

    def test_map_rows_and_worker_preserve_connected_runs(self):
        import sweep
        from mixed_sweep import map_order
        legs = [sweep.Leg(stop(i, x, z).point, 1, node) for i, x, z, node in
                [(1, -200, -310, 3), (2, 100, 320, 2), (3, -100, 300, 1), (4, 5, 0, None)]]
        self.assertEqual([l.spot.line for l in map_order(legs)], [3, 4, 2, 1])
        nodes = {i: XYZ(i, 0, i) for i in (1, 2, 3)}
        runs = [[1, ["e6", "c3", "c4"]], [2, ["e7"]], [2, ["c2"]], [3, ["c1", "b8", "e9"]]]
        self.cfg["pickup_runs"] = {"100": runs}
        ordered = self.mix.order_pickups(100, legs, nodes, "c")
        self.assertEqual([(l.spot.line, l.node) for l in ordered], [(3, 1), (4, None), (2, 2), (1, 3)])
        self.assertEqual(self.mix.pickup_before[3], ["e6"])
        self.assertEqual(self.mix.pickup_side, {2: [(2, ["e7"])], None: [(None, ["b8", "e9"])]})
        self.mix.order_pickups(100, legs[:-1], nodes, "c")
        self.assertFalse(self.mix.pickup_before or self.mix.pickup_side)

    def test_side_run_44_boss_46_uses_one_landing_and_skips_changed_stops(self):
        import eggs
        objects = [eggs.Egg(101, 44, "EggElement", 404.09, 225.01, -128.02),
                   eggs.Egg(101, 46, "EggPlain", 313.91, 227.65, 110.86)]
        first, last = [Stop("奇波蛋扫荡", o.point, o.id, o, True) for o in objects]
        boss = replace(stop(45, 300.86, -21.82, 311.97), kind="BOSS 扫荡")
        f = replace(self.frame, world=101, in_battle=False)
        self.mix.path_world = 101
        self.mix.pickup_side = {None: [(1010012, ["e44", "b45", "e46", "e47"])]}
        driver = Mock()
        driver.wait.return_value = f
        with (patch.object(self.mix, "available", return_value=[first, boss, last]),
              patch.object(self.mix, "insert", return_value=f) as insert):
            self.assertTrue(self.mix.between_pickups(driver, f, None))
            self.assertFalse(self.mix.between_pickups(driver, f, None))
            driver.transfer.assert_called_once_with(first.point, f, 1010012)
            self.assertEqual([c.args[2].ident for c in insert.call_args_list], [44, 45, 46])

    def test_fixed_endpoint_minimum(self):
        a, b = XYZ(0, 0, 0), XYZ(100, 0, 0)
        batch = [stop(1, 75, 6), stop(2, 11, 1), stop(3, 15, -7), stop(4, 62, 8)]

        def length(order):
            points = [a, *(s.point for s in order), b]
            return sum(distance(x, y) for x, y in pairwise(points))

        self.assertAlmostEqual(length(shortest_chain(a, b, batch)), min(map(length, permutations(batch))))

    def setUp(self):
        self.enterContext(patch.object(tracker, "log"))
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(tracker, "DATA", self.folder))
        self.enterContext(patch.object(tracker, "spawn_groups", return_value={1: PAIR}))
        self.cfg = {"radius": 10, "avoid": False, "stops": [[1, None, False, True]], "round": [123, 1]}
        self.frame = replace(
            state(),
            x=0,
            y=0,
            z=0,
            in_battle=False,
            locked=0,
            foes={},
            groups={FIRST.obj: (FIRST.group, "11", "L")},
            rarities={FIRST.obj: "00"},
        )
        self.mix = tracker.MixedSweep(self.cfg, self.enterContext(ExitStack()))

    def test_first_chain_after_clearing_a_regular_station_uses_combat(self):
        # No earlier insertion has set a capture mode on this worker.
        goal = stop(2, 0, 0).point
        with (patch.object(tracker, "game_pid", return_value=42),
              patch("game_connection.game_window", return_value=123),
              patch.object(tracker.win32process, "GetWindowThreadProcessId", return_value=(1, 42)),
              patch.object(tracker.background, "enabled", False),
              patch.object(tracker.background, "reset_shortcut")):
            driver = tracker.Driver(goal)
        driver.wait = Mock(return_value=self.frame)
        self.mix.chains = {goal.line: {"after": [(1, "k2>k1")], "departures": []}}
        with (patch.object(self.mix, "fly_links", return_value=(self.frame, None)) as fly,
              patch.object(tracker.rotation, "load", return_value={}),
              patch.object(tracker.catch_rules, "load", return_value=[]),
              patch.object(tracker.catch_rules, "active", return_value=())):
            self.mix.finish_chain(driver, goal, False)
            self.assertIs(driver.capture_only, False)
            self.assertIs(fly.call_args.args[0].battle_check.func, tracker.finish_combat)
            driver.capture_only = True
            self.mix.finish_chain(driver, goal, False)
            self.assertIsNone(fly.call_args.args[0].battle_check)
            self.assertEqual(fly.call_count, 2)

    def test_worker_ignores_edited_approach_and_return(self):
        path = [XYZ(-10, 0, 3), XYZ(10, 0, 3)]
        self.mix.bind(100, {2: path})
        self.mix.plan(self.frame)
        primary = stop(2, 10, 3)
        links = list(task_paths.split_links(primary, path, self.mix.assignments[2]))
        self.assertEqual(len(links), 2)
        self.cfg["edits"] = {
            link.key: [
                [p.x, p.y, p.z, [0, 0], [0, 0]] for p in (link.points[0], XYZ(x, 8, 3), link.points[-1])
            ]
            for link, x in zip(links, [-5, 5])
        }
        mover = Mock(zones=(), departure=True, d=Mock(capture_only=False))
        mover.d.wait.return_value = self.frame
        self.mix.insert = Mock(return_value=self.frame)
        rule = catch_rules.Rule((FIRST.key,), enabled=True)
        with (patch.object(tracker, "Travel") as travel,
              patch.object(tracker, "capture_settings", return_value=[rule])):
            _, last = self.mix.prepare_leg(mover, self.frame, 2, primary)
            travel.return_value.run.assert_called_once_with()
            self.assertIs(travel.return_value.keep_for_capture, True)
        self.mix.insert.assert_called_once()
        self.assertEqual(travel.return_value.spot, links[0].stop.point)
        self.assertIsNone(last)

    def test_moved_insert_uses_live_spawn_instead_of_authored_offset(self):
        path = [XYZ(-30, 0, 10), XYZ(30, 0, 10)]
        self.mix.bind(100, {2: path})
        self.mix.plan(self.frame)
        primary = stop(2, 30, 10)
        batches = [(0, [stop(1, 5, 23)])]
        self.mix.assignments = {2: batches}
        first, second = task_paths.split_links(primary, path, batches)
        moved = XYZ(9, 4, 18)
        self.cfg["edits"] = {
            link.key: [[p.x,p.y,p.z,[0,0],[0,0]] for p in points]
            for link, points in ((first, [path[0], moved]), (second, [moved, path[-1]]))
        }
        mover = Mock(zones=(), departure=False, d=Mock(capture_only=False))
        mover.d.wait.return_value = replace(self.frame, x=9, y=4, z=18)
        self.mix.insert = Mock(return_value=replace(self.frame, x=22, y=3, z=15))
        with patch.object(tracker, "Travel") as travel:
            _, last = self.mix.prepare_leg(mover, self.frame, 2, primary)
        station = self.mix.insert.call_args.args[2].point
        self.assertEqual((station.x, station.y, station.z), (5, 0, 23))
        self.assertEqual(travel.return_value.spot, station)
        travel.return_value.run.assert_called_once_with()
        self.assertIsNone(last)

    def test_worker_continues_without_branch(self):
        path = [XYZ(-30, 0, 10), XYZ(30, 0, 10)]
        self.mix.bind(100, {2: path})
        self.mix.plan(self.frame)
        self.mix.assignments = {2: [(0, [stop(1, 5, 23)])]}
        mover = Mock(zones=(), departure=False, d=Mock(capture_only=False))
        mover.d.wait.return_value = self.frame
        self.mix.insert = Mock(return_value=replace(self.frame, x=5, z=23))
        with patch.object(tracker, "Travel") as travel:
            _, last = self.mix.prepare_leg(mover, self.frame, 2, stop(2, 30, 10))
            travel.return_value.run.assert_called_once_with()
        self.assertEqual(travel.return_value.spot, self.mix.assignments[2][0][1][0].point)
        self.assertIsNone(last)
        self.mix.insert.assert_called_once()

    def test_skipped_insert_discards_one_way_bends(self):
        a, b, c = stop(2, 80, 0), stop(3, 60, 30), stop(4, 25, 55)
        via, corner = XYZ(70, 3, 9), XYZ(60, 0, 50)
        links = [
            *task_paths.split_links(b, [a.point, via, b.point], []),
            *task_paths.split_links(c, [b.point, corner, c.point], []),
        ]
        self.cfg["planned_paths"] = {l.key: [[p.x, p.y, p.z] for p in l.points] for l in links}
        self.mix.bind(100, {4: [a.point, c.point]})
        self.mix.available = Mock(return_value=[])
        remaining = list(self.mix.chain_links([(l.stop.ident, l.key) for l in links], self.frame, c))
        self.assertEqual(remaining[0].points, [XYZ(0, 0, 0), c.point])

    def test_skipped_insert_discards_old_air_gates(self):
        a, b, c = stop(2, 80, 0), stop(3, 60, 30), stop(4, 25, 55)
        enter, leave = XYZ(63, 3.75, 25), XYZ(56, 5.5, 31)
        links = [
            *task_paths.split_links(b, [a.point, enter, b.point], []),
            *task_paths.split_links(c, [b.point, leave, c.point], []),
        ]
        self.cfg["planned_paths"] = {l.key: [[p.x, p.y, p.z] for p in l.points] for l in links}
        self.mix.bind(100, {4: [a.point, c.point]})
        self.mix.available = Mock(return_value=[])
        steps = [(l.stop.ident, l.key) for l in links]
        through = list(self.mix.chain_links(steps, self.frame, c))[0]
        self.assertEqual(through.points, [XYZ(0, 0, 0), c.point])
        self.cfg["edits"] = {links[0].key: [[p.x, p.y, p.z, [0, 0], [0, 0]] for p in links[0].points]}
        edited = list(self.mix.chain_links(steps, self.frame, c))[0]
        self.assertEqual(edited.points, through.points)

    def test_mixed_chain_skips_finished_spur_and_return_bends(self):
        a, b, c = stop(2, 80, 0), stop(3, 60, 30), stop(4, 25, 55)
        via, fork = XYZ(70, 3, 9), XYZ(60, 0, 0)
        links = [
            *task_paths.split_links(b, [a.point, via, fork, b.point], []),
            *task_paths.split_links(c, [b.point, fork, c.point], []),
        ]
        self.cfg["edits"] = {l.key: [[p.x, p.y, p.z, [0, 0], [0, 0]] for p in l.points] for l in links}
        self.mix.bind(100, {4: [a.point, c.point]})
        self.mix.available = Mock(return_value=[])
        steps = [[l.stop.ident, l.key] for l in links]
        remaining = list(self.mix.chain_links(steps, self.frame, c))
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0].points, [XYZ(0, 0, 0), c.point])

    def test_worker_only_inserts_on_chosen_leg(self):
        self.mix.bind(
            100,
            {1: [XYZ(-10, 0, 0), XYZ(10, 0, 0)], 2: [XYZ(-10, 0, 3), XYZ(10, 0, 3)]},
        )
        mover = Mock(d=Mock(capture_only=False))
        self.mix.insert = Mock(return_value=self.frame)
        self.assertIsNone(self.mix.monitor(None, False, 1)(mover, self.frame))
        check = self.mix.monitor(None, False, 2)
        self.assertIs(check(mover, self.frame), self.frame)
        self.assertIsNone(check(mover, self.frame))
        self.mix.insert.assert_called_once()

    def test_live_boss_insertion_rechecks_quota_and_home(self):
        import boss_sweep
        self.cfg["boss_types"] = ["elite"]
        boss = next(boss_sweep.selected(100, ["elite"]))
        def frame(left,live):
            return replace(self.frame,world=100,groups_ready=True,boss_counts={boss.object_id:(left,live)})
        def candidates(f):
            return [s for s in self.mix.available(f) if s.kind=="BOSS 扫荡"]
        self.assertFalse(candidates(frame(0,True)))
        self.assertFalse(candidates(frame(2,False)))
        f = frame(2,True)
        stop, = candidates(f)
        driver = Mock(spot=None,deadline=10)
        driver.wait.return_value = frame(1,False)
        with (patch.object(self.mix,"encounter") as fight,
              patch.object(boss_sweep,"confirm",return_value=True) as confirm,
              patch.object(boss_sweep,"home_after_boss") as home):
            self.mix.insert(driver,frame(0,False),stop,True)
            fight.assert_not_called()
            self.mix.insert(driver,f,stop,True)
            fight.assert_called_once()
            self.assertEqual(confirm.call_args.args[-1],2)
            home.assert_called_once_with(driver,boss)
            self.assertIsNone(driver.spot)

    def test_egg_insertion_uses_selected_live_target_and_resumes_original_leg(self):
        import eggs
        egg = eggs.Egg(100,5,"EggRare",2,0,1)
        f = replace(self.frame,world=100,foot_sweep=True,top_page="pageMainCity")
        sample = eggs.Sample(10,0,{5:egg,6:replace(egg,kind="EggPlain",id=6)},set())
        cfg = dict(self.cfg, egg_types=["EggRare"], stops=[])
        with patch("eggs.EggFeed") as reader, patch("rotation.load") as plan:
            feed = reader.return_value.__enter__.return_value
            feed.sample.return_value = sample
            mix = tracker.MixedSweep(cfg, self.enterContext(ExitStack()))
        candidate, = mix.available(f)
        self.assertEqual(candidate.data, egg)
        driver = Mock(spot=None,deadline=100, mount_mode="base")
        driver.wait.return_value = f
        chest = chests.Chest(100,5,"ChestSilver",10,0,0)
        primary = Stop("野生宝箱",chest.point,5,chest,True)
        mix.bind(100,{5:[XYZ(0,0,0),chest.point]},{5:"100:c5"})
        with (patch("eggs.snapshot",return_value=(f,sample)) as snapshot,
              patch("eggs.approach",return_value=f) as approach,
              patch("home_idle.checkpoint",return_value=f) as check):
            result, replacement = mix.prepare_leg(Mock(d=driver),f,5,primary)
            self.assertIsNone(replacement)
            self.assertEqual(result,f)
            approach.assert_called_once()
            self.assertEqual(approach.call_args.args[1:3],(feed,egg))
            self.assertIsNone(driver.spot)
            self.assertEqual(driver.mount_mode,"base")
            mix.prepare_leg(Mock(d=driver),f,5,primary)
            snapshot.return_value = f, replace(sample,active={})
            mix.pickup_egg(driver, egg)
            approach.assert_called_once()
            check.assert_called_once_with(driver, "奇波蛋扫荡 · #5 拾取完成")
            self.assertIn(candidate.key,mix.attempted)

    def radar_mix(self):
        routes = [{"sweep": [1], "family": True, "include_boss": True, "avoid_boss": False}]
        special = {"cards": catch_rules.task_cards(), "routes": {"100": routes}}
        mix = tracker.MixedSweep(dict(self.cfg, special=special, pickup_runs={"100": []}),
                                 self.enterContext(ExitStack()))
        mix.bind(100, {2: [XYZ(0, 0, 0), XYZ(15, 0, 0)]}, {2: "100:e2"})
        mix.pickup_before = {2: []}
        return mix

    def test_landing_adds_marker_to_frozen_pickup_route_once(self):
        mix = self.radar_mix()
        start = replace(self.frame, scene=100, seq=21, groups={FIRST.obj: (FIRST.group, "11", "C")})
        goal = stop(2, 15, 0)
        mix.plan(start)
        self.assertNotIn("特殊奇波捕捉", [s.kind for s in mix.candidates])
        marked = replace(start, seq=33, markers={FIRST.obj: None})
        mix.insert = Mock(return_value=marked)
        mover = Mock()
        mix.prepare_leg(mover, marked, 2, goal)
        mix.prepare_leg(mover, replace(start, seq=45), 2, goal)
        mix.insert.assert_called_once()
        self.assertEqual(mix.insert.call_args.args[2].key, (100, "特殊奇波捕捉", FIRST.obj))
        self.assertFalse(tracker.station_rare(PAIR, marked))
        self.assertEqual([s.kind for s in mix.available(replace(start, seq=57))], ["特殊奇波捕捉"])
        self.assertEqual([s.kind for s in mix.available(replace(self.frame, seq=69, scene=100))], ["奇波扫荡"])

    def test_special_capture_requires_live_slot_and_uses_schedule_cards(self):
        mix = self.radar_mix()
        frame = replace(self.frame, scene=100, scanned=True, markers={FIRST.obj: None},
                        groups={FIRST.obj: (FIRST.group, "11", "C")})
        rare = next(mix.available(frame))
        driver = Mock(capture_only=True)
        def wait(predicate, **kwargs):
            if not predicate(current):
                raise kwargs["timeout_error"]()
            return current
        driver.wait.side_effect = wait
        with patch("tracker.capture_station") as capture, patch("tracker.rotation.load", side_effect=AssertionError):
            current = replace(frame, seq=frame.seq+1)
            mix.encounter(driver, frame, rare, Mock(), True)
            capture.assert_not_called()
            current = replace(current, rarities={FIRST.obj: "02"})
            mix.encounter(driver, frame, rare, Mock(), True)
            capture.assert_called_once()
            self.assertIs(capture.call_args.args[2], mix.cards)

    def test_one_shot_scan_persists_only_in_this_round_and_map(self):
        from records import SpecialRoutes
        path = self.folder / "special-routes.json"
        radar = SpecialRoutes(path, [123, 1])
        f = replace(self.frame, seq=12, scene=100, markers={FIRST.obj: None},
                    groups={FIRST.obj: (FIRST.group, "11", "C")})
        radar.observe(f)
        radar.observe(replace(f, seq=24, markers={}))
        loaded = SpecialRoutes(path, [123, 1])
        self.assertEqual(loaded.hints, {100: {FIRST.obj: None}})
        self.assertFalse(SpecialRoutes(path, [123, 2]).hints)
        loaded.observe(replace(f, seq=36, groups={FIRST.obj: (FIRST.group, "00", "L")}))
        self.assertFalse(SpecialRoutes(path, [123, 1]).hints)

    def test_special_chest_and_scan(self):
        routes = [{"sweep": [1], "family": True, "include_boss": True, "avoid_boss": False}]
        config = dict(
            self.cfg,
            special={"cards": catch_rules.task_cards(), "routes": {"100": routes}},
            scan="follow",
        )
        mix = tracker.MixedSweep(config, self.enterContext(ExitStack()))
        mix.collector = Mock(avoid=False)
        mix.collector.daily.read.return_value = {}
        box = chests.Chest(100, 5, "ChestSilver", 0, 0, 1)
        mix.collector.feed.sample.return_value = chests.Sample(1, 0, {5: box}, set())
        f = replace(self.frame, rarities={FIRST.obj: "02"})
        self.assertEqual({s.kind for s in mix.available(f)}, {"野生宝箱", "一键扫图", "特殊奇波捕捉"})
        mix.collector.snapshot.return_value = f, mix.collector.feed.sample.return_value
        mix.collector.collect.return_value = False
        mix.pickup(Mock(), f, box, False)
        mix.collector.daily.mark.assert_not_called()
        mix.collector.collect.return_value = True
        mix.pickup(Mock(), f, box, False)
        mix.collector.daily.mark.assert_called_once_with(box)
        node = mix.nodes[100][0]
        mix.mark_scan(100, node.id)
        same = tracker.MixedSweep(config, self.enterContext(ExitStack()))
        self.assertIn((100, node.id), same.scanned)
        other = tracker.MixedSweep(dict(config, round=[123, 2]), self.enterContext(ExitStack()))
        self.assertFalse(other.scanned)
