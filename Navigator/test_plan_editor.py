"""Exercise plan management with temporary settings and a simulated party."""

import json
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton, QWidget

import rotation as rot
from editor import HERO_DIR, PORTRAITS, Editor, avatar
from test_combat import CLASSIC, state


class SystemPlanTests(TestCase):
    def test_fresh_profile_has_one_scrollable_sequence_and_preserves_loop(self):
        q = QApplication.instance() or QApplication([])
        path = Path(self.enterContext(TemporaryDirectory())) / "rotation.json"
        editor = Editor(None, state(), path)
        self.addCleanup(editor.close)
        editor.setAttribute(Qt.WA_DontShowOnScreen)
        editor.resize(1000, 560)
        editor.show()
        q.processEvents()
        plan = editor.plan()
        self.assertEqual(plan, rot.load(path))
        self.assertFalse(path.exists())
        self.assertEqual([s.action for s in plan.steps], ["heavy", "q", "e", "q", "e", "q", "r", "e"])
        self.assertEqual(plan.steps[0], rot.Step(rot.METSA, "heavy", 1.75, 0))
        self.assertEqual([s.action for s in plan.loop], ["q", "r", "e", "heavy"])
        self.assertEqual(plan.loop[-1], rot.Step(rot.XIAOYU, "heavy", 1.3, 0))
        self.assertEqual(plan.end, rot.End("cooldown", rot.METSA))
        self.assertEqual((plan.defend, plan.counter_time, plan.mount_mode), (True, 1.2, "repeat"))
        self.assertEqual(editor.step_count.text(), "12 步")
        self.assertEqual(editor.loop.numbers[0].text(), "09")
        self.assertIs(editor.main.parentWidget(), editor.loop.parentWidget())
        self.assertEqual(editor.loop_start.y(), editor.main.height())
        self.assertGreater(editor.sequence_scroll.verticalScrollBar().maximum(), 0)
        self.assertEqual(editor.loop.verticalScrollBar().maximum(), 0)
        editor.loop.selectRow(editor.loop.rows[1])
        self.assertFalse(editor.main.selectedIndexes())
        editor.main.move_up.click()
        self.assertEqual(editor.plan().loop[0], plan.loop[1])
        self.assertEqual(editor.plan().steps, plan.steps)
        editor.main.insert(0)
        self.assertEqual(editor.loop.numbers[0].text(), "10")
        editor.reset_button.click()
        self.assertEqual(editor.plan(), plan)


