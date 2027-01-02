"""Dynamic overworld chest data and standalone system route."""

import json
import math
from contextlib import nullcontext
from recovery import clock as time, wait_data
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path

import win32con as vk

import airpath
import catch_rules
import rotation
import route_preview
from userdata import DEFAULT_STRICT_HEIGHT
import safe_route
import sharing
import sweep
import terrain_routes
from aiming import Aim, MimicTargets, yaw_error
from boss_avoid import contains, crosses, zones_for
from bridge import Endpoint
from chest_navigation import ChestNavigation
from fixed_sweep import FixedController, FixedTravel, landing_radius, LAND_HEIGHT, MIMIC_INNER_RADIUS, landing_preview, remember_station
from following import PLUNGE_HEIGHT, XYZ
from model import BOSSES, DATA, RARITIES, WORLDS, Spot, transfer_nodes
from travel import (
    ChestFlightStalled,
    DailyReplay,
    DepartureBlocked,
    SectionBlocked,
    FlightMotion,
    ReplanFlight,
    MOVE_DIRECTIONS,
    MountUnavailable,
    RetrySegment,
    OpenerFailed,
    Travel,
    flight_feet,
    flight_keys,
    recovery_node,
    short_ground_leg,
    toward,
)

TARGET_KINDS = frozenset(("ChestSilver", "ChestEnemies"))
# Older receipt files and the static map can contain retired chest kinds.
NAMES = {
    "Chest": "野生宝箱",
    "ChestWooden": "木宝箱",
    "ChestSilver": "日常宝箱",
    "ChestIron": "铁宝箱",
    "ChestGold": "金宝箱",
    "ChestEnemies": "宝箱怪",
}


@dataclass(frozen=True)
class Chest:
    world: int
    id: int
    kind: str
    x: float
    y: float
    z: float
    rarity: int | None = field(default=None, compare=False)

    @property
    def point(self):
        return Spot(self.world, 0, NAMES[self.kind], self.kind, self.id, self.x, self.y, self.z)

    def distance(self, f):
        return math.hypot(self.x - f.x, self.z - f.z)


@dataclass
class Sample:
    ms: int
    ready: int
    active: dict[int, Chest]
    complete: set[int]
    remote: dict[int, Chest] | None = None
    floor: bool | None = None
    collected: dict | None = None
    selected: int = -1
    choices: tuple[int, ...] = ()


def decode(line, f, *, kinds=TARGET_KINDS, factory=Chest):
    local, _, other = line.strip().partition("|")
    header, *rows = local.split(";")
    world, hero, ms, ready, *ground = map(int, header.split(","))
    if world != f.world or hero != f.current or f.motion_ms is None or abs(ms - f.motion_ms) > 350:
        raise ValueError("宝箱与角色数据未同步")
    collected = {}
    active, complete = parse_boxes(world, rows, collected, kinds, factory)
    remote = None
    if other:
        origin, *rows = other.split(";")
        if int(origin) in WORLDS and int(origin) != world:
            remote, _ = parse_boxes(int(origin), rows, collected, kinds, factory)
    selected = -1
    choices = ()
    if len(ground) > 1:
        selected, choices = ground[1], tuple(ground[2:])
        if not 0 <= selected < len(choices) or choices[selected] != ready:
            selected, choices, ready = -1, (), 0
    return Sample(
        ms, ready, active, complete, remote, ground[0] == 1 if ground and ground[0] >= 0 else None,
        collected, selected, choices,
    )


def parse_boxes(world, rows, collected=None, kinds=TARGET_KINDS, factory=Chest):
    active, complete = {}, set()
    for row in rows:
        ident, kind, x, y, z, status, *extra = row.split(",")
        if extra and (kind != "ChestEnemies" or factory is not Chest or len(extra) != 1
                      or not -1 <= int(extra[0]) < len(RARITIES)):
            raise ValueError("宝箱稀有度数据无效")
        ident = int(ident)
        if kind not in kinds or ident <= 0:
            continue
        if status == "0":
            complete.add(ident)
        if status == "1" or (status == "0" and collected is not None):
            box = factory(world, ident, kind, float(x), float(y), float(z))
            if extra and int(extra[0]) >= 0:
                box = replace(box, rarity=int(extra[0]))
            if all(math.isfinite(v) for v in (box.x, box.y, box.z)):
                if status == "1":
                    active[ident] = box
                else:
                    collected[world, ident] = box
    return active, complete


class ChestFeed(Endpoint):
    channel = "chest"

    def __enter__(self):
        self.subscribe(self.channel)
        return self

    def __exit__(self, *_):
        self.close()
        self.file.with_suffix(".route.json").unlink(missing_ok=True)

    def sample(self, f):
        try:
            if 0 <= time.time() - self.file.stat().st_mtime < 0.4:
                sample = decode(self.file.read_text("utf-8-sig"), f)
                rarities = tuple((b.world, b.id, b.rarity) for boxes in (sample.active, sample.remote)
                                 for b in (boxes or {}).values() if b.kind == "ChestEnemies")
                signature = (date.today(), f.world, sample.active, sample.remote, sample.collected, rarities)
                if signature != getattr(self, "_overview", None):
                    self._overview = signature
                    try:
                        import sharing

                        boxes = {f.world: sample.active}
                        if sample.remote is not None:
                            boxes[101 if f.world == 100 else 100] = sample.remote
                        sharing.write_json(DATA / "chest-overview.json", {
                            "day": date.today().isoformat(),
                            "claimed": [vars(b) for b in (sample.collected or {}).values()],
                            "maps": {w: [vars(b) for b in active.values()] for w, active in boxes.items()},
                        })
                    except OSError:
                        pass
                return sample
        except (OSError, ValueError):
            pass
        return None


def exploring(f):
    return (
        f.mode == "play"
        and f.top_page == "pageMainCity"
        and f.mount >= 0
        and f.in_battle is False
        and not f.capture_active
        and not f.break_ready
        and not f.locked
    )


def approach_zones(goal):
    return zones_for(goal.world)


def plan(active, nodes, avoid, origin=None):
    if avoid:
        active = remaining(active, {})
    return sweep.plan(
        origin,
        [active[key].point for key in sorted(active)],
        initial=origin is None,
        preview_nodes={k: n for k, n in nodes.items() if getattr(n, "unlocked", None) is not False and n.y is not None},
        overhead=0.0,
        destination_zones=approach_zones if avoid else None,
    )


class Daily:
    """Write a confirmed pickup immediately, independently of sweep completion."""

    def __init__(self, folder=DATA / "routes" / "chests", today=date.today):
        self.folder = Path(folder)
        self.today = today

    def path(self):
        return self.folder / (self.today().isoformat() + ".json")

    def finished(self):
        return self.path().with_suffix(".done").is_file()

    def set_finished(self, done):
        flag = self.path().with_suffix(".done")
        if done:
            flag.parent.mkdir(parents=True, exist_ok=True)
            flag.touch(exist_ok=True)
        else:
            flag.unlink(missing_ok=True)

    def read(self):
        return {k: b for k, b in self._read_all().items() if b.kind in TARGET_KINDS}

    def _read_all(self):
        try:
            data = json.loads(self.path().read_text("utf8"))
            saved = [Chest(*row) for row in data]
            if not all(
                b.world in WORLDS
                and b.kind in NAMES
                and type(b.id) is int
                and all(math.isfinite(v) for v in (b.x, b.y, b.z))
                for b in saved
            ):
                raise ValueError()
            return {(b.world, b.id): b for b in saved}
        except FileNotFoundError:
            return {}
        except (ValueError, TypeError) as exc:
            raise ValueError("无法读取今日宝箱记录，已保留原文件") from exc

    def mark(self, box):
        if box.kind not in TARGET_KINDS:
            return
        path = self.path()
        saved = self._read_all()
        if saved.get((box.world, box.id)) == box:
            return
        saved[box.world, box.id] = box
        self._save(path, saved)

    def reconcile(self, world, sample):
        """Recover late receipts from the current map, never from absence alone."""
        if not sample.collected:
            return 0
        path = self.path()
        saved = self._read_all()
        missing = {
            key: box for key, box in sample.collected.items()
            if box.kind in TARGET_KINDS and key == (world, box.id) and box.world == world and box.id > 0
            and box.id in sample.complete and box.id not in sample.active and key not in saved
        }
        if missing and path == self.path():
            self._save(path, {**saved, **missing})
            return len(missing)
        return 0

    @staticmethod
    def _save(path, saved):
        path.parent.mkdir(exist_ok=True, parents=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps([[b.world, b.id, b.kind, b.x, b.y, b.z] for b in saved.values()]), "utf8"
        )
        tmp.replace(path)


def in_boss_zone(box):
    return any(contains(box, zone) for zone in zones_for(box.world))


def remaining(active, history):
    return {i: b for i, b in active.items()
            if b.kind in TARGET_KINDS and (b.world, i) not in history
            and not in_boss_zone(b)}


def route_layout(world, boxes, nodes, avoid, *, frozen=None):
    """Resolve the same ordered legs for the chart, cross-map entry and pickup."""
    return plan(boxes, nodes, avoid), None


def freeze_layout(world, boxes, legs, origin):
    return {
        "selected": "system",
        "start": [origin.x, origin.y, origin.z] if origin else None,
        "boxes": [[world, b.id, b.kind, b.x, b.y, b.z] for b in boxes.values()],
        "legs": [[leg.spot.line, leg.node] for leg in legs],
    }


def visit_numbers(legs):
    """Numbers belong to this map's ordered pickups, never to catalogue pins."""
    return {leg.spot.line: i for i, leg in enumerate(legs, 1)}


def pending_legs(legs, pending):
    """Keep the section's transfer, never a claimed chest as a waypoint."""
    node = None
    for leg in legs:
        if leg.node is not None:
            node = leg.node
        if leg.spot.line in pending:
            yield replace(leg, node=node)
            node = None


def legs_for(world, active, history, avoid):
    import daily_chests
    if daily_chests.supports(world, transfer_nodes(world)):
        return daily_chests.Board(world, remaining(active, history), history, avoid=avoid).route(avoid)
    boxes = {b.id: b for b in history.values() if b.world == world}
    boxes.update(active)
    legs, _ = route_layout(world, boxes, transfer_nodes(world), avoid)
    return list(pending_legs(legs, remaining(active, history)))


SIDE_RADIUS = 5.0
PICKUP_RADIUS = 2.1
PICKUP_KEY_RANGE = 10.0
PICKUP_KEY_HEIGHT = terrain_routes.CHEST_KEY_HEIGHT
PICKUP_INTERVAL_MS = 800
PICKUP_ATTEMPTS = 8
PICKUP_RECEIPT_MS = 500
SCROLL_INTERVAL_MS = 250
PICKUP_FORWARD_SECONDS = 0.5


def beside(box, f, radius):
    distance = box.distance(f)
    dx, dz = ((f.x - box.x) / distance, (f.z - box.z) / distance) if distance else (1, 0)
    return replace(box, x=box.x + radius * dx, z=box.z + radius * dz)


def in_key_range(box, frame):
    if getattr(frame, "mount_feet", None):
        frame = flight_feet(frame)
    return box.distance(frame) <= PICKUP_KEY_RANGE and abs(frame.y - box.y) <= PICKUP_KEY_HEIGHT


class PickupMotion(FlightMotion):
    """Detect forward run-on even if the mount slides around the chest."""

    steady_forward = False

    def observe(self, f, now, *, released=False, max_interval=0.26):
        self.steady_forward = False
        previous = self.previous
        super().observe(f, now, released=released, max_interval=max_interval)
        if not released or not previous or not f.forward or self.horizontal < 4:
            self.anchor = f
            self.samples = 0
            return
        # A sloping wall or turn can disturb one velocity sample. Compare
        # the whole displacement with the camera heading and the last speed.
        # A stationary frame, reversal or data gap always ends the window.
        last = previous[0]
        dx, dz = f.x - last.x, f.z - last.z
        dt = (f.motion_ms - last.motion_ms) / 1000
        fx, _, fz = f.forward
        if (not 0.025 <= dt <= max_interval or dx*fx + dz*fz < 2.0*dt
                or math.hypot(dx, dz) < 4.0*dt):
            self.anchor = f
            self.samples = 0
            return
        self.samples += 1
        elapsed = (f.motion_ms - self.anchor.motion_ms) / 1000
        if self.samples < 2 or elapsed < 0.30:
            return
        x, z = f.x - self.anchor.x, f.z - self.anchor.z
        distance = math.hypot(x, z)
        speed = distance / elapsed
        # At cruise speed the mount travels another two metres during a
        # normal coast window. Act sooner only on three aligned, sustained
        # samples, never on a single long interval or a slowing mount.
        self.steady_forward = (self.samples >= 3 and speed >= 8.5
                               and x*fx + z*fz >= 0.94 * distance
                               and dx*fx + dz*fz >= 0.94 * speed * dt)
        if elapsed < 0.45:
            return
        if (speed >= 5 and x*fx + z*fz >= 0.82 * distance
                and math.hypot(dx, dz) >= 0.8 * speed * dt):
            self.free_flight = max(self.free_flight, elapsed)


