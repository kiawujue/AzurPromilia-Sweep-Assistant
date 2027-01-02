"""Foreground-only capture at a sweep stop. Lua only observes game state."""

import math
from recovery import clock as time
import water
from dataclasses import dataclass, replace

import win32api
import win32con as vk

import catch_rules as rules
import boss_avoid
import background
import model
import rotation
from following import XYZ
from sweep_progress import SweepProgress
from travel import WALK_STALL, FlightView, RetrySegment, WalkWatch, flight_feet, heading, jump_past_obstacle, toward
from bridge import Endpoint
from combat import DEFENSE_HOLD, ArenaReturn, Battle, Inputs, RageLocks, RotationProgress, defense_input
from region_bosses import boss_interlude, boss_site, boss_spawn, wait_boss_hud
from skill_guard import Watch

SKILL_UNCATCHABLE = 5
SYNC_TIMEOUT = 2.0  # Allow a normal 12-poll group refresh after landing.
SCAN_RANGE = 45  # Matches the live actor filter in catch_reader.lua.
CATCH_RANGE = 12.0
CAPTURE_TIMEOUT = 60
MATCH_RANGE = 7.0
RETURN_RANGE = 12.0  # Horizontal station radius, independent of target range.
RETURN_STOP = 6.0
RETURN_JUMPS = 2
MISSES_BEFORE_MOVE = 5
MISS_RETRY_SECONDS = 0.4  # Per actor, measured from release of the throw button.
BACKOFF_RANGE = 5.0
CLOSE_RANGE = 4.0
AIM_INTERVAL = 0.055
CENTER_RADIUS = 0.008  # Fraction of screen height, about 9 px at 1080p.
ASSIST_CONFIRM_MS = 120
THROW_STILL_MS = 120
THROW_DRIFT = 0.03
THROW_SPEED = 0.25
DESCENT_START = 1.5
DESCENT_STOP = 0.8


class MissingCaptureSample(RuntimeError):
    def __init__(self, site, message):
        super().__init__(message)
        self.site = site


class CapturePending(Exception):
    """A new protected monster appeared during a normal battle."""


class CaptureTimeout(RuntimeError):
    """Skip without reporting a catch or falling through to normal attacks."""


class RainbowEmpty(RuntimeError):
    """Unwind all combat, travel and capture inputs before opening the pause menu."""

    def __init__(self, key):
        super().__init__(f"发现{rules.target_name(key)}，幻彩卡已用完")


@dataclass(frozen=True)
class Target:
    entity: int
    pet: int
    rarity: int
    obj: int
    group: int
    slot: int
    busy: int
    x: float
    y: float
    z: float
    side: float
    up: float
    depth: float
    total_hp: int = -1
    max_hp: int = -1
    catch_limit: int = -1
    bar_index: int = -1
    bar_count: int = -1
    bar_hp: int = -1
    bar_max: int = -1
    rage: int = -1
    screen_offset: float | None = None

    @property
    def key(self):
        return rules.family(self.pet), self.rarity

    @property
    def hp_ratio(self):
        if not 0 < self.total_hp <= self.max_hp:
            raise RuntimeError("无法确认 BOSS 总血量，停止攻击与投卡")
        return self.total_hp / self.max_hp

    @property
    def capture_line(self):
        if not 0 < self.catch_limit <= 10000:
            raise RuntimeError(f"无法读取 BOSS #{self.entity} 的捕捉线，停止压血与投卡")
        return self.catch_limit / 10000

    @property
    def effective_bar_count(self):
        # Some single-pool bosses report hpIndex=hpCount=0. Require both
        # live values to match the total pool on every scan, including holds.
        if (self.bar_count == 0 and self.bar_index == 0
                and 0 < self.total_hp <= self.max_hp
                and self.bar_hp == self.total_hp and self.bar_max == self.max_hp):
            return 1
        return self.bar_count

    @property
    def bar_known(self):
        return (0 <= self.bar_index < self.effective_bar_count and 0 < self.bar_hp <= self.bar_max
                and 0 < self.total_hp <= self.max_hp and self.rage in (0, 1))

    @property
    def final_bar(self):
        return self.bar_known and self.bar_index + 1 == self.effective_bar_count

    def protected(self, percent):
        return self.final_bar and self.bar_hp * 100 < self.bar_max * percent

    def needs_damage(self, world):
        # The protection setting uses the current bar. Keep the game's catchHp
        # threshold separate, and never capture before the final bar.
        return bool(self.boss(world) and (not self.final_bar or self.hp_ratio > self.capture_line))

    def boss(self, world):
        return boss_spawn(world, self.obj, self.group, self.pet)

    def distance(self, f):
        return math.dist((self.x, self.y, self.z), (f.x, f.y, f.z))

    def angles(self):
        yaw = math.degrees(math.atan2(self.side, self.depth))
        pitch = -math.degrees(math.atan2(self.up, math.hypot(self.side, self.depth)))
        return yaw, pitch

    def move(self, horizontal=13, vertical=12):
        yaw, pitch = self.angles()
        dx = round(max(-850, min(850, yaw * horizontal)))
        dy = round(max(-300, min(300, pitch * vertical))) if abs(yaw) < 35 else 0
        return dx, dy

    def centered(self):
        if self.depth <= 0:
            return False
        if self.screen_offset is not None:
            return 0 <= self.screen_offset <= CENTER_RADIUS
        return math.hypot(self.side, self.up) <= self.depth * math.tan(math.radians(0.4))


class CaptureAim:
    """Estimate each axis' response from successive turns on the same actor."""

    def __init__(self):
        self.gains = [13.0, 12.0]
        self.previous = None

    def correction(self, target, ms):
        angles = target.angles()
        if self.previous:
            entity, stamp, before, move = self.previous
            if entity == target.entity and 0 < ms - stamp <= 200:
                for axis, step in enumerate(move):
                    if abs(step) < 5:
                        continue
                    response = math.remainder(before[axis] - angles[axis], 360) / step
                    if 0.025 <= response <= 0.5:
                        gain = min(30, max(2, 0.92 / response))
                        self.gains[axis] = 0.35 * self.gains[axis] + 0.65 * gain
        move = target.move(*self.gains)
        self.previous = (target.entity, ms, angles, move)
        return move


@dataclass
class AimDescent:
    """One live target, with separate thresholds to avoid tapping Ctrl on slopes."""
    started: float | None = None
    moved: float = 0
    height: float = 0
    settle_until: float = 0
    blocked: XYZ | None = None


@dataclass
class ThrowStability:
    """Track the character root, independent of camera and mount idle animations."""
    actor: tuple | None = None
    origin: XYZ | None = None
    since: int = 0
    last: int | None = None

    def observe(self, f, scan_ms, moving):
        # The reticle can refresh several times for one position sample.
        ms = f.motion_ms if f.motion_ms is not None else scan_ms
        actor = (f.world, f.current, f.mount, f.mount_entity)
        if (moving or (f.mounted and (f.mount_speed or 0) > THROW_SPEED)
                or (not f.mounted and f.grounded is False)):
            self.origin = None
            self.last = ms
            return False
        if ms == self.last:
            return False
        if (self.origin is None or actor != self.actor or not 0 < ms - self.last <= 200
                or self.origin.distance(f) > THROW_DRIFT):
            self.actor = actor
            self.origin = XYZ(f.x, f.y, f.z)
            self.since = ms
        self.last = ms
        return ms - self.since >= THROW_STILL_MS


@dataclass
class Throw:
    target: Target
    card: int
    at: float
    busy_at: float | None = None
    spent: bool = False
    free_ms: int | None = None


@dataclass
class Scan:
    ms: int
    world: int
    hero: int
    active: int
    card: int
    aimed: int
    ready: int
    held: int
    available: tuple
    chance: float
    stock: dict
    targets: dict
    reject: int = 0
    result: tuple[int, int] | None = None
    cooldown: float | None = None
    engaged: frozenset[int] = frozenset()

    def on_target(self, target):
        return bool(self.active and self.aimed == target.entity and not target.busy
                    and self.reject == 0 and self.chance > 0)

    def assisted(self, target):
        # Lua reports HasAimedTarget and AimedMonster independently of the
        # projected collider center, which can move while the reticle sticks.
        return (self.on_target(target) and target.depth > 0
                and (target.screen_offset is None or target.screen_offset >= 0))

    def wait_reason(self, target, card):
        if not self.active or self.aimed != target.entity:
            return ""
        if target.busy:
            return "捕捉动作进行中"
        if self.held:
            return "投卡按键未释放"
        if self.card != card:
            return "等待切换星结卡"
        if self.reject:
            return f"游戏禁捕 · 原因 {self.reject}"
        if not self.ready:
            return "投卡冷却中"
        if card not in self.available:
            return "星结卡暂不可选"
        if self.chance <= 0:
            return "尚未读到有效捕捉率"
        if not self.assisted(target):
            return "等待确认目标在镜头前方"
        return ""

    def aligned(self, target, card, *, require_ready=True):
        return bool(
            self.result is None
            and self.assisted(target)
            and (self.ready or not require_ready)
            and not self.held
            and self.card == card
            and card in self.available
            and self.stock.get(card, 0) > 0
            and (not target.boss(self.world) or target.rage == 0)
            and not target.needs_damage(self.world)
        )


def decode(line):
    head, *rows = line.strip().split("|")
    *values, reject, available, rates, stock = head.split(",")
    if len(values) != 8:
        raise ValueError("缺少捕捉状态或禁捕原因")
    cards = dict(tuple(map(int, v.split("="))) for v in stock.split(":"))
    if cards.keys() != rules.NAMES.keys() or min(cards.values()) < 0:
        raise ValueError("背包数据不完整")
    mobs = {}
    engaged = set()
    result = None
    cooldown = None
    for row in rows:
        fields = row.split(",")
        if fields[0] == "ENGAGED" and len(fields) == 2:
            engaged.add(int(fields[1]))
            continue
        if fields[0] == "COOLDOWN" and len(fields) == 2:
            cooldown = float(fields[1])
            continue
        if fields[0] == "RESULT" and len(fields) == 3 and result is None:
            result = int(fields[1]), int(fields[2])
            continue
        if len(fields) not in (16, 21, 22):
            raise ValueError("捕捉目标数据不完整")
        mob = Target(*map(int, fields[:7]), *map(float, fields[7:13]), *map(int, fields[13:21]),
                     screen_offset=float(fields[21]) if len(fields) == 22 else None)
        mobs[mob.entity] = mob
    return Scan(
        *map(int, values),
        tuple(int(i) for i in available.split(":") if i),
        float(rates.split(":")[0] or 0),
        cards,
        mobs,
        int(reject),
        result,
        cooldown,
        frozenset(engaged.intersection(mobs)),
    )


