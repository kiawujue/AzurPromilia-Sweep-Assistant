"""Dynamic overworld chest data and standalone system route."""

import json
import math
import time
from dataclasses import dataclass, replace
from datetime import date
from functools import partial
from pathlib import Path
from uuid import uuid4

import win32con as vk

import chest_routes
import rotation
import route_preview
from userdata import precise_navigation, read_strict_height
import safe_route
import sharing
import sweep
import terrain_routes
from aiming import Aim
from boss_avoid import contains, crosses, zones_for
from bridge import Endpoint
from following import PLUNGE_HEIGHT, XYZ
from model import BASE, BOSSES, DATA, ROOT, WORLDS, Spot, transfer_nodes
from travel import (
    ChestFlightStalled,
    DailyReplay,
    DepartureBlocked,
    FlightMotion,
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

NAMES = {
    "Chest": "野生宝箱",
    "ChestWooden": "木宝箱",
    "ChestSilver": "银宝箱",
    "ChestIron": "铁宝箱",
    "ChestGold": "金宝箱",
}


@dataclass(frozen=True)
class Chest:
    world: int
    id: int
    kind: str
    x: float
    y: float
    z: float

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


def decode(line, f):
    local, _, other = line.strip().partition("|")
    header, *rows = local.split(";")
    world, hero, ms, ready, *ground = map(int, header.split(","))
    if world != f.world or hero != f.current or f.motion_ms is None or abs(ms - f.motion_ms) > 350:
        raise ValueError("宝箱与角色数据未同步")
    collected = {}
    active, complete = parse_boxes(world, rows, collected)
    remote = None
    if other:
        origin, *rows = other.split(";")
        if int(origin) in WORLDS and int(origin) != world:
            remote, _ = parse_boxes(int(origin), rows, collected)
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


def parse_boxes(world, rows, collected=None):
    active, complete = {}, set()
    for row in rows:
        ident, kind, x, y, z, status = row.split(",")
        ident = int(ident)
        if kind not in NAMES or ident <= 0:
            continue
        if status == "0":
            complete.add(ident)
        if status == "1" or (status == "0" and collected is not None):
            box = Chest(world, ident, kind, float(x), float(y), float(z))
            if all(math.isfinite(v) for v in (box.x, box.y, box.z)):
                if status == "1":
                    active[ident] = box
                else:
                    collected[world, ident] = box
    return active, complete


class ChestFeed(Endpoint):
    manifest = """[mod]
api=azlua1
id=kibo.chestscan
name=野外宝箱识别
version=0.1.0
description=只读野外宝箱与互动提示
entry=main.lua
enabled=true
""".encode()

    def __init__(self, root=ROOT):
        self.folder = root / "mods/kibo.chestscan"
        self.file = root / "state/kibo.chestscan" / (uuid4().hex + ".txt")
        self.source = None

    def __enter__(self):
        code = (BASE / "chest_scan.lua").read_text("utf-8-sig")
        bridge = (
            (BASE / "skill_bridge.lua")
            .read_text("utf-8-sig")
            .replace("kibo.skillscan", "kibo.chestscan")
            .replace("elapsed<0.025", "elapsed<0.06")
        )
        self.publish(
            (
                f"local output='{self.file.name}'\nlocal keep=1\nlocal script=[==[\n"
                + code
                + "\n]==]\n"
                + bridge
            ).encode()
        )
        return self

    def __exit__(self, *_):
        self.close()
        self.file.unlink(missing_ok=True)
        self.file.with_suffix(".route.json").unlink(missing_ok=True)

    def sample(self, f):
        try:
            if 0 <= time.time() - self.file.stat().st_mtime < 0.4:
                sample = decode(self.file.read_text("utf-8-sig"), f)
                signature = (date.today(), f.world, sample.active, sample.remote, sample.collected)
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
    return tuple(z for z in zones_for(goal.world) if not contains(goal, z))


def plan(active, nodes, avoid, origin=None):
    return sweep.plan(
        origin,
        [active[key].point for key in sorted(active)],
        initial=origin is None,
        preview_nodes=nodes,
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

    def numbers(self, world, points=()):
        # Keep display order separate from confirmed pickups and route IDs.
        path = self.folder / f"numbers-{world}.json"
        today = self.today().isoformat()
        ids = []
        try:
            day, saved = json.loads(path.read_text("utf8"))
            if day == today and isinstance(saved, list) and all(type(i) is int for i in saved):
                ids = list(dict.fromkeys(saved))
        except (OSError, ValueError, TypeError):
            pass
        numbers = {ident: n for n, ident in enumerate(ids, 1)}
        for point in points:
            numbers.setdefault(point.line, len(numbers) + 1)
        if len(numbers) != len(ids):
            path.parent.mkdir(parents=True, exist_ok=True)
            sharing.write_json(path, [today, list(numbers)])
        return numbers

    def read(self):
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
        path = self.path()
        saved = self.read()
        if saved.get((box.world, box.id)) == box:
            return
        saved[box.world, box.id] = box
        path.parent.mkdir(exist_ok=True, parents=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps([[b.world, b.id, b.kind, b.x, b.y, b.z] for b in saved.values()]), "utf8"
        )
        tmp.replace(path)


def remaining(active, history):
    return {i: b for i, b in active.items() if (b.world, i) not in history}


def route_layout(world, boxes, nodes, avoid, *, frozen=None):
    """Resolve the same ordered legs for the chart, cross-map entry and pickup."""
    book = chest_routes.library(world)
    # The first system leg must have a real landing ID. A live player
    # coordinate can be on the same pad but cannot identify a transfer.
    origin = None
    if frozen:
        if book.selected != frozen["selected"]:
            raise ValueError("宝箱路径已切换，请重新开始扫荡")
        origin = XYZ(*frozen["start"]) if frozen["start"] else None
        saved = {row[1]: Chest(*row) for row in frozen["boxes"]}
        if any(b.world != world or (k in boxes and boxes[k] != b) for k, b in saved.items()):
            raise ValueError("宝箱位置已变化，请刷新路线")
        tracks = {leg.spot.line: leg.recording for leg in chest_routes.recorded(book, saved, nodes)}
        legs = [sweep.Leg(saved[k].point, 0, node, tracks.get(k)) for k, node in frozen["legs"]]
    elif book.selected == "system":
        legs, origin = chest_routes.saved_layout(world, boxes, nodes) or ([], None)
    else:
        legs = chest_routes.recorded(book, boxes, nodes)
    known = {leg.spot.line for leg in legs}
    rest = {k: b for k, b in boxes.items() if k not in known}
    if rest:
        legs.extend(plan(rest, nodes, avoid, legs[-1].spot if legs else origin))
    return legs, origin


def freeze_layout(world, boxes, legs, origin):
    return {
        "selected": chest_routes.library(world).selected,
        "start": [origin.x, origin.y, origin.z] if origin else None,
        "boxes": [[world, b.id, b.kind, b.x, b.y, b.z] for b in boxes.values()],
        "legs": [[leg.spot.line, leg.node] for leg in legs],
    }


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
        return daily_chests.Board(world, remaining(active, history), history).route(avoid)
    boxes = {b.id: b for b in history.values() if b.world == world}
    boxes.update(active)
    legs, _ = route_layout(world, boxes, transfer_nodes(world), avoid)
    return list(pending_legs(legs, remaining(active, history)))


SIDE_RADIUS = 5.0
PICKUP_RADIUS = 2.1
PICKUP_KEY_RANGE = 10.0
PICKUP_KEY_HEIGHT = 5.0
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
    box: Chest
    number: int
    last_press: int | None = None
    presses: int = 0
    last_scroll: int | None = None
    last_menu: tuple = ()
    scroll_attempts: int = 0
    stop: XYZ | None = None

    def press(self, mover, sample, frame=None):
        target = self.box.id
        if sample.active.get(target) != self.box or target in sample.complete:
            return
        if self.presses >= PICKUP_ATTEMPTS or (self.last_press is not None and sample.ms - self.last_press < PICKUP_INTERVAL_MS):
            return
        menu = (sample.choices, sample.selected)
        if self.last_scroll is not None:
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
            mover.log(f"宝箱 #{self.number} · 滚轮选择交互项 {sample.selected + 1} → {index + 1}")
            return
        # A prompt can end replay before Travel.report() runs. Keep checking
        # the actual motion after key-up, including while F is being confirmed.
        if (frame is not None and frame.mount == 6 and mover.used_forward
                and mover.pickup_motion is None):
            mover.pickup_motion = PickupMotion()
            mover.pickup_motion.observe(frame, time.monotonic())
        mover.d.key(ord("F"))
        self.last_press = sample.ms
        self.presses += 1
        mover.log(f"宝箱 #{self.number} · 已选中目标并按 F · 等待领取确认")


class PickupReached(Exception):
    """Hand off to the pickup loop without flying back to the map pin."""

    def __init__(self, frame):
        super().__init__()
        self.frame = frame


class ChestTravel(Travel):
    """Suspend movement and pickup until the party is back out of combat."""

    mounted_route = True
    pickup = None
    leg_goal = None
    pickup_motion = None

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
        return motion.auto_flying or (self.used_forward and motion.steady_forward)

    def brake_pickup(self, f):
        if self.used_forward:
            self.cancel_auto_flight(self.pickup_motion)
            # Require new evidence after the tap. A normal run-out must not
            # trigger a second input, even if another F response arrives late.
            self.pickup_motion = PickupMotion()
            self.pickup_motion.observe(f, time.monotonic())
        else:
            self.pickup_motion = None
            self.log("宝箱领取后仍在前飞，短按 S 刹停")
            self.d.key(ord("S"))

    def replay_speed(self, f, keys, runway, now, *, rejoining=False):
        # Leave room to brake before a covered chest. The last straight
        # stretch may look long even when the stop is against a wall.
        if f.mounted:
            if self.pickup:
                runway = min(runway, self.pickup.box.distance(f))
                if self.pickup.stop and self.pickup.stop.flat(f) < 50:
                    runway = 0
            if runway < max(24., max(10., f.mount_speed or 0.) * f.sprint_duration + 8.):
                runway = 0
        super().replay_speed(f, keys, runway, now, rejoining=rejoining)

    def needs_battle(self, frame):
        return frame.in_battle is True

    def finish_battle(self, frame):
        self.keys()
        if frame.in_battle is None:
            frame = self.d.wait(lambda v: v.in_battle is not None and v.mount >= 0)
        if not frame.in_battle:
            return frame
        self.log("野生宝箱 · 进入战斗，暂停拾取并执行当前战斗方案")
        if frame.mounted:
            frame = self.dismount(for_combat=True, only_if=lambda v: v.in_battle is True)
            if frame.in_battle is False:
                return frame
        return super().finish_battle(frame)

    def board(self, f):
        for _ in range(3):
            if f.in_battle is not False:
                f = self.finish_battle(f)
            if f.mounted:
                return f
            f = self.restore_ride(f, initial=True)
            if f.in_battle is False:
                if f.mounted:
                    return f
                break
        raise RetrySegment("宝箱导航中连续骑乘失败")

    def fly(self, f, goal, zones, samples=None, *, edited=False):
        self.zones = zones
        if self.auto_terrain and samples and not edited:
            samples = list(terrain_routes.erase_loops(samples))
        if f.in_battle is not False:
            f = self.finish_battle(f)
        self.direct_system_leg = True
        if self.rejoin_route and samples and not self.departure:
            # Keep the actual chest-to-chest line. Replay chooses where to board.
            path = safe_route.Flight(samples, False, edited=edited)
        else:
            targets = (samples[1:] or samples) if samples else [goal]
            if f.mounted or not short_ground_leg(f, targets):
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
            if frame.in_battle is not False:
                frame = self.finish_battle(frame)
            if not frame.mounted and short_ground_leg(frame, [self.leg_goal]):
                return frame
        return self.board(frame)

    def motion_frame(self, f):
        # A held approach key must not survive an entire reader stall.
        if self.held and not getattr(self, "flying", False):
            try:
                return self.d.wait(after=f.seq, timeout=0.16, timeout_error=TimeoutError)
            except TimeoutError:
                self.keys()
        return super().motion_frame(f)

    def next(self, f):
        frame = super().next(f)
        if not getattr(self, "flying", False) and self.pickup_running_on(frame):
            self.brake_pickup(frame)
        # Stop steering as soon as interaction starts. collect() confirms the pickup.
        if getattr(self, "flying", False) and self.pickup and exploring(frame):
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

    def __init__(self, feed, avoid, log, daily=None, *, plan=rotation.DEFAULT):
        self.daily = daily or Daily()
        self.feed = feed
        self.avoid = avoid
        self.log = log
        self.plan = plan
        self.strict = precise_navigation()
        self.strict_height = read_strict_height()
        self.layouts = {}

    def mover(self, driver):
        mover = ChestTravel(driver, self.log, transit=True)
        mover.strict = self.strict
        mover.strict_height = self.strict_height
        mover.battle_check = partial(driver.finish_chest_battle, self.plan)
        return mover

    def after_pickup(self, mover):
        # Watch for a mimic and automatic flight in the same window, even
        # after the last chest. A corrective tap never restarts the timer.
        def ready(f):
            if f.mode == "play" and f.mount >= 0 and f.in_battle is True:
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

        frame = driver.wait(ready, timeout=12, msg="未收到当前地图的宝箱数据，请重新打开野生宝箱页")
        return frame, latest

    def run(self, driver, world, stops, landed=None):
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
            board = daily_chests.Board(world, stops, history, nodes)
            legs, start = board.route(self.avoid), None
        elif fresh:
            legs, start = plan(stops, nodes, self.avoid), None
        else:
            legs, start = route_layout(world, boxes, nodes, self.avoid, frozen=self.layouts.get(world))
        tracks = {leg.spot.line: leg.recording for leg in legs}
        shape = None
        if not board and not fresh and chest_routes.library(world).selected == "system":
            shape = chest_routes.geometry(world, legs, nodes, start)
            if shape.error:
                raise ValueError(shape.error)
            tracks = {edge.knots[-1].line: edge for edge in shape.execution_edges()}
        numbers = board.live_numbers() if board else self.daily.numbers(world, [leg.spot for leg in legs])
        if board and board.system:
            for ident in sorted(stops.keys() - tracks.keys()):
                number = numbers.get(ident, ident)
                self.log(f"宝箱 #{number} · 暂无可用的避障路线，保留未领取状态，等待重新生成")
        pending = pending_legs(legs, stops)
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
            if step.node is not None:
                pending_node = step.node
            ident = step.spot.line
            box = stops[ident]
            if sample.active.get(ident) != box or (world, ident) in self.daily.read():
                checkpoint(driver, f"野生宝箱 #{ident} 跳过")
                continue
            number = numbers.get(ident, ident)
            node, pending_node = pending_node, None
            section = tracks[ident]
            just_landed = arrival_node
            arrival_node = None
            join_from, previous_pickup = previous_pickup, None
            self.log(f"宝箱 {i}/{len(stops)} · #{number} · 距离 {box.distance(f):.1f} 米")
            # A skipped or failed pickup cannot provide the departure
            # position for the next chest-to-chest recording.
            # A transfer inherited from a skipped stop belongs to that stop,
            # not to this recording. Only the immediately preceding pickup
            # can supply the start of a direct leg.
            if (i > 1 and board and board.system and legs[indices[ident]].node is None
                    and (node is not None or join_from != indices[ident] - 1)):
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
                pickup = PickupInput(box, number)
                mover.navigation = route_preview.Navigation.for_chest(
                    ident, section, spot=goal, number=number, transfer=node is not None or just_landed is not None)
                mover.zones = zones
                try:
                    if opener_pending and f.mount == 0:
                        f = driver.prepare_opener(self.plan, f, departure=True)
                        opener_pending = False
                    if node is not None and (recovery or node != just_landed):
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
                    if opener_pending:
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
                    elif section is not None:
                        path = [f, *safe_route.departure_targets(section)]
                    if path:
                        end = path[-1]
                        # A generated side stop may be outside the covered
                        # marker. Do not turn the last metres into a wall chord.
                        stop = terrain_routes.hover_stops(world).get(terrain_routes.position(box))
                        if stop and stop.distance(end) < .02:
                            pickup.stop = stop
                        target = replace(target, x=end.x, y=end.y, z=end.z)
                    plain = section is None or (
                        shape is not None and len(path) == 2 and not shape.changed(section)
                    )
                    nearby = (plain and not mover.departure and not self.strict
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
                    if not nearby:
                        segment_zones = approach_zones(target) if self.avoid else ()
                        mover.pickup = pickup
                        mover.pickup_feed = self.feed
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
                            node, section = board.restart(ident)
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
                except ChestFlightStalled as exc:
                    self.log(f"宝箱 #{number} · {exc}，保留未领取状态，跳过本次领取")
                    break
                except (MountUnavailable, RetrySegment) as exc:
                    mover.keys()
                    if recovery and not picked:
                        self.log(f"宝箱 #{number} 回传后仍受阻 · {exc} · 保留未领取状态，继续下一处")
                        f = driver.prepare_segment_retry()
                        if f.in_battle:
                            self.log(f"宝箱 #{number} · 直接传送离开战斗，不再重走")
                            driver.transfer(goal, f, node)
                        break
                    if isinstance(exc, RetrySegment):
                        f = driver.prepare_segment_retry()
                    else:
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
                            excluded = {node or just_landed} if isinstance(exc, DepartureBlocked) else ()
                            node, section = board.restart(ident, excluded=excluded)
                            if excluded:
                                self.log(f"宝箱 #{number} · 原位置无法起飞，改走 #{node} 的完整路线")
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
                        self.log(f"宝箱 #{number} · {unavailable}，继续下一处")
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
            checkpoint(driver, f"野生宝箱 #{number} 结束")
        self.log(
            f"{WORLDS[world]} · 已确认领取 {done}/{len(stops)} 个 · 未确认或跳过 {len(stops) - done} 个"
        )
        return done

    def collect(self, mover, f, box, zones, pickup=None):
        number = pickup.number if pickup else self.daily.numbers(box.world).get(box.id, box.id)
        pickup = pickup or PickupInput(box, number)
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
        while time.monotonic() < end:
            if f.world != box.world or f.mode != "play" or f.top_page != "pageMainCity":
                break
            if f.in_battle is True:
                mover.keys()
                nearby_since = None
                started = time.monotonic()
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
            if not sample or not exploring(f):
                mover.keys()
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
            prompt = sample.ready == box.id or box.id in sample.choices
            level = -1.2 <= foot.y - box.y <= 3.5
            on_foot = not f.mounted and short_ground_leg(f, [box])
            near = dist <= 6.5 and level
            # A successful F can hide the prompt before the server removes
            # the chest. Keep reading and braking, without steering back at
            # it in the meantime. A confirmed pickup returns immediately.
            pending = (pickup.last_press is not None and in_key_range(box, f)
                       and 0 <= sample.ms - pickup.last_press < PICKUP_RECEIPT_MS)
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
                or (settled and (sample.floor is False if f.mounted else f.grounded is not True))
            ):
                settled = faced = False
                walking_until = 0
                landing = Touchdown()
                nearby_since = None
                aim.reset()
            if f.mounted and approach.braking(f, now):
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
                and (settled or aligned or not f.mounted)
            ):
                if nearby_since is None:
                    nearby_since = now
                if not settled:
                    settled = landing.check(f, sample)
                    if not settled and now - nearby_since < 2.5:
                        descend = f.mounted and not (f.mount_floor or sample.floor or landing.released)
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
                if not f.mounted and (not on_foot or (not level and approach.attempt > 1)):
                    f = mover.board(f)
                approach.reset()
                continue
            if not f.mounted and not on_foot:
                f = mover.board(f)
                approach.reset()
                continue
            approach.apply(mover, keys, f)
            f = mover.next(f)
        mover.keys()
        self.log(f"未确认宝箱 #{number} 领取，已按 F {pickup.presses} 次，保留未确认状态")
        return False


def execute(driver, token, avoid, log):
    if (
        not isinstance(token, str)
        or len(token) != 32
        or any(v not in "0123456789abcdef" for v in token)
    ):
        raise ValueError("无效的宝箱会话")
    driver.pet = None
    plan = rotation.load()
    driver.mount_mode = plan.mount_mode
    feed = ChestFeed()
    feed.file = feed.file.with_name(token + ".txt")
    collector = Collector(feed, avoid, log, plan=plan)
    snapshot = feed.file.with_suffix(".route.json")
    if snapshot.is_file():
        collector.layouts = {int(w): data for w, data in json.loads(snapshot.read_text("utf8")).items()}
    run_worlds(driver, collector)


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
                collector.log(f"{WORLDS[dest]} · 今日列表已全部领取")
                continue
            boxes = {
                b.id: b for b in {**(sample.collected or {}), **history}.values()
                if b.world == dest
            }
            boxes.update(known or {})
            import daily_chests
            if daily_chests.supports(dest, nodes):
                board = daily_chests.Board(dest, remaining(known or {}, history), history, nodes)
                legs = board.route(collector.avoid)
            elif getattr(getattr(driver, "mixed", None), "enabled", False) is True:
                pending_boxes = remaining(known or {}, history)
                legs = plan(pending_boxes, nodes, collector.avoid) if pending_boxes else []
            else:
                legs, _ = route_layout(dest, boxes, nodes, collector.avoid, frozen=collector.layouts.get(dest))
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
            collector.log(f"{WORLDS[dest]} · 野生宝箱 {len(stops)} 个")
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
    if day == collector.daily.today():
        # A clean worker exit can still include skipped or unconfirmed pickups.
        collector.daily.set_finished(pending <= collector.daily.read().keys())
    driver.finish_summary = f"两图宝箱扫荡结束 · 本次确认领取 {total} 个"
    collector.log(driver.finish_summary)
