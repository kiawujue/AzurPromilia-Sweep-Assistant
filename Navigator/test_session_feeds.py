"""Exercise the session lifecycle without touching the live mod directory."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import bridge
import catching
import chests
import eggs
import home_idle
import home_inventory
import skill_capture
import tricks
import world_map


class SessionFeeds(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "临时会话 ]==]"
        (self.root / "runtime").mkdir(parents=True)
        (self.root / "runtime/bootstrap.lua").touch()
        self.mods = self.root / "mods"
        self.mods.mkdir()
        (self.root / "status.json").write_text('{"pid":1,"mods":[]}')
        self.session = bridge.Session(self.root)
        self.addCleanup(self.session.close)

    def test_overview_and_worker_share_one_session(self):
        self.session.connect()
        self.assertNotIn(b"__CONTROL__", self.session.installed["feeds.lua"])
        with ExitStack() as stack:
            overview = stack.enter_context(eggs.EggFeed(self.root))
            worker = stack.enter_context(eggs.EggFeed(self.root))
            box = stack.enter_context(chests.ChestFeed(self.root))
            for cls in (catching.CatchFeed, world_map.MapLabels, home_idle.HomeLabels, skill_capture.Feed):
                item = cls(self.root)
                item.start()
                stack.callback(item.close)
            for item in (tricks.Feed(self.root), home_inventory.SnapshotReader(self.root),
                         home_inventory.SnapshotReader(self.root, worker=True)):
                stack.callback(item.close)
            self.assertEqual([p for p in self.mods.iterdir() if p.is_dir()], [self.session.folder])
            self.assertEqual(len(list(self.mods.glob("*/mod.ini"))), 1)
            self.assertEqual(box.file.parent.name, bridge.READER_ID)
            self.assertNotEqual(overview.file, worker.file)
            rows = worker.control.read_text().splitlines()
            self.assertCountEqual([r.split()[0] for r in rows],
                                  "egg egg chest catch labels homebuttons skills tricks stock workstock".split())
            self.assertTrue(all(len(r.split()) == 2 for r in rows))
            overview.close()
            self.assertIn(worker.token, worker.control.read_text())
            self.assertNotIn(overview.token, worker.control.read_text())
            self.session._check_reader(True)
        self.assertFalse(worker.control.exists())
        self.assertTrue(self.session.folder.exists())
        self.session.close()
        self.assertFalse(self.session.folder.exists())

    def test_session_restart_discards_abandoned_requests_without_removing_new_ones(self):
        self.session.connect()
        first = tricks.Feed(self.root)
        self.session.close()
        self.session.connect()
        second = tricks.Feed(self.root)
        self.addCleanup(second.close)
        second.file.parent.mkdir(exist_ok=True)
        second.file.write_text("new")
        first.close()
        self.assertEqual(second.file.read_text(), "new")
        self.assertIn(second.endpoint.token, second.endpoint.control.read_text())

    def test_only_exact_previous_scanner_is_retired(self):
        for kind, name, desc in (("egg", "奇波蛋识别", "只读大世界奇波蛋、交互提示与拾取结果"),
                                 ("chest", "野外宝箱识别", "只读野外宝箱与互动提示")):
            mod = "kibo." + kind + "scan"
            folder = self.mods / mod
            folder.mkdir()
            manifest = (f"[mod]\napi=azlua1\nid={mod}\nname={name}\nversion=0.1.0\n"
                        f"description={desc}\nentry=main.lua\nenabled=true\n")
            (folder / "mod.ini").write_bytes(manifest.encode())
            body = ("local output='" + "e"*32 + ".txt'\nlocal keep=1\nlocal script=[==[\n"
                    + bridge._scanner(kind) + "\n]==]\n"
                    + bridge._lua("skill_bridge").replace("kibo.skillscan", mod))
            (folder / "main.lua").write_bytes((body + ("-- modified" if kind == "chest" else "")).encode())
        self.session.connect()
        self.assertFalse((self.mods / "kibo.eggscan").exists())
        self.assertTrue((self.mods / "kibo.chestscan/mod.ini").exists())
        with chests.ChestFeed(self.root), eggs.EggFeed(self.root):
            self.assertTrue((self.mods / "kibo.chestscan/main.lua").read_bytes().endswith(b"-- modified"))

    def test_dont_replace_unknown_requests(self):
        control = bridge._control(self.root)
        control.parent.mkdir()
        control.write_text("unexpected")
        with self.assertRaises(ValueError):
            self.session.connect()
        self.assertEqual(control.read_text(), "unexpected")
        self.assertFalse(self.session.owned)
