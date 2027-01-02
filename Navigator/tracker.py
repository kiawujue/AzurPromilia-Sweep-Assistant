"""Route worker with foreground or session-scoped Lua input."""

import ctypes
import math
import os
import sys
import time as wall_time
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from statistics import median
from weakref import WeakSet, finalize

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

from recovery import (clock as time, DeferredStep, DEFERRED_SWEEP, MapPositionError,
                      wait_data, escape_page, describe, DataTimeout, stop_message,
                      ProgressWatch, NoProgress, NETWORK_LIMIT)
import background
import home_idle
import catch_rules
import path_cache
import rotation
import route_book
import route_preview
import sharing
import safe_route
import sweep
import task_paths
import terrain_routes
import water
from fixed_sweep import FixedTravel as Travel, ENGAGE_RADIUS, distance as sweep_distance, inside_kibo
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
from mixed_sweep import Passage, Stop, boss_pickups, connections, distance_to_leg, map_key, sections
from records import SpecialRoutes, special_hints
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
    outside_window,
    read,
    rarity_text,
    site_count,
    snapshot,
    spawn_groups,
    spawn_hint,
    spawn_window,
    target,
    transfer_nodes,
    waypoints,
)
from sweep_progress import SweepProgress, slot_of
from travel import (
    CombatStalled,
    DailyReplay,
    DepartureBlocked,
    MountUnavailable,
    RetrySegment,
    SectionBlocked,
    OpenerFailed,
    TRANSFER_MOUNT_DELAY,
    Travel as UtilityTravel,
    recovery_node,
)

from model import STATE
NETWORK_STATE = STATE.with_name("network.txt")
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
            else "BOSS 扫荡"
            if "--boss-sweep" in sys.argv
            else "奇波蛋扫荡"
            if "--eggs" in sys.argv
            else "宝箱扫荡"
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
            else "自动导航"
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
        raise MapPositionError("地图传送点不完整，请检查筛选和缩放")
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
            raise MapPositionError("无法定位隐藏节点，未点击")
        n = replace(n, projected=predicted)
    return n


def same_map_icon(page, frame, node):
    current = frame.nodes.get(node.id)
    return (
        frame.mode == "map" and frame.top_page == "pageBigMap"
        and not frame.network_tip and not page.network_tip
        and frame.scene == page.scene and frame.world == page.world
        and (frame.width, frame.height) == (page.width, page.height)
        and not frame.detail and not frame.selected and not frame.button
        and not frame.network_wait and not frame.capture_active
        and current is not None and current.screen is not None
        and math.dist(current.screen, node.screen) <= 3
    )


def same_transfer_panel(panel, frame):
    """Only repeat a click on the unchanged, visible transfer button."""
    return (
        frame.mode == "map" and frame.top_page == "pageBigMap"
        and not frame.network_tip and not panel.network_tip
        and frame.world == panel.world and frame.scene == panel.scene
        and frame.selected == panel.selected and frame.detail
        and (frame.width, frame.height) == (panel.width, panel.height)
        and frame.button is not None and math.dist(frame.button, panel.button) <= 3
    )


class TransferDisconnected(RuntimeError):
    """The game placed a connection dialog over a transfer in progress."""

    def __init__(self, frame):
        super().__init__("地图出现网络连接提示，已取消传送补点")
        self.frame = frame


class MapIconUnresponsive(DeferredStep):
    """The same visible icon ignored both clicks without opening any panel."""

    def __init__(self, message, page, node):
        super().__init__(message)
        self.page, self.node = page, node


class MapOpenTimeout(MapPositionError):
    """Map data may still arrive after the opening animation."""


class SiteUnknown(RuntimeError):
    pass


class PausedStep(RuntimeError):
    """Worker paused cleanly after a recoverable step failure."""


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
    for line, form, _legacy_avoid, include in rows:
        policy = Policy(include=include, avoid=True)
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
        return self.includes(frame, owner, mob.pet)

    def includes(self, frame, owner, pet):
        """The capture reader supplies its own synchronized spawn identity."""
        for area, form, groups, ignored in self.by_object.get((frame.world, owner[0]), ()):
            if area.line in ignored or (form is not None and form != pet):
                continue
            station = groups.active(area, form, frame)
            if groups.policy.blocked(station):
                continue
            for member in station.sites:
                if (slot_of(member) == owner and member.pet == pet
                        and alive(member, frame) != 0):
                    return True
        return False


def related_areas(site, catalog):
    return [a for a in catalog.values() if a.world == site.world and a.object_id == site.object_id
            and a.chain[-1] == site.chain[-1] and (a.group_id == site.group_id or a.conditional)
            and (not a.roaming or a.line == site.line)]


def ignore_missing(exc, catalog, frame=None):
    if spawn_window(exc.site, frame):
        log(f"{exc} · {spawn_hint(exc.site, frame)}，仅跳过本轮")
        return set()
    areas = related_areas(exc.site, catalog)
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


def station_status(spot, resolve=None, *, progress=None, local_only=False):
    """A positive game mask permits walking. Combat still needs a local confirmation."""
    def read(frame, *, for_walk=False):
        if frame.world != spot.world:
            return None
        site = resolve(frame) if resolve and frame.groups_ready else spot
        if site is None:
            return None
        if live_member(site, frame):
            return True
        if not frame.groups_ready:
            return None
        if progress and progress.cleared(site, frame):
            return False
        count = site_count(site, frame)
        if count is None:
            return None
        if not count and any(slot_of(p) in frame.foes.values() for p in site.sites):
            return None
        if (count and not for_walk and cached_station(site, frame)
                and not any(slot_of(p) in frame.foes.values() for p in site.sites)):
            return None
        if local_only and not count and not local_station(site, frame):
            return None
        return bool(count)
    read.for_walk = partial(read, for_walk=True)
    return read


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


class AbsentScans:
    """Only consecutive, close, complete actor scans can contradict a C mask."""

    def __init__(self):
        self.signature = None
        self.scans = set()

    def observe(self, spot, f):
        if (f.world != spot.world or f.scene not in (0, f.world) or f.mode != "play"
                or f.top_page != home_idle.WORLD or f.in_battle is not False or f.mount < 0
                or f.network_tip or f.network_wait or f.capture_active or f.swimming
                or not f.groups_ready or spawn_window(spot, f) or spot.y is None or spot.dist(f) > 12
                or abs(f.y - spot.y) > 16 or spread_out(spot) or boss_site(spot)
                or any(p.roaming or p.object_id != spot.object_id or p.group_id != spot.group_id
                       or p.chain[-1] != spot.chain[-1] for p in spot.sites)
                or any(owner[0] == spot.object_id for owner in f.foes.values())):
            self.scans.clear()
            return
        row = f.groups.get(spot.object_id)
        if (not row or row[0] != spot.group_id or row[2] != "C" or "?" in row[1]
                or not site_count(spot, f) or spot.object_id in f.inactive_groups
                or any(e not in f.foes and m.pet in spot.forms and spot.dist(m) <= 35
                       for e, m in f.monsters.items())):
            self.scans.clear()
            return
        signature = spot.object_id, row
        if signature != self.signature:
            self.signature = signature
            self.scans.clear()
        if f.scanned:
            self.scans.add(f.seq)

    def ignore(self, spot, catalog, progress):
        if len(self.scans) < 3:
            return set()
        areas = related_areas(spot, catalog)
        if not areas or (isinstance(progress, SweepProgress) and any(
                progress.encountered(p) or slot_of(p) in progress.exposed
                for area in areas for p in area.sites)):
            return set()
        route_book.ignore_invalid(areas, absent=True)
        log(f"无效点位 · {spot.title} #{spot.object_id} · 连续 {len(self.scans)} 次现场扫描未见实体，"
            "已按名称和种族暂时忽略，确认重新刷新后恢复")
        return {a.line for a in areas}


def confirm_spawn(driver, spot, frame, *, absent=None):
    """Do not land on a cached group bit without a matching local actor."""
    if live_member(spot, frame):
        return True
    scans = set()

    def checked(f):
        if absent is not None:
            absent.observe(spot, f)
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
        if absent is not None:
            absent.scans.clear()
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


# Every scheduled worker is a separate process. Only its own launch payload
# can opt into task overrides. Global preferences still refresh at each stop.
TASK_RULE_IDS = ()


def capture_settings():
    return catch_rules.for_task(catch_rules.load(), TASK_RULE_IDS)


class RouteCapture:
    """Pause an existing leg for a live encounter, then return to that leg."""

    def __init__(self, policy, completed, reserved=()):
        self.policy = policy
        self.completed = completed
        self.reserved = reserved
        self.expired = set()
        self.options = catch_rules.SPECIAL_TARGETS
        self.protect = None

    def move(self, driver, f, point, *, battle_check=None, keep_for_capture=False, combat_radius=0):
        mover = Travel(driver, log, transit=True)
        mover.battle_check = battle_check
        mover.keep_for_capture = keep_for_capture
        if self.policy.avoid:
            mover.zones = zones_for(f.world, driver.spot.pet if self.policy.include else None)
        if isinstance(point, Spot):
            if getattr(driver, "capture_only", False):
                mover.walk_state = station_status(point)
            else:
                mover.cache_route = path_cache.fixed(point)
                mover.station_state = station_status(point)
        return mover.go(f, point)

    def __call__(self, mover, f):
        if self.protect:
            self.protect(mover, f)
        candidates = [(mob, token) for mob, token in field_specials(f, self.completed, self.reserved, options=self.options)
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
            driver, self.options, log, transit=True, completed=self.completed,
            reserved=self.reserved,
        ) as catcher:
            for actor, token in candidates:
                if catcher.specials.setdefault(actor.entity, token) != token:
                    raise RuntimeError("途中奇波身份已变化，暂停扫荡")
            current, scan = catcher.sample()
            for actor, token in candidates:
                key = catch_rules.family(actor.pet), token[1]
                rule = self.options[key]
                if rule.requires_rainbow(key[1]) and scan.stock.get(catch_rules.RAINBOW) == 0:
                    raise RainbowEmpty(key)
                if not rule.card_for(key[1], scan.stock):
                    raise RuntimeError(catch_rules.target_name(key) + "可用星结卡已用完，已暂停扫荡")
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
    protected = {key for key, rule in catch_rules.global_rows(options).items() if rule.requires_rainbow(key[1])}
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


def may_capture_mounted(station, options):
    """Defer landing for possible matches. Resolve live slots and rarities on arrival."""
    if not options or boss_site(station):
        return False
    families = {family for family, _ in options}
    return station.conditional or any(
        p.conditional or catch_rules.family(p.pet) in families for p in station.sites
    )


