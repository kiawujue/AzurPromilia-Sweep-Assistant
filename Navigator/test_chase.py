from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

import win32con as vk

import combat
import model
import rotation as rot
import tracker
from test_combat import CLASSIC, Sim, state

W, D = ord("W"), ord("D")
SHIFT = vk.VK_SHIFT
SPACE = vk.VK_SPACE


class ChaseTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spot = next(s for s in model.spawn_groups().values() if s.object_id == 4500229)

    def setUp(self):
        self.enterContext(patch.object(rot, "DEFAULT", CLASSIC))
        site = self.spot.sites[0]
        self.mob = model.Monster(94401, site.pet, site.x, site.y, site.z)
        self.f = replace(
            state(),
            x=site.x,
            y=site.y,
            z=site.z - 14,
            scanned=True,
            monsters={94401: self.mob},
            forward=(0, 0, 1),
            in_battle=True,
        )
        self.sim = Sim(self.f)
        self.enterContext(patch.object(combat, "time", self.sim))
        self.b = combat.Battle(
            Mock(spot=self.spot, pet=site.pet), Mock(), rot.DEFAULT, inputs=self.sim
        )
        self.b.observe = lambda: self.f

    def test_same_nearby_attack_first_then_optional_lock_for_all_plans(self):
        for boss, mimic in [(False,False),(True,False),(False,True)]:
            f = replace(self.f, locked=0, z=self.mob.z-3, attackers={94401}, grounded=True)
            sim = Sim(f)
            with patch.object(combat, "time", sim):
                b = combat.Battle(Mock(spot=self.spot),Mock(),rot.DEFAULT,inputs=sim)
                b.observe = lambda: f
                b.boss_station = boss
                if mimic:
                    b.attacker, b.spot = tracker.active_attacker(f,chest=True)
                    b.sweep_station = None
                b.engage()
                b.confirm_opening()
                b.wait(.3)
                self.assertEqual(sim.down,[])
                b.tap("left")
                b.wait(.4)
                self.assertEqual(sim.down,["left","middle"])
                self.assertEqual(b.enemy,94401)
                self.assertFalse(sim.held)

    def test_sticky_wrong_lock_does_not_interrupt_rotation(self):
        self.f.z = self.mob.z-3
        self.f.locked = 99
        self.f.foes[99] = (12345,12345,1)
        self.f.grounded = True
        self.sim.on_press = lambda k: setattr(self.f, "locked", 99)
        self.b.engage()
        self.b.confirm_opening()
        for _ in range(6):
            self.b.tap("left")
            self.b.wait(.6)
        self.assertEqual(self.sim.down[0],"left")
        self.assertEqual(self.sim.down.count("left"),6)
        self.assertEqual(self.sim.down.count("middle"),1)
        self.assertEqual(self.b.enemy,94401)
        self.assertFalse(self.sim.held)

    def test_mislock_never_raises_route_retry(self):
        driver = Mock(spot=self.spot)
        self.f.attackers = {94401}
        with patch("tracker.Battle") as battle,patch("tracker.log"):
            battle.return_value.mislocked = True
            battle.return_value.run.side_effect = combat.OpeningFailed("无掉血")
            with self.assertRaises(tracker.CombatStalled):
                tracker.finish_combat(driver, rot.DEFAULT, [], set(), self.f, chest=True)
        driver.transfer.assert_not_called()

    def advance(self):
        sleep = self.sim.sleep

        def move(dt):
            if W in self.sim.held:
                self.f.z += dt * (14 if SHIFT in self.sim.held else 6)
            sleep(dt)

        self.sim.sleep = move

    def test_lua_attacker_requires_full_combat_scan_and_hostile_entity(self):
        rows = "7\nP\t100\t0\t0\t0\t1920\t1080\tplay\nTEAM\t0\t101\t0\t1\n"
        rows += "E\t94401\t0\t2\t0\t0\nATTACKER\t94401\nSCAN\t1\n"
        self.assertEqual(tracker.active_attacker(model.parse(rows + "END\t100"))[0], 94401)
        f = model.parse(rows + "FOE\t94401\t4500229\t5260\t0\nEND\t100")
        self.assertEqual(tracker.active_attacker(f)[0], 94401)
        self.assertIsNone(tracker.active_attacker(replace(f, scanned=False)))
        self.assertIsNone(tracker.active_attacker(replace(f, in_battle=False)))

    def test_cleanup_ignores_bystander_and_chases_active_enemy_after_site_cleared(self):
        self.advance()
        self.f.locked = 0
        self.f.groups[4500229] = (5260, "000", "L")
        self.f.monsters[94402] = replace(self.mob, entity=94402, z=self.f.z + 1)
        self.f.foes[94402] = (4500229, 5260, 1)
        self.assertIsNone(tracker.active_attacker(self.f))
        self.f.attackers = {94401}
        self.b.attacker, self.b.spot = tracker.active_attacker(self.f)
        self.b.progress.opened = True
        self.b.acquire()
        self.b.confirm_opening()
        self.assertEqual(self.b.enemy, 94401)
        self.assertIn("middle", self.sim.down)
        self.assertIn(W, self.sim.down)
        self.assertLessEqual(self.mob.z - self.f.z, 9)
        self.f.in_battle = False
        with self.assertRaises(combat.NoTarget):
            self.b.poll()

    def test_cleanup_restores_route_after_two_out_of_combat_frames(self):
        driver = Mock(spot=self.spot)
        self.f.attackers = {94401}
        quiet = replace(self.f, in_battle=False, locked=0)
        driver.wait.side_effect = [quiet, replace(quiet, seq=quiet.seq + 1)]
        driver.prepare_opener.return_value = quiet
        with patch("tracker.Battle") as battle, patch("tracker.log"):
            tracker.finish_combat(driver, rot.DEFAULT, [], set(), self.f)
            battle.return_value.run.assert_called_once()
            self.assertEqual(battle.return_value.attacker, 94401)
        self.assertEqual(driver.wait.call_count, 2)

    def test_spawned_mimic_without_group_requires_confirmed_attacker_identity(self):
        self.f.locked = 0
        self.f.z = self.mob.z - 4
        self.f.foes = {}
        self.f.monsters[94401] = replace(self.mob, pet=0)
        self.f.monsters[99] = replace(self.mob, entity=99, z=self.f.z + 1)
        self.assertIsNone(tracker.active_attacker(self.f, chest=True))
        self.f.attackers = {94401}
        self.assertEqual(tracker.active_attacker(self.f)[0], 94401)
        self.b.attacker, self.b.spot = tracker.active_attacker(self.f, chest=True)
        self.b.acquire()
        self.b.confirm_opening()
        self.assertEqual(self.b.enemy, 94401)
        self.assertFalse(combat.matches(self.b.spot, replace(self.f, locked=99)))
        self.assertFalse(combat.matches(self.b.spot, replace(self.f, in_battle=False)))
        self.assertEqual(self.sim.down, ["middle", W])

    def test_chest_waits_for_spawn_then_fights_without_capturing_and_restores_route(self):
        driver = Mock(spot=self.spot)
        self.f.attackers = {94401}
        self.f.foes = {}
        quiet = replace(self.f, in_battle=False, locked=0)
        driver.wait.side_effect = [self.f, quiet, replace(quiet, seq=quiet.seq + 1)]
        driver.prepare_opener.return_value = quiet
        early = replace(self.f, attackers=set(), locked=0)
        with patch("tracker.Battle") as battle, patch("tracker.Catcher") as catch, patch("tracker.log"):
            result = tracker.Driver.finish_chest_battle(driver, rot.DEFAULT, early)
            battle.return_value.run.assert_called_once()
            self.assertEqual(battle.return_value.attacker, 94401)
            catch.assert_not_called()
        self.assertIs(result, quiet)
        self.assertIs(driver.spot, self.spot)
        driver.prepare_opener.assert_called_once()
        self.assertIs(driver.spot, self.spot)

    def add_close_member(self):
        self.f.monsters[94402] = replace(
            self.mob, entity=94402, pet=self.spot.sites[1].pet, z=self.f.z + 3
        )
        self.f.foes[94402] = (4500229, 5260, 1)

    def test_valid_lock_at_nine_metres_keeps_attacking_without_middle_click(self):
        self.f.z = self.mob.z - 9
        self.add_close_member()
        self.f.attackers = {94401, 94402}
        self.assertEqual(tracker.active_attacker(self.f)[0], 94401)
        self.b.acquire()
        self.b.cast("e")
        self.assertEqual(self.b.enemy, 94401)
        self.assertEqual(self.sim.down, [ord("E")])

    def test_keep_locked_station_member_at_twelve_and_walk_to_attack_range(self):
        self.f.z = self.mob.z - 12
        self.add_close_member()
        self.f.attackers = {94401, 94402}
        self.assertEqual(tracker.active_attacker(self.f)[0], 94401)
        self.advance()
        self.b.acquire()
        self.b.cast("e")
        self.assertEqual(self.b.enemy, 94401)
        self.assertNotIn("middle", self.sim.down)
        self.assertIn(W, self.sim.down)
        self.assertLessEqual(self.mob.z - self.f.z, 9)
        self.assertFalse(self.sim.held)

    def test_group_lock_outside_attack_range_survives_before_aggro_is_reported(self):
        self.f.z = self.mob.z - 11.6
        self.add_close_member()
        self.f.attackers = {94402}
        self.advance()
        self.b.acquire()
        self.b.confirm_opening()
        self.assertEqual(self.b.enemy, 94401)
        self.assertNotIn("middle", self.sim.down)
        self.assertLessEqual(self.mob.z - self.f.z, 7)

    def test_new_lock_on_other_sweep_member_before_aggro_keeps_game_lock(self):
        self.f.z = self.mob.z - 11.6
        self.add_close_member()
        self.f.attackers = {94402}
        self.f.locked = 0
        self.b.poll(False)
        self.assertEqual(self.b.attacker, 94402)
        self.f.locked = 94401
        self.sim.sleep(0.02)
        self.b.acquire()
        self.assertEqual(self.b.enemy, 94401)
        self.assertFalse(self.sim.down)

    def test_out_of_range_lock_replaced_only_within_nine_metres(self):
        self.add_close_member()
        self.f.attackers = {94401, 94402}
        near = self.f.monsters[94402]
        self.f.monsters[94402] = replace(near, z=self.f.z + 9.01)
        self.assertEqual(tracker.active_attacker(self.f, self.spot)[0], 94401)
        self.assertIsNone(self.b.closer_target(self.f))
        self.f.monsters[94402] = replace(near, z=self.f.z + 9)
        self.assertEqual(tracker.active_attacker(self.f, self.spot)[0], 94402)
        self.assertEqual(self.b.closer_target(self.f).entity, 94402)

    def test_nearest_combatant_takes_priority_beyond_twelve_metres(self):
        self.f.z = self.mob.z - 12.01
        self.add_close_member()
        self.f.attackers = {94401, 94402}
        self.assertEqual(tracker.active_attacker(self.f)[0], 94402)

        def change(key):
            if key == "middle":
                self.f.locked = 0 if self.sim.down.count(key) == 1 else 94402

        self.sim.on_press = change
        self.b.acquire()
        self.b.cast("e")
        self.assertEqual(self.b.enemy, 94402)
        self.assertEqual(self.sim.down, ["middle", "middle", ord("E")])

    def test_transfer_distant_lock_without_wrong_lock_walk(self):
        self.b.acquire()
        self.add_close_member()
        self.assertEqual(tracker.active_attacker(self.f, self.spot)[0], 94402)

        def change(key):
            if key == "middle":
                self.f.locked = 0 if self.sim.down.count(key) == 1 else 94402

        self.sim.on_press = change
        self.b.cast("e")
        self.assertEqual(self.b.enemy, 94402)
        self.assertEqual(self.sim.down, [ord("E")])

    def add_attacker(self, entity, distance):
        self.f.monsters[entity] = replace(self.mob, entity=entity, z=self.f.z + distance)
        self.f.foes[entity] = (4500999, 5123, entity - 92822)
        self.f.attackers.add(entity)

    def test_inactive_station_and_bystander_lose_to_nearest_engaged_enemy(self):
        self.f.z = self.mob.z - 1
        self.f.locked = 0
        self.add_attacker(92822, 5)
        self.add_attacker(92824, 2.5)
        self.f.monsters[99] = replace(self.mob, entity=99, z=self.f.z + 0.8)
        self.f.foes[99] = (4500999, 5123, 3)
        self.assertEqual(tracker.active_attacker(self.f, self.spot)[0], 92824)
        self.sim.on_press = lambda _: setattr(self.f, "locked", 92824)
        self.b.acquire()
        self.assertEqual(self.b.enemy, 92824)
        self.assertIs(self.b.driver.spot, self.spot)
        self.assertEqual(self.sim.down, ["middle"])

    def test_partial_lock_data_waits_for_aggro_before_cancel(self):
        self.f.z = self.mob.z - 4
        self.f.locked = 0
        sleep = self.sim.sleep

        def press(key):
            self.assertEqual(key, "middle")
            self.f.locked = 92824
            self.f.foes[92824] = (4500999, 5123, 2)
            self.f.scanned = False

        def scan(dt):
            sleep(dt)
            if self.sim.t >= 0.15:
                self.f.scanned = True
                self.add_attacker(92824, 1.7)

        self.sim.on_press = press
        self.sim.sleep = scan
        self.b.acquire()
        self.assertEqual(self.b.enemy, 92824)
        self.assertEqual(self.sim.down, ["middle"])
        self.assertFalse(self.sim.held)

    def test_new_aggro_waits_for_lock_loss_then_returns_to_unfinished_station(self):
        self.f.z = self.mob.z - 4
        plan = replace(rot.DEFAULT, steps=(rot.Step(rot.XIAOYU, "heavy"),))
        hits = []
        intended = []
        original = combat.Battle.tap

        def tap(battle, key, *args, **kwargs):
            if key == "left":
                intended.append(battle.enemy)
            return original(battle, key, *args, **kwargs)

        def change(key):
            self.assertLess(self.sim.t, 10)
            if key == "middle":
                self.assertNotIn("left", self.sim.held)
                self.f.locked = [92824, 94401][self.sim.down.count("middle") - 1]
            if key != "left":
                return
            hits.append(self.f.locked)
            if len(hits) == 1:
                self.add_attacker(92824, 2)
                self.f.seq += 1
            elif len(hits) == 2:
                self.f.locked = 0
                self.f.seq += 1
            elif len(hits) == 3:
                self.f.in_battle = False
                self.f.locked = 0
                self.f.attackers.clear()
                self.f.monsters.pop(92824)
            else:
                self.f.groups[4500229] = (5260, "000", "L")

        self.sim.on_press = change
        with (
            patch("tracker.log"),
            patch("tracker.remaining", return_value=1) as check,
            patch.object(combat.Battle, "tap", tap),
            patch.object(combat.Battle, "observe", return_value=self.f),
            patch.object(combat, "Inputs", return_value=self.sim),
        ):
            self.assertTrue(tracker.fight_site(self.b.driver, plan))
        self.assertEqual(intended, [94401, 94401, 92824, 94401])
        self.assertEqual(hits, [94401, 94401, 0, 0])
        check.assert_called_once()
        self.assertIs(self.b.driver.spot, self.spot)
        self.assertFalse(self.sim.held)

    def test_cleanup_keeps_confirmed_enemy_while_distances_swap(self):
        self.add_attacker(92822, 4)
        self.add_attacker(92824, 2)
        self.f.locked = 92822
        for chest in (True, False):
            choice = tracker.active_attacker(self.f, self.spot, chest=chest)
            self.assertEqual(choice[0], 92822)
        self.b.attacker, self.b.spot = choice
        self.b.attacker_choice = Mock(side_effect=lambda f: tracker.active_attacker(f, self.spot))
        self.b.acquire()
        for distance in (3.1, 4.3, 5.1, 6.5, 3.0):
            self.add_attacker(92822, distance)
            self.add_attacker(92824, 8 - distance)
            self.sim.sleep(0.1)
            self.b.poll()
        self.f.attackers.discard(92822)
        self.sim.sleep(0.1)
        self.b.cast("e")
        self.assertEqual(self.sim.down, [ord("E")])
        self.b.attacker_choice.assert_not_called()
        self.f.locked = 0
        self.sim.sleep(0.1)
        with self.assertRaises(combat.NoTarget):
            self.b.poll()
        self.assertEqual(self.b.attacker_choice(self.f)[0], 92824)

    def test_dead_target_is_excluded_even_if_last_lock_is_still_in_scan(self):
        self.f.z = self.mob.z - 1
        self.f.target_hp = (94401, 0)
        self.f.attackers = {94401}
        self.add_attacker(92822, 5)
        self.add_attacker(92824, 2)
        self.assertEqual(tracker.active_attacker(self.f, self.spot)[0], 92824)

        def change(key):
            if key == "middle":
                self.f.locked = 0 if self.sim.down.count(key) == 1 else 92824

        self.sim.on_press = change
        self.b.acquire()
        self.b.cast("e")
        self.assertEqual(self.b.enemy, 92824)
        self.assertEqual(self.sim.down, ["middle", "middle", ord("E")])

    def test_capture_protection_still_preempts_foreign_attacker(self):
        self.f.z = self.mob.z - 4
        self.add_attacker(92824, 2)
        self.b.protect = Mock(side_effect=tracker.CapturePending)
        with self.assertRaises(tracker.CapturePending):
            self.b.run()
        self.assertFalse(self.sim.down)
        self.assertFalse(self.sim.held)

    def test_verified_hovering_attacker_allows_defending_at_four_metres_height(self):
        self.f.z = self.mob.z - 4
        self.f.monsters[94401] = replace(self.mob, y=self.mob.y + 4.1)
        self.f.attackers = {94401}
        self.add_close_member()
        self.b.attacker, self.b.spot = tracker.active_attacker(self.f)
        self.assertEqual(self.b.attacker, 94401)
        self.b.acquire()
        self.b.confirm_opening()
        self.b.cast("e")
        self.assertEqual(self.sim.down, [W, ord("E")])

    def test_short_knockup_keeps_lock_and_waits_until_target_lands(self):
        self.f.z = self.mob.z - 6
        self.b.acquire()
        self.f.monsters[94401] = replace(self.mob, y=self.mob.y + 4)
        self.sim.sleep(0.01)

        def observe():
            if self.sim.t >= 0.43:
                self.f.monsters[94401] = self.mob
            return self.f

        self.b.observe = observe
        self.b.cast("e")
        self.assertGreaterEqual(self.sim.t, 0.43)
        self.assertEqual(self.sim.down, [ord("E")])

    def test_verified_attacker_below_ledge_can_be_locked_and_fought(self):
        self.f.z = self.mob.z - 4
        self.f.monsters[94401] = replace(self.mob, y=self.mob.y - 4.4)
        self.f.attackers = {94401}
        self.b.attacker, self.b.spot = tracker.active_attacker(self.f)
        self.b.acquire()
        self.b.confirm_opening()
        self.b.cast("e")
        self.assertEqual(self.sim.down, [W, ord("E")])

    def test_switch_on_same_lock_does_not_step(self):
        self.f.z = self.mob.z - 5
        self.b.acquire()
        self.b.confirm_opening()
        self.b.switch(rot.MAPLE)
        self.b.cast("e")
        self.assertEqual(self.sim.down, [W, 51, ord("E")])

    def test_switch_can_cast_on_same_close_lock_with_offset_camera(self):
        self.f.z = self.mob.z - 3
        self.b.acquire()
        self.b.confirm_opening()
        self.b.switch(rot.MAPLE)
        self.f.forward = (0.7, 0, 0.7)
        self.b.cast("e")
        self.assertEqual(self.sim.down, [W, 51, ord("E")])

    def test_e_during_q_retries_once_only_if_no_cooldown(self):
        self.f.z = self.mob.z - 4
        self.b.acquire()
        self.b.confirm_opening()
        actor = self.f.current
        self.f.skill_cooldowns[actor] = {"e": 0}
        self.f.team = tuple(replace(h, q_active=1) for h in self.f.team)
        self.b.cast("e")
        self.assertEqual(self.sim.down, [W, ord("E"), ord("E")])

        def confirm(key):
            if key == ord("E"):
                self.f.skill_cooldowns[actor] = {"e": 1}

        self.sim.on_press = confirm
        self.b.cast("e")
        self.assertEqual(self.sim.down.count(ord("E")), 3)

    def test_unaware_member_can_be_approached_during_combat(self):
        self.advance()
        self.assertFalse(self.f.attackers)
        self.b.attacker, self.b.spot = tracker.active_attacker(self.f, self.spot)
        self.b.unaware = True
        self.b.progress.opened = True
        self.b.acquire()
        self.b.confirm_opening()
        self.assertLessEqual(self.mob.z - self.f.z, 7)
        self.assertFalse(self.sim.held)

    def test_lingering_battle_leaves_on_first_empty_full_scan(self):
        driver = Mock(spot=self.spot)
        empty = replace(self.f, locked=0, monsters={})
        driver.wait.return_value = empty
        with patch("tracker.log"), patch("tracker.Battle") as battle:
            result = tracker.finish_combat(
                driver, rot.DEFAULT, [], set(), replace(empty, scanned=False)
            )
            self.assertIs(result, empty)
            battle.assert_not_called()
        self.assertEqual(driver.wait.call_count, 1)
        driver.prepare_opener.assert_not_called()

    def test_empty_scan_during_fight_does_not_retry_stale_group_mask(self):
        self.f.locked = 0
        self.f.monsters.clear()
        driver = Mock(spot=self.spot)
        with patch("tracker.Battle", return_value=self.b), patch("tracker.log"):
            self.assertFalse(tracker.fight_site(driver, rot.DEFAULT))
        self.assertTrue(self.b.missing)
        self.assertFalse(self.b.cleared)
        driver.wait.assert_not_called()
        self.assertFalse(self.sim.down)

    def test_chase_before_skill_and_release_before_input(self):
        self.advance()
        self.b.acquire()

        def check(key):
            if key == ord("E"):
                self.assertEqual(self.sim.held, {key})

        self.sim.on_press = check
        self.b.cast("e")
        self.assertEqual(self.sim.down, [W, SHIFT, ord("E")])
        self.assertLessEqual(self.mob.z - self.f.z, combat.CHASE_STOP)
        self.assertGreater(self.mob.z - self.f.z, 6)
        self.assertLess(self.sim.released[0][1], self.sim.released[1][1])
        self.assertFalse(self.sim.held)

    def test_verified_distant_attacker_moves_before_first_camera_alignment(self):
        self.advance()
        self.f.locked = 0
        self.f.attackers = {94401}
        self.b.attacker = 94401
        distances = []
        aim = self.b.face_target

        def aligned(frame):
            distances.append(self.mob.z - frame.z)
            return aim(frame)

        self.b.face_target = aligned
        self.b.acquire()
        self.assertLessEqual(distances[0], 9)
        self.assertGreater(distances[0], 8.7)
        self.assertLess(self.sim.down.index(W), self.sim.down.index("middle"))
        self.assertFalse(self.sim.held)

    def test_lock_at_nine_then_approach_seven_before_first_attack(self):
        self.advance()
        self.f.z = self.mob.z - 9
        self.f.locked = 0
        self.b.acquire()
        self.assertEqual(self.sim.down, ["middle"])
        self.b.confirm_opening()
        self.b.cast("e")
        self.assertEqual(self.sim.down, ["middle", W, SHIFT, W, ord("E")])
        self.assertLessEqual(self.mob.z - self.f.z, 7)
        self.assertGreater(self.mob.z - self.f.z, 6)
        self.assertFalse(self.sim.held)

    def test_seven_to_open_and_nine_during_battle(self):
        self.f.z = self.mob.z - 8.9
        self.f.in_battle = False
        self.b.acquire()
        self.assertFalse(self.b.within_reach(self.f))
        self.f.in_battle = True
        self.b.poll()
        self.assertFalse(self.b.within_reach(self.f, opening=True))
        self.b.cast("e")
        self.assertEqual(self.sim.down, [ord("E")])
        self.f.z = self.mob.z - 9.1
        self.advance()
        self.b.cast("e")
        self.assertEqual(self.sim.down, [ord("E"), W, ord("E")])
        self.assertLessEqual(self.mob.z - self.f.z, 9)
        self.assertFalse(self.sim.held)

    def test_relock_after_opening_keeps_nine_metre_combat_range(self):
        self.f.z = self.mob.z - 8.5
        self.b.progress.opened = True
        self.b.acquire()
        self.b.confirm_opening()
        self.assertFalse(self.sim.down)
        self.assertFalse(self.sim.held)

    def test_nearby_off_axis_lock_attacks_without_spacing_or_turning(self):
        self.f.z = self.mob.z - 1.9
        self.f.forward = (0.7, 0, 0.7)
        self.b.progress.opened = True
        self.b.acquire()
        self.b.confirm_opening()
        self.b.action(rot.Step(rot.XIAOYU, "attack"))
        self.assertEqual(self.sim.down, ["left"])
        self.assertFalse(self.sim.held)

    def test_turn_then_step_before_attack(self):
        self.f.z = self.mob.z - 4
        self.f.forward = (1, 0, 0)
        self.sim.turn = lambda dx: setattr(self.f, "forward", (0, 0, 1))
        self.b.acquire()
        self.b.confirm_opening()
        self.b.cast("e")
        self.assertEqual(self.sim.down, [W, ord("E")])
        self.assertFalse(self.sim.held)

    def test_blocked_chase_cannot_attack_from_afar(self):
        self.b.acquire()
        with self.assertRaises(combat.RetrySegment):
            self.b.action(rot.Step(rot.XIAOYU, "attack"))
        self.assertEqual(self.sim.down, [W, SHIFT, SPACE, SPACE])
        self.assertFalse(self.sim.held)

    def test_wolf_family_locks_closest_live_form_at_this_stop(self):
        spot = next(
            s for s in model.spawn_groups().values() if s.world == 100 and s.object_id == 4500031
        )
        self.f.locked = 0
        self.f.groups = {spot.object_id: (spot.group_id, "111", "L")}
        self.f.foes = {
            94401: (4500031, 5157, 1),
            94402: (4500031, 5157, 2),
            94403: (4500056, 5156, 0),
        }
        self.f.monsters = {
            94402: model.Monster(94402, 500001, self.f.x + 8, self.f.y, self.f.z),
            94403: model.Monster(94403, 500001, self.f.x + 1, self.f.y, self.f.z),
            94401: model.Monster(94401, 500092, self.f.x, self.f.y, self.f.z + 4.4),
        }
        driver = Mock(spot=model.encounter(spot, None, []), pet=None)
        battle = combat.Battle(driver, Mock(), rot.DEFAULT, inputs=self.sim)
        battle.observe = lambda: self.f
        self.assertTrue(tracker.live_member(driver.spot, self.f))
        self.assertFalse(tracker.live_member(driver.spot, replace(self.f, scanned=False)))
        battle.acquire()
        battle.confirm_opening()
        self.assertEqual(battle.enemy, 94401)
        self.assertEqual(self.sim.down, ["middle", W])
        self.assertLess(self.sim.t, 0.2)

    def test_closer_member_during_approach_does_not_restart_battle(self):
        self.advance()
        self.f.locked = 0
        self.f.foes[94402] = (4500229, 5260, 1)
        sleep = self.sim.sleep

        def appear(dt):
            sleep(dt)
            if W in self.sim.held and not self.f.locked:
                self.f.monsters[94402] = replace(self.mob, entity=94402, z=self.f.z + 6)

        def choose(key):
            if key == "middle":
                self.assertEqual(self.b.pursuit_target.entity, 94402)
                self.f.locked = 94402

        self.sim.sleep = appear
        self.sim.on_press = choose
        self.b.acquire()
        self.b.confirm_opening()
        self.assertEqual(self.sim.down, [W, "middle", W])
        self.assertEqual(self.b.enemy, 94402)

    def test_valid_lock_with_camera_offset_taps_w(self):
        self.f.z = self.mob.z - 4
        self.f.forward = (0.35, 0, 0.94)
        self.b.acquire()
        self.b.confirm_opening()
        self.assertEqual(self.sim.down, [W])
        self.assertAlmostEqual(self.sim.t, combat.FACE_TAP)

    def test_follow_moving_target_between_hits(self):
        self.advance()
        self.f.z = self.mob.z - 2
        self.b.acquire()

        def flee(key):
            if key == "left" and len(self.sim.down) == 1:
                self.f.monsters[94401] = replace(self.mob, z=self.mob.z + 13)

        self.sim.on_press = flee
        self.b.action(rot.Step(rot.XIAOYU, "attack", count=2, interval=0.3))
        self.assertEqual(self.sim.down, ["left", W, SHIFT, "left"])
        self.assertFalse(self.sim.held)

    def test_ignore_unrelated_lock(self):
        self.f.locked = 99
        self.f.monsters[99] = replace(self.mob, entity=99, x=self.f.x + 11, z=self.f.z)
        self.f.foes[99] = (4500999, 5260, 0)
        self.b.acquire()
        self.assertEqual(self.b.enemy, 94401)
        self.assertEqual(self.sim.down, ["middle"])
        self.assertFalse(self.sim.held)

    def test_wrong_lock_walks_before_relocking(self):
        self.advance()
        self.f.locked = 0
        self.f.foes[99] = (4500999, 5260, 0)
        distances = []

        def lock(key):
            if key == "middle":
                self.assertEqual(self.sim.held, {"middle"})
                distances.append(self.mob.z - self.f.z)
                self.f.locked = [99, 0, 94401][len(distances) - 1]

        self.sim.on_press = lock
        self.b.acquire()
        self.assertEqual(self.sim.down, [W, SHIFT, "middle", "middle", W, SHIFT, "middle"])
        self.assertLessEqual(distances[0], combat.LOCK_RANGE)
        self.assertEqual(distances[0], distances[1])
        self.assertLessEqual(distances[2], distances[1] - combat.RELOCK_STEP)
        self.assertLessEqual(distances[2], 5)
        self.assertEqual(self.b.enemy, 94401)
        self.assertFalse(self.b.need_approach)
        self.assertFalse(self.sim.held)

    def test_nearby_flying_enemy_pitch_then_attack_before_optional_lock(self):
        self.advance()
        self.f.z = self.mob.z - 6.8
        self.f.locked = 0
        self.f.camera = (self.f.x, self.f.y + 1, self.f.z - 3)
        self.f.monsters[94401] = replace(self.mob, y=self.mob.y + 3.8)
        events = []

        def turn(dx, dy=0):
            self.assertEqual(dx, 0)
            self.assertLess(dy, 0)
            events.append("up")
            self.f.forward = (0, 0.34, 0.94)

        def lock(key):
            if key == "middle":
                events.append("middle")
                self.f.locked = 0
            if key == "left":
                events.append("attack")

        self.sim.turn = turn
        self.sim.on_press = lock
        self.b.engage()
        self.b.confirm_opening()
        self.b.action(rot.Step(rot.XIAOYU, "heavy", hold=0.5, delay=0))
        self.assertEqual(events, ["up", "attack", "middle"])
        self.assertEqual(self.b.enemy, 94401)
        self.assertFalse(self.sim.held)

    def failed_locks(self):
        self.advance()
        self.f.in_battle = False
        self.f.locked = 0
        self.sim.on_press = lambda _: setattr(self.f, "locked", 0)
        self.b.plan = rot.validate(replace(
            rot.DEFAULT,
            steps=(rot.Step(rot.XIAOYU, "e"),),
            loop=(rot.Step(rot.XIAOYU, "attack", count=2),),
        ))

    def test_optional_wrong_lock_after_opening_does_not_restart_battle(self):
        self.failed_locks()
        self.b.plan = replace(self.b.plan, end=rot.End("timer", 10))
        self.f.foes[99] = (4500999, 5260, 0)
        sleep = self.sim.sleep

        def refresh(dt):
            sleep(dt)
            if sum(k == "middle" for k, _ in self.sim.released) == 2:
                self.f.scanned = True

        def wrong_lock(key):
            if key == "middle":
                self.f.locked = 99 if self.sim.down.count(key) == 1 else 0
                self.f.scanned = False
            if key == ord("E"):
                self.assertEqual(self.f.locked, 0)
                self.assertLessEqual(self.mob.z - self.f.z, combat.OPENING_RANGE)
                self.f.in_battle = True
            if key == "left":
                self.f.groups[4500229] = (5260, "000", "L")

        self.sim.sleep = refresh
        self.sim.on_press = wrong_lock
        self.b.run()
        self.assertEqual(self.sim.down.count("middle"), 1)
        self.assertTrue(self.b.entered)
        self.assertTrue(self.b.cleared)
        self.assertFalse(self.sim.held)

    def test_engage_continues_without_lock_until_fifteen_seconds(self):
        self.failed_locks()
        with self.assertRaisesRegex(combat.OpeningFailed, "15 秒仍未进入战斗"):
            self.b.run()
        self.assertAlmostEqual(self.sim.t, 15, delta=0.05)
        self.assertLess(self.sim.down.index(ord("E")), self.sim.down.index("middle"))
        self.assertGreater(self.sim.down.count("left"), 2)
        self.assertLessEqual(self.mob.z - self.f.z, combat.OPENING_RANGE)
        self.assertFalse(self.sim.held)

    def test_unlocked_hit_continues_battle_until_actual_clear(self):
        self.failed_locks()
        self.b.plan = replace(self.b.plan, end=rot.End("timer", 10))

        def hit(key):
            self.f.locked = 0
            if key == ord("E"):
                self.f.in_battle = True
            if self.sim.down.count("left") == 3:
                self.f.groups[4500229] = (5260, "000", "L")
            self.assertLess(self.sim.t, 12)

        self.sim.on_press = hit
        self.b.run()
        self.assertTrue(self.b.entered)
        self.assertTrue(self.b.cleared)
        self.assertEqual(self.sim.down.count("middle"), 1)
        self.assertEqual(self.sim.down.count("left"), 3)
        self.assertFalse(self.sim.held)

    def test_unlocked_opening_accepts_late_automatic_lock(self):
        self.failed_locks()
        self.b.plan = replace(self.b.plan, end=rot.End("timer", 10))

        def hit(key):
            if key == "middle":
                self.f.locked = 0
            if key == ord("E"):
                self.f.in_battle = True
                self.f.locked = 94401
            if key == "left":
                self.f.in_battle = False
            self.assertLess(self.sim.t, 12)

        self.sim.on_press = hit
        self.b.run()
        self.assertTrue(self.b.entered)
        self.assertFalse(self.b.unlocked)
        self.assertNotIn("middle", self.sim.down)
        self.assertFalse(self.sim.held)

    def test_no_unlocked_actions_against_replaced_target(self):
        self.failed_locks()

        def replace_owner(key):
            self.f.locked = 0
            if key == W:
                self.f.foes[94401] = (4500999, 5260, 0)

        self.sim.on_press = replace_owner
        self.b.run()
        self.assertNotIn(ord("E"), self.sim.down)
        self.assertNotIn("left", self.sim.down)
        self.assertFalse(self.sim.held)

    def test_camera_reader_and_pitch_only_move_once_per_frame(self):
        f = model.parse(
            "7\nP\t100\t0\t0\t0\t1920\t1080\tplay\n"
            "CAMERA\t0\t1.8\t-2\nV\t0\t-0.2\t1\t0\t1\nEND\t100"
        )
        self.assertEqual(f.camera, (0, 1.8, -2))
        target = replace(self.mob, x=0, z=5, y=3)
        turn = Mock()
        for _ in range(2):
            self.assertFalse(self.b.aim.aligned(f, target, turn, Mock()))
        turn.assert_called_once()
        self.assertLess(turn.call_args.args[1], 0)
        self.assertTrue(self.b.aim.aligned(replace(f, seq=8, forward=(0, 0.27, 1)), target, turn, Mock()))
        turn.assert_called_once()

    def test_wrong_lock_at_point_blank_range_changes_angle_and_reacquires(self):
        self.f.z = self.mob.z - 1.5
        self.f.locked = 99
        self.f.foes[99] = (4500999, 5260, 0)

        def change(key):
            if key == "middle" and self.sim.down.count(key) == 1:
                self.f.locked = 0

        self.sim.on_press = change
        self.b.acquire()
        self.assertEqual(self.sim.down, ["middle", D, "middle"])
        self.assertEqual(self.b.enemy, 94401)
        self.assertFalse(self.sim.held)

    def test_wrong_lock_in_battle_preserves_held_attack_and_rotation(self):
        self.advance()
        self.f.z = self.mob.z - 3.4
        self.f.foes[99] = (4500999, 5260, 0)
        self.b.plan = replace(rot.DEFAULT, steps=(rot.Step(rot.XIAOYU, "heavy"),))

        def change(key):
            if key == "left":
                if self.sim.down.count("left") == 1:
                    self.f.locked = 99
                else:
                    self.f.groups[4500229] = (5260, "000", "L")
            elif key == "middle":
                self.assertEqual(self.sim.held, {"middle"})
                if self.sim.down.count("middle") == 1:
                    self.f.locked = 0

        self.sim.on_press = change
        self.b.run()
        self.assertEqual(self.sim.down, [W, "left", "left"])
        self.assertGreaterEqual(self.sim.released[1][1], combat.FACE_TAP+.6)
        self.assertFalse(self.sim.held)

    def test_blocked_after_unlock_never_clicks_from_same_place(self):
        self.f.locked = 99
        self.sim.on_press = lambda key: setattr(self.f, "locked", 0)
        with self.assertRaisesRegex(combat.RetrySegment, "位移不足"):
            self.b.acquire()
        self.assertEqual(self.sim.down, ["middle", W, SHIFT, SPACE, SPACE])
        self.assertTrue(self.b.need_approach)
        self.assertFalse(self.sim.held)

    def test_wrong_lock_with_positive_station_count_rechecks_twice_without_blind_attack(self):
        self.f.in_battle = False
        self.check_wrong_lock_retries(3)

    def test_disengaging_wrong_lock_leaves_without_retry(self):
        self.check_wrong_lock_retries(0)

    def check_wrong_lock_retries(self, expected):
        self.f.locked = 99
        self.f.monsters.clear()
        self.sim.on_press = lambda key: setattr(self.f, "locked", 0)
        driver = self.b.driver
        with (
            patch.object(tracker, "log"),
            patch.object(tracker, "remaining", return_value=1) as scans,
            patch.object(combat.Battle, "observe", return_value=self.f),
            patch.object(combat, "Inputs", return_value=self.sim),
        ):
            self.assertFalse(tracker.fight_site(driver, replace(rot.DEFAULT, defend=False)))
        self.assertEqual(scans.call_count, expected)
        self.assertEqual(self.sim.down, ["middle"])
        self.assertFalse(self.sim.held)

    def test_target_disappears_during_unlock_approach(self):
        self.advance()
        self.f.locked = 99

        def vanish(key):
            if key == "middle":
                self.f.locked = 0
            if key == W:
                self.f.monsters.clear()

        self.sim.on_press = vanish
        with self.assertRaises(combat.NoTarget):
            self.b.acquire()
        self.assertEqual(self.sim.down, ["middle", W])
        self.assertFalse(self.sim.held)

    def test_walk_before_first_middle(self):
        self.advance()
        self.f.locked = 0
        self.f.in_battle = False

        self.b.acquire()
        self.assertEqual(self.sim.down, [W, SHIFT, "middle"])
        self.assertLessEqual(self.mob.z - self.f.z, combat.LOCK_RANGE)
        self.assertFalse(self.sim.held)
        self.assertEqual(self.b.enemy, 94401)

    def test_background_approach_waits_for_held_direction_and_new_frame(self):
        self.advance()
        self.b.observe = lambda: replace(self.f)
        self.f.locked = 0
        self.f.in_battle = False
        times = []

        def record(key):
            if key == SHIFT:
                self.assertIn(W, self.sim.held)
            if key in (W, SHIFT):
                times.append((key, self.sim.t, self.f.seq))

        self.sim.on_press = record
        with (patch.object(combat.background, "enabled", True),
              patch.object(combat.background.channel, "last_turn", 0.0)):
            self.b.acquire()
        self.assertEqual([key for key, _, _ in times], [W, SHIFT])
        self.assertGreaterEqual(times[1][1] - times[0][1], combat.SPRINT_DIRECTION_LEAD)
        self.assertLess(times[1][1] - times[0][1], 0.12)
        self.assertGreater(times[1][2], times[0][2])
        self.assertFalse(self.sim.held)

    def test_chase_does_not_dash_on_stale_frames(self):
        self.b.acquire()
        seq = self.f.seq
        self.b.observe = lambda: replace(self.f, seq=seq) if self.sim.t < 0.15 else self.f

        def finish(key):
            if key == SHIFT:
                self.assertGreaterEqual(self.sim.t, 0.15)
                self.f.z = self.mob.z - 2

        self.sim.on_press = finish
        self.b.pursue(self.b.poll())
        self.assertEqual(self.sim.down, [W, SHIFT])
        self.assertFalse(self.sim.held)

    def test_chase_restarts_lead_after_last_diagonal_key_is_acknowledged(self):
        self.b.acquire()
        acknowledged = []

        def press(key):
            if key == D:
                self.sim.sleep(0.05)
                acknowledged.append(self.sim.t)
            if key == SHIFT:
                self.assertTrue({W, D}.issubset(self.sim.held))
                self.assertGreaterEqual(self.sim.t - acknowledged[0], combat.SPRINT_DIRECTION_LEAD)
                self.f.z = self.mob.z - 2

        self.sim.on_press = press
        with patch.object(combat, "toward", side_effect=lambda *_: {W} if self.sim.t < 0.03 else {W, D}):
            self.b.pursue(self.b.poll())
        self.assertEqual(self.sim.down, [W, D, SHIFT])
        self.assertFalse(self.sim.held)

    def test_refresh_after_walking_reaims_before_first_attack(self):
        self.advance()
        self.f.locked = 0
        self.f.z = self.mob.z - 13.6
        sleep = self.sim.sleep
        events = []

        def drift(dt):
            sleep(dt)
            if W in self.sim.down and W not in self.sim.held and not events:
                self.f.forward = (1, 0, 0)
                events.append("stop")

        def turn(dx):
            self.assertNotIn(W, self.sim.held)
            events.append("turn")
            self.f.forward = (0, 0, 1)

        def attack():
            self.assertTrue(self.b.ready_to_fight(self.f))
            events.append("attack")
            raise combat.NoTarget()

        self.sim.sleep = drift
        self.sim.turn = turn
        self.sim.on_press = lambda k: events.append(k) if k == "middle" else None
        self.b.cycle = attack
        self.b.run()
        self.assertEqual(events, ["stop", "turn", "attack"])
        self.assertFalse(self.sim.held)

    def test_nearby_relock_step_does_not_jump_during_delayed_ack(self):
        self.f.locked = 0
        self.f.z = self.mob.z - 5.2
        self.b.need_approach = True
        sleep = self.sim.sleep

        def delayed_lock(dt):
            sleep(dt)
            if self.sim.t > 1.95:
                self.f.locked = 94401

        self.sim.sleep = delayed_lock
        self.b.acquire()
        self.assertEqual(self.sim.down, [W])
        self.assertFalse(self.sim.held)

    def test_stalled_chase_jumps_without_a_collision_request(self):
        self.f.grounded, self.f.airpath = True, "READY"
        self.b.acquire()
        with (patch("airpath.LiveQuery", side_effect=AssertionError("execution queried scenery")),
              self.assertRaises(tracker.RetrySegment)):
            self.b.pursue(self.b.poll())
        self.assertEqual(self.sim.down, [W, SHIFT, SPACE, SPACE])
        self.assertFalse(self.sim.held)

    def test_clear_approach_never_reads_terrain_even_if_unavailable(self):
        self.f.grounded, self.f.airpath = True, "UNAVAILABLE"
        self.b.acquire()
        self.advance()
        with patch("airpath.LiveQuery", side_effect=AssertionError("execution queried scenery")):
            self.b.pursue(self.b.poll())
        self.assertEqual(self.sim.down[:2], [W, SHIFT])
        self.assertFalse(self.sim.held)

    def test_short_pause_before_normal_movement_does_not_trigger_jump(self):
        self.f.locked = 0
        sleep = self.sim.sleep

        def delayed_movement(dt):
            sleep(dt)
            if W in self.sim.held and self.sim.t >= 1.25:
                self.f.z += 7 * dt

        self.sim.sleep = delayed_movement
        self.b.acquire()
        self.assertNotIn(SPACE, self.sim.down)
        self.assertEqual(self.b.enemy, 94401)

    def test_skill_and_airtime_do_not_count_as_walking_against_a_wall(self):
        self.f.locked = 0
        self.f.grounded = False
        hero = self.f.team[0]
        sleep = self.sim.sleep

        def resume(dt):
            sleep(dt)
            if self.sim.t >= 1.0:
                self.f.grounded = True
                self.f.team = (replace(hero, skill=10101027), *self.f.team[1:])
            if self.sim.t >= 2.0:
                self.f.team = (hero, *self.f.team[1:])
                self.f.z += 6 * dt

        self.sim.sleep = resume
        self.b.acquire()
        self.assertNotIn(SPACE, self.sim.down)
        self.assertEqual(self.b.enemy, 94401)

    def test_cannot_approach_never_locks(self):
        self.f.locked = 0
        with self.assertRaises(combat.RetrySegment):
            self.b.acquire()
        self.assertEqual(self.sim.down, [W, SHIFT, SPACE, SPACE])
        self.assertFalse(self.sim.held)

    def test_jump_over_obstacle_resumes_approach_before_lock(self):
        self.f.locked = 0
        taps = []

        def jump(key):
            if key == SPACE:
                self.assertEqual(self.sim.held, {W, SPACE})
                taps.append(self.sim.t)
                if len(taps) == 2:
                    self.f.z = self.mob.z - 6.8

        self.sim.on_press = jump
        self.b.acquire()
        self.assertEqual(self.sim.down, [W, SHIFT, SPACE, SPACE, "middle"])
        self.assertGreaterEqual(taps[0], 1.8)
        self.assertAlmostEqual(taps[1] - taps[0], 0.125, delta=0.03)
        self.assertFalse(self.sim.held)

    def test_stop_during_jump_releases_both_keys(self):
        self.f.locked = 0

        def stop():
            if SPACE in self.sim.held:
                raise RuntimeError("Esc")

        self.b.driver.guard.side_effect = stop
        with self.assertRaisesRegex(RuntimeError, "Esc"):
            self.b.acquire()
        self.assertEqual(self.sim.down, [W, SHIFT, SPACE])
        self.assertFalse(self.sim.held)

    def test_low_mimic_stays_locked_for_bounded_trial_only_at_its_own_chest(self):
        import aiming
        import chests
        f = self.f
        f.z = self.mob.z - 3
        f.grounded, f.locked = True, self.mob.entity
        box = chests.Chest(f.world, 10001641, "ChestEnemies", f.x, f.y, f.z)
        f.foes = {f.locked:(box.id,3863,0)}
        f.monsters[f.locked] = replace(self.mob, y=f.y-9.4)
        f.target_hp = f.locked, 100
        b = self.b
        b.mimic = aiming.MimicTargets(box)
        b.attacker, b.spot = b.mimic.choose(f)
        b.enemy = b.attacker
        b.entered = True
        self.enterContext(patch.object(aiming, "time", self.sim))
        self.assertIs(b.prepare_strike(f), f)
        self.assertFalse(self.sim.down)
        mob = f.monsters[f.locked]
        for wrong in (replace(f, foes={f.locked:(123,3863,0)}),
                      replace(f, grounded=False), replace(f, locked=0),
                      replace(f, y=f.y+7), replace(f, target_hp=(f.locked,0))):
            self.assertFalse(b.mimic.low_strike(wrong, mob))
        self.sim.sleep(5.1)
        self.assertFalse(b.mimic.low_strike(f, mob))
        f.target_hp = f.locked, 80
        self.assertTrue(b.mimic.low_strike(f, mob))
        self.assertFalse(b.in_range(f, mob))

    def test_lower_target_walks_before_lock_when_height_blocks_click(self):
        self.advance()
        self.f.locked = 0
        self.f.z = self.mob.z - 4.2
        start = self.f.z
        self.f.y = self.mob.y + combat.LOCK_HEIGHT + 0.1
        self.sim.turn = Mock()
        self.b.acquire()
        self.assertGreater(self.sim.turn.call_args_list[0].args[1], 0)
        self.assertGreater(self.f.z - start, 0.4)
        self.assertEqual(self.sim.down, [W, "middle"])
        self.assertEqual(self.b.enemy, self.mob.entity)
        self.assertFalse(self.sim.held)

    def test_intermediate_camera_frame_preserves_last_verified_downhill_target(self):
        self.advance()
        self.f.locked = 0
        self.f.z = self.mob.z - 4.2
        self.f.y = self.mob.y + 3.5
        owners = self.f.foes

        def tilt(dx, dy):
            self.assertGreater(dy, 0)
            if W not in self.sim.down:
                self.f.forward = (0, -0.50, 0.866)
                self.f.scanned = False
                self.f.foes = {}
            else:
                self.f.forward = (0, -0.69, 0.724)

        def scan(key):
            if key == W:
                self.f.scanned = True
                self.f.foes = owners

        self.sim.turn = tilt
        self.sim.on_press = scan
        self.b.acquire()
        self.assertEqual(self.sim.down, [W, "middle"])
        self.assertEqual(self.b.enemy, self.mob.entity)

    def test_near_ledge_attacks_in_range_without_stepping_off(self):
        self.advance()
        self.f.locked = 0
        self.f.grounded = True
        self.f.z = self.mob.z - 2.2
        self.f.y = self.mob.y + 2
        self.sim.turn = Mock()
        landing = []
        clicks = []
        sleep = self.sim.sleep

        def press(key):
            if key in ("middle", "left"):
                self.assertTrue(self.f.grounded)
                clicks.append(key)
            if key == W:
                self.f.grounded = False
                landing.append(self.sim.t + 0.5)

        def fall(dt):
            sleep(dt)
            if landing and self.sim.t >= landing[0]:
                self.f.y = self.mob.y
                self.f.grounded = True

        self.sim.sleep = fall
        self.sim.on_press = press
        self.b.engage()
        self.b.confirm_opening()
        self.b.action(rot.Step(rot.XIAOYU, "heavy", hold=0.5, delay=0))
        self.assertEqual(clicks, ["left", "middle"])
        self.assertFalse(landing)
        self.assertGreaterEqual(self.sim.t, .5)
        self.assertFalse(self.sim.held)

    def test_automatic_lock_facing_away_attacks_without_camera_input(self):
        self.f.z = self.mob.z - 3
        self.f.forward = (0, 0, -1)
        self.b.acquire()
        self.b.confirm_opening()
        self.b.cast("e")
        self.assertEqual(self.sim.down, [W, ord("E")])

    def test_unlocked_target_runs_away_after_first_hit(self):
        self.advance()
        self.f.z = self.mob.z - 3
        self.f.locked = 0
        self.b.plan = replace(rot.DEFAULT, steps=(rot.Step(rot.XIAOYU, "attack", count=2),))
        hits = []

        def flee(key):
            self.f.locked = 0
            if key != "left":
                return
            hits.append(self.f.monsters[94401].z - self.f.z)
            if len(hits) == 1:
                self.f.monsters[94401] = replace(self.mob, z=self.mob.z + 13)
            else:
                self.f.in_battle = False

        self.sim.on_press = flee
        self.b.run()
        self.assertEqual(len(hits), 2)
        self.assertLessEqual(hits[1], combat.CHASE_STOP)
        self.assertIn(W, self.sim.down[self.sim.down.index("left")+1:])
        self.assertFalse(self.sim.held)

    def test_combat_relock_waits_for_range_and_alignment(self):
        self.b.acquire()
        self.f.locked = 0
        self.b.wait(0.55)
        self.assertFalse(self.sim.down)
        self.f.z = self.mob.z - 3
        self.f.forward = (1, 0, 0)
        self.sim.turn = Mock()
        self.b.wait(1.1)
        self.sim.turn.assert_called()
        self.assertFalse(self.sim.down)
        self.f.forward = (0, 0, 1)
        self.b.wait(0.25)
        self.assertEqual(self.sim.down, ["middle"])
        self.assertFalse(self.sim.held)

    def test_missing_or_vertical_target_does_not_move(self):
        self.b.acquire()
        for mobs in (
            {},
            {94401: replace(self.mob, y=self.f.y + 10)},
            {94401: replace(self.mob, z=self.f.z + 6)},
        ):
            self.f.monsters = mobs
            self.sim.sleep(0.1)
            self.b.pursue(self.b.poll())
        self.assertFalse(self.sim.down)

    def test_stale_motion_and_obstacle_timeout(self):
        self.b.acquire()
        self.f.scanned = False
        self.f.monsters = {}
        self.b.pursue(self.b.poll())
        self.assertFalse(self.sim.held)
        self.assertLess(self.sim.t, 0.6)
        self.f.scanned = True
        self.f.monsters[94401] = self.mob
        self.sim.sleep(0.1)
        start = self.sim.t
        with self.assertRaises(combat.RetrySegment):
            self.b.pursue(self.b.poll())
        self.assertFalse(self.sim.held)
        self.assertLess(self.sim.t - start, 3.5)
        self.assertEqual(self.sim.down, [W, SHIFT, W, SHIFT, SPACE, SPACE])

    def test_priority_defense(self):
        self.b.acquire()
        directions = combat.toward(self.f, self.spot)
        self.b.watch = Mock()
        self.b.watch.sample.side_effect = lambda now: (
            "dodge" if now > 0.03 and vk.VK_LSHIFT not in self.sim.down else None
        )

        def dodge(key):
            if key == vk.VK_LSHIFT:
                self.assertEqual(self.sim.held, {key, *directions})
                self.f.z = self.mob.z - 2

        self.sim.on_press = dodge
        self.b.pursue(self.b.poll())
        self.assertEqual(self.sim.down[0], W)
        self.assertNotIn(SHIFT, self.sim.down)
        self.assertCountEqual(self.sim.down[1:-2], directions)
        self.assertEqual(self.sim.down[-2:], [vk.VK_LSHIFT, "left"])
        self.assertFalse(self.sim.held)

    def test_stop_interrupt_and_exit(self):
        self.advance()
        self.b.acquire()

        def guard():
            if SHIFT in self.sim.held:
                raise RuntimeError("Esc")

        self.b.driver.guard.side_effect = guard
        with self.assertRaisesRegex(RuntimeError, "Esc"):
            self.b.pursue(self.b.poll())
        self.assertFalse(self.sim.held)
        self.b.driver.guard.side_effect = None
        self.sim.on_press = lambda key: setattr(self.f, "in_battle", False)
        with self.assertRaisesRegex(combat.NoTarget, "脱战"):
            self.b.pursue(self.b.poll())
        self.assertFalse(self.sim.held)
