"""Replay the two reward pages with a simulated frame stream and no game input."""
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import tracker
from model import Frame


CARD = "pageMonthCardDailyReward"
REWARD = "pageReward"
CITY = "pageMainCity"


class MonthlyPopupTests(TestCase):
    def setUp(self):
        self.now = datetime(2027, 1, 2, 4, 0, 3)
        self.elapsed = 0
        self.frame = Frame(1, 100, 0, 0, 0, 1280, 720, "play", top_page=CARD)
        self.pages = []
        self.clicks = []
        self.enterContext(patch("tracker.datetime")).now.return_value = self.now
        self.enterContext(patch("tracker.time.monotonic", side_effect=lambda: self.elapsed))
        self.enterContext(patch("tracker.read", side_effect=lambda: self.frame))
        self.enterContext(patch("tracker.log"))
        d = self.driver = tracker.Driver.__new__(tracker.Driver)
        d.reset_marker = Path(self.enterContext(TemporaryDirectory())) / "monthly-popup.date"
        d.reset_at = self.now.replace(second=0)
        d.reset_poll = 0
        d.deadline = 2
        d.release_inputs = Mock()
        d.pause = self.advance
        d.wait = self.next_frame
        d.click = self.click
        d.key = Mock(side_effect=AssertionError("unexpected key"))

    def advance(self, seconds):
        self.elapsed += seconds

    def next_frame(self, *, after, **kwargs):
        self.assertEqual(after, self.frame.seq)
        self.assertTrue(self.driver.dismissing_reset)
        self.advance(.5)
        page = self.pages.pop(0) if self.pages else self.frame.top_page
        self.frame = replace(self.frame, seq=after + 1, top_page=page)
        return self.frame

    def click(self, frame, point, *, verify):
        self.assertTrue(verify(frame))
        for change in (dict(top_page=CITY), dict(world=101), dict(mode="map"),
                       dict(network_tip=True), dict(capture_active=True), dict(width=800)):
            self.assertFalse(verify(replace(frame, **change)))
        self.clicks.append((frame.top_page, point))
        return True

    def test_brief_hud_between_pages_does_not_finish_early(self):
        self.pages = [CARD, CITY, CITY] + [REWARD] * 6 + [CITY]
        d = self.driver
        d.replay_on_reset = True
        with self.assertRaises(tracker.DailyReplay):
            d.check_daily_popup()
        self.assertEqual([p for p, _ in self.clicks], [CARD, REWARD, REWARD])
        self.assertEqual(self.clicks[0][1], (640, 360))
        self.assertGreater(self.clicks[1][1][1], 540)
        self.assertEqual(d.reset_marker.read_text("utf8"), "2027-01-02")
        self.assertEqual(d.reset_at, datetime(2027, 1, 3, 4))
        self.assertFalse(d.dismissing_reset)
        self.assertFalse(d.check_daily_popup())

    def test_no_stray_clicks_at_reset_or_before_reset(self):
        d = self.driver
        d.reset_at = self.now + timedelta(seconds=1)
        self.assertFalse(d.check_daily_popup())
        d.reset_at = self.now
        for page in (CITY, "", REWARD, "pageMonthCardShop", "pageMainMenu", "pageBigMap", "pageGetPet"):
            self.advance(1)
            self.frame = replace(self.frame, top_page=page)
            self.assertFalse(d.check_daily_popup())
        d.release_inputs.assert_not_called()
        self.assertFalse(d.reset_marker.exists())
        self.assertFalse(self.clicks)

    def test_card_can_return_directly_to_world(self):
        self.pages = [CARD, "", CITY]
        self.assertTrue(self.driver.check_daily_popup())
        self.assertEqual(len(self.clicks), 1)

    def test_long_card_animation_is_rechecked_before_last_retry(self):
        self.pages = [CARD] * 15 + [REWARD, CITY]
        self.assertTrue(self.driver.check_daily_popup())
        self.assertEqual([p for p, _ in self.clicks], [CARD] * 3 + [REWARD])

    def test_menu_after_reward_only_resumes_once(self):
        self.pages = [CARD, REWARD, "pageMainMenu", CITY]
        self.driver.resume_menu = Mock(side_effect=lambda frame: frame)
        self.assertTrue(self.driver.check_daily_popup())
        self.driver.resume_menu.assert_called_once()
        self.assertEqual(len(self.clicks), 2)

    def test_stuck_reward_limits_retries_and_keeps_marker_unset(self):
        self.pages = [CARD, REWARD]
        with self.assertRaisesRegex(RuntimeError, "未确认返回大世界.*pageReward"):
            self.driver.check_daily_popup()
        self.assertEqual([p for p, _ in self.clicks], [CARD] + [REWARD] * 3)
        self.assertFalse(self.driver.dismissing_reset)
        self.assertFalse(self.driver.reset_marker.exists())

    def test_unknown_page_never_counts_as_world(self):
        self.pages = [CARD, REWARD, ""]
        with self.assertRaisesRegex(RuntimeError, "未确认返回大世界"):
            self.driver.check_daily_popup()
        self.assertEqual(len(self.clicks), 2)
        self.assertFalse(self.driver.reset_marker.exists())