@dataclass
class PickupInput:
    press_limit = PICKUP_ATTEMPTS
    height = LAND_HEIGHT
    box: Chest
    number: int
    last_press: int | None = None
    presses: int = 0
    last_scroll: int | None = None
    last_menu: tuple = ()
    scroll_attempts: int = 0
    stop: XYZ | None = None

    prompt_lost: bool = False
    short_steps: int = 0
    approach_sample: tuple | None = None

    dismount_ms: int | None = None
    brake_ms: int | None = None
    settle_until: int = 0
    corrections: int = 0
    hover: tuple | None = None
    mimic: MimicTargets | None = None
    tried_angles: set = field(default_factory=set)
    tried_perches: list[XYZ] = field(default_factory=list)
    slid: bool = False
    landing_until: float | None = None
    surveys: int = 0
    beside: bool = False
    walk_silver: bool = False
    capture: dict = field(default_factory=dict)
    press_seq: int = -1

    def observe(self, sample):
        if self.capture and self.last_press is None:
            fresh = sample.active.get(self.box.id)
            if fresh == self.box and fresh.rarity is not None:
                self.box = fresh
        if (self.last_press is not None and sample.ms > self.last_press
                and sample.ready != self.box.id and self.box.id not in sample.choices
                and sample.ready >= 0 and sample.active.get(self.box.id) == self.box):
            self.prompt_lost = True

    @property
    def radius(self):
        return landing_radius(self.box)

    @property
    def wants_capture(self):
        return (bool(self.capture) and self.box.kind == "ChestEnemies"
                and (self.box.rarity is None or (catch_rules.MIMIC, self.box.rarity) in self.capture))

    @property
    def awaiting_mimic(self):
        return self.wants_capture and self.mimic is not None and not self.mimic.cleared

    def spawned(self, frame):
        if (frame.seq <= self.press_seq or frame.world != self.box.world or not frame.scanned
                or frame.mode != "play" or frame.top_page != "pageMainCity"):
            return None
        for entity, (owner, group, slot) in frame.foes.items():
            mob = frame.monsters.get(entity)
            if (owner == self.box.id and group > 0 and slot >= 0 and mob and mob.pet == catch_rules.MIMIC
                    and frame.enemy_hp.get(entity) != 0 and frame.target_hp != (entity, 0)
                    and frame.local_rarities.get(entity) in range(len(RARITIES))):
                return entity
        return None

    def capture_spawn(self, mover, frame=None):
        """A receipt or aggro may arrive first. Neither identifies the actor."""
        from catching import capture_mimic

        mover.keys()
        driver = mover.d
        if frame is None or not self.spawned(frame):
            frame = driver.wait(self.spawned, after=self.press_seq, timeout=4,
                                msg=f"{self.label} · 未能核实宝箱怪归属和稀有度，暂停以保护目标")
        entity = self.spawned(frame)
        rarity = frame.local_rarities[entity]
        key = (catch_rules.MIMIC, rarity)
        if key not in self.capture:
            mover.log(f"{self.label} · 开箱后确认为{RARITIES[rarity]}，未选择此稀有度，沿用战斗方案")
            self.capture = {}
            return frame
        if not frame.mounted:
            raise RuntimeError(f"{self.label} · 骑乘已中断，暂停以保护宝箱怪")
        mover.log(f"{self.label} · 已确认{RARITIES[rarity]}宝箱怪 #{entity}，保持骑乘捕捉")
        capture_mimic(driver, self.box, frame, entity, {key: self.capture[key]}, mover.log)
        self.mimic.cleared = True
        return driver.wait(lambda f: f.world == self.box.world and f.mode == "play"
                           and f.top_page == "pageMainCity", after=frame.seq)

    @property
    def on_foot(self):
        return (self.box.kind == "ChestEnemies" and not self.wants_capture) or self.walk_silver

    def can_land(self, frame, sample, *, verified=None):
        if (not self.on_foot or not frame.mounted or frame.world != self.box.world
                or self.box.id in sample.complete or sample.active.get(self.box.id) != self.box):
            return False
        foot = flight_feet(frame)
        gap = self.box.distance(foot)
        if self.beside and verified is not None and self.box.kind == "ChestEnemies":
            return (1.2 <= gap <= 3.5 and -3 <= foot.y - self.box.y <= 7
                    and bool(frame.mount_feet) and verified.distance(XYZ(*frame.mount_feet)) <= .12)
        if self.walk_silver and gap < .8:
            return False
        return (gap <= self.radius and 0 <= foot.y - self.box.y <= self.height
                and not self.inside_mimic_core(gap))

    def inside_mimic_core(self, gap):
        return self.on_foot and self.box.kind == "ChestEnemies" and gap <= MIMIC_INNER_RADIUS + 1e-9

    def settled_for_landing(self, frame, sample):
        # Braking can carry the rider across the whole annulus before T takes effect.
        foot = flight_feet(frame)
        stamp = frame.motion_ms if frame.motion_ms is not None else sample.ms
        if (frame.mount_speed or 0) > .5:
            self.hover = None
            return False
        if self.hover is not None:
            since, x, z = self.hover
            if 0 <= stamp - since <= 600 and math.hypot(foot.x-x, foot.z-z) <= .15:
                return stamp - since >= 180
        self.hover = stamp, foot.x, foot.z
        return False

    def land(self, mover, frame, sample):
        if not frame.foot_sweep and self.landing_until is None:
            return self.approach_landing(mover, frame, sample)
        mover.stop_motion(frame)
        if self.landing_until is None:
            self.landing_until = time.monotonic() + 20

        def watch(f):
            if time.monotonic() >= self.landing_until:
                raise RetrySegment(f"{self.label} · 寻找安全落点超时")
            if (not f.foot_sweep or not f.mounted or not f.mount_feet or f.world != self.box.world or not exploring(f)
                    or f.swimming or f.in_battle):
                raise RetrySegment(f"{self.label} · 接近落点时骑乘或场景状态变化")

        watch(frame)
        if not self.settled_for_landing(frame, sample):
            return mover.d.wait(after=frame.seq, timeout=.5, msg="等待坐骑停稳时位置没有更新")
        self.surveys += 1
        if self.surveys > 5:
            raise RetrySegment(f"{self.label} · 多次复查仍无法安全降落")
        mover.pickup_motion = None
        previous, capture = mover.retry_watch, mover.capture_check
        mover.retry_watch, mover.capture_check = watch, None
        try:
            frame, verified = mover.pickup_perch(frame, self, self.can_land(frame, sample))
        except airpath.QueryError as exc:
            if exc.code in ("unloaded", "moved", "timeout") and self.surveys < 3:
                self.hover = None
                return getattr(exc, "frame", frame)
            raise RetrySegment(f"{self.label} · 降落地形查询失败 · {exc.code}") from exc
        finally:
            mover.retry_watch, mover.capture_check = previous, capture
            mover.keys()
        watch(frame)
        if verified is None:
            self.hover = None
            return frame
        fresh = mover.pickup_feed.sample(frame)
        if not fresh or not self.can_land(frame, fresh, verified=verified) or (frame.mount_speed or 0) > .5:
            return frame
        return self.approach_landing(mover, frame, fresh, verified=verified)

    def approach_landing(self, mover, frame, sample, *, verified=None):
        """Only correct outside the landing cylinder. Recheck on each new frame."""
        mover.stop_motion(frame)
        foot = flight_feet(frame)
        gap = self.box.distance(foot)
        height = foot.y - self.box.y
        mimic = self.box.kind == "ChestEnemies"
        if self.can_land(frame, sample, verified=verified):
            if verified is None and mimic and (sample.ms < self.settle_until or not self.settled_for_landing(frame, sample)):
                return mover.d.wait(after=frame.seq, timeout=.5, msg="等待宝箱怪上方坐骑停稳时位置没有更新")
            mover.log(f"{self.label} · 下坐骑 · 水平 {gap:.2f} 米，高差 {height:+.2f} 米")
            self.dismount_ms = sample.ms
            f = mover.dismount(arrival=frame, only_if=lambda a: (
                exploring(a) and self.can_land(a, sample, verified=verified)
                and (not mimic or (a.mount_speed or 0) <= .5)
                and (verified is None or (a.mount_feet and (a.mount_speed or 0) <= .5
                     and verified.distance(XYZ(*a.mount_feet)) <= .12))))
            if f.motion_ms is not None:
                self.dismount_ms = max(self.dismount_ms, f.motion_ms-1)
            return f
        self.hover = None
        if self.brake_ms is None:
            self.brake_ms = sample.ms
        if (frame.mount_speed or 0) > 2 and sample.ms - self.brake_ms < 650:
            self.settle_until = sample.ms + 60
        if sample.ms >= self.settle_until:
            if not frame.mount_feet or not frame.forward or gap > 12 or self.corrections >= 20:
                raise RetrySegment(f"{self.label} · 未能进入下坐骑范围")
            self.corrections += 1
            if height < 0:
                keys, duration = {vk.VK_SPACE}, .115
            elif self.inside_mimic_core(gap):
                # Aim for the middle of the ring, even directly over the centre.
                side = beside(self.box, foot, (MIMIC_INNER_RADIUS + self.radius) / 2)
                keys, duration = toward(foot, side), .08 + .065 * (MIMIC_INNER_RADIUS - gap)
                mover.log(f"{self.label} · 距中心 {gap:.2f} 米，保持骑乘向外挪动")
            elif gap <= self.radius:
                keys, duration = {vk.VK_CONTROL}, .115
            else:
                remaining = gap - (MIMIC_INNER_RADIUS + self.radius) / 2 if mimic else gap
                keys, duration = toward(foot, self.box), min(.32, .085 + remaining*.044)
            try:
                mover.keys(keys)
                mover.d.pause(duration)
            finally:
                mover.keys()
                mover.used_forward = False
            self.settle_until = sample.ms + 480
        return mover.d.wait(after=frame.seq, timeout=.5, msg="下坐骑前角色位置没有更新")

    def ready_on_foot(self, frame, sample):
        return (frame.mount == 0 and frame.grounded is True and not frame.swimming
                and (self.dismount_ms is None or sample.ms > self.dismount_ms))

    def press(self, mover, sample, frame=None):
        if frame is None or not exploring(frame) or frame.world != self.box.world:
            return
        self.observe(sample)
        if self.on_foot:
            if not self.ready_on_foot(frame, sample):
                return
        elif not frame.mounted:
            return
        target = self.box.id
        if sample.active.get(target) != self.box or target in sample.complete:
            return
        # A newly reacquired prompt has its own short window. Keep the
        # ordinary repeat delay for a continuously visible selection.
        interval = 160 if self.prompt_lost else PICKUP_INTERVAL_MS
        if ((self.press_limit is not None and self.presses >= self.press_limit)
                or (self.last_press is not None and sample.ms - self.last_press < interval)):
            return
        menu = (sample.choices, sample.selected)
        if self.last_scroll is not None and sample.ready != target:
            # A delayed UI refresh must not cause a second notch or an early F.
            wait = 700 if menu == self.last_menu else SCROLL_INTERVAL_MS
            if sample.ms - self.last_scroll < wait:
                return
        if sample.ready != target:
            if target not in sample.choices or not 0 <= sample.selected < len(sample.choices):
                return
            if menu != self.last_menu:
                self.scroll_attempts = 0
            if self.scroll_attempts >= 6:
                return
            index = sample.choices.index(target)
            mover.d.scroll_interaction(-1 if index > sample.selected else 1)
            self.scroll_attempts += 1
            self.last_scroll = sample.ms
            self.last_menu = menu
            mover.log(f"{self.label} · 滚轮选择交互项 {sample.selected + 1} → {index + 1}")
            return
        # A prompt can end replay before Travel.report() runs. Keep checking
        # the actual motion after key-up, including while F is being confirmed.
        if (frame.mount == 6 and mover.used_forward
                and mover.pickup_motion is None):
            mover.pickup_motion = PickupMotion()
            mover.pickup_motion.observe(frame, time.monotonic())
        mover.d.key(ord("F"))
        self.press_seq = frame.seq
        if self.box.kind == "ChestEnemies" and self.mimic is None:
            self.mimic = MimicTargets(self.box)
            if self.wants_capture:
                name = "稀有度待同步" if self.box.rarity is None else RARITIES[self.box.rarity]
                mover.log(f"{self.label} · {name}，保持骑乘等待宝箱怪现身")
        self.prompt_lost = False
        self.last_press = sample.ms
        self.presses += 1
        action = "已选中目标并按 F" if self.presses == 1 else f"仍选中同一目标，补按 F 第 {self.presses - 1} 次"
        mover.log(f"{self.label} · {action} · 等待领取确认")

    @property
    def label(self):
        return f"宝箱 #{self.number}"


class PickupStalled(RetrySegment):
    """Local on-foot repairs failed. Re-enter the leg once from a transfer."""