def prepare_station_capture(mover, f, station, catcher, plan, boss):
    """Check the entire live station before committing to a dismount or attack."""
    if not catcher:
        return f, False, False
    # Rules for other targets must not force a precise approach to every station.
    if (f.mounted and plan is not None and f.scanned
            and not catcher.needs_feed(f) and not catcher.pending()):
        return f, False, False
    if f.mounted and not boss and site_count(station, f):
        # Both descent and drift correction must preserve the mount.
        mover.keep_for_capture = True
        if not inside_kibo(f, station) and station.y is not None and f.y - station.y > 5:
            f = mover.descend(f, station)
        if f.mounted and not f.in_battle and site_count(station, f):
            f = mover.settle_capture(f, station)
    pending = catcher.pending()
    if pending and f.mounted and not boss and catcher.can_ride is True:
        if not inside_kibo(f, station):
            raise RetrySegment("骑乘位置已离开奇波点位范围，暂不开始捕捉")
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
        self.deferred = set()
        self.finish = partial(battle_check, departure=self, progress=progress)
        progress.on_scan = self.observe

    def observe(self, frame):
        if frame.mount != 0 or frame.world != self.station.world or frame.mode != "play":
            return
        if frame.in_battle and frame.scanned:
            # A camera lock by itself does not prove participation.
            for entity in frame.attackers:
                owner = frame.foes.get(entity)
                mob = frame.monsters.get(entity)
                if (entity and entity not in self.deferred and mob and owner and owner not in self.station_slots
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

    def defer(self, reason, entity=None):
        # Local to this departure. The normal station visit still checks
        # the spawn slot, and a new actor can join before takeoff.
        for key, current in list(self.pending.items()):
            if entity is None or entity == current:
                self.deferred.add(current)
                del self.pending[key]
                log(f"参战任务目标 #{current} · {reason}，本次离站跳过，不计入清理")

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


class PauseCombatFailed(CombatStalled):
    """A failed cleanup must not fall back to the generic error Esc."""


class PauseAttackers:
    """Only live participants, including new spawns, with task slots first."""

    def __init__(self, targets):
        self.targets = targets
        self.known = {}

    def __call__(self, frame):
        if not frame.scanned or frame.in_battle is not True:
            return None
        for entity in frame.attackers:
            mob = frame.monsters.get(entity)
            if mob:
                self.known[entity] = (frame.foes.get(entity), mob.pet)

        def engaged(f, entity, mob):
            return self.known.get(entity) == (f.foes.get(entity), mob.pet)

        selected = active_attacker(frame, task=lambda f, e, m: engaged(f, e, m) and self.targets(f, e, m))
        return selected or active_attacker(frame, task=engaged)


def finish_combat(driver, plan, options, completed, frame, *, chest=False, reserved=(),
                  progress=None, departure=None, mimic=None, pause_foes=None):
    """Finish threats and nearby task members before mounting again."""
    previous = driver.spot
    original = departure.station if departure else previous
    boss = not chest and not departure and not pause_foes and boss_site(original)
    arena = ArenaReturn(original if boss else None)
    quiet = 0
    attempts_by_enemy = {}
    wrong_locks = set()
    lock_recovery = set()
    if progress is None:
        progress = RotationProgress(opened=True)
    sweep_state = getattr(driver, "sweep_progress", None)
    # During cleanup driver.spot is replaced by the attacker, even when it
    # was never scheduled. Only the pre-existing roster may authorize local cards.
    task_targets = None
    if getattr(options, "local_keys", ()):
        if pause_foes is not None:
            task_targets = pause_foes.targets
        elif isinstance(sweep_state, SweepProgress) and sweep_state.targets is not None:
            task_targets = sweep_state.targets
        elif isinstance(getattr(driver, "mixed", None), MixedSweep):
            task_targets = driver.mixed.targets
        else:
            task_targets = SweepTargets(vars(driver).get("scheduled_stops", ()))
    if pause_foes is not None:
        skip_stuck = False
        choose = pause_foes
    elif mimic is not None:
        skip_stuck = False
        if isinstance(sweep_state, SweepProgress):
            mimic.task = sweep_state.targets
        elif isinstance(getattr(driver, "mixed", None), MixedSweep):
            mimic.task = driver.mixed.targets
        elif vars(driver).get("scheduled_stops"):
            mimic.task = SweepTargets(driver.scheduled_stops)
        choose = mimic.choose
        progress.on_scan = mimic.observe
    elif departure:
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
            if pause_foes and (frame.top_page != home_idle.WORLD or not home_idle.play_ui_ready(frame)):
                raise CombatStalled("收尾战斗时界面发生变化，停止输入")
            target = choose(frame)
            if mimic is not None and mimic.cleared and frame.in_battle is True and frame.scanned:
                if frame.locked:
                    driver.release_lock()
                log("宝箱怪已清空，忽略无关交战单位，继续路线")
                return frame
            quiet = quiet + 1 if frame.in_battle is False else 0
            if departure and not target and departure.pending:
                if quiet >= 2:
                    departure.defer("已脱战，未确认清空")
                    return frame
                now = time.monotonic()
                if missing_since is None:
                    missing_since = now
                    log(f"仍有 {len(departure.pending)} 只参战任务目标未确认清空，复核现场")
                elif now - missing_since >= (30 if boss else 3):
                    departure.defer("复核超时，未确认清空")
                    return frame
                frame = driver.wait(after=frame.seq, timeout=1.2, msg="复核参战目标时数据中断")
                continue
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
                    if mimic is not None:
                        progress.on_scan = mimic.observe
                    continue
                if mimic is not None and mimic.known:
                    mimic.cleared = True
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
                        departure.defer("三次未能接近或攻击", entity)
                        continue
                    if entity in wrong_locks:
                        raise CombatStalled(f"交战目标 #{entity} 仍未能有效攻击，原地停止，不因误锁回传")
                    if not skip_stuck:
                        raise RetrySegment(f"交战目标 #{entity} 三次无法接近或攻击")
                    excluded.add(entity)
                    log(f"交战目标 #{entity} 三次无法接近或攻击，本次交战跳过该目标，不回传")
                    if frame.locked == entity:
                        driver.release_lock()
                    frame = driver.wait(after=frame.seq, timeout=1.2, msg="跳过目标后战斗状态更新中断")
                    continue
                unaware = not chest and not pause_foes and departure is None and entity not in frame.attackers
                kind = "附近参战任务目标" if departure else "本站存活目标" if unaware else "交战敌人"
                log(f"继续战斗 · {kind} #{entity} · 距离 {driver.spot.dist(frame):.1f} m")
                with (
                    Catcher(driver, options, log, completed=completed, monitor=True, reserved=reserved,
                            task_targets=task_targets,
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
                        battle.sweep_station = None if chest or pause_foes else original
                        battle.dodge_anchor = original
                        battle.attacker = entity
                        battle.attacker_choice = choose
                        battle.mimic = mimic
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
                            if battle.mislocked is True:
                                wrong_locks.add(entity)
                        except RetrySegment as exc:
                            if not departure and (battle.mislocked is True or entity in wrong_locks):
                                if entity in lock_recovery:
                                    raise CombatStalled(f"{exc} · 原地复核仍未恢复，不回传") from exc
                                lock_recovery.add(entity)
                                wrong_locks.add(entity)
                                driver.release_inputs()
                                if frame.locked and frame.locked != entity:
                                    fresh = driver.wait(after=frame.seq, timeout=2)
                                    if (fresh.locked == frame.locked and fresh.world == original.world
                                            and fresh.mode == "play" and fresh.top_page == "pageMainCity"):
                                        driver.release_lock()
                                progress.engage_since = progress.last_damage_at = None
                                progress.timed_out = False
                                log(f"误锁 · 原地复核交战目标 #{entity} 后补战一次，不回传")
                                frame = driver.wait(lambda v: v.scanned and v.mode == "play",
                                                    after=frame.seq, timeout=4)
                                continue
                            if departure and not boss:
                                departure.defer(str(exc), entity)
                                progress.engage_since = progress.last_damage_at = None
                                progress.timed_out = False
                            elif not isinstance(exc, OpeningFailed) or not skip_stuck or boss:
                                raise
                            else:
                                excluded.add(entity)
                                log(f"{exc} · 跳过目标 #{entity}，不回传")
                        except CapturePending:
                            catcher.run(plan)
                            attempts_by_enemy.pop(entity, None)
                        if progress.damage_events > damage_before:
                            attempts_by_enemy.pop(entity, None)
                driver.deadline = time.monotonic() + 180
            elif (departure or pause_foes) and frame.scanned and frame.in_battle is True:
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
                    log("宝箱扫荡 · 等待确认交战敌人，暂停拾取" if chest else "等待更新交战目标")
                elif now - missing_since >= 3 and not boss:
                    if wrong_locks:
                        if now - missing_since < 8:
                            frame = driver.wait(after=frame.seq, timeout=1.2)
                            continue
                        raise CombatStalled("误锁后持续无法确认交战敌人，原地停止，不回传")
                    raise RetrySegment("持续 3 秒无法确认交战敌人")
            frame = driver.wait(after=frame.seq, timeout=1.2, msg="战斗状态更新中断")
    finally:
        driver.spot = previous
        driver.deadline = time.monotonic() + 180


def release_crossing(driver):
    flight = vars(driver).pop("_crossing_flight", None)
    if flight is not None:
        flight.clear()


def task_payload(option, prefix):
    token = sys.argv[sys.argv.index(option) + 1]
    if len(token) != 32 or any(c not in "0123456789abcdef" for c in token):
        raise ValueError("定时扫荡参数无效")
    path = DATA / f"{prefix}-{token}.json"
    try:
        return json.loads(path.read_text("utf8"))
    finally:
        path.unlink(missing_ok=True)


def pause_worker():
    driver = Driver(None)
    if "--scheduled" in sys.argv:
        stops = ()
        if "--combat-targets" in sys.argv:
            stops = resolve_stops(task_payload("--combat-targets", "combat"), spawn_groups())
        driver.pause_targets = SweepTargets(stops)
    return driver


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
                with Catcher(driver, catch_rules.active(capture_settings()), log) as catcher:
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
            if before == "pageMainCity" and after == "pageMainMenu":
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

    def pause_game(*, automatic=False):
        if automatic and driver.pause_targets is not None:
            driver.deadline = time.monotonic() + 30
            driver.focus_game()
            frame = driver.finish_before_pause()
            if home_idle.menu_ready(frame):
                return True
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
        if pause_game(automatic=scheduled):
            log("本轮结束，游戏已暂停" if scheduled else "已停止任务，游戏已暂停")
        elif scheduled:
            raise RuntimeError("未确认游戏暂停，任务已停止，请检查游戏画面")
        else:
            log("已停止任务，未确认游戏暂停，请检查游戏画面")
        return
    driver.skip_finish_pause = False
    if not scheduled and "--test-path" not in sys.argv and any(
            flag in sys.argv for flag in ("--sweep", "--boss-sweep", "--eggs", "--chests")):
        driver.pause_targets = SweepTargets()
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
                if ("--sweep" in sys.argv or "--boss-sweep" in sys.argv) and "--test-path" not in sys.argv:
                    from skill_guard import Watch

                    driver.travel_watch = Watch(log)
                    resources.callback(driver.travel_watch.close)
                if home:
                    driver.home_check = home_idle.HomeCheck(driver, log)
                    resources.callback(driver.home_check.close)
                    reason = ("BOSS 扫荡启动" if "--boss-sweep" in sys.argv else
                              "奇波蛋扫荡启动" if "--eggs" in sys.argv else "启动")
                    home_idle.checkpoint(driver, reason)

                if scheduled and "--itinerary" in sys.argv:
                    driver.itinerary = task_payload("--itinerary", "itinerary")
                    if revision := driver.itinerary.pop("special_round", None):
                        driver.special_routes = SpecialRoutes(DATA / "special-routes.json", revision)
                if scheduled and "--combat-targets" in sys.argv:
                    driver.scheduled_stops = list(resolve_stops(
                        task_payload("--combat-targets", "combat"), spawn_groups()
                    ))
                if scheduled and "--mixed" in sys.argv:
                    driver.mixed = MixedSweep(task_payload("--mixed", "mixed"), resources)
                    if driver.special_routes and driver.mixed.cards:
                        driver.mixed.radar = driver.special_routes
                    if driver.scheduled_stops:
                        driver.mixed.targets = SweepTargets(driver.scheduled_stops)
                yield
        finally:
            release_crossing(driver)
            driver.task_flights = None
            driver.itinerary = None
            driver.special_routes = None
            route_preview.clear_plan()
            driver.home_check = None
            driver.travel_watch = None
            driver.mixed = None
            driver.scheduled_stops = ()
            driver.auto_resume = False
    except PauseCombatFailed:
        driver.release_inputs()
        raise
    except Exception as exc:
        # Re-read the actual page before any final pause. Never toggle an open menu.
        if getattr(driver, "waiting_network", False) is True:
            raise RuntimeError(f"{exc}，等待网络期间结束，未操作网络弹窗") from exc
        if background.enabled and background.channel.failed:
            raise RuntimeError(f"{exc}，后台输入已停止，请手动确认游戏是否暂停") from exc
        driver.release_inputs()
        log(f"{exc}，正在暂停游戏")
        try:
            paused = pause_game()
        except (RuntimeError, OSError, ValueError, pywintypes.error) as error:
            raise RuntimeError(f"{exc}，未确认游戏暂停 · {error}") from error
        if scheduled and paused and isinstance(exc, DeferredStep) and "--resume" not in sys.argv:
            raise PausedStep(f"{exc} · 未完成，已确认游戏暂停") from exc
        status = "游戏已暂停" if paused else "未确认游戏暂停，请检查游戏画面"
        raise RuntimeError(f"{exc}，{status}") from exc
    else:
        if from_menu or (pause_on_finish and not scheduled
                         and (not driver.skip_finish_pause or driver.resumed_menu)):
            driver.release_inputs()
            if not pause_game(automatic=not from_menu):
                raise RuntimeError("扫荡结束，未确认游戏暂停，请检查游戏画面")
            summary = driver.finish_summary or "扫荡结束"
            log("扫荡测试结束，已返回暂停菜单" if from_menu else f"{summary} · 游戏已暂停")


class Driver:

    log = staticmethod(log)

    departing = False
    departure_battle = None
    scheduled_stops = ()
    sweep_progress = None
    capture_only = False
    pause_targets = None
    combat_end = None
    mixed = None
    special_routes = None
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
        self.progress_watch = ProgressWatch()
        if any(flag in sys.argv for flag in ("--sweep", "--boss-sweep", "--chests", "--eggs", "--resume", "--special-task", "--scan-maps")):
            now = datetime.now()
            boundary = now.replace(hour=4, minute=0, second=0, microsecond=0)
            self.reset_at = boundary
            self.reset_marker = DATA / "routes" / "monthly-popup.date"
            if now >= boundary and (
                self.reset_marker.is_file() and self.reset_marker.read_text("utf8").strip() == str(now.date())
            ):
                self.reset_at += timedelta(days=1)
            self.reset_poll = 0.0
        if background.enabled:
            background.channel.bind(self.pid)
        background.reset_shortcut()
        if background.enabled:
            watch = background.StopShortcut()
            self.stop_event = watch.pressed
            self.close_shortcut = finalize(self, watch.close)

    def check_daily_popup(self):
        if (self.reset_at is None or self.pausing or self.sending_escape
                or self.dismissing_reset or time.monotonic() < self.reset_poll):
            return False
        self.reset_poll = time.monotonic() + 0.35
        now = datetime.now()
        if now < self.reset_at:
            return False
        if now.date() > self.reset_at.date():
            self.reset_at = now.replace(hour=4, minute=0, second=0, microsecond=0)
            if now < self.reset_at:
                return False
        try:
            f = read()
        except (ValueError, OSError, ReaderStopped):
            return False
        # A generic pageReward can also belong to another task. Only handle
        # it after seeing the daily card in this same sequence.
        if (f.top_page != "pageMonthCardDailyReward" or f.mode == "map" or f.world not in WORLDS
                or f.network_tip or f.network_wait or f.capture_active or not f.width or not f.height):
            if now - self.reset_at > timedelta(minutes=5):
                self.reset_poll = time.monotonic() + 2
            return False
        self.focus_pending = False
        self.dismissing_reset = True
        try:
            self.release_inputs()
            self.deadline = max(self.deadline, time.monotonic() + 45)
            log(f"凌晨 4 点月卡处理 · 当前页面 {f.top_page}")
            self.dismiss_monthly_reward(f)
            self.reset_marker.parent.mkdir(parents=True, exist_ok=True)
            self.reset_marker.write_text(str(now.date()), encoding="utf8")
            self.reset_at += timedelta(days=1)
            log("月卡处理完成，已确认返回大世界")
        finally:
            self.dismissing_reset = False
        if self.replay_on_reset:
            raise DailyReplay()
        return True

    def dismiss_monthly_reward(self, f):
        world = f.world
        end = time.monotonic() + 20
        attempts = {"pageMonthCardDailyReward": 0, "pageReward": 0}
        retry_at = dict.fromkeys(attempts, 0.)
        city_since = None
        resumed = False
        while time.monotonic() < end:
            f = self.wait(after=f.seq, any_world=True, timeout=3, msg="月卡处理时未收到新画面")
            if f.world != world or f.mode == "map" or f.capture_active:
                raise RuntimeError(f"月卡处理时游戏状态变化 · {describe(f)}")
            page = f.top_page
            if page == "pageMainCity" and f.mode == "play" and not (f.network_tip or f.network_wait):
                # The HUD can briefly appear between the two reward pages.
                if city_since is None:
                    city_since = time.monotonic()
                elif time.monotonic() - city_since >= 1.5:
                    return
                continue
            city_since = None
            if f.network_tip or f.network_wait:
                continue
            if page == "pageMainMenu" and not resumed:
                f = self.resume_menu(f)
                resumed = True
                continue
            if (page not in attempts or attempts[page] >= 3 or time.monotonic() < retry_at[page]
                    or not f.width or not f.height):
                continue

            def unchanged(v):
                return (v.world == world and v.top_page == page and v.mode != "map"
                        and (v.width, v.height) == (f.width, f.height)
                        and not (v.network_tip or v.network_wait or v.capture_active))

            # Keep clear of the item icons in the middle of the reward page.
            y = 0.86 if page == "pageReward" else 0.5
            if self.click(f, (f.width / 2, f.height * y), verify=unchanged):
                attempts[page] += 1
                log(f"月卡处理 · {page} · 已点击 {attempts[page]}/3")
                # Allow for a long opening animation. A new page can be
                # handled immediately without using the previous page's timer.
                retry_at[page] = time.monotonic() + (2.5 if attempts[page] == 1 else 4.5)
        raise RuntimeError(f"月卡处理后未确认返回大世界 · {describe(f)}")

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
        """Confirm the menu before acting and recheck on a missed Escape."""
        self.resuming = True
        try:
            self.release_inputs()
            if focus:
                self.focus_game()
            current = self.wait(after=frame.seq, any_world=True, msg="未确认暂停菜单状态")
            def playing(f):
                return f.mode == "play" and f.top_page == "pageMainCity"

            if current.top_page == "pageMainMenu":
                log("检测到游戏暂停，按 Esc 返回大世界")
                ready = escape_page(self, current, playing, "从暂停菜单返回大世界", log)
            elif playing(current):
                return current
            else:
                log("暂停菜单已切换，等待大世界恢复")
                ready = self.wait(playing, timeout=8, after=current.seq, any_world=True,
                                  msg="未确认从暂停菜单返回大世界，停止输入")
            log("游戏已恢复，继续执行任务")
            self.resumed_menu = True
            return ready
        finally:
            self.resuming = False

    def finish_before_pause(self, frame=None, *, reason="暂停前复核"):
        """Drain late hits after a boss, before home entry or before auto-pause."""
        self.release_inputs()
        saved = self.spot, self.departing, self.departure_battle, self.auto_resume, self.deadline
        started = time.monotonic()
        self.combat_end = self.deadline = started + 180
        self.departing, self.departure_battle, self.auto_resume = False, None, False
        try:
            if frame is None:
                frame = self.wait(any_world=True, timeout=4)
            origin = frame.world
            targets = self.pause_targets or SweepTargets(self.scheduled_stops)
            foes = PauseAttackers(targets)
            quiet = home_idle.QuietWorld()
            plan, completed = None, set()
            missing = None
            while True:
                self.guard()
                if frame.world != origin or frame.mode != "play" or frame.scene not in (0, origin):
                    raise CombatStalled("收尾复核时场景已变化，未自动暂停")
                if home_idle.paused_menu(frame) and frame.in_battle is True:
                    log("暂停菜单下仍在战斗，返回大世界处理参战敌人")
                    frame = self.resume_menu(frame)
                    continue
                if home_idle.menu_ready(frame):
                    return frame
                if home_idle.paused_menu(frame) and frame.in_battle is None:
                    frame = self.wait(lambda v: v.top_page != home_idle.MENU or v.in_battle is not None,
                                      after=frame.seq, any_world=True, timeout=4,
                                      msg="暂停菜单战斗状态未更新")
                    continue
                if frame.top_page != home_idle.WORLD or not home_idle.play_ui_ready(frame):
                    raise CombatStalled("收尾复核时不在可操作的大世界，已停止输入")
                if quiet.ready(frame):
                    log("已连续确认技能结束和脱战，可以继续")
                    return frame
                if frame.in_battle is True:
                    selected = foes(frame)
                    if selected and frame.mount >= 0:
                        entity, self.spot = selected
                        if plan is None:
                            plan = rotation.load()
                            options = catch_rules.active(capture_settings())
                        if reason := rotation.blocker(frame, plan):
                            raise CombatStalled(reason)
                        if frame.mounted:
                            frame = Travel(self, log, transit=True).dismount(
                                arrival=frame, for_combat=True,
                                only_if=lambda f: f.world == origin and f.in_battle is True
                                and f.top_page == home_idle.WORLD and home_idle.play_ui_ready(f))
                            if not frame.mounted and frame.motion_ms is not None:
                                frame = wait_landing(self, frame)
                            continue
                        if frame.grounded is False and frame.motion_ms is not None:
                            frame = wait_landing(self, frame)
                            continue
                        log(f"{reason} · 仍在战斗，处理参战敌人 #{entity}")
                        frame = finish_combat(self, plan, options, completed, frame, pause_foes=foes)
                        missing = None
                        if frame.in_battle is False:
                            foes = PauseAttackers(targets)
                        quiet = home_idle.QuietWorld()
                        continue
                    if missing is None:
                        missing = time.monotonic()
                        log(f"{reason} · 仍在战斗，等待确认参战敌人或脱战")
                    elif time.monotonic() - missing > 15:
                        raise CombatStalled("仍在战斗但未找到可接战敌人，未自动暂停")
                else:
                    missing = None
                frame = self.wait(after=frame.seq, any_world=True, timeout=2,
                                  msg=f"{reason} · 战斗状态数据中断")
        except (RuntimeError, OSError, ValueError, LookupError, pywintypes.error) as exc:
            if self.user_escape or CANCEL.exists():
                raise
            raise PauseCombatFailed(f"未确认安全脱战，取消家园操作和自动暂停 · {exc}") from exc
        finally:
            self.release_inputs()
            self.combat_end = None
            self.spot, self.departing, self.departure_battle, self.auto_resume, deadline = saved
            self.deadline = deadline + time.monotonic() - started

    def begin_pause(self):
        # Movement and combat have unwound. Esc and the cancellation flag must
        # not prevent this final menu action, even after a navigation timeout.
        self.pausing = True
        if background.enabled and self.user_escape:
            log("Ctrl+F5 · 已停止操作并松键，正在确认游戏暂停")
        self.check_stop()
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
        retry = True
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
                    or frame.in_battle is not False or frame.mount < 0
                    or frame.network_wait or frame.network_tip):
                city_since = None
                continue
            if city_since is None:
                city_since, first_seq = time.monotonic(), frame.seq
            elif time.monotonic() - city_since >= 2.5 and frame.seq > first_seq + 2:
                if self.current_page() == "pageMainCity":
                    log("暂停未响应 · 确认仍在大世界，补按一次 Esc")
                    self.key(wc.VK_ESCAPE)
                retry = False
        return False

    def check_stop(self):
        if self.pausing:
            # The first request stops the worker and leaves a chance to
            # pause the game. A second explicit request ends even that wait.
            if CANCEL.exists():
                try:
                    if CANCEL.read_bytes() == b"skip-pause":
                        raise RuntimeError("用户已跳过暂停等待")
                except OSError:
                    pass
        else:
            stop = getattr(self, "stop_event", None)
            if (background.enabled and stop is not None and stop.is_set()
                    or (background.enabled or not self.sending_escape) and background.stop_pressed()):
                self.user_escape = True
                raise RuntimeError(f"{background.shortcut()} · 用户已停止")
            if CANCEL.exists():
                raise RuntimeError("用户已停止")

    network_poll = 0.
    waiting_network = False
    network_epoch = 0

    def check_network(self, frame=None):
        if self.waiting_network:
            return
        if self.pausing:
            if frame is not None and frame.network_wait:
                raise RuntimeError("暂停时出现网络提示，取消输入")
            return
        if frame is None:
            now = wall_time.monotonic()
            if now < self.network_poll:
                return
            self.network_poll = now + .09
            # The Lua worker flips this tiny side file on transitions. Avoid
            # decoding the full entity snapshot on every input heartbeat.
            try:
                if NETWORK_STATE.read_bytes().strip() != b"WAIT":
                    return
                frame = read()
            except (OSError, ValueError, ReaderStopped):
                return
        if not getattr(frame, "network_wait", False):
            return
        started = wall_time.monotonic()
        self.waiting_network = True
        self.network_epoch += 1
        self.release_inputs()
        log(f"检测到网络连接超时或重连中 · 已松键等待恢复 · {background.shortcut()} 可停止")
        previous = None
        count = attempts = 0
        candidate = None
        next_click = 0.
        while True:
            self.check_stop()
            if wall_time.monotonic() - started >= NETWORK_LIMIT:
                raise NoProgress(f"等待网络恢复超过 {NETWORK_LIMIT} 秒，已停止重连并保持松键")
            if win32process.GetWindowThreadProcessId(self.h)[1] != self.pid:
                raise RuntimeError("等待网络恢复时游戏窗口已变化")
            if background.enabled:
                background.channel.heartbeat()
            wall_time.sleep(.12)
            try:
                current = read()
            except (OSError, ValueError, ReaderStopped):
                previous, count, candidate = None, 0, None
                continue
            if current.network_wait:
                previous, count = None, 0
                point = current.network_retry
                ident = (current.world, current.top_page, current.width, current.height, point)
                if (not point or not current.network_checked or not current.network_tip
                        or (not background.enabled and gui.GetForegroundWindow() != self.h)):
                    candidate = None
                    continue
                if (candidate and candidate[0] != current.seq and candidate[1] == ident
                        and wall_time.monotonic() >= next_click):
                    def same_dialog(f):
                        return (f.network_checked and f.network_wait and f.network_tip
                                and (f.world, f.top_page, f.width, f.height, f.network_retry) == ident)
                    if self.click(current, point, verify=same_dialog):
                        attempts += 1
                        log(f"已点击网络重连按钮 · 第 {attempts} 次 · 等待游戏恢复")
                        next_click = wall_time.monotonic() + min(30, 3 * 2 ** min(attempts-1, 4))
                    candidate = None
                else:
                    candidate = current.seq, ident
                continue
            candidate = None
            if (not current.network_checked or current.network_tip or current.network_wait
                    or current.world not in WORLDS or not current.top_page
                    or (current.mode == "busy" and current.top_page != "pageWorldAreaMap")):
                previous, count = None, 0
                continue
            state = current.world, current.mode, current.top_page
            if previous and previous[0] == current.seq:
                continue
            count = count + 1 if previous and previous[1] == state else 1
            previous = current.seq, state
            if count >= 3:
                break
        elapsed = wall_time.monotonic() - started
        time.exclude(elapsed)
        self.waiting_network = False
        log(f"网络已恢复 · 等待 {elapsed:.1f} 秒 · 重新核对 {current.top_page} 和角色状态")
        allowed = (frame.world, getattr(self.spot, "world", None))
        if current.world not in allowed:
            raise RuntimeError("网络恢复后角色所在地图发生变化，停止输入")
        return current

    def mark_progress(self):
        watch = getattr(self, "progress_watch", None)
        if watch is not None:
            watch.mark()

    def guard(self, focus=True):
        self.check_stop()
        if self.waiting_network:
            if win32process.GetWindowThreadProcessId(self.h)[1] != self.pid:
                raise RuntimeError("等待重连时游戏窗口已变化")
            if background.enabled:
                background.channel.heartbeat()
            elif gui.GetForegroundWindow() != self.h:
                raise RuntimeError("游戏失去焦点，取消重连点击")
            return
        self.check_network()
        now = time.monotonic()
        watch = getattr(self, "progress_watch", None)
        if watch is not None and not self.pausing:
            try:
                watch.check(read, now)
            except NoProgress:
                self.release_inputs()
                raise
        if self.combat_end is not None and now >= self.combat_end:
            raise CombatStalled("收尾战斗超时，未确认脱战，取消自动暂停")
        if now > self.deadline:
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
        msg="等待游戏状态就绪超时",
        after=-1,
        focus=True,
        timeout_error=RuntimeError,
        any_world=False,
        stale_after=0.35,
        on_idle_frame=None,
    ):
        start = time.monotonic()
        end = start + timeout
        stalled = False
        stopped = False
        reconnected = False
        last_frame = None
        # Short movement pulses and typed waits have their own retry budgets.
        review = timeout_error is RuntimeError and timeout >= 2 and on_idle_frame is None
        reviewed = False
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
            if f is not None and getattr(f, "network_wait", False) is True:
                self.check_network(f)
                continue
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
                last_frame = f
                if self.special_routes:
                    observe_specials(self, f)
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
            elif (on_idle_frame is not None and f is not None and not stalled and not self.pausing
                  and now - start < stale_after and on_idle_frame(f)):
                # A faster interaction feed interrupted the movement wait.
                return f
            elif not self.pausing and (stopped or now - start >= stale_after):
                if not stalled:
                    self.release_inputs()
                    reason = "Lua 读取模块已停止" if stopped else "坐标更新延迟"
                    log(f"{reason}，已松键，等待恢复（最多 {RECOVERY_SECONDS} 秒）")
                    stalled = True
                if now - start >= RECOVERY_SECONDS:
                    raise timeout_error(f"{msg} · 已松键等待 {RECOVERY_SECONDS} 秒，仍未收到新帧")
            if not stalled and now >= end:
                if (review and not reviewed and not self.pausing and last_frame is not None
                        and not self.resuming and not self.dismissing_reset):
                    self.release_inputs()
                    reviewed = True
                    after = last_frame.seq
                    extension = min(timeout, 5)
                    end = now + extension
                    self.deadline += extension
                    log(f"{msg} · {describe(last_frame)} · 松键后再等 {extension:g} 秒，只复核新数据")
                    continue
                break
            # A movement caller needs the next frame, not a fixed extra
            # half-frame of input after the new position is available.
            time.sleep(0.015 if after >= 0 and not stalled else 0.06)
        if reviewed:
            msg = f"{msg} · 复核后仍未满足条件 · {describe(last_frame)}"
            if (f is last_frame and last_frame.seq != after
                    and last_frame.mode == "play" and last_frame.top_page == "pageMainCity"
                    and last_frame.in_battle is False and not last_frame.capture_active
                    and not last_frame.network_tip and not last_frame.network_wait):
                raise DataTimeout(msg)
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
            raise DeferredStep(f"回传后仍{exc}，保留当前任务") from exc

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
        epoch = self.network_epoch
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
        if epoch != self.network_epoch:
            return False
        if verify is not None:
            try:
                current = read()
            except (OSError, ValueError):
                return False
            if (getattr(current, "network_wait", False) and not self.waiting_network) or not verify(current):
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
            raise MapPositionError("地图图标过密，未找到可拖动的空白位置")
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
        raise MapPositionError("地图仍在移动，已停止拖拽")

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

    def finish_chest_battle(self, plan, frame, *, mimic=None):
        if frame.motion_ms is not None and frame.grounded is not True:
            frame = wait_landing(self, frame)
        if reason := rotation.blocker(frame, plan):
            raise RuntimeError(reason)
        return finish_combat(self, plan, [], set(), frame, chest=True, mimic=mimic)

    def close_map_detail(self, frame):
        return escape_page(
            self, frame,
            lambda f: f.mode == "map" and f.top_page == "pageBigMap"
                      and f.scene == frame.scene and not f.detail and not f.network_tip,
            "收起传送详情", log, timeout_error=MapPositionError,
            retry_source=lambda f: f.mode == "map" and f.scene == frame.scene
                                   and f.detail and f.selected == frame.selected,
        )

    def open_map(self):
        def known_page(f):
            return not f.network_tip and (f.top_page == "pageWorldAreaMap"
                or (f.mode == "map" and f.top_page == "pageBigMap")
                or (f.mode == "play" and f.top_page == "pageMainCity"))

        f = self.wait(known_page, timeout=8, timeout_error=MapOpenTimeout,
                      msg="等待大世界或大地图就绪超时")
        for attempt, delay in enumerate((4, 6, 8)):
            if f.mode != "play" or f.top_page != "pageMainCity":
                break
            log("按 M 打开大地图" if not attempt else "确认仍在大世界，重新按 M 打开地图")
            self.key(ord("M"))
            last = f.seq

            def changed(g):
                nonlocal last
                last = g.seq
                return g.mode != "play" or g.top_page != "pageMainCity" or g.network_tip

            try:
                f = self.wait(changed, delay, after=f.seq, timeout_error=SiteUnknown)
                break
            except SiteUnknown:
                # M is a toggle. Never retry from the last frame of a timeout.
                f = self.wait(known_page, after=last, timeout_error=MapOpenTimeout,
                              msg="按 M 后未能复核当前页面")
                if attempt == 2 and f.mode == "play":
                    raise DeferredStep("连续 3 次按 M 未打开大地图，请检查网络和按键绑定")
        if f.top_page == "pageWorldAreaMap":
            from world_map import select_world
            return select_world(self, f, self.spot.world, log)
        page = self.wait(
            lambda g: not g.network_tip and g.mode == "map" and g.top_page == "pageBigMap"
            and g.nodes and g.scene in WORLDS,
            14,
            "未检测到大地图，请检查 M 键绑定和当前界面",
            f.seq, timeout_error=MapOpenTimeout,
        )
        if page.scene != self.spot.world:
            from world_map import select_world

            if page.detail:
                page = self.close_map_detail(page)
            log(f"从地图 {page.scene} 切换至 {self.spot.world}")
            page = select_world(self, page, self.spot.world, log)
        return page

    def run_sweep(
        self,
        lines,
        pet,
        drawing=None,
        origin=None,
        transfers=None,
        family=False,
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
        boss_target=None,
    ):
        # Reuse the non-combat traversal across the generated approaches.
        test_path = test_path or capture_stop is not None
        self.departing = False
        self.departure_battle = None
        self.pet = None if family else pet
        steps = (rotation.load_book().current or rotation.DEFAULT) if test_path else rotation.load()
        self.mount_mode = steps.mount_mode

        def ready(f):
            return f.mode == "play" and f.scene in (0, f.world) and (test_path or f.groups_ready)

        f = self.wait(ready, focus=False, msg="请回到大世界并等待刷新数据", any_world=True)
        catalog = {boss_target.line: boss_target} if boss_target is not None else spawn_groups()
        spots = [located(target(line, catalog), f) for line in lines]
        policy = Policy(include=include_boss, avoid=avoid_boss)
        if any(policy.blocked(s) for s in spots):
            raise ValueError("路径包含被 BOSS 设置禁用的站点，请调整设置或重新规划")
        extras = [(located(target(line, catalog), f), form) for line, form in shared or ()]
        groups = SweepGroups(catalog, extras, policy)
        world = spots[0].world
        ignored_lines = set()
        if not test_path and boss_target is None:
            mode = route_book.FAMILY if family else route_book.NAME
            ignored = route_book.read_ignored(route_book.ignore_file(world, mode, pet))
            ignored_lines = {s.line for s in spots if sweep.member_ids(s, self.pet) <= ignored}

        def segment_empty(segment, frame):
            if frame.inactive_groups and frame.world == world and boss_target is None:
                for goal in segment:
                    if goal.line in ignored_lines:
                        continue
                    station = groups.at(goal, self.pet, frame)
                    if inactive_station(station, frame) and not (groups.progress and any(
                            groups.progress.encountered(p) for p in station.sites)):
                        ignored_lines.update(ignore_inactive(station, catalog))
            pending = [s for s in segment if s.line not in ignored_lines]
            if pending and not groups.empty(pending, self.pet, frame):
                return False
            if isinstance(self.mixed, MixedSweep):
                return not self.mixed.pending_chain(segment, frame)
            return True

        if not test_path and segment_empty(spots, f):
            self.skip_finish_pause = True
            log("本项没有当前可扫荡的点位，跳过本项")
            return EMPTY_SWEEP
        if not test_path and (reason := rotation.blocker(f, steps)):
            raise RuntimeError(reason)
        if f.world not in WORLDS or world not in WORLDS:
            raise ValueError("当前世界不支持跨图传送")
        if any(
            s.world != world or (s.chain[-1] != pet if family else pet not in s.forms)
            for s in spots
        ):
            raise ValueError("扫荡路径与当前世界或奇波不匹配")
        if system and drawing != lines:
            raise ValueError("默认路径与站点不匹配")
        path = lines if drawing is None else drawing
        # A roaming species has one active station. Its static Wiki positions
        # have no altitude, and the source map cannot supply the missing Y.
        remote_roaming = world != f.world and spots[0].roaming
        if remote_roaming:
            if len(lines) != 1 or path != lines:
                raise ValueError("游荡奇波只能使用已确认的单个站点")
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
                    use_passages=False,
                    avoid_boss=avoid_boss,
                    include_boss=include_boss,
                )
            ]
        if transfers is None:
            transfers = [origin] + [None] * (len(lines) - 1)
        # A failed takeoff may change this run's pad, never the user's template.
        transfers = list(transfers)
        blocked_pads = set()
        tried_pads = {}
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
        route = spots
        if isinstance(self.mixed, MixedSweep):
            preview_nodes = transfer_nodes(world, f.nodes if world == f.world else None)
            preview_origins = {s.line: preview_nodes.get(n) for s, n in zip(spots, transfers) if n}
            # Straight pairs are for assigning insertions only. The live graph
            # starts at the measured landing, including after a cross-map warp.
            planned = sections(spots, preview_origins, {})
            if capture_stop is not None:
                first = max(i for i in range(capture_stop + 1) if transfers[i])
                planned = {s.line: planned[s.line] for s in spots[first:capture_stop + 1]}
            bases = {s.line: f"{world}:r{s.object_id}" for s in spots if s.line in planned} if capture_stop is not None else None
            self.mixed.bind(world, planned, bases)
            if boss_target is not None:
                self.mixed.boss_line = boss_target.line
            if capture_stop is None and (
                self.mixed.config.get("approaches") or self.mixed.chains or self.mixed.config.get("visit_order")
            ):
                spots, transfers = self.mixed.order(spots, transfers, preview_nodes)
                route = spots
                preview_origins = {s.line: preview_nodes[n] for s, n in zip(spots, transfers) if n}
                self.mixed.paths = sections(spots, preview_origins, {})
        log("按站点生成固定路线 · 近距离优先系统步行，远距离使用系统飞行")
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
            self.pause_targets = targets
            groups.progress = SweepProgress(world, objects, log, targets=targets)
            groups.progress.observe(f)
        route_capture = None if test_path else RouteCapture(policy, completed, reserved)
        skip_until = 0
        station_cursors = range(len(spots))
        opener_pending = not test_path
        returned_to = 0 if boss_target and landed_node == transfers[0] else None

        def next_leg(index):
            return next(
                (i for i in range(index + 1, len(spots)) if transfers[i] is not None),
                len(spots),
            )

        def visit(goal, replay_until, *, resume_boss=False):
            nonlocal visited, skipped, skip_until, f, cleared, fought, arrived
            nonlocal opener_pending, returned_to
            self.deadline = time.monotonic() + 180
            self.guard()
            if visited < skip_until:
                visited += int(isinstance(goal, Spot))
                return
            recovering = replay_until >= visited
            replaying_chain = recovering and replay_until == pending_chain
            if not test_path and isinstance(goal, Spot) and transfers[visited] is not None and not resume_boss:
                end = next_leg(visited)
                if visited and not recovering:
                    f = self.wait(ready)
                if not replaying_chain and segment_empty(spots[max(visited, replay_until):end], f):
                    if recovering and f.in_battle:
                        # The last target may have died while an unrelated enemy
                        # still holds aggro. Finish the requested escape anyway.
                        self.spot = goal
                        f = transfer_at(visited, f)
                    log(f"第 {visited + 1} 至 {end} 站暂无可扫荡目标，跳过本段剩余点位")
                    skipped += end - max(visited, replay_until)
                    skip_until = end
                    visited += 1
                    return
            if test_path:
                monitor = battle_check = None
            else:
                rules = capture_settings()
                options = catch_rules.for_station(rules, goal)
                route_capture.options = catch_rules.route_options(rules)
                # Local cards never trigger an empty-rainbow pause on a passing actor.
                route_capture.protect = rainbow_monitor(options, completed, reserved)
                monitor = route_capture if route_capture.options else route_capture.protect
                battle_check = partial(finish_combat, self, steps, options, completed, reserved=reserved)
            if isinstance(self.mixed, MixedSweep) and (not test_path or capture_stop is not None):
                monitor = self.mixed.monitor(monitor, policy.avoid, spots[visited].line)
            self.spot = goal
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
                and not (isinstance(self.mixed, MixedSweep) and not f.in_battle
                         and len(self.mixed.chains.get(goal.line, {}).get("before", ())) > 1)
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
                if not test_path and crossing and not replaying_chain and segment_empty(spots[visited:end], f):
                    log(f"跨图复核 · 第 {visited + 1} 至 {end} 站已清空，跳过本段移动")
                    skipped += end - visited
                    skip_until = end
                    visited += 1
                    return
            if opener_pending and not (self.departing and node_id is None and f.in_battle):
                f = self.prepare_opener(steps, f, departure=True)
                opener_pending = f.mounted is True
            if not test_path and isinstance(self.mixed, MixedSweep) and f.world == world:
                self.mixed.plan(f)
            empty_stop = not test_path and not resume_boss and (
                goal.line in ignored_lines or visited in cleared_stops or groups.empty([goal], self.pet, f)
            )
            # Keep mixed actions assigned to an empty primary, never its old geometry.
            mixed_actions = isinstance(self.mixed, MixedSweep) and (
                goal.line in self.mixed.chains or self.mixed.assignments.get(goal.line)
            )
            transit_only = empty_stop and (replaying_chain or mixed_actions)
            if empty_stop and not transit_only:
                if visited >= replay_until:
                    skipped += 1
                reason = "已忽略" if goal.line in ignored_lines else "已清空"
                if outside_window(goal, f):
                    reason = spawn_hint(goal, f)
                log(f"第 {visited + 1} 站{reason}，跳过本站")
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
                return
            phase = "沿原路线经过" if transit_only or visited <= replay_until else (
                "捕捉赶路" if capture_stop is not None else "测试路径" if test_path else "扫荡"
            )
            log(f"{phase} {visited}/{len(spots)} · {self.spot.title}")
            mover = Travel(self, log, transit=True)
            mover.sweep_leg = True
            mover.route_test = test_path and capture_stop is None
            mover.cache_origin = (transfer_nodes(world).get(node_id) if node_id is not None else
                                  spots[visited-2] if visited >= 2 else None)
            mover.cache_route = (capture_stop is None and path_cache.fixed(goal)
                                 and path_cache.fixed(mover.cache_origin))
            if mover.route_test:
                mover.test_origin = mover.cache_origin
            if combat_station and not transit_only:
                mover.combat_radius = OPENING_RANGE
            mover.capture_check = monitor
            mover.battle_check = battle_check
            fought = False
            mover.departure = node_id is not None
            mover.keep_for_capture = (not boss_site(goal) if capture_stop is not None else
                                      not test_path and may_capture_mounted(self.spot, options))
            if avoid_boss:
                mover.zones = zones_for(world, goal.pet if include_boss else None)
            if not on_site:
                if isinstance(self.mixed, MixedSweep) and (not test_path or capture_stop is not None):
                    primary = (Stop("BOSS 扫荡", goal, goal.line, None, True, True) if boss_target is not None else
                               Stop("特殊奇波捕捉", goal, goal.object_id, None, avoid_boss)
                               if capture_stop is not None else Stop("奇波扫荡", goal, goal.line, self.pet, avoid_boss))
                    actual = self.wait(lambda v: ready(v) and v.mount >= 0 and v.forward)
                    f, _ = self.mixed.prepare_leg(mover, actual, goal.line, primary)
                    # A scheduled insertion can replace the original departure.
                    if self.mixed.previous_point is not None:
                        mover.cache_route = path_cache.fixed_stop(primary) and path_cache.fixed(self.mixed.previous_point)
                if not transit_only and visited > replay_until:
                    if capture_stop is not None:
                        mover.walk_state = station_status(self.spot)
                    elif not test_path and goal.line not in ignored_lines:
                        mover.station_state = station_status(
                            self.spot, lambda frame: groups.at(goal, self.pet, frame), progress=groups.progress
                        )
                    f = mover.run()
            if on_site:
                self.cleared_launch = None
                if isinstance(self.mixed, MixedSweep):
                    self.mixed.previous_point = goal
                    self.mixed.previous_dynamic = not path_cache.fixed(goal)
            arrived = True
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
            self.spot = groups.at(goal, self.pet, f)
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
                self.spot = groups.at(goal, self.pet, f)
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
            absent = AbsentScans()
            if (f.mounted and f.in_battle is False and not boss_here and not spread_out(station)
                    and site_count(station, f) and cached_station(station, f)
                    and not live_member(station, f) and not confirm_spawn(self, station, f, absent=absent)):
                # Capture preparation also used to descend and re-centre on
                # a pin with only a cached group mask. Stay at flight height.
                ignored_lines.update(absent.ignore(station, catalog, groups.progress))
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
                    mover.keep_for_capture = may_capture_mounted(station, options)
                    if combat_station:
                        mover.combat_radius = OPENING_RANGE
                    needs_move = (part.dist(f) > OPENING_RANGE if combat_station
                                  else part.dist(f) > 5 or part.y - f.y > 5)
                    if f.mounted and mover.keep_for_capture:
                        approach_part = not inside_kibo(f, part)
                    else:
                        approach_part = needs_move and not matches(part, f)
                    if approach_part:
                        if avoid_boss:
                            mover.zones = zones_for(world, goal.pet if include_boss else None)
                        mover.spot = part
                        mover.station_state = station_status(part)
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
                if complete and boss_target is not None and f.in_battle is True:
                    # A dedicated boss run must disengage before its next leg.
                    import boss_sweep
                    f = boss_sweep.settle_combat(self, boss_target)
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
                if not boss_here and fought:
                    self.cleared_launch = station
                cleared += 1
                cleared_stops.add(visited - 1)
            elif fought:
                pending_clears.append(station)

        # Retry from a pad without replaying completed station geometry.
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
            # The BOSS loop owns its post-combat check, after quota reconciliation.
            if boss_target is not None:
                return
            if not test_path and index not in reported and "_crossing_flight" not in vars(self):
                reported.add(index)
                self.mark_progress()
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
                fought = False
            except MissingCaptureSample as exc:
                self.release_inputs()
                if groups.progress and groups.progress.encountered(exc.site):
                    log(f"串点复核 · {exc}，已有交战或捕捉记录，仅跳过本轮")
                else:
                    ignored_lines.update(ignore_missing(exc, catalog, f))
                if isinstance(goal, Spot):
                    visited = station_index + 1
                    skipped += int(station_index >= replay_until)
                fought = False
                f = self.wait(ready)
            except OpenerFailed as exc:
                self.release_inputs()
                self.deadline = time.monotonic() + 180
                self.spot = spots[leg_start]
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
                independent = (capture_stop is None and station_index == failed
                               and f.world == world and not f.swimming
                               and not boss_site(spots[failed]) and pending_chain is None)
                if independent and isinstance(exc, (SectionBlocked,MountUnavailable)) and attempts<=2 and not arrived:
                    retry_goal = spots[failed]
                    zones = zones_for(world,retry_goal.pet if include_boss else None) if avoid_boss else ()
                    tried = tried_pads.setdefault(failed,set())
                    tried.add(transfers[leg_start])
                    try:
                        node = recovery_node(transfer_nodes(world,f.nodes),f,retry_goal,zones,excluded=tried)
                    except RetrySegment:
                        pass
                    else:
                        transfers[failed] = node
                        leg_cursor,leg_start = station_cursors[failed],failed
                        log(f"固定路线未完成 · 从 #{node} 直接接入第 {failed+1} 站，略过已完成路段")
                if isinstance(exc, DepartureBlocked) and attempts <= 2 and not test_path:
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
                        raise DeferredStep("特殊奇波路径重走两次仍受阻，未到达捕捉站点") from exc
                    # A failed encounter need not strand the rest of its leg.
                    resume = failed + 1 if arrived and station_index == failed else next_leg(failed)
                    if (independent and resume > failed + 1
                            and not boss_site(spots[failed+1])):
                        # One bad launch must not suppress the remaining
                        # independently planned destinations on this leg.
                        resume = failed+1
                        later = spots[resume]
                        zones = zones_for(world,later.pet if include_boss else None) if avoid_boss else ()
                        try:
                            transfers[resume] = recovery_node(transfer_nodes(world,f.nodes),f,later,zones)
                        except RetrySegment:
                            transfers[resume] = transfers[leg_start]
                        log(f"下一站独立规划 · 从 #{transfers[resume]} 接入第 {resume+1} 站")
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
                    log(f"重新接入第 {failed + 1} 站")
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
            try:
                landed = self.transfer_from_map(s, first, recorded)
            except TransferDisconnected as exc:
                panel = exc.frame
                if (not background.enabled or self.scanning_map or background.channel.held
                        or not panel.network_retry or not recorded or panel.selected != recorded
                        or first.mode != "play" or first.top_page != "pageMainCity"
                        or first.in_battle is not False or first.capture_active
                        or first.world != s.world or panel.world != first.world or panel.scene != s.world
                        or not panel.detail or panel.top_page != "pageBigMap" or not panel.button):
                    raise

                def unchanged(frame):
                    return (frame.seq > panel.seq and frame.network_tip
                            and panel.network_retry == frame.network_retry
                            and frame.in_battle is False and not frame.capture_active
                            and same_transfer_panel(replace(panel,network_tip=False),
                                                    replace(frame,network_tip=False)))

                if not self.click(panel,panel.network_retry,verify=unchanged):
                    raise
                log("地图连接中断 · 已确认游戏重连提示，等待恢复原位置")
                ready = self.wait(
                    lambda r: r.mode == "play" and r.top_page == "pageMainCity"
                    and not r.network_tip and r.in_battle is False and r.mount >= 0
                    and not r.capture_active and not r.locked and r.grounded is True,
                    timeout=35, after=panel.seq,
                )
                if (ready.world != first.world or math.hypot(ready.x-first.x,ready.z-first.z)>1.
                        or abs(ready.y-first.y)>1.5 or ready.mount != first.mount):
                    raise RuntimeError("重连后位置或骑乘状态已改变，取消重复传送") from exc
                # No recursive retry. A second disconnect propagates.
                landed = self.transfer_from_map(s,ready,recorded)
            except MapIconUnresponsive as exc:
                # A slow map can ignore both clicks in either input mode.
                # Reopen once only while the same unselected pin is still visible.
                if (self.scanning_map or (background.enabled and background.channel.held)
                        or recorded != exc.node.id or first.mode != "play"
                        or first.world != s.world or first.in_battle is not False
                        or first.top_page != "pageMainCity" or first.capture_active):
                    raise
                self.release_inputs()
                current = self.wait(after=exc.page.seq, timeout_error=MapPositionError,
                                    msg="节点未响应，未能复核当前地图")
                if (not same_map_icon(exc.page, current, exc.node)
                        or current.world != first.world or current.scene != s.world
                        or current.button or current.capture_active):
                    raise
                log(f"节点 #{recorded} 图标未响应 · 收起地图后重新定位一次")
                self.key(ord("M"))
                ready = self.wait(
                    lambda r: r.world == first.world and r.mode == "play"
                    and r.top_page == "pageMainCity" and r.in_battle is False
                    and not r.capture_active and not r.locked and not r.network_tip,
                    timeout=10, after=current.seq, timeout_error=MapPositionError,
                    msg="重开地图前未确认已回到大世界",
                )
                landed = self.transfer_from_map(s, ready, recorded)
            self.cleared_launch = None
            if isinstance(self.mixed, MixedSweep):
                self.mixed.previous_point = None
                self.mixed.previous_dynamic = False
            if isinstance(self.mixed, MixedSweep) and not self.scanning_map:
                self.mixed.landing = (s.world, recorded, landed.seq)
            if self.special_routes and not self.scanning_map:
                # The landing pose often precedes the first full group scan.
                # Don't use a cached slice from the departing map to plan a detour.
                if not (landed.groups_ready and landed.groups and landed.refreshed_after(first.seq)):
                    try:
                        landed = self.wait(
                            lambda v: v.world == s.world and v.mode == "play" and v.scene in (0, s.world)
                            and v.mount >= 0 and v.groups_ready and v.groups and v.refreshed_after(first.seq),
                            after=landed.seq, timeout=3, any_world=True, timeout_error=SiteUnknown,
                        )
                    except SiteUnknown:
                        log("特殊奇波捕捉 · 落地刷新尚未完成，沿途继续复核")
                observe_specials(self, landed)
            return landed
        finally:
            del self.map_origin

    def select_map_icon(self, page, node):
        def confirmed(frame):
            return (frame.mode == "map" and frame.top_page == "pageBigMap"
                    and frame.scene == page.scene and frame.world == page.world
                    and not frame.network_tip and not frame.network_wait
                    and frame.selected == node.id and frame.detail and frame.button)

        self.click(page, node.screen)
        log(f"已发送图标点击 · {node.name} #{node.id} {node.screen}")
        started = time.monotonic()
        retried = False
        stable_icon = same_map_icon(page, page, node) and not page.button
        repeated = False
        previous = page
        limit = 5
        while True:
            frame = self.wait(after=previous.seq)
            if confirmed(frame):
                return frame
            if (frame.mode == "play" and frame.top_page == "pageMainCity"
                    and frame.world == page.world and not frame.network_tip):
                raise MapPositionError("选择节点时大地图已收起")
            if frame.mode != "map" or frame.scene != page.scene:
                raise RuntimeError(f"选择 #{node.id} 时地图已切换，取消点击")
            stable_icon = stable_icon and same_map_icon(page, frame, node) and not frame.button
            if (not retried and time.monotonic() - started >= 1.5
                    and same_map_icon(page, previous, node) and same_map_icon(page, frame, node)):
                retried = True
                if background.enabled and not background.channel.held:
                    self.focus_game()
                    fresh = self.wait(after=frame.seq)
                    if confirmed(fresh):
                        return fresh
                    if not same_map_icon(page, fresh, node):
                        stable_icon = False
                        previous = fresh
                        continue
                    frame = fresh
                    stable_icon = stable_icon and not frame.button
                current = frame.nodes[node.id]
                if self.click(frame, current.screen, verify=lambda r: same_map_icon(frame, r, current)):
                    repeated = True
                    log(f"未打开详情，已复核并补点图标 · {node.name} #{node.id} {current.screen}")
                else:
                    log("图标补点前界面已变化或数据不可用，取消补点")
            previous = frame
            if time.monotonic() - started < limit:
                continue
            if limit == 5 and ((stable_icon and repeated) or frame.selected == node.id):
                log(f"节点 #{node.id} 详情响应慢 · 继续等待 4 秒，不再补点")
                limit = 9
                retried = True
            else:
                break
        message = (
            f"未确认 {node.name} #{node.id} · 页面 {previous.top_page or previous.mode}"
            f" · 已选 #{previous.selected} · 详情 {int(previous.detail)} · 传送按钮 {previous.button or '未显示'}"
        )
        if stable_icon and repeated:
            raise MapIconUnresponsive(message, previous, node)
        if (previous.selected in (0, node.id) and not previous.network_tip
                and previous.top_page == "pageBigMap" and previous.mode == "map"):
            raise MapPositionError(message)
        raise RuntimeError(message)

    def transfer_from_map(self, s, first, recorded):
        for attempt in range(1, 4):
            try:
                return self._locate_and_transfer(s, first, recorded)
            except MapPositionError as exc:
                if attempt == 3:
                    raise
                self.release_inputs()
                log(f"传送前定位 · {exc} · 重新定位 {attempt}/2")
                f = self.wait(lambda v: not v.network_tip and v.world == first.world and
                              ((v.mode == "map" and v.top_page == "pageBigMap")
                               or (v.mode == "play" and v.top_page == "pageMainCity")),
                              timeout=8, timeout_error=MapPositionError, msg="未确认可重开地图的界面")
                if isinstance(exc, MapOpenTimeout) and f.mode == "map" and f.nodes and f.scene in WORLDS:
                    log("大地图已延迟打开 · 保留当前页面，重新读取节点")
                    continue
                if f.detail and f.mode == "map":
                    f = self.close_map_detail(f)
                if f.mode == "map":
                    self.key(ord("M"))
                    self.wait(lambda v: not v.network_tip and v.mode == "play"
                              and v.top_page == "pageMainCity", after=f.seq,
                              timeout_error=MapPositionError, msg="大地图未收起")

    def _locate_and_transfer(self, s, first, recorded):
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
                raise MapPositionError("请先收起右侧详情")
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
                    raise MapPositionError("已移至目标区域，但图标未显示，请检查地图筛选")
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
                    raise MapPositionError("地图连续无进展，已停止")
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
                f = self.close_map_detail(f)
                f = self.settled(f, s, recorded)
            nxt = candidates(f, s, recorded)
            after = nxt.screen or nxt.projected
            delta = math.dist(before, after)
            log(f"地图稳定  ·  实际位移 {delta:.0f} px")
            stalled = stalled + 1 if delta < 6 else 0
        else:
            raise MapPositionError("地图定位超时，未点击传送")
        # The panel slides in from the right. Only compare samples after settling.
        self.pause(0.1 if self.scanning_map else 0.25)
        stable = 0
        for _ in range(12):
            g = self.wait(after=f.seq)
            if g.network_tip:
                raise TransferDisconnected(g)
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
            raise MapPositionError("传送详情未稳定，取消点击")
        log(f"核实节点 #{n.id}  ·  点击「传送」{g.button}")
        if not self.click(g, g.button, verify=lambda current: same_transfer_panel(g, current)):
            raise MapPositionError("点击前传送详情变化，取消本次点击")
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
        first_position = None
        reader_stopped = False
        epoch = self.network_epoch
        reconnected = False
        while time.monotonic() < end:
            self.guard(False)
            if epoch != self.network_epoch:
                epoch = self.network_epoch
                reconnected = True
                last_distance = first_ready = first_position = last_hero = None
                streak = unchanged = 0
                clicked_at = time.monotonic()
            time.sleep(0.035 if self.scanning_map or streak else 0.045 if boss else 0.09)
            try:
                r = read()
            except ReaderStopped:
                # The owning session can restore the reader. Discard the
                # old panel and distance while waiting for a fresh location.
                if not reader_stopped:
                    log("传送时位置读取中断 · 取消补点，等待恢复后重新确认落点")
                panel = last_distance = first_ready = first_position = last_hero = None
                last_page = "位置读取中断"
                streak = 0
                reader_stopped = True
                continue
            except (OSError, ValueError):
                streak = 0
                continue
            if r.seq == seq:
                continue
            reader_stopped = False
            if r.network_wait:
                self.check_network(r)
                continue
            if r.network_tip:
                if panel is not None and same_transfer_panel(panel,replace(r,network_tip=False)):
                    raise TransferDisconnected(r)
                raise RuntimeError("网络提示出现时传送详情已改变，已取消补点")
            if r.top_page == "pageMainMenu" and self.auto_resume:
                panel = None
                r = self.resume_menu(r, focus=True)
            seq = r.seq
            last_page = r.top_page or r.mode
            # Leaving this panel disarms retries for the entire transfer. A
            # loading transition or a different selection must never be clicked.
            if panel is not None:
                if reconnected and (r.world != first.world or r.mount != first.mount
                                    or math.hypot(r.x-first.x, r.z-first.z) > 1
                                    or abs(r.y-first.y) > 1.5):
                    panel = None
                elif not same_transfer_panel(panel, r):
                    panel = None
                else:
                    unchanged += 1
                    if unchanged >= 3 and time.monotonic() - clicked_at >= 2:
                        if attempts == 2:
                            raise DeferredStep(f"已点击传送两次，仍停在 {n.name} 的传送详情，已停止")
                        # A stuck virtual pointer can acknowledge both clicks
                        # without changing the panel. Only retire an idle one.
                        # click() checks the selection again after hovering.
                        if background.enabled and background.channel.pid and not background.channel.held:
                            self.guard()
                            background.channel.send("recenter")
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
            if first_position is None:
                first_position = now - started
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
                    f" · 等待落点数据 {first_position:.2f} 秒 · 等待可操作 {first_ready-first_position:.2f} 秒"
                    f" · 复核 {now - started - first_ready:.2f} 秒"
                )
                # Jump input is ignored briefly after the server enables
                # movement. Only the next on-foot launch needs this guard.
                delay = vars(self).get("transfer_mount_delay", TRANSFER_MOUNT_DELAY)
                # The consecutive ready frames already spent part of the
                # server's input guard. Restart the guard only on loss of control.
                self.mount_ready_at = 0 if r.mounted else started + first_ready + delay
                # Map dragging can leave the virtual pointer bound to the
                # previous scene. The first camera drag must reach gameplay.
                if (background.enabled and background.channel.pid and not self.scanning_map
                        and not background.channel.held):
                    background.channel.send("recenter")
                return r
        if last_distance is not None:
            marker = f" · 距地图图标 {marker_distance:.1f} m" if abs(last_distance - marker_distance) > 0.1 else ""
            raise RuntimeError(
                f"未确认到达 {n.name} · 距实际落点 {last_distance:.1f} m{marker} · 判定范围 {radius} m · 点击 {attempts} 次"
            )
        raise DeferredStep(f"传送点击 {attempts} 次，未收到有效落地数据 · 最后界面 {last_page}")


