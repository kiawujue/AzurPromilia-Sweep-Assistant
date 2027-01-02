"""Guarded keyboard and mouse rotation. Lua supplies observations only."""

import math
from recovery import clock as time
import water
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field

import win32api as api
import win32con as vk

import amalthea
import background
import model
import rotation as rot
from boss_avoid import station_arena
from region_bosses import boss_interlude, boss_site, wait_boss_hud
from aiming import (
    AIRBORNE_HEIGHT,
    CHASE_STOP,
    LOCK_APPROACH,
    LOCK_HEIGHT,
    LOCK_RANGE,
    YAW_TOLERANCE,
    Aim,
    EngagedEnemy,
    active_attacker,
    candidate,
    combat_height,
    lock_in_reach,
    yaw_error,
)
from skill_book import Sample
from travel import (
    JUMP_PRESS,
    MOVE_DIRECTIONS,
    RetrySegment,
    Travel,
    WalkWatch,
    jump_past_obstacle,
    require_flight,
    toward,
)

OPENING_RANGE = 7.0
LOCK_STEPS = (LOCK_APPROACH, 5.0, 3.0)
FACE_TAP = 0.085
RELOCK_STEP = 1.5
AIR_CHASE_HEIGHT = 3.0
AIR_CHASE_STOP = 3.0
AIR_CHASE_LIMIT = 12.0  # Same vertical search range as aiming.candidate.
ABOVE_TARGET_HEIGHT = 1.2
RELOCK_DELAY = 0.10
LOCK_TAP = 0.045
SWITCH_RETRY = 1.1
SWITCH_TIMEOUT = 10
ENGAGE_TIMEOUT = 15
NO_DAMAGE_TIMEOUT = 30
MOVE_KEYS = (ord("W"), ord("A"), ord("S"), ord("D"), vk.VK_SHIFT)
DEFENSE_HOLD = {"right": 0.045, vk.VK_LSHIFT: 0.045}
DODGE_DIRECTION_LEAD = 0.035
SPRINT_DIRECTION_LEAD = 0.060
PARRY_COUNTER_DELAY = 0.28
COUNTER_CONFIRM = 0.45
COUNTER_AFTER_CLICK = 0.20


class LoopDone(Exception):
    pass


class WrongLock(Exception):
    pass


class NewCombatant(Exception):
    pass


class OpeningFailed(RetrySegment):
    """Leave this station without marking it cleared or replaying its route."""


class NoTarget(Exception):
    pass


@dataclass
class RageLocks:
    """Count confirmed failures against one enraged boss, across reacquisitions."""

    entity: int = 0
    failures: int = 0
    deadline: float | None = None

    def request(self, entity, now):
        if entity != self.entity:
            self.entity, self.failures, self.deadline = entity, 0, None
        if self.deadline is None:
            self.deadline = now + 0.65

    def waiting(self, entity, enraged, locked, now, log):
        if not self.entity or entity != self.entity:
            return False
        if not enraged or locked == entity:
            if self.failures >= 3:
                log(f"BOSS #{entity} 狂暴解除或锁定恢复，继续战斗判断")
            self.entity, self.failures, self.deadline = 0, 0, None
            return False
        if self.deadline is not None and now >= self.deadline:
            self.failures += 1
            self.deadline = None
            log(f"BOSS #{entity} 狂暴中 · 连续锁定失败 {self.failures}/3")
            if self.failures == 3:
                log("狂暴中连续锁定失败，暂停锁定，只格挡、闪避，不反击")
        return self.failures >= 3


@dataclass
class RotationProgress:
    """One site's cursor survives a lock recovery, never a move to the next site."""

    step: int = 0
    loop_step: int = 0
    loop_start: float | None = None
    opened: bool = False
    counter_interruptions: int = 0
    lowest_hp: dict[int, int] = field(default_factory=dict)
    damage_events: int = 0
    rage_locks: RageLocks = field(default_factory=RageLocks)
    engage_since: float | None = None
    last_damage_at: float | None = None
    timed_out: bool = False
    paused_at: float | None = None
    on_scan: Callable[[model.Frame], None] | None = None

    def pause_clock(self):
        if self.paused_at is None:
            self.paused_at = time.monotonic()

    def resume_clock(self):
        if self.paused_at is not None:
            self.exclude_time(time.monotonic() - self.paused_at)
            self.paused_at = None

    def exclude_time(self, seconds):
        if self.engage_since is not None:
            self.engage_since += seconds
        if self.last_damage_at is not None:
            self.last_damage_at += seconds

    def observe_damage(self, f):
        if not f.target_hp or f.target_hp[0] != f.locked:
            return
        self.observe_hp(*f.target_hp)

    def observe_hp(self, entity, hp):
        if entity not in self.lowest_hp:
            self.lowest_hp[entity] = hp
        elif hp < self.lowest_hp[entity]:
            self.lowest_hp[entity] = hp
            self.damage_events += 1


BUTTONS = {
    "left": (vk.MOUSEEVENTF_LEFTDOWN, vk.MOUSEEVENTF_LEFTUP),
    "right": (vk.MOUSEEVENTF_RIGHTDOWN, vk.MOUSEEVENTF_RIGHTUP),
    "middle": (vk.MOUSEEVENTF_MIDDLEDOWN, vk.MOUSEEVENTF_MIDDLEUP),
}


class Inputs:
    def __init__(self, driver):
        self.driver = driver
        self.held = set()
        if hasattr(driver, "register"):
            driver.register(self)

    def turn(self, dx, dy=0):
        self.driver.guard()
        if background.enabled:
            background.channel.send("turn", dx, dy)
        else:
            api.mouse_event(vk.MOUSEEVENTF_MOVE, dx, dy, 0, 0)

    def press(self, key):
        epoch = getattr(self.driver, "network_epoch", 0)
        self.driver.guard()
        if epoch != getattr(self.driver, "network_epoch", 0):
            return
        # A pause or focus recovery inside guard() can release pursuit keys.
        if key == vk.VK_SHIFT and not MOVE_DIRECTIONS.intersection(self.held):
            return
        if background.enabled:
            background.channel.key(key, True)
        elif key in BUTTONS:
            api.mouse_event(BUTTONS[key][0], 0, 0)
        else:
            api.keybd_event(key, api.MapVirtualKey(key, 0), 0, 0)
        self.held.add(key)

    def release(self, key):
        if key in self.held:
            if background.enabled:
                background.channel.key(key, False)
            elif key in BUTTONS:
                api.mouse_event(BUTTONS[key][1], 0, 0)
            else:
                api.keybd_event(key, api.MapVirtualKey(key, 0), vk.KEYEVENTF_KEYUP, 0)
            self.held.remove(key)

    def clear(self):
        for key in tuple(self.held):
            self.release(key)


@contextmanager
def defense_input(inputs, key, frame, anchor):
    """Steer a dodge toward the fixed station, never toward a moving lock."""
    directions = set()
    if key == vk.VK_LSHIFT:
        # At the exact centre or without camera data, avoid a neutral backstep.
        directions = {ord("W")}
        if (anchor is not None and frame.forward
                and getattr(anchor, "world", frame.world) == frame.world
                and math.hypot(frame.forward[0], frame.forward[2]) >= 0.1
                and math.hypot(anchor.x - frame.x, anchor.z - frame.z) > 0.05):
            directions = toward(frame, anchor)
    try:
        if directions:
            if background.enabled:
                inputs.driver.guard()
                previous = inputs.held.intersection(MOVE_KEYS)
                inputs.held.difference_update(previous)
                inputs.held.update(directions)
                background.channel.replace_keys(previous, directions)
            else:
                for old in MOVE_KEYS:
                    if old not in directions:
                        inputs.release(old)
                for direction in directions:
                    if direction not in inputs.held:
                        inputs.press(direction)
            # Shift on the same input frame as movement can produce a backstep.
            inputs.driver.pause(DODGE_DIRECTION_LEAD)
        inputs.press(key)
        yield
    finally:
        inputs.release(key)
        if directions and background.enabled:
            background.channel.replace_keys(directions, set())
            inputs.held.difference_update(directions)
        else:
            for direction in directions:
                inputs.release(direction)


class ArenaReturn:
    """Keep the hero off the arena wall without chasing the moving boss centre."""

    EDGE = 0.8
    DWELL = 2.0
    CLEARANCE = 3.0

    def __init__(self, spot):
        self.zone = station_arena(spot)
        self.edge_since = None
        self.last_seen = None
        self.returning = False

    def needed(self, f, log):
        zone = self.zone
        if not zone:
            return False
        now = time.monotonic()
        if self.last_seen is not None and now - self.last_seen > 0.75:
            self.edge_since = None
            self.returning = False
        self.last_seen = now
        if not f.in_battle or f.mode != "play" or f.mount != 0:
            self.edge_since = None
            self.returning = False
            return False
        margin = zone.radius - math.hypot(f.x - zone.x, f.z - zone.z)
        if margin < -3 or margin >= (self.CLEARANCE if self.returning else self.EDGE):
            self.edge_since = None
            self.returning = False
            return False
        if self.edge_since is None:
            self.edge_since = now
        if not self.returning and now - self.edge_since >= self.DWELL:
            self.returning = True
            log(f"BOSS 场边 · {zone.name} · 距圆心 {zone.radius - margin:.1f} 米，向场内移动")
        return self.returning

    def step(self, f, inputs):
        if (not f.forward or math.hypot(f.forward[0], f.forward[2]) < 0.1
                or f.walk_enabled is False or f.grounded is False):
            return False
        keys = toward(f, self.zone)
        try:
            for key in keys:
                inputs.press(key)
            inputs.driver.pause(0.035)
        finally:
            for key in keys:
                inputs.release(key)
        return True


def eligible(f, s):
    if not rot.roster(f):
        raise RuntimeError("请检查编队和角色存活状态")
    if isinstance(s, EngagedEnemy) and s.entity > 0 and f.in_battle is True:
        return
    if s is not None and (not s.object_id or not s.group_id):
        raise RuntimeError("该位置无法核实敌人归属，不能自动战斗")


def matches(s, f):
    return belongs_to(s, f, f.locked)


def belongs_to(s, f, entity):
    if not entity:
        return False
    if isinstance(s, EngagedEnemy):
        return f.in_battle is True and entity == s.entity
    foe = f.foes.get(entity)
    if s is None:
        return bool(foe and foe[0] > 0 and foe[1] > 0 and foe[2] >= 0)
    return any(foe == (p.object_id, p.group_id, p.slot) for p in s.sites)


class RestartAttack(Exception):
    """A defensive counter interrupted a multi-hit action."""


@dataclass
class CounterWindow:
    """A guard/dodge cast alone says nothing about contact with the enemy."""

    hero: model.Hero
    key: str | int
    seq: int
    ms: int
    confirmed: bool = False

    def observe(self, f, sample):
        if self.confirmed or f.current != self.hero.entity:
            return
        # Recorded follow-ups are distinct from the stance, evade and basic attack.
        expected = self.hero.role * 100 + (49 if self.key == "right" else 48)

        def started(skill, frame):
            return skill == expected and (skill != self.hero.skill or frame < self.hero.skill_frame)

        hero = rot.active(f)
        if hero and f.seq != self.seq and started(hero.skill, hero.skill_frame):
            self.confirmed = True
        if (
            isinstance(sample, Sample)
            and sample.hero == f.current
            and sample.world == f.world
            and sample.role == self.hero.role
            and sample.ms > self.ms
            and started(sample.own_skill, sample.own_frame)
        ):
            self.confirmed = True


class DefenseReport:
    """Observe casts during normal counter inputs without delaying the next reaction."""

    def __init__(self, log):
        self.log = log
        self.end = time.monotonic() + 60
        self.pending = []
        self.sent = dict.fromkeys(DEFENSE_HOLD, 0)
        self.seen = self.sent.copy()
        self.counters = self.breaks = 0
        self.sample = None

    def summary(self):
        return (
            f"格挡 {self.seen['right']}/{self.sent['right']} · "
            f"闪避 {self.seen[vk.VK_LSHIFT]}/{self.sent[vk.VK_LSHIFT]} · "
            f"反击 {self.counters} · 破防 {self.breaks}"
        )

    def pressed(self, key):
        from skill_guard import DefenseAttempt

        if key == "left":
            self.counters += 1
        elif key == ord("F"):
            self.breaks += 1
        elif key in DEFENSE_HOLD and self.sample:
            # Two inputs can be closer than the confirmation window. A cast
            # observed after the second input cannot confirm both attempts.
            for attempt in self.pending[:]:
                if attempt.key == key:
                    self.finish(attempt)
            skill = self.sample.parry_id if key == "right" else self.sample.dodge_id
            self.pending.append(DefenseAttempt(key, time.monotonic(), self.sample, skill))
            self.sent[key] += 1
        action = {
            "right": "右键格挡",
            vk.VK_LSHIFT: "左 Shift 闪避",
            "left": "左键反击",
            ord("F"): "F 破防",
        }[key]
        self.log(f"已发送{action} · {self.summary()}")

    def observe(self, now, sample, current):
        self.sample = sample
        for attempt in self.pending[:]:
            attempt.observe(sample)
            if now - attempt.start < 0.45 and current == attempt.before.hero:
                continue
            self.finish(attempt)

    def finish(self, attempt):
        self.pending.remove(attempt)
        self.seen[attempt.key] += int(attempt.confirmed)
        action = "格挡" if attempt.key == "right" else "闪避"
        result = "已确认" if attempt.confirmed else "未确认"
        damage = " · 期间掉血" if attempt.hurt else ""
        self.log(f"{action}{result}{damage} · {self.summary()}")

    def final_summary(self):
        for attempt in self.pending[:]:
            self.finish(attempt)
        return self.summary()