class PickupWalk:
    """Face the live target and walk straight to it, checking the prompt between taps."""

    def __init__(self, pickup):
        self.pickup = pickup
        self.aim = Aim()
        self.started = None
        self.next_step = 0.
        self.steps = 0
        self.nest_anchor = None
        self.jumped = False

    def check_timeout(self, now):
        if self.started is None:
            self.started = now
        elif now - self.started >= 12:
            raise PickupStalled(f"{self.pickup.label} · 步行交互超过 12 秒，未确认领取")

    def interrupt(self):
        self.nest_anchor = None

    def step(self, mover, f, sample):
        mover.keys()
        box = self.pickup.box
        if (not sample or not exploring(f) or f.world != box.world
                or not f.forward or f.walk_enabled is False or f.network_tip or f.network_wait or not self.pickup.ready_on_foot(f, sample)
                or sample.active.get(box.id) != box or box.id in sample.complete
                or sample.ready == box.id or box.id in sample.choices):
            self.nest_anchor = None
            return
        now = time.monotonic()
        self.check_timeout(now)
        # A nest may stop the hero without blocking the camera. Only count
        # fresh positions after a real W tap, never the turn or an F animation.
        watch_nest = box.kind.startswith("Egg") and not self.jumped and self.pickup.last_press is None
        jump = False
        if watch_nest and self.nest_anchor is not None:
            since, seq, x, y, z = self.nest_anchor
            if math.hypot(f.x-x, f.z-z) >= .15 or abs(f.y-y) >= .3:
                self.nest_anchor = None
            elif f.seq != seq and now - since >= 2:
                jump = True
        if now < self.next_step and not jump:
            return
        gap = box.distance(f)
        # At the exact centre there is no bearing. A single short W gives
        # the next frame a direction, even if the hero landed on the object.
        if gap > .05 and not self.aim.align_point(f, box, mover.d.turn, lambda *_: None):
            self.nest_anchor = None
            return
        if not self.steps:
            mover.log(f"{self.pickup.label} · 按 W 靠近目标，等待交互提示 · 水平 {gap:.2f} 米")
        self.steps += 1
        try:
            mover.keys({ord("W")})
            if jump:
                self.jumped = True
                self.nest_anchor = None
                mover.log(f"{self.pickup.label} · 靠近时连续 2 秒未移动，向前跳一次越过鸟巢")
                mover.keys({ord("W"), vk.VK_SPACE})
            elif watch_nest and self.nest_anchor is None:
                self.nest_anchor = time.monotonic(), f.seq, f.x, f.y, f.z
            duration = .07 if gap <= 1.2 else .11 if gap <= 2.5 else .15
            mover.d.pause(.12 if jump else duration)
        finally:
            mover.keys()
        # Allow time for the selection feed to catch up, particularly at the lid.
        self.next_step = time.monotonic() + (.3 if jump or gap <= 1.2 else .12)


class PickupReached(Exception):
    """Hand off to the pickup loop without flying back to the map pin."""

    def __init__(self, frame):
        super().__init__()
        self.frame = frame