def observe_specials(driver, frame):
    radar = getattr(driver, "special_routes", None)
    if isinstance(radar, SpecialRoutes) and (added := radar.observe(frame)):
        log(f"特殊奇波捕捉 · {WORLDS[frame.world]} 新发现 {len(added)} 处，更新路线 · "
            + "、".join(f"#{obj}" for obj in sorted(added)))
        if isinstance(driver.mixed, MixedSweep):
            driver.mixed.last_refresh = None


def special_stations(world, routes, catalog, frame, visited, hints=None):
    """Bind saved route indices to this roll, combining families at one spawn."""
    if hints is None:
        hints = special_hints({}, frame)
    active = {}
    for area in catalog.values():
        if (area.world != world or not area.object_id or area.object_id in visited
                or outside_window(area, frame) or area.object_id in frame.completed_groups):
            continue
        row = frame.groups.get(area.object_id)
        if row:
            if row[0] != area.group_id or not row[1].strip("0"):
                continue
        elif area.object_id not in hints or area.roaming:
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
            # Conditional rolls share a map object. A bare marker locates the
            # pad but cannot combine mutually exclusive groups into one party.
            detail = hints.get(goal.object_id)
            row = frame.groups.get(goal.object_id)
            gid = row[0] if row else detail[0] if detail else goal.group_id
            candidates = [s for s in areas if s.group_id == gid and not policy.blocked(s, goal.pet)]
            form = None if plan["family"] else plan["pet"]
            for station in candidates:
                if station.chain[-1] != goal.chain[-1] or (form is not None and form not in station.forms):
                    continue
                marked = goal.object_id in hints and (detail is None or (
                    detail[0] == station.group_id and any(p.slot == detail[1] for p in station.sites)
                ))
                if not marked and rarity_text(station, frame, form) not in catch_rules.RARITIES[1:]:
                    continue
                members = tuple(p for s in candidates for p in s.sites)
                yield plan, index, replace(station, members=members)
                del active[goal.object_id]
                break


