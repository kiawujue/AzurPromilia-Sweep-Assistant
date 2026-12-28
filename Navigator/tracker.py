"""Route worker with foreground or session-scoped Lua input."""

import ctypes
import math
import os
import sys
import time
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from statistics import median
from weakref import WeakSet

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    if "--game-pid" in sys.argv:
        os.environ["KIBO_GAME_PID"] = sys.argv[sys.argv.index("--game-pid") + 1]
    if "--user-data" in sys.argv:
        os.environ["KIBO_USER_DATA"] = sys.argv[sys.argv.index("--user-data") + 1]
    if "--lua-root" in sys.argv:
        os.environ["AZURLUA_ROOT"] = sys.argv[sys.argv.index("--lua-root") + 1]
import json

import pywintypes
import win32api as api
import win32con as wc
import win32gui as gui
import win32process

import background
import home_idle
import catch_rules
import rotation
import route_book
import route_preview
import sharing
import safe_route
import sweep
import task_paths
import terrain_routes
import water
from userdata import precise_navigation, read_strict_height
from aiming import active_attacker
from boss_avoid import zones_for
from boss_settings import Policy
from region_bosses import boss_site, wait_boss_hud
from catching import CATCH_RANGE, CapturePending, CaptureTimeout, Catcher, MissingCaptureSample, RainbowEmpty, field_specials
from combat import (
    AIR_CHASE_LIMIT,
    LOCK_RANGE,
    OPENING_RANGE,
    SWITCH_RETRY,
    ArenaReturn,
    Battle,
    Inputs,
    OpeningFailed,
    RotationProgress,
    eligible,
    matches,
)
from following import XYZ
from mixed_sweep import Passage, Stop, distance_to_leg, sections
from records import special_hints
from model import (
    BORDERS,
    BOSS_LANDINGS,
    NODE_LANDINGS,
    BOSSES,
    DATA,
    RECOVERY_SECONDS,
    WORLDS,
    ReaderStopped,
    Spot,
    alive,
    encounter,
    game_pid,
    located,
    nearest,
    read,
    rarity_text,
    site_count,
    snapshot,
    spawn_groups,
    target,
    transfer_nodes,
    waypoints,
)
from system_path import Shape
from sweep_progress import SweepProgress, slot_of
from travel import (
    CombatStalled,
    DailyReplay,
    DepartureBlocked,
    MountUnavailable,
    RetrySegment,
    OpenerFailed,
    TRANSFER_MOUNT_DELAY,
    Travel,
    recovery_node,
)

LOG = DATA / "tracking.log"
TEST_PLAN = DATA / "rotation-test.json"
CANCEL = DATA / "cancel.flag"
BOSS_ARRIVAL_RADIUS = 24


def log(message):
    with LOG.open("a", encoding="utf8") as h:
        label = (
            "奇波特技"
            if "--tricks" in sys.argv
            else "一键扫图"
            if "--scan-maps" in sys.argv
            else "野生宝箱"
            if "--chests" in sys.argv
            else "特殊奇波捕捉"
            if "--special-task" in sys.argv
            else "测试路径"
            if "--test-path" in sys.argv
            else "一键扫荡"
            if "--sweep" in sys.argv
            else "防御测试"
            if "--defense-test" in sys.argv
            else "原地测试"
            if "--test" in sys.argv
            else "用户路径"
            if "--route" in sys.argv
            else "默认路径"
        )
        h.write(f"{time.strftime('%H:%M:%S')}  {label}  ·  {message}\n")


def drag_plan(node, width, height):
    x, y = node.screen or node.projected
    if 0.145 * width < x < 0.855 * width and 0.16 * height < y < 0.81 * height:
        return None
    dx = max(-0.53 * width, min(0.53 * width, width * 0.5 - x))
    dy = max(-0.54 * height, min(0.54 * height, height * 0.49 - y))
    return round(dx), round(dy)


def drag_start(f, dx, dy, previous=None):
    """Search clear map pixels, keeping both ends inside the client area."""
    w, h = f.width, f.height
    left, right = max(0.15 * w, 0.06 * w - dx), min(0.85 * w, 0.94 * w - dx)
    top, bottom = max(0.16 * h, 0.06 * h - dy), min(0.81 * h, 0.94 * h - dy)
    icons = set(f.map_icons)
    icons.update(n.screen for n in f.nodes.values() if n.screen)
    icons.add((0.5 * w, 0.5 * h))
    radius = max(12, 0.055 * min(h, w * 9 / 16))
    clear = (2 * radius) ** 2
    step = max(4, round(radius / 2))
    best = None
    for x in range(math.ceil(left), math.floor(right) + 1, step):
        nearby = [((x - a) ** 2, b) for a, b in icons if abs(x - a) < 2 * radius]
        for y in range(math.ceil(top), math.floor(bottom) + 1, step):
            if previous and math.dist(previous, (x, y)) < 2 * radius:
                continue
            clearance = min((xx + (y - b) ** 2 for xx, b in nearby), default=clear)
            if clearance < radius**2:
                continue
            offset = (x + dx / 2 - w / 2) ** 2 + (y + dy / 2 - h * 0.48) ** 2
            rank = (min(clearance, clear), -offset, x, y)
            if not best or rank > best:
                best = rank
    return best[-2:] if best else None


def estimate(f, n):
    """Use rendered anchors for panning only. Never click an inferred pixel."""
    anchors = [a for a in f.nodes.values() if a.screen]
    slopes = []
    for i, a in enumerate(anchors):
        for b in anchors[:i]:
            dx, dz = a.x - b.x, a.z - b.z
            du, dv = a.screen[0] - b.screen[0], a.screen[1] - b.screen[1]
            if abs(dx) > 40:
                slopes.append(du / dx)
            if abs(dz) > 40:
                slopes.append(-dv / dz)
    if slopes:
        scale = median(slopes)
        xs = [a.screen[0] - scale * a.x for a in anchors]
        ys = [a.screen[1] + scale * a.z for a in anchors]
        if scale > 0 and max(xs) - min(xs) < 12 and max(ys) - min(ys) < 12:
            return round(median(xs) + scale * n.x), round(median(ys) - scale * n.z)
    if n.projected and anchors and all(a.projected for a in anchors):
        offsets = [(a.screen[0] - a.projected[0], a.screen[1] - a.projected[1]) for a in anchors]
        return tuple(round(v + median(o[j] for o in offsets)) for j, v in enumerate(n.projected))
    return n.projected


def candidates(f, spot, recorded=None):
    if (
        f.mode != "map"
        or f.scene != spot.world
        or (f.world != spot.world and (not recorded or recorded not in transfer_nodes(spot.world)))
    ):
        raise RuntimeError("请切换至目标世界的大地图")
    if not recorded and not (waypoints()[spot.world].keys() - BORDERS) <= f.nodes.keys():
        raise RuntimeError("地图传送点不完整，请检查筛选和缩放")
    n = f.nodes.get(recorded) if recorded else nearest(spot, f.nodes)
    if recorded and not n:
        # A distant boss icon may be absent until the map pans closer. Static
        # coordinates are used for dragging only, never to click an unseen icon.
        n = waypoints()[spot.world].get(recorded) or transfer_nodes(spot.world).get(recorded)
        if n and recorded in BOSSES:
            marker = BOSSES[recorded]
            n = replace(n, x=marker.x, y=marker.y, z=marker.z)
    if recorded and (not n or n.id in BORDERS):
        raise RuntimeError("指定传送点不在地图中")
    if not n:
        raise RuntimeError("没有可用的传送节点")
    if n.screen is None:
        predicted = estimate(f, n)
        if predicted is None:
            raise RuntimeError("无法定位隐藏节点，未点击")
        n = replace(n, projected=predicted)
    return n


def same_map_icon(page, frame, node):
    current = frame.nodes.get(node.id)
    return (
        frame.mode == "map" and frame.top_page == "pageBigMap"
        and frame.scene == page.scene and frame.world == page.world
        and (frame.width, frame.height) == (page.width, page.height)
        and not frame.detail and not frame.selected
        and current is not None and current.screen is not None
        and math.dist(current.screen, node.screen) <= 3
    )


def same_transfer_panel(panel, frame):
    """Only repeat a click on the unchanged, visible transfer button."""
    return (
        frame.mode == "map" and frame.top_page == "pageBigMap"
        and frame.world == panel.world and frame.scene == panel.scene
        and frame.selected == panel.selected and frame.detail
        and (frame.width, frame.height) == (panel.width, panel.height)
        and frame.button is not None and math.dist(frame.button, panel.button) <= 3
    )


class SiteUnknown(RuntimeError):
    pass


EMPTY_SWEEP = 12  # Scheduled workers distinguish a late empty check from a failed sweep.


class SweepGroups:
    """Bind combat slots to this world's actual roll without changing route geometry."""

    def __init__(self, catalog, shared, policy):
        self.policy = policy
        self.shared = [(s, form) for s, form in shared if not policy.blocked(s)]
        self.variants = {
            (s.world, s.object_id, s.group_id, s.chain[-1]): s
            for s in catalog.values()
            if s.conditional and not policy.blocked(s)
        }
        self.ignored = {}
        self.progress = None

    def active(self, spot, pet, frame):
        if not spot.conditional or frame.mode != "play":
            return spot
        state = snapshot(spot, frame)
        if not state or state[0] == spot.group_id:
            return spot
        other = self.variants.get((spot.world, spot.object_id, state[0], spot.chain[-1]))
        if not other or len(state[1]) != other.capacity:
            return spot
        if pet is not None:
            if pet not in other.forms:
                return spot
            # Family exclusions already cover the entire object. Per-name
            # exclusions refer to the slots of each individual composition.
            if pet not in self.ignored:
                file = route_book.ignore_file(spot.world, route_book.NAME, pet)
                self.ignored[pet] = route_book.read_ignored(file)
            if sweep.member_ids(other, pet) <= self.ignored[pet]:
                return spot
        return other

    def at(self, goal, pet, frame):
        primary = self.active(goal, pet, frame)
        shared = []
        for s, form in self.shared:
            other = self.active(s, form, frame)
            if not self.policy.blocked(other, pet=goal.pet):
                shared.append((other, form))
        if shared and primary.conditional:
            state = snapshot(primary, frame)
            if state and primary.group_id != state[0]:
                # The requested form can be absent while another queued target
                # is present at this exact object. Never include a stale group.
                for other, form in shared:
                    if (
                        other.world == primary.world
                        and other.object_id == primary.object_id
                        and other.group_id == state[0]
                    ):
                        return encounter(other, form, shared)
        return encounter(primary, pet, shared)

    def empty(self, spots, pet, frame):
        """Only a complete current-world mask can skip a route or transfer segment."""
        if (
            not frame
            or frame.mode != "play"
            or not frame.groups_ready
            or frame.scene not in (0, frame.world)
        ):
            return False
        for goal in spots:
            if goal.world != frame.world:
                return False
            stop = self.at(goal, pet, frame)
            if self.progress and self.progress.cleared(stop, frame):
                continue
            if site_count(stop, frame) != 0 or live_member(stop, frame):
                return False
        return bool(spots)


def resolve_stops(rows, catalog):
    groups = {}
    for line, form, avoid, include in rows:
        policy = Policy(include=include, avoid=avoid)
        if policy not in groups:
            groups[policy] = SweepGroups(catalog, [], policy)
        yield target(line, catalog), form, groups[policy]


class SweepTargets:
    """Resolve only scheduled spawn slots, including live conditional rolls."""

    def __init__(self, regular=()):
        self.by_object = {}
        for area, form, groups in regular:
            self.add(area, form, groups)

    def add(self, area, form, groups, ignored=()):
        if area.object_id:
            key = area.world, area.object_id
            self.by_object.setdefault(key, []).append((area, form, groups, ignored))

    def __call__(self, frame, entity, mob):
        owner = frame.foes.get(entity)
        if not owner or frame.enemy_hp.get(entity) == 0:
            return False
        for area, form, groups, ignored in self.by_object.get((frame.world, owner[0]), ()):
            if area.line in ignored or (form is not None and form != mob.pet):
                continue
            station = groups.active(area, form, frame)
            if groups.policy.blocked(station):
                continue
            for member in station.sites:
                if (slot_of(member) == owner and member.pet == mob.pet
                        and alive(member, frame) != 0):
                    return True
        return False


def ignore_missing(exc, catalog):
    site = exc.site
    areas = [a for a in catalog.values() if a.world == site.world and a.object_id == site.object_id
             and a.chain[-1] == site.chain[-1] and (a.group_id == site.group_id or a.conditional)
             and (not a.roaming or a.line == site.line)]
    if not areas:
        raise exc
    route_book.ignore_invalid(areas)
    log(f"无效点位 · {exc}，已按名称和种族暂时忽略，确认存活后恢复，继续下一站")
    return {a.line for a in areas}


def ignore_inactive(station, catalog):
    areas = {p.line: catalog[p.line] for p in station.sites if p.line in catalog}
    if areas:
        route_book.ignore_invalid(areas.values())
        log(f"无效点位 · {station.title} #{station.object_id} 未激活，已按名称和种族暂时忽略，确认存活后恢复")
    return areas.keys()


def inactive_sites(frame):
    """Only explicit inactive, unfinished fixed spawns from this snapshot."""
    if not frame.groups_ready or frame.mode != "play" or frame.scene not in (0, frame.world):
        return set()
    return frame.inactive_groups.difference(
        frame.groups, frame.markers, (slot[0] for slot in frame.foes.values())
    )


def inactive_station(station, frame):
    if station.world != frame.world or boss_site(station):
        return False
    inactive = inactive_sites(frame)
    return all(not p.conditional and not p.roaming and p.object_id in inactive
               for p in station.sites)


def live_member(spot, frame):
    """An on-site scan can confirm a spawn before the slower group refresh."""
    if not frame.scanned:
        return False
    members = {(p.object_id, p.group_id, p.slot) for p in spot.sites}
    return any(
        frame.foes.get(m.entity) in members and math.hypot(frame.x - m.x, frame.z - m.z) <= 35
        for m in frame.monsters.values()
    )


def cached_station(spot, frame):
    """Only cached map bits need a separate actor check before the approach."""
    return all(frame.groups.get(p.object_id, (None, None, None))[2] == "C" for p in spot.sites)


def local_station(spot, frame):
    """Require the actual loaded group, including the selected conditional variant."""
    return frame.groups_ready and all(
        (row := frame.groups.get(p.object_id)) and row[0] == p.group_id and row[2] == "L"
        for p in spot.sites
    )


class StationScan:
    """Use existing full actor scans on the approach. Never claim a kill."""

    def __init__(self, station, *, local_only=False):
        self.station = station
        self.local_only = local_only
        self.absent = set()
        self.saw_member = False

    def __call__(self, frame):
        spot = self.station
        if (frame.world != spot.world or not frame.mounted or frame.in_battle is not False
                or not frame.groups_ready or spot.dist(frame) > 24
                or spot.y is None or abs(frame.y-spot.y) > 16):
            self.absent.clear()
            return False
        if live_member(spot, frame) or any(
                (p.object_id, p.group_id, p.slot) in frame.foes.values() for p in spot.sites):
            self.saw_member = True
            self.absent.clear()
            return False
        count = site_count(spot, frame)
        if self.local_only and (not frame.scanned or not local_station(spot, frame)):
            self.absent.clear()
            return False
        if count == 0 and not self.saw_member:
            return True
        if not count or self.saw_member or not cached_station(spot, frame):
            self.absent.clear()
            return False
        if frame.scanned:
            self.absent.add(frame.seq)
        return len(self.absent) >= 3


def confirm_spawn(driver, spot, frame):
    """Do not land on a cached group bit without a matching local actor."""
    if live_member(spot, frame):
        return True
    scans = set()

    def checked(f):
        if f.mode != "play" or f.mount < 0:
            return False
        if not f.mounted or not site_count(spot, f) or live_member(spot, f):
            return True
        if f.scanned:
            scans.add(f.seq)
        return len(scans) >= 3

    try:
        fresh = driver.wait(
            checked, 2.4, "未读到现场成员", after=frame.seq, timeout_error=SiteUnknown
        )
    except SiteUnknown:
        fresh = None
    if fresh and fresh.mounted and site_count(spot, fresh) and live_member(spot, fresh):
        return True
    log(f"#{spot.object_id} · 未确认本站存活实体（现场扫描 {len(scans)} 次），不按 T，继续下一站")
    return False


def remaining(driver):
    spot = driver.spot
    boss = boss_site(spot)
    # A cached pre-attack mask is not confirmation. Ignore global combat state:
    # nearby groups can keep the character in combat after this stop is clear.
    current = driver.wait()
    if boss:
        current = wait_boss_hud(driver, current, log)

    # A live, matching actor is enough to resume aiming. Only a fresh group
    # refresh can prove the opposite, so keep waiting for an empty mask.
    def present(f):
        return f.in_battle and live_member(spot, f) and site_count(spot, f)

    if count := present(current):
        return count
    baseline = current.seq
    try:
        frame = driver.wait(
            lambda f: (
                f.mode == "play"
                and (f.refreshed_after(baseline) or present(f))
                and site_count(spot, f) is not None
            ),
            timeout=30 if boss else 3.5,
            msg="点位状态暂不可用",
            timeout_error=SiteUnknown,
        )
    except SiteUnknown:
        if boss:
            raise RuntimeError("BOSS 刷新数据长时间未恢复，保留现场，不跳站")
        return None
    return site_count(spot, frame)


def delayed_clears(pending, frame):
    """Reconcile prior fights from later group updates without revisiting them."""
    confirmed = []
    for station in pending:
        if (
            frame.mode == "play"
            and frame.world == station.world
            and frame.groups_ready
            and site_count(station, frame) == 0
            and not live_member(station, frame)
        ):
            log(f"刷新后确认已清空 #{station.object_id}")
            confirmed.append(station)
    for station in confirmed:
        pending.remove(station)
    return len(confirmed)


def wait_landing(driver, first):
    # OnMount clears at T, long before a high-altitude fall ends.
    anchor = first

    def stable(f):
        nonlocal anchor
        if f.mode != "play" or f.mount != 0 or f.motion_ms is None:
            return False
        if anchor.motion_ms is None or abs(f.y - anchor.y) > 0.12:
            anchor = f
            return False
        return f.grounded is not False and f.motion_ms - anchor.motion_ms >= 155

    return driver.wait(stable, timeout=10, msg="下坐骑后未确认落地", timeout_error=RetrySegment)


# Measured landings below the canopy/rock shelf. A vertical drop directly
# over the spawn can leave the player on a different floor.
LOWER_APPROACH = {
    (100, 4500241): XYZ(436.3, 101.4, -251.8),
    (100, 6101224): XYZ(-563, 133, 138),
    (100, 6101225): XYZ(-563, 133, 138),
    (100, 6101064): XYZ(110, 143, -289),
}
LANDING_Y_TOLERANCE = 5.0


def leave_canopy(mover, spot, f, zones):
    """Walk off a canopy only toward a verified nearby member on the lower floor."""
    from boss_avoid import crosses

    if not f.scanned:
        f = mover.d.wait(lambda v: v.mode == "play" and v.scanned and v.mount >= 0)
    if f.in_battle or f.mount != 0 or not live_member(spot, f):
        return f
    members = {(p.object_id, p.group_id, p.slot) for p in spot.sites}
    actors = [
        m
        for m in f.monsters.values()
        if f.foes.get(m.entity) in members and math.hypot(m.x - f.x, m.z - f.z) <= 35
    ]
    if not actors or any(f.y - m.y <= LANDING_Y_TOLERANCE for m in actors):
        return f
    start = f
    mob = max(actors, key=lambda m: math.hypot(m.x - f.x, m.z - f.z))
    dx, dz = mob.x - f.x, mob.z - f.z
    length = math.hypot(dx, dz)
    if length < 0.3:
        # Directly above the spawn, the target provides no horizontal heading.
        dx, dz, length = 0, 1, 1
    log(f"疑似落在树冠或上层 · 目标低 {f.y - mob.y:.1f} m · 朝现场成员步行离开")
    try:
        for angle in (0, math.pi / 2, -math.pi / 2, math.pi):
            c, s = math.cos(angle), math.sin(angle)
            edge = XYZ(
                start.x + 10 * (c * dx - s * dz) / length,
                mob.y,
                start.z + 10 * (s * dx + c * dz) / length,
            )
            if any(crosses(f, edge, z) or crosses(edge, spot, z) for z in zones):
                continue
            end = time.monotonic() + 2.5
            while time.monotonic() < end and math.hypot(f.x - edge.x, f.z - edge.z) > 1.5:
                if f.mount != 0 or f.in_battle or not site_count(spot, f) or spot.dist(f) > 15:
                    return f
                if any(crosses(f, edge, z) for z in zones):
                    break
                mover.keys(mover.direction(f, edge))
                f = mover.next(f)
                if start.y - f.y > 0.65:
                    mover.keys()
                    if f.motion_ms is not None:
                        f = wait_landing(mover.d, f)
                    log(
                        f"复核脚下高度 · 已下降 {start.y - f.y:.1f} m · 距点位 {spot.dist(f):.1f} m"
                    )
                    if f.y - mob.y <= LANDING_Y_TOLERANCE or f.in_battle:
                        return f
                    start = f
                    break
            mover.keys()
        return f
    finally:
        mover.keys()


