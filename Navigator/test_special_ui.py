"""Global capture is independent of per-family rows, including on a fresh install."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialogButtonBox,
    QLabel,
    QPushButton,
    QScrollArea,
    QWidget,
)

import catch_rules as rules
from catch_page import Cards, CatchPage, Targets, TaskRulePicker
from scaled_window import ScaledWindow


class SpecialCapturePageTests(TestCase):
    def setUp(self):
        self.qt = QApplication.instance() or QApplication([])
        self.path = Path(self.enterContext(TemporaryDirectory())) / "rules.json"

    def page(self):
        page = CatchPage(path=self.path)
        page.setAttribute(Qt.WA_DontShowOnScreen)
        page.resize(982, 500)
        page.show()
        self.qt.processEvents()

        def dispose():
            page.close()
            page.deleteLater()
            self.qt.sendPostedEvents(None, QEvent.DeferredDelete)

        self.addCleanup(dispose)
        return page

    def test_task_preview_shows_read_only_targets_cards_and_live_rainbow_stock(self):
        targets = tuple((rules.MIMIC, k) for k in range(1, 6))
        rule = rules.Rule(targets, (rules.FLAWLESS,), rainbow=True, name="特殊宝箱怪")
        normal = rules.Rule(((500206, 0),), enabled=True)
        rows = rules.Rules([rule, normal], any_special=True)
        stock = {rules.FLAWLESS: 2, rules.RAINBOW: 4}
        dialog = TaskRulePicker(None, rows, [], stock_source=lambda: stock)
        self.addCleanup(dialog.close)
        self.addCleanup(dialog.deleteLater)
        grid = dialog.grid
        self.assertEqual([grid.horizontalHeaderItem(i).text() for i in (1, 2, 3)],
                         ["规则名称与目标", "星结卡优先级", "幻彩抓闪光"])
        self.assertFalse(grid.findChildren(QPushButton))
        for col in (1, 2):
            labels = grid.cellWidget(0, col).findChildren(QLabel)
            self.assertEqual(sum(not w.pixmap().isNull() for w in labels), 1)
        def texts(col):
            return [w.text() for w in grid.cellWidget(0, col).findChildren(QLabel)]
        self.assertIn("特殊宝箱怪", texts(1))
        self.assertIn("宝箱怪 · 特殊", texts(1))
        self.assertIn("纯闪光用幻彩卡", texts(2))
        self.assertIn("其他特殊 · 先用无瑕卡", texts(2))
        self.assertIn("剩余 4 张", texts(3))
        for i in range(2):
            preview = grid.cellWidget(i, 3).findChild(QCheckBox)
            self.assertFalse(preview.isEnabled())
            preview.click()
            self.assertEqual(preview.isChecked(), rows[i].rainbow)
        dialog.checks[rule.uid].click()
        stock[rules.RAINBOW] = 0
        dialog.refresh_stock()
        self.assertIn("缺卡按 Esc 暂停", texts(3))
        self.assertEqual(dialog.selected(), [rule.uid])
        self.assertFalse(rule.enabled)
        self.assertTrue(normal.enabled)

    def test_editors_are_modal_windows_outside_the_scaled_scene(self):
        host = QWidget()
        page = CatchPage(host, path=self.path)
        page.resize(1300, 680)
        page.add()
        view = ScaledWindow(host)
        view.setAttribute(Qt.WA_DontShowOnScreen)
        view.show()
        self.addCleanup(view.deleteLater)
        self.addCleanup(view.close)
        key = (500518, "特殊")
        for width, height, column, action in (
            (852, 510, 0, QDialogButtonBox.Ok),
            (1420, 850, 0, QDialogButtonBox.Cancel),
            (1420, 850, 1, QDialogButtonBox.Cancel),
        ):
            view.resize(width, height)
            self.qt.processEvents()
            before = view.viewport().size()
            observations = []

            def edit(column=column, action=action, observations=observations):
                dlg = self.qt.activeModalWidget()
                if dlg is None:
                    # Close a regressed, scene-embedded modal even on failure.
                    dlg = page.findChild(Targets if column == 0 else Cards)
                try:
                    observations.append((dlg.parentWidget(), dlg.graphicsProxyWidget(), dlg.isModal()))
                    if column == 0:
                        dlg.rule_name.setText("  木兜兜专用  " if action == QDialogButtonBox.Ok else "取消修改")
                        dlg.search.setText("木兜兜")
                        dlg.checks[key].click()
                    else:
                        dlg.select_all(())
                    button = dlg.findChild(QDialogButtonBox).button(action)
                    observations.append(button.isVisibleTo(dlg) and dlg.rect().contains(
                        button.mapTo(dlg, button.rect().bottomRight())
                    ))
                    button.click()
                finally:
                    if dlg and dlg.isVisible():
                        dlg.reject()

            QTimer.singleShot(0, edit)
            page.grid.cellWidget(0, column).findChild(QPushButton).click()
            self.qt.sendPostedEvents(None, QEvent.DeferredDelete)
            self.assertEqual(observations, [(view, None, True), True])
            self.assertEqual(view.viewport().size(), before)
            self.assertIs(view.proxy.widget(), host)
            saved = rules.load(self.path)[0]
            self.assertEqual(saved.name, "木兜兜专用")
            self.assertEqual(set(saved.targets), {(500518, i) for i in range(1, len(rules.RARITIES))})
            self.assertEqual(page.grid.cellWidget(0, 0).findChild(QLabel, "captureStrong").text(), saved.name)

    def test_rename_enabled_rule_offline_preserves_cards_and_switches(self):
        page = self.page()
        original = rules.Rule(tuple((500185, i) for i in range(6)), (1000009,), True, True)
        page.commit([original])
        for name in ("  蝙蝠  ", ""):
            def rename(name=name):
                dialog = self.qt.activeModalWidget()
                dialog.rule_name.setText(name)
                dialog.accept()

            QTimer.singleShot(0, rename)
            page.pick(0, "targets")
            saved = rules.load(self.path)[0]
            self.assertEqual(saved, rules.Rule(original.targets, original.cards, True, True, name.strip()))

    def test_short_desktop_scrolls_cards_without_hiding_buttons(self):
        page = self.page()
        with patch.object(Cards, "screen") as screen:
            screen.return_value.availableGeometry.return_value.height.return_value = 450
            dialog = Cards(page, ())
        self.addCleanup(dialog.close)
        dialog.setAttribute(Qt.WA_DontShowOnScreen)
        dialog.show()
        self.qt.processEvents()
        scroll = dialog.findChild(QScrollArea)
        self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
        self.assertLessEqual(dialog.height(), 450 - 64)
        last = list(dialog.checks.values())[-1]
        scroll.ensureWidgetVisible(last)
        self.assertTrue(scroll.viewport().rect().contains(last.mapTo(scroll.viewport(), last.rect().center())))
        for button in dialog.findChild(QDialogButtonBox).buttons():
            self.assertTrue(dialog.rect().contains(button.mapTo(dialog, button.rect().bottomRight())))

    def test_global_only_tracks_stock_and_can_be_disabled_offline(self):
        page = self.page()
        switch = page.special_check
        self.assertFalse(switch.isChecked())
        self.assertFalse(switch.isEnabled())
        page.set_frame(SimpleNamespace(cards={rules.RAINBOW: 7, 1000009: 0}))
        self.assertFalse(switch.isEnabled())
        page.set_frame(SimpleNamespace(cards={rules.RAINBOW: 7, 1000009: 1, 1000005: 2}))
        self.assertIn("无瑕", page.special_card.text())
        QTest.mouseClick(switch, Qt.LeftButton)
        saved = rules.load(self.path)
        self.assertTrue(saved.any_special)
        self.assertEqual(saved, [])
        self.assertIn("全局捕捉", page.status.text())
        page.set_frame(SimpleNamespace(cards={rules.RAINBOW: 7, 1000005: 2}))
        self.assertIn("鎏光", page.special_card.text())
        page.set_frame(SimpleNamespace(cards={rules.RAINBOW: 7}))
        self.assertIn("暂停", page.status.text())
        self.assertTrue(switch.isEnabled())
        reopened = self.page()
        self.assertTrue(reopened.special_check.isChecked())
        QTest.mouseClick(reopened.special_check, Qt.LeftButton)
        self.assertFalse(rules.load(self.path).any_special)
        self.assertFalse(reopened.special_check.isEnabled())

    def test_row_edits_preserve_global_switch_and_rainbow_preference(self):
        page = self.page()
        page.set_frame(SimpleNamespace(cards={rules.RAINBOW: 1, 1000001: 2, 1000009: 3}))
        page.special_check.click()
        page.add()
        key = next(iter(rules.FAMILIES)), rules.SHINY
        page.update_item(0, targets=(key,), cards=(1000001,), rainbow=True, enabled=True)
        saved = rules.load(self.path)
        self.assertTrue(saved.any_special)
        self.assertEqual(rules.active(saved)[key].card_for(key[1], page.stock), rules.RAINBOW)
        page.special_check.click()
        self.assertEqual(rules.load(self.path), saved)
        original = rules.active(rules.load(self.path))[key]
        self.assertEqual(original.card_for(key[1], page.stock), rules.RAINBOW)
        page.special_check.click()
        page.remove(0)
        self.assertTrue(rules.load(self.path).any_special)

    def test_rainbow_preference_with_regular_cards_survives_restock(self):
        page = self.page()
        stock = {rules.RAINBOW: 0, 1000005: 181, 1000009: 99}
        page.set_frame(SimpleNamespace(cards=stock))
        targets = tuple((500185, k) for k in range(1, 6))
        page.commit([rules.Rule(targets, (1000005, 1000009), enabled=True)])
        self.qt.processEvents()

        def rainbow():
            return page.grid.cellWidget(0, 2).findChild(QCheckBox)

        self.assertTrue(rainbow().isEnabled())
        QTest.mouseClick(rainbow(), Qt.LeftButton)
        saved = rules.load(self.path)[0]
        self.assertTrue(saved.enabled and saved.rainbow)
        self.assertIsNone(saved.card_for(rules.SHINY, stock))
        self.assertIn("缺卡按 Esc 暂停", page.grid.cellWidget(0, 2).findChild(QLabel).text())
        self.assertIn(
            "仅其他目标使用", page.grid.cellWidget(0, 1).findChild(QLabel, "captureSub").text()
        )
        stock[rules.RAINBOW] = 1
        page.set_frame(SimpleNamespace(cards=stock))
        self.assertTrue(rainbow().isChecked())
        self.assertEqual(saved.card_for(rules.SHINY, stock), rules.RAINBOW)
        for rarity in (3, 5):
            self.assertEqual(saved.card_for(rarity, stock), 1000005)
        page.special_check.click()
        self.assertTrue(rainbow().isEnabled())
        self.assertTrue(rainbow().isChecked())
        page.special_check.click()
        self.assertTrue(rainbow().isChecked())
        stock[rules.RAINBOW] = 0
        page.set_frame(SimpleNamespace(cards=stock))
        rainbow().click()
        self.assertFalse(rules.load(self.path)[0].rainbow)
        page.update_item(0, targets=((500185, 3), (500185, 5)))
        self.assertFalse(rainbow().isEnabled())
        page.update_item(0, targets=targets, cards=())
        self.assertTrue(rainbow().isEnabled())
        rainbow().click()
        self.assertTrue(rules.load(self.path)[0].rainbow)
        self.assertFalse(page.grid.cellWidget(0, 4).findChild(QCheckBox).isEnabled())

    def test_pure_shiny_protection_needs_no_card_and_overrides_global_capture(self):
        page = self.page()
        stock = dict.fromkeys(rules.NAMES, 0)
        page.set_frame(SimpleNamespace(cards=stock))
        key = (500185, rules.SHINY)
        page.commit([rules.Rule((key,), cards=())])
        self.qt.processEvents()

        def box(column):
            return page.grid.cellWidget(0, column).findChild(QCheckBox)

        def card_text(name):
            return page.grid.cellWidget(0, 1).findChild(QLabel, name).text()

        self.assertTrue(box(2).isEnabled())
        self.assertFalse(box(4).isEnabled())
        QTest.mouseClick(box(2), Qt.LeftButton)
        self.assertTrue(box(4).isEnabled())
        self.assertEqual(card_text("captureStrong"), "仅用幻彩卡")
        self.assertIn("缺卡按 Esc 暂停", card_text("captureSub"))
        box(4).click()
        self.assertEqual(rules.load(self.path)[0], rules.Rule((key,), (), True, True))
        stock[1000009] = 1
        page.set_frame(SimpleNamespace(cards=stock))
        self.assertEqual(card_text("captureStrong"), "仅用幻彩卡")
        page.special_check.click()
        self.assertTrue(box(2).isEnabled())
        self.assertEqual(card_text("captureStrong"), "仅用幻彩卡")
        self.assertIn("缺卡按 Esc 暂停", card_text("captureSub"))
        page.special_check.click()
        self.assertTrue(box(2).isChecked())
        self.assertTrue(box(4).isChecked())
        self.assertIn("缺卡按 Esc 暂停", card_text("captureSub"))

    def test_failed_save_rolls_back_switch(self):
        page = self.page()
        page.set_frame(SimpleNamespace(cards={1000001: 1}))
        with patch.object(rules, "save", side_effect=PermissionError("保存失败")):
            page.special_check.click()
        self.assertFalse(page.special_check.isChecked())
        self.assertIn("保存失败", page.status.text())
        page.add()
        self.assertFalse(rules.load(self.path).any_special)

    def test_invalid_config_cannot_be_overwritten_by_switch(self):
        self.path.write_text("{}", encoding="utf8")
        page = self.page()
        page.set_frame(SimpleNamespace(cards={1000001: 1}))
        self.assertFalse(page.special_check.isEnabled())
        page.special_check.click()
        self.assertEqual(self.path.read_text("utf8"), "{}")

    def test_global_bar_and_effective_special_card(self):
        page = self.page()
        key = 500518, 5
        page.set_frame(SimpleNamespace(cards={1000001: 1, 1000009: 4}))
        page.commit([rules.Rule((key,), (1000001,), enabled=True)])
        title = page.special_bar.findChild(QLabel, "captureTitle")
        QTest.mouseClick(title, Qt.LeftButton)
        self.assertTrue(rules.load(self.path).any_special)
        self.assertTrue(page.priority_marks[1000009].isVisible())
        details = page.grid.cellWidget(0, 1).findChild(QLabel, "captureSub")
        self.assertIn("无瑕", details.text())
        self.assertEqual(rules.load(self.path)[0].cards, (1000001,))
        QTest.mouseClick(page.special_check, Qt.LeftButton)
        self.assertFalse(page.priority_marks[1000009].isVisible())
        self.assertIn("普通", page.grid.cellWidget(0, 1).findChild(QLabel, "captureSub").text())

    def test_choice_shortcuts_never_commit_until_dialog_accepts(self):
        page = self.page()
        page.set_frame(
            SimpleNamespace(cards={1000001: 0, 1000009: 2, 1000005: 1, rules.RAINBOW: 1})
        )
        cards = Cards(page, ())
        stocked = next(b for b in cards.findChildren(QPushButton) if b.text() == "仅选有库存")
        stocked.click()
        self.assertEqual(cards.selected(), (1000005, 1000009))
        self.assertTrue(all(not box.icon().isNull() for box in cards.checks.values()))
        cards.reject()
        self.assertFalse(self.path.exists())

    def test_select_visible_column_by_a_young_form_then_show_selected(self):
        page = self.page()
        picker = Targets(page, ())
        picker.search.setText("木兜兜")
        self.assertEqual(picker.grid.columnCount(), 3)
        self.assertEqual([picker.grid.horizontalHeaderItem(i).text() for i in (1, 2)], ["普通", "特殊"])
        picker.toggle_column(2)
        self.assertEqual(set(picker.selected()), {(500518, i) for i in range(1, 6)})
        self.assertEqual(picker.count.text(), "已选 1 个种族 · 1 项")
        picker.search.clear()
        picker.only_selected.click()
        self.assertEqual(
            sum(not picker.grid.isRowHidden(i) for i in range(picker.grid.rowCount())), 1
        )
        self.assertFalse(picker.grid.item(picker.families.index(500518), 0).icon().isNull())
        picker.toggle_column(2)
        self.assertFalse(picker.selected())
        self.assertFalse(picker.no_results.isHidden())
        picker.only_selected.click()
        self.assertTrue(picker.no_results.isHidden())
        picker.reject()

    def test_undo_delete_restores_exact_rows_in_original_order(self):
        page = self.page()
        rows = [rules.Rule(((500518, 5),), enabled=True), rules.Rule(((500206, 0),))]
        page.commit(rows, any_special=True)
        page.grid.cellWidget(0, 3).findChild(QPushButton).click()
        self.assertEqual(rules.load(self.path), rows[1:])
        self.assertTrue(page.undo_button.isVisible())
        page.undo_button.click()
        saved = rules.load(self.path)
        self.assertEqual(saved, rows)
        self.assertTrue(saved.any_special)
        self.assertFalse(page.undo_button.isVisible())
