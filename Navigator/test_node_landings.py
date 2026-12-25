from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import model
import task_paths
import tracker
from mixed_sweep import Stop


def xyz(p):
    return p.x, p.y, p.z


class NodeLandings(TestCase):
    def test_map_clicks_keep_markers_but_plans_use_landings(self):
        covered = set()
        for world, markers in model.waypoints().items():
            pool = model.transfer_nodes(world)
            for key in markers.keys() - model.BORDERS:
                covered.add(key)
                marker = markers[key]
                frame = SimpleNamespace(mode="map", scene=world, world=world, nodes={})
                with patch.object(tracker, "estimate", return_value=(2000, 500)):
                    icon = tracker.candidates(frame, frame, key)
                self.assertEqual(xyz(icon), xyz(marker))
                self.assertNotEqual(xyz(marker), model.NODE_LANDINGS[key])
                live = replace(marker, screen=(250, 350), unlocked=True)
                pad = model.transfer_nodes(world, {key: live})[key]
                self.assertEqual(xyz(pad), model.NODE_LANDINGS[key])
                self.assertEqual(xyz(pool[key]), xyz(pad))
                self.assertEqual(pad.screen, live.screen)
                self.assertTrue(pad.unlocked)
            for key in pool.keys() & model.BOSSES.keys():
                self.assertEqual(xyz(pool[key]), model.BOSS_LANDINGS[key])
        self.assertEqual(covered, model.NODE_LANDINGS.keys())

    def test_chart_keeps_icon_on_building_and_marks_landing_once(self):
        from PySide6.QtCore import QPointF, Qt
        from PySide6.QtWidgets import QApplication
        from chart import Chart, normalized

        app = QApplication.instance() or QApplication([])
        chart = Chart()
        chart.setAttribute(Qt.WA_DontShowOnScreen)
        chart.resize(640, 640)
        chart.show()
        app.processEvents()
        for world, key in ((100, 1000012), (101, 1010005)):
            chart.set_world(world)
            pin = model.waypoints()[world][key]
            pad = model.transfer_nodes(world)[key]
            chart.center_position(pad.x, pad.z, 16)
            chart.nodes, chart.transfers = {}, {}
            base = chart.grab().toImage()
            chart.nodes = {key: pad}
            chart.transfers = {1: pad, 2: pad}
            image = chart.grab().toImage()
            box = chart.bounds()
            icon = box.topLeft() + normalized(world, pin.x, pin.z) * box.width()
            center = (icon - QPointF(0, 12)).toPoint()
            self.assertNotEqual(image.pixel(center), base.pixel(center))
            self.assertEqual(len(chart.landing_hits), 1)
            point, node = chart.landing_hits[0]
            self.assertEqual(node, pad)
            self.assertEqual(point, box.topLeft() + normalized(world, pad.x, pad.z) * box.width())
            self.assertIn("距建筑", chart.boss_hint(point))
            self.assertNotEqual(image.pixel(point.toPoint()), base.pixel(point.toPoint()))
        chart.close()

    def test_legacy_mixed_departure_keeps_key_and_manual_bend(self):
        marker = model.waypoints()[101][1010005]
        pad = model.transfer_nodes(101)[marker.id]
        stop = Stop("奇波扫荡", SimpleNamespace(world=101, y=250), 42, None, False)
        old, new = [next(task_paths.split_links(stop, [p, stop.point], [])).key
                    for p in (marker, pad)]
        self.assertEqual(old, new)
        data = [[*xyz(p), [0, 0], [0, 0]] for p in (marker, marker, pad)]
        edge = task_paths.read_edge(old, data)
        self.assertEqual(xyz(edge.points[0]), xyz(pad))
        self.assertEqual(xyz(edge.knots[1]), xyz(marker))
        self.assertEqual(tuple(data[0][:3]), xyz(marker))

    def test_shift_keeps_saved_insertion_but_does_not_fly_to_building(self):
        from route_overview import Leg

        marker = model.waypoints()[101][1010005]
        pad = model.transfer_nodes(101)[marker.id]
        def stop(i, x, z):
            return Stop("奇波扫荡", model.Spot(101, 0, "test", "test", i, x, pad.y, z), i, None, False)

        end = stop(1, pad.x + 50, pad.z)
        extra = stop(2, marker.x, marker.z)
        groups = [[Leg(s, pad, [pad, s.point])] for s in (end, extra)]
        pool = {pad.id: pad}
        key = next(task_paths.split_links(end, [marker, end.point], [(0, [extra])])).key
        data = [[*xyz(p), [0, 0], [0, 0]] for p in (marker, extra.point)]
        self.assertNotIn(key, [l.key for l in task_paths.layout(groups, 2, nodes=pool)])
        for start in (marker, pad):
            data[0][:3] = xyz(start)
            links = list(task_paths.layout(groups, 2, nodes=pool, edits={key: data}))
            self.assertEqual(links[0].key, key)
            self.assertEqual(xyz(links[0].points[0]), xyz(pad))
