from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication, QMessageBox

import app
import combat
import launch
import model
import rotation
import route_book as book
import sweep
import tasks
import tracker
from boss_settings import Policy
from path_library import Library
from test_combat import state


class TaskTests(TestCase):
    def test_authorization_only_on_unelevated_start(self):
        with (
            patch.object(launch, "is_elevated", side_effect=[False, True]),
            patch.object(launch.shell, "ShellExecuteEx") as start,
        ):
            with self.assertRaises(SystemExit) as stopped:
                launch.ensure_admin()
            self.assertEqual(stopped.exception.code, 0)
            launch.ensure_admin()
            start.assert_called_once()
            self.assertEqual(start.call_args.kwargs["lpVerb"], "runas")

    def test_shared_locks_and_counts(self):
        catalog = model.spawn_groups()
        a, b = [s for s in catalog.values() if s.world == 100 and s.object_id == 4500062]
        items = [[100, 0, a.pet, None], [100, 0, b.pet, None]]
        with patch.object(
            tasks,
            "resolve_task",
            return_value={"family": False, "pet": b.pet, "sweep": [b.line]},
        ):
            extra = tasks.shared_targets(Mock(catalog=catalog), items, 0, {"sweep": [a.line]})
        self.assertEqual(extra, [(b.line, b.pet)])
        stop = model.encounter(a, a.pet, [(catalog[line], pet) for line, pet in extra])
        f = state()
        f.groups = {a.object_id: (a.group_id, "111", "L")}
        self.assertEqual(model.site_count(stop, f), 3)
        for member in (*a.sites, b):
            f.foes[f.locked] = (member.object_id, member.group_id, member.slot)
            self.assertTrue(combat.matches(stop, f))
        self.assertFalse(combat.matches(a, f))
        f.foes[f.locked] = (a.object_id + 1, a.group_id, 0)
        self.assertFalse(combat.matches(stop, f))
        f.groups[a.object_id] = (a.group_id, "100", "L")
        self.assertEqual(model.site_count(stop, f), 1)
        self.assertEqual(model.site_count(a, f), 0)

    def test_library_deletion(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "map.json"
            old = Path(tmp) / "old.json"
            old.write_text("{}", "utf8")
            lib = Library(path, old)
            lib.save("新路径", {"path": [1]})
            lib.delete(lib.selected)
            self.assertEqual(Library(path, old).selected, "legacy")
            lib.delete("legacy")
            self.assertFalse(Library(path, old).records)
            self.assertTrue(old.exists())

    def test_pages_queue_refresh(self):
        q = QApplication.instance() or QApplication([])
        f = state()
        catalog = {
            line: s
            for line, s in model.spawn_groups().items()
            if s.object_id in (4500229, 4500030, 6100086)
        }
        with (
            TemporaryDirectory() as tmp,
            patch("app.STATE", Path(tmp) / "nav.txt"),
            patch("app.BOSS_SETTING", Path(tmp) / "boss.json"),
            patch("app.spawn_groups", return_value=catalog),
            patch("app.Session"),
            patch("app.Loading.run_task", lambda _, work: work(lambda *args: None)),
            patch.object(book, "CACHE", Path(tmp) / "plans"),
            patch.object(rotation, "load", return_value=rotation.DEFAULT),
            patch("app.game_pid", return_value=1),
            patch("app.read", return_value=f),
            patch(
                "app.Tasks",
                side_effect=lambda host: tasks.Tasks(host, Path(tmp) / "tasks.json"),
            ),
            patch.object(
                sweep,
                "drawing",
                side_effect=lambda w, p, m: Path(tmp) / f"{w}-{p}-{m}.json",
            ),
            patch("tasks.start", side_effect=lambda *a, **kw: Mock()) as start,
            patch("tasks.win32api.GetAsyncKeyState", return_value=0),
            patch("tasks.finished", return_value=True) as finished,
            patch("tasks.win32process.GetExitCodeProcess", return_value=0) as code,
            patch("tasks.monotonic", return_value=100) as clock,
            patch("tasks.CANCEL") as cancel,
        ):
            self.enterContext(patch("tasks.LOG", Path(tmp) / "tracking.log"))
            self.enterContext(patch("launch.LOG", Path(tmp) / "tracking.log"))
            u = app.App()
            u.timer.stop()
            try:
                u.refresh_button.click()
                self.assertFalse(u.refresh_button.isEnabled())
                f.seq += 12
                u.poll()
                self.assertIn("刷新完成", u.message.text())
                u.by_family.click()
                u.search.setText("迅狼")
                entry = u.book[u.world, u.mode][u.pet]
                tasks.library(u.world, u.mode, u.pet).save("用户路径", [entry.legs[0].spot.line])
                u.load_user_path(select=True)
                u.pages.button(1).click()
                self.assertFalse(u.editor.isWindow())
                with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
                    u.editor.apply_button.click()
                self.assertEqual(set(u.editor.roles), set(u.editor.party))
                u.pages.button(3).click()
                self.assertEqual(u.stack.currentIndex(), 3)
                self.assertFalse(u.catch_page.isWindow())
                u.pages.button(2).click()
                t = u.tasks
                self.assertEqual(u.stack.currentIndex(), 2)
                t.name.setText("巡回")
                t.show_add()
                t.route.setCurrentIndex(1)
                t.append()
                t.show_add()
                t.append()
                self.assertEqual(len(t.items), 2)
                t.fold.click()
                self.assertTrue(t.contents.isHidden())
                self.assertFalse(t.interval.isEnabled())
                self.assertFalse(t.interval_label.isEnabled())

                def start_worker(*args, **kwargs):
                    t.tick()
                    return Mock()

                start.side_effect = start_worker
                t.run()
                self.assertEqual(start.call_count, 1)
                self.assertEqual(len(start.call_args.kwargs["sweep"]), 1)
                finished.return_value = False
                t.tick()
                self.assertEqual(start.call_count, 1)
                finished.return_value = True
                t.tick()
                self.assertTrue(start.call_args.kwargs["family"])
                t.tick()
                self.assertEqual(t.phase, "finishing")
                start.assert_called_with(None, pause_only=True, scheduled=True, task_started=t.task_started)
                t.tick()
                self.assertFalse(t.active)
                self.assertEqual(start.call_count, 3)
                self.assertIn("游戏已暂停", t.status.text())
                t.kind.setCurrentIndex(1)
                self.assertTrue(t.interval.isEnabled())
                self.assertTrue(t.interval_label.isEnabled())
                t.interval.setValue(30)
                t.run()
                t.tick()
                clock.return_value = 210
                t.tick()
                start.assert_called_with(None, pause_only=True, scheduled=True, task_started=t.task_started)
                t.tick()
                clock.return_value = 239
                t.tick()
                self.assertEqual(start.call_count, 6)
                self.assertIsNone(t.worker)
                clock.return_value = 240
                t.tick()
                start.assert_called_with(None, resume_only=True, task_started=t.task_started)
                t.tick()
                t.tick()
                self.assertEqual(start.call_count, 8)
                self.assertIn("sweep", start.call_args.kwargs)
                t.stop()
                cancel.touch.assert_called_once()
                t.tick()
                self.assertFalse(t.active)
                t.run()
                code.return_value = 1
                t.tick()
                self.assertFalse(t.active)
                self.assertEqual(start.call_count, 9)
                restored = tasks.Tasks(u, t.file)
                self.assertEqual(restored.items, t.items)
                self.assertEqual(restored.interval.value(), 30)
                u.pages.button(0).click()
                with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
                    u.delete_path()
                self.assertEqual(u.picker.count(), 0)
                self.assertTrue(u.system.isChecked())
                u.pages.button(2).click()
                t.run()
                self.assertFalse(t.active)
                self.assertIn("已删除", t.status.text())
                self.assertEqual(start.call_count, 9)
            finally:
                u.close()
                q.processEvents()


class BossTaskTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = {
            line: s
            for line, s in model.spawn_groups().items()
            if s.world == 100 and s.object_id in (4500011, 201079, 6101616)
        }
        by_id = {s.object_id: s for s in cls.catalog.values()}
        cls.regular, cls.boss, cls.nearby = (by_id[i] for i in (4500011, 201079, 6101616))
        # Place the test spawn inside a different family's arena.
        cls.nearby = replace(cls.nearby, x=cls.boss.x + 10, y=cls.boss.y, z=cls.boss.z)
        cls.catalog[cls.nearby.line] = cls.nearby
        cls.nodes = model.transfer_nodes(100)

    def setUp(self):
        tmp = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(book, "CACHE", tmp / "plans"))
        self.enterContext(
            patch.object(sweep, "drawing", side_effect=lambda w, p, m: tmp / f"{w}-{p}-{m}.json")
        )
        self.host = SimpleNamespace(book={}, pools={100: self.nodes}, catalog=self.catalog.copy())

    def entry(self, spots, policy, mode=book.NAME):
        pet = spots[0].pet if mode == book.NAME else spots[0].chain[-1]
        item = [100, mode, pet, None]
        self.host.book[100, mode] = {
            pet: book.compute(
                spots,
                pet if mode == book.NAME else None,
                set(),
                self.nodes,
                policy=policy,
            )
        }
        return item

    def test_item_flags_reach_launcher_independently(self):
        with (
            patch.object(launch, "game_pid", return_value=1),
            patch.object(launch, "is_elevated", return_value=False),
            patch.object(launch, "CANCEL"),
            patch.object(launch, "LOG"),
            patch.object(launch.shell, "ShellExecuteEx", return_value={"hProcess": None}) as start,
        ):
            for avoid in (False, True):
                for include in (False, True):
                    with self.subTest(include=include, avoid=avoid):
                        item = self.entry([self.regular, self.boss], Policy(include, avoid))
                        args = tasks.resolve_task(self.host, item)
                        self.assertIn(self.regular.line, args["sweep"])
                        self.assertEqual(self.boss.line in args["sweep"], include)
                        launch.start(args["sweep"][0], **args)
                        flags = start.call_args.kwargs["lpParameters"].split()
                        self.assertEqual("--exclude-boss" in flags, not include)
                        self.assertEqual("--avoid-boss" in flags, avoid)

    def test_route_preview_and_interval_commands_never_start_a_combat_test(self):
        with (
            patch.object(launch, "game_pid", return_value=1),
            patch.object(launch, "is_elevated", return_value=False),
            patch.object(launch, "CANCEL"),
            patch.object(launch, "LOG"),
            patch.object(launch.shell, "ShellExecuteEx", return_value={"hProcess": None}) as start,
        ):
            args = tasks.resolve_task(self.host, self.entry([self.regular], Policy()))
            commands = {"--test", "--defense-test", "--test-path", "--pause", "--resume", "--sweep"}
            for line, params, expected in [
                (self.regular.line, {**args, "test_path": True}, {"--sweep", "--test-path"}),
                (self.regular.line, args, {"--sweep"}),
                (None, {"scheduled": True, "pause_only": True}, {"--pause"}),
                (None, {"resume_only": True}, {"--resume"}),
            ]:
                with self.subTest(expected=expected):
                    launch.start(line, **params)
                    self.assertEqual(start.call_args.kwargs["lpVerb"], "open")
                    flags = start.call_args.kwargs["lpParameters"].split()
                    self.assertEqual(commands.intersection(flags), expected)

    def test_user_paths_are_blocked_intact_and_reusable(self):
        a, b = self.regular, self.boss
        item = self.entry([a, b], Policy(False, False))
        lib = tasks.library(*item[:3])
        path = [a.line, [a.x, a.z], b.line]
        lib.save("手绘", path)
        lib.save(
            "录制",
            {
                "schema": 2,
                "sections": [
                    {
                        "lines": [b.line],
                        "cuts": [0, 1],
                        "node": 1000001,
                        "points": [
                            {"x": b.x + dx, "y": b.y, "z": b.z, "riding": True} for dx in (2, 0)
                        ],
                    }
                ],
            },
        )
        original = lib.file.read_bytes()
        for key in lib.records:
            with self.assertRaisesRegex(ValueError, "用户路径.*扫荡 BOSS"):
                tasks.resolve_task(self.host, [*item[:3], key])
        self.entry([a, b], Policy(True, True))
        draw, recorded = [tasks.resolve_task(self.host, [*item[:3], key]) for key in lib.records]
        self.assertEqual(draw["drawing"], path)
        self.assertEqual(recorded["recorded"], lib.selected)
        for key, original_plan in zip(lib.records, (draw, recorded)):
            self.assertEqual(tasks.resolve_task(self.host, [*item[:3], key], mixed=True), original_plan)
        self.assertEqual(tasks.resolve_task(self.host, item, mixed=True),
                         tasks.resolve_task(self.host, item))
        self.assertEqual(lib.file.read_bytes(), original)

    def test_other_boss_zone_blocks_user_stop_even_when_boss_sweeps_enabled(self):
        item = self.entry([self.nearby], Policy(True, True))
        lib = tasks.library(*item[:3])
        lib.save("穿越", [self.nearby.line])
        item[3] = lib.selected
        with self.assertRaisesRegex(ValueError, "绕开其他 BOSS"):
            tasks.resolve_task(self.host, item)
        self.entry([self.nearby], Policy(True, False))
        self.assertEqual(tasks.resolve_task(self.host, item)["sweep"], [self.nearby.line])

    def test_shared_boss_requires_both_tasks_to_allow_it(self):
        boss = self.boss
        stop = replace(self.regular, x=boss.x, y=boss.y, z=boss.z)
        self.host.catalog[stop.line] = stop
        for own, other in ((False, True), (True, False), (True, True)):
            items = [
                self.entry([stop], Policy(own, False)),
                self.entry([boss], Policy(other, False), book.FAMILY),
            ]
            args = tasks.resolve_task(self.host, items[0])
            self.assertEqual(
                tasks.shared_targets(self.host, items, 0, args),
                [(boss.line, None)] if own and other else [],
            )
        # An obsolete shared argument cannot reintroduce an excluded boss in the worker.
        groups = tracker.SweepGroups(self.host.catalog, [(boss, None)], Policy(False, False))
        encounter = groups.at(stop, stop.pet, state())
        self.assertEqual(encounter.sites, stop.sites)

    def test_excluding_boss_also_removes_its_family_exemption_when_avoiding(self):
        boss = self.boss
        stop = replace(self.regular, x=boss.x + 5, y=boss.y, z=boss.z)
        item = self.entry([stop], Policy(False, True))
        with self.assertRaisesRegex(ValueError, "BOSS"):
            tasks.resolve_task(self.host, item)
        lib = tasks.library(*item[:3])
        lib.save("同族首领附近", [stop.line])
        item[3] = lib.selected
        with self.assertRaisesRegex(ValueError, "绕开其他 BOSS"):
            tasks.resolve_task(self.host, item)
        for policy in (Policy(False, False), Policy(True, True)):
            self.entry([stop], policy)
            self.assertEqual(tasks.resolve_task(self.host, item)["sweep"], [stop.line])

    def test_shared_boss_exemption_belongs_to_current_target(self):
        boss = self.boss
        # A stale caller may still send a stop beside another species' boss.
        juvenile = replace(self.regular, pet=boss.chain[0])
        for regular in (self.regular, juvenile, self.nearby):
            stop = replace(regular, x=boss.x, y=boss.y, z=boss.z)
            self.host.catalog[stop.line] = stop
            for avoid in (False, True):
                policy = Policy(True, avoid)
                items = [
                    [100, book.NAME, stop.pet, None],
                    self.entry([boss], policy, book.FAMILY),
                ]
                args = {"sweep": [stop.line], "avoid_boss": avoid, "include_boss": True}
                allowed = not avoid or boss.pet in stop.chain
                self.assertEqual(
                    tasks.shared_targets(self.host, items, 0, args),
                    [(boss.line, None)] if allowed else [],
                )
                groups = tracker.SweepGroups(self.host.catalog, [(boss, None)], policy)
                encounter = groups.at(stop, stop.pet, state())
                self.assertEqual(boss in encounter.sites, allowed)

    def test_worker_checks_stops_before_input_and_routes_with_target_family(self):
        boss = self.boss
        pin = model.nearest(boss, self.nodes)
        frame = replace(
            state(),
            forward=(0, 0, 1),
            x=pin.x,
            y=pin.y,
            z=pin.z,
            groups={boss.object_id: (boss.group_id, "0", "C")},
            locked=0,
        )
        driver = object.__new__(tracker.Driver)
        driver.wait = Mock(return_value=frame)
        driver.prepare_opener = lambda plan, current, **kwargs: current
        driver.guard = driver.pause = driver.focus_game = driver.transfer = Mock()
        with (
            patch.object(tracker, "spawn_groups", return_value=self.catalog),
            patch.object(tracker, "log"),
            patch.object(tracker, "Travel") as travel,
            patch.object(tracker, "fight_site") as fight,
            patch.object(rotation, "load", return_value=rotation.DEFAULT),
            patch.object(tracker.catch_rules, "load", return_value=[]),
            patch.object(sweep, "plan", wraps=sweep.plan) as plan,
            patch.object(tracker.safe_route, "legs", wraps=tracker.safe_route.legs) as legs,
            patch.object(tracker.safe_route, "flight", wraps=tracker.safe_route.flight) as flight,
        ):
            for spot, policy in (
                (boss, Policy(False, False)),
                (self.nearby, Policy(True, True)),
            ):
                with self.assertRaisesRegex(ValueError, "BOSS"):
                    driver.run_sweep(
                        [spot.line],
                        spot.pet,
                        [spot.line],
                        pin.id,
                        [pin.id],
                        include_boss=policy.include,
                        avoid_boss=policy.avoid,
                    )
            driver.focus_game.assert_not_called()
            travel.assert_not_called()
            # The zone/permission checks below require a non-empty leg at launch.
            present = replace(frame, groups={boss.object_id: (boss.group_id, "1", "L")})
            driver.wait.side_effect = [present, present, frame]
            driver.run_sweep([boss.line], boss.pet, [boss.line], pin.id, [pin.id], avoid_boss=True)
            driver.wait.side_effect = None
            self.assertTrue(legs.call_args.kwargs["include_boss"])
            self.assertEqual(flight.call_args.kwargs["pet"], boss.pet)
            travel.return_value.run.assert_called_once()
            driver.run_sweep(
                [self.regular.line], self.regular.pet, avoid_boss=True, include_boss=False
            )
            self.assertFalse(plan.call_args.kwargs["include_boss"])
            self.assertFalse(legs.call_args.kwargs["include_boss"])
            self.assertIsNone(flight.call_args.kwargs["pet"])
            fight.assert_not_called()