class CatchFeed(Endpoint):
    def __init__(self, root=model.ROOT):
        super().__init__(root)
        self.stamp = None
        self.previous = None

    def start(self):
        self.subscribe("catch")

    def read(self, f):
        stamp = self.file.stat()
        if not -0.01 <= time.time() - stamp.st_mtime < 0.18:
            raise ValueError("捕捉采样已过期")
        if self.stamp != stamp.st_mtime_ns:
            text = self.file.read_text("utf-8-sig")
            if not text.endswith("\n"):
                raise ValueError("等待读取完整捕捉数据")
            self.previous = decode(text)
            self.stamp = stamp.st_mtime_ns
        s = self.previous
        if (
            s.world != f.world
            or s.hero != f.current
            or f.motion_ms is None
            or abs(s.ms - f.motion_ms) > 270
        ):
            raise ValueError("捕捉角色或地图数据未同步")
        return s



def matches(spot, m):
    if m.boss(spot.world):
        # Proximity alone must never authorize an attack on a nearby boss.
        return any(
            (p.object_id, p.group_id, p.slot, p.pet) == (m.obj, m.group, m.slot, m.pet)
            for p in spot.sites
        )
    return belongs_here(spot, m, m.obj, m.group, m.slot)


def belongs_here(spot, mob, obj, group, slot):
    # Never let proximity override a known spawn identity across a wall.
    if any(p.object_id for p in spot.sites):
        return any(
            obj > 0 and (obj, group) == (p.object_id, p.group_id)
            and (p.roaming or slot == p.slot)
            for p in spot.sites
        )
    return any(p.dist(mob) <= MATCH_RANGE and (p.y is None or abs(p.y - mob.y) <= 8)
               for p in spot.sites)


def cleared_slot(f, obj, group, slot):
    row = f.groups.get(obj)
    return bool(row and row[0] == group and 0 <= slot < len(row[1]) and row[1][slot] == "0")


def field_specials(f, completed, reserved=(), *, options=rules.SPECIAL_TARGETS):
    """Live non-boss actors along a leg. Never chase a map-only marker."""
    if not f.scanned or f.mode != "play" or f.scene not in (0, f.world):
        return
    for entity, mob in f.monsters.items():
        if entity not in f.foes or math.dist((mob.x, mob.y, mob.z), (f.x, f.y, f.z)) > SCAN_RANGE:
            continue
        obj, group, slot = f.foes[entity]
        if obj in reserved:
            continue
        if not (obj > 0 and group > 0 and slot >= 0):
            continue
        rarity = f.local_rarities.get(entity)
        if rarity is None:
            # Readers connected before LOCALRARITY can supply a live group
            # observation. A cached world-map entry alone cannot authorize a stop.
            row = f.groups.get(obj)
            code = f.rarities.get(obj, "")[slot : slot + 1]
            if not (
                row
                and row[0] == group
                and row[2] == "L"
                and row[1][slot : slot + 1] == "1"
                and code.isdigit()
            ):
                continue
            rarity = int(code)
        if not isinstance(options.get((rules.family(mob.pet), rarity)), rules.FieldRule):
            continue
        if boss_spawn(f.world, obj, group, mob.pet):
            continue
        if (entity, obj, group, slot) in completed and cleared_slot(f, obj, group, slot):
            continue
        yield mob, (mob.pet, rarity, obj, group, slot)


def nearby_special(spot, m, f, completed):
    if m.boss(f.world) and (spot is None or not matches(spot, m)):
        # Never start a separate boss fight along a flight path.
        return False
    return m.distance(f) <= SCAN_RANGE and not (
        (m.entity, m.obj, m.group, m.slot) in completed and cleared_slot(f, m.obj, m.group, m.slot)
    )


def actor_rules(options, f, owner, pet, spot, task_targets=None):
    """Only a scheduled slot and form may override the independent global rules."""
    if not getattr(options, "local_keys", ()):
        return options
    if owner[0] > 0 and owner[1] > 0 and owner[2] >= 0:
        if task_targets is not None:
            if task_targets.includes(f, owner, pet):
                return options
        elif spot is not None and spot.world == f.world and any(
            p.pet == pet and (p.object_id, p.group_id) == owner[:2]
            and (p.roaming or p.slot == owner[2]) for p in spot.sites
        ):
            return options
    return rules.global_rows(options)


def choose(spot, options, s, f, tracked, completed=(), *, pending=(), preferred=0,
           deferred=(), reserved=(), combatants=(), retries=(), adjusting=(), task_targets=None):
    current = s.targets.get(preferred)
    if current and f.in_battle and not current.boss(f.world) and current.distance(f) > CATCH_RANGE:
        preferred = 0
    picks = []
    for m in s.targets.values():
        # Seeing a distant spawn in the reader does not make it a combatant.
        in_range = m.distance(f) <= CATCH_RANGE or s.on_target(m)
        engaged = m.entity in combatants and not m.boss(f.world)
        if m.entity in pending or (m.obj in reserved and not engaged):
            continue
        # A completed catch may briefly reappear as a despawning actor. Only
        # suppress that exact entity while its matching group slot stays empty.
        if (m.entity, m.obj, m.group, m.slot) in completed and cleared_slot(
            f, m.obj, m.group, m.slot
        ):
            continue
        family, rarity = m.key
        if m.boss(f.world):
            if not getattr(options, "catch_boss", True):
                continue
        elif m.key in getattr(options, "boss_only", ()):
            continue
        rows = actor_rules(options, f, (m.obj, m.group, m.slot), m.pet, spot, task_targets)
        rule = rows.get(m.key)
        if isinstance(rule, rules.FieldRule):
            if not nearby_special(spot, m, f, completed):
                continue
        elif not engaged and (spot is None or not matches(spot, m)):
            continue
        if rarity not in range(len(model.RARITIES)):
            if any(p == family for p, _ in rows):
                raise RuntimeError("无法确认捕捉目标稀有度，停止以保护目标")
            continue
        if not rule:
            continue
        if pending and not in_range and not engaged and not isinstance(rule, rules.FieldRule):
            continue
        if isinstance(options, rules.StationRules) and not rule.requires_rainbow(rarity):
            card = options.card_for_actor(m.pet, s.stock)
        else:
            card = rule.card_for(rarity, s.stock)
        if not pending and rule.requires_rainbow(rarity) and s.stock.get(rules.RAINBOW) == 0:
            raise RainbowEmpty(m.key)
        # Rotate among available actors, but don't leave a nearby ordinary
        # retry just because a distant pack member hasn't had a card yet.
        retry = retries[m.entity] if m.entity in retries else None
        rank = (
            bool(m.busy),
            not card,
            m.needs_damage(f.world),
            m.entity in deferred,
            rarity == 0 and not in_range,
            retry is not None,
            not rule.requires_rainbow(rarity),
            rarity == 0,
            not in_range,
            retry.at if retry else 0,
            m.entity not in adjusting,
            not s.on_target(m),
            m.entity != preferred,
            m.distance(f),
            m.entity,
        )
        picks.append((rank, m, card))
    return min(picks)[1:] if picks else (None, None)


