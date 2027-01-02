"""Restarting the UI may replay text but must never replay worker commands."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication

import run_log


class RunLogTests(TestCase):
    def setUp(self):
        self.qt = QApplication.instance() or QApplication([])
        self.file = Path(self.enterContext(TemporaryDirectory())) / "tracking.log"
        self.enterContext(patch.object(run_log, "LOG", self.file))

    def panel(self):
        panel = run_log.RunLog(None)
        self.addCleanup(panel.close)
        return panel

    def test_reopen_last_task_and_keep_side_effects_live_only(self):
        self.file.write_text(
            "03:59:58  定时任务  ·  第 3 轮 · <扫荡>\n"
            "03:59:59  宝箱扫荡  ·  @home-stop 27\n"
            "04:00:01  宝箱扫荡  ·  宝箱 #8 · 已确认普通宝箱怪 #7，保持骑乘捕捉\n"
            "04:00:04  宝箱扫荡  ·  月卡处理完成\n"
            "04:00:05  宝箱扫荡  ·  未显示的调试细节\n"
            "04:00:06  宝箱扫荡  ·  停止 · 错误信息\n", encoding="utf-8-sig")
        original = self.file.read_bytes()
        for _ in range(2):
            panel = self.panel()
            self.assertEqual(panel.count, 4)
            self.assertFalse(panel.active or panel.following or panel.recent)
            self.assertTrue(panel.stop.isHidden() and panel.copy.isEnabled())
            self.assertEqual(panel.state.text(), "上次运行")
            text = panel.view.toPlainText()
            self.assertIn("03:59:58", text)
            self.assertIn("<扫荡>", text)
            self.assertIn("普通宝箱怪", text)
            self.assertNotIn("@home-stop", text)
            self.assertNotIn("调试细节", text)
            self.assertEqual(self.file.read_bytes(), original)
        signal = Mock()
        panel.home_stop.connect(signal)
        self.file.write_text("05:02:01  宝箱扫荡  ·  @home-stop 3\n"
                             "05:02:02  宝箱扫荡  ·  已确认宝箱 #2 已领取\n", encoding="utf8")
        panel.begin("本次任务")
        panel.drain()
        panel.drain()
        signal.assert_called_once_with("3")
        self.assertEqual(panel.count, 2)
        self.assertNotIn("03:59:58", panel.view.toPlainText())

    def test_absent_empty_truncated_and_long_files(self):
        self.assertEqual(self.panel().count, 0)
        self.file.write_bytes(b"")
        self.assertEqual(self.panel().count, 0)
        self.file.write_bytes(("05:00:00  定时任务  ·  任务一\n"
                               "05:00:01  定时任务  ·  任务二\n"
                               "05:00:02  定时任务  ·  任务三\n").encode() + b"\xe4")
        with patch.object(run_log, "REPLAY_EVENTS", 1):
            panel = self.panel()
            self.assertEqual(panel.count, 1)
            self.assertIn("任务三", panel.view.toPlainText())
        with patch.object(run_log, "REPLAY_BYTES", 52):
            self.assertEqual(self.panel().count, 1)