class ChestTravel(FixedController, ChestNavigation):
    """Suspend movement and pickup until the party is back out of combat."""

    leg_goal = None
    pickup_motion = None
    retry_watch = None
    _intercepted = None
    _approaching = False

    def _prompt_tick(self, frame):
        # The interaction feed is faster than the 10 Hz position feed.
        # Only a live selection can interrupt a wait, never a stale pose.
        pickup = self.pickup
        if (not pickup or not exploring(frame) or frame.world != pickup.box.world
                or frame.mounted and frame.foot_sweep and pickup.on_foot
                or not frame.mounted and pickup.dismount_ms is None):
            return False
        sample = self.pickup_feed.sample(frame)
        if not sample or sample.active.get(pickup.box.id) != pickup.box:
            return False
        pickup.observe(sample)
        if sample.ready != pickup.box.id and pickup.box.id not in sample.choices:
            return False
        self.keys()
        if pickup.on_foot and frame.mounted:
            # The prompt can vanish before the next movement frame.
            if self.retry_watch:
                raise PickupReached(frame)
            if self._approaching:
                self._intercepted = pickup
            return self._approaching
        before = pickup.presses, pickup.last_scroll
        pickup.press(self, sample, frame)
        if before == (pickup.presses, pickup.last_scroll):
            return False
        if self.retry_watch:
            raise PickupReached(frame)
        if self._approaching:
            self._intercepted = pickup
        return True

    @staticmethod
    def _pickup_pitch(f):
        x, y, z = f.forward
        return math.degrees(math.atan2(y, math.hypot(x, z)))

    def _level_pickup(self, f):
        # Backing up with a steep downward camera lifts the rider. Level
        # pitch only, keeping the bearing used for camera-relative keys.
        gain = .11
        for _ in range(3):
            before = self._pickup_pitch(f)
            if abs(before) <= 6:
                break
            move = round(max(-225, min(225, .87*before/gain)))
            self.d.turn(0, move)
            for _ in range(2):
                f = self.next(f)
                if abs(self._pickup_pitch(f)-before) >= 1:
                    break
            measured = (before-self._pickup_pitch(f))/move
            if .035 <= measured <= .32:
                gain = measured
            elif abs(self._pickup_pitch(f)-before) < 1:
                break
        return f

    def _descend_to_box(self, f, box):
        # Keep Ctrl down across position updates. retry_watch and the faster
        # interaction feed can release it and press F on any intervening tick.
        y = best = f.mount_feet[1]
        progress = time.monotonic()
        stamp = last = f.motion_ms
        while True:
            f = self.next(f)
            foot = flight_feet(f)
            now = time.monotonic()
            dt = ((f.motion_ms or 0)-(last or 0))/1000
            speed = max(0.,(y-foot.y)/dt) if .035 <= dt <= .25 else 0.
            last,y = f.motion_ms,foot.y
            # Release early only for downward momentum. If the rider stops
            # above this band, the next fresh measurement resumes descent.
            if f.mount_floor or y-box.y <= .48+min(1.25,.18*speed):
                return f
            if y < best-.12:
                progress,best,stamp = now,y,last
            if (now-progress >= .65 or last is not None and stamp is not None and last-stamp >= 650
                    or dt<=0 or dt>.25 or box.distance(foot)>5.8):
                return f

    def _hold_to_chest(self, f, pickup):
        """One continuous W hold with live yaw feedback and prompt preemption."""
        box = pickup.box
        foot = flight_feet(f)
        gap = best = box.distance(foot)
        if abs(yaw_error(foot,box)) > 15:
            return f,False
        self.log(f"{pickup.label} · 镜头跟随目标，按住 W 靠近 · 水平 {gap:.2f} m")
        progress = time.monotonic()
        braking = False
        try:
            self.keys({ord("W")})
            for _ in range(28):
                f = self.next(f)
                foot = flight_feet(f)
                remaining = box.distance(foot)
                error = yaw_error(foot,box)
                if remaining < best-.12:
                    best,progress = remaining,time.monotonic()
                if (remaining < .22 or abs(error)>65 or remaining>best+.48
                        or time.monotonic()-progress>.8 or foot.y-box.y>4.5):
                    break
                if abs(error)>3:
                    self.d.turn(round(max(-220,min(220,7*error))),0)
            braking = True
        except PickupReached as reached:
            f = reached.frame
            braking = True
            raise
        finally:
            # watch() releases W before F. The extra tap belongs to this
            # hold only and must never be sent after Esc or a focus error.
            if braking and f.mounted and exploring(f) and f.world == box.world:
                self.cancel_auto_flight()
            else:
                self.keys()
        for _ in range(3):
            f = self.next(f)
        return f,gap-box.distance(flight_feet(f))>=.18

    def _pickup_step(self, f, pickup, keys, end, label):
        box = pickup.box
        start = XYZ(*f.mount_feet)
        gap = box.distance(start)
        vertical = label in ("下降", "上升")
        height = start.y-box.y
        span = start.flat(end)
        # The chest itself and the platform can overlap the turn envelope.
        # At the interaction point use actual displacement and game input.
        limit = min(.38, .15 + .045*gap + .065*pickup.short_steps)
        goal = min(span, .65 + .25*pickup.short_steps)
        if label == "W":
            return self._hold_to_chest(f,pickup)
        action = "按住 Ctrl 下降" if label=="下降" else f"微调 {label}"
        self.log(f"{pickup.label} · {action} · 水平 {gap:.2f} m，高差 {height:+.2f} m")
        started = time.monotonic()
        initial_ms = f.motion_ms
        try:
            self.keys(keys)
            if vertical:
                if height > 0:
                    f = self._descend_to_box(f,box)
                else:
                    self.d.pause(.055 if height < -1.8 else .035)
            else:
                for _ in range(6):
                    f = self.next(f)
                    now = XYZ(*f.mount_feet)
                    elapsed = time.monotonic()-started
                    if f.motion_ms is not None and initial_ms is not None:
                        elapsed = max(elapsed,(f.motion_ms-initial_ms)/1000)
                    progress = gap-box.distance(now)
                    if (elapsed >= limit or start.flat(now) >= span
                            or abs(now.y-start.y) > .55 or progress < -.35
                            or (progress >= goal and (elapsed >= .14 or progress >= 1.))
                            or (gap > .75 and box.distance(now) < .6)):
                        break
        finally:
            self.keys()
        for _ in range(4):
            f = self.next(f)
        settled = XYZ(*f.mount_feet)
        if vertical:
            # Only movement in the requested direction counts.
            change = (settled.y-start.y)*(1 if height < 0 else -1)
            return f,change > .09
        gain = gap-box.distance(settled)
        # At the centre a small lateral search can expose the interaction.
        moved = gain >= .18 if gap > .75 else start.flat(settled) >= .18
        pickup.short_steps = 0 if moved else min(3,pickup.short_steps+1)
        self.log(f"{pickup.label} · 水平靠近 {gain:+.2f} m · 高度变化 {settled.y-start.y:+.2f} m")
        return f,moved

    def retry_pickup(self, f, pickup, feed, zones, attempt):
        """Leave the lid, then reacquire this exact interaction on the way in."""
        box=pickup.box
        self.pickup=pickup
        self.zones=zones
        self.keys()
        self.pickup_motion=None
        latest=f
        returning=False
        # A vertical exit over a lid plus a slow return took 9.4 s in flight.
        # Give the return its own budget, even if the climb took several seconds.
        deadline = 0.
        def watch(frame):
            nonlocal latest
            latest=frame
            if (not exploring(frame) or frame.world!=box.world or not frame.mounted
                    or not frame.mount_feet or frame.swimming or time.monotonic()>deadline):
                raise PickupReached(frame)
            sample=feed.sample(frame)
            if sample and returning:
                pickup.observe(sample)
            if (sample and returning and getattr(self,"fixed_pickup",False) is True
                    and (sample.ready==box.id or box.id in sample.choices)):
                self.keys()
                pickup.press(self,sample,frame)
                raise PickupReached(frame)
            if (not sample or box.id in sample.complete or sample.active.get(box.id)!=box
                    or returning and (box.id==sample.ready or box.id in sample.choices)):
                raise PickupReached(frame)
        self.retry_watch=watch
        try:
            if getattr(self, "fixed_pickup", False) is True:
                # Keep the live prompt watcher active during every probe and
                # every settling frame. Reorient at rest before a longer return.
                deadline = time.monotonic() + 2.
                returning = True
                watch(f)
                for _ in range(4):
                    if (f.mount_speed or 0.) <= 1.:
                        break
                    f = self.next(f)
                if f.forward and abs(self._pickup_pitch(f)) > 6:
                    f = self._level_pickup(f)
                # Use the live foot bearing before holding W, even nearby.
                if f.forward and box.distance(flight_feet(f)) > .45:
                    aim = Aim()
                    for _ in range(4):
                        foot = flight_feet(f)
                        if box.distance(foot) <= .45 or aim.align_point(foot,box,self.d.turn,self.log):
                            break
                        f = self.next(f)
                start = XYZ(*f.mount_feet)
                dy, distance = start.y-box.y, box.distance(start)
                candidates = []
                # A level approach needs no lift when the rider is just
                # below the pin. Check the settled trend before a Y input.
                low = dy < -1.
                high = dy > .90 and not f.mount_floor
                if low or high:
                    f = self.next(f)
                    current = XYZ(*f.mount_feet)
                    trend = current.y-start.y
                    start = current
                    dy, distance = start.y-box.y, box.distance(start)
                    low = low and dy < -1. and trend < .12
                    high = high and dy > .90 and trend > -.12 and not f.mount_floor
                if high or low:
                    sign = -1 if high else 1
                    key = vk.VK_CONTROL if sign < 0 else vk.VK_SPACE
                    candidates.append(({key}, XYZ(start.x,start.y+.55*sign,start.z),
                                       "下降" if sign < 0 else "上升"))
                if f.forward and abs(self._pickup_pitch(f)) <= 10:
                    if distance > .45:
                        candidates.append(({ord("W")},XYZ(box.x,start.y,box.z),"W"))
                    elif not candidates:
                        # No bearing at the centre. Uncover the interaction
                        # with a small offset before facing the chest again.
                        direction = "D" if attempt%2 else "A"
                        sign = 1 if direction=="D" else -1
                        end = XYZ(start.x+.55*sign*f.forward[2],start.y,start.z-.55*sign*f.forward[0])
                        candidates.append(({ord(direction)},end,direction))
                if not candidates:
                    return f,False
                if len(candidates)>1 and (attempt%2==0 or distance>2.5 and dy<2.5):
                    candidates.reverse()
                for keys,end,label in candidates:
                    if any(crosses(start,end,z) for z in zones):
                        continue
                    # Do not reject the interaction endpoint on geometry.
                    # A fresh prompt still preempts the very first key-down.
                    watch(f)
                    if label == "W":
                        deadline = time.monotonic()+3.5
                    if label == "下降":
                        if f.mount_floor or start.y-box.y <= .90:
                            continue
                        deadline = time.monotonic()+6.
                    return self._pickup_step(f,pickup,keys,end,label)
                return f,False
            for returning in (False,True):
                deadline = time.monotonic() + 8.
                for _ in range(9):
                    if (f.mount_speed or 0.)<=.5:
                        break
                    f=self.next(f)
                else:
                    return f,False
                if returning and box.distance(flight_feet(f))<4.5:
                    return f,False
                f,moved=self.pickup_retry_leg(f,box,attempt,returning=returning)
                if not moved:
                    return f,False
            return f,True
        except PickupReached as reached:
            return reached.frame,True
        except (airpath.QueryError,ReplanFlight,ChestFlightStalled) as exc:
            self.log(f"{pickup.label} · 本次换位受阻 · {exc}")
            return latest,False
        finally:
            self.retry_watch=None
            self.keys()

    def replay_speed(self, f, keys, runway, now, *, rejoining=False):
        if f.mounted and self.pickup:
            runway = min(runway,self.pickup.box.distance(f))
            if self.pickup.stop and self.pickup.stop.flat(f) < 50.:
                runway = 0.
        super().replay_speed(f,keys,runway,now,rejoining=rejoining)

    def fixed_interaction(self, frame):
        # The selected interaction can appear outside the arrival sphere.
        # A fresh match for this object takes priority over the next MOVE.
        pickup = self.pickup
        if not pickup or not frame.mounted or not exploring(frame):
            return False
        box = pickup.box
        if frame.world != box.world:
            return False
        if pickup.on_foot and frame.foot_sweep and frame.mount_feet:
            # Brake before the conventional last 4 m, which the fixed route
            # deliberately leaves unchecked for mounted interactions.
            if XYZ(*frame.mount_feet).distance(box) <= 12:
                self.stop_motion(frame)
                return True
            return False
        if self._intercepted is pickup:
            self._intercepted = None
            if self.used_forward:
                self.cancel_auto_flight()
            return True
        sample = self.pickup_feed.sample(frame)
        if not sample:
            return False
        complete = box.id in sample.complete
        if not complete and sample.active.get(box.id) != box:
            return False
        if pickup.can_land(frame, sample) or (
                not complete and pickup.inside_mimic_core(box.distance(flight_feet(frame)))
                and 0 <= flight_feet(frame).y - box.y <= pickup.height):
            self.stop_motion(frame)
            return True
        if not complete and sample.ready != box.id and box.id not in sample.choices:
            # Releasing W after F still carried the mount 5.8 m past the
            # first prompt. Brake on the final approach, then let collect()
            # watch the prompt throughout the coast and settle the last metre.
            if (getattr(self, "fixed_pickup", False) is not True or not self.used_forward
                    or not frame.mount_feet or not frame.forward or frame.swimming):
                return False
            foot = flight_feet(frame)
            gap = box.distance(foot)
            speed = frame.mount_speed or 0.
            along = (box.x-foot.x)*frame.forward[0]+(box.z-foot.z)*frame.forward[2]
            # On a dive the camera's horizontal projection is shorter
            # than one, even when aimed straight at the box. Use actual
            # closing and descent rates to brake before flying over it.
            heading = math.hypot(frame.forward[0],frame.forward[2])
            prev = pickup.approach_sample
            pickup.approach_sample = frame.motion_ms, gap, foot.y
            high_dive = False
            height = foot.y-box.y
            if prev and prev[0] is not None and frame.motion_ms is not None:
                dt = (frame.motion_ms-prev[0])/1000
                if .04 <= dt <= .26 and 3.5 < height <= 6.5:
                    closing, descent = (prev[1]-gap)/dt, (prev[2]-foot.y)/dt
                    high_dive = (closing > 3 and descent > .75 and gap <= min(5.4, .45*closing+.8)
                                 and .5 <= height-.5*descent <= 3.85)
            if (heading < .15 or along < .92*gap*heading or not high_dive and
                    (speed < 6 or gap > min(7.6, 2.6+.43*speed) or not -1.2 <= height <= 3.5)):
                return False
            self.log(f"{pickup.label} · 提前结束自动飞行 · 水平 {gap:.1f} m")
            self.cancel_auto_flight()
            return True
        self.keys()
        if not complete:
            pickup.press(self, sample, frame)
        # Cancel auto-cruise after using the prompt while it is still selected.
        # collect() owns any further scrolls, retries and receipt checks.
        if self.used_forward:
            self.cancel_auto_flight()
        return True

    def at_pickup(self, frame):
        return (self.auto_terrain and self.pickup is not None and self.pickup.stop is None
                and frame.mounted and exploring(frame) and self.pickup.box.world == frame.world
                and self.pickup.box.distance(frame) <= PICKUP_RADIUS
                and -1.2 <= frame.y - self.pickup.box.y <= 3.5)

    def stopped_at_pickup(self, frame):
        # A chest lid can support the mount above the nominal stop.
        # Arrival is only a hand-off. F still requires the exact live prompt.
        if not self.pickup or not frame.mounted or not exploring(frame):
            return False
        box = self.pickup.box
        if (frame.world != box.world or box.distance(frame) > PICKUP_RADIUS
                or not -1.2 <= frame.y-box.y <= PICKUP_KEY_HEIGHT):
            return False
        self.pickup.stop = XYZ(frame.x,frame.y,frame.z)
        return True

    def pickup_running_on(self, f):
        """Watch one uninterrupted mounted release. Never brake a new input."""
        motion = self.pickup_motion
        if motion is None:
            return False
        previous, _ = motion.previous
        if (self.held or not exploring(f) or f.mount != 6 or f.world != previous.world
                or f.current != previous.current or f.mount_entity != previous.mount_entity
                or f.motion_ms is None or previous.motion_ms is None
                or f.motion_ms < previous.motion_ms):
            self.pickup_motion = None
            return False
        if f.seq == previous.seq or f.motion_ms == previous.motion_ms:
            return False
        # F and the server reply can span several movement ticks. Use the
        # game clock for this idle check without widening the steering window.
        motion.observe(f, time.monotonic(), released=True, max_interval=0.60)
        return self.used_forward and (motion.auto_flying or motion.steady_forward)

    def brake_pickup(self, f):
        if self.used_forward:
            self.cancel_auto_flight(self.pickup_motion)
        self.pickup_motion = None

    def needs_battle(self, frame):
        if frame.in_battle is not True:
            return False
        pickup = self.pickup
        if not pickup:
            return True
        if pickup.box.kind == "ChestEnemies" and pickup.last_press is not None:
            return True
        foot = flight_feet(frame)
        return (frame.world == pickup.box.world and
                math.hypot(pickup.box.distance(foot), foot.y-pickup.box.y) <= 4.)

    def combat_blocks_mount(self, frame):
        return self.needs_battle(frame)

    def travel_clear(self, frame):
        return frame.in_battle is False or (frame.in_battle is True and not self.needs_battle(frame))

    def finish_battle(self, frame):
        self.keys()
        if frame.in_battle is None:
            frame = self.d.wait(lambda v: v.in_battle is not None and v.mount >= 0)
        if not frame.in_battle:
            return frame
        if self.pickup and self.pickup.awaiting_mimic:
            frame = self.pickup.capture_spawn(self, frame)
            if self.pickup.mimic.cleared or not frame.in_battle:
                return frame
        self.log("宝箱扫荡 · 进入战斗，暂停拾取并执行当前战斗方案")
        if frame.mounted:
            frame = self.dismount(for_combat=True, only_if=lambda v: v.in_battle is True)
            if frame.in_battle is False:
                return frame
        return super().finish_battle(frame)

    def swim_back(self, f, shore):
        """Return to the confirmed departure before joining a direct leg."""
        self.log("连续路线 · 落水，按住 W 和 Shift 游回上一处宝箱点位")
        aim = Aim()
        start = progress = time.monotonic()
        best = math.inf
        try:
            while f.world == shore.world and f.mode == "play" and f.top_page == "pageMainCity":
                if f.mounted or f.swimming is False and f.grounded is True:
                    self.log("已脱离水面，继续原路线")
                    return f
                now = time.monotonic()
                gap = math.hypot(f.x - shore.x, f.z - shore.z)
                if gap < best - .2:
                    best, progress = gap, now
                if now - progress > 3 or now - start > 12:
                    break
                if f.mount != 0 or not f.forward or f.in_battle is not False:
                    self.keys()
                elif gap <= .6 or abs(yaw_error(f, shore)) <= 12:
                    # Travel.keys requires W to be down before adding Shift.
                    if ord("W") not in self.held:
                        self.keys({ord("W")})
                    self.keys({ord("W"), vk.VK_SHIFT})
                else:
                    self.keys()
                    aim.align_point(f, shore, self.d.turn, self.log)
                f = self.d.wait(after=f.seq, timeout=.6, timeout_error=MountUnavailable,
                                msg="游泳时未收到角色位置")
        finally:
            self.keys()
            self.used_forward = False
        raise MountUnavailable("未能游回上一处宝箱点位")

    def board(self, f):
        for _ in range(3):
            if self.needs_battle(f):
                f = self.finish_battle(f)
            if f.mounted:
                return f
            f = self.restore_ride(f, initial=True)
            if self.travel_clear(f):
                if f.mounted:
                    return f
                break
        raise RetrySegment("宝箱导航中连续骑乘失败")

    def fly(self, f, goal, zones, samples=None, *, edited=False):
        self.zones = zones
        if getattr(f, "foot_sweep", False) is True:
            # Fly to the active object. The pickup controller still owns the
            # final metres, prompt selection, combat and receipt confirmation.
            self.rejoin_route = False
            self.flying = False
            if self.needs_battle(f):
                f = self.finish_battle(f)
            self.fixed_pickup = True
            target = self.pickup.box.point if self.pickup else goal
            self._approaching = True
            try:
                # Collection legs always fly. The prompt policy decides
                # whether to stay mounted or dismount for the final metres.
                return self.go(f, target, air_only=True)
            finally:
                self._approaching = False
                self._intercepted = None
        if self.auto_terrain and samples and not edited:
            samples = list(terrain_routes.erase_loops(samples))
        if self.needs_battle(f):
            f = self.finish_battle(f)
        self.direct_system_leg = True
        if (self.auto_terrain and samples and not edited
                and terrain_routes.walk_out(f.world, samples) is not None):
            # The first part is a measured floor corridor. Boarding inside
            # it can pin the mount against the roof before the first turn.
            path = safe_route.Flight(samples, self.departure)
        elif self.rejoin_route and samples and not self.departure:
            # Keep the actual chest-to-chest line. Replay chooses where to board.
            path = safe_route.Flight(samples, False, edited=edited)
        else:
            targets = (samples[1:] or samples) if samples else [goal]
            local = (getattr(f, "surface_nav", False) is True and self.auto_terrain and not edited
                     and not f.mounted and f.grounded is True and math.hypot(goal.x-f.x, goal.z-f.z) <= 42
                     and abs(goal.y-f.y) <= 3.2)
            if f.mounted or not local and not short_ground_leg(f, targets):
                f = self.board(f)
                if self.departure:
                    f = self.board(self.lift_off(f))
            if self.auto_terrain and samples and len(samples) >= 2:
                # The board has already applied avoidance. Rebuilding this
                # leg here can insert new bends or drop a two-point flight.
                foot = flight_feet(f)
                path = safe_route.Flight([XYZ(foot.x, foot.y, foot.z), *samples[1:]], self.departure, edited=edited)
            elif zones or samples:
                path = safe_route.flight(
                    f, samples or [f, goal], goal.world, self.departure, zones=zones, edited=edited
                )
            else:
                path = None
        try:
            self.leg_goal = goal
            self.flying = True
            return self.follow_leg(f, goal, path)
        except PickupReached as reached:
            return reached.frame
        finally:
            self.rejoin_route = False
            self.leg_goal = None
            self.flying = False
            self.drawing = None
            self.keys()

    def resume_leg(self, frame):
        if self.leg_goal is not None:
            if self.needs_battle(frame):
                frame = self.finish_battle(frame)
            if not frame.mounted and (self.walking_corridor or short_ground_leg(frame, [self.leg_goal])):
                return frame
        return self.board(frame)

    def motion_frame(self, f):
        # During fixed flight use the same W lease as every other sweep. The
        # short pulse timeout belongs only to the final pickup manoeuvre.
        cruising = self._approaching and f.mounted and ord("W") in self.held and not f.in_battle
        if (self.pickup and (getattr(self, "fixed_pickup", False) is True and f.mounted
                             or self.pickup.dismount_ms is not None and not f.mounted and f.grounded is True)
                and exploring(f) and not self.route_test and self.pickup.box.world == f.world
                and self.pickup.box.distance(flight_feet(f)) < 24):
            if cruising:
                return self.d.wait(after=f.seq, timeout=.85, stale_after=.5, on_idle_frame=self._prompt_tick,
                                   msg="飞行坐标更新中断，已释放按键")
            try:
                return self.d.wait(after=f.seq, timeout=.16 if self.held else .85,
                                   timeout_error=TimeoutError, on_idle_frame=self._prompt_tick)
            except TimeoutError:
                self.keys()
        # A held approach key must not survive an entire reader stall.
        if not cruising and self.held and not getattr(self, "flying", False):
            try:
                return self.d.wait(after=f.seq, timeout=0.16, timeout_error=TimeoutError)
            except TimeoutError:
                self.keys()
        return super().motion_frame(f)

    def next(self, f):
        frame = super().next(f)
        if self.retry_watch:
            self.retry_watch(frame)
            return frame
        if not getattr(self, "flying", False) and self.pickup_running_on(frame):
            self.brake_pickup(frame)
        # Stop steering as soon as interaction starts. collect() confirms the pickup.
        if getattr(self, "flying", False) and self.pickup and frame.mounted and exploring(frame):
            box = self.pickup.box
            if frame.world == box.world and in_key_range(box, frame):
                sample = self.pickup_feed.sample(frame)
                if sample:
                    if box.id in sample.complete or sample.ready == box.id or box.id in sample.choices:
                        self.keys()
                    self.pickup.press(self, sample, frame)
                    if self.leg_goal is not None and (
                        box.id in sample.complete or self.pickup.last_press is not None
                        or self.pickup.last_scroll is not None
                        or box.kind == "ChestEnemies" and (sample.ready == box.id or box.id in sample.choices)
                    ):
                        raise PickupReached(frame)
        if self.rejoin_route:
            # Rejoin handles encounters and recomputes the projection before mounting.
            return frame
        if getattr(self, "flying", False) and self.needs_battle(frame):
            self.flying = False
            try:
                return self.resume_leg(frame)
            finally:
                self.flying = True
        if getattr(self, "flying", False) and f.mounted and not frame.mounted:
            self.keys()
            self.flying = False
            try:
                # A temporary loss of the mount flag is common after a stall.
                # Confirm on foot before sending another summon.
                for _ in range(2):
                    frame = super().next(frame)
                    if frame.mounted and frame.in_battle is False:
                        return frame
                return self.resume_leg(frame)
            finally:
                self.flying = True
        return frame


