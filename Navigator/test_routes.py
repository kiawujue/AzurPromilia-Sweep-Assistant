import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication

import app
import model
import routes
from test_demo import DATA, opened
from travel import Travel


class RouteTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = patch.object(routes, "DIRECTORY", Path(tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.s = DATA[463]
        self.f = replace(opened(), mode="play", mount=0, forward=(0, 0, 1), x=437.5, y=105, z=-116)

    def test_grouping(self):
        forms = model.FORMS
        self.assertEqual(len(forms), 215)
        self.assertEqual(sum(bool(r["next"]) for r in forms.values()), 116)
        self.assertEqual(sum(r["capture"] == "不可捕捉" for r in forms.values()), 8)
        for k, r in forms.items():
            self.assertIn(k, r["chain"])
            if r["next"]:
                self.assertEqual(forms[r["next"]]["previous"], k)
        self.assertEqual(forms[500023]["next"], 500024)
        self.assertEqual(forms[500297]["next"], 500298)
        areas = list(model.spawn_groups().values())
        self.assertTrue(
            all(p.pet in s.chain and p.object_id == s.object_id for s in areas for p in s.sites)
        )
        self.assertFalse(any(s.world == 101 and 500001 in s.forms for s in areas))
        self.assertTrue(all(forms[k]["capture"] == "可捕捉" for s in areas for k in s.forms))
        self.assertEqual([s.object_id for s in areas if 500005 in s.forms], [4500143])
        self.assertTrue(all(s.conditional for s in areas if 500039 in s.forms))
        # Same coordinates do not merge species from separate evolution chains.
        mixed = next(
            s for s in areas if s.capacity > len(s.sites) and s.world == 100 and not s.conditional
        )
        self.assertGreater(mixed.capacity, len(mixed.sites))

    def test_area_ui(self):
        q = QApplication.instance() or QApplication([])
        with (
            patch.object(app, "read", return_value=self.f),
            patch.object(app, "game_pid", return_value=1),
        ):
            ui = app.App()
            for w in model.WORLDS:
                ui.choose_world(w)
                self.assertFalse({500072, 500296, 500091, 500309}.intersection(ui.ids))
            ui.choose_world(100)
            ui.search.setText("霜刃狼")
            self.assertFalse(ui.ids)
            ui.search.setText("火灵仔")
            ui.by_name.click()
            self.assertTrue(all(s.members for s in ui.chart.spots))
            area = ui.spot
            self.assertIn("火灵偶", ui.composition.text())
            self.assertFalse(hasattr(ui, "system"))
            self.assertFalse(ui.chart.editing)
            self.assertIn(area, ui.chart.route)
            ui.close()
            q.processEvents()

    def test_route_stops_at_recorded_end(self):
        d = Mock(spot=self.s)
        d.wait.return_value = self.f
        log = Mock()
        t = Travel(d, log)
        end = replace(
            self.f,
            scanned=True,
            monsters={9: model.Monster(9, self.s.pet, self.s.x, self.s.y, self.s.z)},
        )
        with patch.object(t, "replay", return_value=end), patch.object(t, "approach") as move:
            t.run(routes.Route(1000004, []))
            move.assert_not_called()
            self.assertIn(f"{self.s.title}路径终点", log.call_args.args[0])

    def test_record_new_mount_status(self):
        from path_library import Capture

        f = replace(self.f, mount=6)
        capture = Capture(f, f.world, model.transfer_nodes(f.world))
        point = capture.points[0]
        self.assertTrue(point.riding and point.flying)
        self.assertEqual(point.mount, 6)
        self.assertTrue(point.valid_motion())
        self.assertFalse(replace(point, mount=-1).valid_motion())
        with self.assertRaises(ValueError):
            capture.observe(replace(f, mount=-1))

    def test_already_mounted(self):
        d = Mock(spot=self.s)
        t = Travel(d, Mock())
        self.assertEqual(t.mount(replace(self.f, mount=6)).mount, 6)
        for state in (1, 2, 5):
            with self.assertRaisesRegex(RuntimeError, "请使用全程飞行类坐骑"):
                t.mount(replace(self.f, mount=state))
        d.pause.assert_not_called()

    def test_corner_replay(self):
        d = Mock(spot=self.s)
        t = Travel(d, Mock())
        p = self.f
        seq = [p, replace(p, x=p.x + 5), replace(p, x=p.x + 5, z=p.z + 6)]
        path = routes.Route(1000004, [routes.Point(f.x, f.y, f.z, False) for f in seq])
        with (
            patch.object(t, "keys") as keys,
            patch.object(
                t,
                "next",
                side_effect=[
                    replace(p, forward=(1, 0, 0)),
                    replace(seq[1], forward=(1, 0, 0)),
                    seq[1],
                    seq[2],
                    seq[2],
                ],
            ),
        ):
            self.assertEqual(t.replay(path, p), seq[2])
            self.assertEqual(
                [c.args[0] for c in keys.call_args_list if c.args], [{ord("W")}, {ord("W")}]
            )

        # Camera feedback uses 0.10 degrees per unit and 96% of the
        # measured angle on a large turn.
        self.assertEqual([c.args[0] for c in d.turn.call_args_list], [864, -864])