def lower_approach(mover, spot, f, avoid):
    """After a wrong-floor landing, approach the spawn under the overhang."""
    from boss_avoid import crosses, zones_for

    entry = LOWER_APPROACH.get((spot.world, spot.object_id))
    if (
        f.in_battle
        or f.mount != 0
        or spot.y is None
        or f.y - spot.y <= LANDING_Y_TOLERANCE
        or spot.dist(f) > 12
        or not site_count(spot, f)
    ):
        return f
    zones = zones_for(spot.world) if avoid else ()
    if not entry:
        return leave_canopy(mover, spot, f, zones)
    if any(crosses(f, entry, z) or crosses(entry, spot, z) for z in zones):
        log("下层入口落入 BOSS 范围，放弃绕行")
        return f
    log(f"落在上层 · 高差 {f.y - spot.y:.1f} m · 经已测落点从地面接近 #{spot.object_id}")
    try:
        try:
            f = mover.approach(f, entry, keep_mount=True)
        except MountUnavailable:
            f = mover.restart_leg(entry)
        if f.mounted:
            f = mover.dismount()
            if f.mount != 0:
                return f
            if f.motion_ms is not None:
                f = wait_landing(mover.d, f)
        log(f"下层落点 · X {f.x:.1f} Y {f.y:.1f} Z {f.z:.1f}")
        end = time.monotonic() + 18
        best = math.inf
        progress = time.monotonic()
        while f.mount == 0 and not f.in_battle and site_count(spot, f):
            now = time.monotonic()
            dist = spot.dist(f)
            reached = dist <= 5 and abs(f.y - spot.y) <= LANDING_Y_TOLERANCE
            if reached or dist < 0.3 or f.y - spot.y > 10 or now >= end:
                break
            if dist < best - 0.6:
                best, progress = dist, now
            elif now - progress > 1.3:
                break
            if any(crosses(f, spot, z) for z in zones):
                break
            mover.keys(mover.direction(f, spot))
            f = mover.next(f)
        log(f"下层接近结束 · 剩余 {spot.dist(f):.1f} m · 高差 {f.y - spot.y:+.1f} m")
        return f
    finally:
        mover.keys()


def route_endpoint(path):
    points = getattr(path, "points", None)
    return points[-1] if isinstance(points, (list, tuple)) and points else None


def at_landing(spot, endpoint):
    """Keep spawn IDs and group members, but use the route's actual arrival XYZ."""
    if endpoint is None or (spot.x, spot.y, spot.z) == (endpoint.x, endpoint.y, endpoint.z):
        return spot
    return replace(spot, x=endpoint.x, y=endpoint.y, z=endpoint.z)


def landing_in_range(spot, f):
    # Spawn centers can be in midair. A roof above the pack still needs descent.
    if abs(f.y - spot.y) <= LANDING_Y_TOLERANCE:
        return True
    members = {(p.object_id, p.group_id, p.slot) for p in spot.sites}
    rises = [
        mob.y - f.y for mob in f.monsters.values()
        if f.scanned and f.foes.get(mob.entity) in members
        and f.target_hp != (mob.entity, 0) and spot.dist(mob) <= 35
        and math.hypot(mob.x - f.x, mob.z - f.z) <= 35
    ]
    if rises:
        return any(-LANDING_Y_TOLERANCE <= rise < AIR_CHASE_LIMIT for rise in rises)
    return 0 < spot.y - f.y < AIR_CHASE_LIMIT


def check_station_landing(mover, spot, f, avoid):
    """Horizontal flight arrival does not prove we landed on the spawn floor."""
    if f.mount != 0 or spot.y is None or spot.dist(f) > 35 or not site_count(spot, f):
        return f
    if landing_in_range(spot, f):
        if abs(f.y - spot.y) > LANDING_Y_TOLERANCE:
            log(f"落地复核 · #{spot.object_id} · 点位高差 {f.y - spot.y:+.1f} 米，继续核对现场目标")
        return f
    log(f"落地高差异常 · #{spot.object_id} · 角色 Y {f.y:.1f} · 点位 Y {spot.y:.1f}")
    if f.y > spot.y:
        f = lower_approach(mover, spot, f, avoid)
    if f.mount == 0 and site_count(spot, f):
        if not landing_in_range(spot, f):
            raise RetrySegment(f"落地后仍与点位 #{spot.object_id} 高差 {f.y - spot.y:+.1f} 米")
        log(f"落地高度复核通过 · 高差 {f.y - spot.y:+.1f} 米")
    return f


class RouteCapture:
    """Pause one travel segment for a nearby special, then return to that segment."""

    def __init__(self, policy, completed, reserved=()):
        self.policy = policy
        self.completed = completed
        self.reserved = reserved
        self.expired = set()

    def move(self, driver, f, point, *, battle_check=None, keep_for_capture=False, combat_radius=0):
        mover = Travel(driver, log, transit=True)
        mover.combat_radius = combat_radius
        mover.keep_for_capture = keep_for_capture
        mover.battle_check = battle_check
        if getattr(self, "precise", None) is not None:
            mover.strict = self.precise
            mover.strict_height = read_strict_height()
        path = None
        try:
            if self.policy.avoid:
                mover.zones = zones_for(f.world, driver.spot.pet if self.policy.include else None)
                path = safe_route.flight(
                    f,
                    [f, point],
                    f.world,
                    False,
                    pet=driver.spot.pet if self.policy.include else None,
                )
            arrived = mover.follow_leg(f, point, path)
        except MountUnavailable:
            arrived = mover.restart_leg(point, path)
        finally:
            mover.keys()
        mover.stop_at_destination(arrived)
        return arrived

    def __call__(self, mover, f):
        candidates = [(mob, token) for mob, token in field_specials(f, self.completed, self.reserved)
                      if (mob.entity, token) not in self.expired]
        if not candidates:
            return None
        mover.keys()
        driver = mover.d
        start = time.monotonic()
        checkpoint = XYZ(f.x, f.y, f.z)
        mob, identity = min(candidates, key=lambda p: checkpoint.distance(p[0]))
        log(
            f"途中发现{catch_rules.target_name((catch_rules.family(mob.pet), identity[1]))} · 暂停赶路"
        )
        with Catcher(
            driver, catch_rules.SPECIAL_TARGETS, log, transit=True, completed=self.completed,
            reserved=self.reserved,
        ) as catcher:
            for actor, token in candidates:
                if catcher.specials.setdefault(actor.entity, token) != token:
                    raise RuntimeError("途中特殊奇波身份已变化，暂停扫荡")
            current, scan = catcher.sample()
            if not catch_rules.best_card(scan.stock):
                raise RuntimeError("常规星结卡已用完，已暂停扫荡，不使用幻彩卡")
            target = scan.targets.get(mob.entity)
            if target:
                mob = target
            # On foot the capture loop owns the approach, including defensive inputs.
            if current.mounted and math.dist(
                (mob.x, mob.y, mob.z), (current.x, current.y, current.z)
            ) > CATCH_RANGE:
                self.move(driver, current, XYZ(mob.x, mob.y, mob.z))
            landed = mover.dismount(capture=True)
            if landed.motion_ms is not None:
                wait_landing(driver, landed)
            try:
                if not catcher.run(None) or catcher.specials:
                    raise RuntimeError("未确认途中目标全部捕获，已暂停扫荡")
            except CaptureTimeout as exc:
                self.expired.update((actor.entity, token) for actor, token in candidates)
                if isinstance(driver.sweep_progress, SweepProgress):
                    driver.sweep_progress.unreachable.update(actor.entity for actor, _ in candidates)
                log(f"途中{exc}，跳过本次捕捉，接回原扫荡路径")
            else:
                log("途中目标已确认捕获，接回原扫荡路径")
        current = driver.wait(lambda a: a.mode == "play" and a.forward and a.mount >= 0)
        if current.mount == 0 and current.in_battle:
            current = mover.finish_battle(current)
        if mover.transit:
            mover.resume_nearest = True
        elif checkpoint.distance(current) > 4:
            current = self.move(driver, current, checkpoint, battle_check=mover.battle_check)
        # The interrupted leg retains its own timeout and route position.
        driver.deadline += time.monotonic() - start
        return current


def rainbow_monitor(options, completed, reserved=()):
    """Only pause for live pure shinies covered by an enabled rainbow rule."""
    protected = {key for key, rule in options.items() if rule.requires_rainbow(key[1])}
    if not protected:
        return None

    def check(mover, frame):
        if frame.cards.get(catch_rules.RAINBOW) != 0:
            return
        for mob, identity in field_specials(frame, completed, reserved):
            key = catch_rules.family(mob.pet), identity[1]
            if key in protected:
                mover.keys()
                raise RainbowEmpty(key)

    return check


def spread_out(spot):
    return any(p.exact and p.dist(spot) > LOCK_RANGE for p in spot.sites)


def member_positions(spot, frame):
    positions = {frame.foes[k]: m for k, m in frame.monsters.items() if k in frame.foes}
    members = []
    for p in spot.sites:
        m = positions.get((p.object_id, p.group_id, p.slot))
        if m and m.pet == p.pet and spot.dist(m) <= 75:
            p = replace(p, x=m.x, y=m.y, z=m.z)
        members.append(p)
    return members


def station_parts(spot, frame, options):
    """Visit widely separated live members without adding catalogue stops."""
    if not spread_out(spot) or any(not p.exact or p.y is None for p in spot.sites):
        return [spot]
    live = [p for p in member_positions(spot, frame) if alive(p, frame)]
    if not live or any(alive(p, frame) is None for p in spot.sites):
        return [spot]
    origin = frame
    parts = []

    def rank(p):
        codes = frame.rarities.get(p.object_id, "")
        code = codes[p.slot : p.slot + 1]
        rarity = int(code) if code.isdigit() else None
        wanted = (catch_rules.family(p.pet), rarity) in options
        return not wanted, not (wanted and rarity), p.dist(origin)

    while live:
        anchor = min(live, key=rank)
        members = tuple(
            p for p in live if p.dist(anchor) <= LOCK_RANGE and abs(p.y - anchor.y) <= 5
        )
        parts.append(replace(spot, x=anchor.x, y=anchor.y, z=anchor.z, members=members))
        live = [p for p in live if p not in members]
        origin = anchor
    return parts


def prepare_station_capture(mover, f, station, catcher, plan, boss):
    """Check the entire live station before committing to a dismount or attack."""
    if not catcher:
        return f, False, False
    # Rules for other targets must not force a precise approach to every station.
    if (f.mounted and plan is not None and f.scanned
            and not catcher.needs_feed(f) and not catcher.pending()):
        return f, False, False
    if f.mounted and not boss and station.y is not None and f.y - station.y > 5 and site_count(station, f):
        # Descend into throw range without triggering a plunge attack.
        mover.keep_for_capture = True
        f = mover.descend(f, station)
    if f.mounted and not boss and not f.in_battle and site_count(station, f):
        f = mover.settle_capture(f, station)
    pending = catcher.pending()
    if pending and f.mounted and not boss and catcher.can_ride is True:
        catcher.run(plan, mounted=True)
        return f, True, True
    return f, pending, False


def fight_site(driver, steps, catcher=None, *, progress=None):
    spot = driver.spot
    boss = boss_site(spot)
    arena = catcher.arena if boss and catcher else ArenaReturn(spot)
    best = len(spot.sites) + 1
    stalled = 0
    lock_failures = 0
    need_approach = False
    opening_retries = 0
    if progress is None:
        progress = RotationProgress()
    while True:
        if catcher and catcher.run(steps):
            count = remaining(driver)
            if count == 0:
                log(f"捕捉结束 · 本站已清空 · #{spot.object_id}")
                return True
            if count is None:
                log("捕捉后本站状态未知，跳过战斗")
                return False
        if catcher and catcher.siblings and site_count(catcher.station, driver.wait()) == 0:
            log("当前分组已清空，继续靠近本站其余成员")
            return False
        battle = Battle(driver, log, steps)
        battle.arena = arena
        battle.progress = progress
        damage_before = progress.damage_events
        if catcher:
            battle.protect = catcher.check_battle
        # A fresh site scan must not turn a failed approach into a blind click.
        battle.need_approach = need_approach
        try:
            battle.run()
        except OpeningFailed as exc:
            if boss:
                raise
            progress.timed_out = True
            state = getattr(driver, "sweep_progress", None)
            if isinstance(state, SweepProgress):
                latest = driver.wait()
                members = {(p.object_id, p.group_id, p.slot) for p in spot.sites}
                state.unreachable.update(e for e, slot in latest.foes.items() if slot in members)
                if battle.enemy:
                    state.unreachable.add(battle.enemy)
            log(f"{exc} · 跳过本站，沿原路线继续，不计入清理")
            return False
        except CapturePending:
            log("发现捕捉目标或数据更新，暂停战斗复核")
            continue
        need_approach = battle.need_approach
        if battle.missing is True and not boss:
            log("现场没有可锁定的本站成员，未确认清空，继续下一处")
            return False
        count = 0 if battle.cleared is True and not boss else remaining(driver)
        if count == 0:
            log(f"本站任务目标已清空 · #{spot.object_id} · 0/{len(spot.sites)}")
            return True
        if count is None:
            log("无法确认本站目标数量，跳过本站，不计入清理")
            return False
        if boss:
            # Phase changes can temporarily hide the actor and clear the lock.
            # Only a refreshed empty spawn mask completes a boss station.
            if battle.missing or battle.lock_failed or battle.lock_out_of_reach:
                driver.pause(0.12)
            continue
        if battle.entered is False:
            # A fresh, positive station count is independent of heading, range
            # and auto-lock. Keep the same engagement clock across retries.
            if opening_retries < 2 and count > 0:
                opening_retries += 1
                need_approach = True
                log(f"本站仍有 {count} 只存活，重新接敌 · {opening_retries}/2")
                continue
            log("未能进入战斗，跳过本站，沿原路线继续，不计入清理")
            return False
        if battle.lock_failed is True:
            lock_failures += 1
            if lock_failures >= 5:
                log("现场有目标但连续五次未能正确锁定，保留未清理状态")
                return False
            log(f"本站仍有 {count} 只目标，重新瞄准 · 锁定重试 {lock_failures}/5")
            continue
        lock_failures = 0
        if count < best or progress.damage_events > damage_before:
            best, stalled = count, 0
        else:
            stalled += 1
        if stalled >= 2:
            if battle.lock_out_of_reach is True:
                log(f"本站仍有 {count} 只目标，无法进入攻击范围，沿原路线继续，不计入清理")
                return False
            log(f"本站仍有 {count} 只目标，多次补战无进展，跳过本站，不计入清理")
            return False
        log(f"本站仍有 {count}/{len(spot.sites)} 只目标，重新锁定补战")


class DepartureBattle:
    """Remember scheduled participants across lost locks and gaps between attacks."""

    def __init__(self, driver, battle_check, progress):
        self.station = driver.spot
        self.station_slots = {slot_of(p) for p in self.station.sites}
        state = driver.sweep_progress
        self.state = state if isinstance(state, SweepProgress) else None
        self.targets = self.state.targets if self.state else driver.mixed.targets
        self.pending = {}
        self.finish = partial(battle_check, departure=self, progress=progress)
        progress.on_scan = self.observe

    def observe(self, frame):
        if frame.mount != 0 or frame.world != self.station.world or frame.mode != "play":
            return
        if frame.in_battle and frame.scanned:
            for entity in frame.attackers | {frame.locked}:
                owner = frame.foes.get(entity)
                mob = frame.monsters.get(entity)
                if (entity and mob and owner and owner not in self.station_slots
                        and self.targets(frame, entity, mob)):
                    self.pending[owner] = entity
        # Losing the lock, aggro row or even one full actor scan is not a kill.
        for key, entity in list(self.pending.items()):
            obj, group, slot = key
            row = frame.groups.get(obj)
            empty = (frame.groups_ready and row and row[0] == group
                     and row[1][slot:slot + 1] == "0" and key not in frame.foes.values())
            if (empty or frame.target_hp == (entity, 0) or frame.enemy_hp.get(entity) == 0
                    or (self.state and key in self.state.done and key not in frame.foes.values())):
                del self.pending[key]

    def accepts(self, frame, entity, mob):
        return self.pending.get(frame.foes.get(entity)) == entity

    def choose(self, frame):
        self.observe(frame)
        if not self.pending or frame.mount != 0 or frame.world != self.station.world:
            return None
        return active_attacker(frame, task=self.accepts)

    def needs_check(self, frame):
        self.observe(frame)
        return bool(self.pending)


def leave_cleared_station(driver, frame, departure):
    """Finish nearby engaged task slots before ignoring incidental enemies."""
    driver.departure_battle = departure
    if frame.mount == 0:
        # Fast position samples omit the monster list. Don't interpret a gap
        # as an empty scan, or release a valid lock before checking its owner.
        if frame.in_battle and not frame.scanned:
            try:
                frame = driver.wait(
                    lambda f: f.scanned or f.in_battle is False or f.mount != 0,
                    after=frame.seq, timeout=0.5, timeout_error=SiteUnknown,
                )
            except SiteUnknown:
                pass
        if departure.needs_check(frame):
            driver.departing = False
            frame = departure.finish(frame)
    driver.departing = True
    if frame.locked:
        driver.release_lock()
    if frame.in_battle:
        log("附近已无可接战的任务目标，忽略其他敌人，防御并前往下一点位")
    return frame


def finish_combat(driver, plan, options, completed, frame, *, chest=False, reserved=(),
                  progress=None, departure=None):
    """Finish threats and nearby task members before mounting again."""
    previous = driver.spot
    original = departure.station if departure else previous
    boss = not chest and not departure and boss_site(original)
    arena = ArenaReturn(original if boss else None)
    quiet = 0
    attempts_by_enemy = {}
    if progress is None:
        progress = RotationProgress(opened=True)
    sweep_state = getattr(driver, "sweep_progress", None)
    if departure:
        skip_stuck = False
        choose = departure.choose
    else:
        skip_stuck = isinstance(sweep_state, SweepProgress) and not chest and not boss
        excluded = sweep_state.unreachable if skip_stuck else set()
        choose = partial(active_attacker, spot=original, chest=chest, exclude=excluded)
    missing_since = None
    driver.deadline = time.monotonic() + 180
    try:
        while True:
            driver.guard()
            if boss and frame.world == original.world:
                frame = wait_boss_hud(driver, frame, log)
            if frame.world != original.world or frame.mode != "play":
                raise CombatStalled("已经离开交战地图或大世界")
            if frame.mount != 0:
                if boss:
                    return driver.prepare_opener(plan, frame, departure=True)
                raise RetrySegment("交战时骑乘状态变化，无法继续接敌")
            target = choose(frame)
            if departure and not target and departure.pending:
                now = time.monotonic()
                if missing_since is None:
                    missing_since = now
                    log(f"仍有 {len(departure.pending)} 只参战任务目标未确认清空，复核现场")
                elif now - missing_since >= (30 if boss else 3):
                    raise CombatStalled("参战任务目标仍未确认清空，本次扫荡未完成")
                frame = driver.wait(after=frame.seq, timeout=1.2, msg="复核参战目标时数据中断")
                continue
            quiet = quiet + 1 if frame.in_battle is False else 0
            if quiet >= 2:
                if departure:
                    return frame
                if frame.locked:
                    driver.release_lock()
                prepared = driver.prepare_opener(plan, frame, confirmed_idle=True)
                if prepared.in_battle is True:
                    frame = prepared
                    quiet = 0
                    progress = RotationProgress(opened=True)
                    continue
                log("已确认脱战，继续原扫荡路线")
                return prepared
            if target:
                missing_since = None
                entity, driver.spot = target
                boss = boss_site(driver.spot) if departure else boss or boss_site(driver.spot)
                if departure and not boss and arena.zone:
                    arena = ArenaReturn(None)
                if boss and not arena.zone:
                    arena = ArenaReturn(driver.spot)
                attempts = attempts_by_enemy.get(entity, 0) + 1
                attempts_by_enemy[entity] = attempts
                if attempts > 3 and not boss:
                    if departure:
                        raise CombatStalled(f"参战任务目标 #{entity} 三次未能接近或攻击，本次扫荡未完成")
                    if not skip_stuck:
                        raise RetrySegment(f"交战目标 #{entity} 三次无法接近或攻击")
                    excluded.add(entity)
                    log(f"交战目标 #{entity} 三次无法接近或攻击，本次交战跳过该目标，不回传")
                    if frame.locked == entity:
                        driver.release_lock()
                    frame = driver.wait(after=frame.seq, timeout=1.2, msg="跳过目标后战斗状态更新中断")
                    continue
                unaware = departure is None and entity not in frame.attackers
                kind = "附近参战任务目标" if departure else "本站存活目标" if unaware else "交战敌人"
                log(f"继续战斗 · {kind} #{entity} · 距离 {driver.spot.dist(frame):.1f} m")
                with (
                    Catcher(driver, options, log, completed=completed, monitor=True, reserved=reserved,
                            station=original if not boss and spread_out(original) else None)
                    if options
                    else nullcontext()
                ) as catcher:
                    if catcher:
                        catcher.dodge_anchor = original
                    if catcher and boss:
                        catcher.arena = arena
                    if catcher and catcher.run(plan):
                        attempts_by_enemy.pop(entity, None)
                    else:
                        battle = Battle(driver, log, plan)
                        battle.arena = arena
                        battle.boss_station = boss
                        battle.sweep_station = None if chest else original
                        battle.dodge_anchor = original
                        battle.attacker = entity
                        battle.attacker_choice = choose
                        battle.unaware = unaware
                        battle.need_approach = (
                            attempts > 1 and driver.spot.dist(frame) > OPENING_RANGE
                        )
                        battle.progress = progress
                        damage_before = progress.damage_events
                        if catcher:
                            battle.protect = catcher.check_battle
                        try:
                            battle.run()
                        except OpeningFailed as exc:
                            if not skip_stuck or boss:
                                raise
                            excluded.add(entity)
                            log(f"{exc} · 跳过目标 #{entity}，不回传")
                        except CapturePending:
                            catcher.run(plan)
                            attempts_by_enemy.pop(entity, None)
                        if progress.damage_events > damage_before:
                            attempts_by_enemy.pop(entity, None)
                driver.deadline = time.monotonic() + 180
            elif departure and frame.scanned and frame.in_battle is True:
                return frame
            elif boss and frame.in_battle and site_count(original, frame) != 0:
                if missing_since is None:
                    missing_since = time.monotonic()
                    log("BOSS 暂时不可选中，留在场内等待下一阶段")
                elif time.monotonic() - missing_since > 30 and frame.mount_controls is True:
                    return driver.prepare_opener(plan, frame, departure=True)
            elif not chest and frame.scanned and frame.in_battle is True:
                if frame.locked:
                    driver.release_lock()
                if excluded:
                    log("无其他可交战目标，沿原路线步行脱战")
                    return frame
                log("现场已无交战目标，继续原路线")
                return frame
            elif not quiet:
                # Position frames can keep arriving without an enemy scan.
                # A chest cannot be opened while the combat flag is active.
                now = time.monotonic()
                if missing_since is None:
                    missing_since = now
                    log("野生宝箱 · 等待确认交战敌人，暂停拾取" if chest else "等待更新交战目标")
                elif now - missing_since >= 3 and not boss:
                    raise RetrySegment("持续 3 秒无法确认交战敌人")
            frame = driver.wait(after=frame.seq, timeout=1.2, msg="战斗状态更新中断")
    finally:
        driver.spot = previous
        driver.deadline = time.monotonic() + 180