class PickupApproach:
    """Descend beside the chest and approach horizontally at pickup height."""

    def __init__(self, box, zones):
        self.box = box
        self.zones = zones
        self.attempt = 0
        self.directions = None
        self.blocked = False
        self.targets = []
        self.edge = False
        self.pad = None
        self.pads = []
        self.reset()

    def reset(self):
        self.best = math.inf
        self.closest = math.inf
        self.coast = None
        self.moving = None
        self.closing_speed = 0.0
        self.pulse = None
        self.step_target = None
        self.step_distance = 0
        self.progress = time.monotonic()

    def on_checked_line(self, f, origin, facing):
        # The last approach has two possible chords. Walking from a checked
        # pad to the chest is expected and must not reset the landing state.
        start, end = origin, self.pad or self.box
        if self.pad and facing:
            start, end = self.pad, self.box
        dx, dz = end.x - start.x, end.z - start.z
        u = ((f.x-start.x)*dx + (f.z-start.z)*dz) / max(0.001, dx*dx + dz*dz)
        u = max(0, min(1, u))
        # Keep drift within the same padding used for this body in Lua.
        return math.hypot(f.x-start.x-u*dx, f.z-start.z-u*dz) <= (0.85 if f.mounted else 0.5)

    def configure(self, f, data):
        tag, *rows = data.split(";")
        if tag != "EDGE":
            return
        self.edge = True
        options = []
        for row in rows:
            x, z, margin = map(float, row.split(","))
            r = math.hypot(x, z)
            if not 1.8 <= r <= 3:
                continue
            pad = replace(self.box, x=self.box.x + x, z=self.box.z + z)
            above = replace(pad, y=max(f.y, pad.y))
            if any(
                crosses(f, above, b) or crosses(above, pad, b) or crosses(pad, self.box, b)
                for b in self.zones
            ):
                continue
            # Prefer a roomy pad, then minimize the entire lateral approach.
            options.append((margin * 3 - pad.distance(f) - 0.25 * r, pad))
        for _, pad in sorted(options, key=lambda o: -o[0]):
            if all(pad.distance(other) > 1.1 for other in self.pads):
                self.pads.append(pad)
        if self.pads:
            self.pad = self.pads.pop(0)
        self.reset()

    def retry(self, f):
        if self.pad:
            if not self.pads or self.attempt >= 4:
                return False
            self.attempt += 1
            self.pad = self.pads.pop(0)
            self.reset()
            return True
        if self.directions is None:
            # Start a quarter turn from the failed approach and go around the chest.
            dx, dz = f.x - self.box.x, f.z - self.box.z
            angle = math.atan2(dz, dx) + math.pi / 2 if dx or dz else 0
            self.directions = [
                (r * math.cos(angle + i * math.pi / 2), r * math.sin(angle + i * math.pi / 2))
                for i, r in enumerate((5, 5, 7, 7))
            ]
        while self.attempt < len(self.directions):
            dx, dz = self.directions[self.attempt]
            self.attempt += 1
            side = replace(self.box, x=self.box.x + dx, z=self.box.z + dz)
            above = replace(side, y=max(f.y, side.y))
            if any(
                crosses(f, above, z) or crosses(above, side, z) or crosses(side, self.box, z)
                for z in self.zones
            ):
                continue
            self.blocked = False
            self.targets = [above, side]
            self.reset()
            return True
        return False

    def braking(self, f, now):
        if self.moving is not None:
            started, previous, target = self.moving
            dt = now - started
            if f.motion_ms is not None and previous.motion_ms is not None and f.motion_ms > previous.motion_ms:
                dt = (f.motion_ms - previous.motion_ms) * 0.001
            remain = target.distance(f)
            if self.targets and remain <= 0.5:
                # The horizontal leg of a side approach is complete. The
                # next command can release WASD and start descending at once.
                self.moving = None
                self.closing_speed = 0.0
                return False
            closing = target.distance(previous) - remain
            speed = max(0, closing) / max(0.025, dt)
            # The measured speed is the average over the previous frame.
            # Estimate the speed at key-up while still accelerating.
            peak = speed + 0.5 * max(0, speed - self.closing_speed)
            self.closing_speed = speed
            brake = max(0.7, min(4, peak * (0.10 + min(0.16, dt) * 1.3)))
            passed = ((target.x-f.x)*(target.x-previous.x) + (target.z-f.z)*(target.z-previous.z)) <= 0
            if remain <= brake or passed or dt > 0.3:
                self.moving = None
                self.closing_speed = 0.0
                self.coast = (now, f, now)
        if self.coast is None:
            return False
        start, origin, since = self.coast
        if origin is None or math.hypot(f.x - origin.x, f.z - origin.z) > 0.12:
            self.coast = (start, f, now)
        elif now - since >= 0.075:
            self.coast = None
            return False
        if now - start >= 0.24:
            self.coast = None
            return False
        return True

    def apply(self, mover, keys, f):
        if self.step_target and self.step_distance >= 1.5 and keys & MOVE_DIRECTIONS:
            keys = (keys - MOVE_DIRECTIONS) | mover.direction(f, self.step_target)
        if not f.mounted:
            self.moving = None
            self.closing_speed = 0.0
            self.pulse = None
            mover.sprint(f, keys, self.step_distance, time.monotonic())
        elif (self.moving is None and 0 < self.step_distance < 2.3
              and self.step_target and keys.intersection(map(ord, "WASD"))):
            # Probe a short approach once. From rest the distance grows
            # roughly with squared press time. Use the observed glide to
            # avoid repeating ineffective taps or overshooting the pad.
            duration = min(0.10, 0.04 + self.step_distance * 0.035)
            if self.pulse:
                x, z, previous = self.pulse
                moved = max(0.08, math.hypot(f.x - x, f.z - z))
                scale = math.sqrt(max(0.35, self.step_distance - 0.7) / moved)
                duration = min(0.15, max(0.035, previous * scale))
            self.pulse = f.x, f.z, duration
            try:
                mover.keys(keys)
                mover.d.pause(duration)
            finally:
                mover.keys()
            now = time.monotonic()
            self.coast = (now, None, now)
        else:
            self.moving = ((time.monotonic(), f, self.step_target)
                           if self.step_target and self.step_distance and keys.intersection(map(ord, "WASD"))
                           else None)
            if self.moving:
                self.pulse = None
            else:
                self.closing_speed = 0.0
            mover.keys(keys)

    def steer(self, f, now):
        self.step_distance = 0
        self.step_target = None
        height = f.y - self.box.y
        if f.mounted and height < -1.2:
            # Get back above the lip before moving sideways under the platform.
            return {vk.VK_SPACE} if now - self.progress < 2.5 else None
        if self.braking(f, now):
            return set()
        if self.pad:
            if self.pad.distance(f) > 0.85:
                for other in self.pads:
                    if other.distance(f) <= 0.65:
                        self.pads.remove(other)
                        self.pads.append(self.pad)
                        self.pad = other
                        self.reset()
                        break
            dist = self.pad.distance(f)
            if dist < self.closest - 0.25:
                self.closest, self.progress = dist, now
            if dist <= 0.85 and height < self.best - 0.25:
                self.best, self.progress = height, now
            if now - self.progress > 2.5 or any(crosses(f, self.pad, z) for z in self.zones):
                return None
            if dist > 0.85:
                self.step_target = self.pad
                self.step_distance = dist
                return toward(f, self.pad)
            return {vk.VK_CONTROL} if height > 1.2 and f.mounted and not f.mount_floor else set()

        while (
            self.targets
            and self.targets[0].distance(f) <= 1.5
            and abs(self.targets[0].y - f.y) <= 1.6
        ):
            self.targets.pop(0)
            self.reset()
        radius = self.box.distance(f)
        descending = height > 1.6 and ((f.mounted and not f.mount_floor) or height > 3.5)
        if self.targets:
            target = self.targets[0]
        elif descending:
            target = beside(self.box, f, SIDE_RADIUS)
            if 1.5 <= radius <= 6.5:
                target = replace(target, x=f.x, z=f.z)
        else:
            target = beside(self.box, f, PICKUP_RADIUS)
        self.step_target = target
        dist = target.distance(f)
        gap = math.hypot(dist, f.y - target.y)
        if gap < self.best - 0.25:
            self.best, self.progress = gap, now
        if (
            self.blocked
            or now - self.progress >= 1.6
            or any(crosses(f, target, z) for z in self.zones)
        ):
            return None
        if not self.targets and not descending:
            self.step_distance = dist
            keys = toward(f, target) if dist > 0.55 else set()
            if f.mounted and self.box.y - f.y > 1.6:
                keys.add(vk.VK_SPACE)
            return keys
        if not f.mounted:
            self.step_distance = dist
            return toward(f, target) if dist > 0.55 else set()
        self.step_distance = dist
        if descending and (radius < 1.5 or dist > 1.5):
            return toward(f, target)
        return flight_keys(f, target, toward(f, target) if dist > 1.5 else set(), exact=True)


class Touchdown:
    """Wait for the end of the descent before the last approach."""

    def __init__(self):
        self.anchor = None
        self.since = None
        self.released = False

    def check(self, f, sample):
        if not f.mounted:
            return f.grounded is True
        # Older readers sent an explicit floor flag. With the current
        # reader the caller already requires the chest's XYZ height band.
        # A sustained stop under Ctrl followed by a stable release suffices.
        if sample.floor is False:
            self.anchor = None
            self.released = False
            return False
        if (
            self.anchor is None
            or sample.ms < self.since
            or math.hypot(f.x - self.anchor.x, f.z - self.anchor.z) > 0.22
            or abs(f.y - self.anchor.y) > 0.14
        ):
            self.anchor, self.since, self.released = f, sample.ms, False
            return False
        if sample.ms - self.since < 220:
            return False
        if not self.released:
            self.released = True
            self.release_ms = sample.ms
        return sample.ms - self.release_ms >= 100