class Catcher:
    def __init__(self, driver, options, log, *, transit=False, completed=None, monitor=False,
                 reserved=(), station=None, task_targets=None):
        self.driver = driver
        self.options = options
        self.log = log
        self.feed = CatchFeed()
        self.inputs = Inputs(driver)
        self.walk_keys = set()
        self.forward_since = None
        self.route_view = FlightView()
        self.tracked = {}
        self.pending_throws = {}
        self.retry_shots = {}
        self.reaim = set()
        self.misses = {}
        self.adjustments = {}
        self.receipts = []
        self.station = None if transit else driver.spot
        # Navigation may split a station into several approaches. Combat can
        # still lock any member of the original station after they converge.
        self.encounter = station or self.station
        self.arena = ArenaReturn(self.station)
        self.boss_station = boss_site(self.station)
        self.boss_wait = 0.0
        self.boss_step_after = 0.0
        self.reserved = set(reserved)
        if self.encounter:
            self.reserved.difference_update(p.object_id for p in self.encounter.sites)
        self.walk_watch = WalkWatch()
        self.anchor = self.station
        self.dodge_anchor = None
        self.returning = False
        self.completed = set() if completed is None else completed
        progress = getattr(driver, "sweep_progress", None)
        self.sweep_progress = progress if isinstance(progress, SweepProgress) else None
        self.task_targets = task_targets
        if self.task_targets is None and self.sweep_progress is not None:
            self.task_targets = self.sweep_progress.targets
        self.transit = transit
        self.monitor = monitor
        self.sweep_capture = monitor and not transit
        self.can_ride = False
        self.riding = False
        self.combatants = {}
        self.global_capture = any(isinstance(r, rules.FieldRule) for r in options.values())
        self.monitor_ordinary = self.sweep_capture and any(not isinstance(r, rules.FieldRule) for r in options.values())
        self.specials = {}
        self.opened = False
        self.watch = None
        self.next_guard = 0.0
        self.next_mode = 0.0
        self.damage_progress = {}
        self.boss_rotations = {}
        self.boss_protection = getattr(options, "boss_protection", rules.DEFAULT_BOSS_PROTECTION)
        self.rage_locks = RageLocks()
        self.families = {family for family, _ in options}
        self.sites = {
            (p.object_id, p.group_id, p.slot): p
            for p in (() if transit else driver.spot.sites)
            if p.object_id and rules.family(p.pet) in self.families
        }
        self.siblings = {
            (p.object_id, p.group_id, p.slot): p
            for p in (self.encounter.sites if station is not None else ())
            if p.object_id and rules.family(p.pet) in self.families
            and (p.object_id, p.group_id, p.slot) not in self.sites
        }
        self.protected = {}
        self.unsynced_since = None
        self.missing_site = None

    def __enter__(self):
        if not self.monitor:
            self.start_feed()
        return self

    def start_feed(self):
        self.feed.start()
        try:
            f, s = self.sample(5)
            if s.active:
                raise RuntimeError("请先退出手动捕捉模式")
            self.conflict(f, s)
        except (OSError, ValueError, RuntimeError, TypeError, water.EnteredWater):
            self.feed.close()
            raise
        self.monitor = False

    def __exit__(self, *_):
        self.inputs.clear()
        try:
            if self.watch:
                self.watch.close()
            if self.opened:
                self.close_mode()
        finally:
            if not self.monitor:
                self.feed.close()

    def sample(self, timeout=0.75):
        start = time.monotonic()
        end = start + timeout
        paused = False
        while True:
            self.driver.guard()
            try:
                f = model.read_snapshot(max_age=0.32)[1]
                if getattr(f, "network_wait", False):
                    self.driver.check_network(f)
                    continue
                if f.top_page == "pageMainMenu" and getattr(self.driver, "auto_resume", False):
                    before = time.monotonic()
                    self.driver.resume_menu(f)
                    elapsed = time.monotonic() - before
                    for shot in self.pending_throws.values():
                        shot.at += elapsed
                    start += elapsed
                    end += elapsed
                    continue
                if self.boss_station and f.world == self.driver.spot.world and boss_interlude(f):
                    self.stop_walk()
                    before = time.monotonic()
                    f = wait_boss_hud(self.driver, f, self.log)
                    elapsed = time.monotonic() - before
                    self.boss_wait += elapsed
                    for shot in self.pending_throws.values():
                        shot.at += elapsed
                    self.unsynced_since = None
                    self.damage_progress.clear()
                    self.walk_watch = WalkWatch()
                    start = time.monotonic()
                    end = start + timeout
                if f.mode != "play" or f.world != self.driver.spot.world:
                    raise RuntimeError("已离开捕捉区域")
                water.observe(self.driver, f)
                sample = self.feed.read(f)
                if paused:
                    self.log("捕捉数据已恢复，重新核对目标和卡片")
                return f, sample
            except (OSError, ValueError, TypeError, IndexError) as exc:
                self.stop_walk()
                if not paused and time.monotonic() - start >= 0.32:
                    self.inputs.clear()
                    self.driver.release_inputs()
                    self.log("捕捉状态更新延迟，已松键，等待数据恢复")
                    paused = True
                    end = max(end, start + model.RECOVERY_SECONDS)
                if time.monotonic() >= end:
                    raise RuntimeError(f"无法确认捕捉状态，已停止输入 · {exc}") from exc
                time.sleep(0.015)

    def select(self, f, s, preferred=0, deferred=()):
        if not self.sweep_capture or isinstance(self.options, rules.StationRules):
            self.combatants.clear()
        elif f.in_battle or s.engaged:
            # ENGAGED comes from the same Lua scan as the actor. The slower
            # navigation frame can still show the previous out-of-battle pose.
            # A lock or attack may disappear between casts. Remember individuals
            # through those gaps, never a whole species, spawn group or slot.
            for m in s.targets.values():
                identity = (m.pet, m.obj, m.group, m.slot)
                if m.entity in s.engaged or (f.in_battle and (m.entity in f.attackers or m.entity == f.locked)):
                    self.combatants[m.entity] = identity
                elif self.combatants.get(m.entity) != identity:
                    self.combatants.pop(m.entity, None)
        elif f.in_battle is False:
            self.combatants.clear()
        scope = self.station
        if self.siblings:
            # Leave distant, idle members to their own approach. Include
            # nearby and engaged siblings before allowing the combat plan.
            nearby = {
                (m.obj, m.group, m.slot) for m in s.targets.values()
                if m.distance(f) <= CATCH_RANGE or m.entity in f.attackers
                or m.entity == f.locked or m.entity in self.tracked
            }
            extra = tuple(p for slot, p in self.siblings.items() if slot in nearby)
            if extra:
                scope = replace(self.station, members=(*self.station.sites, *extra))
        return choose(
            scope, self.options, s, f, self.tracked, self.completed,
            pending=self.pending_throws, preferred=preferred, deferred=deferred, reserved=self.reserved,
            combatants=self.combatants, retries=self.retry_shots, adjusting=self.adjustments,
            task_targets=self.task_targets,
        )

    def remember_specials(self, f, s):
        if not self.global_capture:
            return
        spot = self.station
        for m in s.targets.values():
            if m.obj in self.reserved:
                continue
            if m.boss(f.world) and not getattr(self.options, "catch_boss", True):
                continue
            if isinstance(self.options.get(m.key), rules.FieldRule) and nearby_special(
                spot, m, f, self.completed
            ):
                self.specials.setdefault(m.entity, (m.pet, m.rarity, m.obj, m.group, m.slot))
        for mob, identity in field_specials(f, self.completed, self.reserved, options=self.options):
            if mob.entity not in s.targets or mob.entity in f.local_rarities:
                self.specials.setdefault(mob.entity, identity)

    def conflict(self, f, s):
        """Cross-check each live catalogue slot, including client-cached groups."""
        # A nearby special can belong to another species or spawn group. Keep
        # it protected across a lost lock, a temporary scan gap and other throws.
        self.missing_site = None
        self.remember_specials(f, s)
        for entity, identity in self.specials.items():
            if entity in self.pending_throws:
                continue
            m = s.targets.get(entity)
            if (
                not m
                or m.distance(f) > SCAN_RANGE
                or (m.pet, m.rarity, m.obj, m.group, m.slot) != identity
            ):
                return f"特殊奇波 #{entity} 未确认捕获且现场数据已变化"
        if not self.sites and not self.siblings:
            return ""
        seen = {(m.obj, m.group, m.slot): m for m in s.targets.values()}
        sites = self.sites
        if self.siblings:
            # A distant sibling without a live observation is not evidence
            # of a missing capture sample at the current approach.
            visible = set(seen) | {
                slot for entity, slot in f.foes.items()
                if entity == f.locked or entity in f.attackers
                or (entity in f.monsters and self.station.dist(f.monsters[entity]) <= CATCH_RANGE)
            }
            sites = sites.copy()
            sites.update((slot, p) for slot, p in self.siblings.items() if slot in visible)
        problem = ""
        for slot, p in sites.items():
            rows = actor_rules(self.options, f, slot, p.pet, self.encounter, self.task_targets)
            if rows is not self.options and not any(k == rules.family(p.pet) for k, _ in rows):
                self.protected.pop(slot, None)
                continue
            if any((t.target.obj, t.target.group, t.target.slot) == slot
                   for t in self.pending_throws.values()):
                continue
            state = model.status_for(p, f)
            alive = state[1][p.slot] if state else "?"
            if alive == "0":
                self.protected.pop(slot, None)
                continue
            m = seen.get(slot)
            if not m and (
                (self.sweep_progress and self.sweep_progress.handled(p, f))
                or (state and state[2] == "C" and slot not in f.foes.values()
                    and any(entry[1:] == slot for entry in self.completed))
            ):
                self.protected.pop(slot, None)
                continue
            codes = f.rarities.get(p.object_id, "")
            known = alive == "1" and p.slot < len(codes) and codes[p.slot] in "012345"
            if (known and state[2] == "C" and isinstance(self.options, rules.StationRules)
                    and m and m.rarity in range(1, 6) and f.foes.get(m.entity) == slot
                    and f.local_rarities.get(m.entity) == m.rarity):
                # The on-site actor and capture sample agree before the remote row updates.
                known = False
            key = (rules.family(p.pet), int(codes[p.slot])) if known else None
            if key in rows:
                # Missing rows and '?' cannot erase a known protected member.
                # Remember all siblings, even when the first one is missing.
                self.protected.setdefault(slot, key)
            elif alive == "1" and m and m.key in rows:
                # The actor may report a rare spawn before its cached row
                # catches up. A subsequent scan gap cannot revoke protection.
                self.protected.setdefault(slot, m.key)
            expected = self.protected.get(slot)
            if not expected and not (alive == "1" and not known):
                continue
            label = f"{p.name} #{p.object_id} 第 {p.slot + 1} 只"
            if not m:
                self.missing_site = p
                problem = f"{label} 缺少捕捉采样"
            elif (
                m.rarity not in range(len(model.RARITIES))
                or rules.family(m.pet) != rules.family(p.pet)
                or (expected and m.key != expected)
                or (known and m.key != key)
            ):
                self.missing_site = None
                return f"{label} 捕捉采样与图鉴的种族或稀有度不一致"
        return problem

    def resampling(self, f, s):
        problem = self.conflict(f, s)
        if not problem:
            self.unsynced_since = None
            return False
        # The catch reader only sees entities within 45 m. Let the caller
        # dismount before starting the deadline, without allowing an attack.
        if f.mounted and not self.riding:
            return True
        now = time.monotonic()
        if self.unsynced_since is None:
            self.unsynced_since = now
            self.log(f"{problem}，暂停攻击并重新采样")
        elif now - self.unsynced_since >= (model.RECOVERY_SECONDS if self.boss_station else SYNC_TIMEOUT):
            if self.missing_site is not None:
                raise MissingCaptureSample(self.missing_site, problem)
            raise RuntimeError(f"{problem}，未确认同步，已停止以保护捕捉目标")
        return True

    def dismiss_result(self, f, s):
        """Try the blank-area hint, then one Esc only on a confirmed acquisition page."""
        self.inputs.clear()
        end = time.monotonic() + 4
        previous = None
        clicked = escaped = False
        retry_ms = s.ms + 1200
        while s.result is not None:
            if time.monotonic() >= end:
                raise RuntimeError("未确认捕捉结算页关闭，已暂停战斗")
            x, y = s.result
            safe = 0.45 * f.width < x < 0.55 * f.width and 0.9 * f.height < y < 0.98 * f.height
            fresh = previous is not None and 0 < s.ms - previous.ms <= 180
            # RESULT comes from the capture reader. Cross-check the independent
            # top page before sending Esc so a late result cannot open the menu.
            if (not escaped and fresh and s.ms >= retry_ms and f.top_page == "pageGetPet"):
                self.log("捕捉结算页仍未关闭，按 Esc 关闭")
                self.driver.key(vk.VK_ESCAPE)
                escaped = True
            elif (not clicked and not escaped and safe and fresh and previous.result == s.result
                  and f.top_page in ("", "pageGetPet")):
                self.driver.click(f, s.result)
                clicked = True
                retry_ms = s.ms + 1000
            previous = s
            self.driver.pause(0.065)
            f, s = self.sample()
        self.log("已确认捕捉结算页关闭，重新核对本站目标")
        self.driver.pause(0.25)

    def needs_feed(self, f):
        """Use the regular live scan until a protected target or catch UI needs detail."""
        if f.capture_active:
            raise RuntimeError("检测到手动捕捉界面，暂停扫荡")
        if f.top_page == "pageGetPet" or self.specials or self.protected:
            return True
        if self.global_capture:
            for mob, identity in field_specials(f, self.completed, self.reserved, options=self.options):
                self.specials.setdefault(mob.entity, identity)
            if self.specials:
                return True
        # Never discard a known target because an actor has not streamed in yet.
        for slot, p in self.sites.items():
            state = model.status_for(p, f)
            if state and state[1][p.slot] == "1":
                code = f.rarities.get(p.object_id, "")[p.slot : p.slot + 1]
                rows = actor_rules(self.options, f, slot, p.pet, self.encounter, self.task_targets)
                if code.isdigit() and (rules.family(p.pet), int(code)) in rows:
                    return True
        for entity, mob in f.monsters.items():
            family = rules.family(mob.pet)
            if (
                family not in self.families
                or math.dist((mob.x, mob.y, mob.z), (f.x, f.y, f.z)) > SCAN_RANGE
            ):
                continue
            obj, group, index = f.foes.get(entity, (0, 0, -1))
            engaged = (self.sweep_capture and f.in_battle and not isinstance(self.options, rules.StationRules)
                       and (entity in f.attackers or entity == f.locked))
            if obj in self.reserved and not engaged:
                continue
            if (entity, obj, group, index) in self.completed and cleared_slot(f, obj, group, index):
                continue
            if boss_spawn(f.world, obj, group, mob.pet):
                if (obj, group, index) not in self.sites:
                    continue
            elif not engaged and not self.global_capture and not (
                belongs_here(self.station, mob, obj, group, index)
                or (obj, group, index) in self.siblings
            ):
                continue
            rarity = f.local_rarities.get(entity)
            if rarity is None:
                row = f.groups.get(obj)
                code = f.rarities.get(obj, "")[index : index + 1]
                if row and row[0] == group and row[1][index : index + 1] == "1" and code.isdigit():
                    rarity = int(code)
            rows = actor_rules(self.options, f, (obj, group, index), mob.pet, self.encounter, self.task_targets)
            if (any(k == family for k, _ in rows) if rarity is None else (family, rarity) in rows):
                return True
        return False

    def all_targets(self, f, s):
        """Check the live sweep roster across all approaches, excluding bystanders."""
        if not self.sweep_capture or not f.mounted or boss_site(self.encounter):
            return False
        actors = {(m.obj, m.group, m.slot): m for m in s.targets.values()}
        found = False
        for p in self.encounter.sites:
            row = model.status_for(p, f)
            if not row or not 0 <= p.slot < len(row[1]) or row[1][p.slot] not in "01":
                return False
            if row[1][p.slot] == "0":
                continue
            actor = actors.get((p.object_id, p.group_id, p.slot))
            if actor:
                if actor.boss(f.world) or rules.family(actor.pet) != rules.family(p.pet):
                    return False
                key = actor.key
            else:
                code = f.rarities.get(p.object_id, "")[p.slot:p.slot+1]
                if not code.isdigit():
                    return False
                key = rules.family(p.pet), int(code)
            rows = actor_rules(self.options, f, (p.object_id, p.group_id, p.slot),
                               actor.pet if actor else p.pet, self.encounter, self.task_targets)
            if key not in rows:
                return False
            found = True
        return found

    def pending(self):
        self.can_ride = False
        if self.monitor:
            f = self.driver.wait(
                lambda v: v.mode == "play" and v.scanned, msg="等待现场奇波扫描超时"
            )
            # Start detailed sampling before the first attack. The ordinary
            # monster scan only runs on a subset of navigation frames.
            if not self.needs_feed(f) and not (self.monitor_ordinary and f.mount == 0):
                return False
            self.start_feed()
        while True:
            f, s = self.sample()
            if s.result is not None:
                self.dismiss_result(f, s)
                continue
            if s.active and not self.opened:
                raise RuntimeError("检测到手动捕捉界面，暂停扫荡")
            if not self.resampling(f, s):
                target, _ = self.select(f, s)
                if target and not target.boss(f.world):
                    self.can_ride = self.all_targets(f, s)
                return target is not None
            if f.mounted:
                return True
            time.sleep(0.035)

    def battle_scan(self, f):
        # Called even during holds. Never let a stale scan authorize an attack.
        try:
            return f, self.feed.read(f)
        except (ValueError, OSError, TypeError, IndexError):
            # Switching characters can leave the two readers one frame apart.
            return self.sample()

    def check_battle(self, f):
        if self.monitor:
            if (self.monitor_ordinary and f.in_battle) or (f.scanned and self.needs_feed(f)):
                raise CapturePending()
            return
        f, s = self.battle_scan(f)
        # Release combat inputs first. fight_site retries via pending() on foot.
        if s.result is not None or self.resampling(f, s) or s.active:
            raise CapturePending()
        target, _ = self.select(f, s)
        if target:
            self.log(f"战斗中发现{rules.target_name(target.key)} · #{target.entity}，暂停战斗优先捕捉")
            raise CapturePending()
        # A connected reader from before TARGETHP may still be active.
        # Only enrich a matching lock from the synchronized capture scan.
        locked = s.targets.get(f.locked)
        if (
            f.target_hp is None
            and locked
            and 0 <= locked.total_hp <= locked.max_hp
            and locked.max_hp > 0
            and f.foes.get(f.locked) == (locked.obj, locked.group, locked.slot)
        ):
            f.target_hp = (locked.entity, locked.total_hp)
        if f.locked and f.locked not in s.targets:
            for p in self.driver.spot.sites:
                if (
                    f.foes.get(f.locked) == (p.object_id, p.group_id, p.slot)
                    and boss_spawn(p.world, p.object_id, p.group_id, p.pet)
                    and any(k == rules.family(p.pet) for k, _ in self.options)
                ):
                    raise RuntimeError("缺少锁定 BOSS 的捕捉数据，暂停攻击")

    def close_mode(self):
        _, s = self.sample()
        if s.active:
            self.driver.key(ord("G"))
            end = time.monotonic() + 2
            while self.sample()[1].active:
                if time.monotonic() > end:
                    raise RuntimeError("未确认退出捕捉，停止战斗")
                self.driver.pause(0.04)
        self.opened = False

    def guard_attack(self, f, now):
        if self.riding or f.mounted or not self.watch:
            return False
        self.watch.observe(now, f)
        hero = rotation.active(f)
        if not f.in_battle or not hero or hero.switching or now < self.next_guard:
            return False
        cue = self.watch.sample(now)
        if not cue:
            return False
        if cue == "parry" and hero.counter:
            key = "right"
        elif hero.dodge:
            key = vk.VK_LSHIFT
        else:
            return False
        self.stop_walk()
        self.log("捕捉中 · " + ("格挡" if key == "right" else "闪避") + " · 不反击")
        with defense_input(self.inputs, key, f, self.dodge_anchor or self.anchor):
            self.driver.pause(DEFENSE_HOLD[key])
        self.next_guard = now + DEFENSE_HOLD[key]
        return True

    def scroll(self, s, card):
        self.driver.guard()
        if card in s.available and s.card in s.available:
            delta = 120 if s.available.index(card) < s.available.index(s.card) else -120
            if background.enabled:
                background.channel.send("wheel", delta)
            else:
                win32api.mouse_event(vk.MOUSEEVENTF_WHEEL, 0, 0, delta, 0)

    def split_anchor(self, anchor, f, s, m, anchors):
        """Choose a fixed approach for either direction of a split-group switch."""
        slot = (m.obj, m.group, m.slot)
        if (not self.siblings or self.boss_station or self.returning or m.busy
                or (slot not in self.sites and slot not in self.siblings)):
            return anchor
        if ((m.distance(f) <= CATCH_RANGE or s.on_target(m))
                and math.hypot(f.x - anchor.x, f.z - anchor.z) <= RETURN_RANGE):
            return anchor
        # Keep the current group if the actor is reachable from the inner
        # return circle. Aiming from the very edge leaves no room to coast.
        if math.hypot(m.x - anchor.x, m.z - anchor.z) <= RETURN_STOP + CATCH_RANGE:
            return anchor
        if self.station.dist(m) <= RETURN_RANGE:
            destination = self.station
        else:
            # Use a snapshot, never move the return point along with an actor.
            destination = anchors.setdefault(slot, XYZ(m.x, m.y, m.z))
        if destination is not anchor:
            self.log(f"切换分散捕捉点 · 目标 #{m.entity} · 槽位 {m.slot}"
                     f" · 水平距离 {math.hypot(f.x - destination.x, f.z - destination.z):.1f} 米")
        return destination

    def approach_distance(self, f, m):
        # Distance along the actual heading to the edge of the station circle.
        # Near the boundary an inward approach can still cross the whole circle.
        dx, dz = m.x - f.x, m.z - f.z
        gap = math.hypot(dx, dz)
        if gap < .25:
            return 0.
        x, z = f.x - self.anchor.x, f.z - self.anchor.z
        along = (x*dx + z*dz) / gap
        across = (x*dz - z*dx) / gap
        radius = RETURN_RANGE - (1.5 if self.riding else .5)
        runway = math.sqrt(max(0., radius**2 - across**2)) - along
        if self.riding:
            # Same release latency and deceleration estimate as flight travel.
            speed = f.mount_speed or 0.
            if runway <= speed * .105 + speed**2 / 38:
                return 0.
        return max(0., min(gap, runway))

    def return_to_anchor(self, f, s, now, exempt):
        # Track the best horizontal distance for the entire return. A dodge,
        # a jump or pacing along a wall must not reset this timer.
        if f.mount != 0 and not self.riding:
            self.returning = False
            return False
        offset = math.hypot(f.x - self.anchor.x, f.z - self.anchor.z)
        if not self.returning:
            if offset <= RETURN_RANGE:
                return False
            self.log(f"捕捉偏离点位 · 水平距离 {offset:.1f} 米 · 返回点位")
            self.returning = True
            self.return_best, self.return_since, self.return_jumps = offset, now, 0
            self.walk_watch = WalkWatch()
        if offset <= RETURN_STOP:
            self.stop_walk()
            self.returning = False
            self.log(f"捕捉回位完成 · 水平距离 {offset:.1f} 米")
            return False
        if offset <= self.return_best - 0.7:
            self.return_best, self.return_since, self.return_jumps = offset, now, 0
        elapsed = now - self.return_since
        if elapsed >= 6 or (elapsed >= WALK_STALL and self.return_jumps >= RETURN_JUMPS):
            raise RetrySegment(f"捕捉回位持续受阻，距点位 {offset:.1f} 米，传送脱离")
        if s.held or any(shot.busy_at is None and now - shot.at < MISS_RETRY_SECONDS
                         for shot in self.pending_throws.values()):
            self.stop_walk()
            return True
        if s.active and self.opened:
            self.stop_walk()
            if now >= self.next_mode:
                self.close_mode()
            return True
        jump = elapsed >= WALK_STALL and f.grounded is not False
        self.walk(f, self.anchor, offset, exempt, returning=True, jump=jump)
        return True

    def steer_walk(self, keys):
        previous = self.walk_keys & self.inputs.held
        if self.riding and ord("W") in keys:
            # Break long holds before the game latches automatic forward flight.
            now = time.monotonic()
            if self.forward_since is None:
                self.forward_since = now
            elif now - self.forward_since >= 2.5:
                keys = keys - {ord("W")}
                if now - self.forward_since >= 2.6:
                    self.forward_since = None
        else:
            self.forward_since = None
        self.walk_keys = keys
        if previous == keys:
            return
        if background.enabled:
            self.driver.guard()
            background.channel.replace_keys(previous, keys)
            self.inputs.held.difference_update(previous)
            self.inputs.held.update(keys)
        else:
            for key in previous - keys:
                self.inputs.release(key)
            for key in keys - previous:
                self.inputs.press(key)

    def stop_walk(self):
        if self.walk_keys:
            self.steer_walk(set())

    def walk(self, f, goal, distance, exempt=None, *, returning=False, jump=False, lift=False):
        # Keep unchanged directions down while the capture loop polls for attacks.
        now = time.monotonic()
        if self.boss_station and (
            f.walk_enabled is False or f.grounded is False or now < self.boss_step_after
        ):
            self.stop_walk()
            self.walk_watch = WalkWatch()
            return
        if not f.forward or math.hypot(f.forward[0], f.forward[2]) < 0.1:
            self.stop_walk()
            return
        flat = math.hypot(goal.x - f.x, goal.z - f.z)
        if flat < 0.25:
            self.stop_walk()
            return
        scale = min(distance / flat, 1)
        end = XYZ(f.x + (goal.x - f.x) * scale, f.y, f.z + (goal.z - f.z) * scale)
        zones = boss_avoid.zones_for(f.world, exempt)
        try:
            pools = water.active(self.driver)
            if pools and pools.zones:
                hazards = pools.nearby(f, end)
                if any(boss_avoid.contains(end, z) for z in hazards):
                    self.stop_walk()
                    raise RetrySegment("捕捉移动将进入已记录的水池")
                zones = (*zones, *hazards)
            path = boss_avoid.detour([f, end], zones)
            waypoint = path[1]
        except boss_avoid.Blocked as exc:
            self.stop_walk()
            if self.boss_station:
                self.boss_step_after = now + 0.5
                return
            raise RetrySegment(f"捕捉步行路线受 BOSS 区域阻挡 · {exc}") from exc
        # Follow the actual detour, leaving the throw camera alone while
        # the capture interface is aiming at a target.
        pan = 0.
        if not self.opened and not f.in_battle and flat >= 1.5:
            height = goal.y if self.riding and len(path)==2 and lift else waypoint.y
            segment = (XYZ(f.x,f.y,f.z), XYZ(waypoint.x,height,waypoint.z))
            pan = self.route_view.pan(self.driver, self.log, f, now, segment)
        keys = toward(f, waypoint, pan)
        # Keep a 5 degree margin around the 22.5 degree sector boundary.
        if self.walk_keys and keys != self.walk_keys and len(path) == 2 and vk.VK_SPACE not in self.walk_keys:
            right = int(ord("D") in self.walk_keys) - int(ord("A") in self.walk_keys)
            forward = int(ord("W") in self.walk_keys) - int(ord("S") in self.walk_keys)
            delta = math.remainder(heading(f, waypoint) - pan - math.atan2(right, forward), math.tau)
            if abs(delta) < math.radians(27.5):
                keys = self.walk_keys
        if self.riding:
            # Space is the mount lift control, not a walking obstacle jump.
            self.steer_walk(keys | {vk.VK_SPACE} if lift and f.mounted else keys)
            return
        stalled = jump if returning else self.walk_watch.check(f, time.monotonic(), True, chasing=True)
        if stalled and self.boss_station:
            self.stop_walk()
            self.log("BOSS 场内暂时无法移动，松键等待，再按最新位置靠近")
            self.boss_step_after = now + 1.0
            return
        if stalled and self.opened:
            self.stop_walk()
            self.close_mode()
            f, scan = self.sample()
            if scan.result is not None or f.mount != 0:
                return
            keys = toward(f, waypoint)

        taps = 0

        def tap():
            nonlocal taps
            self.inputs.press(vk.VK_SPACE)
            taps += 1
            try:
                self.driver.pause(0.035)
            finally:
                self.inputs.release(vk.VK_SPACE)

        def advance(previous, delay):
            self.driver.pause(delay)
            current, scan = self.sample()
            walking = (
                current.mount == 0 and scan.result is None
                and math.hypot(current.x - goal.x, current.z - goal.z) > (RETURN_STOP if returning else 0.7)
                and not self.guard_attack(current, time.monotonic())
            )
            return current, walking

        self.steer_walk(keys)
        if not stalled:
            return
        try:
            if jump and returning:
                self.log(f"捕捉回位受阻 · 水平距离 {flat:.1f} 米 · 二段跳 {self.return_jumps + 1}/{RETURN_JUMPS}")
                try:
                    jump_past_obstacle(f, keys, tap, advance, self.log, return_goal=goal)
                except RetrySegment as exc:
                    if self.return_jumps + 1 >= RETURN_JUMPS:
                        raise RetrySegment("捕捉回位连续二段跳失败，传送脱离") from exc
                if taps == 2:
                    self.return_jumps += 1
                    self.return_since = time.monotonic()
            else:
                jump_past_obstacle(f, keys, tap, advance, self.log)
        finally:
            self.stop_walk()

    def lower_for_aim(self, f, s, m, now, descent):
        """Use the live actor's height. Never steer or throw on a descent sample."""
        foot = flight_feet(f)
        gap = foot.y - m.y
        near = math.hypot(foot.x - m.x, foot.z - m.z) <= CATCH_RANGE
        if now < descent.settle_until:
            self.stop_walk()
            return True
        if descent.started is None:
            if not near or f.mount_floor or gap <= DESCENT_START:
                return False
            if descent.blocked and descent.blocked.distance(foot) < 1:
                return False
            self.stop_walk()
            # Avoid toggling G during flight. A confirmed capture animation
            # can continue while we descend for the next individual.
            if any(shot.busy_at is None and now - shot.at < MISS_RETRY_SECONDS
                   for shot in self.pending_throws.values()):
                return True
            if s.active:
                self.close_mode()
                self.next_mode = time.monotonic() + .32
                return True
            descent.started = descent.moved = now
            descent.height = foot.y
            self.log(f"骑乘捕捉 · 目标 #{m.entity} 低 {gap:.1f} 米，下降后瞄准")
        if foot.y <= descent.height - .15:
            descent.height, descent.moved = foot.y, now
        # The rider can be over a different ledge from the target.
        end = XYZ(foot.x, m.y + DESCENT_STOP, foot.z)
        pools = water.active(self.driver)
        zones = boss_avoid.zones_for(f.world) + (tuple(pools.zones) if pools else ())
        blocked = (now - descent.moved >= .8 or now - descent.started >= 3
                   or any(boss_avoid.contains(end, z) for z in zones))
        if not near or f.mount_floor or gap <= DESCENT_STOP or blocked or s.active:
            self.stop_walk()
            descent.started = None
            descent.settle_until = now + .15
            if blocked and gap > DESCENT_START:
                descent.blocked = XYZ(foot.x, foot.y, foot.z)
                self.log(f"骑乘下降受限 · 剩余高差 {gap:.1f} 米，停稳后重新瞄准")
            return True
        self.steer_walk({vk.VK_CONTROL})
        return True

    def move_after_misses(self, f, s, m, now, exempt):
        """Reposition between throws using fresh samples for this individual."""
        entity = m.entity
        if self.misses.get(entity, 0) < MISSES_BEFORE_MOVE:
            return False
        if entity in self.pending_throws or s.held:
            self.stop_walk()
            return True
        if s.active:
            self.stop_walk()
            self.close_mode()
            self.next_mode = time.monotonic() + 0.32
            return True
        dx, dz = f.x - m.x, f.z - m.z
        gap = math.hypot(dx, dz)
        height = flight_feet(f).y
        dy = m.y - height
        if entity not in self.adjustments:
            away = m.distance(f) < CLOSE_RANGE
            desired = BACKOFF_RANGE if away else max(3.0, gap - 3.0)
            rise = not away and self.riding and f.mounted and dy > 1
            ceiling = min(m.y, height + 3) if rise else None
            action = "拉开距离" if away else "上升靠近" if rise else "靠近目标"
            self.log(f"调整投卡位置 · #{entity} 连续 {self.misses[entity]} 次未确认命中"
                     f" · 水平距离 {gap:.1f} 米 · 高差 {dy:+.1f} 米 · {action}")
            self.stop_walk()
            self.walk_watch = WalkWatch()
            self.adjustments[entity] = (away, desired, ceiling, now + 2.5)
        away, desired, ceiling, deadline = self.adjustments[entity]
        lift = (ceiling is not None and self.riding and f.mounted
                and height < ceiling - 0.5 and dy > 0.8)
        reached = gap >= desired - 0.3 if away else gap <= desired + 0.3
        # lower_for_aim owns Ctrl, including after misses. Do not override
        # its stop when the floor or a protected area prevents descent.
        if now >= deadline or (reached and not lift):
            self.stop_walk()
            self.log(f"调整投卡位置 · #{entity} 当前水平距离 {gap:.1f} 米，重新瞄准")
            self.misses.pop(entity, None)
            self.adjustments.pop(entity, None)
            self.walk_watch = WalkWatch()
            return True
        if reached:
            self.steer_walk({vk.VK_SPACE})
            return True
        if not f.forward or math.hypot(f.forward[0], f.forward[2]) < 0.1:
            # Looking straight down at a target leaves no reliable walking yaw.
            self.stop_walk()
            self.inputs.turn(0, -120)
            self.driver.pause(0.08)
            return True
        if not away:
            step = gap - desired
            if not self.boss_station and self.anchor:
                # Stay inside the station leash even when the target is roaming.
                radius = max(RETURN_RANGE - 0.5, math.hypot(f.x - self.anchor.x, f.z - self.anchor.z))
                while step > 0.25:
                    end = XYZ(f.x - dx * step / gap, f.y, f.z - dz * step / gap)
                    if end.flat(self.anchor) <= radius:
                        break
                    step *= 0.5
            if step > 0.25:
                self.walk(f, m, step, exempt, lift=lift)
            else:
                self.steer_walk({vk.VK_SPACE} if lift else set())
            return True
        if gap < 0.25:
            dx, dz = -f.forward[0], -f.forward[2]
        heading = math.atan2(dx, dz)
        # Back away first. Near the station boundary, try either side instead.
        for angle in (0, 45, -45, 90, -90, 135, -135, 180):
            yaw = heading + math.radians(angle)
            goal = XYZ(m.x + desired * math.sin(yaw), f.y, m.z + desired * math.cos(yaw))
            if not self.boss_station and self.anchor and goal.flat(self.anchor) > RETURN_RANGE - 0.5:
                continue
            if any(boss_avoid.crosses(f, goal, z) for z in boss_avoid.zones_for(f.world, exempt)):
                continue
            self.walk(f, goal, goal.flat(f), exempt)
            return True
        # No safe step on this scan. Never walk through an excluded boss area.
        self.stop_walk()
        return True

    def restore_late_results(self, f, s, now):
        # A non-performing frame can precede despawn or the reward page.
        # Keep the original evidence until a replacement card is actually fired.
        for entity, shot in list(self.retry_shots.items()):
            live = s.targets.get(entity)
            original = shot.target
            if (live and not live.busy and not (s.result and original.rarity)
                    and not cleared_slot(f, original.obj, original.group, original.slot)):
                continue
            shot.free_ms = None
            shot.at = now
            self.pending_throws[entity] = self.retry_shots.pop(entity)
            self.reaim.discard(entity)
            if live and live.busy:
                reason = "游戏已报告捕捉动作"
            elif s.result:
                reason = "出现捕捉结算页"
            elif cleared_slot(f, original.obj, original.group, original.slot):
                reason = "槽位已清空"
            else:
                reason = "暂未读到目标"
            self.log(f"复核投卡结果 · #{entity} · {reason}")

    def departed(self, f, original):
        return cleared_slot(f, original.obj, original.group, original.slot)

    def reconcile(self, f, s, now, previous_stock):
        # A single stock decrement cannot count as evidence for two throws.
        spent = {k: previous_stock.get(k, n) - n for k, n in s.stock.items()}
        progressed = False
        for entity, shot in list(self.pending_throws.items()):
            original, card = shot.target, shot.card
            if not shot.spent and spent.get(card, 0) > 0:
                shot.spent = True
                spent[card] -= 1
            m = s.targets.get(entity)
            age = now - shot.at
            if age > (model.RECOVERY_SECONDS if original.boss(f.world) else 15):
                raise RuntimeError(f"目标 #{entity} 捕捉结果尚未确认，已停止以保护目标")
            if m and m.busy:
                shot.busy_at = now
                shot.free_ms = None
                self.misses.pop(entity, None)
                self.adjustments.pop(entity, None)
                continue
            if not m:
                shot.free_ms = None
            # A live target with no observed capture animation can be retried
            # without waiting for inventory updates or other cards in flight.
            if m and shot.busy_at is None and age < MISS_RETRY_SECONDS:
                continue
            if not m and age < 1.35:
                continue
            if not m:
                if original.obj and not self.departed(f, original):
                    continue
                # The result page has no entity ID. Match only throws outstanding
                # when it appeared, once, after the corresponding slot cleared.
                receipt = next((r for r in self.receipts if entity in r), None)
                if receipt is not None:
                    self.receipts.remove(receipt)
                elif isinstance(self.options, rules.StationRules) or (
                    original.rarity and isinstance(self.options.get(original.key), rules.FieldRule)
                ) or not (
                    shot.spent or (shot.busy_at is not None and original.obj)
                ):
                    continue
                self.tracked.pop(entity, None)
                self.reaim.discard(entity)
                self.misses.pop(entity, None)
                self.adjustments.pop(entity, None)
                self.specials.pop(entity, None)
                self.completed.add((entity, original.obj, original.group, original.slot))
                if self.sweep_progress:
                    self.sweep_progress.captured(original, f)
                self.damage_progress.pop(entity, None)
                self.boss_rotations.pop(entity, None)
                if self.rage_locks.entity == entity:
                    self.rage_locks = RageLocks()
                label = "已确认捕获" if receipt else "捕捉后目标已离场"
                self.log(f"{label} · #{entity} · 星结卡剩余 {s.stock[card]}")
                progressed = True
            elif (
                # The result screen can close before the captured actor despawns.
                # Keep the throw pending until the receipt is matched or times out.
                any(entity in candidates for candidates in self.receipts)
                or (original.obj and cleared_slot(f, original.obj, original.group, original.slot))
                or (m.pet, m.rarity, m.obj, m.group, m.slot) != (
                    original.pet, original.rarity, original.obj, original.group, original.slot
                )
            ):
                shot.free_ms = None
                continue
            else:
                # Stock can decrease even when a card flies past the target.
                # A capture animation followed by an escape is not a miss.
                if shot.busy_at is None:
                    self.misses[entity] = self.misses.get(entity, 0) + 1
                else:
                    if shot.free_ms is None or not 0 < s.ms - shot.free_ms <= 180:
                        shot.free_ms = s.ms
                        continue
                    if s.ms - shot.free_ms < 60:
                        continue
                # Even a retained aim assist may point at the same missed angle.
                self.reaim.add(entity)
                self.retry_shots[entity] = shot
                if shot.busy_at is None:
                    self.log(f"目标仍在 · #{entity} · {age:.2f} 秒未观察到命中，调整视角后重投")
                else:
                    self.log(f"目标仍在 · #{entity} · 重新瞄准")
                progressed |= shot.spent or shot.busy_at is not None
            del self.pending_throws[entity]
            for receipt in self.receipts:
                receipt.discard(entity)
            self.receipts = [r for r in self.receipts if r]
        return progressed

    def throw(self):
        self.inputs.press("left")
        try:
            self.driver.pause(0.065)
        finally:
            self.inputs.release("left")

    def rage_defense(self, f, target, now):
        return self.rage_locks.waiting(target.entity, target.rage == 1, f.locked, now, self.log)

    def weaken(self, f, target, plan):
        """Run one damage phase, checking the same live entity on every combat poll."""
        site = next(
            p
            for p in self.driver.spot.sites
            if (p.object_id, p.group_id, p.slot, p.pet)
            == (target.obj, target.group, target.slot, target.pet)
        )
        light = target.protected(self.boss_protection)
        if light:
            role = plan.loop[0].role
            attacks = tuple(
                replace(step, entry_only=False) for step in plan.loop
                if step.role == role and step.action in ("attack", "heavy")
            ) or (rotation.Step(role, "attack", delay=0.45),)
            plan = replace(plan, steps=(), loop=attacks, end=rotation.End("timer", 15),
                           auto_break=False)
            mode = f"仅循环位{rotation.name(role)}普攻或重击，禁用 Q/E/R"
        else:
            mode = "按战斗方案压血"
        self.log(f"BOSS 捕捉 · {site.name} · 第 {target.bar_index + 1}/{target.effective_bar_count} 管"
                 f" · 当前管 {target.bar_hp / target.bar_max:.2%} · 总血量 {target.hp_ratio:.2%}"
                 f" · 捕捉线 {target.capture_line:.2%} · {mode}")

        enraged = target.rage == 1

        def requested():
            if enraged:
                self.rage_locks.request(target.entity, time.monotonic())

        def monitor(frame):
            nonlocal enraged
            frame, scan = self.battle_scan(frame)
            if self.resampling(frame, scan):
                raise CapturePending()
            if self.sweep_capture and frame.in_battle:
                other, _ = self.select(frame, scan)
                if other and other.entity != target.entity and not other.needs_damage(frame.world):
                    self.log(f"战斗中发现{rules.target_name(other.key)} · #{other.entity}，暂停压血优先捕捉")
                    raise CapturePending()
            current = scan.targets.get(target.entity)
            if not current or not current.bar_known:
                self.damage_progress.pop(target.entity, None)
                raise CapturePending()
            if (
                current.key != target.key
                or not matches(site, current)
                or current.max_hp != target.max_hp
            ):
                raise RuntimeError("压血目标或总血量失去同步，停止攻击与投卡")
            enraged = current.rage == 1
            if self.rage_defense(frame, current, time.monotonic()):
                raise CapturePending()
            # This runs even in a heavy hold, a switch delay or the second Q attempt.
            if not current.needs_damage(frame.world) or current.protected(self.boss_protection) != light:
                self.log(f"BOSS 捕捉 · 当前管 {current.bar_hp / current.bar_max:.2%}"
                         f" · 总血量 {current.hp_ratio:.2%} · 停止当前动作")
                raise CapturePending()
            chosen, card = self.select(frame, scan)
            if (
                scan.active
                or current.busy
                or not chosen
                or chosen.entity != target.entity
                or not card
            ):
                raise CapturePending()
            now = time.monotonic()
            best, stamp = self.damage_progress.get(target.entity, (math.inf, now))
            # Time spent defending against an untargetable boss is not an attack stall.
            if (frame.locked != target.entity or current.total_hp < best
                    or frame.walk_enabled is False or enraged):
                self.damage_progress[target.entity] = current.total_hp, now
            elif now - stamp > 22:
                self.log("BOSS 暂未掉血，留在场内重新复核血条和锁定")
                self.damage_progress.pop(target.entity, None)
                raise CapturePending()

        battle = Battle(self.driver, self.log, plan, self.inputs, capture_target=target.entity)
        # Reacquiring the same boss must resume the interrupted row, including
        # the final loop. A different damage phase has a different action list.
        saved = self.boss_rotations.get(target.entity)
        if saved is None or saved[0] != plan:
            saved = self.boss_rotations[target.entity] = (plan, RotationProgress())
        battle.progress = saved[1]
        battle.arena = self.arena
        battle.dodge_anchor = self.dodge_anchor or self.anchor
        battle.on_lock_request = requested
        battle.spot = site
        battle.watch = self.watch
        battle.defense_until = self.next_guard
        battle.protect = monitor
        try:
            battle.run()
        except CapturePending:
            # Battle releases held inputs before the next scan can select an action.
            pass
        finally:
            self.next_guard = battle.defense_until

    def run(self, plan, *, mounted=False):
        if mounted:
            if not self.can_ride:
                raise RuntimeError("未确认全站可骑乘捕捉")
            self.riding = True
            self.log("本站存活的扫荡目标均可捕捉 · 保持骑乘，不格挡、不闪避")
        elif not self.pending():
            return False
        shared_watch = vars(self.driver).get("travel_watch")
        self.watch = None if mounted else shared_watch or Watch(self.log)
        try:
            self.capture_all(plan)
        finally:
            self.inputs.clear()
            self.walk_keys.clear()
            if self.watch and self.watch is not shared_watch:
                self.watch.close()
            self.watch = None
            self.riding = self.can_ride = False
        self.close_mode()
        return True

    def capture_all(self, plan=None):
        # Only this state machine may throw. A reticle or a missing monster
        # alone cannot authorize another throw or a transition back to combat.
        self.log("优先捕捉 · 暂停战斗方案")
        next_turn = next_scroll = next_open = 0
        selected_at = 0
        aim_wait = None
        aim = CaptureAim()
        nudge = 6
        previous_stock = {}
        anchors = {}
        station_anchor = self.station
        deferred = {}
        wrong_since = None
        exempt = None
        stable = None
        last_ms = None
        empty = None
        target_id = 0
        descent = AimDescent()
        stability = ThrowStability()
        rage_capture_hold = None
        waiting_bar = None
        damage_check = None
        last_wait = self.boss_wait
        best_range = math.inf
        progress = time.monotonic()
        deadline = progress + CAPTURE_TIMEOUT
        combat_since_progress = False
        last_update = progress
        rejection = None

        def check_deadline(now):
            if now >= deadline:
                self.stop_walk()
                detail = "，BOSS 总血量或血条状态未确认" if waiting_bar else ""
                raise CaptureTimeout(f"捕捉 {CAPTURE_TIMEOUT} 秒未确认成功{detail}")

        while True:
            time.sleep(0.012)
            f, s = self.sample()
            now = time.monotonic()
            if self.boss_wait != last_wait:
                deadline += self.boss_wait - last_wait
                last_wait = self.boss_wait
                last_update = now
                stable = rejection = empty = None
                progress = now
                best_range = math.inf
            if self.riding and not f.mounted:
                raise RetrySegment("骑乘捕捉状态中断，返回点位重新核对")
            if (not self.riding and f.mount != 0) or not rotation.active(f) or rotation.active(f).hp <= 0:
                raise RuntimeError("角色当前无法捕捉")
            if s.ms == last_ms:
                check_deadline(now)
                if now - last_update >= 0.15:
                    self.stop_walk()
                if now - last_update > model.RECOVERY_SECONDS:
                    raise RuntimeError("捕捉采样时间未更新，已停止以保护目标")
                continue
            if now - last_update > .2:
                stability = ThrowStability()
            settled = stability.observe(f, s.ms, bool(self.walk_keys))
            last_update = now
            # Only coalesce rejection messages from consecutive reticle samples.
            previous_rejection, rejection = rejection, None
            prior_check, damage_check = damage_check, None
            if last_ms is not None and not 0 < s.ms - last_ms <= 150:
                previous_rejection = None
            last_ms = s.ms
            self.remember_specials(f, s)
            self.restore_late_results(f, s, now)
            if s.result is not None:
                self.stop_walk()
                stable = None
                self.dismiss_result(f, s)
                candidates = {e for e, shot in self.pending_throws.items() if shot.target.rarity}
                if candidates:
                    self.receipts.append(candidates)
                continue
            completed_before = len(self.completed)
            if self.reconcile(f, s, now, previous_stock):
                progress = now
                combat_since_progress = False
            if len(self.completed) > completed_before:
                deadline = now + CAPTURE_TIMEOUT
            check_deadline(now)
            previous_stock = s.stock
            combat_since_progress |= bool(f.in_battle)
            if self.guard_attack(f, now):
                stability = ThrowStability()
                stable = None
                # Defense interrupts aiming. Its held input is not a failed aim.
                progress += time.monotonic() - now
                continue
            if self.arena.needed(f, self.log):
                stability = ThrowStability()
                self.stop_walk()
                stable = rejection = None
                progress = now
                if s.held:
                    continue
                if s.active:
                    if now >= self.next_mode:
                        self.close_mode()
                    continue
                if self.arena.step(f, self.inputs):
                    continue
            if self.resampling(f, s):
                self.stop_walk()
                if self.boss_station:
                    progress = now
                stable = None
                continue
            deferred = {e: until for e, until in deferred.items() if now < until}
            m, card = self.select(f, s, target_id, deferred)
            reason = s.wait_reason(m, card) if m and card else ""
            if not reason:
                aim_wait = None
            elif not aim_wait or aim_wait[:2] != (m.entity, reason):
                aim_wait = (m.entity, reason, now)
            elif now - aim_wait[2] >= 0.8:
                detail = (f" · FireCooldown {s.cooldown:.3f}"
                          if not s.ready and s.cooldown is not None else "")
                self.log(f"已瞄准 #{m.entity} · {reason}{detail}")
                aim_wait = (m.entity, reason, math.inf)
            if now - progress > 22 and m and card and not self.pending_throws:
                self.stop_walk()
                if (self.boss_station and m.boss(s.world)
                        and m.bar_known and m.distance(f) > CATCH_RANGE):
                    self.log("BOSS 暂时超出投卡范围，留在场内重新确认位置")
                    self.walk_watch = WalkWatch()
                    best_range = math.inf
                    progress = now
                elif (combat_since_progress and not self.boss_station and not m.boss(s.world)
                      and s.stock.get(card, 0) > 0):
                    # The live target and stock are confirmed. Keep the station
                    # deadline, pending results and anti-misfire checks intact.
                    self.log(f"战斗中重新瞄准 · 目标 #{m.entity} 仍在 · 距离 {m.distance(f):.1f} 米"
                             f" · 星结卡剩余 {s.stock[card]} · 禁捕状态 {s.reject}")
                    if s.active and not s.held and self.opened and now >= self.next_mode:
                        self.close_mode()
                        self.next_mode = time.monotonic() + 0.32
                    self.walk_watch = WalkWatch()
                    stable = wrong_since = rejection = None
                    deferred[m.entity] = now + 1.5
                    progress = time.monotonic()
                    continue
                else:
                    # Recheck availability without resetting the 60 s budget.
                    progress = now
            if self.riding and m and m.boss(s.world):
                raise RetrySegment("骑乘捕捉中发现首领，重新核对点位")
            if m and target_id != m.entity:
                if not self.returning:
                    self.stop_walk()
                next_turn = 0
                self.log(f"捕捉 {rules.target_name(m.key)} · #{m.entity} · 刷新点 {m.obj}"
                         f" · 组 {m.group} · 槽位 {m.slot} · 距离 {m.distance(f):.1f} 米")
                target_id = m.entity
                descent = AimDescent()
                selected_at = now
                best_range = math.inf
                wrong_since = None
                stable = None
                rejection = None
                exempt = m.pet if m.boss(f.world) else None
                if (m.obj, m.group, m.slot) in self.siblings:
                    self.log(f"同站分散成员 · #{m.entity} 优先捕捉")
            if m:
                previous_anchor = self.anchor
                if (m.entity in self.combatants and not self.boss_station and not m.boss(f.world)
                        and not matches(self.encounter, m)):
                    # An engaged neighbour within reach belongs to this stop.
                    # Do not move the return point every time the reticle switches.
                    if math.hypot(m.x - station_anchor.x, m.z - station_anchor.z) <= CATCH_RANGE + RETURN_STOP:
                        self.anchor = station_anchor
                    else:
                        self.anchor = anchors.setdefault(m.entity, XYZ(m.x, m.y, m.z))
                elif self.transit or (isinstance(self.options.get(m.key), rules.FieldRule)
                                    and not matches(self.encounter, m)):
                    # Freeze a field encounter's first position, never chase a moving anchor.
                    group = (m.obj, m.group) if m.obj else m.entity
                    self.anchor = anchors.setdefault(group, XYZ(m.x, m.y, m.z))
                else:
                    station_anchor = self.split_anchor(station_anchor, f, s, m, anchors)
                    self.anchor = station_anchor
                if self.anchor is not previous_anchor:
                    self.stop_walk()
                    self.returning = False
                    self.walk_watch = WalkWatch()
            if not self.boss_station and self.anchor and m:
                offset = math.hypot(f.x - self.anchor.x, f.z - self.anchor.z)
                if (self.returning or offset > RETURN_RANGE) and card and not m.busy:
                    if self.return_to_anchor(f, s, now, exempt):
                        descent = AimDescent()
                        stable = wrong_since = rejection = aim_wait = None
                        aim.previous = None
                        continue
            if (self.riding and m and card and not m.busy and not s.held and now >= self.next_mode
                    and self.lower_for_aim(f, s, m, now, descent)):
                stable = wrong_since = rejection = aim_wait = None
                aim.previous = None
                continue
            if m is None:
                self.stop_walk()
                if self.pending_throws:
                    # Track a possible miss during flight, without authorizing
                    # another throw or turning away from a second live target.
                    if s.active and not s.held and not f.locked and now >= next_turn:
                        for entity, shot in reversed(self.pending_throws.items()):
                            live = s.targets.get(entity)
                            if (not live or live.busy or shot.busy_at is not None
                                    or now - shot.at >= MISS_RETRY_SECONDS or live.distance(f) > CATCH_RANGE
                                    or any(entity in r for r in self.receipts)):
                                continue
                            if not live.centered():
                                self.inputs.turn(*aim.correction(live, s.ms))
                                next_turn = now + AIM_INTERVAL
                            break
                    continue
                for entity, original in list(self.tracked.items()):
                    if entity in self.specials or original.boss(f.world):
                        continue
                    live = s.targets.get(entity)
                    if not live and cleared_slot(f, original.obj, original.group, original.slot):
                        self.log(f"捕捉目标 #{entity} 已离场 · 槽位已清空")
                    elif (live and self.sweep_capture and not matches(self.encounter, live)
                          and live.distance(f) > CATCH_RANGE and live.entity not in self.combatants
                          and f.locked != entity and not live.rarity):
                        self.log(f"捕捉目标 #{entity} 已离开投卡范围 · 不追往其他点位")
                    else:
                        continue
                    self.tracked.pop(entity)
                    self.retry_shots.pop(entity, None)
                    self.reaim.discard(entity)
                if empty is None:
                    empty = now
                if self.tracked or self.specials:
                    if now - empty >= SYNC_TIMEOUT:
                        ids = "、".join(f"#{i}" for i in sorted(self.tracked.keys() | self.specials.keys()))
                        raise RuntimeError(f"捕捉目标 {ids} 失去同步，未开始战斗")
                    continue
                if now - empty >= 0.6:
                    return
                continue
            empty = None
            if not card:
                self.stop_walk()
                if self.pending_throws:
                    continue
                raise RuntimeError(rules.target_name(m.key) + "可用星结卡已用完，已暂停扫荡")
            self.tracked[m.entity] = m
            if m.boss(s.world):
                # A bar transition can briefly report zero HP. Never press G or
                # continue attacking from a partial HP/rage sample.
                if not m.bar_known:
                    self.stop_walk()
                    if waiting_bar != m.entity:
                        self.log(f"BOSS #{m.entity} 血条或狂暴状态未确认，暂停压血并重新采样"
                                 f" · 血条索引 {m.bar_index} · 管数 {m.bar_count}"
                                 f" · 当前管 {m.bar_hp}/{m.bar_max} · 总血量 {m.total_hp}/{m.max_hp}"
                                 f" · 狂暴 {m.rage}")
                        waiting_bar = m.entity
                    stable = None
                    continue
                waiting_bar = None
                if self.rage_defense(f, m, now):
                    self.stop_walk()
                    stable = rejection = None
                    progress = now
                    if s.active and not s.held and now >= self.next_mode:
                        self.close_mode()
                    continue
                # Reaching catchHp stops damage. Rage vetoes G but never
                # increments the failed-lock counter or activates defense mode.
                if m.rage == 1 and not m.needs_damage(s.world):
                    self.stop_walk()
                    if rage_capture_hold != m.entity:
                        self.log(f"BOSS #{m.entity} 已达捕捉线，狂暴期间暂缓投卡")
                    rage_capture_hold = m.entity
                    stable = rejection = None
                    progress = now
                    if s.active and not s.held and now >= self.next_mode:
                        self.close_mode()
                    continue
                rage_capture_hold = None
            if now < self.next_mode or m.busy or s.held:
                self.stop_walk()
                stable = None
                continue
            # Respect live skill locks even if the boss heals above its capture line.
            skill_lock = s.active and s.aimed == m.entity and s.reject == SKILL_UNCATCHABLE
            if not skill_lock and m.needs_damage(s.world):
                self.stop_walk()
                stable = None
                if self.pending_throws:
                    continue
                if s.active:
                    # While already aiming, a transient capture-line change
                    # must not immediately send the player back into combat.
                    key = (m.entity, s.hero, s.card, s.aimed, m.catch_limit)
                    if s.reject == 4:
                        if s.aimed != m.entity or s.card != card or not s.ready or card not in s.available:
                            continue
                        since = now
                        if prior_check and prior_check[0] == key and 0 < s.ms - prior_check[1] <= 150:
                            since = prior_check[2]
                        damage_check = key, s.ms, since
                        if now - since < 0.5:
                            continue
                    self.close_mode()
                    self.next_mode = now + 0.32
                    continue
                if plan is None:
                    raise RuntimeError("缺少 BOSS 捕捉战斗方案，已暂停")
                damage_start = time.monotonic()
                self.weaken(f, m, plan)
                stability = ThrowStability()
                deadline += time.monotonic() - damage_start
                last_wait = self.boss_wait
                # Reacquire immediately on a fresh scan. A hero's ability to
                # jump or move is not a prerequisite for attacking or defending.
                progress = time.monotonic()
                continue
            if f.locked and not s.on_target(m):
                self.stop_walk()
                stable = None
                if s.active:
                    self.close_mode()
                else:
                    self.inputs.press("middle")
                    try:
                        self.driver.pause(0.06)
                    finally:
                        self.inputs.release("middle")
                self.next_mode = time.monotonic() + 0.25
                continue
            if self.move_after_misses(f, s, m, now, exempt):
                stable = wrong_since = rejection = None
                continue
            if m.distance(f) > CATCH_RANGE and not s.on_target(m):
                stable = None
                if self.boss_station:
                    if m.distance(f) < best_range - 0.5:
                        best_range = m.distance(f)
                        progress = now
                    if s.active:
                        self.stop_walk()
                        self.close_mode()
                        continue
                    self.walk(f, m, m.distance(f), exempt)
                    continue
                else:
                    step = self.approach_distance(f, m)
                    if step > .25:
                        self.walk(f, m, step, exempt)
                        continue
                    # No outward room. Let the game confirm a live lock from
                    # here instead of repeatedly accelerating across the edge.
                    self.stop_walk()
                    if not settled:
                        continue
            self.stop_walk()
            if not s.active:
                stable = None
                dx, dy = m.move()
                # A moving actor may never settle in the initial five-degree
                # window. Open G once it is close enough for in-mode steering.
                near = now - selected_at >= 0.35 and max(map(abs, m.angles())) <= 12
                if m.depth <= 0 or (not near and (abs(dx) > 65 or abs(dy) > 55)):
                    if now >= next_turn:
                        self.inputs.turn(dx, dy)
                        next_turn = now + AIM_INTERVAL
                    continue
                if now < next_open:
                    continue
                self.opened = True
                self.log(f"按 G 进入捕捉 · 目标 #{m.entity}")
                self.driver.key(ord("G"))
                # Debounce only another G press. An active scan can aim now.
                next_open = now + 0.68
                next_turn = next_scroll = 0
                continue
            if s.card != card:
                stable = None
                if now >= next_scroll:
                    self.scroll(s, card)
                    next_scroll = now + 0.18
            # Do not fight aim assist by turning away from a moving target.
            centered = m.centered()
            retry = m.entity in self.reaim
            if (not centered and not s.assisted(m)) or retry or s.aimed != m.entity or (
                s.ready and s.card == card and not s.reject and s.chance <= 0
            ):
                stable = None
                if now >= next_turn:
                    dx, dy = aim.correction(m, s.ms)
                    if (centered or retry) and abs(dx) + abs(dy) < 2:
                        # Re-trigger aim assist even at zero rounded error.
                        dx, dy = nudge, 0
                        nudge = -nudge
                    self.inputs.turn(dx, dy)
                    self.reaim.discard(m.entity)
                    next_turn = now + (0.10 if centered else AIM_INTERVAL)
                # No lock at all can starve a second combatant just like a
                # wrong lock. Deferral still permits a lone target to retry.
                if s.ready and s.aimed != m.entity and (s.aimed or self.combatants):
                    if wrong_since is None:
                        wrong_since = now
                    elif now - wrong_since > 0.65:
                        deferred[m.entity] = now + 1.5
                else:
                    wrong_since = None
                continue
            wrong_since = None
            if s.card != card:
                continue
            if s.aimed == m.entity and s.reject:
                stable = None
                if s.reject < 0:
                    raise RuntimeError("无法读取游戏禁捕状态，已停止投卡")
                if not s.ready or card not in s.available:
                    continue
                key = (s.hero, m.entity, m.key, card, s.reject, m.catch_limit)
                if previous_rejection and previous_rejection[0] == key:
                    rejection = previous_rejection
                else:
                    rejection = (key, s.ms)
                    if s.reject == SKILL_UNCATCHABLE:
                        self.log("目标技能或狂暴期间暂不可捕捉，等待解除，只防御不反击")
                    else:
                        self.log(f"游戏暂不允许捕捉 · 原因 {s.reject} · 暂停投卡")
                if s.reject == SKILL_UNCATCHABLE:
                    deferred[m.entity] = now + 1.5
                    progress = now
                continue
            if not s.aligned(m, card, require_ready=False):
                stable = None
                continue
            if m.rarity and f.local_rarities.get(m.entity, m.rarity) != m.rarity:
                stable = None
                continue
            token = (s.hero, s.aimed, m.pet, m.rarity, m.obj, m.group, m.slot, card)
            if (stable is None or stable[0] != token
                    or not 0 < s.ms - stable[1] <= 150):
                stable = (token, s.ms, s.ms, centered)
                continue
            # Keep the two-scan fast path. Off-center targets need sustained
            # confirmation from the game, not a single pass across the reticle.
            confirmed = (centered and stable[3]) or s.ms - stable[2] >= ASSIST_CONFIRM_MS
            stable = (token, s.ms, stable[2], centered)
            if not s.ready or not confirmed or not settled:
                continue
            self.driver.guard()
            self.throw()
            released_at = time.monotonic()
            error = f" · 中心偏差 {m.screen_offset:.2%} 屏高" if m.screen_offset is not None else ""
            if not centered:
                error += " · 持续吸附确认"
            self.log(f"投出{rules.NAMES[card]}的星结卡 · 目标 #{m.entity} · 预计 {s.chance:.1f}%{error}")
            self.retry_shots.pop(m.entity, None)
            self.pending_throws[m.entity] = Throw(m, card, released_at)
            progress = released_at
            target_id = 0
            stable = None


