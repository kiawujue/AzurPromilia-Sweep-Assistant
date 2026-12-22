"""Offline rotation storage checks. All file operations use temporary paths."""

import json
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import rotation as rot

CUSTOM = rot.Plan(
    (rot.Step(104001, "q", entry_only=True),),
    (rot.Step(107001, "attack", count=4, interval=0.5),),
    rot.End("cooldown", 108001),
    defend=True,
    counter_time=1.2,
    auto_break=False,
)


class RotationBookTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "rotation.json"
        self.default = rot.load_book(self.path)

    def test_missing_file_stays_missing(self):
        nested = self.root / "missing" / "rotation.json"
        self.assertEqual(self.default.active, "默认方案")
        self.assertEqual(self.default.plans, {"默认方案": rot.DEFAULT})
        self.assertEqual(rot.load(nested), rot.DEFAULT)
        self.assertEqual(rot.load_book(""), self.default)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_legacy_list_migrates_only_on_save(self):
        rows = [
            {"role": 104001, "action": "q"},
            {"role": 104001, "action": "wait", "delay": 0.5},
            {"role": 107001, "action": "repeat", "hold": 1.2},
        ]
        text = json.dumps(rows)
        self.path.write_text(text, encoding="utf8")
        book = rot.load_book(self.path)
        self.assertEqual(book.active, "默认方案")
        self.assertEqual(book.current.steps, (rot.Step(104001, "q", delay=0.75),))
        self.assertEqual(book.current.loop, (rot.Step(107001, "heavy", hold=1.2, delay=0.35),))
        self.assertEqual(book.current.end, rot.End("cooldown", 104001))
        self.assertEqual(self.path.read_text("utf8"), text)
        rot.save_book(book.add("备用", CUSTOM), self.path)
        self.assertEqual(rot.load_book(self.path).plans["默认方案"], book.current)

    def test_schema_two_preserves_custom_party_and_optional_settings(self):
        data = {"schema": 2, **asdict(CUSTOM)}
        del data["party"]  # Existing single-plan files predate explicit party slots.
        text = json.dumps(data)
        self.path.write_text(text, encoding="utf8")
        self.assertEqual(rot.load_book(self.path).plans, {"默认方案": CUSTOM})
        self.assertEqual(rot.load(self.path), CUSTOM)
        self.assertEqual(self.path.read_text("utf8"), text)
        del data["auto_break"]
        del data["break_time"]
        self.path.write_text(json.dumps(data), encoding="utf8")
        self.assertEqual(rot.load(self.path), replace(CUSTOM, auto_break=True))

    def test_party_slot_order_survives_save_without_changing_battle_requirements(self):
        plan = replace(CUSTOM, party=(107001, 108001, 104001), end=rot.End("timer", 3))
        book = self.default.add("手动编队", plan)
        rot.save_book(book, self.path)
        self.assertEqual(rot.load_book(self.path), book)
        self.assertEqual(rot.load(self.path).party, (107001, 108001, 104001))
        self.assertEqual(rot.required(rot.load(self.path)), [104001, 107001])
        rot.save(replace(plan, end=CUSTOM.end), self.path)
        self.assertEqual(rot.required(rot.load(self.path)), [104001, 107001, 108001])
        self.assertEqual(rot.load(self.path).party, plan.party)

    def test_party_rejects_invalid_slots(self):
        for party in ((1, 2, 3, 4), (2, 2), (0,), (-1,), (True,), ("1",), (1.0,), None):
            with self.subTest(party=party):
                self.assertRaises(ValueError, rot.validate, replace(CUSTOM, party=party))
                data = {"schema": 2, **asdict(CUSTOM), "party": party}
                self.path.write_text(json.dumps(data), encoding="utf8")
                self.assertRaises(ValueError, rot.load_book, self.path)

    def test_edits_are_independent_and_keep_order(self):
        added = self.default.add("  小队 A  ", CUSTOM)
        selected = added.add("待编队").select(" 小队 A ")
        renamed = selected.rename("  日常  ")
        updated = renamed.update(rot.DEFAULT)
        removed = updated.remove()
        self.assertEqual(self.default.plans, {"默认方案": rot.DEFAULT})
        self.assertEqual(added.active, "小队 A")
        self.assertEqual(list(added.plans), ["默认方案", "小队 A"])
        self.assertEqual(selected.current, CUSTOM)
        self.assertEqual(list(renamed.plans), ["默认方案", "日常", "待编队"])
        self.assertEqual(renamed.active, "日常")
        self.assertEqual(renamed.current, CUSTOM)
        self.assertEqual(updated.current, rot.DEFAULT)
        self.assertEqual(removed.active, "默认方案")
        self.assertEqual(removed.plans, {"默认方案": rot.DEFAULT, "待编队": None})
        self.assertIsNot(selected.plans, selected.select(selected.active).plans)

    def test_named_empty_plan_never_falls_back_to_another_party(self):
        empty = self.default.add("高等级", CUSTOM).add("新队伍", None)
        rot.save_book(empty, self.path)
        data = json.loads(self.path.read_text("utf8"))
        self.assertEqual(data["schema"], 3)
        self.assertEqual(data["active"], "新队伍")
        self.assertIsNone(data["plans"]["新队伍"])
        self.assertEqual(rot.load_book(self.path), empty)
        self.assertIsNone(empty.current)
        with self.assertRaisesRegex(ValueError, "请先在战斗方案中套用当前编队并保存方案"):
            rot.load(self.path)
        rot.save(rot.DEFAULT, self.path)
        self.assertEqual(rot.load_book(self.path), empty.update(rot.DEFAULT))
        self.assertEqual(rot.load(self.path), rot.DEFAULT)

    def test_save_changes_only_active_and_draft_is_separate(self):
        book = self.default.add("第二套", CUSTOM).add("待配置").select("第二套")
        rot.save_book(book, self.path)
        self.assertEqual(rot.load(self.path), CUSTOM)
        draft = self.root / "test-draft.json"
        changed = replace(CUSTOM, defend=False)
        rot.save(changed, draft)
        self.assertEqual(rot.load(draft), changed)
        self.assertEqual(rot.load_book(self.path), book)
        rot.save(changed, self.path)
        self.assertEqual(rot.load_book(self.path), book.update(changed))
        rot.save_book(book.select("默认方案"), self.path)
        self.assertEqual(rot.load(self.path), rot.DEFAULT)

    def test_names_and_selection(self):
        book = self.default.add("战斗 A", CUSTOM)
        for bad in (
            "",
            " ",
            "a" * 33,
            "\n名字",
            "名字\r",
            "A\nB",
            "A\u2028B",
            "A\0B",
            None,
        ):
            with self.subTest(name=bad):
                self.assertRaises(ValueError, book.add, bad, CUSTOM)
                self.assertRaises(ValueError, book.rename, bad)
        for duplicate in ("战斗 A", " 战斗 a ", "默认方案"):
            self.assertRaises(ValueError, book.add, duplicate)
        self.assertRaises(ValueError, book.rename, " 默认方案 ")
        self.assertRaises(ValueError, book.select, "不存在")
        self.assertRaises(ValueError, self.default.remove)
        self.assertEqual(book.rename("战斗 a").active, "战斗 a")
        self.assertEqual(book.rename(" 字" + "名" * 31 + " ").active, "字" + "名" * 31)

    def test_invalid_updates_do_not_change_saved_plan(self):
        rot.save(CUSTOM, self.path)
        before = self.path.read_bytes()
        self.assertRaises(ValueError, rot.save_book, None, self.path)
        for bad in (
            None,
            replace(CUSTOM, steps=None),
            replace(CUSTOM, loop=()),
            replace(CUSTOM, end=None),
            replace(CUSTOM, counter_time=float("nan")),
            replace(CUSTOM, break_time=float("nan")),
            replace(CUSTOM, break_time=-0.5),
        ):
            self.assertRaises(ValueError, self.default.update, bad)
            self.assertRaises(ValueError, rot.save, bad, self.path)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_corrupt_files_cannot_be_overwritten_by_default_or_draft(self):
        invalid = [
            b"",
            b"\xff",
            b"{",
            b"[{}]",
            b'{"schema":2,"steps":[],"loop":[]}',
            b'{"schema":4}',
            b'{"schema":3,"active":"x","plans":{}}',
            b'{"schema":3,"active":"x","plans":{"y":null}}',
            b'{"schema":3,"active":"x","plans":{"x":null,"x":null}}',
            b'{"schema":3,"active":"x","plans":{"x":null," X ":null}}',
            b'{"schema":3,"active":"x","plans":{"x":null,"y":{}}}',
        ]
        for blob in invalid:
            with self.subTest(blob=blob):
                self.path.write_bytes(blob)
                self.assertRaises(ValueError, rot.load_book, self.path)
                self.assertRaises(ValueError, rot.save, CUSTOM, self.path)
                self.assertRaises(ValueError, rot.save_book, self.default, self.path)
                self.assertEqual(self.path.read_bytes(), blob)

    def test_failed_replace_keeps_previous_file_and_removes_temporary(self):
        rot.save_book(self.default, self.path)
        before = self.path.read_bytes()
        with patch.object(Path, "replace", side_effect=PermissionError("文件正在使用")):
            self.assertRaises(PermissionError, rot.save_book, self.default.add("新队"), self.path)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.root.iterdir()), [self.path])
