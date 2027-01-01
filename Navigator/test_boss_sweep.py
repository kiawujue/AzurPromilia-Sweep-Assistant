from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import boss_sweep as bs
import catch_rules
import launch
import model
import tasks
from boss_settings import Policy
from region_bosses import REGION_BOSSES, boss_spawn


class FakeDriver:
    """Simulated clock and authoritative game state, never a real input driver."""
    def __init__(self, remaining, world=100, *, stale=False):
        self.clock = 0
        self.confirmations = 0
        self.stale = stale
        self.remaining = remaining.copy()
        self.frame = model.Frame(1, world, 0, 0, 0, 100, 100, "play",
                                 groups_ready=True, team=(1,), mount=0, daily_known=True,
                                 in_battle=False, top_page="pageMainCity")
        self.calls, self.transfers, self.delays = [], [], []

    def mark_progress(self):
        self.confirmations += 1

    def focus_game(self):
        pass

    def release_inputs(self):
        pass

    def pause(self, delay):
        self.delays.append(delay)
        self.clock += delay

    def wait(self, predicate, timeout=4, msg="", timeout_error=RuntimeError, **kw):
        f = self.frame
        f.groups = {}
        f.boss_counts = {}
        for b in bs.selected(f.world, bs.TYPES):
            if bs.kind(b) != "daily":
                left = self.remaining.get(b.object_id, 0)
                f.boss_counts[b.object_id] = left, bool(left)
            else:
                left = 1
            f.groups[b.object_id] = b.group_id, str(int(bool(left))), "C"
        if predicate(f):
            return f
        raise timeout_error(msg)

    def transfer(self, goal, frame, node):
        self.transfers.append(goal.world)
        self.frame.world = goal.world

    def run_sweep(self, lines, pet, *, boss_target, **kwargs):
        assert lines == [boss_target.line] and pet == boss_target.pet
        assert kwargs["system"] and kwargs["avoid_boss"] and kwargs["include_boss"]
        obj = boss_target.object_id
        w = self.frame.world
        self.calls.append((w, obj))
        if self.stale:
            return
        if boss_target.kind == "日常BOSS":
            model.DAILY_BOSSES[w] = tuple(b for b in model.DAILY_BOSSES[w] if b.object_id != obj)
        else:
            assert self.remaining[obj] > 0
            self.remaining[obj] -= 1