class MimicCatcher(Catcher):
    """A dynamic chest has an owner and actor, but no catalogue slot mask."""

    def __init__(self, driver, options, log, entity):
        super().__init__(driver, options, log)
        p = self.station
        self.identity = (entity, p.object_id, p.group_id, p.slot)
        self.global_capture = False
        self.sweep_progress = None
        self.absent_seq = None

    def select(self, f, s, preferred=0, deferred=()):
        entity, obj, group, slot = self.identity
        m = s.targets.get(entity)
        valid = (m and m.pet == rules.MIMIC and m.key in self.options
                 and (m.obj, m.group, m.slot) == (obj, group, slot)
                 and self.identity not in self.completed)
        return super().select(f, replace(s, targets={entity: m} if valid else {}), preferred, deferred)

    def reconcile(self, f, s, now, previous_stock):
        if self.identity[0] in s.targets:
            self.absent_seq = None
        return super().reconcile(f, s, now, previous_stock)

    def departed(self, f, original):
        # Require two independent scans in addition to the normal throw evidence.
        entity, obj, group, slot = self.identity
        if (not f.scanned or f.world != self.station.world or entity in f.monsters
                or entity in f.foes or (obj, group, slot) in f.foes.values()):
            self.absent_seq = None
            return False
        if self.absent_seq is None:
            self.absent_seq = f.seq
        return f.seq > self.absent_seq


def capture_mimic(driver, box, frame, entity, options, log):
    owner, group, slot = frame.foes[entity]
    mob = frame.monsters[entity]
    if (owner != box.id or frame.world != box.world or mob.pet != rules.MIMIC
            or (mob.pet, frame.local_rarities.get(entity)) not in options or not frame.mounted):
        raise RuntimeError("宝箱怪与捕捉规则不一致，已暂停")
    previous = driver.spot
    driver.spot = replace(box.point, pet=mob.pet, object_id=owner, group_id=group, slot=slot,
                          capacity=slot + 1, x=mob.x, y=mob.y, z=mob.z)
    try:
        with MimicCatcher(driver, options, log, entity) as catcher:
            catcher.can_ride = True
            catcher.run(None, mounted=True)
            if catcher.identity not in catcher.completed:
                raise RuntimeError(f"宝箱怪 #{entity} 捕捉结果未确认，暂停以保护目标")
    finally:
        driver.spot = previous
