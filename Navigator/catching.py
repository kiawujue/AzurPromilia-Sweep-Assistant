"""Foreground-only capture at a sweep stop. Lua only observes game state."""

import math
import time
from dataclasses import dataclass, replace
from uuid import uuid4

import win32api
import win32con as vk

import catch_rules as rules
import boss_avoid
import background
import model
import rotation
from following import XYZ
from travel import RetrySegment, WalkWatch, jump_past_obstacle, toward
from bridge import Endpoint
from combat import DEFENSE_HOLD, ArenaReturn, Battle, Inputs, RageLocks, RotationProgress
from region_bosses import boss_interlude, boss_site, boss_spawn, wait_boss_hud
from skill_guard import Watch

SKILL_UNCATCHABLE = 5
SYNC_TIMEOUT = 2.0  # Allow a normal 12-poll group refresh after landing.
SCAN_RANGE = 45  # Matches the live actor filter in catch_reader.lua.
CATCH_RANGE = 12.0
RETURN_RANGE = 7.0


class CapturePending(Exception):
    """A new protected monster appeared during a normal battle."""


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
    def bar_known(self):
        return (0 <= self.bar_index < self.bar_count and 0 < self.bar_hp <= self.bar_max
                and 0 < self.total_hp <= self.max_hp and self.rage in (0, 1))

    @property
    def final_bar(self):
        return self.bar_known and self.bar_index + 1 == self.bar_count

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

    def move(self):
        yaw = math.degrees(math.atan2(self.side, self.depth))
        pitch = -math.degrees(math.atan2(self.up, math.hypot(self.side, self.depth)))
        return round(max(-620, min(620, yaw * 10))), round(max(-180, min(180, pitch * 8))) if abs(
            yaw
        ) < 30 else 0