class Collector:
    """Follow the chart's fixed legs; live state only controls pickup eligibility."""

    def __init__(self, feed, avoid, log, daily=None, *, plan=rotation.DEFAULT, task_ids=()):
        self.daily = daily or Daily()
        self.feed = feed
        self.avoid = avoid
        self.log = log
        self.plan = plan
        self.task_ids = task_ids
        self.strict = True
        self.strict_height = DEFAULT_STRICT_HEIGHT
        self.layouts = {}
        self.visits = {}

    def pickup_input(self, box, number, **kwargs):
        pickup = PickupInput(box, number, **kwargs)
        if box.kind == "ChestEnemies":
            settings = catch_rules.for_task(catch_rules.load(), self.task_ids)
            pickup.capture = catch_rules.mimic_options(settings)
        return pickup

    def number_for(self, box):
        # Mixed detours may be discovered one at a time.
        numbers = self.visits.setdefault(box.world, {})
        return numbers.setdefault(box.id, len(numbers) + 1)

    def mover(self, driver):
        mover = ChestTravel(driver, self.log, transit=True)
        mover.strict = self.strict
        mover.strict_height = self.strict_height

        def fight(frame):
            targets = mover.pickup.mimic if mover.pickup else None
            if targets is not None:
                return driver.finish_chest_battle(self.plan, frame, mimic=targets)
            return driver.finish_chest_battle(self.plan, frame)

        mover.battle_check = fight
        return mover

    def after_pickup(self, mover):
        mimic = bool(mover.pickup and mover.pickup.box.kind == "ChestEnemies")
        if mimic and mover.pickup.awaiting_mimic:
            mover.pickup.capture_spawn(mover)
        if mimic and mover.pickup.mimic and mover.pickup.mimic.cleared:
            mover.pickup_motion = None
            return
        # Watch for a mimic and automatic flight in the same window, even
        # after the last chest. A corrective tap never restarts the timer.
        def ready(f):
            if mimic and f.mode == "play" and f.mount >= 0 and f.in_battle is True:
                return True
            return mover.pickup_running_on(f)

        until = time.monotonic() + 1.5
        try:
            while (remaining := until - time.monotonic()) > 0:
                try:
                    frame = mover.d.wait(ready, timeout=remaining, timeout_error=TimeoutError)
                except TimeoutError:
                    return
                if frame.in_battle is True:
                    if mimic:
                        mover.finish_battle(frame)
                    return
                mover.brake_pickup(frame)
        finally:
            mover.pickup_motion = None

    def snapshot(self, driver):
        # The route can start with a transfer even while fighting. Defer
        # combat to the actual flight/pickup, after the route is selected.
        latest = None

        def ready(f):
            nonlocal latest
            if f.mode != "play" or f.top_page != "pageMainCity" or f.mount < 0 or not f.forward:
                return False
            latest = self.feed.sample(f)
            return f.in_battle is not None and latest is not None

        frame = wait_data(driver, ready, 12, "未收到当前地图的宝箱数据", self.log)
        if isinstance(latest, Sample) and (added := self.daily.reconcile(frame.world, latest)):
            self.log(f"按当前地图已领取记录补记 {added} 个宝箱")
        return frame, latest

    def run(self, driver, world, stops, landed=None):
        stops = remaining(stops, {})
        nodes = transfer_nodes(world)
        done = 0
        if not stops:
            return 0
        f, sample = self.snapshot(driver)
        history = self.daily.read()
        boxes = {
            b.id: b for b in {**(sample.collected or {}), **history}.values()
            if b.world == world
        }
        boxes.update(stops)
        fresh = getattr(getattr(driver, "mixed", None), "enabled", False) is True
        import daily_chests
        board = None
        if daily_chests.supports(world, nodes):
            board = daily_chests.Board(world, stops, history, nodes, avoid=self.avoid)
            legs, start = board.route(self.avoid), None
        elif fresh:
            legs, start = plan(stops, nodes, self.avoid), None
        else:
            legs, start = route_layout(world, boxes, nodes, self.avoid, frozen=self.layouts.get(world))
        if fresh:
            from mixed_sweep import map_order
            legs = (driver.mixed.order_pickups(world, legs, nodes, "c")
                    if f.foot_sweep is True and getattr(driver.mixed, "pickup_runs_enabled", False) is True
                    else map_order(legs))
        tracks = {leg.spot.line: leg.recording for leg in legs}
        shape = None
        pending = list(pending_legs(legs, stops))
        numbers = self.visits[world] = visit_numbers(pending)
        if board and board.system:
            for ident in sorted(stops.keys() - tracks.keys()):
                box = stops[ident]
                self.log(f"{box.point.name} · X {box.x:.1f} Z {box.z:.1f} 暂无可用路线，保留未领取状态")
        import task_flights
        base_paths = {}
        previous = start
        for leg in legs:
            origin = nodes.get(leg.node) if leg.node else previous
            track = leg.recording
            if not getattr(track, "edited", False) and (track or origin):
                base_paths[leg.spot.line] = track.points if track else (origin, leg.spot)
            previous = leg.spot
        if getattr(f, "foot_sweep", False) is not True:
            task_flights.prepare(driver, f, world, base_paths, self.log)
        mixed = getattr(driver, "mixed", None)
        if mixed is not None and getattr(mixed, "enabled", False) is True:
            from mixed_sweep import sections

            origins = {leg.spot.line: nodes[leg.node] for leg in legs if leg.node}
            paths = sections([leg.spot for leg in legs], origins, tracks, shape, start)
            if self.avoid:
                paths = {leg.spot.line: safe_route.guide(paths[leg.spot.line], world,
                         zones=approach_zones(leg.spot)) for leg in legs}
            mixed.bind(world, paths, {i: f"{world}:c{i}" for i in paths})
        indices = {leg.spot.line: index for index, leg in enumerate(legs)}
        previous_pickup = None
        pending_node = None
        arrival_node = landed
        opener_pending = True
        from home_idle import checkpoint
        for i, step in enumerate(pending, 1):
            driver.deadline = time.monotonic() + 180
            if i > 1:
                f, sample = self.snapshot(driver)
            if fresh and getattr(mixed, "pickup_side", None) and mixed.between_pickups(driver, f, step.spot.line):
                arrival_node = None
                f, sample = self.snapshot(driver)
            if step.node is not None:
                pending_node = step.node
            ident = step.spot.line
            box = stops[ident]
            if sample.active.get(ident) != box or (world, ident) in self.daily.read():
                checkpoint(driver, f"宝箱扫荡 #{i} 跳过")
                continue
            box = sample.active[ident]
            number = numbers[ident]
            node, pending_node = pending_node, None
            section = tracks[ident]
            just_landed = arrival_node
            arrival_node = None
            join_from, previous_pickup = previous_pickup, None
            self.log(f"宝箱 {i}/{len(pending)} · #{number} · 距离 {box.distance(f):.1f} 米"
                     f" · {box.point.name} ID {ident} · X {box.x:.2f} Y {box.y:.2f} Z {box.z:.2f}")
            # A skipped or failed pickup cannot provide the departure
            # position for the next chest-to-chest recording.
            # A transfer inherited from a skipped stop belongs to that stop,
            # not to this recording. Only the immediately preceding pickup
            # can supply the start of a direct leg.
            if (board and board.system and (
                    (i > 1 and legs[indices[ident]].node is None
                     and (node is not None or join_from != indices[ident] - 1))
                    or node in board.stalled_pads or board.uses_blocked_edge(section.points, board.stalled_edges))):
                join_from = None
                try:
                    node, section = board.restart(ident)
                except RetrySegment as exc:
                    self.log(f"宝箱 #{number} · {exc}，保留未领取状态")
                    continue
            goal = driver.spot = box.point
            zones = approach_zones(goal) if self.avoid else ()
            picked = False
            for recovery in (False, True):
                mover = self.mover(driver)
                mixed = getattr(driver, "mixed", None)
                if mixed is not None and getattr(mixed, "enabled", False) is True:
                    mover.capture_check = mixed.monitor(None, self.avoid, ident)
                pickup = self.pickup_input(box, number)
                mover.navigation = route_preview.Navigation.for_chest(
                    ident, section, spot=goal, number=number, transfer=node is not None or just_landed is not None)
                mover.zones = zones
                mover.pickup, mover.pickup_feed = pickup, self.feed
                try:
                    # A fresh target prompt wins even before the first transfer.
                    local_pickup = (f.mounted and f.foot_sweep and f.mount_feet and not f.swimming
                                    and box.distance(flight_feet(f)) <= 5.5
                                    and -2 <= flight_feet(f).y-box.y <= 6.5)
                    if (not (recovery and pickup.on_foot) and (f.mounted or f.mount == 0 and not f.swimming
                            and (box.kind == "ChestEnemies" or box.kind == "ChestSilver" and f.foot_sweep
                                 and f.grounded is True and box.distance(f) <= 4 and abs(f.y-box.y) <= 2))
                            and exploring(f) and (local_pickup or sample.ready == ident or ident in sample.choices)):
                        fresh = self.feed.sample(f)
                        if (fresh and fresh.active.get(ident) == box
                                and (local_pickup or fresh.ready == ident or ident in fresh.choices)):
                            mover.fixed_pickup = bool(f.foot_sweep)
                            mover.keys()
                            pickup.press(mover, fresh, f)
                            if self.collect(mover, f, box, zones, pickup):
                                self.daily.mark(box)
                                done += 1
                                picked = True
                                self.after_pickup(mover)
                                previous_pickup = indices[ident]
                            break
                    in_water = f.swimming is True and f.mount == 0
                    if in_water:
                        if node is not None:
                            self.log(f"本段终点落水 · 直接传送至 #{node}")
                        elif join_from is not None and not recovery:
                            f = mover.swim_back(f, legs[join_from].spot)
                        else:
                            raise MountUnavailable("落水且没有可接续的上一处点位")
                    if opener_pending and not in_water and f.mount == 0 and not f.in_battle:
                        f = driver.prepare_opener(self.plan, f, departure=True)
                        opener_pending = False
                    if node is not None and (in_water or recovery or node != just_landed):
                        if node not in nodes:
                            raise ValueError("宝箱传送点已变化，请刷新路线")
                        driver.transfer(step.spot, f, node)
                        f, sample = self.snapshot(driver)
                        if sample.active.get(ident) != box:
                            if ident in sample.complete and (world, ident) not in self.daily.read():
                                self.daily.mark(box)
                                done += 1
                            self.log(f"宝箱 #{number} 刷新状态已变化，跳过")
                            arrival_node = node
                            break
                    if opener_pending and not f.in_battle:
                        f = driver.prepare_opener(self.plan, f, departure=True)
                        opener_pending = False
                    mover.departure = node is not None or just_landed is not None
                    mover.rejoin_route = join_from is not None and not mover.departure and not recovery
                    target = step.spot
                    path = None
                    if mover.rejoin_route:
                        path = []
                        for index in range(join_from + 1, indices[ident] + 1):
                            leg = legs[index]
                            edge = tracks[leg.spot.line]
                            path.extend(edge.points if edge else [legs[index - 1].spot, leg.spot])
                    elif (board and board.system and section is not None and not section.edited
                          and terrain_routes.walk_out(world, section.points) is not None):
                        path = section.points
                    elif section is not None:
                        path = [f, *safe_route.departure_targets(section)]
                    if path:
                        end = path[-1]
                        # A generated side stop may be outside the covered
                        # marker. Do not turn the last metres into a wall chord.
                        pin = board.route_aliases.get(ident, box) if board else box
                        stop = terrain_routes.hover_stops(world).get(terrain_routes.position(pin))
                        if stop and stop.distance(end) < .02:
                            pickup.stop = stop
                        target = replace(target, x=end.x, y=end.y, z=end.z)
                    plain = section is None or (
                        shape is not None and len(path) == 2 and not shape.changed(section)
                    )
                    nearby = (plain and not mover.departure
                              and (not self.strict or (abs(goal.y - f.y) <= self.strict_height
                                   and (sample.ready == ident or ident in sample.choices)))
                              and goal.dist(f) <= 7 and -PLUNGE_HEIGHT < goal.y - f.y <= 4)
                    if mover.rejoin_route:
                        nearby = in_key_range(box, f) and (sample.ready == ident or ident in sample.choices)
                    # A generated approach already contains its bends. Skip
                    # them only with a real prompt for this exact chest.
                    if path and (len(path) > 2 or pickup.stop):
                        nearby = nearby and (sample.ready == ident or ident in sample.choices)
                    mover.auto_terrain = (section is None or
                                          (board is not None and not getattr(section, "edited", False)) or
                                          (shape is not None and not shape.changed(section)))
                    if mixed is not None and getattr(mixed, "enabled", False) is True:
                        from mixed_sweep import Stop

                        f, replacement = mixed.prepare_leg(
                            mover, f, ident, Stop("野生宝箱", box.point, ident, box, self.avoid)
                        )
                        if replacement:
                            path, nearby = replacement.points, False
                    if not f.mounted and f.foot_sweep and not (sample.ready == ident or ident in sample.choices):
                        nearby = False
                    if not nearby:
                        segment_zones = approach_zones(target) if self.avoid else ()
                        f = mover.fly(f, target, segment_zones, path,
                                      edited=getattr(section, "edited", hasattr(section, "knots")))
                        mover.departure = False
                    else:
                        mover.rejoin_route = False
                    mover.navigation.select(f"{ident}:end")
                    if self.collect(mover, f, box, zones, pickup):
                        self.daily.mark(box)
                        done += 1
                        picked = True
                        self.after_pickup(mover)
                        previous_pickup = indices[ident]
                    break
                except OpenerFailed as exc:
                    mover.keys()
                    f = driver.prepare_segment_retry()
                    driver.deadline = time.monotonic() + 180
                    if node is None:
                        if board and board.system and not picked:
                            try:
                                node, section = board.restart(ident)
                            except RetrySegment as unavailable:
                                self.log(f"宝箱 #{number} · {exc} · {unavailable}，保留未领取状态，继续下一处")
                                if f.in_battle is True or f.mode == "map":
                                    driver.transfer(goal, f, just_landed)
                                break
                        else:
                            node = recovery_node(nodes, f, goal, zones)
                    self.log(f"{exc} · 返回宝箱传送点 #{node} 重新切人")
                    driver.transfer(goal, f, node)
                    f, sample = self.snapshot(driver)
                    f = driver.confirm_after_return(self.plan, f)
                    opener_pending = False
                    if picked or recovery or sample.active.get(ident) != box:
                        arrival_node = node
                        break
                    just_landed, node = node, None
                except (MountUnavailable, RetrySegment, ChestFlightStalled) as exc:
                    mover.keys()
                    stall = isinstance(exc, ChestFlightStalled)
                    if stall and not (board and board.system and not picked):
                        self.log(f"宝箱 #{number} · {exc}，保留未领取状态，跳过本次领取")
                        break
                    blocked_edges = set()
                    if stall:
                        if exc.departure and (node or just_landed):
                            board.stalled_pads.add(node or just_landed)
                        elif exc.edge:
                            blocked_edges.add(terrain_routes.key(*exc.edge))
                            board.stalled_edges.update(blocked_edges)
                    if recovery and not picked:
                        self.log(f"宝箱 #{number} 回传后仍受阻 · {exc} · 保留未领取状态，继续下一处")
                        f = driver.prepare_segment_retry()
                        if f.in_battle is True or f.mode == "map":
                            self.log(f"宝箱 #{number} · 直接传送离开，不再重走")
                            driver.transfer(goal, f, node or just_landed)
                        break
                    if isinstance(exc, RetrySegment) or stall:
                        f = driver.prepare_segment_retry()
                    if (not isinstance(exc, RetrySegment) and not stall) or (
                            isinstance(exc, PickupStalled) and exploring(f)):
                        f, sample = self.snapshot(driver)
                        if sample.active.get(ident) != box:
                            if ident in sample.complete and (world, ident) not in self.daily.read():
                                self.daily.mark(box)
                                done += 1
                            break
                    restart = step.spot
                    if section is not None:
                        start = safe_route.departure_targets(section)[0]
                        restart = replace(restart, x=start.x, y=start.y, z=start.z)
                    try:
                        if board and board.system and not picked:
                            # Recovery changes both ends of the incoming
                            # flight. Never join a new pad directly to the
                            # first corner of an old chest-to-chest path.
                            failed_pad = isinstance(exc, (DepartureBlocked,SectionBlocked)) or (stall and exc.departure)
                            excluded = {node or just_landed} if failed_pad and (node or just_landed) else ()
                            node, section = board.restart(ident, excluded=excluded, blocked=blocked_edges)
                            if excluded:
                                reason = "前一条路线无法接续" if isinstance(exc,SectionBlocked) else "原位置无法起飞"
                                self.log(f"宝箱 #{number} · {reason}，改走 #{node} 的完整路线")
                        elif isinstance(exc, DepartureBlocked):
                            # Restart a generated approach from a different pad.
                            # Replaying the same spawn cannot improve its headroom.
                            blocked = node or just_landed
                            leave = goal if mover.auto_terrain else restart
                            node = recovery_node(nodes, f, leave, approach_zones(leave) if self.avoid else (),
                                                 excluded={blocked})
                            self.log(f"宝箱 #{number} · 原位置无法起飞，换到 #{node} 重新规划")
                        elif node is None:
                            node = recovery_node(nodes, f, restart, approach_zones(restart) if self.avoid else ())
                    except RetrySegment as unavailable:
                        self.log(f"宝箱 #{number} · {exc} · {unavailable}，保留未领取状态，继续下一处")
                        if f.in_battle is True or f.mode == "map":
                            driver.transfer(goal, f, node or just_landed)
                        break
                    driver.deadline = time.monotonic() + 180
                    if picked:
                        self.log(f"宝箱 #{number} 已确认领取 · {exc} · 直接传送至 #{node}")
                        driver.transfer(goal, f, node)
                        break
                    self.log(f"{exc} · 改用传送点 #{node} 重走宝箱 #{number} 路段")
                finally:
                    mover.navigation.select("-")
                    mover.keys()
            checkpoint(driver, f"宝箱扫荡 #{number} 结束")
        if fresh and getattr(mixed, "pickup_side", None):
            f, _ = self.snapshot(driver)
            mixed.between_pickups(driver, f, None)
        confirmed = self.daily.read()
        missing = [k for k in stops if (world, k) not in confirmed]
        review = sorted(numbers[k] for k in missing if k in numbers)
        self.log(
            f"{WORLDS[world]} · 已确认领取 {len(stops)-len(missing)}/{len(stops)} 个 · 未确认或跳过 {len(missing)} 个"
        )
        if review:
            self.log(f"{WORLDS[world]} · 待复查宝箱 " + "、".join(f"#{n}" for n in review))
        return done

    def collect(self, mover, f, box, zones, pickup=None):
        number = pickup.number if pickup else self.number_for(box)
        pickup = pickup or self.pickup_input(box, number)
        with nullcontext() if pickup.wants_capture else landing_preview(box, number):
            collected = self._collect(mover, f, box, zones, pickup, number)
            if collected:
                mover.d.mark_progress()
                remember_station(mover.d, box.point)
            return collected

    def _collect(self, mover, f, box, zones, pickup, number):
        walk = PickupWalk(pickup) if pickup.on_foot else None
        mover.pickup, mover.pickup_feed = pickup, self.feed
        end = time.monotonic() + 45
        approach = PickupApproach(box, zones)
        if f.mounted and isinstance(self.feed, ChestFeed):
            mover.keys()
            if f.mount == 6 and mover.pickup_motion is None:
                # Arrival can precede the prompt. Watch for auto-flight
                # immediately, even when no F press has been possible yet.
                mover.pickup_motion = PickupMotion()
                mover.pickup_motion.observe(f, time.monotonic())
            approach.coast = (time.monotonic(), f, time.monotonic())
        aim = Aim()
        landing = Touchdown()
        settled = False
        faced = False
        walking_until = 0

        nearby_since = None
        missing = 0
        last_sample = None
        unmounted_ms = None
        retry_since = None
        retries = 0
        stalled_steps = 0
        previous_presses = 0
        released_lock = 0
        receipt_deadline = None
        while time.monotonic() < end:
            if f.world != box.world or f.mode != "play" or f.top_page != "pageMainCity":
                break
            # A stale camera lock must not hide the receipt. A live fight
            # still takes precedence until all actors from this chest are gone.
            if pickup.awaiting_mimic and not f.in_battle and pickup.spawned(f):
                started = time.monotonic()
                f = pickup.capture_spawn(mover, f)
                end += time.monotonic() - started
                continue
            cleared = pickup.mimic is not None and pickup.mimic.cleared
            if f.in_battle is True and not cleared:
                if not mover.needs_battle(f):
                    # Aggro outside the station must not cause a dismount.
                    f = mover.fly(f, box.point, zones)
                    continue
                mover.keys()
                retry_since = None
                nearby_since = None
                started = time.monotonic()
                if walk is not None:
                    walk = PickupWalk(pickup)
                f = mover.finish_battle(f)
                end += time.monotonic() - started
                missing = 0
                last_sample = None
                faced = False
                walking_until = 0
                landing = Touchdown()
                settled = False
                aim.reset()
                approach.reset()
                continue
            now = time.monotonic()
            sample = self.feed.sample(f)
            if (pickup.mimic is not None and not cleared and f.in_battle is False
                    and f.locked and f.locked != released_lock):
                mover.keys()
                mover.d.release_lock()
                released_lock = f.locked
            # The receipt can arrive before aggro or lock flags clear. Only
            # allow receipt processing here, never a fresh F or movement.
            receipt_only = (pickup.mimic is not None and (cleared or f.in_battle is False)
                            and sample and (box.id in sample.complete or box.id not in sample.active))
            if cleared:
                if receipt_deadline is None:
                    receipt_deadline = now + 2
                if now >= receipt_deadline and not (sample and box.id in sample.complete):
                    self.log(f"宝箱 #{number} · 目标已清空，领取未确认，保留待复查")
                    return False
            if walk is not None and not cleared and exploring(f) and not f.mounted:
                awaiting_result = (sample and pickup.last_press is not None
                                   and 0 <= sample.ms - pickup.last_press < 1800)
                if not receipt_only and not awaiting_result:
                    walk.check_timeout(now)
            if not sample or not (receipt_only or (not cleared and exploring(f))):
                mover.keys()
                retry_since = None
                f = mover.next(f)
                continue
            if box.id in sample.complete:
                mover.keys()
                self.log(f"已确认宝箱 #{number} 已领取")
                return True
            if sample.active.get(box.id) != box:
                mover.keys()
                if pickup.last_press is not None and box.id not in sample.active:
                    if last_sample != sample.ms:
                        missing += 1
                        last_sample = sample.ms
                    if missing >= 3:
                        self.log(f"宝箱 #{number} 按 F 后已从可领取列表移除")
                        return True
                    f = mover.next(f)
                    continue
                self.log(f"宝箱 #{number} 刷新位置或状态已变化，跳过")
                return False
            missing = 0
            foot = flight_feet(f)
            dist = box.distance(foot)
            pickup.observe(sample)
            prompt = sample.ready == box.id or box.id in sample.choices
            level = -1.2 <= foot.y - box.y <= 3.5
            near = dist <= 6.5 and level
            # A successful F can hide the prompt before the server removes
            # the chest. Keep reading and braking, without steering back at
            # it in the meantime. A confirmed pickup returns immediately.
            pending = (pickup.last_press is not None and (not f.mounted or in_key_range(box, f))
                       and 0 <= sample.ms - pickup.last_press < PICKUP_RECEIPT_MS)
            if box.kind == "ChestSilver" and not pickup.walk_silver and f.foot_sweep and not f.swimming:
                # A prompt on foot at the destination is usable without
                # remounting. In flight, allow the normal receipt window first.
                on_ground = (f.mount == 0 and f.grounded is True and prompt
                             and dist <= 4 and abs(foot.y - box.y) <= 2)
                retry = (f.mounted and f.mount_feet and not pending and dist <= 5.5
                         and -2 <= foot.y-box.y <= 6.5 and getattr(mover, "fixed_pickup", False) is True
                         and (pickup.presses >= 2 or retries >= 4 or stalled_steps >= 2))
                if on_ground or retry:
                    mover.keys()
                    pickup.walk_silver = True
                    walk = PickupWalk(pickup)
                    self.log(f"{pickup.label} · 日常宝箱改为步行领取，复核落脚位置和交互提示")
            if pickup.on_foot:
                if walk is None:
                    walk = PickupWalk(pickup)
                if f.mounted:
                    try:
                        f = pickup.land(mover, f, sample)
                    except RetrySegment as exc:
                        if not pickup.walk_silver:
                            raise
                        raise RuntimeError(f"{exc} · 日常宝箱未确认领取，停在原地") from exc
                    aim.reset()
                    continue
                if not f.mounted and (dist <= 8 or prompt or pickup.dismount_ms is not None or pending):
                    # The mounted menu can persist through the T animation.
                    # Wait for actual ground contact and reselect the live object.
                    if (pending or not pickup.ready_on_foot(f, sample)
                            or (not prompt and pickup.last_press is not None
                                and sample.ms-pickup.last_press < 1800)):
                        mover.keys()
                    elif prompt:
                        mover.keys()
                        if pickup.presses >= PICKUP_ATTEMPTS:
                            raise PickupStalled(f"{pickup.label} · 多次确认交互未生效")
                        pickup.press(mover, sample, f)
                    elif dist <= 8:
                        walk.step(mover, f, sample)
                    else:
                        mover.keys()
                    f = mover.next(f)
                    continue
            if not f.mounted:
                mover.keys()
                retry_since = None
                if pending:
                    f = mover.next(f)
                    continue
                self.log(f"宝箱 #{number} · 先上坐骑，再确认领取提示")
                unmounted_ms = sample.ms
                f = mover.board(f)
                if not f.mounted:
                    self.log(f"宝箱 #{number} · 未确认骑乘，保留待领取状态")
                    return False
                # A summon can move the hero and change the selected item.
                approach = PickupApproach(box, zones)
                nearby_since = None
                settled = faced = False
                walking_until = 0
                landing = Touchdown()
                aim.reset()
                continue
            if unmounted_ms is not None:
                if sample.ms <= unmounted_ms:
                    f = mover.next(f)
                    continue
                unmounted_ms = None
            # F can hide the prompt before the receipt arrives. Only
            # move on distinct, fresh snapshots of the same active chest.
            close = (f.foot_sweep and f.mount_feet and not f.swimming and dist<=3.5
                     and -1.2<=foot.y-box.y<=PICKUP_KEY_HEIGHT and not pending)
            fixed = getattr(mover, "fixed_pickup", False) is True
            if fixed and prompt:
                mover.keys()
                retry_since = None
                pickup.press(mover, sample, f)
                if pickup.presses >= PICKUP_ATTEMPTS and not pending and sample.ms != pickup.last_press:
                    break
                f = mover.next(f)
                continue
            if (fixed and not pending and f.foot_sweep and f.mount_feet and not f.swimming
                    and dist <= 5.5 and -2 <= foot.y-box.y <= 6.5):
                close = True
            if close and (not prompt or pickup.presses-previous_presses>=2 and sample.ready==box.id):
                mover.keys()
                if retry_since is None or sample.ms<retry_since:
                    retry_since=sample.ms
                if sample.ms-retry_since < (80 if fixed else 850):
                    f=mover.next(f)
                    continue
                limit = 14 if fixed else 2
                if retries>=limit or pickup.presses>=PICKUP_ATTEMPTS:
                    break
                retries+=1
                previous_presses=pickup.presses
                self.log(f"宝箱 #{number} 未确认领取 · 水平 {dist:.2f} m，高差 {foot.y-box.y:+.2f} m"
                         f" · 骑乘换位重试 {retries}/{limit}")
                f,moved=mover.retry_pickup(f,pickup,self.feed,zones,retries)
                retry_since=nearby_since=None
                approach=PickupApproach(box,zones)
                if fixed and not moved:
                    stalled_steps+=1
                    if stalled_steps>=4:
                        self.log(f"宝箱 #{number} · 连续微调未能靠近，未确认领取")
                        break
                elif moved:
                    stalled_steps=0
                if not fixed and not moved and f.mounted and exploring(f) and box.distance(flight_feet(f))>3.5:
                    self.log(f"宝箱 #{number} 未找到安全的返回通道，保留待领取状态")
                    break
                continue
            retry_since=None
            if prompt or pending:
                mover.keys()
                nearby_since = None
                if prompt:
                    pickup.press(mover, sample, f)
                f = mover.next(f)
                continue
            if pickup.stop:
                # Stay within the last swept approach. Never seek the hidden
                # marker beyond the end or synthesize alternate side routes.
                if nearby_since is None:
                    nearby_since = now
                if now - nearby_since > 10:
                    self.log(f"宝箱 #{number} 骑乘停点未出现交互提示，保留待领取状态")
                    break
                if (foot.tracking_feet and pickup.stop.flat(foot) <= .55
                        and foot.y > pickup.stop.y + .25 and not f.mount_floor):
                    # Resume a verified vertical finish after a missed prompt.
                    # Never dive below the saved stop to chase the marker.
                    mover.keys({vk.VK_CONTROL})
                    try:
                        f = mover.next(f)
                    finally:
                        mover.keys()
                    continue
                if (pickup.stop.flat(foot) > .35 and box.distance(foot) > box.distance(pickup.stop)
                        and not approach.braking(f, now)):
                    mover.keys(mover.direction(foot, pickup.stop))
                    mover.d.pause(.055)
                mover.keys()
                f = mover.next(f)
                continue
            if (
                not level
                or dist > 7
                or (settled and sample.floor is False)
            ):
                settled = faced = False
                walking_until = 0
                landing = Touchdown()
                nearby_since = None
                aim.reset()
            if approach.braking(f, now):
                mover.keys()
                f = mover.next(f)
                continue
            aligned = not approach.pad or approach.pad.distance(f) <= 0.85
            if (
                level
                and near
                and not approach.targets
                and dist <= 7
                and not approach.blocked
                and (settled or aligned)
            ):
                if nearby_since is None:
                    nearby_since = now
                if not settled:
                    settled = landing.check(f, sample)
                    if not settled and now - nearby_since < 2.5:
                        descend = not (f.mount_floor or sample.floor or landing.released)
                        mover.keys({vk.VK_CONTROL} if descend else set())
                        f = mover.next(f)
                        continue
                if settled and not faced and now - nearby_since < 4:
                    mover.keys()
                    if not f.forward or not aim.align_point(f, box, mover.d.turn, self.log):
                        f = mover.next(f)
                        continue
                    faced = True
                    nearby_since = now
                    if dist >= 0.65 and not any(crosses(f, box, z) for z in zones):
                        self.log(f"宝箱 #{number} 已停稳，靠近宝箱，出现目标提示立即拾取")
                        walking_until = time.monotonic() + PICKUP_FORWARD_SECONDS
                if settled and faced and now - nearby_since < 1.2:
                    if time.monotonic() < walking_until and dist >= 0.65:
                        mover.keys({ord("W")})
                    else:
                        mover.keys()
                    if walking_until and time.monotonic() >= walking_until:
                        mover.keys()
                        walking_until = 0
                    f = mover.next(f)
                    continue
                approach.blocked = True
            else:
                nearby_since = None
            if not f.forward:
                mover.keys()
                f = mover.next(f)
                continue
            if dist > 45:
                break
            keys = None if approach.blocked else approach.steer(f, now)
            if keys is None:
                mover.keys()
                faced = False
                walking_until = 0
                landing = Touchdown()
                settled = False
                aim.reset()
                nearby_since = None
                approach.blocked = False
                if not approach.retry(f):
                    if near:
                        mover.keys()
                        f = mover.next(f)
                        continue
                    break
                self.log(
                    f"宝箱 #{number} 未匹配目标提示（读取值 {sample.ready}，水平 {dist:.1f} m，高差 {f.y - box.y:+.1f} m），从侧面靠近 · {approach.attempt}/4"
                )
                approach.reset()
                continue
            approach.apply(mover, keys, f)
            f = mover.next(f)
        mover.keys()
        if (not pickup.on_foot and getattr(mover,"fixed_pickup",False) is True and f.world == box.world
                and box.distance(flight_feet(f)) <= 5.5 and -2 <= flight_feet(f).y-box.y <= 6.5):
            fresh = self.feed.sample(f)
            if fresh and box.id in fresh.complete:
                self.log(f"已确认宝箱 #{number} 已领取")
                return True
            if isinstance(self.feed, ChestFeed):
                self.log(f"宝箱 #{number} · 原地重新核对提示和领取记录")
                baseline = fresh.ms if fresh else -1
                for _ in range(12):
                    f = mover.d.wait(after=f.seq, timeout=2)
                    if f.world != box.world or not exploring(f) or f.in_battle:
                        break
                    fresh = self.feed.sample(f)
                    if fresh is None or fresh.ms <= baseline:
                        continue
                    baseline = fresh.ms
                    if box.id in fresh.complete:
                        self.log(f"已确认宝箱 #{number} 延迟领取")
                        return True
                    if (not pickup.on_foot and fresh.ready == box.id and pickup.presses < PICKUP_ATTEMPTS
                            and fresh.active.get(box.id) == box):
                        pickup.press(mover, fresh, f)
            raise RuntimeError(f"宝箱 #{number} 仍在附近但未确认领取，停在原地，不传送到下一站")
        if pickup.on_foot and exploring(f) and f.world == box.world:
            raise PickupStalled(f"{pickup.label} · 步行交互超时")
        self.log(f"未确认宝箱 #{number} 领取，已按 F {pickup.presses} 次，保留未确认状态")
        return False


