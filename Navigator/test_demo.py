import time
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

import app
import model
import tracker
import travel
from bridge import Session

DATA = model.catalog()
SPOT = DATA[786]


def opened():
    f = model.Frame(10, 100, -118, 127, -547, 1920, 1080, "map", scene=100)
    f.nodes = {
        i: replace(n, screen=(1050, 420), unlocked=True) for i, n in model.waypoints()[100].items()
    }
    return f


class TestDemo(unittest.TestCase):
    def test_directory(self):
        self.assertEqual(len(DATA), 2032)
        self.assertEqual(set(model.WORLDS), {100, 101})
        self.assertEqual({s.world for s in DATA.values()}, {100, 101})
        self.assertEqual(len({s.pet for s in DATA.values()}), 171)
        self.assertEqual(
            [len({s.pet for s in DATA.values() if s.world == w}) for w in model.WORLDS],
            [110, 111],
        )

    def test_filter(self):
        f = opened()
        n = tracker.candidates(f, SPOT)
        self.assertEqual(n.id, 1000013)
        self.assertAlmostEqual(SPOT.dist(n), 33.76, places=2)
        f.nodes[n.id] = replace(n, unlocked=False)
        self.assertEqual(tracker.candidates(f, SPOT).id, n.id)
        self.assertIsNone(model.nearest(SPOT, {1000100: f.nodes[1000100]}))
        self.assertEqual(model.nearest(SPOT, model.waypoints()[100]).id, n.id)

    def test_safety(self):
        f = opened()
        for bad in [
            replace(f, mode="play"),
            replace(f, scene=101),
            replace(f, world=101),
            replace(f, nodes={}),
            replace(f, nodes={i: replace(n, screen=None) for i, n in f.nodes.items()}),
        ]:
            with self.assertRaises(RuntimeError):
                tracker.candidates(bad, SPOT)
        with self.assertRaises(ValueError):
            model.parse("15\nP\t100\t1\t2\t3\t1920\t1080\tplay\nEND\t101")
        with TemporaryDirectory() as folder:
            stream = Path(folder) / "nav.txt"
            stream.write_text("15\nP\t100\t1\t2\t3\t1920\t1080\tplay\nEND\t100")
            with (
                patch.object(model, "STATE", stream),
                patch.object(time, "time", return_value=stream.stat().st_mtime + 3),
                self.assertRaises(ValueError),
            ):
                model.read()

    def test_drag(self):
        n = opened().nodes[1000013]
        self.assertIsNone(tracker.drag_plan(n, 1920, 1080))
        self.assertEqual(tracker.drag_plan(replace(n, screen=(1547, -89)), 1920, 1080), (-587, 583))

    def test_offscreen_without_ui(self):
        f = opened()
        f.nodes = {i: replace(n, screen=None, projected=(2932, -889)) for i, n in f.nodes.items()}
        n = tracker.candidates(f, DATA[463])
        self.assertEqual(n.id, 1000004)
        self.assertIsNone(n.screen)
        self.assertEqual(tracker.drag_plan(n, 1920, 1080), (-1018, 583))
        f.nodes = {
            i: replace(
                a,
                screen=(round(1000 + a.x * 2), round(540 - a.z * 2)) if i != n.id else None,
                projected=None,
            )
            for i, a in f.nodes.items()
        }
        predicted = tracker.candidates(f, DATA[463])
        self.assertAlmostEqual(predicted.projected[0], 1887, delta=2)
        self.assertAlmostEqual(predicted.projected[1], 754, delta=2)

    def test_live_target(self):
        f = model.parse(
            "42\nP\t100\t442\t101\t-251\t1920\t1080\tplay\n"
            "V\t0\t0\t-1\t2\t1\nE\t92369\t500206\t446\t101\t-252\n"
            "E\t80\t500206\t437\t151\t-255\nE\t81\t500037\t437\t101\t-255\nSCAN\t3\nEND\t100"
        )
        self.assertTrue(f.boost_ready and f.scanned)
        self.assertEqual(f.mount, 2)
        self.assertEqual([m.entity for m in travel.nearby(f, DATA[463])], [92369])
        self.assertEqual(travel.heading(f, replace(DATA[463], x=442)), 0.0)

    @patch("travel.win32api.keybd_event")
    def test_interrupt_releases_keys(self, keys):
        class D:
            spot = DATA[463]

            def guard(self):
                pass

            def pause(self, _):
                raise RuntimeError("已停止")

        t = travel.Travel(D(), lambda _: None)
        with self.assertRaises(RuntimeError):
            t.hold(32, 1)
        self.assertFalse(t.held)
        self.assertEqual(keys.call_count, 2)
        self.assertEqual(keys.call_args.args[2], 2)

    @patch("travel.win32api.keybd_event")
    def test_sprint_limit(self, keys):
        class D:
            spot = DATA[463]

            def guard(self):
                pass

            def pause(self, _):
                pass

        t = travel.Travel(D(), lambda _: None)
        f = replace(opened(), mode="play", mount=0, forward=(0, 0, 1), z=0)
        t.sprint(f, {87}, 30, 0.7)
        for seconds in (1, 1.6, 2.2, 2.8, 3.4):
            t.sprint(replace(f, seq=11, z=seconds), {87}, 30, seconds)
        self.assertEqual(len(t.dashes), 3)
        t.sprint(replace(f, seq=12, z=3.8), {87}, 30, 3.8)
        self.assertEqual(len(t.dashes), 1)
        t.keys()

    def test_session(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            (root / "mods").mkdir()
            (root / "runtime").mkdir()
            (root / "runtime/bootstrap.lua").touch()
            a = Session(root)
            a.connect()
            b = Session(root)
            with self.assertRaises(ValueError):
                b.connect()
            b.close()
            self.assertTrue((a.folder / "main.lua").exists())
            a.close()
            self.assertFalse(a.folder.exists())

    @patch.object(tracker, "log")
    @patch.object(tracker.time, "sleep")
    @patch.object(tracker.gui, "IsIconic", return_value=False)
    @patch.object(tracker.gui, "SetForegroundWindow")
    @patch.object(tracker.gui, "GetForegroundWindow", return_value=9)
    def test_replay(self, *_):
        # Only simulated inputs, no game required.
        f = replace(opened(), top_page="pageBigMap")
        n = f.nodes[1000013]

        class Sim(tracker.Driver):
            def __init__(self):
                self.spot = SPOT
                self.h = 9
                self.actions = []
                self.f = replace(f, mode="play", top_page="pageMainCity")

            def guard(self, *a):
                pass

            def pause(self, *a):
                pass

            def wait(self, *a, **kw):
                return self.f

            def key(self, k):
                self.actions.append(k)
                self.f = replace(f, nodes=dict(f.nodes))
                self.f.nodes[n.id] = replace(n, screen=(1547, -89))

            def drag(self, f, x, y):
                self.actions.append((x, y))
                self.f.nodes[n.id] = n

            def click(self, frame, xy, *, verify=None):
                if verify and not verify(self.f):
                    return False
                self.actions.append(xy)
                self.f = replace(self.f, selected=n.id, detail=True, button=(1674, 1004))
                return True

        sim = Sim()
        arrivals = [replace(f, seq=i, x=91.07, z=-330.16, mode="play") for i in range(20, 23)]
        with patch.object(tracker, "read", side_effect=arrivals):
            sim.transfer(SPOT, sim.f)
        self.assertEqual(sim.actions, [ord("M"), (-587, 583), (1050, 420), (1674, 1004)])
        close = Sim()
        close.f = replace(close.f, x=SPOT.x, z=SPOT.z)
        with (
            patch.object(tracker, "read", side_effect=arrivals),
            patch.object(tracker, "Travel") as travel_class,
        ):
            close.transfer(SPOT, close.f)
        self.assertEqual(close.actions, sim.actions)
        travel_class.assert_not_called()

    @patch.object(tracker, "log")
    @patch.object(tracker.time, "sleep")
    def test_boss_landing_range(self, *_):
        f = opened()
        boss = model.BOSSES[1001005]
        pad = replace(f, mode="play", x=-706.27, y=101.26, z=144.63)
        self.assertTrue(50 < boss.dist(pad) < 55)
        d = tracker.Driver.__new__(tracker.Driver)
        d.guard = lambda *_: None
        frames = [
            replace(pad, seq=11, world=101),
            replace(pad, seq=12, mode="busy"),
            replace(pad, seq=13, x=boss.x + 101, z=boss.z),
            *[replace(pad, seq=i) for i in (14, 14, 15, 16)],
        ]
        with patch.object(tracker, "read", side_effect=frames) as read:
            d.wait_for_arrival(boss, f, boss, f.seq)
            self.assertEqual(read.call_count, len(frames))
        with (
            patch.object(
                tracker, "read", side_effect=[replace(pad, seq=i) for i in range(11, 15)]
            ) as read,
            patch.object(tracker.time, "monotonic", side_effect=[0, 1, 1, 5, 5, 6, 6, 7, 7]),
        ):
            d.wait_for_arrival(boss, pad, boss, f.seq)
            self.assertEqual(read.call_count, 4)
        node = f.nodes[1000013]
        far = [replace(pad, seq=i, x=node.x + 52, z=node.z) for i in range(11, 14)]
        with (
            patch.object(tracker, "read", side_effect=far),
            patch.object(tracker.time, "monotonic", side_effect=[0, 1, 2, 3, 46]),
            self.assertRaisesRegex(RuntimeError, r"52\.0 m"),
        ):
            d.wait_for_arrival(SPOT, f, node, f.seq)

    @patch.object(tracker, "log")
    @patch.object(tracker.time, "sleep")
    def test_transfer_waits_for_controls_after_coordinates_arrive(self, *_):
        first = opened()
        n = first.nodes[1000013]
        good = replace(
            first,
            x=n.x,
            z=n.z,
            mode="play",
            top_page="pageMainCity",
            forward=(0, 0, 1),
            current=101,
            mount=0,
            grounded=True,
            mount_controls=True,
        )
        frames = (
            [replace(good, mount_controls=False)] * 4
            + [good] * 3
            + [replace(good, grounded=False), replace(good, top_page="pageBigMap")]
            + [good] * 6
        )
        frames = [replace(f, seq=i) for i, f in enumerate(frames, 20)]
        d = tracker.Driver.__new__(tracker.Driver)
        d.guard = lambda *_: None
        with patch.object(tracker, "read", side_effect=frames) as read:
            d.wait_for_arrival(SPOT, first, n, first.seq)
            self.assertEqual(read.call_count, len(frames))
        d.scanning_map = True
        with patch.object(tracker, "read", side_effect=frames[:5]) as read:
            self.assertEqual(d.wait_for_arrival(SPOT, first, n, first.seq), frames[4])
            self.assertEqual(read.call_count, 5)

    def test_ui(self):
        q = QApplication.instance() or QApplication([])
        with (
            patch.object(app, "read", return_value=opened()),
            patch.object(app, "game_pid", return_value=1),
        ):
            ui = app.App()
            for w in model.WORLDS:
                ui.tabs.button(w).click()
                self.assertEqual(
                    set(ui.ids),
                    {k for s in model.spawn_groups().values() if s.world == w for k in s.forms},
                )
                if w != 100:
                    self.assertTrue(ui.sweep_hint.text())
            ui.tabs.button(100).click()
            ui.search.setText("迅狼")
            self.assertEqual(ui.pets.rowCount(), 1)
            self.assertEqual(ui.places.rowCount(), 7)
            area = next(s for s in ui.chart.spots if s.object_id == 4500119)
            ui.chart.picked.emit(ui.chart.spots.index(area))
            self.assertEqual(ui.spot, area)
            self.assertEqual(ui.pets.columnCount(), 5)
            ui.search.setText("没有这样的奇波")
            self.assertTrue(ui.sweep_hint.text())
            ui.close()
            q.processEvents()


if __name__ == "__main__":
    unittest.main()
