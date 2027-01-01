"""Exercise the single-team worker with delayed and incomplete Lua frames."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox

import background
import launch
import trick_run
from icons import portrait
from run_log import important
from trick_page import TrickPage
from trick_run import HUD, INTRO, PAUSE, TIP, Challenge, adjustment
from tricks import (
    DEX_NUMBERS,
    PREPARATION,
    Feed,
    Reader,
    Sample,
    Skill,
    Task,
    fill_empty,
    lineup,
    parse,
    pending,
    with_party,
)


def task(i, count, box):
    stage = next(n for n in (3, 10, 15, 25, 50) if n >= count)
    return Task(i, f"奇波{i}", count, stage, 50, box, str(10**17 + i) if box else "0")


def scene(page=PREPARATION):
    rows = [
        task(1, 49, 415),
        task(2, 0, 514),
        task(3, 17, 711),
        task(4, 24, 1102),
        task(5, 50, 101),
        task(6, 23, 0),
    ]
    return Sample(
        500,
        1600,
        900,
        page,
        6811,
        400,
        {t.species: t for t in rows},
        10007,
        1,
        1,
        heroes={1: "1", 2: "2", 3: "3"},
        pets={1: "11", 2: "22", 3: "33"},
        points={
            "slot1": (10, 100),
            "slot2": (20, 100),
            "slot3": (30, 100),
            "start": (40, 100),
        },
        active=1,
        skills={i: Skill(i, i, 1, 0, 1, 0, 0, 0) for i in (1, 2, 3)},
    )


def last_party():
    """Only slot 2 needs progress and that instance has no house position."""
    s = scene()
    tasks = {1: task(1, 50, 101), 2: task(2, 48, 0), 3: task(3, 50, 103)}
    s.pets = {1: tasks[1].guid, 2: "100000000000000002", 3: tasks[3].guid}
    s.tasks = with_party(tasks, {1: 1, 2: 2, 3: 3})
    s.skills = {}
    return s


class CatalogueTests(TestCase):
    RAW = (
        "S\t120\t1600\t900\tpageAbbysLevelPreparation\t101\nC\t110\t2\n"
        "T\t1\t菜鸡\t17\t25\t50\t711\t144167884890043377\n"
        "T\t2\t菜鸡\t50\t50\t50\t615\t144167884890043378\n"
        "L\t10007\t1\t1\t2\t7\nH\t1\t100000000000000001\t144167884890043377\n"
        "P\tslot1\t120\t150\nA\t123\t0\t8\nQ\t1\t123\t1\t1\t0\t1\t0\t0\t0\nEND\n"
    )

    def test_catalogue_has_unique_numbers_and_offline_portraits(self):
        self.assertGreaterEqual(len(DEX_NUMBERS), 216)
        self.assertEqual(len(DEX_NUMBERS), len(set(DEX_NUMBERS.values())))
        for species in DEX_NUMBERS:
            with self.subTest(species=species):
                self.assertFalse(portrait(species).isNull())

    def test_parse_preserves_instances_and_stage(self):
        s = parse(self.RAW)
        self.assertEqual(s.tasks[1].guid, s.pets[1])
        self.assertNotEqual(s.tasks[2].guid, s.pets[1])
        self.assertEqual(s.tasks[1].progress, "17 / 50")
        self.assertEqual(s.tasks[1].stage, 25)
        self.assertEqual(s.tasks[1].position, "7 号屋 · 3 行 1 列")
        self.assertTrue(s.skills[1].ready)
        self.assertEqual(pending(s.tasks), [s.tasks[1]])
        self.assertFalse(replace(s.tasks[1], count=-1, stage=0).ready)

    def test_equipped_instance_can_be_absent_from_house(self):
        raw = self.RAW.replace("711\t144167884890043377", "0\t0").replace(
            "144167884890043377\nP", "144167884890043377\t1\nP"
        )
        s = parse(raw)
        self.assertEqual(s.tasks[1].slot, 1)
        self.assertEqual(s.tasks[1].status, "已在队")
        self.assertTrue(s.tasks[1].ready)
        self.assertEqual(lineup(s, pending(s.tasks))[1].guid, s.pets[1])
        with self.assertRaises(ValueError):
            parse(raw.replace("144167884890043377\t1", "0\t1"))
        with self.assertRaises(ValueError):
            parse(self.RAW.replace("144167884890043377\nP", "144167884890043377\t2\nP"))

    def test_equipped_copy_is_kept_even_if_another_is_first_in_house(self):
        s = parse(self.RAW.replace("144167884890043377\nP", "999000888444666777\t1\nP"))
        self.assertNotEqual(s.tasks[1].guid, s.pets[1])
        self.assertEqual(lineup(s, pending(s.tasks))[1].guid, s.pets[1])
        self.assertEqual(len(pending(s.tasks)), 1)

    def test_partial_duplicate_and_invalid_click_rejected(self):
        for raw in (
            self.RAW[:-5],
            self.RAW.replace("T\t2", "T\t1"),
            self.RAW.replace("120\t150", "1601\t150"),
            self.RAW.replace("C\t110\t2", "C\t110\t3"),
        ):
            with self.assertRaises(ValueError):
                parse(raw)

    def test_feed_ownership_and_duplicate_samples(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / "mods").mkdir()
        feed = Feed(root)
        try:
            with self.assertRaises(ValueError):
                Feed(root)
            reader = Reader(root)
            feed.file.parent.mkdir(parents=True)
            feed.file.write_text(self.RAW[:-5], "utf8")
            self.assertIsNone(reader.read())
            feed.file.write_text(self.RAW, "utf8")
            self.assertEqual(reader.read().stamp, 120)
            self.assertEqual(feed.read().stamp, 120)
            self.assertIsNone(reader.read())
            self.assertIn(
                "tricks " + feed.endpoint.token, feed.endpoint.control.read_text()
            )
        finally:
            feed.close()
        self.assertFalse(feed.endpoint.control.exists())
        self.assertFalse(feed.file.exists())

    def test_only_single_team_and_three_heroes(self):
        s = scene()
        self.assertFalse(s.blocker())
        for bad in (
            replace(s, page=HUD),
            replace(s, teams=2),
            replace(s, lists=2),
            replace(s, heroes={}),
            replace(s, box=-1),
            replace(s, editing=-1),
        ):
            self.assertTrue(bad.blocker())

    def test_rank_all_slots_by_remaining_casts_then_box_not_stage(self):
        t = scene().tasks
        self.assertEqual([x.species for x in pending(t)], [1, 4, 3, 2])
        t[2] = replace(task(2, 8, 514), goal=10)
        t[4] = task(4, 23, 1102)
        t[3] = task(3, 23, 711)
        self.assertEqual([x.species for x in pending(t)], [1, 2, 3, 4])
        t[3] = task(3, 24, 711)
        t[4] = task(4, 48, 1102)
        self.assertEqual([x.species for x in pending(t)], [1, 2, 4, 3])

    def test_three_better_candidates_displace_all_three_unfinished_slots(self):
        s = scene()
        for i in (1, 2, 3):
            s.tasks[i] = task(i, i, 100 + i)
            s.pets[i] = s.tasks[i].guid
        s.tasks = with_party(s.tasks, {i: i for i in (1, 2, 3)})
        for i, count in [(7, 48), (8, 47), (9, 49)]:
            s.tasks[i] = task(i, count, 200 + i)
        team = lineup(s, pending(s.tasks))
        self.assertEqual([t.species for t in team.values()], [9, 7, 8])

    def test_already_equipped_preserved_and_empty_slots_filled(self):
        s = scene()
        s.pets = {1: "0", 2: s.tasks[1].guid, 3: "0"}
        s.tasks = {i: s.tasks[i] for i in (1, 2, 5)}
        team = lineup(s, pending(s.tasks))
        self.assertEqual(team, {1: s.tasks[2], 2: s.tasks[1]})
        self.assertEqual(fill_empty(s, team), {3: s.tasks[5]})
        s.pets[3] = "9"
        self.assertFalse(fill_empty(s, team))
        s.pets[3] = "0"
        del s.tasks[5]
        with self.assertRaises(ValueError):
            fill_empty(s, team)


class WorkerTests(TestCase):
    def setUp(self):
        self.driver = Mock(pid=7, interrupted=0)
        self.reader = Mock()
        self.log = Mock()
        self.job = Challenge(self.driver, self.reader, self.log)
        self.job.arena = 6811
        self.s = scene(HUD)
        self.team = {i: self.s.tasks[i] for i in (1, 2, 3)}
        self.now = 0
        self.enterContext(
            patch.object(trick_run, "time", SimpleNamespace(monotonic=lambda: self.now))
        )

    def stream(self, frames, interval=0.1):
        def read():
            self.now += interval
            return frames.pop(0) if frames else None

        self.reader.read.side_effect = read

    def state(self, slot=1, **kwargs):
        skills = self.s.skills | {slot: replace(self.s.skills[slot], **kwargs)}
        return replace(self.s, active=slot, skills=skills)

    def test_delayed_page_rechecks_without_repeating_commands(self):
        self.stream([None] * 34 + [self.s])
        self.assertIs(self.job.wait(lambda s: s.page == HUD, "等待", 3), self.s)
        self.assertGreater(self.now, 3)
        self.driver.key.assert_not_called()
        self.driver.click.assert_not_called()

    def test_delayed_command_and_long_switch_wait_for_each_real_cast(self):
        self.stream(
            [
                self.state(ready=0),
                self.state(),
                self.state(ready=0),
                *[self.state(ready=0, ordering=1) for _ in range(14)],
                self.state(ready=0, casting=1),
                self.state(ready=0, casting=1),
                self.state(2, switching=1),
                self.state(2),
                self.state(2, ready=0, ordering=1),
                self.state(2, ready=0, cooling=1),
                self.state(2),
                self.state(3),
                self.state(3, ready=0, casting=1),
            ]
        )
        s = self.s
        for i in (1, 2, 3):
            s = self.job.cast(s, i, self.team)
        self.assertEqual(
            self.driver.key.call_args_list, [call(ord(c)) for c in "Q2Q3Q"]
        )
        self.assertEqual(self.log.call_count, 3)

    def test_lost_q_retries_only_while_ready(self):
        self.stream([self.state()] * 15 + [self.state(casting=1)])
        self.job.cast(self.s, 1, self.team)
        self.assertEqual(self.driver.key.call_args_list, [call(ord("Q"))] * 2)

    def test_losing_readiness_is_not_success_and_never_switches(self):
        self.stream([self.state(), *[self.state(ready=0)] * 25])
        with self.assertRaisesRegex(RuntimeError, "中断"):
            self.job.cast(self.s, 1, self.team)
        self.driver.key.assert_called_once_with(ord("Q"))
        self.log.assert_not_called()

    def test_no_cast_on_mismatched_party_or_page(self):
        for s in (
            self.state(species=99),
            self.state(alive=0),
            replace(self.s, page=TIP),
        ):
            self.stream([s])
            with self.assertRaises(RuntimeError):
                self.job.cast(self.s, 1, self.team)
        self.driver.key.assert_not_called()

    def test_forward_is_released_on_failure(self):
        self.stream([replace(self.s, page=TIP)])
        with (
            patch.object(trick_run, "Inputs") as controls,
            self.assertRaises(RuntimeError),
        ):
            self.job.advance(self.s, self.team)
        controls.return_value.clear.assert_called_once()

    def test_confirmation_must_describe_the_challenge_reset(self):
        tip = replace(
            self.s,
            page=TIP,
            points={"confirm": (12, 15)},
            prompt="编队调整\n编队调整后，关卡将被重置，是否放弃当前挑战\n",
        )
        self.assertTrue(adjustment(tip))
        self.assertFalse(adjustment(replace(tip, prompt="编队调整\n其他确认\n")))
        self.assertFalse(adjustment(replace(tip, page=PAUSE)))

    def test_await_all_counts_not_an_estimated_increment(self):
        self.stream([self.after({1, 2}), self.after({1, 2, 3})])
        result = self.job.confirmed(self.s, self.team)
        self.assertEqual(result.tasks[3].count, 18)
        self.assertEqual(self.reader.read.call_count, 2)
        self.stream([self.after({1, 2})], interval=0.5)
        with self.assertRaisesRegex(RuntimeError, "未全部增加"):
            self.job.confirmed(self.s, self.team)
        self.driver.key.assert_not_called()

    def after(self, improved):
        tasks = {
            i: replace(t, count=t.count + int(i in improved))
            for i, t in self.s.tasks.items()
        }
        return replace(
            self.s,
            tasks=tasks,
            page=PAUSE,
            book_stamp=600,
            points={"adjust": (12, 14), "retry": (4, 5)},
        )

    def test_retry_only_after_progress_and_stop_when_done(self):
        s = scene()
        s.tasks[2] = task(2, 48, 514)
        s.tasks = {i: s.tasks[i] for i in (1, 2, 5, 6)}
        self.s = s
        self.job.ready = Mock(return_value=s)
        self.job.prepare = Mock(return_value=s)
        self.job.enter = Mock()
        second = self.after({1, 2})
        self.s = second
        self.stream([second, replace(self.after({2}), book_stamp=800)])
        self.job.run()
        self.assertEqual(self.job.enter.call_count, 2)
        self.assertEqual(set(self.job.enter.call_args.args[1]), {2})
        self.assertTrue(self.log.call_args.args[0].startswith("特技结束"))

    def test_unboxed_last_task_retries_at_49_and_stops_at_50_without_swapping(self):
        prep = last_party()
        pause = replace(
            prep,
            page=PAUSE,
            pets={},
            heroes={},
            points={"retry": (4, 5)},
            tasks={i: replace(t, slot=0) for i, t in prep.tasks.items()},
        )
        first = replace(pause, book_stamp=600, tasks=pause.tasks | {2: task(2, 49, 0)})
        last = replace(pause, book_stamp=800, tasks=pause.tasks | {2: task(2, 50, 0)})
        self.assertFalse(pending(first.tasks))
        self.job.ready = Mock(return_value=prep)
        self.job.enter = Mock()
        self.job.select = Mock()
        self.job.reconfigure = Mock(side_effect=AssertionError("unexpected adjustment"))
        self.stream([pause, first, first, last])
        self.job.run()
        self.assertEqual(
            [a.args[0].page for a in self.job.enter.call_args_list],
            [PREPARATION, PAUSE],
        )
        self.assertEqual(
            [list(a.args[1]) for a in self.job.enter.call_args_list], [[2], [2]]
        )
        self.assertEqual(
            [a.args[1][2].count for a in self.job.enter.call_args_list], [48, 49]
        )
        self.job.select.assert_not_called()
        self.job.reconfigure.assert_not_called()
        self.assertIn("已核对 2 轮", self.log.call_args.args[0])

    def test_three_finish_together_only_one_spare_two_stay_in_place(self):
        prep = scene()
        prep.tasks = {i: task(i, 49 if i <= 3 else 48, 100 + i) for i in range(1, 5)}
        prep.pets = {i: prep.tasks[i].guid for i in (1, 2, 3)}
        self.s = prep
        first = self.after({1, 2, 3})
        next_prep = replace(prep, tasks=first.tasks)
        self.s = first
        second = replace(self.after({4}), book_stamp=800)
        self.s = second
        third = replace(self.after({4}), book_stamp=1000)
        self.job.ready = Mock(return_value=prep)
        self.job.reconfigure = Mock(return_value=next_prep)
        self.job.select = Mock(
            side_effect=lambda s, i, t: replace(s, pets=s.pets | {i: t.guid})
        )
        self.job.enter = Mock()
        self.stream([first, second, third])
        self.job.run()
        self.job.reconfigure.assert_called_once_with(first)
        self.job.select.assert_called_once_with(next_prep, 1, next_prep.tasks[4])
        attempts = self.job.enter.call_args_list
        self.assertEqual(len(attempts), 3)
        self.assertEqual(attempts[1].args[0].pets, prep.pets | {1: prep.tasks[4].guid})
        self.assertEqual([list(a.args[1]) for a in attempts], [[1, 2, 3], [1], [1]])
        self.assertEqual(attempts[-1].args[0].page, PAUSE)

    def test_completed_and_unavailable_tasks_never_start_a_round(self):
        s = scene()
        s.tasks = {i: s.tasks[i] for i in (5, 6)}
        self.job.ready = Mock(return_value=s)
        self.job.prepare = Mock()
        self.job.enter = Mock()
        self.job.run()
        self.job.prepare.assert_not_called()
        self.job.enter.assert_not_called()

    def test_auto_replacement_recomputes_from_fresh_catalogue(self):
        first = scene()
        first.pets = {
            1: first.tasks[1].guid,
            2: first.tasks[4].guid,
            3: first.tasks[3].guid,
        }
        second = replace(first, tasks=self.after({1, 4, 3}).tasks)
        self.job.ready = Mock(return_value=first)
        self.job.reconfigure = Mock(return_value=second)
        self.job.select = Mock(
            side_effect=lambda s, i, t: replace(s, pets=s.pets | {i: t.guid})
        )
        self.job.enter = Mock()
        final = {i: replace(t, count=50) for i, t in second.tasks.items()}
        self.stream(
            [
                self.after({1, 4, 3}),
                replace(self.after(set()), tasks=final, book_stamp=800),
            ]
        )
        self.job.run()
        self.job.reconfigure.assert_called_once()
        self.job.select.assert_called_once_with(second, 1, second.tasks[2])
        self.assertEqual(
            [t.species for t in self.job.enter.call_args.args[1].values()], [2, 4, 3]
        )

    def test_intro_required(self):
        with self.assertRaises(RuntimeError):
            self.job.play(replace(self.s, page=INTRO), self.team)
        self.driver.click.assert_not_called()

    def test_locked_status_recovers_and_uses_one_fresh_dismiss_click(self):
        intro = replace(self.s, page=INTRO, points={"dismiss": (800, 865)})
        fresh = replace(intro, stamp=intro.stamp + 100)
        self.stream([fresh, self.s])
        with patch.object(
            trick_run,
            "game_pid",
            side_effect=[PermissionError(13, "status.json"), FileNotFoundError(), 7],
        ):
            self.assertIs(self.job.dismiss_intro(intro), self.s)
        self.driver.click.assert_called_once_with(fresh, (800, 865))
        self.assertIn("状态已恢复", self.log.call_args_list[1].args[0])
        self.assertEqual(important(self.log.call_args_list[0].args[0])[0], "恢复")

    def test_permanent_status_lock_never_clicks(self):
        intro = replace(self.s, page=INTRO, points={"dismiss": (800, 865)})
        with (
            patch.object(trick_run, "game_pid", side_effect=PermissionError()) as read,
            self.assertRaisesRegex(RuntimeError, "status.json"),
        ):
            self.job.dismiss_intro(intro)
        self.assertEqual(read.call_count, 5)
        self.driver.click.assert_not_called()
        self.driver.key.assert_not_called()

    def test_status_recovery_honours_stop_and_rejects_another_process(self):
        intro = replace(self.s, page=INTRO, points={"dismiss": (800, 865)})
        with (
            patch.object(trick_run, "game_pid", side_effect=[PermissionError(), 8]),
            self.assertRaisesRegex(RuntimeError, "游戏进程已改变"),
        ):
            self.job.dismiss_intro(intro)
        self.driver.pause.side_effect = RuntimeError("用户已停止")
        with (
            patch.object(trick_run, "game_pid", side_effect=PermissionError()),
            self.assertRaisesRegex(RuntimeError, "用户已停止"),
        ):
            self.job.dismiss_intro(intro)
        self.driver.click.assert_not_called()

    def test_recovery_rechecks_page_control_and_party_before_input(self):
        intro = replace(self.s, page=INTRO, points={"dismiss": (800, 865)})
        for changed in (
            self.s,
            replace(intro, points={"dismiss": (790, 860)}),
            replace(intro, skills=self.state(species=99).skills),
        ):
            self.stream([changed] * 12)
            with (
                patch.object(trick_run, "game_pid", side_effect=[PermissionError(), 7]),
                self.assertRaisesRegex(RuntimeError, "点击前界面已变化"),
            ):
                self.job.dismiss_intro(intro)
        self.driver.click.assert_not_called()

    def test_dismiss_retries_only_the_same_prompt_after_a_missed_click(self):
        intro = replace(self.s, page=INTRO, points={"dismiss": (800, 865)})
        self.stream([intro] * 5 + [self.s], interval=0.55)
        with patch.object(trick_run, "game_pid", return_value=7):
            self.assertIs(self.job.dismiss_intro(intro), self.s)
        self.assertEqual(
            self.driver.click.call_args_list, [call(intro, (800, 865))] * 2
        )

    def test_dismiss_does_not_repeat_over_a_changed_screen(self):
        intro = replace(self.s, page=INTRO, points={"dismiss": (800, 865)})
        self.stream([intro, replace(intro, page=TIP)])
        with (
            patch.object(trick_run, "game_pid", return_value=7),
            self.assertRaisesRegex(RuntimeError, "其他确认框"),
        ):
            self.job.dismiss_intro(intro)
        self.driver.click.assert_called_once_with(intro, (800, 865))

    def test_dismiss_attempts_are_bounded_if_the_game_never_transitions(self):
        intro = replace(self.s, page=INTRO, points={"dismiss": (800, 865)})
        self.stream([intro] * 50, interval=0.55)
        with (
            patch.object(trick_run, "game_pid", return_value=7),
            self.assertRaisesRegex(RuntimeError, "未能关闭"),
        ):
            self.job.dismiss_intro(intro)
        self.assertEqual(self.driver.click.call_count, 3)
        self.driver.key.assert_not_called()

    def test_full_round_and_retry_use_fresh_controls(self):
        intro = replace(self.s, page=INTRO, points={"dismiss": (800, 865)})
        pause = self.after({1, 2, 3})
        prep = scene()
        for before, first in ((prep, "start"), (pause, "retry")):
            self.driver.reset_mock()
            self.stream(
                [
                    before,
                    intro,
                    intro,
                    intro,
                    self.s,
                    replace(self.s, distance=8),
                    self.state(),
                    self.state(casting=1),
                    self.state(casting=1),
                    self.state(2),
                    self.state(2, casting=1),
                    self.state(2, casting=1),
                    self.state(3),
                    self.state(3, casting=1),
                    self.state(3, cooling=1),
                    pause,
                    pause,
                    pause,
                ]
            )
            with (
                patch.object(trick_run, "game_pid", return_value=7),
                patch.object(trick_run, "Inputs"),
            ):
                team = self.team if before is prep else {2: self.team[2]}
                result = self.job.enter(before, team)
            self.assertIs(result, pause)
            self.assertEqual(
                self.driver.click.call_args_list,
                [
                    call(before, before.points[first]),
                    call(intro, intro.points["dismiss"]),
                ],
            )
            self.assertEqual(
                self.driver.key.call_args_list,
                [call(ord(k)) for k in "Q2Q3Q"] + [call(27)],
            )

    def test_confirm_adjustment_returns_to_same_level(self):
        pause = self.after({1, 2, 3})
        tip = replace(
            pause,
            page=TIP,
            points={"confirm": (40, 50)},
            prompt="编队调整\n编队调整后，关卡将被重置，是否放弃当前挑战\n",
        )
        prep = self.job.check_team(scene())
        self.stream([pause, tip, tip, tip, prep, prep])
        with patch.object(trick_run, "game_pid", return_value=7):
            self.assertIs(self.job.reconfigure(pause), prep)
        self.assertEqual(
            self.driver.click.call_args_list,
            [
                call(pause, pause.points["adjust"]),
                call(tip, tip.points["confirm"]),
            ],
        )

    def test_missing_adjustment_button_blocks_only_the_swap(self):
        pause = replace(self.after({1}), points={"retry": (4, 5)})
        self.stream([pause] * 10, interval=0.6)
        with self.assertRaisesRegex(RuntimeError, "未确认编队调整按钮"):
            self.job.reconfigure(pause)
        self.driver.click.assert_not_called()

    def test_clipped_row_scrolls_and_rechecks_instance_before_click(self):
        prep = scene()
        pet = task(1, 49, 423)
        prep.tasks[1] = pet
        clipped = replace(
            prep, editing=1, box=4, points=prep.points | {"scroll": (360, 470)}
        )
        visible = replace(
            clipped, points=clipped.points | {"pet" + pet.guid: (360, 600)}
        )
        selected = replace(visible, pets=visible.pets | {1: pet.guid})
        self.stream([visible, visible, visible, selected, selected])
        with patch.object(trick_run, "game_pid", return_value=7):
            self.assertIs(self.job.select(clipped, 1, pet), selected)
        self.driver.move.assert_called_once_with(clipped, 360, 470)
        self.assertTrue(self.driver.scroll_interaction.called)
        self.driver.scroll_interaction.assert_called_with(-1)
        self.driver.click.assert_called_once_with(visible, (360, 600))

    def test_unsafe_or_moved_control_never_clicked(self):
        s = scene()
        moved = replace(s, points=s.points | {"start": (50, 50)})
        self.stream([moved] * 12)
        with (
            patch.object(trick_run, "game_pid", return_value=7),
            self.assertRaises(RuntimeError),
        ):
            self.job.click(s, "start")
        self.driver.click.assert_not_called()


class InterfaceTests(TestCase):
    def test_switch_to_log_keeps_feed_alive_until_worker_exits(self):
        import app
        from test_app_theme import WindowTests

        window = WindowTests()
        window.setUp()
        self.addCleanup(window.doCleanups)
        host = window.u
        with (
            patch.object(host.session, "owned", True),
            patch("trick_page.Feed") as feed,
            patch.object(launch, "start") as start,
            patch.object(app, "finished", return_value=True),
            patch.object(app.win32process, "GetExitCodeProcess", return_value=0),
        ):
            feed.return_value.read.return_value = scene()
            host.switch_page(app.TRICK_PAGE)
            host.trick_page.launch()
            self.assertEqual(host.stack.currentIndex(), app.LOG_PAGE)
            self.assertIs(host.worker, start.return_value)
            self.assertTrue(host.pages.button(app.TRICK_PAGE).isEnabled())
            self.assertTrue(host.pages.button(0).isEnabled())
            host.pages.button(0).click()
            self.assertEqual(host.stack.currentIndex(), 0)
            self.assertEqual(host.run_owner, app.TRICK_PAGE)
            self.assertIs(host.worker, start.return_value)
            host.switch_page(app.LOG_PAGE)
            feed.return_value.close.assert_not_called()
            host.poll()
            self.assertIsNone(host.worker)
            feed.return_value.close.assert_called_once()
            self.assertFalse(host.trick_page.running)
            self.assertTrue(host.pages.button(0).isEnabled())

    def test_preview_filter_controls_and_worker(self):
        app = QApplication.instance() or QApplication([])
        host = Mock(worker=None, capture=None, tasks=None, run_owner=None)
        host.message.text.return_value = "正在执行"
        with patch("trick_page.Feed") as feed, patch.object(launch, "start") as start:
            feed.return_value.read.return_value = scene()
            page = TrickPage(host)
            page.tick()
            self.assertTrue(page.start.isEnabled())
            self.assertEqual(
                [
                    page.table.horizontalHeaderItem(i).text()
                    for i in range(page.table.columnCount())
                ],
                ["奇波", "图鉴编号", "任务进度", "小屋位置", "状态"],
            )
            self.assertFalse(page.findChildren(QCheckBox))
            self.assertEqual(
                [slot[1].text() for slot in page.slots], ["奇波1", "奇波4", "奇波3"]
            )
            page.search.setText("奇波2")
            self.assertEqual(page.table.rowCount(), 1)
            self.assertEqual(page.table.cellWidget(0, 2).format(), "0 / 50")
            page.scope.setCurrentText("已完成")
            self.assertEqual(page.table.rowCount(), 0)
            self.assertEqual(page.slots[1][1].text(), "奇波4")
            self.assertTrue(page.start.isEnabled())
            page.start.click()
            host.begin_run.assert_called_once()
            start.assert_called_once_with(None, tricks=True)
            self.assertTrue(page.running)
            host.worker = None
            page.tick()
            self.assertFalse(page.running)
            page.disconnect_feed(reset=True)
            feed.return_value.close.assert_called_once()
            self.assertFalse(page.start.isEnabled())
            page.close()
            app.processEvents()

    def test_no_automatic_targets_when_unavailable_or_done(self):
        app = QApplication.instance() or QApplication([])
        page = TrickPage(Mock(worker=None, capture=None, tasks=None, run_owner=None))
        s = scene()
        s.tasks = {i: s.tasks[i] for i in (5, 6)}
        with patch("trick_page.Feed") as feed, patch.object(launch, "start") as start:
            feed.return_value.read.return_value = s
            page.tick()
            self.assertFalse(page.start.isEnabled())
            self.assertIn("暂无可出战", page.status.text())
            page.launch()
            start.assert_not_called()
            page.disconnect_feed(reset=True)
            page.close()
            app.processEvents()

    def test_preview_keeps_the_last_unboxed_task_during_pause(self):
        app = QApplication.instance() or QApplication([])
        host = Mock(worker=None, capture=None, tasks=None, run_owner=None)
        host.message.text.return_value = "核对图鉴"
        page = TrickPage(host)
        first = last_party()
        paused = replace(
            first,
            page=PAUSE,
            pets={},
            heroes={},
            points={},
            tasks={i: replace(t, slot=0) for i, t in first.tasks.items()}
            | {2: task(2, 49, 0)},
        )
        with patch("trick_page.Feed") as feed:
            feed.return_value.read.side_effect = [first, paused]
            page.tick()
            self.assertTrue(page.start.isEnabled())
            self.assertEqual(page.targets, [2])
            self.assertEqual(
                [slot[1].text() for slot in page.slots], ["奇波1", "奇波2", "奇波3"]
            )
            self.assertEqual(
                [slot[2].text() for slot in page.slots],
                ["已完成 · 留队", "48 / 50", "已完成 · 留队"],
            )
            host.worker = Mock()
            page.running = True
            page.tick()
            self.assertEqual(page.targets, [2])
            self.assertEqual(page.slots[1][2].text(), "49 / 50")
            page.disconnect_feed(reset=True)
        page.close()
        app.processEvents()

    def test_all_headers_sort_both_ways_without_changing_team(self):
        app = QApplication.instance() or QApplication([])
        page = TrickPage(Mock(worker=None, capture=None, tasks=None))
        s = scene()
        s.tasks[10] = replace(task(10, 2, 201), name="阿宝", goal=4)
        s.tasks[11] = replace(task(11, -1, 0), name="紫果", stage=0)
        page.tasks = s.tasks
        page.scope.setCurrentText("全部图鉴")
        page.setAttribute(Qt.WA_DontShowOnScreen)
        page.resize(996, 670)
        page.show()
        app.processEvents()
        team = [slot[1].text() for slot in page.slots]
        header = page.table.horizontalHeader()
        self.assertTrue(header.sectionsClickable())
        self.assertGreaterEqual(page.table.columnWidth(0), 156)
        self.assertLessEqual(header.length(), page.table.viewport().width())
        for column in range(5):
            with self.subTest(column=column):
                pos = QPoint(
                    header.sectionViewportPosition(column)
                    + header.sectionSize(column) // 2,
                    header.height() // 2,
                )
                QTest.mouseClick(header.viewport(), Qt.LeftButton, pos=pos)
                self.assertEqual(header.sortIndicatorSection(), column)
                self.assertEqual(header.sortIndicatorOrder(), Qt.AscendingOrder)
                ids = [t.species for t in page.rows]
                if column == 0:
                    self.assertEqual(ids[0], 10)
                    self.assertEqual(ids[-1], 11)
                elif column == 1:
                    self.assertEqual(ids, [1, 2, 3, 4, 5, 6, 10, 11])
                elif column == 2:
                    self.assertEqual(ids, [2, 3, 6, 4, 10, 1, 5, 11])
                elif column == 3:
                    self.assertEqual(ids, [5, 10, 1, 2, 3, 4, 6, 11])
                else:
                    states = [t.status for t in page.rows]
                    self.assertEqual(len(set(states)), 4)
                    self.assertEqual(states, sorted(states, key=page.text_key))
                QTest.mouseClick(header.viewport(), Qt.LeftButton, pos=pos)
                self.assertEqual(header.sortIndicatorOrder(), Qt.DescendingOrder)
                reverse = [t.species for t in page.rows]
                if column == 2:
                    self.assertEqual(reverse, [5, 1, 10, 4, 6, 3, 2, 11])
                elif column == 3:
                    self.assertEqual(reverse, [4, 3, 2, 1, 10, 5, 6, 11])
                elif column == 4:
                    self.assertEqual([t.status for t in page.rows], states[::-1])
                else:
                    self.assertEqual(reverse, ids[::-1])
                for row, t in enumerate(page.rows):
                    self.assertEqual(page.table.item(row, 0).text(), t.name)
                    bar = page.table.cellWidget(row, 2)
                    if t.count >= 0:
                        self.assertEqual(bar.format(), t.progress)
                    else:
                        self.assertIsNone(bar)
                self.assertEqual([slot[1].text() for slot in page.slots], team)
                self.assertEqual(page.targets, [1, 10, 4, 3, 2])
        header.sectionClicked.emit(2)
        page.search.setText("奇波")
        self.assertEqual([t.count for t in page.rows], [0, 17, 23, 24, 49, 50])
        s.tasks[2] = task(2, 30, 514)
        page.render()
        self.assertEqual([t.count for t in page.rows], [17, 23, 24, 30, 49, 50])
        page.close()
        app.processEvents()

    def test_variant_numbers_search_and_natural_order(self):
        app = QApplication.instance() or QApplication([])
        page = TrickPage(Mock(worker=None, capture=None, tasks=None))
        pets = (500871, 500356, 500072, 500754, 500747, 500639)
        page.tasks = {pet: task(pet, 1, box) for box, pet in enumerate(pets, 101)}
        page.sort_by(1)
        self.assertEqual(
            [page.table.item(i, 1).text() for i in range(len(pets))],
            ["49A", "57A", "83A", "83B", "159A", "198"],
        )
        self.assertTrue(
            all(not page.table.item(i, 0).icon().isNull() for i in range(len(pets)))
        )
        self.assertTrue(all(not pic.pixmap().isNull() for pic, _, _ in page.slots))
        for query in ("83b", "500356"):
            page.search.setText(query)
            self.assertEqual([t.species for t in page.rows], [500356])
            self.assertEqual(page.targets, list(pets))
        page.close()
        app.processEvents()

    def test_worker_flags_and_log(self):
        with (
            patch.object(launch, "game_pid", return_value=4),
            patch.object(launch, "reset_log"),
            patch.object(launch, "CANCEL"),
            patch("route_preview.reset_navigation"),
            patch.object(background, "enabled", True),
            patch.object(
                launch.shell, "ShellExecuteEx", return_value={"hProcess": 2}
            ) as start,
        ):
            launch.start(None, tricks=True)
        command = start.call_args.kwargs["lpParameters"]
        for item in ("--background", "--tricks"):
            self.assertIn(item, command)
        self.assertNotIn("--test", command)
        self.assertEqual(important("特技施放 · 1 号位")[0], "战斗")
        self.assertEqual(important("特技进度 · 1 / 50")[0], "进度")
        self.assertEqual(important("特技结束 · 已核对")[0], "成功")