@dataclass
class Throw:
    target: Target
    card: int
    at: float
    busy_at: float | None = None
    spent: bool = False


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

    def aligned(self, target, card):
        return bool(
            self.result is None
            and self.active
            and self.ready
            and not self.held
            and not target.busy
            and self.aimed == target.entity
            and self.card == card
            and card in self.available
            and self.stock.get(card, 0) > 0
            and self.reject == 0
            and (not target.boss(self.world) or target.rage == 0)
            and not target.needs_damage(self.world)
            and self.chance > 0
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
    result = None
    for row in rows:
        fields = row.split(",")
        if fields[0] == "RESULT" and len(fields) == 3 and result is None:
            result = int(fields[1]), int(fields[2])
            continue
        if len(fields) not in (16, 21):
            raise ValueError("捕捉目标数据不完整")
        mob = Target(*map(int, fields[:7]), *map(float, fields[7:13]), *map(int, fields[13:]))
        mobs[mob.entity] = mob
    return Scan(
        *map(int, values),
        tuple(int(i) for i in available.split(":") if i),
        float(rates.split(":")[0] or 0),
        cards,
        mobs,
        int(reject),
        result,
    )


_CATCH_FILE = uuid4().hex + ".txt"


class CatchFeed(Endpoint):
    manifest = f"""[mod]
api=azlua1
id=kibo.catchscan
name=奇波捕捉 · 只读
version=0.1.0
entry=main.lua
enabled=true
depends={model.READER_ID}
""".encode()

    def __init__(self, root=model.ROOT):
        self.folder = root / "mods/kibo.catchscan"
        self.source = None
        self.file = root / "state/kibo.catchscan" / _CATCH_FILE
        self.stamp = None
        self.previous = None

    def start(self):
        if self.folder.exists():
            raise RuntimeError("已有捕捉采样正在运行")
        code = (model.BASE / "catch_reader.lua").read_text("utf-8-sig")
        bridge = (
            (model.BASE / "skill_bridge.lua")
            .read_text("utf-8-sig")
            .replace("kibo.skillscan", "kibo.catchscan")
        )
        self.publish(
            (
                f"local keep=1\nlocal output='{self.file.name}'\nlocal script=[==[\n"
                + code
                + "\n]==]\n"
                + bridge
            ).encode()
        )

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

    def close(self):
        super().close()
        self.file.unlink(missing_ok=True)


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
    return any(p.dist(mob) <= RETURN_RANGE and (p.y is None or abs(p.y - mob.y) <= 8)
               for p in spot.sites)


def cleared_slot(f, obj, group, slot):
    row = f.groups.get(obj)
    return bool(row and row[0] == group and 0 <= slot < len(row[1]) and row[1][slot] == "0")


def field_specials(f, completed, reserved=()):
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
        if (rules.family(mob.pet), rarity) not in rules.SPECIAL_TARGETS:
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


def choose(spot, options, s, f, tracked, completed=(), *, pending=(), preferred=0,
           deferred=(), reserved=()):
    picks = []
    for m in s.targets.values():
        if m.entity in pending or m.obj in reserved:
            continue
        # A completed catch may briefly reappear as a despawning actor. Only
        # suppress that exact entity while its matching group slot stays empty.
        if (m.entity, m.obj, m.group, m.slot) in completed and cleared_slot(
            f, m.obj, m.group, m.slot
        ):
            continue
        family, rarity = m.key
        rule = options.get(m.key)
        if rule is rules.SPECIAL:
            if not nearby_special(spot, m, f, completed):
                continue
        elif spot is None or not matches(spot, m):
            continue
        if rarity not in range(len(model.RARITIES)):
            if any(p == family for p, _ in options):
                raise RuntimeError("无法确认捕捉目标稀有度，停止以保护目标")
            continue
        if not rule:
            continue
        if isinstance(options, rules.StationRules) and not rule.requires_rainbow(rarity):
            card = options.card_for_actor(m.pet, s.stock)
        else:
            card = rule.card_for(rarity, s.stock)
        if not pending and rule.requires_rainbow(rarity) and s.stock.get(rules.RAINBOW) == 0:
            raise RainbowEmpty(m.key)
        # Finish aiming before reconsidering distance. Defer damage-only bosses.
        rank = (
            bool(m.busy),
            not card,
            m.needs_damage(f.world),
            m.entity in deferred,
            m.entity != preferred,
            not rule.requires_rainbow(rarity),
            rarity == 0,
            m.distance(f),
            m.entity,
        )
        picks.append((rank, m, card))
    return min(picks)[1:] if picks else (None, None)


class Catcher:
    def __init__(self, driver, options, log, *, transit=False, completed=None, monitor=False,
                 reserved=()):
        self.driver = driver
        self.options = options
        self.log = log
        self.feed = CatchFeed()
        self.inputs = Inputs(driver)
        self.tracked = set()
        self.pending_throws = {}
        self.receipts = []
        self.station = None if transit else driver.spot
        self.arena = ArenaReturn(self.station)
        self.boss_station = boss_site(self.station)
        self.boss_wait = 0.0
        self.boss_step_after = 0.0
        self.reserved = set(reserved)
        if self.station:
            self.reserved.difference_update(p.object_id for p in self.station.sites)
        self.walk_watch = WalkWatch()
        self.anchor = self.station
        self.returning = False
        self.completed = set() if completed is None else completed
        self.transit = transit
        self.monitor = monitor
        self.global_capture = rules.SPECIAL in options.values()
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
        self.protected = {}
        self.unsynced_since = None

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
        except (OSError, ValueError, RuntimeError, TypeError):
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
                if self.boss_station and f.world == self.driver.spot.world and boss_interlude(f):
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
                sample = self.feed.read(f)
                if paused:
                    self.log("捕捉数据已恢复，重新核对目标和卡片")
                return f, sample
            except (OSError, ValueError, TypeError, IndexError) as exc:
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
        return choose(
            self.station, self.options, s, f, self.tracked, self.completed,
            pending=self.pending_throws, preferred=preferred, deferred=deferred, reserved=self.reserved,
        )

    def remember_specials(self, f, s):
        if not self.global_capture:
            return
        spot = self.station
        for m in s.targets.values():
            if m.obj in self.reserved:
                continue
            if self.options.get(m.key) is rules.SPECIAL and nearby_special(
                spot, m, f, self.completed
            ):
                self.specials.setdefault(m.entity, (m.pet, m.rarity, m.obj, m.group, m.slot))
        for mob, identity in field_specials(f, self.completed, self.reserved):
            if mob.entity not in s.targets or mob.entity in f.local_rarities:
                self.specials.setdefault(mob.entity, identity)

    def conflict(self, f, s):
        """Cross-check each live catalogue slot, including client-cached groups."""
        # A nearby special can belong to another species or spawn group. Keep
        # it protected across a lost lock, a temporary scan gap and other throws.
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
        if not self.sites:
            return ""
        seen = {(m.obj, m.group, m.slot): m for m in s.targets.values()}
        problem = ""
        for slot, p in self.sites.items():
            if any((t.target.obj, t.target.group, t.target.slot) == slot
                   for t in self.pending_throws.values()):
                continue
            state = model.status_for(p, f)
            alive = state[1][p.slot] if state else "?"
            if alive == "0":
                self.protected.pop(slot, None)
                continue
            m = seen.get(slot)
            codes = f.rarities.get(p.object_id, "")
            known = alive == "1" and p.slot < len(codes) and codes[p.slot] in "012345"
            if (known and state[2] == "C" and isinstance(self.options, rules.StationRules)
                    and m and m.rarity in range(1, 6) and f.foes.get(m.entity) == slot
                    and f.local_rarities.get(m.entity) == m.rarity):
                # The on-site actor and capture sample agree before the remote row updates.
                known = False
            key = (rules.family(p.pet), int(codes[p.slot])) if known else None
            if key in self.options:
                # Missing rows and '?' cannot erase a known protected member.
                # Remember all siblings, even when the first one is missing.
                self.protected.setdefault(slot, key)
            elif alive == "1" and m and m.key in self.options:
                # The actor may report a rare spawn before its cached row
                # catches up. A subsequent scan gap cannot revoke protection.
                self.protected.setdefault(slot, m.key)
            expected = self.protected.get(slot)
            if not expected and not (alive == "1" and not known):
                continue
            label = f"{p.name} #{p.object_id} 第 {p.slot + 1} 只"
            if not m:
                problem = f"{label} 缺少捕捉采样"
            elif (
                m.rarity not in range(len(model.RARITIES))
                or rules.family(m.pet) != rules.family(p.pet)
                or (expected and m.key != expected)
                or (known and m.key != key)
            ):
                problem = f"{label} 捕捉采样与图鉴的种族或稀有度不一致"
        return problem

    def resampling(self, f, s):
        problem = self.conflict(f, s)
        if not problem:
            self.unsynced_since = None
            return False
        # The catch reader only sees entities within 45 m. Let the caller
        # dismount before starting the deadline, without allowing an attack.
        if f.mounted:
            return True
        now = time.monotonic()
        if self.unsynced_since is None:
            self.unsynced_since = now
            self.log(f"{problem}，暂停攻击并重新采样")
        elif now - self.unsynced_since >= (model.RECOVERY_SECONDS if self.boss_station else SYNC_TIMEOUT):
            raise RuntimeError(f"{problem}，未确认同步，已停止以保护捕捉目标")
        return True

    def dismiss_result(self, f, s):
        """Only the bottom-centre blank-area hint, never the pet action row."""
        self.inputs.clear()
        end = time.monotonic() + 4
        previous = None
        clicked = False
        while s.result is not None:
            if time.monotonic() >= end:
                raise RuntimeError("未确认捕捉结算页关闭，已暂停战斗")
            x, y = s.result
            safe = 0.45 * f.width < x < 0.55 * f.width and 0.9 * f.height < y < 0.98 * f.height
            if safe and not clicked:
                if previous and previous[0] == s.result and 0 < s.ms - previous[1] <= 180:
                    self.driver.click(f, s.result)
                    clicked = True
                previous = s.result, s.ms
            elif not safe:
                previous = None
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
            for mob, identity in field_specials(f, self.completed, self.reserved):
                self.specials.setdefault(mob.entity, identity)
            if self.specials:
                return True
        # Never discard a known target because an actor has not streamed in yet.
        for p in self.sites.values():
            state = model.status_for(p, f)
            if state and state[1][p.slot] == "1":
                code = f.rarities.get(p.object_id, "")[p.slot : p.slot + 1]
                if code.isdigit() and (rules.family(p.pet), int(code)) in self.options:
                    return True
        for entity, mob in f.monsters.items():
            family = rules.family(mob.pet)
            if (
                family not in self.families
                or math.dist((mob.x, mob.y, mob.z), (f.x, f.y, f.z)) > SCAN_RANGE
            ):
                continue
            obj, group, index = f.foes.get(entity, (0, 0, -1))
            if obj in self.reserved:
                continue
            if (entity, obj, group, index) in self.completed and cleared_slot(f, obj, group, index):
                continue
            if boss_spawn(f.world, obj, group, mob.pet):
                if (obj, group, index) not in self.sites:
                    continue
            elif not self.global_capture and not belongs_here(self.station, mob, obj, group, index):
                continue
            rarity = f.local_rarities.get(entity)
            if rarity is None:
                row = f.groups.get(obj)
                code = f.rarities.get(obj, "")[index : index + 1]
                if row and row[0] == group and row[1][index : index + 1] == "1" and code.isdigit():
                    rarity = int(code)
            if rarity is None or (family, rarity) in self.options:
                return True
        return False

    def pending(self):
        if self.monitor:
            f = self.driver.wait(
                lambda v: v.mode == "play" and v.scanned, msg="等待现场奇波扫描超时"
            )
            if not self.needs_feed(f):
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
                return self.select(f, s)[0] is not None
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
            if f.scanned and self.needs_feed(f):
                raise CapturePending()
            return
        f, s = self.battle_scan(f)
        # Release combat inputs first. fight_site retries via pending() on foot.
        if s.result is not None or self.resampling(f, s) or self.select(f, s)[0] or s.active:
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
        if not self.watch:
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
        self.log("捕捉中 · " + ("格挡" if key == "right" else "闪避") + " · 不反击")
        self.inputs.press(key)
        try:
            self.driver.pause(DEFENSE_HOLD[key])
        finally:
            self.inputs.release(key)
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

    def walk(self, f, goal, distance, exempt=None):
        # One short step per scan so incoming attacks can interrupt navigation.
        now = time.monotonic()
        if self.boss_station and (
            f.walk_enabled is False or f.grounded is False or now < self.boss_step_after
        ):
            self.walk_watch = WalkWatch()
            return
        if not f.forward or math.hypot(f.forward[0], f.forward[2]) < 0.1:
            return
        flat = math.hypot(goal.x - f.x, goal.z - f.z)
        if flat < 0.25:
            return
        scale = min(distance / flat, 1)
        end = XYZ(f.x + (goal.x - f.x) * scale, f.y, f.z + (goal.z - f.z) * scale)
        zones = boss_avoid.zones_for(f.world, exempt)
        try:
            waypoint = boss_avoid.detour([f, end], zones)[1]
        except boss_avoid.Blocked as exc:
            if self.boss_station:
                self.boss_step_after = now + 0.5
                return
            raise RetrySegment(f"捕捉步行路线受 BOSS 区域阻挡 · {exc}") from exc
        keys = toward(f, waypoint)
        stalled = self.walk_watch.check(f, time.monotonic(), True, chasing=True)
        if stalled and self.boss_station:
            self.log("BOSS 场内暂时无法移动，松键等待，再按最新位置靠近")
            self.boss_step_after = now + 1.0
            return
        if stalled and self.opened:
            self.close_mode()
            f, scan = self.sample()
            if scan.result is not None or f.mount != 0:
                return
            keys = toward(f, waypoint)

        def tap():
            self.inputs.press(vk.VK_SPACE)
            try:
                self.driver.pause(0.035)
            finally:
                self.inputs.release(vk.VK_SPACE)

        def advance(previous, delay):
            self.driver.pause(delay)
            current, scan = self.sample()
            walking = (
                current.mount == 0 and scan.result is None
                and math.hypot(current.x - goal.x, current.z - goal.z) > 0.7
                and not self.guard_attack(current, time.monotonic())
            )
            return current, walking

        try:
            for key in keys:
                self.inputs.press(key)
            if stalled:
                jump_past_obstacle(f, keys, tap, advance, self.log)
            else:
                self.driver.pause(0.035 if self.boss_station else 0.075)
        finally:
            for key in keys:
                self.inputs.release(key)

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
                continue
            if age < 1.35:
                continue
            if not m:
                if original.obj and not cleared_slot(f, original.obj, original.group, original.slot):
                    continue
                # The result page has no entity ID. Match only throws outstanding
                # when it appeared, once, after the corresponding slot cleared.
                receipt = next((r for r in self.receipts if entity in r), None)
                if receipt is not None:
                    self.receipts.remove(receipt)
                elif isinstance(self.options, rules.StationRules) or self.options.get(original.key) is rules.SPECIAL or not (
                    shot.spent or (shot.busy_at is not None and original.obj)
                ):
                    continue
                self.tracked.discard(entity)
                self.specials.pop(entity, None)
                self.completed.add((entity, original.obj, original.group, original.slot))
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
                or (shot.busy_at is not None and now - shot.busy_at < 1.25)
                or (age < 3 and not shot.spent)
            ):
                continue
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
        self.log(f"BOSS 捕捉 · {site.name} · 第 {target.bar_index + 1}/{target.bar_count} 管"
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

    def run(self, plan):
        if not self.pending():
            return False
        self.watch = Watch(self.log)
        try:
            self.capture_all(plan)
        finally:
            self.inputs.clear()
            self.watch.close()
            self.watch = None
        self.close_mode()
        return True

    def capture_all(self, plan=None):
        # Only this state machine may throw. A reticle or a missing monster
        # alone cannot authorize another throw or a transition back to combat.
        self.log("优先捕捉 · 暂停战斗方案")
        next_input = 0
        previous_stock = {}
        anchors = {}
        deferred = {}
        wrong_since = None
        exempt = None
        stable = None
        last_ms = None
        empty = None
        target_id = 0
        rage_capture_hold = None
        last_wait = self.boss_wait
        best_range = math.inf
        progress = time.monotonic()
        last_update = progress
        rejection = None
        waiting_since = None
        while True:
            time.sleep(0.012)
            f, s = self.sample()
            now = time.monotonic()
            if self.boss_wait != last_wait:
                last_wait = self.boss_wait
                last_update = now
                stable = rejection = waiting_since = empty = None
                progress = now
                best_range = math.inf
            if f.mount != 0 or not rotation.active(f) or rotation.active(f).hp <= 0:
                raise RuntimeError("角色当前无法捕捉")
            if s.ms == last_ms:
                if now - last_update > model.RECOVERY_SECONDS:
                    raise RuntimeError("捕捉采样时间未更新，已停止以保护目标")
                continue
            last_update = now
            # Only coalesce rejection messages from consecutive reticle samples.
            previous_rejection, rejection = rejection, None
            if last_ms is not None and not 0 < s.ms - last_ms <= 150:
                previous_rejection = None
            last_ms = s.ms
            self.remember_specials(f, s)
            if s.result is not None:
                stable = None
                self.dismiss_result(f, s)
                candidates = {e for e, shot in self.pending_throws.items() if shot.target.rarity}
                if candidates:
                    self.receipts.append(candidates)
                continue
            if self.reconcile(f, s, now, previous_stock):
                progress = now
            previous_stock = s.stock
            if self.guard_attack(f, now):
                stable = None
                continue
            if self.arena.needed(f, self.log):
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
                if self.boss_station:
                    progress = now
                stable = None
                continue
            if waiting_since is not None and now - waiting_since > 90:
                raise RuntimeError("目标长时间处于禁捕状态，已停止以保护目标")
            if now - progress > 22:
                current = s.targets.get(target_id)
                if (self.boss_station and current and current.boss(s.world)
                        and current.bar_known and current.distance(f) > CATCH_RANGE):
                    self.log("BOSS 暂时超出投卡范围，留在场内重新确认位置")
                    self.walk_watch = WalkWatch()
                    best_range = math.inf
                    progress = now
                else:
                    raise RuntimeError("长时间无法确认捕捉目标或星结卡，已停止以保护目标")
            deferred = {e: until for e, until in deferred.items() if now < until}
            m, card = self.select(f, s, target_id, deferred)
            if m and target_id != m.entity:
                self.log(f"捕捉 {rules.target_name(m.key)} · #{m.entity} · 刷新点 {m.obj}"
                         f" · 组 {m.group} · 槽位 {m.slot} · 距离 {m.distance(f):.1f} 米")
                target_id = m.entity
                best_range = math.inf
                wrong_since = None
                stable = None
                rejection = waiting_since = None
                exempt = m.pet if m.boss(f.world) else None
                if self.transit or not matches(self.station, m):
                    # Freeze a field encounter's first position, never chase a moving anchor.
                    group = (m.obj, m.group) if m.obj else m.entity
                    self.anchor = anchors.setdefault(group, XYZ(m.x, m.y, m.z))
                else:
                    self.anchor = self.station
                self.returning = False
            if not self.boss_station and self.anchor and (m or self.pending_throws):
                offset = math.hypot(f.x - self.anchor.x, f.z - self.anchor.z)
                if offset > RETURN_RANGE and not self.returning:
                    self.log(f"捕捉偏离点位 {offset:.1f} 米 · 返回点位")
                    self.returning = True
                if self.returning and offset > 4:
                    stable = None
                    if not s.held:
                        self.walk(f, self.anchor, offset, exempt)
                    continue
                self.returning = False
            if m is None:
                if self.pending_throws:
                    continue
                if self.tracked or self.specials:
                    raise RuntimeError("捕捉目标失去同步，未开始战斗")
                if empty is None:
                    empty = now
                if now - empty >= 0.6:
                    return
                continue
            empty = None
            if not card:
                if self.pending_throws:
                    continue
                raise RuntimeError(rules.target_name(m.key) + "可用星结卡已用完，已暂停扫荡")
            self.tracked.add(m.entity)
            if m.boss(s.world):
                # A bar transition can briefly report zero HP. Never press G or
                # continue attacking from a partial HP/rage sample.
                if not m.bar_known:
                    stable = None
                    continue
                if self.rage_defense(f, m, now):
                    stable = rejection = waiting_since = None
                    progress = now
                    if s.active and not s.held and now >= self.next_mode:
                        self.close_mode()
                    continue
                # Reaching catchHp stops damage. Rage vetoes G but never
                # increments the failed-lock counter or activates defense mode.
                if m.rage == 1 and not m.needs_damage(s.world):
                    if rage_capture_hold != m.entity:
                        self.log(f"BOSS #{m.entity} 已达捕捉线，狂暴期间暂缓投卡")
                    rage_capture_hold = m.entity
                    stable = rejection = waiting_since = None
                    progress = now
                    if s.active and not s.held and now >= self.next_mode:
                        self.close_mode()
                    continue
                rage_capture_hold = None
            if now < self.next_mode or m.busy or s.held:
                stable = None
                continue
            # Respect live skill locks even if the boss heals above its capture line.
            skill_lock = s.active and s.aimed == m.entity and s.reject == SKILL_UNCATCHABLE
            if not skill_lock and m.needs_damage(s.world):
                stable = None
                if self.pending_throws:
                    continue
                if s.active:
                    self.close_mode()
                    self.next_mode = now + 0.32
                    continue
                if plan is None:
                    raise RuntimeError("缺少 BOSS 捕捉战斗方案，已暂停")
                self.weaken(f, m, plan)
                # Reacquire immediately on a fresh scan. A hero's ability to
                # jump or move is not a prerequisite for attacking or defending.
                progress = time.monotonic()
                continue
            if f.locked:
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
            if m.distance(f) > CATCH_RANGE:
                stable = None
                if self.boss_station:
                    if m.distance(f) < best_range - 0.5:
                        best_range = m.distance(f)
                        progress = now
                    if s.active:
                        self.close_mode()
                        continue
                    self.walk(f, m, m.distance(f), exempt)
                elif offset < RETURN_RANGE - 0.5:
                    self.walk(f, m, RETURN_RANGE - offset, exempt)
                continue
            if not s.active:
                stable = None
                dx, dy = m.move()
                if m.depth <= 0 or abs(dx) > 65 or abs(dy) > 55:
                    if now >= next_input:
                        self.inputs.turn(dx, dy)
                        next_input = now + 0.085
                    continue
                self.opened = True
                self.driver.key(ord("G"))
                self.next_mode = now + 0.68
                continue
            if s.card != card:
                stable = None
                if now >= next_input:
                    self.scroll(s, card)
                    next_input = now + 0.45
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
                    if waiting_since is None:
                        waiting_since = now
                    progress = now
                continue
            if s.ready and s.aimed and s.aimed != m.entity:
                # Let the camera settle before yielding to another eligible actor.
                if wrong_since is None:
                    wrong_since = now
                elif now - wrong_since > 0.65:
                    deferred[m.entity] = now + 1.5
            else:
                wrong_since = None
            if not s.aligned(m, card):
                stable = None
                if s.aimed != m.entity and now >= next_input:
                    self.inputs.turn(*m.move())
                    next_input = now + 0.085
                continue
            if m.rarity and f.local_rarities.get(m.entity, m.rarity) != m.rarity:
                stable = None
                continue
            token = (s.hero, s.aimed, m.pet, m.rarity, m.obj, m.group, m.slot, card)
            if stable is None or stable[0] != token or not 0 < s.ms - stable[1] <= 150:
                stable = (token, s.ms)
                continue
            self.driver.guard()
            self.throw()
            waiting_since = None
            self.log(f"投出{rules.NAMES[card]}的星结卡 · 目标 #{m.entity} · 预计 {s.chance:.1f}%")
            self.pending_throws[m.entity] = Throw(m, card, now)
            target_id = 0
            stable = None