def release_crossing(driver):
    flight = vars(driver).pop("_crossing_flight", None)
    if flight is not None:
        flight.clear()


@contextmanager
def sweep_session(driver, from_menu=False, *, pause_only=False, scheduled=False, pause_on_finish=True, home=False):
    """Resume before dispatching work and pause only after inputs unwind."""
    from world_map import MapLabels

    def change(before, after):
        labels = MapLabels()
        try:
            labels.start()
            if before == "pageMainMenu" and labels.wait_page(driver, "pageGetPet", timeout=0.75):
                # A prior capture may still be displaying its acquisition card.
                # Use the same guarded dismissal as a capture in progress.
                with Catcher(driver, catch_rules.active(catch_rules.load()), log) as catcher:
                    f, scan = catcher.sample()
                    if scan.result is None:
                        return False
                    catcher.dismiss_result(f, scan)
                return labels.wait_page(driver, after)
            if not labels.wait_page(driver, before):
                return False
            # The main reader can be between scenes during begin_pause,
            # then come back while the page helper is waiting. Use the same
            # guarded confirmation as the fast path if it is available.
            if before == "pageMainCity" and after == "pageMainMenu" and background.enabled:
                page = driver.current_page()
                if page == after:
                    return True
                if page == before:
                    driver.key(wc.VK_ESCAPE)
                    return driver.confirm_pause()
                if page:
                    return False
            driver.key(wc.VK_ESCAPE)
            return labels.wait_page(driver, after)
        finally:
            labels.close()

    def pause_game():
        page = driver.begin_pause()
        # Only back out of known map layers. Never toggle an open pause menu.
        for _ in range(3):
            if page not in ("pageBigMap", "pageWorldAreaMap"):
                break
            driver.key(wc.VK_ESCAPE)
            driver.pause(0.3)
            page = driver.current_page()
        if page == "pageMainMenu":
            return True
        if page == "pageMainCity":
            driver.key(wc.VK_ESCAPE)
            return driver.confirm_pause()
        # Older connected readers do not report the topmost page.
        return change("pageMainCity", "pageMainMenu")

    if pause_only:
        yield
        if pause_game():
            log("本轮结束，游戏已暂停" if scheduled else "已停止任务，游戏已暂停")
        elif scheduled:
            raise RuntimeError("未确认游戏暂停，任务已停止，请检查游戏画面")
        else:
            log("已停止任务，未确认游戏暂停，请检查游戏画面")
        return
    driver.skip_finish_pause = False
    driver.resumed_menu = False
    driver.finish_summary = ""
    try:
        if from_menu or scheduled:
            driver.focus_game()
        if (from_menu and driver.current_page() not in ("pageMainMenu", "pageMainCity")
                and not change("pageMainMenu", "pageMainCity")):
            raise RuntimeError("未确认从暂停菜单返回大世界，未开始扫荡")
        driver.auto_resume = True
        try:
            # The world behind pageMainMenu still reports mode=play.
            # Check before opener selection, combat validation or map input.
            driver.wait(focus=from_menu or scheduled, any_world=True)
            with ExitStack() as resources:
                if "--sweep" in sys.argv and "--test-path" not in sys.argv:
                    from skill_guard import Watch

                    driver.travel_watch = Watch(log)
                    resources.callback(driver.travel_watch.close)
                if home:
                    driver.home_check = home_idle.HomeCheck(driver, log)
                    resources.callback(driver.home_check.close)
                    home_idle.checkpoint(driver, "启动")

                def task_payload(option, prefix):
                    token = sys.argv[sys.argv.index(option) + 1]
                    if len(token) != 32 or any(c not in "0123456789abcdef" for c in token):
                        raise ValueError("定时扫荡参数无效")
                    path = DATA / f"{prefix}-{token}.json"
                    try:
                        return json.loads(path.read_text("utf8"))
                    finally:
                        path.unlink(missing_ok=True)

                if scheduled and "--combat-targets" in sys.argv:
                    driver.scheduled_stops = list(resolve_stops(
                        task_payload("--combat-targets", "combat"), spawn_groups()
                    ))
                if scheduled and "--mixed" in sys.argv:
                    driver.mixed = MixedSweep(task_payload("--mixed", "mixed"), resources)
                    if driver.scheduled_stops:
                        driver.mixed.targets = SweepTargets(driver.scheduled_stops)
                yield
        finally:
            release_crossing(driver)
            driver.home_check = None
            driver.travel_watch = None
            driver.mixed = None
            driver.scheduled_stops = ()
            driver.auto_resume = False
    except Exception as exc:
        # Never send another Escape if the first one opened the menu but
        # confirmation timed out, even on a supervised run from the menu.
        if background.enabled and background.channel.failed:
            raise RuntimeError(f"{exc}，后台输入已停止，请手动确认游戏是否暂停") from exc
        log(f"{exc}，正在暂停游戏")
        try:
            paused = pause_game()
        except (RuntimeError, OSError, ValueError, pywintypes.error) as error:
            raise RuntimeError(f"{exc}，未确认游戏暂停 · {error}") from error
        status = "游戏已暂停" if paused else "未确认游戏暂停，请检查游戏画面"
        raise RuntimeError(f"{exc}，{status}") from exc
    else:
        if from_menu or (pause_on_finish and not scheduled
                         and (not driver.skip_finish_pause or driver.resumed_menu)):
            driver.release_inputs()
            if not pause_game():
                raise RuntimeError("扫荡结束，未确认游戏暂停，请检查游戏画面")
            summary = driver.finish_summary or "扫荡结束"
            log("扫荡测试结束，已返回暂停菜单" if from_menu else f"{summary} · 游戏已暂停")