def run_path_test(driver, layouts, avoid, log):
    """Visit the preview's frozen stops and transfers, without entering pickup logic."""
    if len(layouts) != 1:
        raise ValueError("请选择一张地图测试宝箱路径")
    world, layout = next(iter(layouts.items()))
    if world not in WORLDS:
        raise ValueError("宝箱测试地图无效")
    boxes = {b.id:b for b in (Chest(*row) for row in layout["boxes"])
             if b.world == world and b.kind in TARGET_KINDS
             and all(abs(v) <= 10000 for v in (b.x, b.y, b.z))}
    boxes = remaining(boxes, {})
    nodes = transfer_nodes(world)
    legs = layout["legs"]
    if not legs or any(ident not in boxes or (node is not None and node not in nodes)
                       for ident, node in legs):
        raise ValueError("宝箱测试路径已变化，请刷新后重试")
    driver.departing = False
    driver.mount_mode = (rotation.load_book().current or rotation.DEFAULT).mount_mode
    log(f"测试路径 · {WORLDS[world]} · {len(legs)} 个宝箱 · 不开箱、不战斗")
    previous = None
    for i, (ident, node) in enumerate(legs, 1):
        driver.deadline = time.monotonic() + 180
        goal = driver.spot = boxes[ident].point
        f = driver.wait(lambda v: v.mode == "play" and v.mount >= 0 and v.forward,
                        any_world=True, timeout=12, msg="等待角色返回大世界")
        if node is not None:
            driver.transfer(goal, f, node)
            previous = nodes[node]
        elif f.world != world:
            raise ValueError("跨地图测试缺少首个传送点")
        driver.wait(lambda v: v.world == world and v.mode == "play" and v.mount >= 0 and v.forward,
                    timeout=30, msg="传送后未能确认目标地图")
        mover = FixedTravel(driver, log, transit=True)
        mover.route_test = True
        mover.test_origin = previous
        mover.departure = node is not None
        mover.zones = approach_zones(goal) if avoid else ()
        mover.chest_number = i
        log(f"宝箱测试 {i}/{len(legs)} · {goal.title}{mover.chest_number}")
        mover.run()
        previous = goal
    driver.finish_summary = f"宝箱路径测试完成 · 经过 {len(legs)} 处，未执行拾取"
    log(driver.finish_summary)