class PlanEditorTests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(rot, "DEFAULT", CLASSIC))
        self.q = QApplication.instance() or QApplication([])
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder) / "rotation.json"
        data = {"schema": 2, **asdict(rot.DEFAULT)}
        del data["party"]
        del data["mount_mode"]
        self.legacy = json.dumps(data)
        self.path.write_text(self.legacy, encoding="utf8")
        self.question = self.enterContext(
            patch.object(QMessageBox, "question", return_value=QMessageBox.Cancel)
        )
        self.warning = self.enterContext(patch.object(QMessageBox, "warning"))
        self.order = (110002, 110003, 110001)
        self.e = self.open_editor()

    def open_editor(self):
        e = Editor(None, state(self.order), self.path)
        e.setAttribute(Qt.WA_DontShowOnScreen)
        e.show()
        self.q.processEvents()
        self.addCleanup(e.close)
        return e

    def click_named(self, control, name):
        with patch.object(self.e, "ask_name", return_value=name):
            control.click()

    def test_save_tracks_actual_changes_including_rebuilt_controls(self):
        e = self.e
        self.assertFalse(e.save_button.isEnabled())
        e.defend.toggle()
        self.assertTrue(e.save_button.isEnabled())
        e.defend.toggle()
        self.assertFalse(e.save_button.isEnabled())
        delay = e.main.fields[e.main.rows[0]][4]
        old = delay.value()
        delay.setValue(old + 0.1)
        self.assertTrue(e.save_button.isEnabled())
        delay.setValue(old)
        self.assertFalse(e.save_button.isEnabled())
        e.loop.insert(0)
        self.assertTrue(e.save_button.isEnabled())
        e.reject()
        self.assertFalse(e.save_button.isEnabled())
        e.mount_mode.setCurrentIndex(1 - e.mount_mode.currentIndex())
        self.assertTrue(e.save_button.isEnabled())
        e.save_button.click()
        self.assertTrue(e.save_button.isEnabled())
        self.question.return_value = QMessageBox.Yes
        e.save_button.click()
        self.assertFalse(e.save_button.isEnabled())
        e.set_frame(state(self.order))
        self.assertFalse(e.save_button.isEnabled())

    def test_exchange_only_current_plan_and_preserve_existing_names(self):
        e = self.e
        target = str(self.path.with_name("export.json"))
        self.click_named(e.copy_plan, "飞行")
        e.defend.toggle()
        draft = e.plan()
        with patch("editor.QFileDialog.getSaveFileName", return_value=(target, "")):
            e.export_button.click()
        self.assertEqual(rot.load_book(target).plans, {"飞行": draft})
        previous = rot.load_book(self.path)
        with patch("editor.QFileDialog.getOpenFileName", return_value=(target, "")):
            e.import_button.click()
            self.assertEqual(rot.load_book(self.path), previous)
            self.question.return_value = QMessageBox.Discard
            e.import_button.click()
        self.assertEqual(rot.load_book(self.path), previous.add("飞行 (2)", draft))
        self.assertEqual(e.plan(), draft)
        self.warning.assert_not_called()

    def test_remap_requires_confirmation_but_slot_order_does_not(self):
        e = self.e
        original = e.plan()
        self.question.return_value = QMessageBox.No
        e.apply_button.click()
        self.question.assert_called_once()
        self.assertEqual(e.plan(), original)
        self.question.reset_mock()
        e.set_frame(state((rot.XIAOYU, rot.METSA, rot.MAPLE)))
        e.apply_button.click()
        self.question.assert_not_called()
        self.assertEqual(e.plan().steps, original.steps)

    def plus(self, table, index):
        pane = table.cellWidget(table.rows[index] if table.rows else 0, 0)
        add = pane.findChild(QPushButton, "addStep")
        self.assertEqual(add.text(), "+")
        self.assertTrue(add.isVisible())
        return add

    def test_plus_at_every_role_boundary_inherits_clicked_role_not_selection(self):
        e = self.e
        e.resize(1000, 520)
        self.q.processEvents()
        self.assertFalse(any("插入动作" in b.text() for b in e.findChildren(QPushButton)))
        for table in (e.main, e.loop):
            original = table.steps()
            for i, step in enumerate(original):
                add = self.plus(table, i)
                line = table.cellWidget(table.rows[i], 0).findChild(QWidget, "step")
                if i + 1 == len(original) or original[i + 1].role != step.role:
                    self.assertGreater(add.y(), line.geometry().bottom())
            table.selectRow(table.rows[0])
            target = 4 if table is e.main else 0
            self.plus(table, target).click()
            self.q.processEvents()
            expected = original.copy()
            expected.insert(target + 1, rot.Step(original[target].role, "q"))
            self.assertEqual(table.steps(), expected)
            self.assertEqual(table.index(), target + 1)
        self.assertEqual(self.path.read_text("utf8"), self.legacy)

    def test_inline_plus_copy_and_delete_are_bound_to_their_own_step(self):
        e = self.e
        table = e.main
        table.delays[1].setValue(0.72)
        table.entry_checks[1].setChecked(True)
        start = table.steps()
        table.selectRow(table.rows[-1])
        self.plus(table, 1).click()
        inserted = start.copy()
        inserted.insert(2, rot.Step(start[1].role, "q"))
        self.assertEqual(table.steps(), inserted)
        self.assertEqual(table.index(), 2)

        def click_at(i, hint):
            table.selectRow(table.rows[0])
            pane = table.cellWidget(table.rows[i], 0)
            next(b for b in pane.findChildren(QPushButton) if b.toolTip() == hint).click()

        click_at(1, "复制这一步")
        self.assertEqual(table.steps(), inserted[:2] + inserted[1:])
        click_at(2, "删除这一步")
        click_at(2, "删除这一步")
        self.assertEqual(table.steps(), start)
        self.assertTrue(table.entry_checks[1].isChecked())
        self.assertEqual(table.delays[1].value(), 0.72)

    def test_add_from_empty_main_and_loop_and_save(self):
        e = self.e
        self.click_named(e.add_plan, "新编队")
        self.assertFalse(e.party_grid.isVisible())
        e.empty_apply.click()
        self.q.processEvents()
        self.assertTrue(e.party_grid.isVisible())
        self.assertEqual(len(e.roles), len(self.order))
        self.assertFalse(e.main.steps())
        self.plus(e.main, 0).click()
        self.assertEqual(e.plan().steps, (rot.Step(self.order[0], "q"),))
        e.loop_role.setCurrentIndex(1)
        e.loop.remove()
        self.assertFalse(e.loop.steps())
        self.plus(e.loop, 0).click()
        self.assertEqual(e.plan().loop, (rot.Step(self.order[1], "q"),))
        self.assertTrue(e.commit())
        self.assertEqual(rot.load(self.path), e.plan())

    def test_drag_without_a_long_press_and_move_arrows(self):
        table = self.e.main
        table.selectRow(table.rows[0])
        self.assertFalse(table.move_up.isEnabled())
        start = table.steps()
        pane = table.cellWidget(table.rows[0], 0)
        QTest.mousePress(pane, Qt.LeftButton, pos=QPoint(20, 12))
        QTest.mouseMove(pane, QPoint(20, 79))
        self.assertEqual(table.drag_idx, 0)
        QTest.mouseRelease(pane, Qt.LeftButton, pos=QPoint(20, 79))
        self.assertEqual(table.steps()[1], start[0])
        self.assertTrue(table.move_up.isEnabled())
        table.move_up.click()
        self.assertEqual(table.steps(), start)
        self.assertFalse(table.move_up.isEnabled())

    def test_live_slot_badges_update_without_replacing_draft(self):
        e = self.e
        e.set_frame(state((rot.XIAOYU, rot.METSA, rot.MAPLE)))
        e.populate(replace(rot.DEFAULT, steps=rot.DEFAULT.steps[:3]))
        e.main.fields[1][4].setValue(2.45)
        draft = e.plan()
        label, role = e.main.transition_titles[0]
        self.assertEqual(role, rot.METSA)
        self.assertIn("(2)", label.text())
        e.set_frame(state((rot.METSA, rot.MAPLE, rot.XIAOYU)))
        self.assertIn("(1)", label.text())
        self.assertIn("(3)", e.transition.text())
        self.assertEqual(e.plan(), draft)
        self.assertEqual(self.path.read_text("utf8"), self.legacy)

    def test_repeated_role_footer_and_loop_keep_independent_delays(self):
        e = self.e
        original = replace(
            rot.DEFAULT,
            steps=(
                rot.Step(rot.METSA, "q", switch_delay=1.2),
                rot.Step(rot.MAPLE, "e", switch_delay=1.8),
                rot.Step(rot.METSA, "r", switch_delay=2.1, entry_only=True),
            ),
            loop=(rot.Step(rot.XIAOYU, "attack", switch_delay=1.4, entry_only=True),),
        )
        e.populate(original)
        self.plus(e.main, 0).click()
        self.plus(e.main, 3).click()
        self.plus(e.loop, 0).click()
        added = rot.Step(rot.METSA, "q")
        self.assertEqual(
            e.plan().steps,
            (original.steps[0], added, original.steps[1], original.steps[2], added),
        )
        self.assertEqual(e.plan().loop, original.loop + (rot.Step(rot.XIAOYU, "q"),))

    def test_ship_every_wiki_face_and_name_without_slot_placeholders(self):
        self.question.return_value = QMessageBox.Yes
        self.assertEqual(len(PORTRAITS), 24)
        roles = tuple(PORTRAITS)
        for i in range(0, len(roles), 3):
            batch = roles[i : i + 3]
            self.e.set_frame(state(batch))
            self.e.apply_button.click()
            for slot, role in enumerate(batch, 1):
                with self.subTest(role=role):
                    source = QImage(str(HERO_DIR / f"{role}.webp"))
                    self.assertFalse(source.isNull())
                    name, (x, y, side) = PORTRAITS[role]
                    self.assertTrue(name)
                    self.assertGreater(side, 0)
                    self.assertTrue(0 <= x <= source.width() - side)
                    self.assertTrue(0 <= y <= source.height() - side)
                    tile, image, label = self.e.portraits[slot - 1]
                    self.assertTrue(tile.isVisible())
                    self.assertEqual(label.text(), name)
                    self.assertEqual(image.pixmap().toImage(), avatar(role, 50, slot).toImage())
                    self.assertNotEqual(image.pixmap().toImage(), avatar(0, 50, slot).toImage())
                    index = self.e.loop_role.findData(role)
                    self.assertEqual(self.e.loop_role.itemText(index), name)
                    self.assertFalse(self.e.loop_role.itemIcon(index).isNull())
        self.assertEqual(self.path.read_text("utf8"), self.legacy)

    def test_shalle_team_order_on_new_plan_and_when_connection_pauses(self):
        e = self.e
        self.click_named(e.add_plan, "夏儿队")
        party = (109002, 107003, 108002)
        f = state(party)
        e.set_frame(replace(f, team=f.team[::-1]))
        self.assertFalse(e.party_grid.isVisible())
        e.empty_apply.click()
        self.q.processEvents()
        names = ["夏儿", "阿比", "璐璐卡"]
        self.assertEqual([label.text() for _, _, label in e.portraits], names)
        self.assertEqual(e.loop_role.currentText(), "夏儿")
        self.assertEqual(e.partner.currentText(), "阿比")
        self.assertEqual(e.plan().party, party)
        self.plus(e.main, 0).click()
        role = e.main.fields[e.main.rows[0]][0]
        self.assertEqual([role.itemText(i) for i in range(role.count())], names)
        self.assertTrue(e.commit())
        e.set_frame(None)
        self.assertTrue(e.party_grid.isVisible())
        self.assertEqual(e.party_title.text(), "方案编队")
        self.assertFalse(e.apply_button.isEnabled())
        self.assertEqual([label.text() for _, _, label in e.portraits], names)
        saved = e.draft()
        e.set_frame(state(party[::-1]))
        self.assertEqual(e.party_title.text(), "当前编队")
        self.assertEqual([label.text() for _, _, label in e.portraits], names[::-1])
        self.assertEqual(e.draft(), saved)

    def test_reordered_party_keeps_actions_entry_delays_and_synergy_target(self):
        e = self.e
        plan = rot.Plan(
            (
                rot.Step(rot.METSA, "q", switch_delay=0.11),
                rot.Step(rot.XIAOYU, "e", switch_delay=0.75, entry_only=True),
                rot.Step(rot.MAPLE, "r", switch_delay=0.25),
                rot.Step(rot.METSA, "attack", count=3, switch_delay=0.42, entry_only=True),
            ),
            (rot.Step(rot.XIAOYU, "heavy", switch_delay=1.35, entry_only=True),),
            rot.End("cooldown", rot.METSA),
        )
        e.populate(plan)
        original = (rot.XIAOYU, rot.METSA, rot.MAPLE)
        swapped = (rot.METSA, rot.XIAOYU, rot.MAPLE)
        for order in (original, original, swapped, original):
            e.set_frame(state(order))
            e.apply_button.click()
            self.assertEqual(e.plan(), replace(plan, party=order))
            self.assertEqual(tuple(e.roles), order)
            self.assertEqual(e.loop_role.currentData(), rot.XIAOYU)
            self.assertEqual(e.partner.currentData(), rot.METSA)
            self.assertIn(f"({order.index(rot.METSA) + 1})", e.switch_text(rot.METSA))
        self.assertEqual(self.path.read_text("utf8"), self.legacy)
        self.question.return_value = QMessageBox.Yes
        e.save_button.click()
        self.assertEqual(rot.load(self.path), replace(plan, party=original))

    def test_saved_slots_assign_replacements_even_when_first_action_uses_third_slot(self):
        self.question.return_value = QMessageBox.Yes
        plan = rot.Plan(
            (rot.Step(rot.METSA, "q", switch_delay=0.33, entry_only=True),),
            (rot.Step(rot.XIAOYU, "e", switch_delay=1.25),),
            rot.End("cooldown", rot.MAPLE),
            party=(rot.XIAOYU, rot.MAPLE, rot.METSA),
        )
        self.e.populate(plan)
        self.e.apply_button.click()
        first, second, third = self.order
        self.assertEqual(
            self.e.plan(),
            replace(
                plan,
                steps=(replace(plan.steps[0], role=third),),
                loop=(replace(plan.loop[0], role=first),),
                end=rot.End("cooldown", second),
                party=self.order,
            ),
        )
        self.assertEqual(self.path.read_text("utf8"), self.legacy)

    def test_partial_party_reserves_moved_role_used_only_for_synergy(self):
        self.question.return_value = QMessageBox.Yes
        order = (rot.METSA, 110003, 110001)
        plan = rot.Plan(
            (rot.Step(rot.MAPLE, "q"),),
            (rot.Step(rot.XIAOYU, "e", switch_delay=0.75, entry_only=True),),
            rot.End("cooldown", rot.METSA),
            party=(rot.XIAOYU, rot.METSA, rot.MAPLE),
        )
        self.e.populate(plan)
        self.e.set_frame(state(order))
        self.e.apply_button.click()
        self.assertEqual(
            self.e.plan(),
            replace(
                plan,
                steps=(replace(plan.steps[0], role=order[2]),),
                loop=(replace(plan.loop[0], role=order[1]),),
                party=order,
            ),
        )
        self.assertEqual(self.path.read_text("utf8"), self.legacy)

    def test_legacy_party_only_fills_unmatched_roles_in_action_order(self):
        self.question.return_value = QMessageBox.Yes
        order = (rot.XIAOYU, 110003, 110001)
        self.e.set_frame(state(order))
        self.e.apply_button.click()
        plan = self.e.plan()
        self.assertEqual(rot.required(plan), [110003, 110001, rot.XIAOYU])
        self.assertEqual(plan.loop, rot.DEFAULT.loop)
        self.assertEqual(plan.end, rot.End("cooldown", 110003))
        self.assertEqual(self.path.read_text("utf8"), self.legacy)

    def test_add_blank_then_apply_save_and_switch(self):
        e = self.e
        self.assertEqual(self.path.read_text("utf8"), self.legacy)
        self.assertEqual(e.plan(), rot.DEFAULT)
        self.click_named(e.add_plan, "低伤捕捉")
        self.assertEqual(e.selector.currentText(), "低伤捕捉")
        self.assertTrue(e.empty.isVisible())
        self.assertFalse(e.content.isVisible())
        e.set_frame(None)
        self.assertFalse(e.apply_button.isEnabled())
        e.set_frame(state(self.order))
        self.assertEqual(e.party_label.text(), "等待套用编队")
        self.assertFalse(e.roles)
        self.assertEqual(e.loop_role.count(), 0)
        self.assertFalse(e.test_button.isEnabled())
        self.assertFalse(e.save_button.isEnabled())
        with self.assertRaisesRegex(ValueError, "套用当前编队"):
            rot.load(self.path)
        e.apply_button.click()
        self.assertTrue(e.content.isVisible())
        self.assertEqual(tuple(e.roles), self.order)
        self.assertEqual(e.plan().loop, (rot.Step(self.order[0], "attack"),))
        e.defend.setChecked(True)
        e.save_button.click()
        self.assertTrue(rot.load(self.path).defend)
        self.assertEqual(rot.load_book(self.path).plans[rot.DEFAULT_NAME], rot.DEFAULT)
        e.selector.setCurrentIndex(0)
        self.assertEqual(e.plan(), rot.DEFAULT)
        e.selector.setCurrentIndex(1)
        other = self.open_editor()
        self.assertEqual(tuple(other.roles), self.order)
        self.assertEqual(other.plan(), rot.load(self.path))
        other.reset_button.click()
        self.assertEqual(tuple(other.roles), self.order)
        self.question.assert_not_called()
        self.warning.assert_not_called()

    def test_mount_mode_is_saved_per_plan(self):
        e = self.e
        self.assertEqual(e.mount_mode.currentText(), "长按空格")
        e.mount_mode.setCurrentText("连续按空格")
        self.assertEqual(rot.load(self.path).mount_mode, "hold")
        self.click_named(e.copy_plan, "连按")
        self.assertEqual(rot.load(self.path).mount_mode, "repeat")
        other = self.open_editor()
        self.assertEqual(other.mount_mode.currentText(), "连续按空格")
        other.selector.setCurrentIndex(0)
        self.assertEqual(other.mount_mode.currentText(), "长按空格")
        other.selector.setCurrentIndex(1)
        self.assertEqual(other.plan().mount_mode, "repeat")
        self.warning.assert_not_called()

    def test_save_as_rename_and_delete(self):
        e = self.e
        self.assertFalse(e.delete_button.isEnabled())
        e.defend.setChecked(True)
        self.click_named(e.copy_plan, "A")
        e.auto_break.setChecked(False)
        self.click_named(e.rename_button, "B")
        self.assertEqual(e.book.active, "B")
        self.assertFalse(e.plan().auto_break)
        self.assertTrue(rot.load(self.path).auto_break)
        self.click_named(e.add_plan, "b")
        self.warning.assert_called_once()
        self.assertEqual(e.selector.count(), 2)
        self.click_named(e.rename_button, rot.DEFAULT_NAME)
        self.assertEqual(self.warning.call_count, 2)
        self.assertEqual(e.book.active, "B")
        e.delete_button.click()
        self.assertEqual(e.book.active, "B")
        self.question.return_value = QMessageBox.Yes
        e.delete_button.click()
        self.assertEqual(e.selector.count(), 1)
        self.assertFalse(e.delete_button.isEnabled())
        self.assertEqual(rot.load(self.path), rot.DEFAULT)

    def test_save_overwrite_requires_confirmation(self):
        e = self.e
        e.defend.setChecked(True)
        self.assertFalse(e.commit())
        self.question.assert_called_once()
        self.assertEqual(self.path.read_text("utf8"), self.legacy)
        self.question.return_value = QMessageBox.Yes
        self.assertTrue(e.commit())
        self.assertTrue(rot.load(self.path).defend)
        self.click_named(e.copy_plan, "备用")
        e.defend.setChecked(False)
        self.question.return_value = QMessageBox.No
        self.click_named(e.copy_plan, rot.DEFAULT_NAME)
        self.assertEqual(e.book.active, "备用")
        self.assertTrue(rot.load_book(self.path).plans[rot.DEFAULT_NAME].defend)
        self.question.return_value = QMessageBox.Yes
        self.click_named(e.copy_plan, rot.DEFAULT_NAME)
        self.assertEqual(e.book.active, rot.DEFAULT_NAME)
        self.assertFalse(rot.load(self.path).defend)
        self.assertTrue(e.book.plans["备用"].defend)

    def test_dirty_switch_cancel_save_discard(self):
        e = self.e
        self.click_named(e.add_plan, "2")
        e.apply_button.click()
        e.selector.setCurrentIndex(0)
        self.assertEqual(e.selector.currentText(), "2")
        self.assertIsNone(rot.load_book(self.path).current)
        self.question.return_value = QMessageBox.Save
        e.selector.setCurrentIndex(0)
        self.assertEqual(rot.load_book(self.path).plans["2"].party, self.order)
        e.defend.setChecked(True)
        self.question.return_value = QMessageBox.Discard
        e.selector.setCurrentIndex(1)
        self.assertEqual(rot.load_book(self.path).plans[rot.DEFAULT_NAME], rot.DEFAULT)

    def test_save_failed_keeps_active_plan_and_draft(self):
        e = self.e
        self.click_named(e.add_plan, "二")
        e.apply_button.click()
        self.question.return_value = QMessageBox.Save
        with patch("rotation.save_book", side_effect=OSError("disk full")):
            e.selector.setCurrentIndex(0)
        self.warning.assert_called_once()
        self.assertEqual(e.selector.currentText(), "二")
        self.assertTrue(e.configured)
        self.assertIsNone(rot.load_book(self.path).current)
        self.assertEqual(e.plan().party, self.order)

    def test_external_changes_not_overwritten(self):
        e = self.e
        rot.save_book(e.book.add("外部"), self.path)
        self.click_named(e.add_plan, "本地")
        self.warning.assert_called_once()
        self.assertEqual(e.book.active, rot.DEFAULT_NAME)
        self.assertEqual(rot.load_book(self.path).active, "外部")
        e.reject()
        self.assertEqual(e.book.active, "外部")
        self.assertFalse(e.configured)