class BossTests(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(model.DAILY_BOSSES, {}, clear=True))

    def run_fake(self, d, types):
        with patch("boss_sweep.time.monotonic", side_effect=lambda: d.clock):
            return bs.execute(d, types, lambda _: None)

    def test_home_on_both_standalone_and_scheduled_boss_startup(self):
        import tracker
        for scheduled in (False, True):
            driver = Mock()
            with (patch("sys.argv", ["tracker.py", "0", "--boss-sweep", "elite"]),
                  patch("skill_guard.Watch"), patch("tracker.release_crossing"),
                  patch("tracker.route_preview.clear_plan"),
                  patch("home_idle.HomeCheck"), patch("home_idle.checkpoint") as check):
                with tracker.sweep_session(driver, scheduled=scheduled, home=True, pause_on_finish=False):
                    check.assert_called_once_with(driver, "BOSS 扫荡启动")
                check.assert_called_once()

    def test_home_check_once_per_boss_only_after_combat_ends(self):
        d = FakeDriver({200585: 2})
        frame = d.frame
        checks = []
        def wait_for_exit(predicate, *args, **kwargs):
            if kwargs.get("timeout") == 90:
                for combat, page in [(True,"pageMainCity"),(False,"pageGetPet")]:
                    frame.in_battle, frame.top_page = combat, page
                    self.assertFalse(predicate(frame))
                frame.in_battle, frame.top_page = False, "pageMainCity"
            return FakeDriver.wait(d, predicate, *args, **kwargs)
        d.wait = wait_for_exit
        with patch.object(bs.home_idle, "checkpoint", side_effect=lambda _, reason: checks.append(reason)):
            self.run_fake(d, ["elite"])
        self.assertEqual(checks, ["BOSS 扫荡 · 角斗蜥 脱战"]*2)

    def test_lua_protocol_rejects_overflow_missing_or_bad_values(self):
        def read(value):
            return model.parse("1\nP\t100\t0\t0\t0\t640\t480\tplay\nBOSS_COUNTS\t1.2\t" + value + "\nEND\t100")
        self.assertEqual(read("200585,4,1;201080,0,0").boss_counts, {200585:(4, True),201080:(0, False)})
        for raw in ("", "200585,6,1", "200585,4,2", "200585,1,1;200585,2,1"):
            self.assertEqual(read(raw).boss_counts, {})

    def test_remaining_is_total_not_extra_and_world_order_is_stable(self):
        d = FakeDriver({200585: 5, 200408: 2, 201080: 3})
        self.assertEqual(self.run_fake(d, ["elite"]), 7)
        self.assertEqual(d.confirmations, 7)
        self.assertEqual(d.calls, [(100,200585), (101,200408)] * 2 + [(100,200585)] * 3)
        self.assertEqual(d.transfers, [101,100,101,100])
        self.assertEqual(d.delays, [60]*4)
        self.assertEqual(d.remaining[201080], 3)

    def test_one_remaining_normal_and_daily_each_once(self):
        daily = model.daily_heads(101, "10001217,9105,500820,1,100,5")[0]
        model.DAILY_BOSSES[101] = (daily,)
        self.assertEqual(boss_spawn(101, daily.object_id, daily.group_id, daily.pet), daily)
        d = FakeDriver({201083:1, 200585:5}, world=101)
        self.assertEqual(self.run_fake(d, ["normal","daily"]), 2)
        self.assertEqual(d.calls, [(101,10001217), (100,201083)])
        self.assertFalse(d.delays)

    def test_two_complete_worlds_and_exhaustion(self):
        d = FakeDriver({b.object_id:5 for b in REGION_BOSSES.values()})
        self.assertEqual(self.run_fake(d, ["normal","elite"]), 135)
        self.assertEqual(Counter(d.calls), Counter({(b.world,b.object_id):5 for b in REGION_BOSSES.values()}))
        self.assertEqual(self.run_fake(d, ["normal","elite"]), 0)

    def test_mixed_continuation_requires_confirmed_quota_and_home_check(self):
        for stale in (True, False):
            d = FakeDriver({200585: 1}, stale=stale)
            d.mixed = Mock(enabled=True)
            events = []
            d.mixed.continue_after_boss.side_effect = lambda *_: events.append("pickup")
            with patch.object(bs, "home_after_boss", side_effect=lambda *_: events.append("home")):
                self.run_fake(d, ["elite"])
            self.assertEqual(events, ["home"] if stale else ["home", "pickup"])

    def test_no_repeat_if_game_did_not_confirm(self):
        d = FakeDriver({200585: 5}, stale=True)
        self.assertEqual(self.run_fake(d, ["elite"]), 0)
        self.assertEqual(d.calls, [(100, 200585)])
        self.assertIn("未确认", d.finish_summary)

    def test_delayed_counter_is_rechecked_before_new_attack(self):
        class LateDriver(FakeDriver):
            late = False

            def run_sweep(self, *args, **kwargs):
                super().run_sweep(*args, **kwargs)
                self.late = True

            def wait(self, predicate, timeout=4, msg="", **kwargs):
                if self.late and self.frame.world == 100:
                    if timeout >= 60:
                        self.late = False
                        self.clock += 60
                    else:
                        super().wait(lambda f: True)
                        self.frame.groups[200585] = (104, "0", "C")
                        self.frame.boss_counts[200585] = self.remaining[200585] + 1, False
                        if predicate(self.frame):
                            return self.frame
                        raise kwargs["timeout_error"]()
                return super().wait(predicate, timeout, **kwargs)

        d = LateDriver({200585:2})
        self.assertEqual(self.run_fake(d, ["elite"]), 2)
        self.assertEqual(d.calls, [(100,200585)] * 2)

    def test_each_target_has_a_route_including_non_pet(self):
        f = FakeDriver({}).frame
        self.assertEqual(bs.kind(REGION_BOSSES[1001003]), "elite")
        for b in REGION_BOSSES.values():
            spot = bs.site(b)
            self.assertFalse(Policy(include=True, avoid=True).blocked(spot))
            self.assertIn(bs.approach(spot, f), model.transfer_nodes(spot.world))

    def test_capture_opt_in_does_not_enable_ordinary_mobs(self):
        spot = bs.site(REGION_BOSSES[1001003])
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            rules = catch_rules.load(path)
            self.assertFalse(catch_rules.for_station(rules, spot))
            catch_rules.save(rules, path, catch_boss=True)
            rules = catch_rules.load(path)
            self.assertTrue(catch_rules.for_station(rules, spot))
            self.assertFalse(catch_rules.active(rules))
            self.assertFalse(catch_rules.for_station(rules, bs.site(REGION_BOSSES[1001001])))

    def test_schedule_and_launch(self):
        item = [0, tasks.BOSS, 0, ["elite", "daily"]]
        self.assertTrue(tasks.valid_step(item))
        self.assertEqual(tasks.normalize_steps([item]), [item])
        for bad in ([], None, "daily", ["fake"], ["daily","daily"]):
            self.assertFalse(tasks.valid_step(item[:3]+[bad]))
        with (patch.object(launch, "game_pid", return_value=1),
              patch.object(launch, "is_elevated", return_value=False),
              patch.object(launch, "CANCEL"), patch.object(launch, "LOG"),
              patch.object(launch.shell, "ShellExecuteEx", return_value={"hProcess": None}) as start):
            launch.start(None, scheduled=True, boss_types=item[-1])
            flags = start.call_args.kwargs["lpParameters"].split()
            self.assertIn("--scheduled", flags)
            self.assertEqual(flags[flags.index("--boss-sweep")+1], "elite,daily")
            self.assertNotIn("--test", flags)
