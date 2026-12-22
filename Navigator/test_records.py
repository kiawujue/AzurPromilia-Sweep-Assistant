"""Offline tests for saved map observations. Never read the live history."""

import json
import time
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from model import Frame, Spot
from records import History

NOW = 1700000000


class HistoryTests(TestCase):
    def setUp(self):
        self.file = Path(self.enterContext(TemporaryDirectory())) / "refresh.json"
        self.frame = Frame(
            15,
            100,
            1,
            2,
            3,
            1920,
            1080,
            "play",
            groups_ready=True,
            groups={8: (42, "11", "C")},
            born={8: (1, 2.0, 3)},
            rarities={8: "24"},
        )
        self.spot = Spot(
            100,
            500206,
            "驮驮龙",
            "固定",
            1,
            1,
            2,
            3,
            object_id=8,
            group_id=42,
            capacity=2,
        )

    def load(self, data):
        self.file.write_text(json.dumps(data), "utf8")
        return History(self.file)

    def test_old_and_new_entries_stay_in_their_world(self):
        data = {
            "100/8": [NOW, 42, "11", "C", []],
            "101/8": [NOW, 42, "00", "L", [0, 1, 2], "??"],
            "100/9": [NOW, 43, "1", "L", [], "2"],
        }
        history = self.load(data)
        frames = history.frames()
        self.assertEqual(set(frames), {100, 101})
        for w, f in frames.items():
            self.assertEqual((f.world, f.mode, f.seq, f.groups_ready), (w, "play", 0, True))
            self.assertFalse(f.nodes or f.monsters or f.team)
        self.assertEqual(frames[100].groups, {8: (42, "11", "C"), 9: (43, "1", "L")})
        self.assertEqual(frames[100].rarities, {9: "2"})
        self.assertEqual(frames[101].groups, {8: (42, "00", "L")})
        self.assertEqual(frames[101].born, {8: (0, 1, 2)})
        self.assertEqual(
            history.stamp(100, 8), time.strftime("%m-%d %H:%M:%S", time.localtime(NOW))
        )
        self.assertEqual(history.stamp(101, 9), "")
        self.assertIn("已刷新  1/1", history.previous(self.spot))
        self.assertIn("未刷新  0/1", history.previous(replace(self.spot, world=101)))
        frames[100].groups.clear()
        self.assertEqual(len(history.frames()[100].groups), 2)
        self.assertEqual(json.loads(self.file.read_text("utf8")), data)

    def test_only_new_play_frames_can_update_records(self):
        data = {"100/8": [NOW, 42, "00", "C", []]}
        history = self.load(data)
        for f in (
            None,
            history.frames()[100],
            replace(self.frame, mode="map"),
            replace(self.frame, mode="busy"),
            replace(self.frame, scene=101),
            replace(self.frame, world=999),
            replace(self.frame, groups_ready=False),
            replace(self.frame, groups={8: (42, "?1", "C")}),
            replace(self.frame, born={8: (1, 2, float("inf"))}),
        ):
            history.observe(f)
            self.assertEqual(history.entries, data)
        history.observe(replace(self.frame, scene=100))
        history.observe(replace(self.frame, world=101, groups={8: (77, "01", "L")}))
        frames = History(self.file).frames()
        self.assertEqual(frames[100].groups[8], (42, "11", "C"))
        self.assertEqual(frames[101].groups[8], (77, "01", "L"))
        self.assertEqual(frames[100].rarities, {8: "24"})

    def test_sparse_fields_retain_rarity_only_for_same_group_mask_and_position(self):
        history = History(self.file)
        history.observe(self.frame)
        history = History(self.file)
        history.observe(replace(self.frame, groups={8: (42, "11", "L")}, rarities={}))
        self.assertEqual(history.frames()[100].rarities, {8: "24"})
        history.observe(replace(self.frame, rarities={8: "?1"}))
        self.assertEqual(History(self.file).frames()[100].rarities, {8: "21"})
        for changed in (
            replace(self.frame, groups={8: (99, "11", "C")}),
            replace(self.frame, groups={8: (42, "10", "C")}),
            replace(self.frame, born={8: (4, 5, 6)}),
            replace(self.frame, born={}),
        ):
            history.observe(self.frame)
            history.observe(replace(changed, rarities={}))
            self.assertEqual(History(self.file).frames()[100].rarities, {})

    def test_bad_records_do_not_hide_valid_neighbors(self):
        row = [NOW, 42, "11", "C", [], "02"]
        data = {key: row for key in ("200/1", "101/-7", "100/0", "100/a", "101/2/3", "x", "100/8")}
        invalid = (
            None,
            [],
            row[:4],
            [*row, 0],
            *([t, *row[1:]] for t in (None, -1, 0, 10**50, float("nan"), "123", True)),
            *([NOW, gid, *row[2:]] for gid in (-2, 0, True, "1", 1.5)),
            *([*row[:2], mask, "C", []] for mask in ("", "?", "?1", "2", None, 11)),
            [*row[:3], "X", []],
            *(
                [*row[:4], xyz]
                for xyz in (
                    None,
                    [0],
                    [0, 1, False],
                    [0, 1, float("inf")],
                    [1, 2, 10**500],
                )
            ),
            *([*row[:5], codes] for codes in ("0", "00X", "66", 12)),
        )
        data.update({f"100/{i}": bad for i, bad in enumerate(invalid, 10)})
        history = self.load(data)
        self.assertEqual(history.entries, {"100/8": row})
        self.assertEqual(history.frames()[100].groups, {8: (42, "11", "C")})
        self.assertEqual(history.stamp(100, 10), "")
        self.assertEqual(history.stamp(200, 1), "")

    def test_history_only_holds_confirmed_live_rarity_against_remote_zeros(self):
        history = History(self.file)
        live = replace(self.frame, groups={8: (42, "11", "L")})
        remote = replace(self.frame, rarities={8: "00"})
        history.observe(self.frame)
        history.observe(remote)
        self.assertEqual(history.frames()[100].rarities[8], "00")
        history.observe(live)
        history.observe(remote)
        history.observe(remote)
        self.assertEqual(History(self.file).frames()[100].rarities[8], "24")
        self.assertEqual(history.entries["100/8"][3], "C")
        # Loading a prior run never restores the authority to override zeros.
        reopened = History(self.file)
        reopened.observe(remote)
        self.assertEqual(reopened.frames()[100].rarities[8], "00")
        history.observe(replace(remote, rarities={8: "30"}))
        self.assertEqual(history.frames()[100].rarities[8], "34")
        history.observe(remote)
        self.assertEqual(history.frames()[100].rarities[8], "04")
        history.observe(replace(live, rarities={8: "00"}))
        history.observe(remote)
        self.assertEqual(history.frames()[100].rarities[8], "00")

    def test_live_evidence_expires_on_respawn_relocation_new_group_or_session(self):
        live = replace(self.frame, groups={8: (42, "11", "L")}, motion_ms=8000)
        remote = replace(self.frame, rarities={8: "00"})
        for changed in (
            replace(remote, groups={8: (42, "00", "C")}, rarities={}),
            replace(remote, groups={8: (77, "11", "C")}),
            replace(remote, born={8: (10, 11, 12)}),
            replace(remote, born={}),
            replace(remote, world=101),
            replace(remote, seq=1),
            replace(remote, motion_ms=100),
        ):
            with self.subTest(changed=changed):
                history = History()
                history.observe(live)
                history.observe(changed)
                self.assertEqual(
                    history.frames()[changed.world].rarities.get(8), changed.rarities.get(8)
                )
                history.observe(remote)
                self.assertEqual(history.frames()[100].rarities[8], "00")

    def test_invalid_document_never_looks_like_a_completed_scan(self):
        for text in ("{", "null", "[]"):
            self.file.write_text(text, "utf8")
            history = History(self.file)
            self.assertTrue(history.error)
            self.assertEqual(history.frames(), {})
            self.assertEqual(history.stamp(100, 8), "")
            self.assertEqual(history.previous(self.spot), "")
            self.assertEqual(self.file.read_text("utf8"), text)
