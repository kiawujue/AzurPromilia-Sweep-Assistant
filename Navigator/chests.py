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

import airpath
import chest_routes
import rotation
import route_preview
from userdata import precise_navigation, read_strict_height
import safe_route
import sharing
import sweep
from aiming import Aim
from boss_avoid import contains, crosses, zones_for
from bridge import Endpoint
from following import PLUNGE_HEIGHT, XYZ
from model import BASE, BOSSES, DATA, ROOT, WORLDS, Spot, transfer_nodes
from travel import (
    DailyReplay,
    MountUnavailable,
    RetrySegment,
    OpenerFailed,
    Travel,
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
PICKUP_INTERVAL_MS = 1500
SCROLL_INTERVAL_MS = 250
PICKUP_FORWARD_SECONDS = 0.5


def beside(box, f, radius):
    distance = box.distance(f)
    dx, dz = ((f.x - box.x) / distance, (f.z - box.z) / distance) if distance else (1, 0)
    return replace(box, x=box.x + radius * dx, z=box.z + radius * dz)


def can_plunge(f, box, zones):
    return (
        f.world == box.world
        and exploring(f)
        and f.mounted
        and f.y - box.y >= PLUNGE_HEIGHT
        and 2 <= box.distance(f) <= 6.5
        and not any(crosses(f, replace(box, x=f.x, z=f.z), z) for z in zones)
    )


def in_key_range(box, frame):
    return box.distance(frame) <= PICKUP_KEY_RANGE and abs(frame.y - box.y) <= PICKUP_KEY_HEIGHT


@dataclass
class PickupInput:
    box: Chest
    number: int
    last_press: int | None = None
    presses: int = 0
    last_scroll: int | None = None
    last_menu: tuple = ()
    scroll_attempts: int = 0

    def press(self, mover, sample):
        target = self.box.id
        if sample.active.get(target) != self.box or target in sample.complete:
            return
        if self.presses >= 3 or (self.last_press is not None and sample.ms - self.last_press < PICKUP_INTERVAL_MS):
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
            if self.scroll_attempts >= 3:
                return
            index = sample.choices.index(target)
            mover.d.scroll_interaction(-1 if index > sample.selected else 1)
            self.scroll_attempts += 1
            self.last_scroll = sample.ms
            self.last_menu = menu
            mover.log(f"宝箱 #{self.number} · 滚轮选择交互项 {sample.selected + 1} → {index + 1}")
            return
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

    pickup = None
    leg_goal = None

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
            path = (
                safe_route.flight(
                    f, samples or [f, goal], goal.world, self.departure, zones=zones, edited=edited
                )
                if zones or samples
                else None
            )
        try:
            self.leg_goal = goal
            self.flying = True
            if path:
                return self.replay(path, f)
            return self.approach(f, goal, keep_mount=True)
        except PickupReached as reached:
            return reached.frame
        finally:
            self.rejoin_route = False
            self.leg_goal = None
            self.flying = False
            self.keys()

    def cancel_landing(self, f, box, hero):
        # Only break the recovery of our own plunge, after a walkable landing.
        for index in range(2):
            if (
                f.grounded is not True
                or f.mounted
                or not exploring(f)
                or f.current != hero
                or f.world != box.world
                or abs(f.y - box.y) > 2
                or box.distance(f) > 7
                or not f.forward
            ):
                break
            if index == 0:
                self.log("已确认下落攻击着地，轻点移动键取消后摇")
            key = ord("AD"[index])
            if box.distance(f) > 2.8 and math.hypot(f.forward[0], f.forward[2]) >= 0.1:
                key = min(toward(f, box))
            self.hold(key, 0.065)
            self.d.pause(0.045)
            f = self.next(f)
        return f

    def plunge(self, f, box, zones=()):
        self.keys()
        if not can_plunge(f, box, zones):
            return f
        # Recheck after braking and immediately before pressing T.
        f = self.next(f)
        if not can_plunge(f, box, zones):
            return f
        self.log(f"宝箱侧面 {box.distance(f):.1f} 米，高差 {f.y - box.y:.1f} 米，核对下骑位置")
        f = self.dismount(plunge=True, only_if=lambda current: can_plunge(current, box, zones))
        if f.mounted:
            return f
        f = self.next(f)
        attacked = False
        hero = f.current
        if (
            exploring(f)
            and not f.mounted
            and f.grounded is False
            and f.y - box.y >= PLUNGE_HEIGHT - 5
            and 1.5 <= box.distance(f) <= 7
        ):
            self.log("确认下骑，单击左键下落")
            self.d.key("left")
            attacked = True
        # Let the descent finish before any approach or mount input.
        until = time.monotonic() + 25
        while not f.mounted and f.grounded is not True:
            if time.monotonic() >= until:
                raise RuntimeError("未确认下落着地，停止宝箱导航")
            f = self.next(f)
        if attacked:
            f = self.cancel_landing(f, box, hero)
        return f

    def resume_leg(self, frame):
        if self.leg_goal is not None:
            if frame.in_battle is not False:
                frame = self.finish_battle(frame)
            if not frame.mounted and short_ground_leg(frame, [self.leg_goal]):
                return frame
        return self.board(frame)

    def next(self, f):
        frame = super().next(f)
        # Stop steering as soon as interaction starts. collect() confirms the pickup.
        if getattr(self, "flying", False) and self.pickup and exploring(frame):
            box = self.pickup.box
            if frame.world == box.world and in_key_range(box, frame):
                sample = self.pickup_feed.sample(frame)
                if sample:
                    self.pickup.press(self, sample)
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


class LandingQuery(airpath.Query):
    script_name = "chest_landing.lua"

    def survey(self, mover, f, box):
        mover.keys()
        try:
            self.begin(f, box)
            until = time.monotonic() + 2
            while time.monotonic() < until:
                mover.d.pause(0.05)
                try:
                    data = self.output.read_text("utf-8-sig").strip()
                except (FileNotFoundError, PermissionError):
                    continue
                if data:
                    if data.startswith("ERR"):
                        raise ValueError(data[:100])
                    return data
            raise ValueError("落点查询超时")
        finally:
            self.close()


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
        self.step_distance = 0
        self.progress = time.monotonic()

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
            options.append((margin * 10 - r - pad.distance(f) * 0.1, pad))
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
        if self.coast is None:
            return False
        start, origin, since = self.coast
        if origin is None or math.hypot(f.x - origin.x, f.z - origin.z) > 0.12:
            self.coast = (start, f, now)
        elif now - since >= 0.12:
            self.coast = None
            return False
        if now - start >= 0.65:
            self.coast = None
            return False
        return True

    def apply(self, mover, keys, f):
        if not f.mounted:
            mover.sprint(f, keys, self.step_distance, time.monotonic())
        elif self.step_distance and keys.intersection(map(ord, "WASD")):
            # Release before reading another frame so a delayed sample cannot
            # keep steering the mount through and past the landing column.
            try:
                mover.keys(keys)
                mover.d.pause(min(0.26, 0.065 + self.step_distance * 0.045))
            finally:
                mover.keys()
            now = time.monotonic()
            self.coast = (now, None, now)
        else:
            mover.keys(keys)

    def steer(self, f, now):
        self.step_distance = 0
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
    """Require contact and stable positions under Ctrl before any pickup input."""

    def __init__(self):
        self.anchor = None
        self.since = None
        self.released = False

    def check(self, f, sample):
        if not f.mounted:
            return f.grounded is True
        if sample.floor is not True:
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
        # A mimic can enter battle just after the server confirms the box.
        # Check even on the last pickup of the last world.
        try:
            frame = mover.d.wait(
                lambda f: f.mode == "play" and f.mount >= 0 and f.in_battle is True,
                timeout=1.5,
                timeout_error=TimeoutError,
            )
        except TimeoutError:
            return
        if frame.in_battle is True:
            mover.finish_battle(frame)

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
            goal = driver.spot = box.point
            zones = approach_zones(goal) if self.avoid else ()
            picked = False
            for recovery in (False, True):
                mover = self.mover(driver)
                mixed = getattr(driver, "mixed", None)
                if mixed is not None and getattr(mixed, "enabled", False) is True:
                    mover.capture_check = mixed.monitor(None, self.avoid, ident)
                pickup = PickupInput(box, number)
                mover.navigation = route_preview.Navigation.for_chest(ident, section)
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
                        target = replace(target, x=end.x, y=end.y, z=end.z)
                    plain = section is None or (
                        shape is not None and len(path) == 2 and not shape.changed(section)
                    )
                    nearby = (plain and not mover.departure and not self.strict
                              and goal.dist(f) <= 7 and -PLUNGE_HEIGHT < goal.y - f.y <= 4)
                    if mover.rejoin_route:
                        nearby = in_key_range(box, f) and (sample.ready == ident or ident in sample.choices)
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
                        f = mover.fly(f, target, segment_zones, path, edited=hasattr(section, "knots"))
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
                        node = node if node is not None else recovery_node(
                            nodes, f, restart, approach_zones(restart) if self.avoid else ()
                        )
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
        number = self.daily.numbers(box.world).get(box.id, box.id)
        pickup = pickup or PickupInput(box, number)
        end = time.monotonic() + 32
        approach = PickupApproach(box, zones)
        if f.mounted and isinstance(self.feed, ChestFeed):
            mover.keys()
            approach.coast = (time.monotonic(), f, time.monotonic())
        aim = Aim()
        landing = Touchdown()
        settled = False
        faced = False
        surveyed = False
        plunged = False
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
            if (
                not sample
                or not exploring(f)
                or (plunged and not f.mounted and f.grounded is False)
            ):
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
            dist = box.distance(f)
            prompt = sample.ready == box.id or box.id in sample.choices
            level = -1.2 <= f.y - box.y <= 3.5
            on_foot = not f.mounted and short_ground_leg(f, [box])
            near = dist <= 6.5 and level
            if prompt:
                mover.keys()
                pickup.press(mover, sample)
                f = mover.next(f)
                continue
            if (
                not level
                or dist > 7
                or (settled and (sample.floor is not True if f.mounted else f.grounded is not True))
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
                and (settled or not f.mounted or aligned)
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
                        self.log(f"宝箱 #{number} 已停稳，朝向宝箱按住 W 约 0.5 秒，等待宝箱交互提示")
                        walking_until = time.monotonic() + PICKUP_FORWARD_SECONDS
                if settled and faced and now - nearby_since < 2.5:
                    if time.monotonic() < walking_until:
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
            if (
                not surveyed
                and 1.5 <= dist <= 7
                and f.y - box.y > 3.5
                and isinstance(self.feed, ChestFeed)
            ):
                surveyed = True
                try:
                    approach.configure(f, LandingQuery().survey(mover, f, box))
                    if approach.pad:
                        pad = approach.pad
                        self.log(
                            f"宝箱 #{number} 周围有遮挡或落差，沿同层落点下降 · 偏移 ({pad.x - box.x:+.1f}, {pad.z - box.z:+.1f}) 米"
                        )
                    elif approach.edge:
                        self.log("未找到同层安全落点，保持骑乘从侧面接近")
                except (OSError, ValueError) as exc:
                    self.log(f"未确认落点净空，保持骑乘 · {exc}")
                    approach.edge = True
                f = mover.next(f)
                continue
            if (
                not plunged
                and not approach.edge
                and (surveyed or not isinstance(self.feed, ChestFeed))
                and can_plunge(f, box, zones)
                and (not approach.targets or approach.targets[0].distance(f) <= 1.5)
            ):
                f = mover.plunge(f, box, zones)
                if f.mounted:
                    continue
                plunged = True
                approach.targets.clear()
                approach.reset()
                if f.y - box.y > 2:
                    # A roof can stop the plunge well above the interaction.
                    approach.blocked = True
                continue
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
