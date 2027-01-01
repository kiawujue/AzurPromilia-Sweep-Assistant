from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

import airpath
from flight_preview import FlightPreview
from model import BASE, spawn_groups
from test_combat import state


class AirPathTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = spawn_groups()[10006101124005074500095]
        cls.frog = (BASE / "validation/air-10006101124005074500095.txt").read_text()
        cls.bat = (BASE / "validation/air-10006101294005066500573.txt").read_text()

    def test_live_captures(self):
        c = airpath.parse(self.frog)
        self.assertEqual((c.raw_count, c.narrow), (13, 7))
        self.assertAlmostEqual(c.length, 275.3, places=1)
        self.assertAlmostEqual(c.confirmed, 156.6, places=1)
        self.assertLess(abs(c.points[-1].y - self.s.y - 5.5), 0.01)
        c = airpath.parse(self.bat)
        self.assertEqual(c.length, c.confirmed)
        self.assertAlmostEqual(c.length, 80.7, places=1)
        c = airpath.parse("OK 4 2\n0 0 0 START\n1 0 0 CLEAR\n2 0 0 UNKNOWN\n3 0 0 CLEAR")
        self.assertEqual(c.confirmed, 1)

    def test_no_unsafe_fallback(self):
        for data in [
            "ERR blocked 7",
            "ERR partial",
            "ERR moved",
            "OK 2 0\n0 0 0 START",
            "OK 2 0\n0 0 0 START\nnan 1 2 CLEAR",
        ]:
            with self.assertRaises(ValueError):
                airpath.parse(data)

    def test_session(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            (root / "mods").mkdir()
            q = airpath.Query(root)
            with self.assertRaises(ValueError):
                q.begin(replace(state(), world=101), self.s)
            q.begin(state(), self.s)
            import bridge
            script = bridge.feed_source(root).decode()
            self.assertTrue(q.control.read_text().startswith("flight " + q.token))
            self.assertFalse(list((root / "mods").iterdir()))
            self.assertIn("GraphType.Air", script)
            self.assertIn("P.CheckCapsule", script)
            self.assertNotIn("SetPosition", script)
            self.assertIsNone(q.check())
            other = airpath.Query(root)
            with self.assertRaises(ValueError):
                other.begin(state(), self.s)
            other.close()
            self.assertTrue(q.control.exists())
            q.output.parent.mkdir(parents=True)
            q.output.write_text(self.frog)
            self.assertEqual(q.check(), airpath.parse(self.frog))
            q.close()
            self.assertFalse(q.control.exists())
            self.assertFalse(q.output.exists())

    def test_preview(self):
        app = QApplication.instance() or QApplication([])
        with (
            patch("flight_preview.read", return_value=state()),
            patch("flight_preview.Query") as create,
        ):
            dialog = FlightPreview(None, self.s)
            query = create.return_value
            query.check.side_effect = [None, airpath.parse(self.frog)]
            dialog.begin()
            dialog.poll()
            self.assertFalse(dialog.retry.isEnabled())
            dialog.poll()
            self.assertTrue(dialog.retry.isEnabled())
            self.assertIn("虚线", dialog.note.text())
            self.assertFalse(dialog.plot.grab().isNull())
            query.close.assert_called_once()
            dialog.close()
            app.processEvents()