def execute(driver, token, avoid, log, *, test_path=False, task_ids=()):
    if (
        not isinstance(token, str)
        or len(token) != 32
        or any(v not in "0123456789abcdef" for v in token)
    ):
        raise ValueError("无效的宝箱会话")
    driver.pet = None
    feed = ChestFeed()
    feed.file = feed.file.with_name(token + ".txt")
    snapshot = feed.file.with_suffix(".route.json")
    layouts = ({int(w): data for w, data in json.loads(snapshot.read_text("utf8")).items()}
               if snapshot.is_file() else {})
    if test_path:
        return run_path_test(driver, layouts, avoid, log)
    plan = rotation.load()
    driver.mount_mode = plan.mount_mode
    collector = Collector(feed, avoid, log, plan=plan, task_ids=task_ids)
    collector.layouts = layouts
    run_worlds(driver, collector)


def exit_water(driver, frame, log):
    goal = Spot(frame.world, 0, "宝箱", "宝箱", 0, frame.x, frame.y, frame.z)
    nodes = {k: n for k, n in transfer_nodes(frame.world).items() if n.id not in BOSSES}
    node = recovery_node(nodes, frame, goal, ())
    log(f"宝箱路线结束时落水 · 传送至 #{node}")
    driver.spot = goal
    driver.transfer(goal, frame, node)


def run_worlds(driver, collector):
    from model import read

    initial = read()
    world = initial.world
    if world not in WORLDS:
        raise ValueError("请先进入新芽山谷或弗利斯城邦")
    driver.spot = Spot(world, 0, "宝箱", "宝箱", 0, initial.x, initial.y, initial.z)
    total = 0
    day = collector.daily.today()
    pending = set()
    for dest in [world, *[w for w in WORLDS if w != world]]:
        driver.deadline = time.monotonic() + 180
        f, sample = collector.snapshot(driver)
        landed = None
        if dest != f.world:
            nodes = transfer_nodes(dest)
            known = sample.remote
            history = collector.daily.read()
            if known is not None and not remaining(known, history):
                pending.update((dest, k) for k, box in known.items() if in_boss_zone(box))
                collector.log(f"{WORLDS[dest]} · 没有可安全前往的未领取宝箱")
                continue
            boxes = {
                b.id: b for b in {**(sample.collected or {}), **history}.values()
                if b.world == dest
            }
            boxes.update(known or {})
            import daily_chests
            if daily_chests.supports(dest, nodes):
                board = daily_chests.Board(dest, remaining(known or {}, history), history, nodes,
                                           avoid=collector.avoid)
                legs = board.route(collector.avoid)
            elif getattr(getattr(driver, "mixed", None), "enabled", False) is True:
                pending_boxes = remaining(known or {}, history)
                legs = plan(pending_boxes, nodes, collector.avoid) if pending_boxes else []
            else:
                legs, _ = route_layout(dest, boxes, nodes, collector.avoid, frozen=collector.layouts.get(dest))
            if getattr(getattr(driver, "mixed", None), "enabled", False) is True:
                from mixed_sweep import map_order
                legs = map_order(legs)
            preview = next(pending_legs(legs, remaining(known or {}, history)), None)
            if preview and preview.node is not None:
                goal = preview.spot
                landed = preview.node
            elif preview:
                goal = preview.spot
                landing, _ = sweep.best_transfer(
                    [n for n in nodes.values() if n.id not in sweep.BORDERS],
                    goal, approach_zones(goal) if collector.avoid else (),
                )
                if landing is None:
                    raise ValueError("当前地图没有可用的宝箱传送点")
                landed = landing.id
            else:
                # No remote cache yet. Enter the map through a normal node,
                # then rebuild the route from its local dynamic objects.
                node = next(n for n in nodes.values() if n.id not in BOSSES)
                landed = node.id
                goal = Spot(dest, 0, "宝箱", "宝箱", 0, node.x, node.y, node.z)
            collector.log(f"跨图前往{WORLDS[dest]} · 传送点 #{landed}")
            driver.spot = goal
            driver.transfer(goal, f, landed)
            driver.wait(
                lambda v, dest=dest: (
                    v.world == dest
                    and v.mode == "play"
                    and v.groups_ready
                    and v.team
                    and v.mount >= 0
                ),
                30,
                "跨图后角色数据尚未恢复",
            )
            driver.pause(0.7)
            f, sample = collector.snapshot(driver)
        if f.world != dest:
            raise RuntimeError("未到达宝箱所在地图")
        while True:
            pending.update((dest, k) for k in sample.active)
            history = collector.daily.read()
            stops = remaining(sample.active, history)
            collector.log(f"{WORLDS[dest]} · 宝箱扫荡 {len(stops)} 个")
            try:
                driver.replay_on_reset = True
                total += collector.run(driver, dest, stops, landed)
                break
            except DailyReplay:
                driver.replay_on_reset = False
                driver.release_inputs()
                driver.deadline = time.monotonic() + 180
                total += sum(w == dest and (w, k) not in history for w, k in collector.daily.read())
                f, sample = collector.snapshot(driver)
                landed = None
                collector.log("月卡处理后从本段传送点重走，跳过已领取宝箱")
            finally:
                driver.replay_on_reset = False
    # A planned transfer (including cross-map) already handles a wet
    # departure. Only the last stop has no following leg to do so.
    if total:
        last = driver.wait(lambda v: v.mode == "play" and v.mount >= 0)
        if last.swimming is True and last.mount == 0 and last.in_battle is False:
            exit_water(driver, last, collector.log)
    driver.finish_summary = f"两图宝箱扫荡结束 · 本次确认领取 {total} 个"
    if day == collector.daily.today():
        # A clean worker exit can still include skipped or unconfirmed pickups.
        missing = pending - collector.daily.read().keys()
        collector.daily.set_finished(not missing)
        driver.finish_summary += f" · 未确认或跳过 {len(missing)} 个"
    collector.log(driver.finish_summary)
