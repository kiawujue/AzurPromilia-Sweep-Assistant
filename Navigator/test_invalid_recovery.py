from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import app
import model
import route_book as book
import sweep
from kibo_cache import KiboCache
from sharing import write_json


class RecoveryTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(model, "DATA", root))
        self.enterContext(patch.object(book, "DATA", root))
        self.catalog = model.spawn_groups()
        self.area = next(a for a in self.catalog.values() if a.world == 101 and a.object_id == 4500031)
        self.family = book.ignore_file(101, book.FAMILY, 500098)
        self.name = book.ignore_file(101, book.NAME, 500098)
        self.history = book.invalid_file(101)
        self.f = model.Frame(1, 101, 0, 0, 0, 0, 0, "play", groups_ready=True,
                             groups={4500031: (6403, "111", "C")})

    def test_partial_manual_ignore_survives_repeated_failure(self):
        self.name.parent.mkdir(parents=True)
        key = min(sweep.member_ids(self.area, 500098))
        write_json(self.name, [key])
        book.ignore_invalid([self.area])
        book.ignore_invalid([self.area])
        self.assertEqual(len(book.read_ignored(self.name)), 2)
        self.assertEqual(book.restore_invalid(self.f, self.catalog), {self.area.line})
        self.assertEqual(book.read_ignored(self.name), {key})
        self.assertFalse(book.read_ignored(self.family))
        self.assertFalse(book.read_ignored(self.history))
        self.assertFalse(book.restore_invalid(self.f, self.catalog))

    def test_ignored_stop_drops_dependent_links_and_recovers(self):
        import tasks
        line = self.area.line
        item = [101, book.FAMILY, 500098, "saved"]
        other = replace(self.area, line=line + 1)
        entry = Mock(spots=[self.area, other], ignored={line})
        host = Mock(book={(101, book.FAMILY): {500098: entry}})
        start = f"101:k{line}:p0,0,0>k{line}"
        child = "101:c15:p1,2,3>c15"
        keep = "101:c16:p1,2,3>c16"
        point = [0, 0, 0, [0, 0], [0, 0]]
        edits = {start: [point, point], child: [[*point, start], point], keep: [point, point]}
        pins = {"101:c15": [[0, [f"k{line}"]]]}
        self.assertEqual(tasks.active_paths(host, [item], edits, pins), ({keep: edits[keep]}, {}))
        with patch.object(tasks, "library", return_value=Mock(records={"saved": {"data": [line]}})):
            self.assertTrue(tasks.all_ignored(host, item))
            entry.ignored.clear()
            self.assertFalse(tasks.all_ignored(host, item))
        self.assertEqual(tasks.active_paths(host, [item], edits, pins), (edits, pins))

    def test_unconfirmed(self):
        book.ignore_invalid([self.area])
        for row in [(6403, "000", "C"), (6403, "1??", "L"), (6403, "1", "L"),
                    (6404, "111", "C"), (6403, "111", "?")]:
            f = replace(self.f, groups={4500031: row})
            self.assertFalse(book.restore_invalid(f, self.catalog))
        for f in [replace(self.f, groups={}), replace(self.f, world=100), replace(self.f, seq=0),
                  replace(self.f, scene=100), replace(self.f, mode="map"),
                  replace(self.f, inactive_groups={4500031})]:
            self.assertFalse(book.restore_invalid(f, self.catalog))
        self.assertTrue(book.read_ignored(self.family))

    def test_manual_recheck_during_automatic_ignore(self):
        book.ignore_invalid([self.area])
        keys = {self.area.line}
        book.remember_manual(self.family, keys, keys)
        book.restore_invalid(self.f, self.catalog)
        self.assertEqual(book.read_ignored(self.family), keys)
        self.assertFalse(book.read_ignored(self.name))
        self.assertFalse(book.read_ignored(self.history))

    def test_legacy_after_worker_and_fresh_cycle(self):
        self.history.parent.mkdir(parents=True)
        write_json(self.history, [self.area.line])
        write_json(self.family, [self.area.line])
        write_json(self.name, sorted(sweep.member_ids(self.area, 500098)))
        ui = Mock(world=101, tasks=None, draft=None, worker=True, catalog=self.catalog,
                  kibo=KiboCache(self.catalog), recovery_baseline=None)
        ui.chart.editing = False
        ui.kibo.observe(self.f)
        app.App.recover_sites(ui)
        ui.worker = None
        app.App.recover_sites(ui)
        ui.kibo.observe(replace(self.f, seq=2))
        app.App.recover_sites(ui)
        ui.precompute.assert_not_called()
        ui.kibo.observe(replace(self.f, seq=13))
        app.App.recover_sites(ui)
        ui.precompute.assert_called_once_with([101])
        ui.filter.assert_called_once()
        for path in [self.name, self.family, self.history]:
            self.assertFalse(book.read_ignored(path))