def confirmed_special(station, frame, routes, catalog):
    """The variant at a marked object may only become known after flying there."""
    if station_rare(station, frame):
        return station
    row = frame.groups.get(station.object_id)
    if station.conditional and row and row[0] != station.group_id:
        return next((s for _, _, s in special_stations(frame.world, routes, catalog, frame, set())
                     if s.object_id == station.object_id and station_rare(s, frame)), None)


def capture_station(driver, station, options, completed, *, avoid_boss=False):
    driver.spot = station
    mover = Travel(driver, log, transit=True)
    frame = driver.wait(lambda f: f.mode == "play" and f.scanned and f.mount >= 0, timeout=12)
    if frame.mounted and options and not boss_site(station):
        mover.keep_for_capture = True
        with Catcher(driver, options, log, completed=completed, monitor=True) as catcher:
            frame, _, captured_mounted = prepare_station_capture(mover, frame, station, catcher, None, False)
            if captured_mounted:
                return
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
        self.previous_point = None
        self.previous_dynamic = False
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
        self.radar = SpecialRoutes()
        self.seen_specials = {
            (int(world), int(obj)): tuple(detail) if detail else None
            for world, rows in (special or {}).get("seen", {}).items() for obj, detail in rows.items()
        }
        self.egg_collector = None
        if config.get("egg_types"):
            import chests, eggs
            self.egg_types = eggs.validate(config["egg_types"])
            feed = resources.enter_context(eggs.EggFeed())
            self.egg_collector = chests.Collector(feed, True, log, plan=rotation.load())
        self.collector = None
        if config.get("chests"):
            import chests

            feed = resources.enter_context(chests.ChestFeed())
            self.collector = chests.Collector(feed, True, log, plan=rotation.load(), task_ids=TASK_RULE_IDS)
        self.last_refresh = None
        self.candidates = []
        self.paths = {}
        self.assignments = {}
        self.pickup_before, self.pickup_side = {}, {}
        self.pickup_runs_enabled = bool(config.get("pickup_runs"))
        self.signature = None
        log(f"混合扫荡 · 途经距离 {config['radius']} 米")

    def pending_chain(self, segment, f):
        """Clearing the host station must not cancel its unfinished insertions."""
        chains = self.config.get("chains", {})
        for host in segment:
            spec = chains.get(str(host.line)) or chains.get(host.line)
            if not spec:
                continue
            for steps in (spec["before"], spec["after"], *(links for _, links in spec["departures"])):
                for ident, _ in steps:
                    if ident == host.line or (host.world, "奇波扫荡", ident) in self.attempted:
                        continue
                    row = self.by_line.get(ident)
                    if row is None:
                        continue
                    stop = self.regular_stop(row, f)
                    if stop and station_status(stop.point, local_only=True)(f) is not False:
                        return True
        return False

    def order_pickups(self, world, legs, nodes, prefix):
        from mixed_sweep import pickup_order
        runs = self.config.get("pickup_runs", {}).get(str(world), ())
        ordered, self.pickup_before, self.pickup_side = pickup_order(legs, nodes, runs, prefix)
        return ordered

    def between_pickups(self, driver, frame, ident):
        """Visit scheduled side runs before the next transfer, including the last suffix."""
        moved = False
        for pad, tags in self.pickup_side.pop(ident, ()):
            if frame.world != self.path_world or frame.in_battle is not False:
                break
            for tag in tags:
                if frame.world != self.path_world or frame.in_battle is not False:
                    break
                stop = next((s for s in self.available(frame) if task_paths.tag(s) == tag), None)
                if not stop or stop.key in self.attempted:
                    continue
                driver.deadline = time.monotonic() + 180
                if pad:
                    driver.transfer(stop.point, frame, pad)
                    pad = None
                    frame = driver.wait(lambda v: v.world == self.path_world and v.mode == "play"
                                        and v.mount >= 0 and v.groups_ready)
                    moved = True
                    stop = next((s for s in self.available(frame) if task_paths.tag(s) == tag), None)
                    if not stop or frame.in_battle is not False:
                        continue
                self.attempted.add(stop.key)
                frame = self.insert(driver, frame, stop, True)
                moved = True
        return moved

    def bind(self, world, paths, bases=None):
        self.paths = paths
        if not bases or not any(base.startswith((f"{world}:c", f"{world}:e")) for base in bases.values()):
            self.pickup_before, self.pickup_side = {}, {}
        self.boss_line = None
        self.after_boss = ()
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
            if self.pickup_before:
                live = {task_paths.tag(s): s for s in self.candidates}
                self.assignments = {}
                for line, tags in self.pickup_before.items():
                    batch = [live[tag] for tag in tags if tag in live]
                    if batch and line in self.paths:
                        self.assignments[line] = [(0, batch)]
                return
            paths = {key: path for key, path in self.paths.items() if key not in self.chains}
            candidates = [s for s in self.candidates if s.kind != "奇波扫荡" or s.ident not in self.reserved]
            self.assignments = task_paths.assign(paths, candidates, self.config["radius"],
                                                 self.bases, self.config.get("pins"))
            if self.boss_line in paths and not self.config.get("pins"):
                line = self.boss_line
                self.assignments[line], self.after_boss = boss_pickups(
                    paths[line], self.assignments.get(line, ()), self.config["radius"])

    def continue_after_boss(self, driver, frame, goal):
        """Only after confirmed quota consumption and the post-combat home check."""
        if goal.line != getattr(self, "boss_line", None) or frame.world != goal.world:
            return
        for planned in self.after_boss:
            if frame.in_battle is not False or frame.world != goal.world:
                break
            if planned.key in self.attempted:
                continue
            stop = next((s for s in self.available(frame) if s.key == planned.key), None)
            if not stop or stop.point.dist(goal) > self.config["radius"]:
                continue
            self.attempted.add(stop.key)
            log(f"混合扫荡 · 从 {goal.name} 继续前往 {stop.point.name}")
            frame = self.insert(driver, frame, stop, True)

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
        if (groups.policy.blocked(station) or outside_window(station, frame)
                or inactive_station(station, frame)
                or (station.object_id in frame.completed_groups and not live_member(station, frame))):
            return None
        # Keep the planned line even when the live group's composition changes.
        return Stop("奇波扫荡", station, area.line, form, True, groups.policy.include)

    def chain_links(self, steps, f, primary=None):
        self.last_refresh = None
        self.plan(f)
        available = {task_paths.tag(s): s for s in self.candidates}
        protected = {s.point.object_id for s in self.candidates if s.kind == "特殊奇波捕捉"}
        if primary:
            available[task_paths.tag(primary)] = primary
        start = XYZ(f.x, f.y, f.z)
        for ident, key in steps:
            tag = key.rsplit(">", 1)[-1] if ">" in key else f"k{ident}"
            stop = available.get(tag)
            if stop is None and tag.startswith("k") and (row := self.by_line.get(ident)) and row[0].object_id not in protected:
                # A whole chain may have been planned hundreds of metres
                # away. A missing/cached mask there cannot cancel its stops.
                candidate = self.regular_stop(row, f)
                if candidate:
                    point = candidate.point
                    if not (local_station(point, f) and site_count(point, f) == 0
                            and f.scanned and not any(slot_of(p) in f.foes.values() for p in point.sites)):
                        stop = candidate
                        log(f"混合扫荡 · #{point.object_id} 出发时未确认清空，保留到站复核")
            if not stop or (stop is not primary and stop.key in self.attempted):
                continue
            yield task_paths.Link(key, stop, [start, stop.point], None, True, True)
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
        if not driver.capture_only:
            # The extension still belongs to the same combat sweep.
            # Aggro left by an insertion must not turn the next flight
            # into a route-only test and replay the complete transfer leg.
            mover.battle_check = partial(finish_combat,driver,rotation.load(),
                                         catch_rules.active(capture_settings()),self.completed)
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
        """Run planned insertions before the caller starts its own fixed leg."""
        if line not in self.paths or f.world != self.path_world:
            return f, None
        if self.cards and primary.kind != "一键扫图" and (line in self.chains or self.pickup_runs_enabled):
            # The editor froze these runs before this landing's radar was available.
            updated = self.insert_specials(mover.d, f, primary.point)
            if updated is not f:
                mover.departure = False
                f = updated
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

    def insert_specials(self, driver, frame, goal):
        """Use the measured departure, including a scan with no onward flight."""
        if (not self.cards or frame.world != goal.world or frame.mode != "play"
                or frame.in_battle is not False or frame.capture_active or not frame.groups_ready):
            return frame
        self.last_refresh = None
        self.plan(frame)
        rare = [s for s in self.candidates if s.kind == "特殊奇波捕捉" and s.key not in self.attempted]
        start = XYZ(frame.x, frame.y, frame.z)
        batch = connections({0: [start, goal]}, rare, self.config["radius"], air_only={0})
        for _, stops in batch.get(0, ()):
            for stop in stops:
                if frame.in_battle is not False or frame.world != goal.world or frame.capture_active:
                    return frame
                self.attempted.add(stop.key)
                frame = self.insert(driver, frame, stop, stop.avoid)
                self.last_refresh = None
        return frame

    def empty_before_departure(self, stop, f):
        """A previous fight may have cleared the next nearby insertion too."""
        if (stop.kind != "奇波扫荡" or f.mode != "play" or f.world != stop.point.world
                or not f.groups_ready or not f.scanned or boss_site(stop.point)):
            return False
        row = self.by_line.get(stop.ident)
        current = self.regular_stop(row, f) if row else stop
        if current is None:
            return False
        p = current.point
        if site_count(p, f) != 0:
            return False
        # Even a single actor in a different live variant overrides an old
        # zero mask. A distant cached map entry is insufficient evidence.
        objects = {s.object_id for s in p.sites}
        if any(slot[0] in objects for slot in f.foes.values()):
            return False
        return local_station(p, f) or (cached_station(p, f) and p.dist(f) <= 12
                                       and p.y is not None and abs(p.y-f.y) <= 6)

    def fly_links(self, mover, f, links, primary, avoid):
        edits = self.config.get("edits", {})
        mover.capture_check = getattr(mover.capture_check, "original", None)
        for link in links:
            # The collector flies to the live chest, then verifies the exact prompt.
            if (link.stop.kind == "奇波蛋扫荡"
                    or link.stop.kind == "野生宝箱" and getattr(f, "foot_sweep", False) is True):
                if link.stop is primary:
                    return f, None
                if link.stop.key not in self.attempted:
                    self.attempted.add(link.stop.key)
                    f = self.insert(mover.d, f, link.stop, avoid or link.stop.avoid)
                    mover.departure = False
                continue
            fixed = link.stop.kind in ("奇波扫荡", "特殊奇波捕捉", "BOSS 扫荡")
            if fixed and link.stop is primary:
                return f, None
            # The generator can still hold the first frame of a long chain.
            # Recheck the actual post-combat frame before moving or opening M.
            if (link.stop is not primary and link.stop.kind == "奇波扫荡"
                    and link.stop.key not in self.attempted and not f.scanned
                    and f.groups_ready and f.world == link.stop.point.world
                    and link.stop.point.dist(f) <= 12 and site_count(link.stop.point, f) == 0):
                # The actor scan is published only on every third pose.
                # Never delay a live destination or infer a kill on timeout.
                try:
                    f = mover.d.wait(lambda v: v.mode == "play" and v.mount >= 0
                                     and v.scanned and v.groups_ready, after=f.seq,
                                     timeout=.45, timeout_error=TimeoutError)
                except TimeoutError:
                    pass
            if (link.stop is not primary and link.stop.key not in self.attempted
                    and self.empty_before_departure(link.stop, f)):
                log(f"混合扫荡 · #{link.stop.point.object_id} 出发前已无目标，跳过本次绕行")
                self.attempted.add(link.stop.key)
                continue
            if link.stop.key in self.attempted:
                continue
            if fixed:
                stop = link.stop
                approach = Travel(mover.d, log, transit=True)
                approach.spot = stop.point
                approach.sweep_leg = True
                approach.cache_route = path_cache.fixed_stop(stop)
                approach.cache_origin = getattr(link, "node", None) or getattr(mover, "cache_origin", None)
                approach.battle_check = mover.battle_check
                approach.zones = zones_for(f.world, stop.point.pet if stop.include_boss else None)
                if stop.kind == "奇波扫荡":
                    row = self.by_line.get(stop.ident)
                    def resolve(frame):
                        current = self.regular_stop(row, frame) if row else stop
                        return current.point if current else None
                    approach.station_state = station_status(stop.point, resolve, local_only=True)
                    approach.keep_for_capture = may_capture_mounted(
                        stop.point, catch_rules.for_station(capture_settings(), stop.point)
                    )
                elif stop.kind == "特殊奇波捕捉":
                    approach.walk_state = station_status(stop.point)
                    approach.keep_for_capture = not boss_site(stop.point)
                elif stop.kind == "BOSS 扫荡":
                    approach.station_state = station_status(stop.point, local_only=True)
                approach.run()
                f = mover.d.wait(lambda v: v.mode == "play" and v.mount >= 0 and v.in_battle is not None)
                mover.departure = False
                self.attempted.add(stop.key)
                if approach.flown_past is True:
                    continue
                if f.in_battle is False or (stop.kind in ("奇波扫荡", "BOSS 扫荡") and f.in_battle is True):
                    if not (stop.kind == "奇波扫荡" and getattr(mover.d, "capture_only", False)
                            and station_rare(stop.point, f)):
                        mover.d.departing = False
                        f = self.insert(mover.d, f, stop, avoid or stop.avoid)
                continue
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
            if link.stop.kind == "野生宝箱":
                import chests
                approach = chests.ChestTravel(mover.d, log, transit=True)
                box = link.stop.data
                stop_at = terrain_routes.hover_stops(f.world).get(terrain_routes.position(box))
                if stop_at and stop_at.distance(samples[-1]) >= .02:
                    stop_at = None
                approach.pickup = self.collector.pickup_input(box, box.id, stop=stop_at)
            else:
                approach = UtilityTravel(mover.d, log, transit=True)
            approach.sweep_leg = mover.sweep_leg
            stop = link.stop
            approach.spot = stop.point
            approach.drawing = drawing
            approach.auto_terrain = automatic or (stop.kind == "野生宝箱" and not edited)
            approach.rejoin_route = joining
            approach.strict = mover.strict
            approach.strict_height = mover.strict_height
            approach.departure, approach.zones = mover.departure, zones
            approach.battle_check = mover.battle_check
            approach.run(flight)
            mover.departure = False
            f = mover.d.wait(lambda v: v.mode == "play" and v.mount >= 0)
            self.attempted.add(stop.key)
            if not approach.flown_past and f.in_battle is False:
                mover.d.departing = False
                f = self.insert(mover.d, f, stop, avoid or stop.avoid)
        return f, None

    def mark_scan(self, world, node):
        self.scanned.add((world, node))
        sharing.write_json(self.scan_file, {"round": self.config["round"], "nodes": sorted(self.scanned)})

    def available(self, f):
        if self.egg_collector:
            import chests, eggs
            sample = self.egg_collector.feed.sample(f)
            if sample:
                for egg in eggs.selected(sample.active, self.egg_types).values():
                    if egg.world == f.world and not chests.in_boss_zone(egg):
                        yield Stop("奇波蛋扫荡", egg.point, egg.id, egg, True)
        if self.collector:
            sample = self.collector.feed.sample(f)
            if sample:
                history = self.collector.daily.read()
                for box in sample.active.values():
                    if (box.world, box.id) not in history:
                        yield Stop("野生宝箱", box.point, box.id, box, self.collector.avoid)
        if not f.groups_ready:
            return
        if types := self.config.get("boss_types"):
            import boss_sweep
            for boss in boss_sweep.selected(f.world, types):
                data = boss_sweep.quota(boss, f)
                if data and data[0] > 0 and data[1]:
                    spot = boss_sweep.site(boss)
                    yield Stop("BOSS 扫荡", spot, spot.line, boss, True, True)
        rare_objects = set()
        if self.cards:
            special = self.config["special"]
            routes = special["routes"][str(f.world)]
            if f.world not in self.radar.hints:
                saved = special.get("markers", {}).get(str(f.world), {})
                self.radar.hints[f.world] = {int(obj): data for obj, data in saved.items()}
            self.radar.observe(f)
            hints = self.radar.hints.get(f.world, {})
            for plan, _, station in special_stations(f.world, routes, self.catalog, f, set(), hints):
                if boss_site(station) and not self.cards.catch_boss:
                    continue
                key = (f.world, station.object_id)
                detail = hints.get(station.object_id)
                if key in self.seen_specials and (not detail or tuple(detail) == self.seen_specials[key]):
                    continue
                # Radar is enough to visit. Only encounter() can authorize a throw.
                rare_objects.add(station.object_id)
                yield Stop("特殊奇波捕捉", station, station.object_id, None, True, plan.get("include_boss", False))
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
        mover = UtilityTravel(driver, log, transit=True)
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
        visit = None
        if stop.kind == "BOSS 扫荡":
            import boss_sweep
            data = boss_sweep.quota(stop.data, f)
            if not data or not data[0] or not data[1]:
                return f
            visit = boss_sweep.Visit(stop.data, data[0])
        driver.spot = point
        driver.pet = point.pet if visit else stop.data if stop.kind == "奇波扫荡" else None
        driver.capture_only = stop.kind == "特殊奇波捕捉"
        driver.deadline = started + 180
        travel = RouteCapture(Policy(avoid=avoid), self.completed)
        log(f"混合扫荡 · 插入{stop.kind} · {point.title} · 距离 {point.dist(f):.1f} 米")
        try:
            try:
                if stop.kind == "一键扫图":
                    scan_maps(driver, daily=self.config["scan"] == "daily", only=(f.world, stop.ident))
                elif stop.kind == "奇波蛋扫荡":
                    self.pickup_egg(driver, stop.data)
                elif stop.kind == "野生宝箱":
                    self.pickup(driver, f, stop.data, avoid)
                else:
                    self.encounter(driver, f, stop, travel, avoid)
                    if visit:
                        if not boss_sweep.confirm(driver, visit, visit.left):
                            log(f"混合扫荡 · {point.name} 次数未确认，保留 BOSS 任务复核")
            except (CaptureTimeout, MissingCaptureSample, RetrySegment, MountUnavailable, SiteUnknown) as exc:
                log(f"混合扫荡 · {exc}，保留原任务复核")
            if visit:
                boss_sweep.home_after_boss(driver, visit.boss)
            driver.spot = saved["spot"]
            driver.pet = saved["pet"]
            driver.capture_only = saved["capture_only"]
            current = driver.wait(lambda v: v.mode == "play" and v.mount >= 0)
            # Egg pickups check only after a confirmed receipt, never on a skipped insertion.
            if not visit and stop.kind not in ("一键扫图", "奇波蛋扫荡") and current.in_battle is False:
                current = home_idle.checkpoint(driver, f"混合扫荡 · {stop.kind}结束") or current
            log("混合扫荡 · 继续原路线")
            self.previous_dynamic = not path_cache.fixed_stop(stop)
            return current
        finally:
            for key, value in saved.items():
                setattr(driver, key, value)
            driver.deadline += time.monotonic() - started

    def pickup_egg(self, driver, egg):
        import eggs
        collector = self.egg_collector
        if not collector or egg.kind not in self.egg_types:
            return
        driver.mount_mode = collector.plan.mount_mode
        f, sample = eggs.snapshot(driver, collector.feed)
        if f.world != egg.world or sample.active.get(egg.id) != egg:
            return
        mover = collector.mover(driver)
        try:
            eggs.approach(mover, collector.feed, egg, egg.id, f, sample)
        finally:
            mover.keys()
        eggs.after_pickup(driver, egg.id)

    def pickup(self, driver, f, box, avoid):
        import chests

        if box.kind not in chests.TARGET_KINDS:
            return

        collector = self.collector
        driver.mount_mode = collector.plan.mount_mode
        mover = collector.mover(driver)
        zones = chests.approach_zones(box.point) if avoid else ()
        try:
            f, sample = collector.snapshot(driver)
            if sample.active.get(box.id) != box or (box.world, box.id) in collector.daily.read():
                return
            box = sample.active[box.id]
            if not chests.in_key_range(box, f):
                mover.pickup = collector.pickup_input(box, collector.number_for(box))
                mover.pickup_feed = collector.feed
                f = mover.fly(f, box.point, zones)
            if collector.collect(mover, f, box, zones, mover.pickup):
                collector.daily.mark(box)
                collector.after_pickup(mover)
        finally:
            mover.keys()

    def verify_stop(self, driver, stop, frame):
        """Rebind after flight and let the actor and group scans catch up to each other."""
        row = self.by_line.get(stop.ident) if stop.kind == "奇波扫荡" else None
        station = stop.point
        scans = set()
        absent = AbsentScans()

        def ready(f):
            nonlocal station
            if f.mode != "play" or f.mount < 0 or not f.groups_ready or f.in_battle is not False:
                absent.scans.clear()
            if f.mode != "play" or f.mount < 0 or not f.groups_ready or not f.scanned:
                return False
            if row:
                current = self.regular_stop(row, f)
                if current is None:
                    station = None
                    return True
                station = at_landing(current.point, stop.point)
                absent.observe(current.point, f)
            count = site_count(station, f)
            if live_member(station, f):
                return bool(count)
            if count == 0 and local_station(station, f):
                return True
            scans.add(f.seq)
            if len(scans) < 3 or not f.refreshed_after(frame.seq):
                return False
            # A stale positive cache can outlive the actors killed next
            # door. Finish the visit without recording a kill. Still wait
            # for a loaded positive group or an unresolved local variant.
            return count == 0 or len(absent.scans) >= 3 or (count and cached_station(station, f)
                                  and station.dist(f) <= 12 and station.y is not None
                                  and abs(station.y-f.y) <= 6
                                  and not any(slot_of(p) in f.foes.values() for p in station.sites))

        if not ready(frame):
            try:
                frame = driver.wait(ready, after=frame.seq, timeout=2.4, timeout_error=SiteUnknown)
            except SiteUnknown:
                log(f"混合扫荡 · #{stop.point.object_id} 现场未确认目标，保留未清理状态")
                return None
        if station is None or not site_count(station, frame) or not live_member(station, frame):
            if station is not None and row:
                absent.ignore(station, self.catalog, driver.sweep_progress)
            log(f"混合扫荡 · #{stop.point.object_id} 到站复核未见可扫荡成员")
            return None
        if station.group_id != stop.point.group_id:
            log(f"混合扫荡 · #{station.object_id} 按现场分组 #{station.group_id} 接敌")
        return station, frame

    def catch_special(self, driver, f, stop, travel, avoid):
        driver.mount_mode = (rotation.load_book().current or rotation.DEFAULT).mount_mode
        arrived = (inside_kibo(f, stop.point) if f.mounted and not boss_site(stop.point)
                   else sweep_distance(f, stop.point) <= 4)
        if not arrived:
            travel.move(driver, f, stop.point, keep_for_capture=True)
        def confirmed(v):
            if (v.world != stop.point.world or v.mode != "play" or not v.groups_ready
                    or not v.scanned or v.mount < 0):
                return None
            if not stop.point.conditional:
                return stop.point if station_rare(stop.point, v) else None
            routes = self.config["special"]["routes"][str(stop.point.world)]
            return confirmed_special(stop.point, v, routes, self.catalog)

        try:
            current = driver.wait(confirmed, after=f.seq, timeout=3, timeout_error=SiteUnknown)
        except SiteUnknown:
            log(f"到站复核 · #{stop.point.object_id} 未确认特殊奇波，跳过投卡")
            return
        station = confirmed(current)
        if not station or not site_count(station, current):
            return
        driver.spot = station
        if current.mounted and not boss_site(station):
            mover = Travel(driver, log, transit=True)
            try:
                with Catcher(driver, self.cards, log, completed=self.completed, monitor=True) as catcher:
                    _, _, caught = prepare_station_capture(mover, current, station, catcher, None, False)
                    if caught:
                        return
            finally:
                mover.keys()
        capture_station(driver, station, self.cards, self.completed, avoid_boss=avoid)

    def encounter(self, driver, f, stop, travel, avoid):
        if driver.capture_only:
            return self.catch_special(driver, f, stop, travel, avoid)
        station = stop.point
        plan = rotation.load()
        driver.mount_mode = plan.mount_mode
        options = catch_rules.for_station(capture_settings(), station)
        battle = partial(finish_combat, driver, plan, options, self.completed)
        if rotation.blocker(f, plan):
            return
        # An insertion can run outside a regular sweep (e.g. along a chest leg).
        # Use the full sweep roster when available, otherwise the mixed task list.
        roster = self.targets if (getattr(options, "local_keys", ()) and stop.kind == "奇波扫荡"
                                  and not isinstance(driver.sweep_progress, SweepProgress)) else None
        make_handler = partial(Catcher, driver, options, log, completed=self.completed,
                               monitor=True, task_targets=roster)
        handler = make_handler() if options else None
        combat_station = not (
            boss_site(station) or (handler and f.mounted and handler.needs_feed(f))
        )
        if f.mounted or sweep_distance(f, station) > ENGAGE_RADIUS:
            travel.move(driver, f, station, battle_check=battle, keep_for_capture=may_capture_mounted(station, options),
                        combat_radius=OPENING_RANGE if combat_station else 0)
        f = driver.wait(lambda v: v.mode == "play" and v.groups_ready and v.scanned and v.mount >= 0)
        verified = self.verify_stop(driver, stop, f)
        if not verified:
            return
        station, f = verified
        if station != driver.spot:
            driver.spot = station
            if options:
                handler = make_handler()
        mover = Travel(driver, log, transit=True)
        try:
            with (handler or nullcontext()) as catcher:
                if f.mounted and not boss_site(station):
                    f, _, captured_mounted = prepare_station_capture(
                        mover, f, station, catcher, plan, boss=False
                    )
                    if captured_mounted:
                        return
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
            # A daily boss disappears from the live list as soon as it dies.
            # The insertion still owns quota confirmation and combat cleanup.
            if cleared and stop.kind == "BOSS 扫荡":
                return
            f = driver.wait(lambda v: v.mode == "play" and v.mount >= 0)
            if cleared and not boss_site(station):
                driver.cleared_launch = station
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
    def ordered_nodes(world):
        nodes = transfer_nodes(world).values()
        return sorted(nodes, key=lambda n: map_key(Spot(world, 0, n.name, "扫图", n.id, n.x, n.y, n.z))) if mixed else scan_order(nodes)

    stops = [(w, n) for w in worlds for n in ordered_nodes(w)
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
        observe_specials(driver, frame)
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
            if mixed.cards:
                frame = mixed.insert_specials(driver, frame, driver.spot)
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
        hints = {int(k): v for k, v in task.get("markers", {}).get(str(world), {}).items()}
        only = set(hints) if task.get("only_new") else None
        if only is not None and not only:
            continue
        driver.deadline = time.monotonic() + 180
        log(f"特殊奇波捕捉 · {WORLDS[world]}")
        count, caught = capture_world(driver, world, task["routes"][str(world)], catalog, options,
                                      hints=hints, only=only)
        visits += count
        catches += caught
        log(f"{WORLDS[world]} · 到访 {count} 处 · 确认捕获 {caught} 只")
    driver.finish_summary = f"全部地图特殊奇波捕捉结束 · 到访 {visits} 处 · 确认捕获 {catches} 只"
    log(driver.finish_summary)
    if not visits:
        return EMPTY_SWEEP


def station_rare(station, frame):
    """Only a matching living slot or its local actor can authorize capture."""
    if frame.world != station.world:
        return False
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


def capture_world(driver, world, routes, catalog, options, *, hints=None, only=None):
    # Map object IDs can repeat in another world. Reset both sets on entry.
    visited, completed = set(), set()
    landed = None

    def next_station(frame, hints):
        choices = special_stations(world, routes, catalog, frame, visited, hints)
        if only is not None:
            choices = (entry for entry in choices if entry[2].object_id in only)
        if getattr(getattr(driver, "mixed", None), "enabled", False) is True:
            return min(choices, key=lambda entry: map_key(entry[2]), default=None)
        return next(choices, None)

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
            destination = next_station(preview, hints)
            if destination:
                first, index, _ = destination
                start, landed = capture_leg(first, index)
        driver.spot = target(first["sweep"][start], catalog)
        frame = driver.transfer(driver.spot, frame, landed)
    frame = fresh(frame)
    previous_line = None
    while True:
        radar = getattr(driver, "special_routes", None)
        if isinstance(radar, SpecialRoutes):
            hints = (hints or {}) | radar.hints.get(world, {})
        hints = special_hints(hints or {}, frame)
        choice = next_station(frame, hints)
        if not choice:
            break
        plan, index, station = choice
        if boss_site(station) and not options.catch_boss:
            visited.add(station.object_id)
            continue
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
            if confirmed := confirmed_special(station, frame, routes, catalog):
                try:
                    target_station = located(confirmed, frame)
                    if isinstance(arrival, Spot):
                        target_station = at_landing(target_station, arrival)
                    capture_station(driver, target_station, options, completed,
                                    avoid_boss=args.get("avoid_boss", False))
                except CaptureTimeout as exc:
                    driver.release_inputs()
                    log(f"特殊奇波 · {exc}，跳过本站")
                except MissingCaptureSample as exc:
                    driver.release_inputs()
                    ignore_missing(exc, catalog, frame)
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
        wait_data(driver,
            lambda f: (
                f.mode == "play" and f.top_page == "pageMainCity"
                and f.world in WORLDS and f.scene in (0, f.world)
                and f.seq % 12 == 1 and f.groups_ready and bool(f.groups)
            ),
            timeout=15,
            message="结束暂停后未收到新的奇波刷新数据", log=log,
            any_world=True,
        )
        log("游戏已恢复，已重新读取奇波刷新数据")


if __name__ == "__main__":
    background.enabled = "--background" in sys.argv
    ctypes.windll.user32.SetProcessDpiAwarenessContext(-4)
    try:
        if "--scheduled" in sys.argv and "--capture-rules" in sys.argv:
            TASK_RULE_IDS = task_payload("--capture-rules", "rules")
            if not catch_rules.valid_ids(TASK_RULE_IDS):
                raise ValueError("任务捕捉规则编号无效")
            capture_settings()
            log(f"定时任务 · 已应用 {len(TASK_RULE_IDS)} 条局部捕捉规则，仅对任务目标优先生效")
        if "--tricks" in sys.argv:
            import trick_run

            trick_run.run(Driver(None), log)
        elif "--idle-pause" in sys.argv or "--idle-home" in sys.argv:
            from home_idle import run

            run(pause_worker(), "--idle-home" in sys.argv, log)
        elif "--pause" in sys.argv:
            with sweep_session(pause_worker(), pause_only=True, scheduled="--scheduled" in sys.argv):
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
        elif "--boss-sweep" in sys.argv:
            import boss_sweep

            types = boss_sweep.validate(sys.argv[sys.argv.index("--boss-sweep") + 1].split(","))
            driver = Driver(None)
            scheduled = "--scheduled" in sys.argv
            with sweep_session(driver, scheduled=scheduled, home=True):
                cleared = boss_sweep.execute(driver, types, log)
            if not cleared and scheduled:
                sys.exit(EMPTY_SWEEP)
        elif "--eggs" in sys.argv:
            import eggs

            token, kinds = sys.argv[sys.argv.index("--eggs")+1:][:2]
            driver = Driver(None)
            scheduled = "--scheduled" in sys.argv
            if scheduled != (token == "scheduled"):
                raise ValueError("奇波蛋任务启动参数不一致")
            with sweep_session(driver, scheduled=scheduled, home=True):
                if not scheduled:
                    driver.focus_game()
                count = eggs.execute(driver, token, kinds.split(","), log)
            if scheduled and not count:
                sys.exit(EMPTY_SWEEP)
        elif "--chests" in sys.argv:
            import chests

            driver = Driver(None)
            scheduled = "--scheduled" in sys.argv
            test_path = "--test-path" in sys.argv
            with sweep_session(driver, scheduled=scheduled, home=not test_path):
                token = sys.argv[sys.argv.index("--chests") + 1]
                if scheduled and token == "scheduled":
                    with chests.ChestFeed() as feed:
                        chests.execute(driver, feed.file.stem, True, log, task_ids=TASK_RULE_IDS)
                else:
                    driver.focus_game()
                    chests.execute(driver, token, True, log, test_path=test_path, task_ids=TASK_RULE_IDS)
        elif "--sweep" in sys.argv:
            lines = [int(v) for v in sys.argv[sys.argv.index("--sweep") + 1].split(",")]
            # Dynamic daily bosses must be bound before resolving even the first line.
            read()
            try:
                first = target(lines[0])
            except KeyError as exc:
                raise ValueError("首站已刷新，请重新选择当前地图的奇波路线") from exc
            driver = Driver(first)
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
                    avoid_boss=True,
                    include_boss="--exclude-boss" not in sys.argv,
                    shared=json.loads(sys.argv[sys.argv.index("--shared") + 1])
                    if "--shared" in sys.argv
                    else None,
                )
            if result == EMPTY_SWEEP and "--scheduled" in sys.argv:
                sys.exit(EMPTY_SWEEP)
        else:
            raise ValueError("请选择扫荡路径或测试战斗方案")
    except PausedStep as exc:
        log(f"保留待处理 · {exc}")
        sys.exit(DEFERRED_SWEEP)
    except (OSError, ValueError, RuntimeError, LookupError, pywintypes.error) as exc:
        log(f"停止 · {stop_message(exc)}")
        sys.exit(1)
    except (ImportError, ArithmeticError, TypeError) as exc:
        log(f"停止 · {type(exc).__name__}  {stop_message(exc)}")
        sys.exit(1)