class Driver:
    departing = False
    departure_battle = None
    scheduled_stops = ()
    sweep_progress = None
    mixed = None
    auto_resume = False
    resuming = False
    scanning_map = False
    pausing = False
    sending_escape = False
    user_escape = False
    interrupted = 0
    focus_pending = False
    reset_at = None
    replay_on_reset = False
    dismissing_reset = False

    def register(self, controls):
        if not hasattr(self, "_controls"):
            self._controls = WeakSet()
        self._controls.add(controls)

    def release_inputs(self):
        release_crossing(self)
        for controls in list(getattr(self, "_controls", ())):
            controls.clear()
        self.interrupted += 1

    def __init__(self, spot):
        self.spot = spot
        self.pid = game_pid()
        from game_connection import game_window

        self.h = game_window(self.pid)
        if not self.h or win32process.GetWindowThreadProcessId(self.h)[1] != self.pid:
            raise RuntimeError("游戏窗口和 Lua 会话不匹配")
        self.deadline = time.monotonic() + 95
        if any(flag in sys.argv for flag in ("--sweep", "--chests", "--resume", "--special-task", "--scan-maps")):
            now = datetime.now()
            started = (datetime.fromtimestamp(float(sys.argv[sys.argv.index("--task-started") + 1]))
                       if "--task-started" in sys.argv else now)
            boundary = now.replace(hour=4, minute=0, second=0, microsecond=0)
            self.reset_at = boundary + timedelta(seconds=3)
            self.reset_marker = DATA / "routes" / "monthly-popup.date"
            self.reset_started = started
            if now >= boundary and (
                self.reset_marker.is_file() and self.reset_marker.read_text("utf8").strip() == str(now.date())
            ):
                self.reset_at += timedelta(days=1)
            self.reset_poll = 0.0
        if background.enabled:
            background.channel.bind(self.pid)
        background.reset_shortcut()

    def check_daily_popup(self):
        if (self.reset_at is None or self.pausing or self.sending_escape
                or self.dismissing_reset or time.monotonic() < self.reset_poll):
            return False
        self.reset_poll = time.monotonic() + 0.35
        now = datetime.now()
        if now < self.reset_at:
            return False
        if now.date() > self.reset_at.date():
            self.reset_at = now.replace(hour=4, minute=0, second=3, microsecond=0)
            if now < self.reset_at:
                return False
        try:
            f = read()
        except (ValueError, OSError, ReaderStopped):
            return False
        page = (f.top_page or "").lower()
        # Never click a map marker, capture result or a paused menu. A new
        # worker launched later in the day requires a monthly-card page.
        if (f.mode == "map" or page in ("pagebigmap", "pageworldareamap", "pagemainmenu", "pagegetpet")
                or f.world not in WORLDS or not f.width or not f.height):
            return False
        monthly = "month" in page or "月卡" in page
        if not monthly and self.reset_started > self.reset_at:
            self.reset_poll = time.monotonic() + 2
            return False
        if not monthly and now - self.reset_at > timedelta(minutes=5) and "--resume" not in sys.argv:
            self.reset_poll = time.monotonic() + 2
            return False
        if not monthly and now - self.reset_at > timedelta(minutes=5) and page in ("", "pagemaincity"):
            return False
        if not monthly and (f.capture_active or (not page and f.mode != "play")):
            return False
        self.focus_pending = False
        self.dismissing_reset = True
        self.release_inputs()
        self.deadline = max(self.deadline, time.monotonic() + 45)
        try:
            log(f"凌晨 4 点月卡处理 · 当前页面 {f.top_page} · 连点游戏窗口中心")
            for index in range(3):
                if index:
                    self.pause(0.5)
                    try:
                        latest = read()
                    except (OSError, ValueError, ReaderStopped):
                        break
                    if (latest.world != f.world or latest.mode == "map" or latest.capture_active
                            or latest.top_page in ("pageMainMenu", "pageBigMap", "pageWorldAreaMap", "pageGetPet")
                            or (latest.top_page != f.top_page
                                and "month" not in latest.top_page.lower() and "月卡" not in latest.top_page)):
                        break
                    f = latest
                self.click(f, (f.width / 2, f.height / 2))
                log(f"月卡处理 · 已点击窗口中心 {index + 1}/3")
            log("中心点击结束，等待 5 秒后按两次 Esc")
            self.pause(5.0)
            for _ in range(2):
                self.key(wc.VK_ESCAPE)
                self.pause(0.8)
            current = self.wait(
                lambda v: v.top_page == "pageMainMenu" or (
                    v.mode == "play" and v.top_page in ("", "pageMainCity")
                ),
                timeout=8, after=f.seq, any_world=True, msg="月卡处理后未确认返回游戏",
            )
            if current.top_page == "pageMainMenu":
                # One Esc may have closed an overlay instead of toggling pause.
                log("检测到仍在暂停菜单，恢复游戏")
                self.key(wc.VK_ESCAPE)
                self.wait(lambda v: v.mode == "play" and v.top_page == "pageMainCity",
                          timeout=8, after=current.seq, any_world=True, msg="月卡处理后未能解除暂停")
            self.reset_marker.parent.mkdir(parents=True, exist_ok=True)
            self.reset_marker.write_text(str(now.date()), encoding="utf8")
            self.reset_at = now.replace(hour=4, minute=0, second=3, microsecond=0) + timedelta(days=1)
            log("月卡处理完成，已确认返回大世界")
        finally:
            self.dismissing_reset = False
        if self.replay_on_reset:
            raise DailyReplay()
        return True

    def current_page(self):
        self.guard()
        try:
            f = read()
            if f.top_page == "pageMainCity" and f.capture_active:
                return "capture"
            return f.top_page
        except (OSError, ValueError):
            return ""

    def resume_menu(self, frame, *, focus=False):
        """Confirm the menu on a second frame and send at most one Escape."""
        self.resuming = True
        try:
            self.release_inputs()
            if focus:
                self.focus_game()
            current = self.wait(after=frame.seq, any_world=True, msg="未确认暂停菜单状态")
            if current.top_page == "pageMainMenu":
                log("检测到游戏暂停，按 Esc 返回大世界")
                self.key(wc.VK_ESCAPE)
            elif current.mode == "play" and current.top_page == "pageMainCity":
                return current
            else:
                # A transition may already be in progress. Never toggle an overlay.
                log("暂停菜单已切换，等待大世界恢复")
            ready = self.wait(
                lambda v: v.mode == "play" and v.top_page == "pageMainCity",
                timeout=8, after=current.seq, any_world=True,
                msg="未确认从暂停菜单返回大世界，停止输入",
            )
            log("游戏已恢复，继续执行任务")
            self.resumed_menu = True
            return ready
        finally:
            self.resuming = False

    def begin_pause(self):
        # Movement and combat have unwound. Esc and the cancellation flag must
        # not prevent this final menu action, even after a navigation timeout.
        self.pausing = True
        self.deadline = time.monotonic() + 12
        if win32process.GetWindowThreadProcessId(self.h)[1] != self.pid:
            raise RuntimeError("游戏窗口已变化")
        if not background.enabled and gui.GetForegroundWindow() != self.h:
            if self.focus_pending:
                raise RuntimeError("游戏仍在后台，不向其他窗口发送 Esc")
            if gui.IsIconic(self.h):
                gui.ShowWindow(self.h, wc.SW_RESTORE)
            gui.SetForegroundWindow(self.h)
            time.sleep(0.12)
        self.guard()
        # If the user pressed Esc, give that menu transition time to arrive.
        if not background.enabled and (self.user_escape or api.GetAsyncKeyState(wc.VK_ESCAPE) & 0x8000):
            self.pause(0.5)
        page = self.current_page()
        if page == "capture":
            self.key(ord("G"))
            self.pause(0.25)
            page = self.current_page()
        return page

    def confirm_pause(self):
        end = time.monotonic() + 10
        if self.pausing:
            # Loading and map dismissal may have consumed the original
            # deadline. Allow the confirmation window after sending Escape.
            self.deadline = max(self.deadline, end + .5)
        city_since = None
        first_seq = None
        retry = background.enabled
        while time.monotonic() < end:
            self.pause(0.06)
            page = self.current_page()
            if page == "pageMainMenu":
                return True
            # Just after teleporting, the world can be visible while Escape
            # is still ignored. Retry once only on fresh, stable world frames.
            # A transition, a prompt or an open menu must never be toggled.
            if not retry or page != "pageMainCity":
                city_since = None
                continue
            try:
                frame = read()
            except (OSError, ValueError):
                city_since = None
                continue
            if (frame.top_page != page or frame.mode != "play" or frame.capture_active
                    or frame.in_battle is not False or frame.mount < 0):
                city_since = None
                continue
            if city_since is None:
                city_since, first_seq = time.monotonic(), frame.seq
            elif time.monotonic() - city_since >= 2.5 and frame.seq > first_seq + 2:
                if self.current_page() == "pageMainCity":
                    self.key(wc.VK_ESCAPE)
                retry = False
        return False

    def check_stop(self):
        if not self.pausing:
            if (background.enabled or not self.sending_escape) and background.stop_pressed():
                self.user_escape = True
                raise RuntimeError(f"{background.shortcut()} · 用户已停止")
            if CANCEL.exists():
                raise RuntimeError("用户已停止")

    def guard(self, focus=True):
        self.check_stop()
        if time.monotonic() > self.deadline:
            raise RuntimeError("操作超时")
        if not focus:
            return
        if win32process.GetWindowThreadProcessId(self.h)[1] != self.pid:
            raise RuntimeError("游戏窗口已变化")
        if background.enabled:
            background.channel.heartbeat()
            self.check_daily_popup()
            return
        if gui.GetForegroundWindow() == self.h:
            self.check_daily_popup()
            return
        if self.pausing:
            raise RuntimeError("游戏失去焦点，已停止输入")
        self.focus_pending = True
        self.release_inputs()
        start = time.monotonic()
        log(f"游戏暂时失焦，已松键，等待前台及数据恢复（最多 {RECOVERY_SECONDS} 秒）")
        first = None
        while time.monotonic() - start < RECOVERY_SECONDS:
            time.sleep(0.08)
            self.check_stop()
            if win32process.GetWindowThreadProcessId(self.h)[1] != self.pid:
                raise RuntimeError("游戏窗口已变化")
            if gui.GetForegroundWindow() != self.h:
                first = None
                continue
            try:
                frame = read()
            except (OSError, ValueError):
                continue
            if self.check_daily_popup():
                self.focus_pending = False
                return
            if frame.top_page == "pageMainMenu":
                if not self.auto_resume or self.resuming:
                    raise RuntimeError("游戏已进入暂停菜单")
                frame = self.resume_menu(frame)
            if frame.mode == "busy":
                continue
            if (
                frame.mode == "play"
                and self.spot is not None
                and frame.world not in (self.spot.world, getattr(self, "map_origin", None))
            ):
                raise RuntimeError("恢复前台后所在地图发生变化，停止输入")
            if first is not None and first != frame.seq and gui.GetForegroundWindow() == self.h:
                self.focus_pending = False
                elapsed = time.monotonic() - start
                self.deadline += elapsed
                log(f"前台和数据已恢复 · 等待 {elapsed:.1f} 秒，重新核对状态")
                return
            first = frame.seq
        raise RuntimeError("等待游戏前台及数据恢复超时")

    def pause(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.guard()
            time.sleep(0.02)

    def reconnect_motion(self, error):
        # A long frame can outlast both the heartbeat and the Lua key lease.
        # The failed channel has already disarmed. Probe with an empty state
        # only, never re-submit old movement, jump or interaction commands.
        channel = background.channel
        if not (background.enabled and channel.failed and self.pid == error.pid):
            raise error
        self.release_inputs()
        log("方向键续期超时，已停止输入 · 重新确认后台连接和角色坐标")
        for attempt in range(3):
            self.check_stop()
            if time.monotonic() > self.deadline:
                raise RuntimeError("操作超时")
            if win32process.GetWindowThreadProcessId(self.h)[1] != self.pid:
                raise RuntimeError("游戏窗口已变化")
            channel.bind(self.pid)
            try:
                channel.send("probe")
            except background.InputTimeout:
                if attempt == 2:
                    raise
                time.sleep(0.12)
            else:
                return

    def wait(
        self,
        predicate=lambda f: True,
        timeout=4,
        msg="没有收到有效地图数据",
        after=-1,
        focus=True,
        timeout_error=RuntimeError,
        any_world=False,
        stale_after=0.35,
    ):
        start = time.monotonic()
        end = start + timeout
        stalled = False
        stopped = False
        reconnected = False
        while True:
            before = time.monotonic()
            try:
                self.guard(focus)
            except background.MotionLeaseTimeout as exc:
                if after < 0 or reconnected or self.pausing or self.sending_escape:
                    raise
                self.reconnect_motion(exc)
                reconnected = True
                # Ignore the last sample before the neutral probe. Steering
                # needs to be recomputed for the settled position.
                try:
                    after = read().seq
                except (OSError, ValueError, ReaderStopped):
                    pass
                self.guard(focus)
            elapsed = time.monotonic() - before
            if elapsed > 0.1:
                end += elapsed
                start += elapsed
            try:
                f = read()
            except ReaderStopped:
                stopped = True
                f = None
            except (OSError, ValueError):
                f = None
            if (f is not None and f.top_page == "pageMainMenu" and self.auto_resume
                    and not (self.resuming or self.pausing or self.dismissing_reset or self.sending_escape)):
                before_resume = time.monotonic()
                f = self.resume_menu(f, focus=not focus)
                end += time.monotonic() - before_resume
            now = time.monotonic()
            if (
                f is not None
                and not any_world
                and f.world != getattr(self, "map_origin", self.spot.world)
            ):
                raise RuntimeError("角色所在地图发生变化，已停止输入")
            if f is not None and f.seq != after:
                if self.sweep_progress:
                    self.sweep_progress.observe(f)
                water.observe(self, f)
                if stalled:
                    self.deadline += now - start
                    end += now - start
                    log(f"坐标数据已恢复 · 等待 {now - start:.1f} 秒")
                    stalled = stopped = False
                start = now
                if predicate(f):
                    return f
            elif not self.pausing and (stopped or now - start >= stale_after):
                if not stalled:
                    self.release_inputs()
                    reason = "Lua 读取模块已停止" if stopped else "坐标更新延迟"
                    log(f"{reason}，已松键，等待恢复（最多 {RECOVERY_SECONDS} 秒）")
                    stalled = True
                if now - start >= RECOVERY_SECONDS:
                    raise timeout_error(msg)
            if not stalled and now >= end:
                break
            # A movement caller needs the next frame, not a fixed extra
            # half-frame of input after the new position is available.
            time.sleep(0.015 if after >= 0 and not stalled else 0.06)
        raise timeout_error(msg)

    def prepare_opener(self, plan, frame, *, confirmed_idle=False, departure=False):
        # Cooldown skipping belongs to combat, never to departure.
        actions = plan.steps or plan.loop
        if not actions:
            return frame
        role = actions[0].role
        name = rotation.name(role)
        if not confirmed_idle:
            frame = self.wait(after=frame.seq, timeout=1.2, msg="切人前角色数据中断",
                              timeout_error=OpenerFailed)
        # Late projectiles can arrive during the opener switch, before the
        # next flight controller has started reading movement samples.
        guard = Travel(self, log, transit=True) if self.departing and vars(self).get("travel_watch") else None
        end = time.monotonic() + 6.0
        retry_at = 0
        sent = 0
        confirmed = None
        while time.monotonic() < end:
            if guard and guard.defend_in_transit(frame):
                confirmed = None
                frame = self.wait(after=frame.seq, timeout=1.2, msg="防御后角色数据中断",
                                  timeout_error=OpenerFailed)
                continue
            if frame.in_battle is True and not departure:
                return frame
            target = rotation.roster(frame).get(role)
            ready = ((frame.in_battle is False or (departure and frame.in_battle is True))
                     and frame.mode == "play" and target
                     and not frame.capture_active and frame.top_page in ("", "pageMainCity"))
            if ready and departure and frame.mounted and frame.current != target.entity:
                log(f"传送后仍在骑乘，落地再切换起手角色 {name}")
                return frame
            if ready and frame.current == target.entity and not target.switching:
                if confirmed == frame.current or (confirmed_idle and not sent):
                    log(f"已确认起手角色 · {target.slot} 号 {name}")
                    return frame
                confirmed = frame.current
            else:
                confirmed = None
                now = time.monotonic()
                if sent >= 4 and now >= retry_at:
                    break
                if (ready and frame.mount == 0 and not rotation.active(frame).switching
                        and not target.switching and now >= retry_at):
                    sent += 1
                    log(f"切换起手角色 · {target.slot} 号 {name} · 第 {sent}/4 次")
                    self.key(ord(str(target.slot)))
                    retry_at = time.monotonic() + SWITCH_RETRY
            frame = self.wait(after=frame.seq, timeout=1.2, msg="切人时角色数据中断",
                              timeout_error=OpenerFailed)
        raise OpenerFailed(f"未确认起手角色 {name}，已尝试切换 {sent} 次")

    def confirm_after_return(self, plan, frame):
        try:
            if frame.mounted:
                frame = Travel(self, log).dismount()
            return self.prepare_opener(plan, frame, departure=True)
        except OpenerFailed as exc:
            raise RuntimeError(f"回传后仍{exc}，停止任务") from exc

    def release_lock(self):
        controls = Inputs(self)
        controls.press("middle")
        try:
            self.pause(0.075)
        finally:
            controls.release("middle")

    def turn(self, dx, dy=0):
        self.guard()
        if background.enabled:
            return background.channel.send("turn", dx, dy)
        api.mouse_event(wc.MOUSEEVENTF_MOVE, dx, dy, 0)

    def scroll_interaction(self, direction):
        self.guard()
        if background.enabled:
            return background.channel.send("wheel", direction * 120)
        api.mouse_event(wc.MOUSEEVENTF_WHEEL, 0, 0, direction * 120, 0)

    def key(self, code):
        self.guard()
        controls = Inputs(self)
        self.sending_escape = not background.enabled and code == wc.VK_ESCAPE
        try:
            controls.press(code)
            try:
                pressed = time.monotonic()
                self.pause(0.105)
                return pressed
            finally:
                controls.clear()
        finally:
            if self.sending_escape:
                self.sending_escape = False
                api.GetAsyncKeyState(wc.VK_ESCAPE)  # Consume the map/menu press.

    def move(self, f, x, y):
        self.guard()
        if background.enabled:
            if not (0 < x < f.width and 0 < y < f.height):
                raise RuntimeError("目标在游戏视口外")
            return background.channel.send("point", round(x), round(y), f.width, f.height)
        _, _, w, h = gui.GetClientRect(self.h)
        if min(f.width, f.height, w, h) <= 0 or abs(w / h - f.width / f.height) > 0.04:
            raise RuntimeError("游戏视口比例发生变化")
        pt = gui.ClientToScreen(self.h, (round(x * w / f.width), round(y * h / f.height)))
        if not (0 < x < f.width and 0 < y < f.height) or gui.WindowFromPoint(pt) != self.h:
            raise RuntimeError("目标被其他窗口遮挡或在屏幕外")
        api.SetCursorPos(pt)

    def click(self, f, point, *, verify=None, rapid=False, stationary=False):
        # A retry at the last virtual mouse position needs a real move event.
        if background.enabled and f.mode == "map":
            x, y = point
            self.move(f, x + (5 if x < f.width / 2 else -5), y)
            self.pause(0.05)
        # For a repeated hatchery click the virtual pointer is already in place.
        if not (stationary and background.enabled):
            self.move(f, *point)
            if not stationary:
                self.pause(0.02 if rapid else 0.12)
                self.move(f, *point)
        if verify is not None:
            try:
                current = read()
            except (OSError, ValueError):
                return False
            if not verify(current):
                return False
        controls = Inputs(self)
        controls.press("left")
        try:
            self.pause(0.05 if rapid else 0.09)
        finally:
            controls.clear()
        return True

    def drag_list(self, f, center, dy, blank=None, *, horizontal=False):
        """Drag within a scroll view, slowing down before releasing the mouse."""
        x, y = center
        def move_offset(offset):
            if horizontal:
                self.move(f, x + offset, y)
            else:
                self.move(f, x, y + offset)
        move_offset(-dy / 2)
        self.pause(0.04)
        current = read()
        if (current.top_page != f.top_page or current.in_battle is not False
                or (current.width, current.height) != (f.width, f.height)):
            raise RuntimeError("列表页面已改变，取消拖动")
        controls = Inputs(self)
        controls.press("left")
        try:
            self.pause(0.04)
            if horizontal:
                # Reverse slightly without releasing: a second press on a
                # horizontal tile can deposit food or open the seed dialog.
                steps = 4 if background.enabled else 7
                room = f.width - x - dy / 2 if dy > 0 else x + dy / 2
                pullback = min(max(3, abs(dy) * 0.021), f.width * 0.012, max(0, room - 2))
                overshoot = pullback if dy > 0 else -pullback
                # Some pickers consume the entire first move as their drag threshold.
                lead = min(abs(dy) * 0.25, max(18, f.width * 0.014))
                move_offset(-dy / 2 + (lead if dy > 0 else -lead))
                self.pause(0.025)
                for j in range(1, steps + 1):
                    move_offset((dy + overshoot) * (1 - (1 - j / steps) ** 2) - dy / 2)
                    if not background.enabled:
                        time.sleep(0.012)
                # Keep the button held while the scroll velocity falls. A
                # reversal immediately after a long swipe still leaves drift.
                self.pause(0.28)
                move_offset(dy / 2)
                self.pause(0.08)
            else:
                for j in range(1, 11):
                    move_offset(dy / 2 - dy * (1 - j / 10) ** 2)
                    time.sleep(0.008)
                self.pause(0.06 if blank else 0.24)
        finally:
            controls.clear()
        if blank and not horizontal:
            # A new press interrupts the game scroll view's inertial glide.
            self.pause(0.035)
            self.move(f, *blank)
            self.pause(0.035)
            current = read()
            if (current.top_page != f.top_page or current.in_battle is not False
                    or (current.width, current.height) != (f.width, f.height)):
                raise RuntimeError("列表已变化，取消按住空白处")
            controls.press("left")
            try:
                self.pause(0.10)
            finally:
                controls.clear()
        self.pause(0.04)

    def drag(self, f, dx, dy, previous=None):
        for scale in (1, 0.7, 0.45):
            vx, vy = round(dx * scale), round(dy * scale)
            start = drag_start(f, vx, vy, previous)
            if start:
                break
        else:
            raise RuntimeError("地图图标过密，未找到可拖动的空白位置")
        x, y = start
        retry = previous is not None
        self.move(f, x, y)
        fast = (self.scanning_map or background.enabled) and not retry
        self.pause(0.03 if fast else 0.12 if retry else 0.07)
        controls = Inputs(self)
        controls.press("mapdrag" if background.enabled else "left")
        try:
            self.pause(0.06 if fast else 0.32 if retry else 0.14)
            steps = max(14, min(24, math.ceil(math.hypot(vx, vy) / 48)))
            if fast:
                steps = max(8, steps // 2)
            for j in range(1, steps + 1):
                t = 0.5 - 0.5 * math.cos(math.pi * j / steps)
                self.move(f, x + t * vx, y + t * vy)
                time.sleep(0.019 if retry else 0.01)
            self.pause(0.05 if fast else 0.15 if retry else 0.10)
        finally:
            controls.clear()
        self.pause(0.04 if fast else 0.28 if retry else 0.18)
        return start

    def settled(self, f, s, recorded):
        prev = None
        stable = 0
        for _ in range(12):
            f = self.wait(after=f.seq)
            n = candidates(f, s, recorded)
            pos = n.screen or n.projected
            stable = stable + 1 if prev and math.dist(prev, pos) <= 4 else 0
            if stable >= 2:
                return f
            prev = pos
        raise RuntimeError("地图仍在移动，已停止拖拽")

    def zoom(self, f, direction):
        self.move(f, 0.48 * f.width, 0.45 * f.height)
        self.pause(0.1)
        if background.enabled:
            background.channel.send("wheel", direction * 120)
        else:
            api.mouse_event(wc.MOUSEEVENTF_WHEEL, 0, 0, direction * 120)
        self.pause(0.55)

    def prepare_segment_retry(self):
        """Stop route inputs and hand off directly to the map, even in combat."""
        self.release_inputs()
        self.deadline = time.monotonic() + 45
        self.guard()
        return self.wait(lambda v: v.mode in ("play", "map"))

    def finish_chest_battle(self, plan, frame):
        if frame.motion_ms is not None and frame.grounded is not True:
            frame = wait_landing(self, frame)
        if reason := rotation.blocker(frame, plan):
            raise RuntimeError(reason)
        return finish_combat(self, plan, [], set(), frame, chest=True)

    def open_map(self):
        f = self.wait(lambda f: f.mode != "busy")
        for attempt in range(3):
            if f.mode != "play" or f.top_page not in ("", "pageMainCity"):
                break
            log("按 M 打开大地图" if not attempt else "确认仍在大世界，重新按 M 打开地图")
            self.key(ord("M"))
            try:
                f = self.wait(
                    lambda g: g.mode != "play" or g.top_page not in ("", "pageMainCity"),
                    2.2,
                    after=f.seq,
                    timeout_error=SiteUnknown,
                )
                break
            except SiteUnknown:
                f = self.wait()
        page = self.wait(
            lambda g: g.mode == "map" and g.nodes and g.scene in waypoints(),
            14,
            "未检测到大地图，请检查 M 键绑定和当前界面",
            f.seq,
        )
        if page.scene != self.spot.world:
            from world_map import select_world

            if page.detail:
                self.key(wc.VK_ESCAPE)
                page = self.wait(lambda g: g.mode == "map" and not g.detail, after=page.seq)
            log(f"从地图 {page.scene} 切换至 {self.spot.world}")
            page = select_world(self, page, self.spot.world)
        return page

    def run_sweep(
        self,
        lines,
        pet,
        drawing=None,
        origin=None,
        transfers=None,
        family=False,
        recorded=False,
        shared=None,
        system=False,
        scheduled=False,
        next_sweep=False,
        test_path=False,
        avoid_boss=False,
        include_boss=True,
        capture_stop=None,
        capture_after=None,
        landed_node=None,
    ):
        # Reuse the non-combat traversal path, including edited and recorded edges.
        test_path = test_path or capture_stop is not None
        self.departing = False
        self.departure_battle = None
        self.pet = None if family else pet
        steps = (rotation.load_book().current or rotation.DEFAULT) if test_path else rotation.load()
        self.mount_mode = steps.mount_mode

        def ready(f):
            return f.mode == "play" and f.scene in (0, f.world) and (test_path or f.groups_ready)

        f = self.wait(ready, focus=False, msg="请回到大世界并等待刷新数据", any_world=True)
        catalog = spawn_groups()
        spots = [located(target(line, catalog), f) for line in lines]
        policy = Policy(include=include_boss, avoid=avoid_boss)
        if any(policy.blocked(s) for s in spots):
            raise ValueError("路径包含被 BOSS 设置禁用的站点，请调整设置或重新规划")
        extras = [(located(target(line, catalog), f), form) for line, form in shared or ()]
        groups = SweepGroups(catalog, extras, policy)
        if not test_path and groups.empty(spots, self.pet, f):
            self.skip_finish_pause = True
            log("全部子路径已扫荡完成，跳过本项")
            return EMPTY_SWEEP
        if not test_path and (reason := rotation.blocker(f, steps)):
            raise RuntimeError(reason)
        world = spots[0].world
        ignored_lines = set()
        if not test_path:
            mode = route_book.FAMILY if family else route_book.NAME
            ignored = route_book.read_ignored(route_book.ignore_file(world, mode, pet))
            ignored_lines = {s.line for s in spots if sweep.member_ids(s, self.pet) <= ignored}
        if f.world not in WORLDS or world not in WORLDS:
            raise ValueError("当前世界不支持跨图传送")
        if any(
            s.world != world or (s.chain[-1] != pet if family else pet not in s.forms)
            for s in spots
        ):
            raise ValueError("扫荡路径与当前世界或奇波不匹配")
        if system and (recorded or drawing != lines):
            raise ValueError("默认路径与站点不匹配")
        path = lines if drawing is None else drawing
        # A roaming species has one active station. Its static Wiki positions
        # have no altitude, and the source map cannot supply the missing Y.
        remote_roaming = world != f.world and spots[0].roaming
        if remote_roaming:
            if len(lines) != 1 or path != lines:
                raise ValueError("游荡奇波只能使用已确认的单个站点")
        else:
            route = sweep.resolve(path, spots)
        if transfers is None and drawing is None and not remote_roaming:
            # Callers without a preview supply an already ordered list of stops.
            pool = transfer_nodes(world, f.nodes if world == f.world else None)
            transfers = [
                leg.node
                for leg in sweep.plan(
                    f,
                    spots,
                    preview_nodes=pool,
                    fixed_order=True,
                    avoid_boss=avoid_boss,
                    include_boss=include_boss,
                )
            ]
        if transfers is None:
            transfers = [origin] + [None] * (len(lines) - 1)
        # A failed takeoff may change this run's pad, never the user's template.
        transfers = list(transfers)
        blocked_pads = set()
        if (
            len(transfers) != len(lines)
            or not transfers[0]
            or [v for v in path if type(v) is int] != lines
            or any(i is not None and (type(i) != int or i <= 0 or i in BORDERS) for i in transfers)
            or (remote_roaming and transfers[0] not in transfer_nodes(world))
        ):
            raise ValueError("传送计划与扫荡路径不匹配")

        def transfer_at(index, current):
            goal, node = spots[index], transfers[index]
            log(f"第 {index + 1} 站 · {'首领' if node in BOSSES else '节点'}传送 #{node}")
            landed = self.transfer(goal, current, node)
            if current.world != world:
                log(f"已跨图到达{WORLDS[world]}，等待目标地图刷新")
                current = self.wait(
                    lambda v: (
                        ready(v)
                        and (test_path or v.groups)
                        and v.world == world
                        and v.forward
                        and v.mount >= 0
                        and (test_path or v.team)
                    ),
                    30,
                    "跨图后角色或刷新状态尚未就绪",
                )
            elif landed is not None:
                current = landed
            return current

        if remote_roaming:
            self.spot = spots[0]
            self.focus_game()
            self.deadline = time.monotonic() + 180
            f = transfer_at(0, f)
            obj = self.spot.object_id
            if obj not in f.groups or obj not in f.born:
                try:
                    f = self.wait(
                        lambda v: ready(v) and obj in v.groups and obj in v.born,
                        timeout=5,
                        timeout_error=SiteUnknown,
                    )
                except SiteUnknown:
                    log("游荡奇波出生位置未确认，跳过本站")
                    return
            spots[0] = located(self.spot, f)
            if spots[0].y is None:
                log("游荡奇波已不在所选位置，跳过本站")
                return
            if policy.blocked(spots[0]):
                log("绕开其他 BOSS · 游荡奇波出生位置位于绕行范围内，跳过本站")
                return
            route = sweep.resolve(path, spots)
        tracks = {}
        if recorded:
            file = sweep.drawing(world, pet, 3 if family else 0)
            legacy = file.with_name(f"sweep-{world}-{pet}-0.json")
            # The incoming plan already omits ignored stops. Rebuild the same
            # filtered geometry from the full catalogue before comparing it.
            keys = route_book.read_ignored(route_book.ignore_file(
                world, route_book.FAMILY if family else route_book.NAME, pet))
            excluded = sweep.excluded_lines(
                (s for s in catalog.values() if s.world == world
                 and (s.chain[-1] == pet if family else pet in s.forms)), self.pet, keys
            ) if keys else set()
            saved, tracks, planned = sweep.load_user(
                file, spots, excluded, None if family else legacy, recorded
            )
            if not tracks or saved != drawing or planned != transfers:
                raise ValueError("用户路径已改变，请重新录制")
        shape = None
        if system:
            nodes = transfer_nodes(world, f.nodes if world == f.world else None)
            origins = {s.line: nodes[n] for s, n in zip(spots, transfers) if n}
            shape = Shape(world, pet, 3 if family else 0, spots, origins)
            if shape.error:
                raise ValueError(shape.error)
            tracks = {e.knots[-1].line: e for e in shape.edges if shape.changed(e)}
        if avoid_boss:
            nodes = transfer_nodes(world)
            origins = {s.line: nodes[n] for s, n in zip(spots, transfers) if n}
            legs = safe_route.legs(route, origins, tracks, shape, include_boss=include_boss)
            samples = {s.line: pts for s, pts in legs}
            route = spots
        preview_nodes = transfer_nodes(world, f.nodes if world == f.world else None)
        preview_origins = {s.line: preview_nodes.get(n) for s, n in zip(spots, transfers) if n}
        if isinstance(self.mixed, MixedSweep):
            detours = None
            if avoid_boss:
                detours = {s.line: safe_route.guide(samples[s.line], world, s.pet if include_boss else None)
                           for s in spots}
            planned = sections(route, preview_origins, tracks, shape, detours=detours)
            if capture_stop is not None:
                first = max(i for i in range(capture_stop + 1) if transfers[i])
                planned = {s.line: planned[s.line] for s in spots[first:capture_stop + 1]}
            bases = {s.line: f"{world}:r{s.object_id}" for s in spots if s.line in planned} if capture_stop is not None else None
            self.mixed.bind(world, planned, bases)
            if capture_stop is None and len(spots) == len(route) and (
                self.mixed.config.get("approaches") or self.mixed.chains
            ):
                spots, transfers = self.mixed.order(spots, transfers, preview_nodes)
                route = spots
                preview_origins = {s.line: preview_nodes[n] for s, n in zip(spots, transfers) if n}
        navigation = route_preview.Navigation(
            log, world, route, preview_origins, shape, tracks,
            samples=samples if avoid_boss else None, include_boss=include_boss,
        )
        strict = precise_navigation()
        strict_height = read_strict_height()
        if strict:
            log(f"精密导航已开启 · 跟随路径高度，允许上下 {strict_height:g} 米误差")
        self.spot = route[0]
        action = "开始测试路径，不战斗、不捕捉" if test_path else "开始扫荡"
        if capture_stop is not None:
            action = f"沿原路径前往第 {capture_stop + 1} 站捕捉"
        log(f"{action} · {len(spots)} 处 · {background.shortcut()} 停止")
        if not remote_roaming:
            self.focus_game()
        cleared = visited = skipped = blocked = 0
        pending_clears = []
        cleared_stops = set()
        fought = False
        completed = set()
        # Reserve idle spawns during travel. Hostiles can join another stop's battle.
        reserved = frozenset(p.object_id for area in spots for p in area.sites if p.object_id)
        if not test_path:
            regular = vars(self).get("scheduled_stops") or (
                self.mixed.regular if isinstance(self.mixed, MixedSweep) else ()
            )
            targets = SweepTargets(regular)
            for area in spots:
                targets.add(area, self.pet, groups, ignored_lines)
            for area, form in groups.shared:
                targets.add(area, form, groups)
            objects = {obj for w, obj in targets.by_object if w == world}
            groups.progress = SweepProgress(world, objects, log, targets=targets)
            groups.progress.observe(f)
        route_capture = None if test_path else RouteCapture(policy, completed, reserved)
        skip_until = 0
        station_cursors = [i for i, point in enumerate(route) if isinstance(point, Spot)]
        join_from = None
        original_edges = {e.knots[-1].line: e for e in shape.edges} if shape else tracks
        opener_pending = not test_path
        returned_to = None

        branch_resume = {}

        def unfinished_branch(index, end, frame):
            # A return via the same junction lets us omit a whole cleared
            # subtree. Never shortcut a one-way recorded approach or a warp.
            parts = []
            for i in range(index, end):
                goal = spots[i]
                edge = original_edges.get(goal.line)
                points = edge.points if edge is not None else None
                if isinstance(self.mixed, MixedSweep):
                    spec = self.mixed.chains.get(goal.line)
                    if spec and (len(spec["before"]) > 1 or spec["after"] or spec["departures"]):
                        return None
                    if self.mixed.assignments.get(goal.line):
                        return None
                    base = self.mixed.bases.get(goal.line)
                    edits = self.mixed.config.get("edits", {})
                    keys = [key for key in edits if task_paths.base_key(key) == base]
                    if len(keys) > 1:
                        return None
                    if keys:
                        points = task_paths.read_edge(keys[0], edits[keys[0]]).points
                    elif spec and spec["previous"] is not None:
                        points = [spots[i-1], goal]
                    elif points is None:
                        points = self.mixed.paths.get(goal.line)
                if not isinstance(points, (list, tuple)) or not points:
                    return None
                parts.append(points)
                if i > index and i not in cleared_stops and not groups.empty([goal], self.pet, frame):
                    path = task_paths.bypass_finished(parts)
                    return (i, path) if path else None
            return end, None

        def continuation(start, end):
            # Keep the original geometry across empty stops, but never across a transfer.
            points = []
            for index in range(start + 1, end + 1):
                line = spots[index].line
                edge = original_edges.get(line)
                if edge is not None and end == start + 1:
                    return edge
                if edge is not None:
                    segment = edge.points
                    if (points and shape and shape.automatic and line not in tracks
                            and spots[index - 1].line not in tracks
                            and (linked := terrain_routes.connect_gates(points, segment))):
                        points, segment = linked
                        segment = segment[1:]
                    points.extend(segment)
                elif avoid_boss:
                    points.extend(samples[line])
                else:
                    points.extend(route[station_cursors[index - 1]:station_cursors[index] + 1])
            return safe_route.Flight(points, False)

        def next_leg(index):
            return next(
                (i for i in range(index + 1, len(spots)) if transfers[i] is not None),
                len(spots),
            )

        def visit(goal, replay_until, *, resume_boss=False):
            nonlocal visited, skipped, skip_until, f, cleared, fought, arrived
            nonlocal opener_pending, returned_to, join_from
            self.deadline = time.monotonic() + 180
            self.guard()
            if visited < skip_until:
                visited += int(isinstance(goal, Spot))
                return
            recovering = replay_until >= visited
            replaying_chain = recovering and replay_until == pending_chain
            if recovering or transfers[visited] is not None:
                branch_resume.clear()
                join_from = None
            if not test_path and isinstance(goal, Spot) and transfers[visited] is not None and not resume_boss:
                end = next_leg(visited)
                if visited and not recovering:
                    f = self.wait(ready)
                if not replaying_chain and groups.empty(spots[max(visited, replay_until):end], self.pet, f):
                    if recovering and f.in_battle:
                        # The last target may have died while an unrelated enemy
                        # still holds aggro. Finish the requested escape anyway.
                        self.spot = goal
                        f = transfer_at(visited, f)
                    log(f"第 {visited + 1} 至 {end} 站已清空，跳过本段剩余点位")
                    skipped += end - max(visited, replay_until)
                    skip_until = end
                    visited += 1
                    return
            if test_path:
                monitor = battle_check = None
            else:
                rules = catch_rules.load()
                options = catch_rules.active(rules)
                monitor = (
                    route_capture
                    if getattr(rules, "any_special", False)
                    else rainbow_monitor(options, completed, reserved)
                )
                battle_check = partial(finish_combat, self, steps, options, completed, reserved=reserved)
            if isinstance(self.mixed, MixedSweep) and (not test_path or capture_stop is not None):
                monitor = self.mixed.monitor(monitor, policy.avoid, spots[visited].line)
            if not isinstance(goal, Spot):
                # Legacy hand-drawn routes visit each bend as its own goal.
                if (not recovering and visited in cleared_stops) or join_from is not None:
                    return
                first = station_cursors[visited - 1] + 1 if visited else 0
                navigation.select(f"{spots[visited].line}:{cursor - first + 1}")
                mover = Travel(self, log, transit=True)
                mover.strict = strict
                mover.strict_height = strict_height
                mover.capture_check = monitor
                mover.battle_check = battle_check
                try:
                    mover.approach(
                        self.wait(lambda v: ready(v) and v.forward and v.mount >= 0),
                        goal,
                        keep_mount=True,
                    )
                finally:
                    mover.keys()
                return
            self.spot = goal
            navigation.begin(goal.line, passed_bends=(
                join_from is None and cursor > 0 and not isinstance(route[cursor - 1], Spot)
            ))
            node_id = transfers[visited]
            if (opener_pending and not visited and f.world == world
                    and f.mount == 0 and f.in_battle is not True):
                f = self.prepare_opener(steps, f, departure=True)
                opener_pending = False
            # A resumed sweep can already be standing on the first live pack.
            if (
                not test_path and not recovering and not visited
                and f.world == world
                and (spread_out(goal) or (system and goal.dist(f) <= LOCK_RANGE and f.mount == 0))
                and not f.scanned
            ):
                f = self.wait(lambda v: ready(v) and v.scanned, msg="无法核对首站现场成员")
            combat_station = not test_path and not boss_site(goal) and visited >= replay_until
            on_site = (
                not test_path and not recovering and visited == 0
                and f.world == world
                and (f.in_battle or (system and (spread_out(goal) or live_member(goal, f))))
                and f.mount == 0
                and any(
                    p.dist(f) <= OPENING_RANGE if combat_station else (
                        p.dist(f) <= LOCK_RANGE
                        and p.y is not None
                        and (
                            abs(f.y - p.y) <= 5
                            or (system and live_member(goal, f) and 7 <= f.y - p.y <= 20)
                        )
                    )
                    for p in (goal, *member_positions(goal, f))
                )
                and site_count(goal, f)
            )
            if on_site and not f.in_battle:
                endpoint = route_endpoint(tracks.get(goal.line))
                if endpoint is not None and (
                    math.hypot(endpoint.x - f.x, endpoint.z - f.z) > (OPENING_RANGE if combat_station else 4)
                    or (not combat_station and abs(endpoint.y - f.y) > 5)
                ):
                    on_site = False
                if isinstance(self.mixed, MixedSweep) and self.mixed.config.get("edits"):
                    base = self.mixed.bases.get(goal.line)
                    if any(task_paths.base_key(k) == base for k in self.mixed.config["edits"]):
                        on_site = False
            if returned_to == visited:
                returned_to = None
            elif resume_boss:
                on_site = True
                log("BOSS 场内恢复 · 原地重新读取点位，不传送")
            elif on_site:
                log("已在首站范围内，原地复核目标")
            elif node_id is not None and (not remote_roaming or recovering):
                if visited and test_path and not recovering:
                    f = self.wait(ready)
                crossing = f.world != world
                f = transfer_at(visited, f)
                if not test_path and crossing and not replaying_chain and groups.empty(spots[visited:end], self.pet, f):
                    log(f"跨图复核 · 第 {visited + 1} 至 {end} 站已清空，跳过本段移动")
                    navigation.select("-")
                    skipped += end - visited
                    skip_until = end
                    visited += 1
                    return
            if opener_pending and not (self.departing and node_id is None and f.in_battle):
                f = self.prepare_opener(steps, f, departure=True)
                opener_pending = f.mounted is True
            # A recorded leg may be the only safe approach to the next target.
            # Replay its geometry without engaging an already cleared station.
            empty_stop = not test_path and not resume_boss and (
                visited in cleared_stops or groups.empty([goal], self.pet, f)
            )
            if empty_stop and not recovering and capture_stop is None and visited not in branch_resume:
                resume = unfinished_branch(visited, next_leg(visited), f)
                if resume:
                    target, points = resume
                    if points:
                        branch_resume[target] = safe_route.Flight(points, node_id is not None, edited=True)
                        log(f"分支已清空 · 跳过第 {visited + 1} 至 {target} 站，沿原路前往下一分支")
                    else:
                        log(f"剩余分支已清空 · 跳过第 {visited + 1} 至 {target} 站")
                    skipped += target - visited
                    skip_until = target
                    visited += 1
                    join_from = None
                    navigation.select("-")
                    return
            # Skipping the action must not remove the approach to a later
            # stop. This also applies to system curves and user-drawn bends.
            transit_only = empty_stop and (
                replaying_chain or visited < replay_until or (
                    not recovering and (
                        # A mixed replacement is per station. It cannot use
                        # continuation() to recover an earlier station's bends.
                        (visited + 1 < next_leg(visited)
                         and (join_from is None or isinstance(self.mixed, MixedSweep)))
                        or (recorded and goal.line in tracks and node_id is None and join_from is None)
                    )
                )
            )
            if empty_stop and not transit_only:
                if visited >= replay_until:
                    skipped += 1
                log(f"第 {visited + 1} 站已清空，跳过本站")
                navigation.select("-")
                visited += 1
                fought = False
                return
            self.spot = goal if test_path else groups.at(goal, self.pet, f)
            visited += 1
            if not test_path and not recovering and not transit_only and inactive_station(self.spot, f):
                if any(groups.progress.encountered(p) for p in self.spot.sites):
                    log(f"串点复核 · #{self.spot.object_id} 已交战，暂未激活，仅跳过本轮")
                else:
                    ignored_lines.update(ignore_inactive(self.spot, catalog))
                skipped += 1
                navigation.select("-")
                return
            phase = "沿原路线经过" if transit_only or visited <= replay_until else (
                "捕捉赶路" if capture_stop is not None else "测试路径" if test_path else "扫荡"
            )
            log(f"{phase} {visited}/{len(spots)} · {self.spot.title}")
            joining = join_from is not None
            mover = Travel(self, log, transit=True, after_battle=joining)
            mover.sweep_leg = True
            if combat_station and not transit_only:
                mover.combat_radius = OPENING_RANGE
            mover.capture_check = monitor
            mover.battle_check = battle_check
            fought = False
            mover.departure = node_id is not None
            mover.live_start = not test_path and visited > 1 and node_id is None
            mover.strict = strict
            mover.strict_height = strict_height
            mover.navigation = navigation
            mover.keep_for_capture = not test_path and bool(options) and not boss_site(goal)
            if avoid_boss:
                mover.zones = zones_for(world, goal.pet if include_boss else None)
            landing = None
            if not on_site:
                branch = branch_resume.pop(visited - 1, None)
                path = branch or (continuation(join_from, visited - 1) if joining else tracks.get(goal.line))
                # Rejoining after combat keeps the original flight controller
                # unless any of the joined legs is recorded or hand-edited.
                first_leg = join_from + 1 if joining else visited - 1
                mover.auto_terrain = bool(shape and shape.automatic and not branch and all(
                    spots[i].line not in tracks for i in range(first_leg, visited)
                ))
                mover.pass_through = bool(transit_only or visited <= replay_until
                                          or (test_path and (capture_stop is None or visited <= capture_stop)))
                if visited < len(spots) and transfers[visited] is None and not test_path:
                    mover.next_station = spots[visited]
                if mover.auto_terrain and path is None and len(original_edges[goal.line].knots) > 2:
                    path = original_edges[goal.line]
                join_from = None
                # Replay handles detours on intact legs, including post-combat joins.
                if avoid_boss and not ((mover.departure or mover.live_start) and path is not None):
                    actual = self.wait(
                        lambda v: ready(v) and v.mount >= 0 and v.forward, timeout=12
                    )
                    diversion = safe_route.flight(
                        actual,
                        samples[goal.line],
                        world,
                        node_id is not None,
                        pet=goal.pet if include_boss else None,
                        edited=system and path is not None,
                    )
                    if diversion:
                        log(f"绕开其他 BOSS · 实际位置起算 · {len(diversion.points)} 个引导点")
                        path = diversion
                if not branch and isinstance(self.mixed, MixedSweep) and (not test_path or capture_stop is not None):
                    primary = (Stop("特殊奇波捕捉", goal, goal.object_id, None, avoid_boss)
                               if capture_stop is not None else Stop("奇波扫荡", goal, goal.line, self.pet, avoid_boss))
                    actual = self.wait(lambda v: ready(v) and v.mount >= 0 and v.forward)
                    _, replacement = self.mixed.prepare_leg(mover, actual, goal.line, primary)
                    if replacement:
                        path = replacement
                if path:
                    landing = route_endpoint(path)
                    self.spot = mover.spot = at_landing(self.spot, landing)
                    if combat_station and not transit_only and not spread_out(self.spot):
                        mover.scan_station = StationScan(self.spot)
                    mover.run(path)
                else:
                    mover.direct_system_leg = system
                    mover.run()
            arrived = True
            navigation.select("-")
            if not on_site and mover.flown_past is True:
                skipped += int(visited > replay_until)
                reported.add(visited - 1)
                f = self.wait(ready)
                if f.in_battle or not f.mounted:
                    self.release_inputs()
                return
            if transit_only:
                skipped += int(visited > replay_until)
                return
            if test_path or visited <= replay_until:
                return
            self.departing = False
            boss_here = boss_site(goal)
            f = self.wait(ready, timeout=90 if boss_here else 4)
            cleared += delayed_clears(pending_clears, f)
            self.spot = at_landing(groups.at(goal, self.pet, f), landing)
            # A cached mask alone can predate arrival. Accept a confirmed live
            # member immediately, otherwise wait for a fresh group scan.
            if (goal.conditional or site_count(self.spot, f)) and (
                f.mount < 0 or not live_member(self.spot, f)
            ):
                scan = f.seq
                f = self.wait(
                    lambda v, scan=scan: (
                        ready(v)
                        and v.mount >= 0
                        and (v.refreshed_after(scan) or live_member(self.spot, v))
                    ),
                    timeout=90 if boss_here else 4,
                )
                self.spot = at_landing(groups.at(goal, self.pet, f), landing)
            station = self.spot
            if groups.progress.cleared(station, f):
                skipped += 1
                return
            if goal.line in ignored_lines:
                skipped += 1
                log(f"第 {visited} 站已忽略，跳过本站")
                return
            if inactive_station(station, f):
                if any(groups.progress.encountered(p) for p in station.sites):
                    log(f"串点复核 · #{station.object_id} 已交战，暂未激活，仅跳过本轮")
                else:
                    ignored_lines.update(ignore_inactive(station, catalog))
                skipped += 1
                return
            if (f.mounted and f.in_battle is False and not boss_here and not spread_out(station)
                    and site_count(station, f) and cached_station(station, f)
                    and not live_member(station, f) and not confirm_spawn(self, station, f)):
                # Capture preparation also used to descend and re-centre on
                # a pin with only a cached group mask. Stay at flight height.
                skipped += 1
                reported.add(visited - 1)
                return
            if spread_out(station) and not f.scanned:
                f = self.wait(lambda v: ready(v) and v.scanned, msg="等待分散成员的位置超时")
            parts = [station] if boss_here else station_parts(station, f, options)
            transferring_next = visited < len(spots) and transfers[visited] is not None

            def leave_in_combat(frame, confirmed):
                nonlocal skipped, skip_until, opener_pending
                if frame.in_battle is not True:
                    return False
                if not confirmed and (site_count(station, frame) != 0 or live_member(station, frame)):
                    return False
                # A split group or a neighbouring pack can die to the same hit.
                # Never skip a live or unknown stop on the current leg.
                end = next_leg(visited - 1)
                if end > visited and not groups.empty(spots[visited:end], self.pet, frame):
                    return False
                if not next_sweep and (end == len(spots) or groups.empty(spots[end:], self.pet, frame)):
                    return False
                skipped += end - visited
                skip_until = end
                opener_pending = True
                log("本段目标已清空，仍在战斗中，直接传送至下一段，落地后再切起手角色")
                return True

            progress = RotationProgress()
            departure = DepartureBattle(self, battle_check, progress)
            complete = True
            for index, part in enumerate(parts, 1):
                self.spot = part
                if part is not station:
                    f = self.wait(ready)
                    if site_count(part, f) == 0:
                        continue
                    if not f.scanned:
                        f = self.wait(lambda v: ready(v) and v.scanned)
                    active = [p for p in member_positions(part, f) if alive(p, f)]
                    if active:
                        anchor = min(active, key=lambda p: p.dist(part))
                        part = replace(
                            part, x=anchor.x, y=anchor.y, z=anchor.z, members=tuple(active)
                        )
                        self.spot = part
                    if policy.blocked(part, goal.pet):
                        log("分散成员位于绕行范围，已跳过")
                        complete = False
                        continue
                    if f.locked and not matches(part, f):
                        self.release_lock()
                        f = self.wait(ready)
                    log(
                        f"群居点成员分散 · 靠近第 {index}/{len(parts)} 组 · 距离 {part.dist(f):.1f} m"
                    )
                    mover = Travel(self, log, transit=True)
                    mover.capture_check = monitor
                    mover.battle_check = battle_check
                    mover.keep_for_capture = bool(options) and not boss_here
                    if combat_station:
                        mover.combat_radius = OPENING_RANGE
                    needs_move = (part.dist(f) > OPENING_RANGE if combat_station
                                  else part.dist(f) > 5 or part.y - f.y > 5)
                    if not matches(part, f) and needs_move:
                        local_path = None
                        if avoid_boss:
                            mover.zones = zones_for(world, goal.pet if include_boss else None)
                            local_path = safe_route.flight(
                                f, [f, part], world, False, pet=goal.pet if include_boss else None
                            )
                        if local_path:
                            mover.run(local_path)
                        else:
                            mover.run()
                        f = self.wait(ready)
                mover.spot = part
                mover.combat_radius = 0
                mover.confirm_spawn = confirm_spawn
                with (
                    Catcher(self, options, log, completed=completed, monitor=True, reserved=reserved,
                            station=station if part is not station else None)
                    if options
                    else nullcontext() as catcher
                ):
                    f, capturing, captured_mounted = prepare_station_capture(
                        mover, f, part, catcher, steps, boss_here
                    )
                    if not site_count(self.spot, f) and not capturing:
                        log("未刷新或状态未知，保持骑乘继续")
                        complete = False
                        continue
                    if captured_mounted:
                        fought = True
                        # Never fall through to an attack while mounted, even on
                        # an inconclusive refresh or an incomplete split group.
                        complete = (remaining(self) == 0) and complete
                        f = self.wait(ready)
                        continue
                    if reason := rotation.blocker(f, steps):
                        raise RuntimeError(reason)
                    if f.mounted:
                        if capturing:
                            mover.dismount(capture=True)
                        else:
                            mover.dismount()
                        landed = self.wait(ready, timeout=90 if boss_here else 4)
                        if landed.mount == 0 and landed.motion_ms is not None:
                            wait_landing(self, landed)
                    f = self.wait(ready, timeout=90 if boss_here else 4)
                    if not boss_here and capturing:
                        f = check_station_landing(mover, self.spot, f, avoid_boss)
                    if f.mount != 0 or (not site_count(self.spot, f) and not capturing):
                        log("保持骑乘，未计入清理" if f.mounted else "目标已消失，继续下一处")
                        complete = False
                        continue
                    if opener_pending and not capturing and f.mount == 0 and f.in_battle is False:
                        f = self.prepare_opener(steps, f)
                        opener_pending = False
                    eligible(f, self.spot)
                    if part is not station:
                        # Splitting a spread-out group changes approach points,
                        # never the set of task members allowed for lock-on.
                        self.spot = station
                    departure.observe(f)
                    complete = fight_site(self, steps, catcher, progress=progress) and complete
                fought = True
                f = self.wait(ready, timeout=90 if boss_here else 4)
                log(f"离站复核 · 战斗状态 {f.in_battle} · 残留锁定 #{f.locked}")
                if progress.timed_out:
                    if f.locked:
                        self.release_lock()
                    opener_pending = transferring_next
                    break
                if complete and index == len(parts) and (not boss_here or departure.needs_check(f)):
                    chain = self.mixed.chains.get(goal.line) if isinstance(self.mixed, MixedSweep) else None
                    extension = chain and (chain["after"] or chain["departures"])
                    if (visited < len(spots) or next_sweep or extension or scheduled
                            or departure.needs_check(f)):
                        f = leave_cleared_station(self, f, departure)
                        if f.in_battle:
                            opener_pending = True
                            if not extension:
                                leave_in_combat(f, True)
                            break
                elif leave_in_combat(f, complete and index == len(parts)):
                    break
                if f.in_battle is not True:
                    if f.locked and not self.departing:
                        self.release_lock()
                    f = self.prepare_opener(steps, f)
                    if self.departing and f.in_battle is True:
                        f = leave_cleared_station(self, f, departure)
                        if f.in_battle:
                            opener_pending = True
                            break
                if transferring_next and index == len(parts) and f.in_battle:
                    opener_pending = True
                    continue
                if f.in_battle and f.mount == 0:
                    # A nearby aggressor can keep the same fight alive after the
                    # station clears. Keep its loop cursor until actual disengagement.
                    mover.battle_check = partial(battle_check, progress=progress)
                    f = mover.finish_battle(f)
                elif f.in_battle is None and f.locked:
                    self.release_lock()
                if f.in_battle is False and part is not station and not departure.needs_check(f):
                    progress = RotationProgress()
                    self.spot = station
                    departure = DepartureBattle(self, battle_check, progress)
            self.spot = station
            if progress.timed_out:
                skipped += 1
                join_from = visited - 1
                return
            # A group can vanish on approach while an unrelated enemy attacks.
            if (not transferring_next and f.in_battle and f.mount == 0 and not fought
                    and not leave_in_combat(f, False)):
                f = mover.finish_battle(f)
            if parts[0] is not station or (fought and not complete):
                # Cleanup can defeat the final member after the main rotation
                # lost its lock. Only a real zero mask can promote the result.
                latest = self.wait(ready)
                verified = site_count(station, latest) == 0 and not live_member(station, latest)
                if verified and not complete:
                    log(f"离站复核 · 已确认本站清空 #{station.object_id}")
                complete = verified
            if complete:
                cleared += 1
                cleared_stops.add(visited - 1)
                join_from = visited - 1
            elif fought:
                join_from = visited - 1
                pending_clears.append(station)

        # Keep the original transfer, edited edges, recording and intermediate
        # bends. Rejoin the failed station without fighting completed stops again.
        cursor = leg_cursor = leg_start = 0
        if capture_stop is not None:
            if not 0 <= capture_stop < len(spots):
                raise ValueError("捕捉站点已变化")
            leg_start = visited = max(i for i in range(capture_stop + 1) if transfers[i])
            leg_cursor = cursor = station_cursors[leg_start]
            if capture_after is not None and leg_start <= capture_after < capture_stop:
                # Resume immediately after the previous stop, including any drawn
                # bends. Keep the leg origin for genuine navigation failures.
                cursor = station_cursors[capture_after] + 1
                visited = capture_after + 1
            elif transfers[leg_start] == landed_node:
                returned_to = leg_start
        replay_until = -1
        pending_chain = None
        resume_boss = False
        retries = {}
        pools = water.Pools(world, log)
        reported = set()

        def report_home_stop(index):
            nonlocal f
            if not test_path and index not in reported and "_crossing_flight" not in vars(self):
                reported.add(index)
                if f.in_battle is True:
                    return
                updated = home_idle.checkpoint(self, f"奇波扫荡第 {index + 1} 站结束")
                if updated:
                    f = self.wait(ready, any_world=True)

        while cursor < len(route):
            goal = route[cursor]
            station_index = visited
            arrived = False
            if isinstance(goal, Spot) and transfers[visited] is not None:
                release_crossing(self)
                leg_cursor, leg_start = cursor, visited
            try:
                self.replay_on_reset = True
                local_resume, resume_boss = resume_boss, False
                self.pools = pools
                self.sweep_progress = groups.progress
                try:
                    visit(goal, replay_until, resume_boss=local_resume)
                    if (arrived and not test_path and (f.in_battle is not True or self.departing)
                            and isinstance(self.mixed, MixedSweep)
                            and isinstance(goal, Spot) and station_index >= replay_until):
                        # Keep the approach to an interrupted extension even if
                        # the primary encounter has already cleared every slot.
                        pending_chain = station_index
                        self.mixed.finish_chain(self, goal, policy.avoid)
                        pending_chain = None
                finally:
                    self.sweep_progress = None
                    self.pools = None
            except CaptureTimeout as exc:
                self.release_inputs()
                f = self.wait(ready)
                log(f"{exc}，跳过本站，不计入清理")
                if isinstance(goal, Spot):
                    visited = station_index + 1
                    skipped += int(station_index >= replay_until)
                    members = {(p.object_id, p.group_id, p.slot) for p in self.spot.sites}
                    groups.progress.unreachable.update(e for e, slot in f.foes.items() if slot in members)
                navigation.select("-")
                fought = False
            except MissingCaptureSample as exc:
                self.release_inputs()
                if groups.progress and groups.progress.encountered(exc.site):
                    log(f"串点复核 · {exc}，已有交战或捕捉记录，仅跳过本轮")
                else:
                    ignored_lines.update(ignore_missing(exc, catalog))
                if isinstance(goal, Spot):
                    visited = station_index + 1
                    skipped += int(station_index >= replay_until)
                navigation.select("-")
                fought = False
                f = self.wait(ready)
            except OpenerFailed as exc:
                self.release_inputs()
                self.deadline = time.monotonic() + 180
                self.spot = spots[leg_start]
                navigation.select("-")
                log(f"{exc} · 回传至本段传送点 #{transfers[leg_start]} 重新切人")
                f = self.wait(ready, any_world=True)
                f = self.confirm_after_return(steps, transfer_at(leg_start, f))
                opener_pending = False
                returned_to = leg_start
                replay_until = max(replay_until, station_index)
                cursor, visited = leg_cursor, leg_start
                fought = False
                continue
            except DailyReplay:
                self.replay_on_reset = False
                self.release_inputs()
                self.deadline = time.monotonic() + 180
                f = self.wait(ready, timeout=30, any_world=True, msg="月卡处理后地图数据未恢复")
                replay_until = max(replay_until, station_index)
                cursor, visited = leg_cursor, leg_start
                fought = False
                navigation.select("-")
                log(f"月卡处理后返回本段传送点 #{transfers[leg_start]}，沿原路线重走至第 {replay_until + 1} 站")
                continue
            except (RetrySegment, MountUnavailable, water.EnteredWater) as exc:
                self.replay_on_reset = False
                if isinstance(exc, water.EnteredWater):
                    # Return even if a boss had aggro. Waiting in the pond cannot
                    # restore movement. The regular retry budget still applies.
                    self.release_inputs()
                    self.deadline = time.monotonic() + 180
                    self.spot = spots[leg_start]
                    navigation.select("-")
                    log(f"{exc} · 回传 #{transfers[leg_start]} 后重返第 {max(station_index, replay_until)+1} 站")
                    f = transfer_at(leg_start, self.wait(ready, any_world=True))
                    pools.recovering = False
                    returned_to = leg_start
                    arrived = False
                if arrived and pending_chain != station_index and not test_path and isinstance(goal, Spot) and boss_site(goal):
                    # Recovery after arrival must never enter the route replay
                    # branch, which would reopen M even while the boss is alive.
                    self.release_inputs()
                    self.deadline = time.monotonic() + 180
                    log(f"BOSS 场内等待操作恢复，不回传 · {exc}")
                    self.pause(0.35)
                    f = self.wait(lambda v: ready(v) and v.mount >= 0, timeout=90)
                    visited = station_index
                    resume_boss = True
                    continue
                failed = max(replay_until, station_index)
                attempts = retries.get(failed, 0) + 1
                retries[failed] = attempts
                f = self.prepare_segment_retry()
                if (isinstance(exc, DepartureBlocked) and attempts <= 2 and not test_path
                        and shape and shape.automatic and spots[leg_start].line not in tracks):
                    blocked_pads.add(transfers[leg_start])
                    origin_spot = spots[leg_start]
                    zones = zones_for(world, origin_spot.pet if include_boss else None) if avoid_boss else ()
                    try:
                        node = recovery_node(transfer_nodes(world, f.nodes), f, origin_spot, zones,
                                             excluded=blocked_pads)
                    except RetrySegment:
                        log("附近没有可替换的起飞点，停止重复传送")
                        attempts = 3
                    else:
                        log(f"原落点无法起飞，改从 #{node} 接入当前路段")
                        transfers[leg_start] = node
                if attempts > 2:
                    if capture_stop is not None:
                        raise RuntimeError("特殊奇波路径重走两次仍受阻，未到达捕捉站点") from exc
                    # A failed encounter need not strand the rest of its leg.
                    # If the path itself is blocked, resume at the next transfer
                    # rather than cutting across terrain or a recorded bend.
                    resume = failed + 1 if arrived and station_index == failed else next_leg(failed)
                    for index in range(failed, resume):
                        report_home_stop(index)
                    blocked += resume - failed
                    log(f"回传重走两次仍受阻 · {exc} · 跳过第 {failed + 1} 至 {resume} 站，不计入清理")
                    fought = False
                    if resume == len(spots):
                        if f.in_battle:
                            log("没有可继续的站点，直接传送离开战斗，不再重走")
                            self.spot = spots[leg_start]
                            transfer_at(leg_start, f)
                        visited = resume
                        break
                    if transfers[resume] is not None:
                        returned_to = None
                        cursor, visited, replay_until = station_cursors[resume], resume, -1
                        continue
                    failed = resume
                    log(f"沿原路径接回第 {failed + 1} 站")
                else:
                    log(
                        f"{exc} · 返回本段传送点 #{transfers[leg_start]} "
                        f"重走至第 {failed + 1} 站 · {attempts}/2"
                    )
                cursor, visited, replay_until = leg_cursor, leg_start, failed
                fought = False
                continue
            finally:
                self.replay_on_reset = False
            if isinstance(goal, Spot) and visited > station_index:
                report_home_stop(station_index)
            if capture_stop is not None and arrived and station_index == capture_stop:
                return self.spot
            cursor += 1
        release_crossing(self)
        blocked_note = f" · 受阻跳过 {blocked} 处" if blocked else ""
        if test_path:
            self.finish_summary = f"路径测试完成 · 经过 {visited - blocked} 处站点{blocked_note}"
            log(self.finish_summary)
            return
        if pending_clears:
            try:
                latest = self.wait(
                    lambda v: (
                        ready(v)
                        and v.scanned
                        and any(site_count(p, v) == 0 for p in pending_clears)
                    ),
                    timeout=1.7,
                    timeout_error=SiteUnknown,
                )
            except SiteUnknown:
                pass
            else:
                cleared += delayed_clears(pending_clears, latest)
        summary = f"扫荡结束 · 经过 {visited - skipped - blocked} 处 · 已清理 {cleared} 处{blocked_note}"
        self.finish_summary = summary + (f" · 已跳过 {skipped} 处" if skipped else "")
        log(self.finish_summary)
        if skipped == len(spots):
            return EMPTY_SWEEP

    def focus_game(self):
        if background.enabled:
            self.guard()
            channel = background.channel
            # Only retry idle connection checks. A missing acknowledgement
            # for an actual key or click says nothing about whether it ran.
            delays = (0.3, 0.6, 1.2, 2.4) if not channel.held else ()
            attempt = 0
            while True:
                try:
                    channel.send("probe")
                except background.InputTimeout as exc:
                    if attempt == len(delays):
                        raise background.InputTimeout(
                            f"后台连接检查连续 {attempt + 1} 次未成功 · {exc}"
                        ) from exc
                    delay = delays[attempt]
                    attempt += 1
                    log(f"后台连接检查超时 · {delay:g} 秒后重试 {attempt}/{len(delays)}")
                    # send() disabled the channel. Keep it disabled until the
                    # stop request, deadline and original window have been checked.
                    self.pause(delay)
                    self.guard()
                    channel.bind(self.pid)
                else:
                    if attempt:
                        log(f"后台连接已恢复 · 重试 {attempt} 次 · 重新确认游戏界面")
                    return
        try:
            if gui.IsIconic(self.h):
                gui.ShowWindow(self.h, wc.SW_RESTORE)
            gui.SetForegroundWindow(self.h)
        except (pywintypes.error, OSError, RuntimeError):
            log("Windows 未允许切换前台，请手动切换到游戏")
        if gui.GetForegroundWindow() != self.h:
            log("请在 15 秒内切到游戏窗口")
            end = time.monotonic() + 15
            while gui.GetForegroundWindow() != self.h and time.monotonic() < end:
                self.guard(False)
                time.sleep(0.1)
        self.pause(0.6)

    def run_test(
        self,
        *,
        defense_only=False,
        counter_time=rotation.DEFAULT.counter_time,
        auto_break=True,
        break_time=rotation.DEFAULT.break_time,
    ):
        with sweep_session(self, pause_on_finish=False):
            self.run_ready_test(defense_only, counter_time, auto_break, break_time)

    def run_ready_test(self, defense_only, counter_time, auto_break, break_time):
        first = self.wait(focus=False, any_world=True)
        if defense_only:
            plan = replace(
                rotation.DEFAULT,
                defend=True,
                counter_time=counter_time,
                auto_break=auto_break,
                break_time=break_time,
            )
            hero = rotation.active(first)
            if not hero or hero.hp <= 0:
                raise RuntimeError("请确认当前角色存活并等待 Lua 读取编队")
        else:
            if not TEST_PLAN.is_file():
                raise RuntimeError("未找到测试方案")
            plan = rotation.load(TEST_PLAN)
            eligible(first, None)
            if reason := rotation.blocker(first, plan):
                raise RuntimeError(reason)
        if first.mode != "play" or first.mount != 0 or first.world not in waypoints():
            raise RuntimeError("请在可战斗的大世界下坐骑后测试")
        self.test_world = first.world
        self.guard(False)
        log("正在检查 Lua 后台输入，Ctrl+F5 停止测试" if background.enabled else "正在切换到游戏，Esc 停止测试")
        self.focus_game()
        self.guard()
        battle = Battle(self, log, plan)
        battle.dodge_anchor = XYZ(first.x, first.y, first.z)
        if defense_only:
            battle.run_defense_test()
        else:
            battle.run()

    def transfer(self, s, first, recorded=None):
        self.departing = False
        self.release_inputs()
        if first.in_battle:
            log("战斗中直接打开地图传送")
        self.map_origin = first.world
        try:
            landed = self.transfer_from_map(s, first, recorded)
            if isinstance(self.mixed, MixedSweep) and not self.scanning_map:
                self.mixed.landing = (s.world, recorded, landed.seq)
            return landed
        finally:
            del self.map_origin

    def select_map_icon(self, page, node):
        def confirmed(frame):
            return (frame.mode == "map" and frame.scene == page.scene
                    and frame.selected == node.id and frame.detail and frame.button)

        self.click(page, node.screen)
        log(f"已发送图标点击 · {node.name} #{node.id} {node.screen}")
        started = time.monotonic()
        retried = False
        previous = page
        while time.monotonic() - started < 5:
            frame = self.wait(after=previous.seq)
            if confirmed(frame):
                return frame
            if frame.mode != "map" or frame.scene != page.scene:
                raise RuntimeError(f"选择 #{node.id} 时地图已切换，取消点击")
            if (not retried and time.monotonic() - started >= 1.5
                    and same_map_icon(page, previous, node) and same_map_icon(page, frame, node)):
                retried = True
                if background.enabled and not background.channel.held:
                    self.focus_game()
                    fresh = self.wait(after=frame.seq)
                    if confirmed(fresh):
                        return fresh
                    if not same_map_icon(page, fresh, node):
                        previous = fresh
                        continue
                    frame = fresh
                current = frame.nodes[node.id]
                if self.click(frame, current.screen, verify=lambda r: same_map_icon(frame, r, current)):
                    log(f"未打开详情，已复核并补点图标 · {node.name} #{node.id} {current.screen}")
                else:
                    log("图标补点前界面已变化或数据不可用，取消补点")
            previous = frame
        raise RuntimeError(
            f"未确认 {node.name} #{node.id} · 页面 {previous.top_page or previous.mode}"
            f" · 已选 #{previous.selected} · 详情 {int(previous.detail)} · 传送按钮 {previous.button or '未显示'}"
        )

    def transfer_from_map(self, s, first, recorded):
        f = self.open_map()
        self.pause(0.15 if self.scanning_map else 0.95)
        f = self.settled(f, s, recorded)
        n = candidates(f, s, recorded)
        log(
            f"{'指定节点' if recorded else '最近节点'}  {n.name}  #{n.id}  ·  距目标 {s.dist(n):.1f} m"
        )
        if f.detail and (f.selected != n.id or not f.button):
            log("关闭其他节点详情")
            self.key(wc.VK_ESCAPE)
            self.pause(0.75)
            f = self.open_map()
            if f.detail:
                raise RuntimeError("请先收起右侧详情")
        stalled = 0
        zooms = 0
        previous = None
        for step in range(24):
            current = candidates(f, s, recorded)
            if current.id != n.id:
                raise RuntimeError("最近传送点已变化")
            if f.selected == n.id and f.button:
                break
            plan = drag_plan(current, f.width, f.height)
            if not plan and not current.screen:
                if zooms >= 9:
                    raise RuntimeError("已移至目标区域，但图标未显示，请检查地图筛选")
                log("节点在视野内但图标尚未显示，调整缩放")
                self.zoom(f, 1)
                zooms += 1
                f = self.wait(after=f.seq)
                continue
            if not plan:
                if not self.scanning_map:
                    self.pause(0.25)
                g = self.wait(after=f.seq)
                node = candidates(g, s, recorded)
                if node.id != n.id or not node.screen or math.dist(current.screen, node.screen) > 6:
                    f = g
                    continue
                f = self.select_map_icon(g, node)
                break
            before = current.screen or current.projected
            if (
                stalled >= 2
                and current.screen
                and 0.06 * f.width < before[0] < 0.91 * f.width
                and 0.09 * f.height < before[1] < 0.88 * f.height
            ):
                # At a hard map edge, a real icon can still be reachable.
                f = self.select_map_icon(f, current)
                break
            if stalled >= 2:
                if zooms >= 3:
                    raise RuntimeError("地图连续无进展，已停止")
                self.zoom(f, -1)
                zooms += 1
                stalled = 0
                f = self.wait(after=f.seq)
                continue
            log(
                f"拖动地图 {step + 1}  ·  {'图标' if current.screen else '投影'} {before}  位移 {plan}"
            )
            if stalled:
                log("地图未移动，换空白位置慢速重试")
                previous = self.drag(f, *plan, previous=previous)
            else:
                previous = self.drag(f, *plan)
            f = self.settled(f, s, recorded)
            if f.detail and f.selected != n.id:
                self.key(wc.VK_ESCAPE)
                f = self.wait(lambda r: r.mode == "map" and not r.detail, after=f.seq)
                f = self.settled(f, s, recorded)
            nxt = candidates(f, s, recorded)
            after = nxt.screen or nxt.projected
            delta = math.dist(before, after)
            log(f"地图稳定  ·  实际位移 {delta:.0f} px")
            stalled = stalled + 1 if delta < 6 else 0
        else:
            raise RuntimeError("地图定位超时，未点击传送")
        # The panel slides in from the right. Only compare samples after settling.
        self.pause(0.1 if self.scanning_map else 0.25)
        stable = 0
        for _ in range(12):
            g = self.wait(after=f.seq)
            if candidates(g, s, recorded).id != n.id or g.selected != n.id or not g.detail:
                raise RuntimeError("选中的传送点已改变")
            if (
                g.button
                and f.button
                and math.dist(f.button, g.button) <= 3
                and 0.55 * g.width < g.button[0] < 0.96 * g.width
                and 0.48 * g.height < g.button[1] < g.height
            ):
                stable += 1
                if stable >= 2:
                    break
            else:
                stable = 0
            f = g
        else:
            raise RuntimeError("传送详情未稳定，取消点击")
        log(f"核实节点 #{n.id}  ·  点击「传送」{g.button}")
        self.click(g, g.button)
        return self.wait_for_arrival(s, first, n, g.seq, panel=g)

    def wait_for_arrival(self, s, first, n, seq, *, panel=None):
        # Boss markers identify the encounter, not the player's landing pad.
        boss = n.id in BOSSES
        radius = BOSS_ARRIVAL_RADIUS if boss else 25
        log(f"已发送传送点击，等待确认 · {n.name} · 水平范围 {radius} m")
        last_distance = None
        end = time.monotonic() + 45
        streak = 0
        last_hero = None
        controls = first.mount_controls is not None
        saw_loading = False
        if self.scanning_map:
            self.scan_after = seq
        started = end - 45
        clicked_at = started
        attempts = 1
        unchanged = 0
        last_page = "无新数据"
        first_ready = None
        while time.monotonic() < end:
            self.guard(False)
            time.sleep(0.035 if self.scanning_map else 0.045 if boss else 0.09)
            try:
                r = read()
            except (OSError, ValueError):
                streak = 0
                continue
            if r.seq == seq:
                continue
            if r.top_page == "pageMainMenu" and self.auto_resume:
                panel = None
                r = self.resume_menu(r, focus=True)
            seq = r.seq
            last_page = r.top_page or r.mode
            # Leaving this panel disarms retries for the entire transfer. A
            # loading transition or a different selection must never be clicked.
            if panel is not None:
                if not same_transfer_panel(panel, r):
                    panel = None
                else:
                    unchanged += 1
                    if unchanged >= 3 and time.monotonic() - clicked_at >= 2:
                        if attempts == 2:
                            raise RuntimeError(f"已点击传送两次，仍停在 {n.name} 的传送详情，已停止")
                        if self.click(r, r.button, verify=lambda current: same_transfer_panel(r, current)):
                            log(f"传送详情持续未关闭，已复核并补点「传送」 · {n.name} #{n.id} {r.button}")
                            attempts += 1
                            clicked_at = time.monotonic()
                            unchanged = 0
                        else:
                            log("补点前界面变化或数据不可用，取消补点")
                            panel = None
            if r.mode == "busy":
                saw_loading = True
            if self.scanning_map and (r.mode != "play" or r.world != s.world):
                self.scan_after = seq
            px, _, pz = NODE_LANDINGS.get(n.id) or BOSS_LANDINGS.get(n.id, (n.x, n.y, n.z))
            distance = math.hypot(r.x - px, r.z - pz)
            if (
                r.world != s.world
                or r.mode != "play"
                or (
                    first.world != s.world
                    and (r.mount < 0 or not r.groups_ready or not r.groups or not r.team)
                )
            ):
                streak = 0
                continue
            last_distance = distance
            marker_distance = math.hypot(r.x - n.x, r.z - n.z)
            in_range = distance <= radius if boss else distance < radius
            if not in_range:
                if self.scanning_map:
                    self.scan_after = seq
                streak = 0
                continue
            moved = math.hypot(r.x - first.x, r.z - first.z)
            # A repeat teleport can return to exactly the previous landing pad.
            now = time.monotonic()
            repeat = (boss or distance < 18) and (
                now > end - 41 or (saw_loading and r.mount_controls is True)
            )
            # Coordinates can be published during the fade, before input is enabled.
            controls = controls or r.mount_controls is not None
            if controls:
                if (
                    r.top_page != "pageMainCity"
                    or not r.current
                    or not r.forward
                    or r.mount < 0
                    or r.mount_controls is None
                    or (
                        not r.mounted
                        and not r.in_battle
                        and (not r.mount_controls or r.grounded is not True)
                    )
                ):
                    streak = 0
                    continue
                if last_hero != r.current:
                    streak = 0
                last_hero = r.current
            streak = streak + 1 if moved > 3 or repeat else 0
            if streak == 1:
                first_ready = now - started
            # New readers expose a live motion clock and input state. Three
            # distinct ready snapshots suffice after the loading transition.
            required = 3 if boss or not controls or r.motion_ms is not None else 6
            if self.scanning_map and controls:
                required = 1
            if streak >= required:
                log(
                    f"到达 {n.name}  ·  X {r.x:.2f}  Z {r.z:.2f}  ·  距节点 {distance:.1f} m，距区域代表点 {s.dist(r):.1f} m"
                    f" · 等待就绪 {first_ready:.2f} 秒 · 复核 {now - started - first_ready:.2f} 秒"
                )
                # Jump input is ignored briefly after the server enables
                # movement. Only the next on-foot launch needs this guard.
                delay = vars(self).get("transfer_mount_delay", TRANSFER_MOUNT_DELAY)
                self.mount_ready_at = 0 if r.mounted else now + delay
                return r
        if last_distance is not None:
            marker = f" · 距地图图标 {marker_distance:.1f} m" if abs(last_distance - marker_distance) > 0.1 else ""
            raise RuntimeError(
                f"未确认到达 {n.name} · 距实际落点 {last_distance:.1f} m{marker} · 判定范围 {radius} m · 点击 {attempts} 次"
            )
        raise RuntimeError(f"传送点击 {attempts} 次，未收到有效落地数据 · 最后界面 {last_page}")


def special_stations(world, routes, catalog, frame, visited, hints=None):
    """Bind saved route indices to this roll, combining families at one spawn."""
    if hints is None:
        hints = special_hints({}, frame)
    active = {}
    for area in catalog.values():
        if area.world != world or not area.object_id or area.object_id in visited:
            continue
        row = frame.groups.get(area.object_id)
        if row:
            if row[0] != area.group_id or not row[1].strip("0"):
                continue
        elif area.object_id not in hints or area.conditional or area.roaming:
            continue
        area = located(area, frame)
        if area.y is None:
            continue
        active.setdefault(area.object_id, []).append(area)
    for plan in routes:
        policy = Policy(include=plan["include_boss"], avoid=plan["avoid_boss"])
        for index, line in enumerate(plan["sweep"]):
            if line in plan.get("ignored_stops", ()):
                continue
            goal = target(line, catalog)
            areas = active.get(goal.object_id)
            if not areas or goal.world != world:
                continue
            candidates = [s for s in areas if not policy.blocked(s, goal.pet)]
            form = None if plan["family"] else plan["pet"]
            detail = hints.get(goal.object_id)
            marked = goal.object_id in hints and any(
                s.group_id == goal.group_id and s.chain[-1] == goal.chain[-1]
                and (detail is None or (detail[0] == s.group_id and any(
                    p.slot == detail[1] for p in s.sites
                ))) for s in candidates
            )
            if not marked and not any(
                s.chain[-1] == goal.chain[-1]
                and rarity_text(s, frame, form) in catch_rules.RARITIES[1:]
                for s in candidates
            ):
                continue
            members = tuple(p for s in candidates for p in s.sites)
            yield plan, index, replace(located(goal, frame), members=members)
            del active[goal.object_id]


def capture_station(driver, station, options, completed, *, avoid_boss=False):
    driver.spot = station
    mover = Travel(driver, log, transit=True)
    frame = driver.wait(lambda f: f.mode == "play" and f.scanned and f.mount >= 0, timeout=12)
    if frame.mounted:
        frame = mover.dismount(capture=True)
        if frame.motion_ms is not None:
            frame = wait_landing(driver, frame)
    if not boss_site(station):
        frame = check_station_landing(mover, station, frame, avoid_boss)
        if frame.mount != 0:
            raise RetrySegment("特殊捕捉前未确认下坐骑")
    # Catcher drains all throws and closes G. No combat plan is supplied.
    with Catcher(driver, options, log, completed=completed) as catcher:
        catcher.run(None)


def scan_order(nodes):
    """Sweep three horizontal bands from the southwest to the northeast."""
    points = list(nodes)
    if len(points) < 2:
        return points
    bottom = min(n.z for n in points)
    height = max(n.z for n in points) - bottom

    def position(n):
        # Chart north is +Z. Alternate direction to avoid full-width pans.
        band = min(2, int(3 * (n.z - bottom) / height)) if height else 0
        return band, -n.x if band == 1 else n.x, n.z

    return sorted(points, key=position)


def scan_nodes():
    return {(w, node.id) for w in WORLDS for node in transfer_nodes(w).values()}


def scanned_nodes(path, day):
    if not path.is_file():
        return set()
    data = json.loads(path.read_text("utf8"))
    if data["day"] != day:
        return set()
    # Older releases recorded a task name only after completing every pad.
    if data.get("tasks"):
        return scan_nodes()
    return {(world, node) for world, node in data["nodes"]}


class MixedSweep:
    """One worker's optional stops. The original queue remains the fallback."""

    enabled = True

    def __init__(self, config, resources):
        self.config = config
        self.catalog = spawn_groups()
        self.attempted = set()
        self.completed = set()
        self.landing = None
        self.scan_file = DATA / "mixed-scan.json"
        self.scanned = set()
        if self.scan_file.exists():
            saved = json.loads(self.scan_file.read_text("utf8"))
            if saved["round"] == config["round"]:
                self.scanned.update(map(tuple, saved["nodes"]))
        self.nodes = {}
        if "scan" in config:
            daily = config["scan"] == "daily"
            done = scanned_nodes(DATA / "map-scan-daily.json", datetime.now().date().isoformat())
            for world in WORLDS:
                self.nodes[world] = [n for n in transfer_nodes(world).values()
                                     if not daily or (world, n.id) not in done]
        self.regular = list(resolve_stops(config["stops"], self.catalog))
        self.by_line = {area.line: (area, form, groups) for area, form, groups in self.regular}
        self.targets = SweepTargets(self.regular)
        special = config.get("special")
        self.cards = catch_rules.StationRules(special["cards"]) if special else None
        self.collector = None
        if config.get("chests"):
            import chests

            feed = resources.enter_context(chests.ChestFeed())
            self.collector = chests.Collector(feed, config["avoid"], log, plan=rotation.load())
            self.collector.strict = config.get("precision", {}).get("野生宝箱", self.collector.strict)
        self.last_refresh = None
        self.candidates = []
        self.paths = {}
        self.assignments = {}
        self.signature = None
        log(f"混合扫荡 · 途经距离 {config['radius']} 米")

    def bind(self, world, paths, bases=None):
        self.paths = paths
        self.chains = {int(k): value for k, value in self.config.get("chains", {}).items()
                       if int(k) in paths and bases is None}
        self.reserved = {ident for spec in self.chains.values()
                         for ident, _ in spec["before"] + spec["after"]}
        for spec in self.chains.values():
            for _, steps in spec["departures"]:
                self.reserved.update(ident for ident, _ in steps)
        self.bases = bases or {line: f"{world}:k{line}" for line in paths}
        self.path_world = world
        self.signature = self.last_refresh = None
        self.assignments = {}

    def plan(self, f):
        now = time.monotonic()
        if self.last_refresh and self.last_refresh[0] == f.world and now - self.last_refresh[1] <= 0.6:
            return
        self.candidates = list(self.available(f))
        self.last_refresh = f.world, now
        signature = tuple((s.key, s.point.x, s.point.y, s.point.z) for s in self.candidates)
        if self.paths and signature != self.signature:
            self.signature = signature
            paths = {key: path for key, path in self.paths.items() if key not in self.chains}
            candidates = [s for s in self.candidates if s.kind != "奇波扫荡" or s.ident not in self.reserved]
            self.assignments = task_paths.assign(paths, candidates, self.config["radius"],
                                                 self.bases, self.config.get("pins"))

    def order(self, spots, transfers, nodes):
        """Follow manual predecessor chains within this worker's ordinary sweep."""
        roots = dict(zip([s.line for s in spots], transfers))
        previous = {s.line: spots[i-1].line for i, s in enumerate(spots) if not transfers[i]}
        for line, spec in self.chains.items():
            roots[line] = spec["node"]
            if spec["previous"] is None:
                previous.pop(line, None)
            else:
                previous[line] = spec["previous"]
        for key, (pad, _) in self.config.get("approaches", {}).items():
            if ":p" not in key:
                continue
            base = task_paths.base_key(key)
            line = next((i for i, name in self.bases.items() if name == base), None)
            if line is None or line in self.chains:
                continue
            src = task_paths.source_of(self.config["edits"][key])
            parent = next((i for i, name in self.bases.items()
                           if isinstance(src, str) and name == task_paths.base_key(src)), None)
            if parent is not None and parent != line:
                previous[line] = parent
                roots[line] = None
            elif pad in nodes:
                previous.pop(line, None)
                roots[line] = pad
        rank = {line: i for i, line in enumerate(self.config.get("visit_order", self.chains))}
        pending = sorted(spots, key=lambda s: rank.get(s.line, len(rank)))
        ordered = []
        while pending:
            last = ordered[-1].line if ordered else None
            next_spot = next((s for s in pending if last is not None and previous.get(s.line) == last), None)
            if next_spot is None:
                next_spot = next((s for s in pending if roots[s.line]), None)
            if next_spot is None:
                return spots, transfers
            ordered.append(next_spot)
            pending.remove(next_spot)
        return ordered, [roots[s.line] for s in ordered]

    def regular_stop(self, row, frame):
        area, form, groups = row
        if area.world != frame.world:
            return None
        station = groups.at(located(area, frame), form, frame)
        if groups.policy.blocked(station):
            return None
        # Keep the planned line even when the live group's composition changes.
        return Stop("奇波扫荡", station, area.line, form, groups.policy.avoid)

    def chain_links(self, steps, f, primary=None):
        self.last_refresh = None
        self.plan(f)
        available = {s.ident: s for s in self.candidates if s.kind == "奇波扫荡"}
        protected = {s.point.object_id for s in self.candidates if s.kind == "特殊奇波捕捉"}
        if primary:
            available[primary.ident] = primary
        start = XYZ(f.x, f.y, f.z)
        skipped = []
        edits = self.config.get("edits", {})
        generated = True
        for ident, key in steps:
            generated = generated and key not in edits
            stop = available.get(ident)
            if stop is None and (row := self.by_line.get(ident)) and row[0].object_id not in protected:
                # A whole chain may have been planned hundreds of metres
                # away. A missing/cached mask there cannot cancel its stops.
                candidate = self.regular_stop(row, f)
                if candidate:
                    point = candidate.point
                    if not (local_station(point, f) and site_count(point, f) == 0
                            and f.scanned and not any(slot_of(p) in f.foes.values() for p in point.sites)):
                        stop = candidate
                        log(f"混合扫荡 · #{point.object_id} 出发时未确认清空，保留到站复核")
            path = task_paths.read_edge(key, edits[key]).points if key in edits else None
            if path is None and (planned := self.config.get("planned_paths", {}).get(key)):
                path = [XYZ(*p) for p in planned]
            if not stop or (stop is not primary and stop.key in self.attempted):
                skipped.append(path)
                continue
            if skipped and path:
                path = task_paths.bypass_finished(
                    [*skipped, path], keep_through=True, cruise=generated
                ) or path
            yield task_paths.Link(key, stop, path or [start, stop.point], None, True, True)
            skipped.clear()
            generated = True
            start = stop.point

    def finish_chain(self, driver, goal, avoid):
        spec = self.chains.get(goal.line)
        if not spec or not (spec["after"] or spec["departures"]):
            return
        f = driver.wait(lambda v: v.mode == "play" and v.mount >= 0 and v.groups_ready)
        if f.in_battle is not False and not driver.departing:
            return
        mover = Travel(driver, log, transit=True)
        mover.sweep_leg = True
        if avoid:
            mover.zones = zones_for(f.world)
        f, _ = self.fly_links(mover, f, self.chain_links(spec["after"], f), None, avoid)
        for pad, steps in spec["departures"]:
            links = list(self.chain_links(steps, f))
            if not links or (f.in_battle is not False and not driver.departing):
                continue
            f = driver.transfer(links[0].stop.point, f, pad)
            mover.departure = True
            f, _ = self.fly_links(mover, f, links, None, avoid)

    def prepare_leg(self, mover, f, line, primary):
        """Fly saved curves to their own endpoints, then return the final approach to its owner."""
        if line not in self.paths or f.world != self.path_world:
            return f, None
        if line in self.chains:
            links = self.chain_links(self.chains[line]["before"], f, primary)
            return self.fly_links(mover, f, links, primary, primary.avoid)
        self.plan(f)
        batches = self.assignments.get(line, ())
        edits = self.config.get("edits", {})
        links = list(task_paths.split_links(primary, self.paths[line], batches))
        if not links or not (batches or any(link.key in edits for link in links)):
            return f, None
        log(f"混合扫荡 · 沿规划路径执行 · {primary.point.title}")
        return self.fly_links(mover, f, task_paths.ordered_links(links, edits), primary, primary.avoid)

    def fly_links(self, mover, f, links, primary, avoid):
        edits = self.config.get("edits", {})
        mover.capture_check = getattr(mover.capture_check, "original", None)
        mover.rejoin_route = False
        for link in links:
            edited = edits.get(link.key)
            points = task_paths.read_edge(link.key, edited).points if edited and not link.planned else link.points
            prefix = []
            approach = None if link.planned else self.config.get("approaches", {}).get(link.key)
            if approach and mover.departure and points[0].distance(f) > 18:
                pad, via = approach
                node = transfer_nodes(f.world).get(pad)
                if node and XYZ(node.x, node.y, node.z).distance(f) > 18:
                    f = mover.d.transfer(link.stop.point, f, pad)
                    mover.departure = True
                prefix = [XYZ(*xyz) for xyz in via]
            # A continuous leg must keep its real origin for nearest-line projection.
            joining = not mover.departure and not prefix
            start = points[0] if joining else f
            samples = [XYZ(start.x, start.y, start.z), *prefix, *(XYZ(p.x, p.y, p.z) for p in points[1:])]
            if len(samples) < 2:
                return f, None
            zones = mover.zones
            if link.stop.kind == "野生宝箱":
                import chests
                zones = chests.approach_zones(link.stop.point) if avoid or link.stop.avoid else ()
            if zones:
                samples = safe_route.guide(samples, f.world, zones=zones)
            flight = safe_route.Flight(samples, mover.departure, edited=bool(edited))
            automatic = (not edited and not prefix
                         and (mover.auto_terrain or link.key in self.config.get("planned_paths", {})))
            drawing = None
            if (edited and not prefix
                    and (guide := terrain_routes.drawing(f.world, points))):
                drawing = points, guide
            if link.stop is primary:
                mover.rejoin_route = joining
                mover.zones = zones
                mover.auto_terrain = automatic
                mover.drawing = drawing
                return f, flight
            if link.stop.key in self.attempted:
                continue
            approach = Travel(mover.d, log, transit=True)
            approach.sweep_leg = mover.sweep_leg
            stop = link.stop
            if stop.kind in ("奇波扫荡", "特殊奇波捕捉"):
                stop = replace(stop, point=at_landing(stop.point, samples[-1]))
            approach.spot = stop.point
            combat_stop = stop.kind == "奇波扫荡" and not boss_site(stop.point)
            if combat_stop:
                # Mixed stops use the same handoff as the main sweep. The
                # rider cannot descend all the way to a ground spawn pin.
                approach.combat_radius = OPENING_RANGE
                if not spread_out(stop.point):
                    approach.scan_station = StationScan(stop.point, local_only=link.planned)
                    approach.next_station = primary.point if primary is not None else None
            approach.drawing = drawing
            approach.auto_terrain = automatic
            approach.rejoin_route = joining
            # An inserted stop can have different capture rules from its parent task.
            approach.keep_for_capture = link.stop.kind in ("奇波扫荡", "特殊奇波捕捉")
            settings = self.config.get("precision", {})
            approach.strict = settings.get(task_paths.tag(link.stop), settings.get(link.stop.kind, mover.strict))
            approach.strict_height = mover.strict_height
            approach.departure, approach.zones = mover.departure, zones
            approach.battle_check = mover.battle_check
            approach.run(flight)
            mover.departure = False
            f = mover.d.wait(lambda v: v.mode == "play" and v.mount >= 0
                             and (not combat_stop or v.in_battle is not None))
            self.attempted.add(link.stop.key)
            if approach.flown_past is True:
                continue
            if (f.in_battle is False or (combat_stop and f.in_battle is True)) and not (
                link.stop.kind == "奇波扫荡" and getattr(mover.d, "capture_only", False)
                and station_rare(link.stop.point, f)
            ):
                mover.d.departing = False
                f = self.insert(mover.d, f, stop, avoid or stop.avoid)
        return f, None

    def mark_scan(self, world, node):
        self.scanned.add((world, node))
        sharing.write_json(self.scan_file, {"round": self.config["round"], "nodes": sorted(self.scanned)})

    def available(self, f):
        if self.collector:
            sample = self.collector.feed.sample(f)
            if sample:
                history = self.collector.daily.read()
                for box in sample.active.values():
                    if (box.world, box.id) not in history:
                        yield Stop("野生宝箱", box.point, box.id, box, self.collector.avoid)
        if not f.groups_ready:
            return
        rare_objects = set()
        if self.cards:
            routes = self.config["special"]["routes"][str(f.world)]
            for plan, _, station in special_stations(f.world, routes, self.catalog, f, set()):
                if station_rare(station, f):
                    rare_objects.add(station.object_id)
                    yield Stop("特殊奇波捕捉", station, station.object_id, None, plan["avoid_boss"])
        for row in self.regular:
            if row[0].object_id in rare_objects:
                continue
            stop = self.regular_stop(row, f)
            if stop and site_count(stop.point, f):
                yield stop
        for node in self.nodes.get(f.world, ()):
            if (f.world, node.id) not in self.scanned:
                point = Spot(f.world, 0, node.name, "扫图", 0, node.x, node.y, node.z)
                yield Stop("一键扫图", point, node.id, None, False)

    def monitor(self, original, avoid, line=None):
        passage = Passage(self.config["radius"])

        def check(mover, f):
            if original:
                result = original(mover, f)
                if result is not None:
                    passage.reset()
                    return result
            if (f.mode != "play" or f.scene not in (0, f.world) or f.top_page not in (None, "", "pageMainCity")
                    or f.in_battle is not False or f.mount < 0 or f.capture_active):
                passage.reset()
                return None
            self.plan(f)
            planned = line is not None and self.paths and f.world == self.path_world
            if planned:
                pending = []
                for i, batch in self.assignments.get(line, ()):
                    a, b = self.paths[line][i:i + 2]
                    gap, _ = distance_to_leg(f, a, b)
                    if gap <= 6:
                        pending = [s for s in batch if s.key not in self.attempted]
                        if pending:
                            break
            else:
                stop = passage.nearest(f, self.candidates, self.attempted)
                pending = [stop] if stop else []
            result = None
            for stop in pending:
                if f.in_battle is not False or f.world != stop.point.world:
                    break
                self.attempted.add(stop.key)
                if stop.kind == "奇波扫荡" and (
                    not site_count(stop.point, f)
                    or (getattr(mover.d, "capture_only", False) and station_rare(stop.point, f))
                ):
                    continue
                passage.reset()
                mover.keys()
                result = self.insert(mover.d, f, stop, avoid or stop.avoid)
                mover.resume_nearest = True
                f = result
                self.last_refresh = None
            return result

        check.original = original
        return check

    def at_node(self, driver, f):
        # A scan consists of independent landings. Never connect two teleports.
        mover = Travel(driver, log, transit=True)
        line = self.scan_node
        check = self.monitor(None, self.config["avoid"], line)
        mover.capture_check = check
        primary = Stop("一键扫图", driver.spot, line, None, self.config["avoid"])
        f, replacement = self.prepare_leg(mover, f, line, primary)
        if replacement:
            mover.run(replacement)
            return driver.wait(lambda v: v.mode == "play" and v.mount >= 0)
        while (updated := check(mover, f)) is not None:
            f = updated
        return f

    def insert(self, driver, f, stop, avoid):
        started = time.monotonic()
        saved = {k: getattr(driver, k, None) for k in (
            "spot", "pet", "capture_only", "mount_mode", "deadline", "finish_summary",
        )}
        point = stop.point
        driver.spot = point
        driver.pet = stop.data if stop.kind == "奇波扫荡" else None
        driver.capture_only = stop.kind == "特殊奇波捕捉"
        driver.deadline = started + 180
        travel = RouteCapture(Policy(avoid=avoid), self.completed)
        settings = self.config.get("precision", {})
        travel.precise = settings.get(task_paths.tag(stop), settings.get(stop.kind))
        log(f"混合扫荡 · 插入{stop.kind} · {point.title} · 距离 {point.dist(f):.1f} 米")
        try:
            try:
                if stop.kind == "一键扫图":
                    scan_maps(driver, daily=self.config["scan"] == "daily", only=(f.world, stop.ident))
                elif stop.kind == "野生宝箱":
                    self.pickup(driver, f, stop.data, avoid)
                else:
                    self.encounter(driver, f, stop, travel, avoid)
            except (CaptureTimeout, MissingCaptureSample, RetrySegment, MountUnavailable, SiteUnknown) as exc:
                log(f"混合扫荡 · {exc}，保留原任务复核")
            driver.spot = saved["spot"]
            driver.pet = saved["pet"]
            driver.capture_only = saved["capture_only"]
            current = driver.wait(lambda v: v.mode == "play" and v.mount >= 0)
            if stop.kind != "一键扫图" and current.in_battle is False:
                current = home_idle.checkpoint(driver, f"混合扫荡 · {stop.kind}结束") or current
            log("混合扫荡 · 继续原路线")
            return current
        finally:
            for key, value in saved.items():
                setattr(driver, key, value)
            driver.deadline += time.monotonic() - started

    def pickup(self, driver, f, box, avoid):
        import chests

        collector = self.collector
        driver.mount_mode = collector.plan.mount_mode
        mover = collector.mover(driver)
        zones = chests.approach_zones(box.point) if avoid else ()
        try:
            f, sample = collector.snapshot(driver)
            if sample.active.get(box.id) != box or (box.world, box.id) in collector.daily.read():
                return
            if not chests.in_key_range(box, f):
                mover.pickup = chests.PickupInput(box, collector.daily.numbers(box.world).get(box.id, box.id))
                mover.pickup_feed = collector.feed
                f = mover.fly(f, box.point, zones)
            if collector.collect(mover, f, box, zones, mover.pickup):
                collector.daily.mark(box)
                collector.after_pickup(mover)
        finally:
            mover.keys()

    def verify_stop(self, driver, stop, frame):
        """Rebind after flight and let the actor and group scans catch up to each other."""
        row = self.by_line.get(stop.ident)
        station = stop.point
        scans = set()

        def ready(f):
            nonlocal station
            if f.mode != "play" or f.mount < 0 or not f.groups_ready or not f.scanned:
                return False
            if row:
                current = self.regular_stop(row, f)
                if current is None:
                    station = None
                    return True
                station = at_landing(current.point, stop.point)
            count = site_count(station, f)
            if live_member(station, f):
                return bool(count)
            if count == 0 and local_station(station, f):
                return True
            scans.add(f.seq)
            return count == 0 and len(scans) >= 3 and f.refreshed_after(frame.seq)

        if not ready(frame):
            try:
                frame = driver.wait(ready, after=frame.seq, timeout=2.4, timeout_error=SiteUnknown)
            except SiteUnknown:
                log(f"混合扫荡 · #{stop.point.object_id} 现场未确认目标，保留未清理状态")
                return None
        if station is None or not site_count(station, frame) or not live_member(station, frame):
            log(f"混合扫荡 · #{stop.point.object_id} 到站复核未见可扫荡成员")
            return None
        if station.group_id != stop.point.group_id:
            log(f"混合扫荡 · #{station.object_id} 按现场分组 #{station.group_id} 接敌")
        return station, frame

    def encounter(self, driver, f, stop, travel, avoid):
        station = stop.point
        plan = rotation.load()
        driver.mount_mode = plan.mount_mode
        options = catch_rules.active(catch_rules.load())
        battle = partial(finish_combat, driver, plan, options, self.completed)
        if not driver.capture_only and rotation.blocker(f, plan):
            return
        if driver.capture_only:
            options = self.cards
        handler = Catcher(driver, options, log, completed=self.completed, monitor=True) if options else None
        combat_station = not (
            driver.capture_only or boss_site(station) or (handler and f.mounted and handler.needs_feed(f))
        )
        needs_move = (station.dist(f) > OPENING_RANGE if combat_station
                      else station.dist(f) > 4 or abs(station.y - f.y) > 5)
        if needs_move:
            travel.move(driver, f, station, battle_check=None if driver.capture_only else battle,
                        keep_for_capture=driver.capture_only or bool(options),
                        combat_radius=OPENING_RANGE if combat_station else 0)
        f = driver.wait(lambda v: v.mode == "play" and v.groups_ready and v.scanned and v.mount >= 0)
        if driver.capture_only:
            if not site_count(station, f) or not station_rare(station, f):
                return
        else:
            verified = self.verify_stop(driver, stop, f)
            if not verified:
                return
            station, f = verified
            if station != driver.spot:
                driver.spot = station
                if options:
                    handler = Catcher(driver, options, log, completed=self.completed, monitor=True)
        mover = Travel(driver, log, transit=True)
        try:
            with (handler or nullcontext()) as catcher:
                if f.mounted and not boss_site(station):
                    f, _, captured_mounted = prepare_station_capture(
                        mover, f, station, catcher, None if driver.capture_only else plan, boss=False
                    )
                    if captured_mounted:
                        return
                if not driver.capture_only:
                    if f.mounted:
                        f = mover.dismount(capture=True)
                        if f.motion_ms is not None:
                            f = wait_landing(driver, f)
                    if not combat_station:
                        f = check_station_landing(mover, station, f, avoid)
                    if f.mount != 0 or not site_count(station, f):
                        return
                    eligible(f, station)
                    progress = RotationProgress()
                    departure = DepartureBattle(driver, battle, progress)
                    departure.observe(f)
                    cleared = fight_site(driver, plan, catcher, progress=progress)
            if driver.capture_only:
                capture_station(driver, station, self.cards, self.completed, avoid_boss=avoid)
                return
            f = driver.wait(lambda v: v.mode == "play" and v.mount >= 0)
            if cleared and (not boss_site(station) or departure.needs_check(f)):
                leave_cleared_station(driver, f, departure)
            elif f.in_battle and not f.mounted:
                battle(f)
        finally:
            mover.keys()


def scan_maps(driver, *, daily=False, progress=DATA / "map-scan-daily.json", only=None):
    frame = driver.wait(lambda f: f.mode == "play" and f.world in WORLDS, any_world=True)
    worlds = [frame.world, *(w for w in WORLDS if w != frame.world)]
    # Includes boss landing pads, excludes the two world-border icons.
    day = datetime.now().date().isoformat()
    done = scanned_nodes(progress, day)
    mixed = getattr(driver, "mixed", None)
    mixed = mixed if isinstance(mixed, MixedSweep) else None
    stops = [(w, n) for w in worlds for n in scan_order(transfer_nodes(w).values())
             if (only is None or only == (w, n.id))
             and (not daily or (w, n.id) not in done)
             and (not mixed or (w, n.id) not in mixed.scanned)]
    if not stops:
        log("一键扫图 · 今日全部传送点已刷新")
        return EMPTY_SWEEP
    reported = set()
    fixed = {}
    for area in spawn_groups().values():
        if area.object_id and not area.conditional and not area.roaming and not boss_site(area):
            fixed.setdefault((area.world, area.object_id), []).append(area)
    for index, (world, node) in enumerate(stops, 1):
        driver.deadline = time.monotonic() + 150
        driver.spot = Spot(world, 0, node.name, "扫图", 0, node.x, node.y, node.z)
        log(f"一键扫图 {index}/{len(stops)} · {WORLDS[world]} · {node.name}")
        if (only and mixed and mixed.landing and mixed.landing[:2] == only
                and driver.spot.dist(frame) <= 8 and abs(frame.y - node.y) <= 8):
            driver.scan_after = mixed.landing[2]
            landed = frame
            mixed.landing = None
        else:
            driver.scan_after = frame.seq
            driver.scanning_map = True
            try:
                landed = driver.transfer(driver.spot, frame, node.id)
            finally:
                driver.scanning_map = False
        # Opening the map resets Lua's group scan. Reuse a completed landing
        # snapshot, never one from before the transfer.
        departure = driver.scan_after

        def ready(f):
            return (f.world == world and f.mode == "play" and f.scene in (0, world)
                    and f.groups_ready and bool(f.groups) and f.refreshed_after(departure))

        frame = landed if ready(landed) else driver.wait(
            ready, 12, f"{node.name} · 未收到落地后的完整图鉴数据",
        )
        inactive = inactive_sites(frame)
        newly_inactive = [obj for obj in sorted(inactive)
                          if (world, obj) in fixed and (world, obj) not in reported]
        if newly_inactive:
            route_book.ignore_invalid(a for obj in newly_inactive for a in fixed[world, obj])
            for obj in newly_inactive:
                reported.add((world, obj))
                log(f"无效点位 · {WORLDS[world]} {fixed[world, obj][0].title} #{obj} 未激活，"
                    "已按名称和种族暂时忽略，确认存活后恢复")
        today = datetime.now().date().isoformat()
        if today != day:
            day, done = today, scanned_nodes(progress, today)
        done.add((world, node.id))
        sharing.write_json(progress, {"day": day, "nodes": sorted(done)})
        if mixed:
            mixed.mark_scan(world, node.id)
            if only is None:
                if getattr(mixed, "path_world", None) != world:
                    paths = {n.id: [n, n] for w, n in stops if w == world}
                    mixed.bind(world, paths, {i: f"{world}:m{i}" for i in paths})
                mixed.scan_node = node.id
                frame = mixed.at_node(driver, frame)
        frame = home_idle.checkpoint(driver, f"扫图传送点 #{node.id} 结束") or frame
    driver.finish_summary = f"一键扫图完成 · 已刷新 {len(stops)} 个传送点"
    log(driver.finish_summary)


def run_special_task(driver, task):
    options = catch_rules.StationRules(task["cards"])
    catalog = spawn_groups()
    driver.capture_only = True
    driver.pet = None
    initial = driver.wait(lambda f: f.mode == "play" and f.world in WORLDS, any_world=True)
    visits = catches = 0
    for world in [initial.world, *(w for w in WORLDS if w != initial.world)]:
        driver.deadline = time.monotonic() + 180
        log(f"特殊奇波捕捉 · {WORLDS[world]}")
        hints = {int(k): v for k, v in task.get("markers", {}).get(str(world), {}).items()}
        count, caught = capture_world(driver, world, task["routes"][str(world)], catalog, options, hints=hints)
        visits += count
        catches += caught
        log(f"{WORLDS[world]} · 到访 {count} 处 · 确认捕获 {caught} 只")
    driver.finish_summary = f"全部地图特殊奇波捕捉结束 · 到访 {visits} 处 · 确认捕获 {catches} 只"
    log(driver.finish_summary)
    if not visits:
        return EMPTY_SWEEP


def station_rare(station, frame):
    """Only a matching living slot or its local actor can authorize capture."""
    row = frame.groups.get(station.object_id)
    if not row or row[0] != station.group_id:
        return False
    if rarity_text(station, frame, None) in catch_rules.RARITIES[1:]:
        return True
    slots = {(p.object_id, p.group_id, p.slot) for p in station.sites
             if p.slot < len(row[1]) and row[1][p.slot] == "1"}
    return any(frame.foes.get(entity) in slots and code in range(1, 6)
               for entity, code in frame.local_rarities.items())


def capture_leg(plan, index):
    transfers = plan["transfers"] or [plan["origin"]]
    start = max(i for i, node in enumerate(transfers[:index + 1]) if node)
    return start, transfers[start]


def capture_world(driver, world, routes, catalog, options, *, hints=None):
    # Map object IDs can repeat in another world. Reset both sets on entry.
    visited, completed = set(), set()
    landed = None

    def fresh(previous):
        return driver.wait(
            lambda f: f.world == world and f.mode == "play" and f.scene in (0, world)
            and f.groups_ready and bool(f.groups) and f.refreshed_after(previous.seq),
            timeout=20, msg="未收到目标地图的新一轮奇波数据", any_world=True,
        )

    frame = driver.wait(lambda f: f.mode == "play" and f.world in WORLDS, any_world=True)
    if frame.world != world:
        first, start, landed = routes[0], 0, routes[0]["origin"]
        if hints:
            # Pick the actual next leg before crossing worlds. Never use the
            # departing world's group masks to interpret destination markers.
            preview = replace(frame, world=world, groups={}, rarities={}, born={}, markers={})
            destination = next(special_stations(world, routes, catalog, preview, visited, hints), None)
            if destination:
                first, index, _ = destination
                start, landed = capture_leg(first, index)
        driver.spot = target(first["sweep"][start], catalog)
        frame = driver.transfer(driver.spot, frame, landed)
    frame = fresh(frame)
    previous_line = None
    while True:
        hints = special_hints(hints or {}, frame)
        choice = next(special_stations(world, routes, catalog, frame, visited, hints), None)
        if not choice:
            break
        plan, index, station = choice
        start, origin = capture_leg(plan, index)
        args = dict(plan)
        args.pop("ignored_stops", None)
        lines = args.pop("sweep")
        resume = next((i for i in range(start, index) if lines[i] == previous_line), None)
        first_stop = resume + 1 if resume is not None else start
        log(f"特殊奇波 · {station.title} · 原路径第 {first_stop + 1} 至 {index + 1} 站")
        arrival = driver.run_sweep(lines, **args, scheduled=True, capture_stop=index,
                                   capture_after=resume, landed_node=landed)
        landed = None
        previous_line = lines[index]
        driver.deadline = time.monotonic() + 180
        frame = fresh(driver.wait(any_world=True))
        # Recheck the actual group after travel. Never substitute a nearby spawn.
        for attempt in range(3):
            hints = special_hints(hints, frame)
            if station_rare(station, frame):
                try:
                    target_station = located(station, frame)
                    if isinstance(arrival, Spot):
                        target_station = at_landing(target_station, arrival)
                    capture_station(driver, target_station, options, completed,
                                    avoid_boss=args.get("avoid_boss", False))
                except CaptureTimeout as exc:
                    driver.release_inputs()
                    log(f"特殊奇波 · {exc}，跳过本站")
                except MissingCaptureSample as exc:
                    driver.release_inputs()
                    ignore_missing(exc, catalog)
                except RetrySegment as exc:
                    log(f"捕捉回位受阻 · {exc} · 回传至 #{origin}，继续下一站")
                    frame = driver.prepare_segment_retry()
                    driver.spot = target(lines[start], catalog)
                    driver.transfer(driver.spot, frame, origin)
                    previous_line, landed = None, origin
                break
            row = frame.groups.get(station.object_id)
            if station.object_id not in hints or (row and row[0] != station.group_id) or attempt == 2:
                log("到站复核 · 未确认特殊奇波，跳过投卡")
                break
            frame = fresh(frame)
        visited.add(station.object_id)
        frame = driver.wait(lambda f: f.mode == "play" and not f.capture_active, timeout=10)
        if home_idle.checkpoint(driver, f"特殊奇波 #{station.object_id} 结束"):
            frame = driver.wait(lambda f: f.mode == "play" and f.groups_ready, any_world=True)
        # The next destination owns the transfer. No return trip on completion.
        driver.deadline = time.monotonic() + 180
    return len(visited), len(completed)


def resume_interval(driver):
    """Leave a confirmed pause menu and wait for a fresh, uncached group scan."""
    with sweep_session(driver, scheduled=True):
        driver.wait(
            lambda f: (
                f.mode == "play" and f.top_page == "pageMainCity"
                and f.world in WORLDS and f.scene in (0, f.world)
                and f.seq % 12 == 1 and f.groups_ready and bool(f.groups)
            ),
            timeout=15,
            msg="结束暂停后未收到新的奇波刷新数据",
            any_world=True,
        )
        log("游戏已恢复，已重新读取奇波刷新数据")


if __name__ == "__main__":
    background.enabled = "--background" in sys.argv
    ctypes.windll.user32.SetProcessDpiAwarenessContext(-4)
    try:
        if "--tricks" in sys.argv:
            import trick_run

            trick_run.run(Driver(None), log)
        elif "--idle-pause" in sys.argv or "--idle-home" in sys.argv:
            from home_idle import run

            run(Driver(None), "--idle-home" in sys.argv, log)
        elif "--pause" in sys.argv:
            with sweep_session(Driver(None), pause_only=True, scheduled="--scheduled" in sys.argv):
                pass
        elif "--resume" in sys.argv:
            resume_interval(Driver(None))
        elif "--defense-test" in sys.argv:
            Driver(None).run_test(
                defense_only=True,
                counter_time=float(sys.argv[sys.argv.index("--counter-time") + 1])
                if "--counter-time" in sys.argv
                else rotation.DEFAULT.counter_time,
                auto_break="--no-auto-break" not in sys.argv,
                break_time=float(sys.argv[sys.argv.index("--break-time") + 1])
                if "--break-time" in sys.argv
                else rotation.DEFAULT.break_time,
            )
        elif "--test" in sys.argv:
            Driver(None).run_test()
        elif "--scan-maps" in sys.argv:
            driver = Driver(None)
            with sweep_session(driver, scheduled=True, home=True):
                result = scan_maps(driver, daily="--daily-scan" in sys.argv)
            if result == EMPTY_SWEEP:
                sys.exit(result)
        elif "--special-task" in sys.argv:
            token = sys.argv[sys.argv.index("--special-task") + 1]
            if len(token) != 32 or any(c not in "0123456789abcdef" for c in token):
                raise ValueError("特殊奇波任务参数无效")
            payload = DATA / f"capture-{token}.json"
            try:
                task = json.loads(payload.read_text("utf8"))
            finally:
                payload.unlink(missing_ok=True)
            driver = Driver(None)
            with sweep_session(driver, scheduled=True, home=True):
                result = run_special_task(driver, task)
            if result == EMPTY_SWEEP:
                sys.exit(result)
        elif "--chests" in sys.argv:
            import chests

            driver = Driver(None)
            scheduled = "--scheduled" in sys.argv
            with sweep_session(driver, scheduled=scheduled, home=True):
                token = sys.argv[sys.argv.index("--chests") + 1]
                if scheduled and token == "scheduled":
                    with chests.ChestFeed() as feed:
                        chests.execute(driver, feed.file.stem, "--avoid-boss" in sys.argv, log)
                else:
                    driver.focus_game()
                    chests.execute(driver, token, "--avoid-boss" in sys.argv, log)
        elif "--sweep" in sys.argv:
            lines = [int(v) for v in sys.argv[sys.argv.index("--sweep") + 1].split(",")]
            driver = Driver(target(lines[0]))
            pet = int(sys.argv[sys.argv.index("--pet") + 1])
            with sweep_session(
                driver, from_menu="--from-menu" in sys.argv, scheduled="--scheduled" in sys.argv,
                home="--test-path" not in sys.argv,
            ):
                result = driver.run_sweep(
                    lines,
                    pet,
                    json.loads(sys.argv[sys.argv.index("--drawing") + 1]),
                    int(sys.argv[sys.argv.index("--origin") + 1]),
                    json.loads(sys.argv[sys.argv.index("--transfers") + 1])
                    if "--transfers" in sys.argv
                    else None,
                    family="--family" in sys.argv,
                    system="--system-path" in sys.argv,
                    scheduled="--scheduled" in sys.argv,
                    next_sweep="--next-sweep" in sys.argv,
                    test_path="--test-path" in sys.argv,
                    avoid_boss="--avoid-boss" in sys.argv,
                    include_boss="--exclude-boss" not in sys.argv,
                    shared=json.loads(sys.argv[sys.argv.index("--shared") + 1])
                    if "--shared" in sys.argv
                    else None,
                    recorded=sys.argv[sys.argv.index("--recorded-sweep") + 1]
                    if "--recorded-sweep" in sys.argv
                    else None,
                )
            if result == EMPTY_SWEEP and "--scheduled" in sys.argv:
                sys.exit(EMPTY_SWEEP)
        else:
            raise ValueError("请选择扫荡路径或测试战斗方案")
    except (OSError, ValueError, RuntimeError, LookupError, pywintypes.error) as exc:
        log(f"停止 · {exc}")
        sys.exit(1)
    except (ImportError, ArithmeticError, TypeError) as exc:
        log(f"停止 · {type(exc).__name__}  {exc}")
        sys.exit(1)