class Battle:
    def __init__(self, driver, log, steps, inputs=None, *, capture_target=0):
        self.driver = driver
        self.spot = driver.spot
        self.arena = ArenaReturn(self.spot)
        self.boss_station = bool(capture_target) or boss_site(self.spot)
        self.sweep_station = self.spot
        self.dodge_anchor = self.spot
        self.station_scan = None
        self.station_scan_seq = None
        self.station_scan_until = 0.0
        self.close_enemy = None
        self.fallback_pair = None
        self.world = self.spot.world if self.spot is not None else driver.test_world
        self.log = log
        self.plan = rot.validate(steps)
        self.aim = Aim()
        self.aiming = False
        self.last_skill_release = None
        self.enemy = 0
        self.need_approach = False
        self.relock_pending = False
        self.air_target = None
        self.lower_target = None
        self.lock_attempt = 0
        self.on_lock_request = None
        self.unlocked = False
        self.strike_sent = False
        self.defer_lock = False
        self.avoid_relock = 0
        self.wrong_lock_seen = 0
        self.wrong_lock_since = None
        self.relock_after = 0.
        self.mislocked = False
        self.knockup = None
        self.opening_pass = False
        self.lock_failed = False
        self.lock_out_of_reach = False
        self.entered = False
        self.lua_paused = 0.0
        self.cleared = False
        self.missing = False
        self.next_relock_at = None
        self.middle_release_at = None
        self.looping = False
        self.in_loop_action = False
        self.loop_start = 0.0
        self.progress = RotationProgress()
        self.synergy_sample = None
        self.attacking = False
        self.countering = False
        self.missed_parries = 0
        self.missed_stance = None
        self.restart_after_pause = False
        self.interruption = getattr(driver, "interrupted", 0)
        self.inputs = inputs or Inputs(driver)
        self.watch = vars(driver).get("travel_watch") if self.plan.defend else None
        self.skill_sample = None
        self.shield_watch = None
        self.counter_window = None
        self.capture_target = capture_target
        self.attacker = 0
        self.attacker_choice = None
        self.mimic = None
        self.station = None
        self.combat_scan = None
        self.unaware = False
        self.protect = None
        self.report = None
        self.frame = None
        self.version = None
        self.role = None
        self.role_entity = None
        self.confirming_role = False
        self.switch_sent = False
        self.role_delay = 0
        self.role_entry_only = False
        self.defense_until = 0
        self.last_guard_key = None
        self.break_used = False
        self.breaking = False
        self.break_count = 0
        self.pursuit_target = None
        self.pursuit_verified = False
        self.rising_scans = 0
        self.facing = None
        self.reorient = False
        self.pursuit_seq = None
        self.pursuit_until = 0
        self.blocked_enemy = None
        self.retry_at = 0
        self.lost_since = None

    def observe(self):
        paused = None
        while True:
            try:
                version, frame, retries = model.read_snapshot(
                    self.version, guard=self.driver.guard, max_age=0.35
                )
                if frame is not None and getattr(frame, "network_wait", False):
                    self.driver.check_network(frame)
                    self.version = None
                    self.restart_after_pause = self.attacking
                    self.synergy_sample = None
                    paused = None
                    continue
                if (frame is not None and frame.top_page == "pageMainMenu"
                        and getattr(self.driver, "auto_resume", False)):
                    frame = self.driver.resume_menu(frame)
                    version = None
                    if self.attacking:
                        self.restart_after_pause = True
                water.observe(self.driver, frame)
                if paused is not None and frame is None:
                    raise model.StaleSnapshot("等待新的战斗帧")
            except model.StaleSnapshot as exc:
                if paused is None:
                    self.synergy_sample = None
                    self.inputs.clear()
                    self.middle_release_at = None
                    self.next_relock_at = None
                    self.pursuit_target = None
                    paused = time.monotonic()
                    self.log(f"Lua 暂停更新（{exc or '数据延迟'}），已松键，等待新数据")
                if time.monotonic() - paused >= model.RECOVERY_SECONDS:
                    raise RuntimeError(
                        f"Lua 连续 {model.RECOVERY_SECONDS} 秒未恢复，停止战斗"
                    ) from None
                self.driver.guard()
                time.sleep(0.025)
                continue
            if paused is not None:
                self.driver.guard()
                elapsed = time.monotonic() - paused
                self.lua_paused += elapsed
                if self.progress.paused_at is None:
                    self.progress.exclude_time(elapsed)
                self.log(f"Lua 已恢复 · 暂停 {elapsed:.2f} 秒 · 重新核对战斗状态")
                if self.attacking:
                    self.restart_after_pause = True
            break
        if frame is not None:
            self.frame = frame
            self.version = version
            if self.progress.on_scan and (frame.scanned or frame.target_hp):
                self.progress.on_scan(frame)
        if retries:
            self.log(f"Lua 数据已恢复 · 重读 {retries} 次")
            self.driver.guard()
        return self.frame

    def site_empty(self, f):
        # An aggressor is a live entity, independent of the cleared station mask.
        return not self.attacker and model.site_count(self.spot, f) == 0

    def check_timeout(self, f):
        if self.boss_station or self.capture_target or self.report or self.spot is None:
            return
        if f.capture_active or f.top_page == "pageGetPet":
            self.progress.pause_clock()
            return
        self.progress.resume_clock()
        if f.in_battle is None and not self.entered and self.progress.engage_since is None:
            return
        now = time.monotonic()
        progress = self.progress
        if f.in_battle is not True and not self.entered:
            progress.last_damage_at = None
            if progress.engage_since is None:
                progress.engage_since = now
            if now - progress.engage_since >= ENGAGE_TIMEOUT:
                progress.timed_out = True
                raise OpeningFailed(f"接敌 {ENGAGE_TIMEOUT:g} 秒仍未进入战斗")
            return
        progress.engage_since = None
        damage_before = progress.damage_events
        if f.locked and matches(self.spot, f):
            progress.observe_damage(f)
        # Full scans also include HP for unlocked enemies. Ignore unrelated
        # attackers, even when an area attack hits them at the same time.
        for entity, hp in f.enemy_hp.items():
            if belongs_to(self.spot, f, entity):
                progress.observe_hp(entity, hp)
        if progress.last_damage_at is None or progress.damage_events > damage_before:
            progress.last_damage_at = now
        elif now - progress.last_damage_at >= NO_DAMAGE_TIMEOUT:
            progress.timed_out = True
            raise OpeningFailed(f"普通战斗 {NO_DAMAGE_TIMEOUT:g} 秒未确认目标掉血 · 目标 #{self.enemy}")

    def check_battle(self, f):
        # An opening attack can precede Lua's first positive combat sample.
        if self.spot is not None and self.site_empty(f):
            self.cleared = True
            raise NoTarget("本站目标已清空")
        if f.in_battle is True and not self.entered:
            self.entered = True
            self.opening_pass = False
            self.driver.deadline = float("inf")
            self.log("Lua 已确认进入战斗")
        elif self.entered and f.in_battle is False:
            raise NoTarget("Lua 已确认脱战")
        if self.spot is not None:
            if self.close_enemy is not None:
                self.check_timeout(f)
                if not self.unlocked or self.enemy != self.close_enemy.entity:
                    self.log(f"近距离交战 #{self.close_enemy.entity} · 按当前方案继续出招")
                self.enemy = self.close_enemy.entity
                self.unlocked = True
                self.need_approach = self.relock_pending = False
                return
            if f.locked and not matches(self.spot, f):
                raise WrongLock()
            self.check_timeout(f)
            if f.locked:
                if self.unlocked:
                    self.unlocked = False
                    self.enemy = f.locked
                    self.log("游戏已锁定本站目标，恢复锁定战斗")
                if self.boss_station:
                    self.progress.observe_damage(f)
            elif self.free_aim() and self.pursuit_verified and self.live_target(f):
                if not self.unlocked:
                    self.reorient = True
                self.unlocked = True
                self.enemy = self.pursuit_target.entity
            if (
                not f.locked
                and not self.unlocked
                and self.lost_since is not None
                and time.monotonic() - self.lost_since >= 3.2
            ):
                raise NoTarget("补锁超时，复核本站目标")

    def free_aim(self):
        return self.spot is not None and not (self.capture_target or self.report)

    def nearby_combatant(self, f, now):
        """Use a recent actor scan independently of camera lock changes."""
        scan = self.station_scan
        if (not self.free_aim() or f.in_battle is None or f.capture_active
                or scan is None or now >= self.station_scan_until or scan.in_battle != f.in_battle
                or not f.in_battle and (self.attacker or not f.locked)
                or (f.locked and matches(self.spot, f) and lock_in_reach(f))):
            return None
        choices = []
        for entity, seen in scan.monsters.items():
            if (not seen or not belongs_to(self.spot, scan, entity)
                    or (self.attacker and entity != self.attacker)
                    or f.target_hp == (entity, 0) or f.enemy_hp.get(entity) == 0
                    or scan.enemy_hp.get(entity) == 0 or scan.target_hp == (entity, 0)
                    or (entity in f.foes and f.foes[entity] != scan.foes.get(entity))):
                continue
            mob = f.monsters.get(entity) or seen
            distance = math.hypot(mob.x-f.x, mob.z-f.z)
            if distance <= (CHASE_STOP if f.in_battle else OPENING_RANGE) and self.in_range(f, mob):
                choices.append((entity != self.enemy, distance, entity, mob))
        return min(choices)[-1] if choices else None

    def update_lock(self, f):
        # Keep the middle click independent of attack holds and switch delays.
        now = time.monotonic()
        if self.middle_release_at is not None and now >= self.middle_release_at:
            self.inputs.release("middle")
            self.middle_release_at = None
        if self.close_enemy is not None:
            # A wrong camera lock is not a reason to interrupt the rotation.
            # Leave held skills untouched. Release each stale lock only once.
            if f.locked:
                self.mislocked = True
                self.next_relock_at = None
                if self.strike_sent and self.wrong_lock_since is None:
                    self.wrong_lock_since = now
                if (self.strike_sent and now - self.wrong_lock_since >= 1.2 and self.wrong_lock_seen != f.locked
                        and self.middle_release_at is None and now >= self.relock_after
                        and not self.confirming_role and not self.inputs.held):
                    self.inputs.press("middle")
                    self.middle_release_at = now + LOCK_TAP
                    self.relock_after = now + 1.2
                    self.wrong_lock_seen = f.locked
                    self.log("近距离误锁 · 解除错误锁定，继续当前战斗方案")
                return
            if now < self.relock_after:
                return
        self.wrong_lock_seen = 0
        self.wrong_lock_since = None
        if self.aiming and not f.locked:
            # face_target owns camera feedback for this frame. A second
            # pan in poll() can consume every new sample before it sees it.
            return
        optional = self.unlocked and self.free_aim()
        if optional and (self.enemy == self.avoid_relock or self.defer_lock or f.grounded is False):
            return
        if f.locked or (f.in_battle is not True and not (optional and self.strike_sent and not self.entered)):
            self.relock_pending = False
            if self.next_relock_at is not None:
                self.aim.reset()
            self.next_relock_at = None
        elif self.next_relock_at is None:
            # Switching briefly hides the game's existing lock. Give that
            # camera transition time to restore it before toggling the button.
            self.next_relock_at = now + (
                0.2 if self.confirming_role and self.switch_sent else RELOCK_DELAY
            )
        elif now >= self.next_relock_at:
            mob = self.live_target(f)
            if not optional and self.needs_air_chase(f, mob):
                # Leave the attack loop so acquisition can move with all skill keys released.
                raise WrongLock()
            if self.spot is not None and (not mob or not (
                self.in_range(f, mob) or (optional and self.can_open_unlocked(f, mob))
            )):
                return
            if self.spot is not None and not self.capture_target:
                if self.relock_pending and not optional:
                    raise WrongLock()
                if math.hypot(mob.x - f.x, mob.z - f.z) > LOCK_APPROACH:
                    return
            if optional:
                if not self.pursuit_verified:
                    return
                if abs(yaw_error(f, mob)) > YAW_TOLERANCE:
                    if not self.inputs.held.intersection(MOVE_KEYS):
                        self.aim.align_point(f, mob, self.inputs.turn, self.log)
                    return
            if not optional and mob and not self.aim.aligned(f, mob, self.inputs.turn, self.log):
                return
            self.aim.reset()
            self.relock_pending = not optional and self.spot is not None and not self.capture_target
            self.inputs.press("middle")
            self.record_lock_request(mob)
            self.middle_release_at = now + LOCK_TAP
            self.next_relock_at = now + 1.0
            self.log("已尝试中键锁定，继续出招" if optional else "战斗中未锁定敌人，已按中键，等待确认")

    def can_end_loop(self):
        return (
            self.looping
            and not self.opening_pass
            and not self.in_loop_action
            and not self.countering
            and not self.breaking
            and not self.confirming_role
        )

    def synergy_pair(self, f):
        actor = rot.active(f)
        partner = rot.roster(f).get(self.plan.end.value)
        if (
            not actor
            or actor.role != self.plan.loop[0].role
            or actor.switching
            or f.current != self.role_entity
            or not partner
            or partner.switching
            or partner.synergy_ready != 1
            or (self.enemy and self.spot is not None and not self.unlocked and not matches(self.spot, f))
        ):
            return None
        return actor.entity, partner.entity, partner.slot

    def check_synergy(self, f):
        pair = self.synergy_pair(f)
        previous = self.synergy_sample
        self.synergy_sample = (pair, f.seq) if pair else None
        if pair and previous and previous[0] == pair and previous[1] < f.seq:
            raise LoopDone()

    def prioritize_combatant(self, f):
        # Keep the original station on the driver for capture protection and
        # clear verification. Only a full scan can change the combat target.
        if (
            not self.spot or self.capture_target or self.report or not f.in_battle
            or not f.scanned or self.combat_scan == f.seq
            or (self.attacker and self.station is None)
        ):
            return
        self.combat_scan = f.seq
        # The game may lock a different member of the same group before its
        # aggro row arrives. Restore group ownership before checking that lock.
        if (
            self.station is not None and f.locked != self.attacker
            and matches(self.station, f) and lock_in_reach(f)
        ):
            self.spot, self.station = self.station, None
            self.attacker = 0
            self.pursuit_seq = self.pursuit_target = None
            self.need_approach = self.relock_pending = False
            self.aim.reset()
        # A station member can be locked before ATTACKER is reported. A
        # verified combatant can also vanish from that list between attacks.
        if (
            (self.attacker or f.locked not in f.attackers)
            and matches(self.spot, f) and lock_in_reach(f)
        ):
            return
        selected = active_attacker(f)
        if (
            selected and selected[0] != f.locked and matches(self.spot, f)
            and f.locked in f.monsters and f.target_hp != (f.locked, 0)
            and selected[1].dist(f) > LOCK_APPROACH
        ):
            return
        if not selected:
            if self.station is not None:
                self.spot, self.station = self.station, None
                self.attacker = 0
                self.pursuit_seq = self.pursuit_target = None
                if self.enemy and not belongs_to(self.spot, f, self.enemy):
                    raise NoTarget("交战敌人已离场，复核原扫荡目标")
            return
        entity, target = selected
        if entity == self.attacker:
            return
        if self.station is None:
            self.station = self.spot
        self.spot, self.attacker = target, entity
        self.pursuit_seq = self.pursuit_target = None
        self.need_approach = self.relock_pending = False
        self.aim.reset()
        self.log(f"确认交战目标 #{entity} · 距离 {target.dist(f):.1f} 米")
        if self.enemy and self.enemy != entity:
            if f.locked != entity:
                raise NewCombatant()
            self.enemy = entity
            self.unlocked = False
            self.reorient = True

    def record_lock_request(self, mob):
        if self.on_lock_request:
            self.on_lock_request()
            return
        scan = self.station_scan
        now = time.monotonic()
        if not mob or not scan or now > self.station_scan_until or not scan.rage.get(mob.entity):
            return
        from region_bosses import boss_spawn

        owner = scan.foes.get(mob.entity)
        if owner and boss_spawn(scan.world, owner[0], owner[1], mob.pet):
            self.progress.rage_locks.request(mob.entity, now)

    def wait_out_rage(self, f):
        locks = self.progress.rage_locks
        entity = locks.entity
        if not entity or self.capture_target:
            return
        if f.locked == entity or f.in_battle is False:
            locks.waiting(entity, False, f.locked, time.monotonic(), self.log)
            return
        now = time.monotonic()
        scan = f if f.scanned else self.station_scan
        if not scan or (scan is not f and now > self.station_scan_until):
            return
        if entity not in scan.rage or not locks.waiting(
            entity, scan.rage[entity], f.locked, now, self.log
        ):
            return
        self.inputs.clear()
        self.middle_release_at = None
        self.synergy_sample = None
        temporary = self.watch is None
        if temporary:
            from skill_guard import Watch

            self.watch = vars(self.driver).get("travel_watch") or Watch(self.log)
        try:
            while f.in_battle and f.mode == "play" and f.world == self.world and f.mount == 0:
                if f.locked == entity or (f.scanned and entity not in f.monsters):
                    break
                if f.rage.get(entity) is False:
                    break
                if not self.guard_during_wait(f) and self.arena.needed(f, self.log):
                    self.arena.step(f, self.inputs)
                self.driver.pause(0.015)
                f = self.observe()
                if self.protect and f.mode == "play" and f.world == self.world and f.mount == 0:
                    self.protect(f)
        finally:
            if temporary:
                if self.watch is not vars(self.driver).get("travel_watch"):
                    self.watch.close()
                self.watch = None
        self.progress.rage_locks = RageLocks()
        self.log(f"BOSS #{entity} 结束狂暴防御等待，重新核对目标")
        raise NewCombatant()

    def handle_shield(self, f):
        """Suspend the normal rotation until the centre stops emitting waves."""
        watch = self.shield_watch
        if (not watch or self.report or not f.in_battle or f.world != self.world
                or f.mode != "play" or f.mount != 0 or f.top_page not in ("", "pageMainCity")):
            return
        hero = rot.active(f)
        if not hero or hero.hp <= 0 or f.capture_active:
            return
        now = time.monotonic()
        sample = watch.observe(now, f)
        boss = amalthea.phase(sample)
        if not boss or (boss.skill == amalthea.BURST and boss.frame > 125):
            return
        if self.capture_target and self.capture_target != boss.entity:
            return
        zone = self.arena.zone
        if not zone or math.hypot(f.x - zone.x, f.z - zone.z) > 45:
            return
        self.inputs.clear()
        self.middle_release_at = self.synergy_sample = None
        self.progress.rage_locks = RageLocks()
        self.aim.reset()
        saved_watch, saved_anchor = self.watch, self.dodge_anchor
        self.watch, self.dodge_anchor = watch, zone
        self.log("阿玛尔蒂亚 · 暂停连招与本体锁定，保持距离，迎向球心闪避")
        start = last_seen = now
        relay = amalthea.DodgeRelay()
        try:
            while (f.world == self.world and f.mode == "play" and f.mount == 0
                   and f.in_battle and f.top_page in ("", "pageMainCity")):
                self.driver.guard()
                if self.protect:
                    self.protect(f)
                hero = rot.active(f)
                if not hero or hero.hp <= 0 or f.capture_active:
                    break
                now = time.monotonic()
                if now - start > 75:
                    raise RuntimeError("阿玛尔蒂亚护壳阶段超过 75 秒，停止输入并复核战斗")
                current = amalthea.phase(sample)
                if not current:
                    self.inputs.clear()
                    # A brief feed gap must not resume the rotation during a pulse.
                    if (sample and any(m.entity == boss.entity for m in sample.enemies)
                            or now - last_seen > .45):
                        break
                elif (current.entity != boss.entity
                      or current.skill == amalthea.BURST and current.frame > 125):
                    break
                else:
                    last_seen = now
                    tide = watch.predictor.tide
                    self.skill_sample = sample
                    # Switch early enough to re-read the controlled hero before
                    # the dodge window. Never consume a cue on a switch request.
                    incoming = tide.imminent(.65, watch.predictor.used)
                    target = relay.choose(f, hero, now, incoming)
                    if target:
                        self.inputs.clear()
                        self.log(f"阿玛尔蒂亚 · {hero.slot} 号闪避不足，切至 {target.slot} 号准备闪避")
                        key = ord(str(target.slot))
                        try:
                            self.inputs.press(key)
                            self.driver.pause(.055)
                        finally:
                            self.inputs.release(key)
                    elif hero.switching or (relay.pending and not hero.dodge):
                        self.stop_movement()
                    elif self.guard_during_wait(f, observed=True):
                        # Three rapid requests are a conservative switch hint.
                        # The live dodge flag remains authoritative if no reserve is ready.
                        if self.last_guard_key == vk.VK_LSHIFT:
                            relay.dodged(hero.entity, now)
                    elif (f.walk_enabled is False or not f.forward or f.grounded is False
                          or math.hypot(f.forward[0], f.forward[2]) < .1
                          or now < self.defense_until or tide.imminent(.34, watch.predictor.used)):
                        self.stop_movement()
                    else:
                        distance = math.hypot(f.x - zone.x, f.z - zone.z)
                        moving = set()
                        if distance < 11.5 or distance > 15:
                            moving = toward(f, zone, math.pi if distance < 11.5 else 0.)
                        for key in MOVE_DIRECTIONS:
                            if key not in moving:
                                self.inputs.release(key)
                        for key in moving - self.inputs.held:
                            self.inputs.press(key)
                self.driver.pause(.015)
                f = self.observe()
                sample = watch.observe(time.monotonic(), f)
        finally:
            self.inputs.clear()
            self.watch, self.dodge_anchor = saved_watch, saved_anchor
            self.aim.reset()
            self.station_scan = self.pursuit_target = self.synergy_sample = None
        self.log("阿玛尔蒂亚 · 结束护壳应对，重新核对本体和战斗状态")
        raise NewCombatant()

    def guard_during_wait(self, f, *, observed=False):
        """Defend without starting a counter, a break or another polling loop."""
        if not self.watch or not f.in_battle or self.report:
            return False
        now = time.monotonic()
        if not observed:
            self.observe_defense(f, now)
        hero = rot.active(f)
        if (
            not hero or hero.hp <= 0 or hero.switching
            or not (hero.dodge or hero.counter) or now < self.defense_until
        ):
            return False
        cue = self.watch.sample(now)
        key = self.defense_key(cue, hero) if cue else None
        if not key:
            return False
        self.stop_movement()
        self.inputs.release("left")
        self.defense_until = now + DEFENSE_HOLD[key]
        self.last_guard_key = key
        action = "格挡" if key == "right" else "闪避"
        self.log(f"{hero.slot} 号 {rot.name(hero.role)} · 战斗等待中自动{action}")
        with defense_input(self.inputs, key, f, self.dodge_anchor):
            self.driver.pause(DEFENSE_HOLD[key])
        return True

    def move_off_wall(self, f):
        if not self.arena.zone or self.report or self.countering or self.confirming_role:
            return f
        end = time.monotonic() + 1.5
        while self.arena.needed(f, self.log):
            if (time.monotonic() >= end or self.can_break(f)
                    or any(key not in MOVE_KEYS for key in self.inputs.held)):
                break
            self.stop_movement()
            if not self.guard_during_wait(f) and not self.arena.step(f, self.inputs):
                break
            f = self.observe()
            if f.world != self.world or f.mode != "play" or f.mount != 0:
                raise NewCombatant()
            if self.protect:
                self.protect(f)
        return f

    def poll(self, defense=True):
        self.driver.guard()
        if self.interruption != getattr(self.driver, "interrupted", 0):
            self.interruption = self.driver.interrupted
            self.progress.last_damage_at = self.progress.engage_since = None
            self.middle_release_at = self.next_relock_at = self.pursuit_target = None
            self.synergy_sample = self.version = None
            self.restart_after_pause = self.attacking
        f = self.observe()
        if self.boss_station and f.world == self.world and boss_interlude(f):
            self.inputs.clear()
            f = wait_boss_hud(self.driver, f, self.log)
            if f.world == self.world and f.mode == "play" and f.mount == 0:
                self.version = self.station_scan = None
                self.pursuit_target = self.pursuit_seq = self.lost_since = None
                self.synergy_sample = None
                raise NewCombatant()
        if self.breaking:
            # The F animation is invulnerable and may temporarily remove the lock.
            # Keep checking the game context without interrupting it with inputs.
            if f.world != self.world or f.mode != "play" or f.mount != 0:
                raise RuntimeError("已切图、离开大世界或骑乘，停止破防")
            self.synergy_sample = None
            return f
        if f.break_ready is False or f.in_battle is False:
            self.break_used = False
        self.handle_shield(f)
        # A lock is required for attacking a boss, never for reacting to a hit.
        # Counter recovery monitors consecutive attacks in respond() itself.
        guard_only = (
            not defense or not self.enemy
            or (not f.locked and not self.unlocked)
        )
        if (
            guard_only and not self.countering
            and f.mode == "play" and f.world == self.world and f.mount == 0
            and not self.can_break(f)
            and self.guard_during_wait(f)
        ):
            # A defense input may move the hero or interrupt a held attack.
            # Verify the new frame before resuming a lock or sending an input.
            f = self.observe()
        if f.mode == "play" and f.world == self.world:
            require_flight(f)
        if f.world != self.world or f.mode != "play" or f.mount != 0:
            raise RuntimeError("已切图、离开大世界或骑乘，停止战斗")
        if self.protect:
            self.protect(f)
        self.wait_out_rage(f)
        f = self.move_off_wall(f)
        # Recheck capture HP restrictions before F, even while waiting for a lock.
        if guard_only and not self.report and not self.countering and self.can_break(f):
            self.trigger_break()
            return self.poll(False)
        # A collateral aggressor must not take over a finished task fight.
        station = self.station or (self.spot if not self.attacker else None)
        if station and self.free_aim() and model.site_count(station, f) == 0:
            self.cleared = True
            raise NoTarget("本站目标已清空")
        if not self.enemy and (self.progress.engage_since is not None or self.progress.last_damage_at is not None):
            self.check_timeout(f)
        # A lock-only update cannot replace or extend the full actor scan.
        now = time.monotonic()
        if f.scanned and (self.station_scan is None or self.station_scan_seq != f.seq):
            self.station_scan = f
            self.station_scan_seq = f.seq
            self.station_scan_until = now + .55
        self.close_enemy = self.nearby_combatant(f, now) if self.enemy and f.locked else None
        if self.close_enemy is None:
            self.prioritize_combatant(f)
            self.close_enemy = self.nearby_combatant(f, now)
        if self.attacker:
            if f.in_battle is not True:
                raise NoTarget("已脱战或战斗状态未知，停止追击")
            if f.enemy_hp.get(self.attacker) == 0 or f.target_hp == (self.attacker, 0):
                raise NoTarget("交战目标生命值已归零，重新核对")
            if f.scanned and self.attacker not in f.monsters:
                raise NoTarget("交战敌人已离场，重新核对")
            if f.scanned and self.attacker_choice and not (
                (self.close_enemy and self.attacker in f.attackers) or
                f.locked == self.attacker and lock_in_reach(f)
            ):
                selected = self.attacker_choice(f)
                if not selected:
                    raise NoTarget("现场已无交战目标")
                if selected[0] != self.attacker:
                    raise NoTarget("当前锁定已失效或超出追击距离，重新选择交战目标")
            if f.locked and f.locked != self.attacker and matches(self.spot, f):
                raise NoTarget("敌人身份已变化，重新核对")
        if self.report:
            hero = rot.active(f)
            if not hero or hero.hp <= 0:
                raise RuntimeError("当前角色不可用")
            now = time.monotonic()
            self.observe_defense(f, now)
            self.report.observe(now, self.skill_sample, f.current)
            if now >= self.report.end:
                raise LoopDone()
            return f
        eligible(f, self.spot)
        if reason := rot.blocker(f, self.plan):
            raise RuntimeError(reason)
        if self.close_enemy is not None:
            self.pursuit_target = self.close_enemy
            self.pursuit_until = self.station_scan_until
            self.pursuit_verified = True
            self.pursuit_seq = None
        else:
            self.track_enemy(f, now)
        if self.enemy:
            self.check_battle(f)
        if (
            self.spot is not None
            and not self.attacker
            and not self.capture_target
            and (f.in_battle or self.unlocked)
            and f.scanned
            and not f.locked
            and f.forward
            and not self.pursuit_target
            and not self.site_empty(f)
        ):
            # The group mask can outlive the actor. Do not spend another
            # three lock attempts on an empty scan or count it as a kill.
            self.missing = True
            raise NoTarget("现场扫描已无本站目标，继续扫荡")
        hero = rot.active(f)
        if (
            self.role
            and not self.confirming_role
            and (self.role != hero.role or self.role_entity != f.current or hero.switching)
        ):
            self.synergy_sample = None
            self.inputs.clear()
            self.log(f"角色复核异常 · 当前 {rot.name(hero.role)} · 需要 {rot.name(self.role)}")
            f = self.switch(self.role, self.role_delay, self.role_entry_only, correcting=True)
            hero = rot.active(f)
            if self.attacking:
                self.restart_after_pause = False
                raise RestartAttack("角色已校正")
        if self.enemy and (not self.unlocked or self.free_aim()):
            self.update_lock(f)
        if self.restart_after_pause and not self.countering and not self.confirming_role:
            self.restart_after_pause = False
            if self.attacking:
                raise RestartAttack("Lua 已恢复")
        if self.counter_window or (self.enemy and not guard_only):
            self.observe_defense(f, time.monotonic())
        if defense and self.enemy and not guard_only:
            cue = self.reaction(f)
            previous_breaks = self.break_count
            if cue and self.respond(cue, hero, f):
                f = self.poll(False)
                if self.attacking and self.break_count == previous_breaks:
                    raise RestartAttack("防御结束" if self.capture_target else "")
        if self.can_end_loop():
            condition = self.plan.end
            if condition.kind == "timer":
                if time.monotonic() >= self.loop_start + condition.value:
                    raise LoopDone()
            else:
                self.check_synergy(f)
        else:
            self.synergy_sample = None
        return f

    def track_enemy(self, f, now):
        # Full Lua scans occur every third update. A lock may have a fresher
        # position on intermediate frames. Never extend the TTL by polling twice.
        if f.locked:
            self.lost_since = None
        elif self.lost_since is None:
            self.lost_since = now
            self.pursuit_target = None
        if not f.forward and not f.locked:
            self.pursuit_target = None
            return
        if self.pursuit_seq == (f.seq, f.locked):
            return
        self.pursuit_seq = (f.seq, f.locked)
        if f.locked:
            if self.spot is not None and not matches(self.spot, f):
                self.pursuit_target = None
                return
            mob = f.monsters.get(f.locked)
            if (
                not mob
                and not f.scanned
                and self.pursuit_target
                and self.pursuit_target.entity == f.locked
            ):
                return
        else:
            if not f.scanned:
                return
            if self.unlocked:
                mob = f.monsters.get(self.enemy)
                if not belongs_to(self.spot, f, self.enemy):
                    mob = None
            else:
                mob = (
                    f.monsters.get(self.attacker)
                    if self.attacker
                    else candidate(f, self.spot, getattr(self.driver, "pet", None))
                )
        previous = self.pursuit_target
        if (mob and previous and f.locked == mob.entity == previous.entity
                and now < self.pursuit_until and abs(previous.y - f.y) <= 1
                and mob.y - previous.y > LOCK_HEIGHT):
            self.knockup = mob.entity, now + 0.45
        if (mob and previous and previous.entity == mob.entity and not f.locked
                and now < self.pursuit_until and mob.y > previous.y + 0.05):
            self.rising_scans += 1
        else:
            self.rising_scans = 0
        self.pursuit_target = mob
        # The camera may finish turning on an intermediate frame without FOE
        # rows. Keep ownership and position from the same scan, with one expiry.
        self.pursuit_verified = bool(mob and belongs_to(self.spot, f, mob.entity))
        self.pursuit_until = now + 0.55

    def chase_above(self, f, mob):
        if (not mob or f.locked or self.spot is None or self.capture_target
                or not self.pursuit_verified or f.mount != 0):
            return False
        rise = mob.y - f.y
        return rise <= AIR_CHASE_LIMIT and (
            rise > AIR_CHASE_HEIGHT or (rise > ABOVE_TARGET_HEIGHT and self.rising_scans >= 2)
        )

    def needs_air_chase(self, f, mob):
        return self.chase_above(f, mob) and math.hypot(mob.x - f.x, mob.z - f.z) > AIR_CHASE_STOP

    def stop_movement(self):
        for key in reversed(MOVE_KEYS):
            self.inputs.release(key)

    def reach(self, opening):
        if opening and self.unaware:
            return OPENING_RANGE
        return (
            CHASE_STOP if self.entered and (not opening or self.progress.opened) else OPENING_RANGE
        )

    def closer_target(self, f):
        """Only transfer a valid but distant lock to a verified nearby task member."""
        if not f.scanned or not self.spot or self.attacker or self.capture_target or not f.locked:
            return None
        locked = f.monsters.get(f.locked)
        if not locked or lock_in_reach(f):
            return None
        mob = candidate(f, self.spot, getattr(self.driver, "pet", None))
        if (
            mob
            and mob.entity != f.locked
            and f.foes.get(mob.entity)
            in {(p.object_id, p.group_id, p.slot) for p in self.spot.sites}
            and math.hypot(mob.x - f.x, mob.z - f.z) <= LOCK_APPROACH
            and abs(mob.y - f.y) <= LOCK_HEIGHT
        ):
            return mob
        return None

    def jump_obstacle(self, frame, direction, entity, opening):
        self.inputs.release(vk.VK_SHIFT)
        locked = frame.locked

        def tap():
            self.hold_key(vk.VK_SPACE, JUMP_PRESS, defense=False)

        def advance(_, delay):
            current = self.wait(delay, defense=not opening)
            target = self.live_target(current)
            walking = (
                direction.issubset(self.inputs.held)
                and target is not None and target.entity == entity
                and current.locked == locked
                and not self.site_empty(current)
            )
            return current, walking

        def rescue(current):
            # During combat the game disallows summoning. Only a pre-lock
            # approach can temporarily hand control back to navigation.
            self.stop_movement()
            mover = Travel(self.driver, self.log, transit=True)
            current = mover.jump_obstacle(current, direction, assisted=True)
            if current.mounted:
                current = mover.dismount(for_combat=True)
                if current.grounded is False:
                    current = self.driver.wait(
                        lambda v: v.mode == "play" and v.mount == 0 and v.grounded is True,
                        timeout=5, msg="二段跳骑乘后未确认落地", timeout_error=RetrySegment,
                    )
            return current

        return jump_past_obstacle(frame, direction, tap, advance, self.log, rescue if opening else None)

    def pursue(self, f, *, opening=False, relock=False, lock_radius=None, downhill=False):
        """Close the gap between attacks, never while holding a skill or counter."""
        if not opening and not self.enemy:
            return f
        start = progress = time.monotonic()
        best = math.inf
        entity = None
        started_locked = bool(f.locked)
        stop = self.reach(opening) if started_locked else LOCK_APPROACH
        forward_since = None
        forward_actor = None
        direction = frozenset()
        forward_x = forward_z = 0
        sprint_start = None
        walk = WalkWatch()
        try:
            while True:
                now = time.monotonic()
                mob = self.pursuit_target
                if opening and self.spot is not None and self.site_empty(f):
                    return f
                if opening and not started_locked and f.locked:
                    return f
                chasing_air = opening and self.chase_above(f, mob)
                if (
                    not mob
                    or now >= self.pursuit_until
                    or not f.forward
                    or math.hypot(f.forward[0], f.forward[2]) < 0.1
                    or (abs(mob.y - f.y) > AIRBORNE_HEIGHT and not chasing_air
                        and not (downhill and 5 < f.y - mob.y <= 12))
                    or rot.active(f).switching
                    or (self.blocked_enemy == mob.entity and now < self.retry_at)
                ):
                    return f
                if f.locked:
                    if mob.entity != f.locked:
                        return f
                    if self.enemy and self.closer_target(f):
                        self.stop_movement()
                        self.enemy = 0
                        self.drop_wrong_lock(f, transfer=True)
                        return self.acquire()
                elif (
                    started_locked
                    or not self.spot
                    or (
                        not opening
                        and (
                            not f.in_battle
                            or self.lost_since is None
                            or now - self.lost_since < RELOCK_DELAY
                        )
                    )
                ):
                    return f
                distance = math.hypot(mob.x - f.x, mob.z - f.z)
                if chasing_air:
                    stop = min(stop, AIR_CHASE_STOP)
                if entity is None:
                    if relock and not chasing_air:
                        stop = max(0.7 if downhill else 2.0, min(LOCK_APPROACH, distance - RELOCK_STEP))
                        if downhill and f.y - mob.y > LOCK_HEIGHT:
                            stop = min(stop, 1.2)
                    limit = stop if started_locked or relock or chasing_air else LOCK_RANGE
                    if lock_radius is not None and not started_locked:
                        limit = stop = min(stop, lock_radius)
                    if distance <= limit:
                        return f
                    entity = mob.entity
                    self.log(f"靠近目标 · #{entity} · 距离 {distance:.1f} m")
                elif entity != mob.entity:
                    if started_locked or not opening or distance <= (lock_radius or LOCK_RANGE):
                        return f
                    entity = mob.entity
                    best = math.inf
                    forward_since = None
                elif distance <= stop:
                    return f
                if distance < best - 0.45:
                    best, progress = distance, now
                # Chasing a retreating target can cover ground without closing
                # the gap. Don't treat that as a collision with terrain.
                advancing = (
                    forward_since is not None
                    and direction.issubset(self.inputs.held)
                    and math.hypot(f.x - forward_x, f.z - forward_z) > 1.2
                )
                desired = toward(f, mob)
                hero = rot.active(f)
                # Near a target, a small re-lock step or a skill animation is
                # not a wall. Count only uninterrupted walking in one direction.
                walking = (
                    forward_since is not None
                    and forward_actor == f.current
                    and direction == desired
                    and direction.issubset(self.inputs.held)
                    and not hero.q_active and hero.skill <= 0
                    and (not f.in_battle or distance > OPENING_RANGE)
                )
                if self.boss_station and f.walk_enabled is False:
                    self.stop_movement()
                    forward_since = None
                    # A movement lock must not keep the attack loop inside pursuit.
                    if now - start >= 0.35:
                        return f
                    self.driver.pause(0.02)
                    f = self.poll(defense=not opening)
                    continue
                stalled = self.spot is not None and not self.boss_station and walk.check(
                    f, now, walking, chasing=True)
                if stalled:
                    f = self.jump_obstacle(f, direction, entity, opening)
                    self.stop_movement()
                    forward_since = None
                    best, progress = math.inf, time.monotonic()
                    continue
                if (now - progress >= 2.3 and not advancing) or now - start >= 5:
                    self.blocked_enemy = entity
                    self.retry_at = now + 2
                    self.log(f"追敌未能靠近 · 剩余 {distance:.1f} m · 暂停追击 2 秒")
                    return f
                # Submit direction first so Shift cannot become a stationary dodge.
                # Brake inside the attack radius. Keep tiny re-lock corrections short.
                if not desired:
                    forward_since = None
                elif (forward_since is None or direction != desired
                      or not direction.issubset(self.inputs.held) or forward_actor != f.current):
                    direction = frozenset(desired)
                    forward_since = now
                    forward_actor = f.current
                    forward_x, forward_z = f.x, f.z
                    sprint_start = None
                can_sprint = (
                    bool(desired) and f.mount == 0 and f.grounded is not False and f.walk_enabled is not False
                    and not hero.q_active and hero.skill <= 0
                    and distance > stop + (0.6 if vk.VK_SHIFT in self.inputs.held else 1.5)
                    and (not relock or distance - stop > 3)
                )
                if not can_sprint:
                    sprint_start = None
                elif (sprint_start is not None and f.seq != sprint_start[0]
                      and now - sprint_start[1] >= SPRINT_DIRECTION_LEAD):
                    desired.add(vk.VK_SHIFT)
                for key in reversed(MOVE_KEYS):
                    if key not in desired:
                        self.inputs.release(key)
                for key in MOVE_KEYS:
                    if key in desired and key not in self.inputs.held:
                        self.inputs.press(key)
                if can_sprint and sprint_start is None:
                    # Count from the last direction key's acknowledgement, including diagonals.
                    sprint_start = f.seq, time.monotonic()
                time.sleep(0.012)
                f = self.poll(defense=not opening)
                if forward_since is not None and not direction.issubset(self.inputs.held):
                    # Defence released movement. Its counter window isn't
                    # evidence of a blocked chase, so measure again after it.
                    forward_since = None
                    best = math.inf
                    walk = WalkWatch()
                    progress = time.monotonic()
        finally:
            if entity is not None:
                self.stop_movement()
                self.reorient = True

    def observe_defense(self, f, now):
        self.skill_sample = self.watch.observe(now, f) if self.watch else None
        if self.counter_window:
            self.counter_window.observe(f, self.skill_sample)

    def defense_key(self, cue, hero):
        if cue == "parry" and hero.counter:
            return "right"
        if hero.dodge:
            return vk.VK_LSHIFT
        action = "尝试格挡" if cue == "parry" else "尝试闪避"
        self.log(
            f"{rot.name(hero.role)} · {action} · Lua 闪避 {hero.dodge} 格挡 {hero.counter} · 无可用应对"
        )

    def can_break(self, f):
        return (
            self.plan.auto_break
            and not self.breaking
            # F clears held inputs. Recheck the live prompt after the new
            # character has been confirmed, never replay a stale prompt.
            and not self.confirming_role
            and (not self.capture_target or not f.locked or f.locked == self.capture_target)
            and not self.break_used
            and f.in_battle is True
            and f.break_ready is True
            and rot.active(f) is not None
            and not rot.active(f).switching
        )

    def reaction(self, f):
        if self.can_break(f):
            return "break"
        now = time.monotonic()
        hero = rot.active(f)
        if (
            hero.switching
            or not (hero.dodge or hero.counter)
            or (self.report and not self.report.sample)
        ):
            return
        if self.watch and (self.enemy or self.report) and now >= self.defense_until:
            return self.watch.sample(now)

    def trigger_break(self):
        self.break_used = True
        self.breaking = True
        self.break_count += 1
        self.defense_until = 0
        self.inputs.clear()
        self.middle_release_at = None
        try:
            self.log(f"破防按钮已亮 · 按 F · {self.plan.break_time:g} 秒后继续战斗方案")
            self.hold_key(ord("F"), 0.075)
            self.wait(self.plan.break_time, defense=False)
        finally:
            self.breaking = False

    def respond(self, cue, hero, frame=None):
        # A new hit can interrupt recovery. Handle it in this loop so repeated
        # attacks never nest calls to respond() or replay an earlier counter.
        acted = False

        def interrupted(f):
            nonlocal cue
            cue = self.reaction(f)
            return bool(cue)

        self.countering = True
        try:
            while cue:
                if cue == "break":
                    self.trigger_break()
                    return True
                key = self.defense_key(cue, hero)
                if not key:
                    return acted
                self.stop_movement()
                self.inputs.release("left")
                self.log(
                    f"{hero.slot} 号 {rot.name(hero.role)} · "
                    + "自动"
                    + ("格挡" if key == "right" else "闪避")
                    + f" · Lua 闪避 {hero.dodge} 格挡 {hero.counter}"
                )
                started = time.monotonic()
                self.defense_until = started + DEFENSE_HOLD[key]
                acted = True
                before = frame or self.poll(False)
                stamp = before.motion_ms or 0
                if isinstance(self.skill_sample, Sample):
                    stamp = max(stamp, self.skill_sample.ms)
                self.counter_window = CounterWindow(hero, key, before.seq, stamp)
                self.missed_stance = None
                sample = self.skill_sample
                guard_skill = (
                    sample.parry_id if isinstance(sample, Sample)
                    and sample.hero == before.current and sample.parry_id > 0
                    else hero.role * 100 + 27
                )
                with defense_input(self.inputs, key, before, self.dodge_anchor):
                    if self.report:
                        self.report.pressed(key)
                    self.wait(DEFENSE_HOLD[key], defense=False)
                released = time.monotonic()
                # A parry can itself expose the F button. Check a fresh HUD
                # sample before committing to the left-click counter.
                check = self.wait(
                    0.12 if not self.capture_target and self.plan.auto_break and before.in_battle else 0,
                    defense=False,
                    until=lambda f, seq=before.seq: f.seq != seq or self.can_break(f),
                )
                if self.can_break(check):
                    self.trigger_break()
                    return True
                if self.capture_target:
                    return True
                if key == "right":
                    # The next HUD frame can precede the parry impact. Keep
                    # listening for F and successive hits while the guard lands.
                    check = self.wait(
                        max(0, released + PARRY_COUNTER_DELAY - time.monotonic()),
                        defense=False,
                        until=interrupted,
                    )
                    if cue:
                        frame, hero = check, rot.active(check)
                        continue
                if (
                    (self.report and not check.in_battle)
                    or check.current != before.current
                    or rot.active(check).switching
                ):
                    return True
                self.log(
                    f"左键反击 · 防御松开后 {time.monotonic() - released:.2f} 秒 · 当前技能 {rot.active(check).skill}"
                )
                clicked = time.monotonic()
                self.hold_key("left", 0.06)
                cue = None
                end = started + self.plan.counter_time
                confirm_by = max(started + COUNTER_CONFIRM, clicked + COUNTER_AFTER_CLICK)
                after = self.wait(
                    max(0, min(end, confirm_by) - time.monotonic()),
                    defense=False,
                    until=interrupted,
                )
                if not cue and not self.counter_window.confirmed:
                    if key == "right":
                        self.missed_parries += 1
                        self.missed_stance = before.current, guard_skill
                    self.log("未检测到反击动作，跳过剩余等待，继续战斗方案")
                    return True
                if not cue and time.monotonic() < end:
                    after = self.wait(
                        max(0, end - time.monotonic()), defense=False, until=interrupted
                    )
                frame = after
                hero = rot.active(after)
                if not cue:
                    self.log(
                        f"反击等待结束 · {hero.slot} 号 {rot.name(hero.role)} · 实体 {after.current} · 当前技能 {hero.skill}"
                    )
            return acted
        finally:
            self.counter_window = None
            self.countering = False

    def run_defense_test(self):
        """Run the same reactions as a rotation, without lock, pursuit or switching."""
        from skill_guard import Watch

        self.watch = Watch(self.log, feedback=True)
        self.report = DefenseReport(self.log)
        next_status = 0
        try:
            mode = "破防优先" if self.plan.auto_break else "破防关闭"
            self.log(f"防御测试 60 秒 · 反击 {self.plan.counter_time:g} 秒 · {mode} · {background.shortcut()} 停止")
            while True:
                f = self.poll(False)
                now = time.monotonic()
                if cue := self.reaction(f):
                    self.respond(cue, rot.active(f), f)
                    next_status = now + 2
                elif now >= next_status:
                    status = (
                        "等待攻击"
                        if self.watch.ready
                        else "请引敌"
                        if self.report.sample
                        else "等待 Lua 采样"
                    )
                    self.log(
                        f"{math.ceil(self.report.end - now)} 秒 · {status} · {self.report.summary()}"
                    )
                    next_status = now + 1
                time.sleep(0.012)
        except LoopDone:
            self.log(f"防御测试结束 · {self.report.final_summary()}")
        except RuntimeError as exc:
            raise RuntimeError(f"{exc} · {self.report.final_summary()}") from exc
        finally:
            try:
                self.inputs.clear()
            finally:
                self.watch.close()
                self.report = self.watch = None

    def wait(self, seconds, *, defense=True, until=None):
        end = time.monotonic() + seconds
        previous_breaks = self.break_count
        while True:
            f = self.poll(defense)
            # F already released the held keys and waited its configured delay.
            # Never finish the original charge timer on top of that pause.
            if self.break_count != previous_breaks or (until and until(f)):
                return f
            left = end - time.monotonic()
            if self.can_end_loop() and self.plan.end.kind == "timer":
                remaining = self.loop_start + self.plan.end.value - time.monotonic()
                if remaining <= 0:
                    raise LoopDone()
                left = min(left, remaining)
            if left <= 0:
                return f
            time.sleep(min(left, 0.012))

    def tap(self, key, duration=0.075, *, defense=False):
        before = self.poll(False)
        if (
            self.unlocked and key in ("left", ord("Q"), ord("E"), ord("R"))
            and not self.within_unlocked_reach(before, False)
        ):
            raise NoTarget("无锁定出招前目标状态已变化，重新核对")
        if (
            self.capture_target
            and before.locked != self.capture_target
            and key in ("left", ord("Q"), ord("E"), ord("R"))
        ):
            raise NoTarget("压血前锁定已变化，停止攻击")
        if key in ("left", ord("Q"), ord("E"), ord("R")):
            self.strike_sent = True
            self.defer_lock = False
        self.hold_key(key, duration, defense=defense)
        if key in (ord("Q"), ord("E"), ord("R")):
            self.last_skill_release = time.monotonic()
        return before

    def hold_key(self, key, duration, *, defense=False):
        self.inputs.press(key)
        try:
            if self.report:
                self.report.pressed(key)
            self.wait(duration, defense=defense)
        finally:
            self.inputs.release(key)

    def live_target(self, f):
        mob = self.pursuit_target
        if (
            not mob
            or time.monotonic() >= self.pursuit_until
            or (not f.locked and (not f.forward or math.hypot(f.forward[0], f.forward[2]) < 0.1))
            or (f.locked and mob.entity != f.locked)
            or (not f.locked and math.hypot(mob.x - f.x, mob.z - f.z) < 0.25)
        ):
            return None
        return mob

    def in_range(self, f, mob):
        # A verified attacker can remain above or below the normal lock
        # threshold indefinitely. Do not relax capture checks.
        limit = (
            LOCK_HEIGHT
            if self.capture_target
            else combat_height(f, mob, verified=self.attacker == mob.entity)
        )
        # A middle click can select a different flying member of the same pack.
        # Recheck the actual lock, including when resuming with an existing lock.
        if not self.capture_target and mob.y >= f.y and (
            self.air_target == mob.entity
            or (self.spot is not None and mob.entity == f.locked and matches(self.spot, f))
        ):
            limit = AIRBORNE_HEIGHT
        if not self.capture_target and self.lower_target == mob.entity and mob.y < f.y:
            limit = AIRBORNE_HEIGHT
        return math.hypot(mob.x - f.x, mob.z - f.z) <= LOCK_RANGE and abs(mob.y - f.y) <= limit

    def ready_to_fight(self, f):
        mob = self.live_target(f)
        return bool(
            mob and self.in_range(f, mob)
            and (f.locked or abs(yaw_error(f, mob)) <= YAW_TOLERANCE)
        )

    def face_target(self, f, *, before_approach=False):
        # Turn toward the same live entity used for walking. A timeout must
        # never be interpreted as a successful turn during a sweep.
        started = time.monotonic()
        initial = rot.active(f)
        actor, target = f.current, self.enemy
        initial_skill = initial.skill if initial else -1
        self.aiming = True
        try:
            while not f.locked:
                mob = self.live_target(f)
                deadline = started + (2.5 if background.enabled and mob else 1.0)
                # Entry skills sometimes own the camera longer than the
                # switch delay. Allow that animation to finish, only with
                # fresh evidence of the same actor and ordinary opponent.
                if (initial_skill > 0 and self.entered and self.unlocked and self.free_aim()
                        and f.in_battle and actor == f.current and mob and self.pursuit_verified
                        and target == self.enemy == mob.entity and self.in_range(f, mob)):
                    deadline = max(deadline, started + 2.2)
                if before_approach and self.needs_air_chase(f, mob):
                    break
                if mob and self.aim.aligned(f, mob, self.inputs.turn, self.log):
                    break
                if self.spot is None and not mob and (f.scanned or not f.forward):
                    break
                if time.monotonic() >= deadline:
                    if self.spot is None:
                        break
                    raise NoTarget("目标位置不可用或镜头未对准，暂不锁定")
                f = self.wait(
                    0.1, defense=False, until=lambda v, seq=f.seq: v.locked or v.seq != seq
                )
            return f
        finally:
            self.aiming = False
            self.aim.reset()

    def lock_once(self, f, radius=None):
        def ready(v):
            mob = self.live_target(v)
            if not mob:
                return False
            if not self.ready_to_fight(v):
                # Permit a close middle-click attempt without extending attack range.
                if not (self.chase_above(v, mob) and abs(yaw_error(v, mob)) <= YAW_TOLERANCE
                        and math.hypot(mob.x - v.x, mob.z - v.z) <= AIR_CHASE_STOP + 1):
                    return False
            return radius is None or math.hypot(mob.x - v.x, mob.z - v.z) <= radius

        if self.spot is not None and not ready(f):
            # A dismount can be confirmed before the character lands.
            f = self.wait(0.55, defense=False, until=lambda v: v.locked or ready(v))
            if f.locked:
                return f
        if self.spot is not None and (not ready(f) or self.site_empty(f)):
            mob = self.live_target(f)
            if (radius is not None and mob and not self.site_empty(f)
                    and mob.y - f.y > ABOVE_TARGET_HEIGHT and self.can_open_unlocked(f, mob)):
                self.lock_attempt = mob.entity
                return f
            raise NoTarget("目标距离或视角不符合要求，暂不锁定")
        self.lock_attempt = self.pursuit_target.entity if self.pursuit_target else 0
        self.log("中键锁定目标，核对奇波组与成员编号")
        self.inputs.press("middle")
        try:
            self.record_lock_request(self.pursuit_target)
            self.wait(LOCK_TAP, defense=False)
        finally:
            self.inputs.release("middle")
        return self.wait(0.65 if self.spot else 1.4, defense=False, until=lambda f: bool(f.locked))

    def drop_wrong_lock(self, f, *, transfer=False):
        old = f.locked
        if not matches(self.spot, f):
            self.mislocked = True
        self.need_approach = not transfer
        self.aim.reset()
        if transfer:
            self.log(
                f"取消原锁定 #{old}，转向最近交战敌人"
                if self.attacker else f"锁定 #{old} 已超过 {LOCK_RANGE:g} 米，转向 {LOCK_APPROACH:g} 米内任务目标"
            )
        else:
            self.log(f"锁定 #{old} 不属于本站任务目标，取消后靠近目标")
        self.inputs.press("middle")
        try:
            self.wait(LOCK_TAP, defense=False)
        finally:
            self.inputs.release("middle")
        f = self.wait(0.55, defense=False, until=lambda v: v.locked != old)
        if f.locked == old:
            raise NoTarget("未确认取消误锁，暂停锁定")
        return f

    def try_lock(self, f, radius=None):
        # A distant, confirmed attacker may be circling faster than the camera
        # can settle. Walk using its world position, then aim inside lock range.
        distant = self.live_target(f)
        if (
            not f.locked and radius and self.attacker and distant
            and self.pursuit_verified and distant.entity == self.attacker
            and math.hypot(distant.x - f.x, distant.z - f.z) > radius
        ):
            self.log(f"交战敌人 #{self.attacker} 较远，先靠近再瞄准")
        else:
            f = self.face_target(f, before_approach=radius is not None)
        if f.locked:
            return f
        if self.spot is None:
            return self.lock_once(f)
        mob = self.live_target(f)
        if not mob:
            raise NoTarget("未找到本站目标")
        if radius and mob.y > f.y + ABOVE_TARGET_HEIGHT and self.pursuit_verified:
            self.air_target = mob.entity
        downhill = bool(radius and f.y - mob.y >= 1.2 and self.pursuit_verified)
        # A ledge can reject the very first lock before a middle click is sent.
        # Treat it as a failed approach rather than repeating that height check.
        if downhill and f.y - mob.y > LOCK_HEIGHT and not self.in_range(f, mob):
            self.need_approach = True
        x, z = f.x, f.z
        before = math.hypot(mob.x - x, mob.z - z)
        airborne = radius is not None and self.needs_air_chase(f, mob)
        if airborne:
            self.log(f"目标 #{mob.entity} 高出 {mob.y - f.y:.1f} 米，先追近再锁定")
        if airborne or self.need_approach or before > (radius or LOCK_RANGE):
            # At point-blank range the 2 m approach stop leaves no room to
            # reduce distance further. Change the viewing angle instead.
            close_retry = self.need_approach and before <= 2.4 and not downhill
            if close_retry:
                self.log(f"误锁后已贴近目标 · {before:.1f} m · 侧移后重新瞄准")
                self.hold_key(ord("D"), 0.14, defense=False)
                f = self.poll(False)
            else:
                if downhill and self.need_approach:
                    self.log(f"目标在下方 {f.y - mob.y:.1f} 米，先向目标走近再锁定")
                f = self.pursue(
                    f, opening=True, relock=self.need_approach, lock_radius=radius, downhill=downhill
                )
            if f.locked:
                return f
            # Reuse the scan that ended the walk, including a closer member
            # of the same encounter. Do not restart the whole battle for it.
            seq, scanned = f.seq, f.scanned
            f = self.wait(
                0.45,
                defense=False,
                until=lambda v: v.locked or (v.seq != seq and (scanned or v.scanned)),
            )
            if not f.locked and (f.seq == seq or not (scanned or f.scanned)):
                raise NoTarget("靠近后未收到新的位置，暂不锁定")
            if downhill and not f.locked and f.grounded is False:
                f = self.wait(2.0, defense=False, until=lambda v: v.locked or v.grounded is True)
                if not f.locked and f.grounded is False:
                    raise NoTarget("下落中，等落地后再锁定")
            f = self.face_target(f)
            if f.locked:
                return f
            current = self.live_target(f)
            if not current:
                raise NoTarget("靠近时目标已消失，暂停锁定")
            distance = math.hypot(current.x - f.x, current.z - f.z)
            if (
                downhill and current.entity == mob.entity and self.pursuit_verified
                and math.hypot(f.x - x, f.z - z) >= 0.4
            ):
                self.lower_target = current.entity
            if (
                self.need_approach
                and not close_retry
                and distance > 2.4
                and (
                    math.hypot(f.x - x, f.z - z) < 0.4
                    or (current.entity == mob.entity and before - distance < 0.4)
                )
            ):
                raise NoTarget("未能走近目标，不在原地重复锁定")
        return self.lock_once(f, radius)

    def within_reach(self, f, opening=False):
        mob = self.live_target(f)
        return bool(
            mob and matches(self.spot, f) and self.in_range(f, mob)
            and math.hypot(f.x - mob.x, f.z - mob.z) <= self.reach(opening)
        )

    def nearby_strike(self, f, opening):
        """Allow a strike near another live task member without touching the lock."""
        station = self.sweep_station
        scan = self.station_scan
        if (
            not station or self.capture_target or self.report or self.unlocked
            or not f.locked or f.locked != self.enemy or f.target_hp == (f.locked, 0)
            or not matches(station, f) or not matches(self.spot, f)
            or scan is None or time.monotonic() >= self.station_scan_until
            or scan.locked != f.locked
        ):
            return False
        locked = f.monsters.get(f.locked) or scan.monsters.get(f.locked)
        if locked and math.hypot(locked.x - f.x, locked.z - f.z) > LOCK_RANGE:
            return False
        members = {(p.object_id, p.group_id, p.slot): p for p in station.sites}
        nearest = None
        for entity, mob in scan.monsters.items():
            if entity == f.locked or not mob:
                continue
            member = members.get(scan.foes.get(entity))
            if not member or member.pet != mob.pet or model.alive(member, f) == 0:
                continue
            distance = math.hypot(mob.x - f.x, mob.z - f.z)
            height = AIRBORNE_HEIGHT if mob.y >= f.y else combat_height(f, mob)
            if distance <= self.reach(opening) and abs(mob.y - f.y) <= height:
                if nearest is None or distance < nearest[0]:
                    nearest = distance, entity
        if nearest is None:
            return False
        distance, entity = nearest
        if self.fallback_pair != (f.locked, entity):
            self.log(f"保底出招 · 保持锁定 #{f.locked} · 本站目标 #{entity} 距离 {distance:.1f} 米")
            self.fallback_pair = f.locked, entity
        return True

    def prepare_strike(self, f, *, opening=False):
        """The camera follows a lock, but movement turns the active character."""
        if self.close_enemy is not None:
            if (opening and not f.locked and f.forward and
                    abs(yaw_error(f,self.close_enemy)) > YAW_TOLERANCE):
                self.aim.align_point(f, self.close_enemy, self.inputs.turn, self.log)
            return f
        if self.spot is None or not self.enemy:
            return self.pursue(f, opening=opening)
        if self.unlocked:
            mob = self.live_target(f)
            if opening and mob and self.chase_above(f, mob):
                f = self.face_target(f)
            if not self.within_unlocked_reach(f, opening):
                f = self.pursue(f, opening=True, lock_radius=self.reach(opening))
                if self.unlocked and not self.within_unlocked_reach(f, opening):
                    f = self.face_target(f)
            if self.unlocked:
                if not self.within_unlocked_reach(f, opening):
                    raise NoTarget("无锁定目标已离开攻击范围")
                mob = self.live_target(f)
                heading = math.atan2(mob.x - f.x, mob.z - f.z)
                turned = self.facing and abs(
                    math.remainder(heading - self.facing[2], math.tau)
                ) > math.radians(35)
                if opening or self.reorient or turned:
                    self.hold_key(ord("W"), FACE_TAP, defense=not opening)
                    self.facing = (f.current, self.enemy, heading)
                    self.reorient = False
                    f = self.poll(False)
                    if f.grounded is False:
                        f = self.wait(0.75, defense=False, until=lambda v: v.grounded is True)
                        if f.grounded is False:
                            raise NoTarget("靠近目标后仍在下落，落地后重新核对")
                if self.unlocked:
                    if not self.within_unlocked_reach(f, opening):
                        # The turn tap changes our position as well as our heading.
                        # The same live actor may now be just outside the yaw band.
                        mob = self.live_target(f)
                        if (not f.locked and mob and mob.entity == self.enemy
                                and self.pursuit_verified and not self.site_empty(f)):
                            if math.hypot(mob.x - f.x, mob.z - f.z) > self.reach(opening):
                                f = self.pursue(f, opening=True, lock_radius=self.reach(opening))
                            if not f.locked and not self.within_unlocked_reach(f, opening):
                                f = self.face_target(f)
                        if self.unlocked and not self.within_unlocked_reach(f, opening):
                            self.need_approach = True
                            raise NoTarget("转身后未确认本站目标的朝向或距离，重新核对")
                    if self.unlocked:
                        return f
        if not f.locked or not self.live_target(f):
            f = self.wait(
                0.4, defense=not opening, until=lambda v: v.locked and self.live_target(v)
            )
        if not matches(self.spot, f):
            if self.relock_pending and self.live_target(f):
                raise WrongLock()
            raise NoTarget("出招前已失去锁定")
        # Follow the selected enemy first. A nearby pack member is a fallback
        # only if pursuing the original actor could not get us into range.
        f = self.pursue(f, opening=opening)
        if self.close_enemy is not None:
            return f
        # Only a sudden rise of the same grounded enemy is a knock-up.
        # A hovering enemy or a station with a different Y needs no delay.
        if self.knockup and self.knockup[0] == f.locked:
            entity, until = self.knockup
            self.knockup = None
            if until > time.monotonic():
                f = self.wait(until - time.monotonic(), defense=not opening,
                              until=lambda v: v.locked != entity or (
                                  entity in v.monsters and v.monsters[entity].y - v.y <= LOCK_HEIGHT
                              ))
        # Once locked, the game owns the camera. Only wait for a short
        # knock-up to end, never for the camera to face the target.
        if not self.within_reach(f, opening):
            if self.nearby_strike(f, opening):
                return f
            mob = self.live_target(f)
            if mob and abs(mob.y - f.y) > LOCK_HEIGHT and not self.in_range(f, mob):
                f = self.wait(
                    0.7, defense=not opening,
                    until=lambda v: (
                        not v.locked or self.within_reach(v, opening) or self.nearby_strike(v, opening)
                    ),
                )
            if (self.mimic is not None and f.locked == self.attacker and f.grounded is False
                    and mob and f.y - mob.y > AIRBORNE_HEIGHT):
                f = self.wait(2, defense=False, until=lambda v: (
                    v.grounded is True or v.locked != self.attacker or self.within_reach(v, opening)))
            if not self.within_reach(f, opening):
                if not matches(self.spot, f):
                    raise NoTarget("出招前锁定已变化")
                if self.nearby_strike(f, opening):
                    return f
                mob = self.live_target(f)
                if not mob:
                    raise NoTarget(f"锁定 #{f.locked} 的位置尚未更新")
                distance = math.hypot(mob.x - f.x, mob.z - f.z)
                if (self.mimic is not None and not self.capture_target and f.locked == self.attacker
                        and self.mimic.low_strike(f, mob)):
                    self.log(f"宝箱怪 #{f.locked} · 水平 {distance:.1f} 米，高差 {mob.y-f.y:+.1f} 米"
                             "，保持锁定原地出招，复核掉血")
                    return f
                self.lock_out_of_reach = True
                raise NoTarget(
                    f"锁定 #{f.locked} 超出攻击范围 · 水平 {distance:.1f} 米"
                    f" · 高差 {mob.y - f.y:+.1f} 米"
                )
        if opening and not self.progress.opened:
            actor = f.current, f.locked
            self.hold_key(ord("W"), FACE_TAP, defense=False)
            f = self.poll(False)
            if self.close_enemy is not None:
                return f
            if actor != (f.current, f.locked) or not (
                self.within_reach(f, opening) or self.nearby_strike(f, opening)
            ):
                raise NoTarget("转身后重新核对目标，暂不出招")
        return f

    def can_open_unlocked(self, f, mob):
        if (f.locked or self.capture_target or not self.spot or not self.pursuit_verified
                or f.mount != 0 or f.grounded is False):
            return False
        distance = math.hypot(mob.x - f.x, mob.z - f.z)
        if ABOVE_TARGET_HEIGHT < mob.y - f.y <= AIR_CHASE_LIMIT:
            return distance <= LOCK_APPROACH
        return distance <= OPENING_RANGE and self.in_range(f, mob)

    def within_unlocked_reach(self, f, opening):
        if self.close_enemy is not None:
            return self.close_enemy.entity == self.enemy and time.monotonic() < self.station_scan_until
        mob = self.live_target(f)
        return (
            not f.locked
            and mob is not None
            and mob.entity == self.enemy
            and self.pursuit_verified
            and (self.in_range(f, mob) or self.can_open_unlocked(f, mob))
            and abs(yaw_error(f, mob)) <= YAW_TOLERANCE
            and math.hypot(mob.x - f.x, mob.z - f.z) <= self.reach(opening)
        )

    def start_unlocked(self, f=None):
        # Do not attack a stale location, a replacement spawn or a wrong lock.
        if f is None:
            f = self.wait(0.6, defense=False, until=lambda v: v.locked or v.scanned)
        if f.locked:
            if not matches(self.spot, f):
                raise WrongLock()
            self.enemy = f.locked
        else:
            mob = self.live_target(f)
            if (
                not f.scanned or not mob or mob.entity != self.lock_attempt
                or self.site_empty(f) or not self.can_open_unlocked(f, mob)
                or not belongs_to(self.spot, f, mob.entity)
            ):
                raise NoTarget("锁定失败，无法复核原目标或距离，停止出招")
            self.enemy = mob.entity
            self.unlocked = True
            self.opening_pass = not self.entered and f.in_battle is not True
            if self.opening_pass and self.progress.loop_start is None:
                self.reset_rotation()
            self.log(f"未锁定 · 面向目标 #{self.enemy} 执行战斗方案 · 高差 {mob.y - f.y:+.1f} 米")
        self.need_approach = False
        self.check_battle(f)
        return f

    def confirm_opening(self):
        if self.spot is None:
            return
        f = self.prepare_strike(self.poll(False), opening=True)
        self.progress.opened = True
        if self.unlocked:
            return
        self.enemy = f.locked
        mob = self.pursuit_target
        distance = f" · 距离 {math.hypot(f.x - mob.x, f.z - mob.z):.1f} m" if mob else ""
        self.log(f"开战确认 · 已锁定 #{f.locked}{distance}")

    def verify_new_lock(self, f):
        # A lock-only update can arrive before the scan reporting the new
        # attacker's identity. Do not toggle that lock off before checking.
        if (
            self.spot and not self.capture_target and f.in_battle and not f.scanned
            and f.locked and not matches(self.spot, f)
        ):
            old = f.locked
            f = self.wait(
                0.48, defense=False,
                until=lambda v: v.scanned or v.locked != old or v.in_battle is False,
            )
        return f

    def approach_opening(self, f):
        # Unlock updates can precede the next full scan of station members.
        self.need_approach = True
        if not f.scanned:
            f = self.wait(0.6, defense=False, until=lambda v: v.scanned or v.locked)
        if f.locked:
            return self.start_unlocked()
        mob = self.live_target(f)
        if (not f.scanned or not mob or not self.pursuit_verified or self.site_empty(f)
                or not belongs_to(self.spot, f, mob.entity)
                or (self.lock_attempt and self.lock_attempt != mob.entity)):
            raise NoTarget("靠近前无法确认本站原目标")
        self.lock_attempt = mob.entity
        self.log(f"未锁定本站目标 · 直接靠近 #{mob.entity} 尝试开战")
        if math.hypot(mob.x - f.x, mob.z - f.z) > OPENING_RANGE:
            f = self.pursue(f, opening=True, lock_radius=OPENING_RANGE, downhill=f.y - mob.y >= 1.2)
        # start_unlocked verifies identity, height and reach again. The normal
        # strike preparation checks facing and accepts a late automatic lock.
        return self.start_unlocked()

    def engage(self):
        """Start on a verified live enemy. Explicit acquisition is the fallback."""
        if not self.free_aim():
            return self.acquire()
        self.progress.resume_clock()
        if self.progress.engage_since is None and self.progress.last_damage_at is None:
            self.progress.engage_since = time.monotonic()
        f = self.poll(False)
        if not f.scanned and not self.close_enemy and (not f.locked or not matches(self.spot, f)):
            f = self.wait(.35, defense=False, until=lambda v: v.scanned)
        if self.close_enemy is not None:
            self.defer_lock = not self.strike_sent
            self.check_battle(f)
            return f
        if self.avoid_relock and f.locked and not matches(self.spot, f):
            f = self.verify_new_lock(f)
            if f.locked and not matches(self.spot, f):
                f = self.drop_wrong_lock(f)
        if not f.locked and not f.scanned:
            f = self.wait(0.25, defense=False, until=lambda v: v.scanned or v.locked)
        mob = self.live_target(f)
        if not f.locked and mob and self.pursuit_verified and f.scanned:
            if math.hypot(mob.x - f.x, mob.z - f.z) > OPENING_RANGE:
                f = self.pursue(f, opening=True, lock_radius=OPENING_RANGE)
                # A fresh scan after releasing movement accounts for coasting
                # and targets that changed direction while we closed the gap.
                f = self.wait(0.25, defense=False, until=lambda v, seq=f.seq: (
                    v.locked or (v.seq != seq and v.scanned)
                ))
                mob = self.live_target(f)
            if (not f.locked and mob and self.can_open_unlocked(f, mob)
                    and math.hypot(mob.x - f.x, mob.z - f.z) <= OPENING_RANGE):
                self.lock_attempt = mob.entity
                self.defer_lock = True
                self.strike_sent = False
                return self.start_unlocked(f if f.scanned else None)
        return self.acquire()

    def acquire(self):
        f = self.verify_new_lock(self.poll(False))
        staged = self.spot is not None and not self.capture_target
        stages = LOCK_STEPS[int(self.relock_pending):] if staged else (None,) * 3
        self.relock_pending = False
        for radius in stages:
            if self.spot is not None and self.site_empty(f):
                self.cleared = True
                raise NoTarget("本站目标已清空")
            if f.locked and self.spot is not None and not matches(self.spot, f):
                f = self.drop_wrong_lock(f, transfer=bool(self.attacker))
                if f.locked and not matches(self.spot, f):
                    continue
            elif self.closer_target(f):
                f = self.drop_wrong_lock(f, transfer=True)
            direct = staged and not self.boss_station and not self.entered and f.in_battle is False
            if not f.locked:
                if direct and self.need_approach:
                    return self.approach_opening(f)
                if radius is not None:
                    label = "交战敌人" if self.attacker else "本站目标"
                    self.log(f"瞄准{label} · 尝试在 {radius:g} 米内锁定")
                f = self.verify_new_lock(self.try_lock(f, radius))
            if matches(self.spot, f):
                self.need_approach = False
                self.enemy = f.locked
                self.log(f"已核对锁定目标 #{self.enemy} · {f.foes.get(self.enemy, '交战实体')}")
                self.check_battle(f)
                return f
            if self.spot is None or (not staged and not f.locked):
                break
            if staged:
                if f.locked:
                    f = self.drop_wrong_lock(f)
                    if f.locked:
                        continue
                if direct and f.in_battle is False:
                    return self.approach_opening(f)
                mob = self.live_target(f)
                if not mob or self.site_empty(f):
                    raise NoTarget("锁定时目标消失，重新核对现场")
                if mob.entity == self.lock_attempt and self.can_open_unlocked(f, mob):
                    return self.start_unlocked()
                if radius == LOCK_STEPS[-1]:
                    return self.start_unlocked()
                self.need_approach = True
        if f.locked and self.spot is not None and not matches(self.spot, f):
            self.drop_wrong_lock(f)
        raise NoTarget("未锁定本站目标，复核点位")

    def cast_q(self, frame):
        hero = rot.active(frame)
        if hero.q_active:
            self.log("Q 正在施放，跳过重复输入")
            return False
        opening = frame.in_battle is False
        self.log(
            f"Q 输入前 · 战斗状态 {frame.in_battle} · 技能 {hero.skill} · 帧 {hero.skill_frame}"
        )

        def changed(f):
            a = rot.active(f)
            return a.q_active or not a.q

        for attempt in range(2):
            if attempt:
                self.prepare_strike(self.poll())
            self.tap(ord("Q"))
            f = self.wait(0.48 if opening else 0.22, until=changed)
            current = rot.active(f)
            if changed(f):
                self.log("Q 已开始施放" if current.q_active else "Q 已转为未就绪")
                return True
            if (
                attempt
                or not opening
                or current.switching
                or not (f.in_battle or (hero.skill > 0 and current.skill <= 0))
            ):
                break
            self.log("开战或前一动作结束后 Q 仍就绪，补按一次")
        self.log(f"未确认 Q 施放，继续下一步 · 战斗状态 {f.in_battle} · 技能 {current.skill}")
        return True

    def cast(self, action):
        frame = self.poll()
        hero = rot.active(frame)
        if not getattr(hero, action):
            self.log(f"{rot.name(hero.role)}  {action.upper()} 未就绪，跳过")
            return False
        frame = self.prepare_strike(frame)
        hero = rot.active(frame)
        if not getattr(hero, action):
            return False
        if action == "q":
            return self.cast_q(frame)
        seq, actor, target = frame.seq, frame.current, frame.locked or self.enemy
        misses, breaks = self.missed_parries, self.break_count
        self.tap(ord(action.upper()))
        self.log(f"{rot.name(hero.role)} 已发送 {action.upper()}")
        if (
            action == "e"
            and self.spot is not None
            and target and not self.capture_target
            and (frame.locked or (self.unlocked and self.within_unlocked_reach(frame, False)))
            and frame.skill_cooldowns.get(frame.current, {}).get("e") == 0
            and (hero.q_active or hero.skill > 0)
        ):
            # Q and entry animations can swallow E while its button is lit.
            # Retry only on an independent, unchanged, still-ready sample.
            def changed(f):
                return (
                    f.current != actor
                    or (f.locked or (self.unlocked and self.enemy)) != target
                    or self.missed_parries != misses or self.break_count != breaks
                    or not rot.active(f).e
                    or f.skill_cooldowns.get(f.current, {}).get("e") != 0
                )

            fresh = self.wait(0.38, until=changed)
            # An entry or dodge can still be playing after 380 ms. Spending
            # the only retry inside that same action loses both inputs.
            if (not changed(fresh) and hero.skill > 0 and rot.active(fresh).skill == hero.skill
                    and fresh.seq > seq and self.entered):
                fresh = self.wait(0.62, until=lambda v: (
                    changed(v) or rot.active(v).skill != hero.skill
                ))
            if (
                fresh.seq > seq
                and not changed(fresh)
                and ((fresh.locked == target and self.within_reach(fresh))
                     or (self.unlocked and self.within_unlocked_reach(fresh, False)))
                and not rot.active(fresh).switching
            ):
                self.log("E 仍就绪且未进入冷却，已复核角色和目标，补按一次")
                self.tap(ord("E"))
        return True

    def switch(self, role, delay=0, entry_only=False, *, correcting=False):
        # Polling must still check the target, roster and stop keys while the
        # current actor is in transition, without recursively switching again.
        old, old_entity = self.role, self.role_entity
        self.role, self.role_entity = role, None
        self.confirming_role = True
        self.switch_sent = False
        try:
            f = self.poll(False)
            hero = rot.active(f)
            already_active = (
                not correcting
                and hero.role == role
                and not hero.switching
                and (old is None or (old == role and old_entity == f.current))
            )
            if not already_active or old is None:
                self.role_delay = delay
                self.role_entry_only = entry_only
            if not already_active:
                f = self.confirm_switch(f, role, delay, entry_only)
            self.role_entity = f.current
            return f
        finally:
            self.confirming_role = False

    def confirm_switch(self, f, role, delay, entry_only):
        name = rot.name(role)
        pause = 0 if entry_only else delay
        attempt = 0
        retry_at = 0.0
        sent_seq = -1
        last_seq, updated = f.seq, time.monotonic()
        deadline = updated - self.lua_paused + SWITCH_TIMEOUT
        interruption = self.interruption
        entity = None
        request_time = None
        idle_samples = 0
        requested = None
        while True:
            now = time.monotonic()
            if self.interruption != interruption:
                interruption = self.interruption
                deadline = now - self.lua_paused + SWITCH_TIMEOUT
                entity = None
                idle_samples, requested = 0, None
            fresh = f.seq > last_seq
            if fresh:
                last_seq, updated = f.seq, now
            elif now - updated >= model.RECOVERY_SECONDS:
                raise RuntimeError(f"切人时 Lua 帧连续 {model.RECOVERY_SECONDS} 秒未更新，停止战斗")
            hero = rot.active(f)
            target = rot.roster(f).get(role)
            if not target:
                raise RuntimeError(f"当前编队没有{name}，停止切人")
            # A live frame stream can report switching forever. Bound both
            # missed presses and blocked inputs, allowing the configured delay once.
            if fresh and now - self.lua_paused >= deadline + pause:
                reason = (
                    f"切人超时 · 目标 {target.slot} 号{name} · 已按键 {attempt} 次 · "
                    f"当前 {hero.slot} 号{rot.name(hero.role)} · "
                    f"切换状态 当前 {hero.switching} / 目标 {target.switching} · 帧 {f.seq}"
                )
                if self.boss_station or self.capture_target:
                    # Boss stations deliberately retry RetrySegment in place without a limit.
                    raise RuntimeError(reason)
                raise RetrySegment(reason)
            interval = 0.012
            if hero.role == role and f.current == target.entity and not hero.switching:
                idle_samples = 0
                # Two distinct post-input frames must agree on the active
                # entity. Rollback or a new entity restarts the delay as well.
                if entity != f.current:
                    entity, started, first_seq = f.current, now, None
                if first_seq is None and f.seq > sent_seq:
                    first_seq = f.seq
                left = started + pause - now
                if left > 0:
                    interval = min(interval, left)
                elif first_seq is not None and f.seq > first_seq:
                    elapsed = (
                        f" · 请求至确认 {now - request_time:.2f} 秒"
                        if request_time is not None
                        else ""
                    )
                    self.log(
                        f"已复核 {hero.slot} 号 {name} · 实体 {f.current} · 切人后等待 {now - started:.2f} 秒{elapsed}"
                    )
                    return f
            else:
                entity = None
                # A missed number key while the old actor is idle can be
                # retried early. Never infer a missed switch from stale data,
                # an active animation, defense or a changing party slot.
                if fresh and attempt == 1:
                    idle = (self.enemy and self.spot is not None and not self.capture_target
                            and not self.boss_station and not self.countering and not self.breaking
                            and not hero.switching and not target.switching and hero.skill <= 0
                            and not hero.q_active
                            and requested == (f.current, target.entity, target.slot)
                            and time.monotonic() >= self.defense_until)
                    idle_samples = idle_samples + 1 if idle else 0
                    if idle_samples >= 3 and now - request_time >= 0.40:
                        retry_at = now
                if (
                    not hero.switching
                    and not target.switching
                    and now >= retry_at
                    and f.seq > sent_seq
                ):
                    attempt += 1
                    if request_time is None:
                        request_time = now
                    sent_seq, retry_at = f.seq, now + SWITCH_RETRY
                    requested = f.current, target.entity, target.slot
                    self.log(f"切换到 {target.slot} 号位 · {name} · 第 {attempt} 次")
                    if entry_only and delay:
                        ready = f.entry_ready.get(target.entity)
                        pause = delay if ready else 0
                        status = "可用" if ready else ("冷却中" if ready is False else "状态未知")
                        self.log(f"{name} 入场技{status} · 切人后等待 {pause:g} 秒")
                    self.switch_sent = True
                    self.hold_key(ord(str(target.slot)), 0.075)
                    f = self.poll(False)
                    continue
            time.sleep(interval)
            f = self.poll(False)

    def action(self, s):
        if self.role != s.role:
            self.switch(s.role, s.switch_delay, s.entry_only)
        if s.action in ("q", "e", "r"):
            misses = self.missed_parries
            self.last_skill_release = None
            if not self.cast(s.action):
                return
            # A missed parry can interrupt the cast confirmation or a long
            # recovery delay. Don't return to the old timer after defending.
            if self.missed_parries == misses:
                # Confirmation is already part of the configured recovery
                # after key-up. A real retry starts that interval again.
                elapsed = (0 if self.last_skill_release is None
                           else time.monotonic() - self.last_skill_release)
                self.wait(max(0, s.delay-elapsed), until=lambda _: self.missed_parries != misses)
            return
        while True:
            self.attacking = True
            try:
                interrupted = self.attack_series(s)
                self.progress.counter_interruptions = 0
                break
            except RestartAttack as reason:
                # A repeating barrage must not keep the whole team on the
                # opening charged attack. Role and data recovery are separate.
                if not str(reason):
                    if self.in_loop_action:
                        # A completed counter replaced the interrupted attack.
                        # Check before starting an entire new combo.
                        self.attacking = False
                        self.in_loop_action = False
                        try:
                            self.loop_boundary()
                        finally:
                            self.in_loop_action = True
                    self.progress.counter_interruptions += 1
                    if self.progress.counter_interruptions >= 2:
                        self.progress.counter_interruptions = 0
                        self.log("同一攻击连续两次被反击打断，继续下一步")
                        return
                self.log(
                    f"{str(reason) or '反击结束'}，重新执行{rot.ACTIONS[s.action]} × {s.count}"
                )
            finally:
                self.attacking = False
        if not interrupted:
            misses = self.missed_parries
            self.wait(s.delay, until=lambda _: self.missed_parries != misses)

    def attack_series(self, s):
        for i in range(s.count):
            self.prepare_strike(self.poll())
            start = time.monotonic()
            previous_breaks = self.break_count
            self.tap("left", s.hold if s.action == "heavy" else 0.075, defense=True)
            if self.break_count != previous_breaks:
                if i + 1 == s.count:
                    return True
                continue
            if i + 1 < s.count:
                self.wait(
                    0.12 if s.action == "heavy" else max(0, start + s.interval - time.monotonic())
                )
        return False

    def loop_boundary(self):
        self.poll()
        if self.synergy_sample:
            self.wait(0.15, until=lambda _: self.synergy_sample is None)

    def finish_loop_skill(self, frame):
        """A released key can precede the actual end of a skill, especially Q."""
        first = rot.active(frame)
        if not first.q_active and self.missed_stance == (frame.current, first.skill):
            self.log("格挡未触发反击，跳过格挡姿态等待，复核切人")
            return frame
        if first.skill <= 0 and not first.q_active:
            return frame
        last_frame = first.skill_frame
        started = advanced = time.monotonic()
        while True:
            frame = self.wait(0.04)
            hero = rot.active(frame)
            if hero.entity != first.entity or not (
                (first.q_active and hero.q_active)
                or (first.skill > 0 and hero.skill == first.skill)
            ):
                return frame
            now = time.monotonic()
            if hero.skill_frame != last_frame:
                last_frame, advanced = hero.skill_frame, now
            if now - started >= 6 or (not hero.q_active and now - advanced >= 0.6):
                self.log("技能结束帧未确认，按方案设置的动作时间复核切人")
                return frame

    def reset_rotation(self):
        progress = self.progress
        progress.step = progress.loop_step = 0
        progress.loop_start = None
        progress.counter_interruptions = 0

    def finish_opening_pass(self):
        if self.opening_pass and self.boss_station:
            # Allow the last hit to register, including ranged/projectile attacks.
            self.wait(0.8, until=lambda v: v.in_battle is True)
            if self.opening_pass:
                raise NoTarget("BOSS 暂未进入战斗，留在场内重新核对")

    def cycle(self):
        progress = self.progress
        steps = self.plan.steps
        while progress.step < len(self.plan.steps):
            s = self.plan.steps[progress.step]
            if not progress.step or steps[progress.step - 1].role != s.role or self.role != s.role:
                stop = rot.segment_end(steps, progress.step)
                block = steps[progress.step : stop]
                if stop == len(steps) and self.plan.loop[0].role == s.role:
                    block = (*block, *self.plan.loop)
                if rot.cooling_segment(self.poll(), block):
                    self.log(f"{rot.name(s.role)} 星协技及本段技能均在冷却，跳过本段")
                    progress.step = stop
                    progress.counter_interruptions = 0
                    continue
            self.switch(s.role, s.switch_delay, s.entry_only)
            self.log(
                f"{progress.step + 1}/{len(self.plan.steps)}  {rot.name(s.role)}  ·  {rot.ACTIONS[s.action]}"
            )
            self.action(s)
            progress.step += 1
        role = self.plan.loop[0].role
        if not steps and self.role != role and rot.cooling_segment(self.poll(), self.plan.loop):
            self.wait(0.1)
            return
        # A cooldown-only pass is not a handoff. Stay in the loop and let
        # its timer or confirmed synergy condition decide when to leave.
        self.switch(role, self.plan.loop[0].switch_delay, self.plan.loop[0].entry_only)
        end = self.plan.end
        label = f"{end.value:g} 秒" if end.kind == "timer" else f"{rot.name(end.value)}星协技就绪"
        self.log(f"{rot.name(role)}  ·  循环至{label}")
        if progress.loop_start is None:
            progress.loop_start = time.monotonic()
        self.loop_start = progress.loop_start
        self.looping = True
        self.synergy_sample = None
        try:
            while True:
                start = time.monotonic()
                while progress.loop_step < len(self.plan.loop):
                    # Evaluate handoff only between entire rows, including their
                    # repeats, recovery and any defensive action they trigger.
                    self.loop_boundary()
                    self.in_loop_action = True
                    try:
                        self.action(self.plan.loop[progress.loop_step])
                    finally:
                        self.in_loop_action = False
                    progress.loop_step += 1
                    self.poll()
                progress.loop_step = 0
                self.finish_opening_pass()
                # Cooldown-only passes may send no inputs.
                if time.monotonic() - start < 0.1:
                    self.wait(0.1)
        except LoopDone:
            self.looping = False
            sample = self.synergy_sample
            f = self.wait(0.12) if end.kind == "cooldown" else self.poll()
            f = self.finish_loop_skill(f)
            if end.kind == "cooldown":
                pair, seq = sample
                # Keep the cursor in the loop until the handoff is safe. A lost
                # lock or a gauge reset in this gap must not start the opener.
                if self.synergy_pair(f) != pair:
                    self.log("星协技或角色状态已变化，继续末尾循环")
                    return
                self.log(f"已连续确认 {pair[2]} 号{label} · 实体 {pair[1]} · 帧 {seq}")
            self.reset_rotation()
            self.log("循环条件达成，返回第一步")
        finally:
            self.looping = False

    def run(self):
        self.driver.deadline = time.monotonic() + 180
        # Boss capture lends us its existing defensive sampler until we hand back to G.
        owns_watch = self.watch is None and self.plan.defend
        try:
            if owns_watch:
                from skill_guard import Watch

                self.watch = Watch(self.log)
            # The special stage needs skill observations even when the normal
            # rotation has automatic defense off. Reuse a live subscription.
            if (self.boss_station and self.world == amalthea.WORLD and self.sweep_station
                    and any(p.pet == amalthea.PET for p in self.sweep_station.sites)):
                from skill_guard import Watch

                self.shield_watch = self.watch or vars(self.driver).get("travel_watch") or Watch(self.log)
            wrong_locks = 0
            while wrong_locks < 4:
                try:
                    self.engage()
                    self.confirm_opening()
                    while True:
                        self.cycle()
                        if self.plan.end.kind == "timer":
                            self.wait(0.12)
                except (WrongLock, NewCombatant) as exc:
                    self.inputs.clear()
                    if isinstance(exc, WrongLock) and self.unlocked and self.free_aim():
                        # Repeating a bad camera lock on the same target can
                        # otherwise interrupt every subsequent attack.
                        self.avoid_relock = self.enemy
                    self.enemy = 0
                    self.unlocked = self.opening_pass = False
                    self.need_approach = isinstance(exc, WrongLock)
                    wrong_locks += int(self.need_approach)
                    self.role = self.role_entity = None
                    self.next_relock_at = self.middle_release_at = None
                    self.aim.reset()
            raise NoTarget("多次锁到其他目标，复核点位")
        except NoTarget as exc:
            self.lock_failed = not self.enemy and self.pursuit_target is not None
            self.log(f"{exc or '未锁定目标'}，结束战斗")
        finally:
            # CapturePending hands control to the catcher, including throw
            # animations and result pages. Only count active combat time.
            self.progress.pause_clock()
            self.inputs.clear()
            if (self.shield_watch and self.shield_watch is not self.watch
                    and self.shield_watch is not vars(self.driver).get("travel_watch")):
                self.shield_watch.close()
            self.shield_watch = None
            if owns_watch and self.watch:
                self.watch.close()
                self.watch = None
