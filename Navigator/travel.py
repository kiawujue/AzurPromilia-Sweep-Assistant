"""Short range position feedback for an optional last leg. No game writes."""

import math
import time
import water
from collections import deque
from dataclasses import replace

import win32api
import background
import win32con as vk

from aiming import active_attacker
from following import (
    FLIGHT_HEIGHT, MOUNT_DISTANCE, PLUNGE_HEIGHT, PLUNGE_RADIUS, XYZ, Path, floor_limited, mix, vertical_runs,
)
from userdata import DEFAULT_STRICT_HEIGHT, read_strict_height
from model import Spot, alive, site_count, status_for


class SpawnGone(RuntimeError):
    pass


class CombatStalled(RuntimeError):
    """No verified way to finish an encounter before resuming travel."""


class RetrySegment(RuntimeError):
    """Release local controls and let the sweep replay from its planned transfer."""


class OpenerFailed(RuntimeError):
    """Return to a transfer point before attempting another departure."""


class DailyReplay(Exception):
    """Restart a route after the 04:00 popup without spending a terrain retry."""


class WalkWatch:
    """Measure player displacement, independent of camera yaw and enemy movement."""

    def __init__(self):
        self.anchor = None

    def check(self, frame, now, walking, *, chasing=False):
        if not walking or frame.mount != 0 or frame.grounded is False:
            self.anchor = None
            return False
        if (
            self.anchor is None
            or now - self.last > 0.8
            or math.hypot(frame.x - self.anchor[0], frame.z - self.anchor[1]) >= (0.35 if chasing else 0.7)
            or abs(frame.y - self.anchor[2]) >= (0.5 if chasing else 1.2)
        ):
            self.anchor = (frame.x, frame.z, frame.y)
            self.since = self.last = now
            self.seq = frame.seq
            return False
        if frame.seq == self.seq:
            return False
        self.seq, self.last = frame.seq, now
        if now - self.since >= (1.8 if chasing else WALK_STALL):
            self.anchor = None
            return True
        return False


MOUNT_HOLD_SECONDS = 3.0
WALK_STALL = 0.75
REJOIN_RADIUS = 3.0
JUMP_PRESS = 0.035
JUMP_INTERVAL = 0.09
OBSTACLE_LIMIT = 12.0
MOUNT_RETRY_DELAY = 1.0
MOUNT_RETRIES = 1
TAKEOFF_CLEARANCE = 6.0
TRANSFER_LIFT = 3.0
PLUNGE_DELAY = 0.85  # Seconds from T key-down, including the dismount acknowledgement.
XZ_WINDOW = 0.20
RISE_STALL = 0.8
RISE_STEP = 0.4

DIRECTIONS = ("W", "WD", "D", "SD", "S", "SA", "A", "WA")
MOVE_DIRECTIONS = frozenset(map(ord, "WASD"))


def short_ground_leg(frame, targets):
    """Check the route from the live position, including mandatory bends."""
    prev = frame
    distance = 0.0
    for point in targets:
        distance += math.hypot(point.x - prev.x, point.z - prev.z)
        if distance > MOUNT_DISTANCE or abs(point.y - frame.y) > FLIGHT_HEIGHT:
            return False
        prev = point
    return True


def transfer_needs_lift(frame, goal, route):
    from safe_route import departure_targets

    if frame.mounted:
        return True
    targets = departure_targets(route, frame) if route else [goal]
    return not frame.in_battle and not short_ground_leg(frame, targets)


def moved_along(f, keys, x, z):
    """Signed XZ displacement along the camera-relative walking direction."""
    fx, _, fz = f.forward or (0, 0, 0)
    front = (ord("W") in keys) - (ord("S") in keys)
    side = (ord("D") in keys) - (ord("A") in keys)
    dx, dz = front * fx + side * fz, front * fz - side * fx
    length = math.hypot(dx, dz)
    return ((f.x - x) * dx + (f.z - z) * dz) / length if length >= 0.1 else 0


def require_flight(frame):
    if frame.mount > 0 and frame.mount != 6:
        raise RuntimeError(f"坐骑状态为 {frame.mount}，请使用全程飞行类坐骑（状态 6）")
    return frame


def jump_past_obstacle(frame, direction, tap_space, advance, log, rescue=None, *, return_goal=None):
    """Keep walking through two short taps and confirm progress beyond the wall."""
    x, y, z = frame.x, frame.y, frame.z
    if not direction:
        raise RetrySegment("没有可安全步行的方向，停止原地等待")
    log(f"步行受阻，保持方向二段跳 · X {x:.1f} Y {y:.1f} Z {z:.1f}")
    tap_space()
    frame, walking = advance(frame, JUMP_INTERVAL)
    if not walking:
        return frame
    tap_space()
    for sample in range(22):
        frame, walking = advance(frame, 0.09)
        if not walking:
            return frame
        # The upward part of a jump alone does not mean the wall was cleared.
        if return_goal is not None:
            forward = (math.hypot(x - return_goal.x, z - return_goal.z)
                       - math.hypot(frame.x - return_goal.x, frame.z - return_goal.z))
        else:
            forward = moved_along(frame, direction, x, z)
        if forward >= 0.7 or (return_goal is None and frame.grounded is True and frame.y < y - 1.2):
            log(f"二段跳后已脱离阻挡，继续前进 · 前移 {forward:.1f} 米")
            return frame
        # Allow a longer drop to land before requesting a transfer.
        if sample >= 6 and frame.grounded is not False:
            break
    if rescue and not frame.in_battle and frame.grounded is not False:
        return rescue(frame)
    raise RetrySegment("二段跳后前向位移不足 0.7 米，仍被地形挡住")


def heading(f, goal):
    if not f.forward or math.hypot(f.forward[0], f.forward[2]) < 0.1:
        raise RetrySegment("无法判断相机水平朝向")
    return math.atan2(goal.x - f.x, goal.z - f.z) - math.atan2(f.forward[0], f.forward[2])


def flight_keys(f, goal, keys, *, exact=False, launch_y=None, minimum=None):
    """Compensate camera pitch for the next short leg, then close vertical error."""
    dist = math.hypot(goal.x - f.x, goal.z - f.z)
    # Stop horizontal input before the final vertical correction.
    keys = set(keys) if dist > (1.5 if exact else 3.5) else set()
    x, y, z = f.forward
    along = int(ord("W") in keys) - int(ord("S") in keys)
    projected_rise = along * min(6, dist) * y / max(0.25, math.hypot(x, z))
    clearance = 0 if exact else min(7, dist * 0.18)
    target_y = goal.y + clearance
    if launch_y is not None and not exact and launch_y > goal.y + 5:
        # Clear the takeoff ledge first. Descend only on the final approach.
        target_y = max(target_y, goal.y + (launch_y + 5 - goal.y) * min(1, max(0, (dist - 4) / 36)))
    if minimum is not None:
        # Looking down can lower the mount under W alone.
        target_y = max(target_y, minimum)
    error = target_y - f.y - projected_rise
    if error > 1.6:
        keys.add(vk.VK_SPACE)
    elif error < -1.6 and not f.mount_floor:
        keys.add(vk.VK_CONTROL)
    return keys


def yaw_delta(f, yaw):
    if not f.forward or math.hypot(f.forward[0], f.forward[2]) < 0.1:
        raise RetrySegment("无法判断相机水平朝向")
    return math.degrees(math.remainder(yaw - math.atan2(f.forward[0], f.forward[2]), math.tau))


def recorded_flight(f, goal, keys):
    # Use a short pitch prediction. Avoid adding cruise altitude to the recorded Y.
    dist = math.hypot(goal.x - f.x, goal.z - f.z)
    x, y, z = f.forward
    along = int(ord("W") in keys) - int(ord("S") in keys)
    rise = along * min(1.2, dist) * y / max(0.25, math.hypot(x, z))
    dy = goal.y - f.y
    error = dy - rise
    limit = 0.55
    if dy > 0.8 or (abs(dy) <= 0.8 and error > limit):
        keys.add(vk.VK_SPACE)
    elif (dy < -0.8 or error < -limit) and not f.mount_floor:
        keys.add(vk.VK_CONTROL)
    return keys


def takeoff_path(path, s, altitude):
    """Raise only the departure of the remaining leg, never a saved waypoint."""
    start = path.at(s)
    if s >= path.length or altitude <= start.y:
        return path, s
    tail = getattr(path, "references", path.points)[path.segment(s) + 1 :]
    distance = start.flat(tail[0])
    if distance < 2:
        return path, s  # Vertical section or already at the next bend.
    # Move the guide itself: projecting onto a descending ground line while
    # holding altitude can otherwise pin progress at the takeoff point.
    # Stay clear for up to 8 horizontal metres, rejoin within 30 m or
    # at the next bend, whichever comes first.
    p = mix(start, tail[0], min(8 / distance, 1 / 3))
    points = [XYZ(start.x, altitude, start.z), XYZ(p.x, max(altitude, p.y), p.z)]
    if distance > 30:
        points.append(mix(start, tail[0], 30 / distance))
    return Path(
        points + tail, preserve=path.preserve, cruise=path.cruise, edited=path.edited
    ), 0.0


def nearby(f, spot):
    # Old entities can remain in the client after a teleport.
    return [
        m
        for m in f.monsters.values()
        if m.pet in spot.chain
        and any(p.dist(m) <= 15 and abs(p.y - m.y) <= 6 for p in spot.sites)
        and math.hypot(f.x - m.x, f.z - m.z) < 65
    ]


def toward(f, goal):
    sector = round(heading(f, goal) / (math.pi / 4)) % 8
    return {ord(k) for k in DIRECTIONS[sector]}


def cruise_path(path, minimum, station=0, *, lowered=False):
    """Keep every climb and hold altitude until dismount. Preserve turn anchors."""
    tail = getattr(path, "references", path.points)[path.segment(station) + 1 :]
    start = path.at(station)
    if lowered:
        start = XYZ(start.x, minimum, start.z)
    points, references, indices = [], [], []
    original = [start, *tail]
    for v in original:
        minimum = max(minimum, v.y)
        point = XYZ(v.x, minimum, v.z)
        if points and point == points[-1]:
            references[-1] = v
        else:
            references.append(v)
            points.append(point)
        indices.append(len(points) - 1)
    guide = Path(points, preserve=True, cruise=True, edited=path.edited)
    # Even a perfectly vertical leg collapses to one point at cruise altitude.
    guide.drops = [(indices[a], indices[b]) for a, b in vertical_runs(original)]
    # Keep the real height of each bend even when cruising over a downhill leg.
    guide.references = references
    return guide


class MotionWatch:
    """Measure player displacement, independent of the mount's animation and stats."""

    def __init__(self):
        self.sample = None
        self.attempts = 0
        self.last_rescue = None
        self.clearance = None
        self.clearance_sign = 1
        self.cruise = deque(maxlen=10)
        self.boost_window = False
        self.ride = None
        self.lag_metres = 0.0
        self.lag_seconds = 0.0
        self.horizontal = 0.0
        self.resume_until = 0.0
        self.rise_anchor = None
        self.slow_start = None

    def stalled_vertical(self, f, now, requested, sign=1):
        if not requested or not f.mounted:
            self.rise_anchor = None
        elif (self.rise_anchor is None or self.rise_anchor[2] != sign
              or sign * (f.y - self.rise_anchor[0]) >= RISE_STEP):
            self.rise_anchor = f.y, now, sign
        elif now - self.rise_anchor[1] >= (1.2 if background.enabled else RISE_STALL):
            self.rise_anchor = None
            return True
        elif background.enabled and sign * (f.y - self.rise_anchor[0]) < 0:
            # Count the true turn in pitch without extending the stall deadline.
            self.rise_anchor = f.y, self.rise_anchor[1], sign
        return False

    @property
    def average(self):
        return sum(self.cruise) / len(self.cruise) if self.cruise else 0.0

    @staticmethod
    def elapsed(start, f, seconds):
        # The player position and MOTION timestamp are sampled in the same game frame.
        if (
            start.motion_ms is not None
            and f.motion_ms is not None
            and f.motion_ms > start.motion_ms
        ):
            return (f.motion_ms - start.motion_ms) / 1000
        return seconds

    def slow(self, f, now, *, advancing=False, boosting=False, ride_seq=None):
        ride = (f.mount_entity, ride_seq) if f.mounted else None
        if ride != self.ride:
            self.ride = ride
            self.cruise.clear()
            self.boost_window = False
            self.sample = None
        # Reject the entire position interval if any part overlapped a dash.
        self.boost_window |= boosting
        if now < self.resume_until:
            self.sample = None
            return False
        if (
            self.last_rescue
            and math.hypot(f.x - self.last_rescue.x, f.z - self.last_rescue.z) >= 10
        ):
            self.attempts = 0
            self.last_rescue = None
        if self.sample is None or self.sample[0].mounted != f.mounted:
            self.slow_start = None
            if not f.mounted:
                self.cruise.clear()
            self.lag_metres = self.lag_seconds = 0.0
            self.sample = (f, now)
            return False
        start, since = self.sample
        if f.mounted:
            if not advancing:
                self.slow_start = None
                self.sample = (f, now)
                self.lag_metres = self.lag_seconds = 0.0
                return False
            elapsed = self.elapsed(start, f, now - since)
            if elapsed < XZ_WINDOW - 1e-6:
                return False
            self.sample = (f, now)
            contaminated = self.boost_window
            self.boost_window = boosting
            self.horizontal = math.hypot(f.x - start.x, f.z - start.z) / elapsed
            average = self.average
            # At takeoff the first movement window often contains only
            # the turn from a vertical climb. Verify forward drive first.
            stationary = self.horizontal * elapsed < 0.05
            if not self.cruise and stationary and elapsed < 0.4 and not self.lag_seconds:
                self.lag_seconds = elapsed
                return False
            if background.enabled:
                # Observe the same uninterrupted input across several samples.
                # Brief dips or a slower cruise alone do not imply a collision.
                if stationary or self.horizontal < 1.5:
                    if self.slow_start is None:
                        self.slow_start = start, since
                    anchor, stamp = self.slow_start
                    if math.hypot(f.x - anchor.x, f.z - anchor.z) >= 0.8:
                        self.slow_start = f, now
                        return False
                    return self.elapsed(anchor, f, now - stamp) >= 0.8
                self.slow_start = None
                if self.horizontal < 0.8 * average:
                    return False
            # An actual stop should trigger on the first XZ sample. Normal
            # flight can dip 10-15% for several updates while steering.
            if stationary or self.horizontal <= 0.5 * average:
                return True
            if self.horizontal < 0.8 * average:
                self.lag_seconds += elapsed
                self.lag_metres += (average - self.horizontal) * elapsed
                if self.lag_seconds >= 0.4 and self.lag_metres >= 0.09 * average:
                    return True
                if self.lag_seconds >= 0.8 and self.lag_metres >= 0.045 * average:
                    return True
            else:
                self.lag_metres = self.lag_seconds = 0.0
            # Sample the mount's live horizontal velocity, while testing actual
            # displacement for collisions. Ignore inconsistent speed readouts.
            speed = f.mount_speed
            if speed is None or speed < self.horizontal * 0.5:
                speed = self.horizontal
            if (
                not contaminated
                and elapsed <= 0.45
                and speed > 0
                and abs(speed - self.horizontal) <= 0.30 * speed
                and self.horizontal >= 0.8 * average
            ):
                self.cruise.append(speed)
            return False
        elapsed = now - since
        if elapsed < 1.2:
            return False
        self.sample = (f, now)
        speed = math.hypot(f.x - start.x, f.y - start.y, f.z - start.z) / elapsed
        return speed < 1.0

    def steer(self, f, keys):
        # Do not immediately reverse the escape manoeuvre under a ledge.
        if self.clearance is not None:
            if not f.mounted or math.hypot(f.x - self.clearance.x, f.z - self.clearance.z) >= 5:
                self.clearance = None
            elif keys.intersection(map(ord, "WASD")):
                keys.discard(vk.VK_CONTROL if self.clearance_sign > 0 else vk.VK_SPACE)
        return keys


class ForwardRun:
    """Gate background Shift on recent movement, not just submitted key states."""

    def __init__(self):
        self.start = self.previous = None

    def ready(self, frame, now, direction, held):
        if not background.enabled:
            return True
        w = ord("W")
        if (direction != {w} or frame.mount != 0 or frame.grounded is False
                or frame.walk_enabled is False):
            self.start = self.previous = None
            return False
        previous = self.previous
        self.previous = frame, now
        if not previous or w not in held or previous[0].current != frame.current:
            self.start = frame, now
            return False
        old, stamp = previous
        if frame.seq == old.seq:
            self.previous = previous
            return False
        elapsed = MotionWatch.elapsed(old, frame, now - stamp)
        if (not 0 < elapsed <= 0.3 or now - stamp > 0.35
                or moved_along(frame, direction, old.x, old.z) < 1.5 * elapsed):
            self.start = frame, now
            return False
        first, since = self.start
        return (now - since >= 0.35 and now - background.channel.last_turn >= 0.35
                and moved_along(frame, direction, first.x, first.z) >= 1.0)


class MountUnavailable(RuntimeError):
    """Both summon attempts failed at this location."""


def recovery_node(nodes, f, goal, zones):
    import sweep

    pool = [n for n in nodes.values() if n.id not in sweep.BORDERS]
    alternatives = [n for n in pool if math.hypot(n.x - f.x, n.z - f.z) > 10]
    landing, _ = sweep.best_transfer(alternatives, goal, zones)
    if landing is None:
        landing, _ = sweep.best_transfer(pool, goal, zones)
    if landing is None:
        raise RetrySegment("未找到可用的重试传送点")
    return landing.id


class Travel:
    navigation = None
    zones = ()
    combat_radius = 0.0

    def at_combat_station(self, f, goal, path=None, s=0):
        """Only relax the final approach to a combat station, in the XZ plane."""
        radius = self.combat_radius
        if not self.transit or not radius or self.spot.dist(goal) > 0.1 or self.spot.dist(f) > radius:
            return False
        # A route can pass the station before swinging around an obstacle.
        return path is None or all(
            self.spot.dist(p) <= radius for p in path.points[path.segment(s) + 1:]
        )

    def __init__(self, driver, log, *, transit=False, after_battle=False):
        self.rejoin_route = after_battle
        self.resume_nearest = False
        self.transit = transit
        from userdata import precise_navigation
        self.strict = precise_navigation()
        self.strict_height = read_strict_height() if self.strict else DEFAULT_STRICT_HEIGHT
        self.departure = False
        self.live_start = False
        self.retry_track = None
        self.direct_system_leg = False
        self.capture_check = None
        self.confirm_spawn = None
        self.keep_for_capture = False
        self.battle_check = None
        self.leaving_combat = False
        self.walk_watch = WalkWatch()
        self.d = driver
        self.spot = driver.spot
        self.log = log
        self.held = set()
        self.dashes = []
        self.walk_start = None
        self.forward_run = ForwardRun()
        self.used_forward = False
        self.ride_seq = None
        self.last_boost = -100.0
        self.boost_armed = True
        self.recoveries = []
        self.yaw_gain = 0.1
        self.last_pan_seq = None
        if hasattr(driver, "register"):
            driver.register(self)

    def clear(self):
        self.keys()
        self.walk_watch = WalkWatch()

    def check_walk(self, frame, now):
        if self.walk_watch.check(frame, now, bool(self.held & MOVE_DIRECTIONS)):
            return self.jump_obstacle(frame, self.held & MOVE_DIRECTIONS)
        return None

    def jump_obstacle(self, frame, direction, *, assisted=False, return_goal=None):
        direction = set(direction) & MOVE_DIRECTIONS

        def tap():
            self.keys(direction | {vk.VK_SPACE})
            self.d.pause(JUMP_PRESS)
            self.keys(direction)

        def advance(previous, delay):
            self.d.pause(delay)
            current = require_flight(self.next(previous))
            walking = (
                current.mount == 0 and direction.issubset(self.held)
                and not active_attacker(current, self.spot)
                and current.in_battle == previous.in_battle
                and (return_goal is None or return_goal.flat(current) > REJOIN_RADIUS)
            )
            return current, walking

        def rescue(start):
            self.log("二段跳仍受阻，尝试二段跳后召唤坐骑")
            current = start
            for _ in range(2):
                tap()
                current, walking = advance(current, JUMP_INTERVAL)
                if not walking:
                    break
            if walking:
                self.keys()
                current = self.mount(current, jumped=True)
                if not current.mounted and not current.in_battle:
                    self.d.pause(MOUNT_RETRY_DELAY)
                    current = self.next(current)
            require_flight(current)
            if current.in_battle or active_attacker(current, self.spot):
                return current
            if not current.mounted:
                raise RetrySegment("二段跳后未能召唤坐骑")
            until = time.monotonic() + 2
            while current.mounted and time.monotonic() < until:
                if moved_along(current, direction, start.x, start.z) >= 0.7:
                    self.log("二段跳骑乘后已脱离阻挡")
                    return current
                self.keys(direction | ({vk.VK_SPACE} if current.y < start.y + 5 else set()))
                current = require_flight(self.next(current))
                if current.in_battle:
                    return current
            raise RetrySegment("二段跳骑乘后前向位移不足，仍被地形挡住")

        try:
            self.keys(direction)
            if assisted:
                return rescue(frame)
            return jump_past_obstacle(
                frame, direction, tap, advance, self.log,
                rescue if return_goal is None else None, return_goal=return_goal,
            )
        finally:
            self.keys()
            self.walk_watch = WalkWatch()

    def keys(self, desired=()):
        keys = set(desired)
        if ord("W") in keys:
            self.used_forward = True
        if not MOVE_DIRECTIONS.intersection(keys):
            self.walk_start = None
        if background.enabled:
            if keys - self.held:
                self.d.guard()
            background.channel.replace_keys(self.held, keys)
            self.held = keys
            return
        for code in list(self.held - keys):
            win32api.keybd_event(code, win32api.MapVirtualKey(code, 0), vk.KEYEVENTF_KEYUP, 0)
            self.held.discard(code)
        for code in sorted(keys - self.held, key=lambda k: k == vk.VK_SHIFT):
            self.d.guard()
            win32api.keybd_event(code, win32api.MapVirtualKey(code, 0), 0, 0)
            self.held.add(code)

    def hold(self, key, duration):
        self.keys({key})
        try:
            self.d.pause(duration)
        finally:
            self.keys()

    def next(self, f):
        g = self.d.wait(after=f.seq, timeout=0.85, msg="坐标更新中断，已释放按键")
        if g.mode == "play" and g.mount < 0:
            # The pet handle can briefly disappear during a mount transition.
            self.keys()
            g = self.d.wait(
                lambda a: a.mount >= 0 or a.mode != "play",
                timeout=0.8,
                after=g.seq,
                msg="骑乘状态持续未知",
                timeout_error=RetrySegment,
            )
        if g.mode != "play":
            raise RuntimeError("移动中断，已离开大世界")
        if g.mount < 0 or not g.forward:
            raise RetrySegment("移动中断，骑乘状态或视角不可用")
        if math.hypot(f.x - g.x, f.z - g.z) > 45:
            raise RuntimeError("角色位置突变，已停止")
        if not self.transit and g.groups_ready and self.spot.object_id:
            pet = getattr(self.d, "pet", None)
            if alive(self.spot, g, pet) == 0:
                raise SpawnGone("所选形态已无存活成员，已停止移动")
            if self.spot.conditional and not status_for(self.spot, g):
                raise SpawnGone("条件组已切换或状态失效，已停止移动")
        # Chest combat must be able to dismount even if flight has just ended.
        if g.mounted and self.needs_battle(g):
            return g
        return require_flight(g)

    def mount(self, f, *, jumped=False):
        if f.mount != 0 or f.in_battle:
            return require_flight(f)
        remaining = vars(self.d).get("mount_ready_at", 0) - time.monotonic()
        if remaining > 0:
            self.d.pause(remaining)
        if not jumped and f.mount_controls is False:
            self.keys()
            self.log("等待角色恢复移动和跳跃操作")
            f = self.d.wait(
                lambda g: (
                    g.mode == "play"
                    and g.top_page == "pageMainCity"
                    and (g.mounted or g.in_battle or (g.mount == 0 and g.mount_controls is True))
                ),
                10,
                "角色尚未恢复移动和跳跃，未发送空格",
                timeout_error=RetrySegment,
            )
            if f.mounted or f.in_battle:
                return require_flight(f)
        self.ride_seq = f.seq
        repeat = getattr(self.d, "mount_mode", "hold") == "repeat"
        # Obstacle recovery already performed both jumps while moving.
        taps = 0 if jumped else (2 if repeat else 1)
        interrupted = getattr(self.d, "interrupted", 0)
        try:
            for i in range(taps):
                self.log(f"召唤坐骑 · 轻点空格 {i + 1}/{taps}")
                self.hold(vk.VK_SPACE, 0.06)
                self.d.pause(JUMP_INTERVAL)
                f = self.next(f)
                if f.mounted or f.in_battle:
                    return require_flight(f)
                if interrupted != getattr(self.d, "interrupted", 0):
                    self.log("跳跃被中断，重新核对骑乘状态")
                    return f
            self.log(f"长按空格召唤坐骑 · 最长 {MOUNT_HOLD_SECONDS:g} 秒")
            self.keys({vk.VK_SPACE})
            start = time.monotonic()
            while True:
                held = vk.VK_SPACE in self.held
                f = self.next(f)
                if f.mounted:
                    require_flight(f)
                    self.log(f"已确认骑乘 · 状态 {f.mount}")
                    break
                if f.in_battle:
                    break
                now = time.monotonic()
                if (
                    interrupted != getattr(self.d, "interrupted", 0)
                    or (held and vk.VK_SPACE not in self.held)
                ):
                    if f.mount_controls is False or f.top_page not in ("", "pageMainCity"):
                        break
                    self.log("空格被中断，恢复操作后重新计时")
                    self.keys({vk.VK_SPACE})
                    interrupted = getattr(self.d, "interrupted", 0)
                    start = now
                if now - start >= MOUNT_HOLD_SECONDS:
                    self.log(f"召唤等待 {now - start:.2f} 秒未确认，松键复核骑乘状态")
                    break
        finally:
            self.keys()
        return f

    def finish_battle(self, frame):
        self.keys()
        self.walk_watch = WalkWatch()
        if self.battle_check is None:
            raise RetrySegment("非战斗路径途中遇敌，直接回传")
        self.log("仍在战斗，停止召唤坐骑并核对交战目标")
        result = self.battle_check(frame)
        # A full scan can be empty before the combat flag clears. Move on
        # foot in that gap, without trying to mount or suppressing new threats.
        self.leaving_combat = result.in_battle is True
        return result

    def needs_battle(self, frame):
        if not frame.in_battle or frame.mount != 0:
            self.leaving_combat = False
            return False
        if getattr(self.d, "capture_only", False) is True:
            # Keep following the route on foot until aggro clears. A new leg
            # uses its own teleport, even when the previous catch drew aggro.
            self.leaving_combat = True
            return False
        excluded = getattr(getattr(self.d, "sweep_progress", None), "unreachable", None)
        if isinstance(excluded, set) and excluded:
            self.leaving_combat = active_attacker(frame, self.spot, exclude=excluded) is None
            return not self.leaving_combat
        return not self.leaving_combat or active_attacker(frame, self.spot) is not None

    def step_clear(self, f):
        """Back away from the failed summon without steering toward the route."""
        from boss_avoid import crosses

        self.log("召唤坐骑失败，按 S 后退再试一次")
        x, z = f.x, f.z
        until = time.monotonic() + 0.9
        try:
            while time.monotonic() < until and f.mount == 0 and not f.in_battle:
                if math.hypot(f.x - x, f.z - z) >= 3:
                    break
                if self.zones:
                    fx, _, fz = f.forward
                    scale = 1.5 / max(0.1, math.hypot(fx, fz))
                    behind = XYZ(f.x - fx * scale, f.y, f.z - fz * scale)
                    if any(crosses(f, behind, zone) for zone in self.zones):
                        self.log("后方接近 BOSS 绕行区，停止后退")
                        break
                self.keys({ord("S")})
                f = self.next(f)
        finally:
            self.keys()
        return f

    def back_climb(self, f, goal, attempt, sign=1):
        """Back out from a ceiling or ledge while maintaining vertical input."""
        from boss_avoid import crosses, zones_for

        start = f
        dx, dz = f.x - goal.x, f.z - goal.z
        distance = math.hypot(dx, dz)
        if distance < 0.5:
            dx, dz = -f.forward[0], -f.forward[2]
            distance = math.hypot(dx, dz)
            if distance < 0.1:
                return f, False
        dx, dz = dx / distance, dz / distance
        limit, height = (4.5, 6) if attempt == 1 else (8, 10)
        zones = zones_for(f.world)
        action, key = ("爬升", vk.VK_SPACE) if sign > 0 else ("下降", vk.VK_CONTROL)
        if sign < 0:
            height = min(height, start.y - goal.y)
        self.log(f"{action}受阻 · 边后退边{action} · 最多后退 {limit:g} 米")
        began = last_rise = time.monotonic()
        peak = start.y
        reversing = True
        while f.mounted:
            if sign < 0 and f.mount_floor:
                break
            now = time.monotonic()
            moved = math.hypot(f.x - start.x, f.z - start.z)
            at_height = sign * (f.y - start.y) >= height
            if at_height and (sign > 0 or not reversing or moved >= 1.5):
                break
            if sign * (f.y - peak) >= RISE_STEP:
                peak, last_rise = f.y, now
            if now - began >= 4:
                break
            if reversing:
                # Recheck the next short segment in case steering drifts sideways.
                behind = XYZ(f.x + dx * 2, min(f.y, goal.y) if sign < 0 else f.y, f.z + dz * 2)
                if (
                    moved >= limit
                    or now - began >= 1.6
                    or any(crosses(f, behind, zone) for zone in zones)
                ):
                    reversing = False
                    last_rise = now
                    self.log(f"已后退 {moved:.1f} 米 · 保持垂直{action}")
            if not reversing and now - last_rise >= RISE_STALL:
                break
            keys = toward(f, behind) if reversing else set()
            # A failed climb may leave us at the route height already.
            # Still back out, but do not push below the requested altitude.
            self.keys(keys if at_height else keys | {key})
            f = self.next(f)
            if not f.mounted:
                return f, False
            if self.capture_check and (resume := self.capture_check(self, f)) is not None:
                return resume, False
        gain = f.y - start.y
        self.log(f"后退{action}结束 · 高度变化 {gain:+.1f} 米 · 尝试接回原路线")
        return f, sign * gain >= RISE_STEP or math.hypot(f.x - start.x, f.z - start.z) >= 1.5

    def clear_overhang(self, f, goal, watch):
        """Two failed climbs under a canopy: try one short lateral pass per side."""
        from boss_avoid import zones_for

        if watch.attempts >= 4 or not self.direct_system_leg or not f.mounted:
            raise RetrySegment("连续移动无进展")
        dx, dz = goal.x - f.x, goal.z - f.z
        distance = math.hypot(dx, dz)
        # Keep the entire trial and its return to the original heading clear
        # of boss areas, including drift while steering in eight directions.
        if distance < 8 or any(
            math.hypot(zone.x - f.x, zone.z - f.z) < zone.radius + 15 and f.y < zone.top + 3
            for zone in zones_for(f.world)
        ):
            raise RetrySegment("附近没有足够的安全侧移空间")
        start = f
        side = 1 if watch.attempts == 2 else -1
        watch.attempts += 1
        watch.last_rescue = f
        watch.sample = None
        self.log("连续爬升受阻，尝试向" + ("右" if side == 1 else "左") + "侧绕开障碍")
        until = time.monotonic() + 1.5
        try:
            while f.mounted and time.monotonic() < until:
                shift = side * ((f.x - start.x) * dz - (f.z - start.z) * dx) / distance
                if shift >= 7 or math.hypot(f.x - start.x, f.z - start.z) >= 9:
                    break
                # Back away from the obstacle slightly before trying to climb.
                lateral = XYZ(
                    f.x + (side * dz - 0.4 * dx) / distance,
                    f.y,
                    f.z + (-side * dx - 0.4 * dz) / distance,
                )
                keys = toward(f, lateral)
                if shift >= 2 or f.y < start.y - 0.5:
                    keys.add(vk.VK_SPACE)
                self.keys(keys)
                f = self.next(f)
        finally:
            self.keys()
        if math.hypot(f.x - start.x, f.z - start.z) >= 2:
            # Give the mount time to accelerate along the route again before
            # charging a slow first frame against the remaining attempts.
            watch.cruise.clear()
            watch.resume_until = time.monotonic() + 0.65
        watch.clearance = f
        watch.clearance_sign = 1
        return f

    def climb_after_descent(self, f, goal, watch, deadline):
        """Try the upper side before backing down from a blocked descent."""
        self.keys()
        self.log("下降受阻，先尝试爬升通过")
        start = f
        distance = math.hypot(goal.x - f.x, goal.z - f.z)
        peak = f.y
        began = last_gain = time.monotonic()
        retry_down = False
        while f.mounted:
            now = time.monotonic()
            remaining = math.hypot(goal.x - f.x, goal.z - f.z)
            # Directly over the point, gaining altitude alone cannot prove
            # clearance. Check that we can descend past the original height.
            if distance - remaining >= 1 or (distance > 1.5 and remaining <= 1.5):
                break
            if retry_down and (f.mount_floor or start.y - f.y >= RISE_STEP or f.y <= goal.y + 0.4):
                break
            if now >= deadline:
                raise RetrySegment("升降避障超时")
            if not retry_down and distance <= 1.5 and f.y - start.y >= 2:
                self.keys()
                retry_down = True
                peak, last_gain = f.y, now
            if (peak - f.y if retry_down else f.y - peak) >= RISE_STEP:
                peak, last_gain = f.y, now
            if now - last_gain >= RISE_STALL or now - began >= 3:
                self.keys()
                self.log("爬升后仍未通过，改为后退下降")
                return f, False
            keys = toward(f, goal) if remaining > 1.5 else set()
            self.keys(keys | {vk.VK_CONTROL if retry_down else vk.VK_SPACE})
            f = self.next(f)
            if not f.mounted:
                return f, True
            if self.capture_check and (resume := self.capture_check(self, f)) is not None:
                return resume, True
        watch.cruise.clear()
        watch.attempts = 0
        watch.last_rescue = None
        watch.clearance = f
        watch.clearance_sign = -1 if retry_down else 1
        self.log("爬升避障成功，接回原路线")
        return f, True

    def climb_past_obstacle(self, f, goal, watch, sign=1):
        """Advance above or below the obstruction, with a per-attempt deadline."""
        average = watch.average
        watch.cruise.clear()
        action, key = ("爬升", vk.VK_SPACE) if sign > 0 else ("下降", vk.VK_CONTROL)
        self.log(
            f"玩家水平移动受阻 · XZ {watch.horizontal:.1f} m/s · "
            f"近期均速 {average:.1f} m/s · 高差 {goal.y - f.y:+.1f} m · 前进{action}"
        )
        start = sample = f
        since = last_rise = time.monotonic()
        deadline = since + OBSTACLE_LIMIT
        peak = f.y
        resume_distance = None
        forward_gain = 0.0
        while f.mounted:
            distance = math.hypot(goal.x - f.x, goal.z - f.z)
            if distance <= 1.5:
                # Let the route follower choose the next heading at a bend.
                break
            keys = toward(f, goal)
            if sign > 0 or (not f.mount_floor and f.y > goal.y + 0.4):
                keys.add(key)
            self.keys(keys)
            f = self.next(f)
            if not f.mounted:
                return f
            if self.capture_check and (resume := self.capture_check(self, f)) is not None:
                return resume
            now = time.monotonic()
            if now >= deadline:
                raise RetrySegment(f"避障{action} {OBSTACLE_LIMIT:g} 秒仍未通过")
            elapsed = watch.elapsed(sample, f, now - since)
            if elapsed >= XZ_WINDOW - 1e-6:
                dxz = math.hypot(f.x - sample.x, f.z - sample.z)
                remaining = math.hypot(goal.x - f.x, goal.z - f.z)
                toward_goal = math.hypot(goal.x - sample.x, goal.z - sample.z) - remaining
                # A slow sideways slide along the wall is not clearance.
                forward_gain = max(0, forward_gain + toward_goal)
                if toward_goal > 0 and toward_goal >= 0.5 * dxz and (
                    forward_gain >= 1.0 or (average > 0 and dxz / elapsed >= 0.5 * average)
                ):
                    # Returning across the ground just backed over is not yet
                    # proof that we cleared the original obstruction.
                    if resume_distance is None or remaining <= resume_distance:
                        break
                    last_rise = now
                sample, since = f, now
            if sign * (f.y - peak) >= RISE_STEP:
                peak, last_rise = f.y, now
            elif now - last_rise >= RISE_STALL:
                if resume_distance is not None:
                    self.log("返回途中再次受阻，重新判断避障方向")
                    return f
                if sign < 0:
                    f, cleared = self.climb_after_descent(f, goal, watch, deadline)
                    if cleared:
                        return f
                resume_distance = max(1.5, math.hypot(goal.x - f.x, goal.z - f.z) - 1.0)
                f, moved = self.back_climb(f, goal, watch.attempts, sign)
                if not moved:
                    return f
                forward_gain = 0.0
                sample, peak = f, f.y
                since = last_rise = time.monotonic()
        # Relearn cruise speed after clearing a ridge or changing direction.
        watch.cruise.clear()
        watch.attempts = 0
        watch.last_rescue = None
        watch.clearance = f
        watch.clearance_sign = sign
        self.log(f"恢复沿线飞行 · 高度变化 {f.y - start.y:+.1f} m")
        return f

    def check_flight_input(self, f, watch):
        """A stationary mount can also mean the background device lost input."""
        direction = self.held & MOVE_DIRECTIONS
        if (not background.enabled or not f.mounted or not direction
                or watch.slow_start is None or (f.mount_speed or 0) > 1.5):
            return f, False
        if f.top_page not in ("", "pageMainCity") or f.walk_enabled is False:
            self.keys()
            raise RetrySegment("当前界面或角色状态不允许移动，取消爬升")
        self.d.guard()
        self.keys(direction)
        channel = background.channel
        if channel.held != direction:
            return f, False
        # Recreate the virtual devices only after a sustained stop. Sending an
        # unchanged heartbeat alone does not re-establish a lost key-down.
        self.log(f"平飞停滞 · XZ {watch.horizontal:.1f} m/s · 重新连接后台方向输入")
        channel.send("probe")
        self.d.guard()
        channel.send("buttons")
        start, since = f, time.monotonic()
        while True:
            f = self.next(f)
            if not f.mounted or f.in_battle != start.in_battle:
                self.keys()
                return f, True
            if f.top_page not in ("", "pageMainCity") or f.walk_enabled is False:
                self.keys()
                raise RetrySegment("平飞复核时移动不可用，取消爬升")
            advance = moved_along(f, direction, start.x, start.z)
            if advance >= 0.6:
                self.log(f"方向输入已恢复 · 前进 {advance:.1f} 米 · 继续沿线飞行")
                watch.sample = watch.slow_start = None
                return f, True
            elapsed = time.monotonic() - since
            if MotionWatch.elapsed(start, f, elapsed) >= 0.8 or elapsed >= 1.5:
                return f, False

    def recover_slow(self, f, goal, watch, *, vertical=False, takeoff=False):
        self.keys()
        # A small negative offset during forward flight isn't a descent request.
        # Pure vertical moves still need their direction on short path samples.
        threshold = self.strict_height if self.strict else 0.8
        if vertical:
            threshold = min(threshold, 0.8)
        sign = -1 if not takeoff and goal.y < f.y - threshold else 1
        if sign < 0 and f.mount_floor:
            if vertical:
                raise RetrySegment("坐骑已贴地，目标仍在更低楼层，停止原地下降")
            sign = 1
        if f.mounted and sign < 0 and self.zones:
            from boss_avoid import crosses

            low = XYZ(f.x, goal.y, f.z)
            if any(crosses(f, low, zone) or crosses(low, goal, zone) for zone in self.zones):
                raise RetrySegment("下降会进入 BOSS 范围，停止本次避障")
        if watch.attempts >= 2:
            if sign < 0:
                raise RetrySegment("连续下降受阻")
            return self.clear_overhang(f, goal, watch)
        watch.attempts += 1
        watch.last_rescue = f
        watch.sample = None
        watch.rise_anchor = None
        try:
            if f.mounted:
                if vertical:
                    if sign < 0:
                        f, cleared = self.climb_after_descent(
                            f, goal, watch, time.monotonic() + OBSTACLE_LIMIT
                        )
                        if cleared:
                            return f
                    raised, _ = self.back_climb(f, goal, watch.attempts, sign)
                    if sign * (raised.y - f.y) >= 2:
                        watch.attempts = 0
                        watch.clearance = raised
                        watch.clearance_sign = sign
                    return raised
                return self.climb_past_obstacle(f, goal, watch, sign)
            return self.jump_obstacle(f, toward(f, goal))
        finally:
            self.keys()

    def restore_ride(self, f, end=None, *, initial=False):
        """Only used during a leg intended to be mounted. Debounce transient loss."""

        def needed(frame):
            require_flight(frame)
            if (
                end is not None
                and math.hypot(end.x - frame.x, end.z - frame.z) <= 5
                and abs(end.y - frame.y) <= 5
            ):
                return False
            return frame.mount == 0 and not frame.in_battle

        if not needed(f):
            return f
        self.keys()
        if not initial:
            for _ in range(2):
                f = self.next(f)
                if not needed(f):
                    return f
        now = time.monotonic()
        self.recoveries = [t for t in self.recoveries if now - t < 15]
        if len(self.recoveries) >= 3:
            raise RetrySegment("短时间内反复中断骑乘")
        if not initial:
            self.recoveries.append(now)
            self.log("途中解除骑乘，重新召唤")
        for attempt in range(MOUNT_RETRIES + 1):
            if attempt:
                f = self.step_clear(f)
                if not needed(f):
                    return f
                self.log(f"召唤坐骑重试 {attempt}/{MOUNT_RETRIES}")
            f = self.mount(f)
            if not needed(f):
                return f
            # Allow a delayed mount transition to finish before sending more input.
            self.d.pause(MOUNT_RETRY_DELAY)
            f = self.next(f)
            if f.mounted:
                require_flight(f)
                self.log(f"松键后已确认骑乘 · 状态 {f.mount}")
            if not needed(f):
                return f
        raise MountUnavailable("后退重试后仍无法召唤坐骑")

    def stop_at_destination(self, f):
        # A sustained W can leave mounted auto-flight on after key-up.
        self.keys()
        tap = self.used_forward and f.mounted
        self.used_forward = False
        if tap:
            self.d.pause(0.1)
            self.d.key(ord("W"))

    def report(self, f, recorded=False):
        self.stop_at_destination(f)
        # A scan can count nearby individuals, but must never change the destination.
        # On a sweep the caller already checks the group's live mask before T.
        for _ in range(0 if self.transit else 5):
            if f.scanned:
                break
            f = self.next(f)
        observed = (
            f"附近已加载 {len(nearby(f, self.spot))} 只同进化链奇波"
            if f.scanned
            else "未收到现场扫描"
        )
        count = site_count(self.spot, f)
        if count is not None:
            sources = {f.groups[p.object_id][2] for p in self.spot.sites if p.object_id in f.groups}
            source = "现场" if sources == {"L"} else "刷新记录"
            observed = f"{source}显示本站存活 {count} 只"
        dist = self.spot.dist(f)
        label = "用户路径终点" if recorded else self.spot.title
        self.log(f"已到达{label}  ·  距目标点 {dist:.1f} m  ·  {observed}")

    def sprint(self, f, keys, dist, now, *, brake=7):
        # Ground Shift starts a dash. Avoid consuming charges near a target.
        keys = set(keys) - {vk.VK_SHIFT}
        hero = next((h for h in f.team if h.entity == f.current), None)
        direction = MOVE_DIRECTIONS.intersection(keys)
        if not direction or f.mount != 0 or f.grounded is False or (hero and hero.switching):
            self.walk_start = None
            self.keys(keys)
            return
        running = vk.VK_SHIFT in self.held
        can_dash = self.forward_run.ready(f, now, direction, self.held)
        if background.enabled and ord("W") not in direction:
            self.walk_start = None
            self.keys(keys)
            return
        if (
            not self.walk_start
            or not direction.intersection(self.held)
            or self.walk_start[1].current != f.current
            or (not running and self.walk_start[2] != direction)
        ):
            self.walk_start = now, f, direction
            self.keys(keys)
            return
        started, first, _ = self.walk_start
        if not running and (
            not can_dash or now - started < 0.20
            or f.seq == first.seq
            or moved_along(f, direction, first.x, first.z) < 0.45
        ):
            self.keys(keys)
            return
        if self.dashes and now - self.dashes[-1] >= 1.55:
            self.dashes.clear()
        # Keep Shift through steering corrections. Only a new key-down dashes.
        if dist < (4 if running else brake):
            self.keys(keys)
            return
        if not running:
            if self.dashes and (len(self.dashes) >= 3 or now - self.dashes[-1] < 0.56):
                self.keys(keys)
                return
            self.dashes.append(now)
        elif not background.enabled and dist > 16 and (not self.dashes or (len(self.dashes) < 3 and now - self.dashes[-1] > 0.56)):
            self.keys(keys)
            self.d.pause(0.055)
            self.dashes.append(now)
        keys.add(vk.VK_SHIFT)
        self.keys(keys)

    def restart_leg(self, goal, route=None):
        import safe_route
        from model import transfer_nodes

        self.keys()
        f = self.d.wait(lambda v: v.mode == "play" and v.mount >= 0 and v.forward)
        target = replace(self.spot, x=goal.x, y=goal.y, z=goal.z)
        # Recover toward the next waypoint, not toward a cleared station.
        first = target
        if route:
            first = safe_route.departure_targets(route)[0] if self.live_start else route.points[0]
        start = replace(target, x=first.x, y=first.y, z=first.z)
        node = recovery_node(transfer_nodes(f.world), f, start, self.zones)
        self.d.deadline = time.monotonic() + 180
        self.log(f"连续两次召唤失败，改用传送点 #{node} 重走当前路段")
        self.d.transfer(target, f, node)
        self.d.pause(0.65)
        self.departure = True
        self.rejoin_route = False
        self.recoveries.clear()
        self.ride_seq = None
        f = self.d.wait(
            lambda v: v.world == target.world and v.mode == "play" and v.forward and v.mount >= 0,
            timeout=12,
        )
        if transfer_needs_lift(f, target, route):
            f = self.lift_off(f)
        if route:
            return self.replay(route, f)
        path = safe_route.flight(f, [f, target], target.world, True, zones=self.zones)
        if path:
            return self.replay(path, f)
        return self.approach(f, target, keep_mount=self.transit)

    def run(self, route=None):
        try:
            self.navigate(route)
        except MountUnavailable:
            self.report(
                self.restart_leg(self.spot, self.retry_track or route),
                recorded=bool(route and not hasattr(route, "knots")),
            )
        finally:
            self.keys()

    def dismount(self, *, capture=False, for_combat=False, plunge=False, only_if=None):
        self.keys()
        if not self.transit and not plunge:
            self.d.pause(0.3)
        current = self.d.wait(
            lambda a: a.mode == "play" and a.mount >= 0
            and (not for_combat or a.in_battle is not None),
            1,
            "无法确认骑乘状态",
        )
        if current.mount == 0 or (only_if and not only_if(current)):
            return current
        if self.transit and not (capture or for_combat or plunge):
            if not site_count(self.spot, current):
                return current
            if self.confirm_spawn and not self.confirm_spawn(self.d, self.spot, current):
                return current
        self.log("按 T 下坐骑")
        pressed = self.d.key(ord("T"))
        if not self.transit and not plunge:
            self.d.pause(0.85)

        def on_foot(a):
            return a.mode == "play" and a.mount == 0

        try:
            off = self.d.wait(on_foot, 3, "下坐骑回执延迟", timeout_error=TimeoutError)
        except TimeoutError:
            self.log("下坐骑回执延迟，等待状态恢复，不重复按 T")
            off = self.d.wait(on_foot, 17, "20 秒仍未确认下坐骑", timeout_error=RetrySegment)
        if plunge:
            delay = pressed + PLUNGE_DELAY - time.monotonic()
            if delay > 0:
                self.d.pause(delay)
        return off

    def vertical_climb(self, f, top):
        """Hold only space until level. Yield to the usual recovery if blocked."""
        watch = MotionWatch()
        tolerance = min(0.8, self.strict_height) if self.strict else 0.8
        self.log(f"垂直爬升 · 仅按空格 · 目标高度 {top.y:.1f} 米")
        try:
            while f.mounted and top.y - f.y > tolerance:
                if watch.stalled_vertical(f, time.monotonic(), True):
                    return self.recover_slow(f, top, watch, vertical=True)
                self.keys({vk.VK_SPACE})
                f = self.next(f)
                if self.capture_check and (resume := self.capture_check(self, f)) is not None:
                    return resume
            return f
        finally:
            self.keys()

    def route_plunge(self, f, bottom):
        """Brake, dismount once, tap attack in the air and suspend navigation until touchdown."""
        if self.keep_for_capture or getattr(self.d, "capture_only", False) is True:
            return None
        from boss_avoid import crosses

        def clear(v):
            return (
                v.mode == "play" and v.world == f.world and v.current == f.current
                and v.top_page == "pageMainCity" and v.in_battle is False
                and not (v.capture_active or v.locked or v.break_ready)
                and bottom.flat(v) <= PLUNGE_RADIUS
                and not any(crosses(v, XYZ(v.x, bottom.y, v.z), zone) for zone in self.zones)
            )

        def ready(v):
            return v.mount == 6 and v.y - bottom.y >= PLUNGE_HEIGHT and clear(v)

        if not ready(f):
            return None
        self.keys()
        self.d.pause(0.15)
        # Only attack after our own T, never after an unrelated mount loss.
        requested = False

        def confirm(v):
            nonlocal requested
            requested = ready(v)
            return requested

        off = self.dismount(plunge=True, only_if=confirm)
        if not requested or off.mounted:
            return off
        # Use the driver directly. ChestTravel.next can remount or press F.
        air = self.d.wait(after=off.seq, msg="下骑后未收到新位置")
        if air.mount == 0 and air.grounded is False and air.y - bottom.y > 5 and clear(air):
            self.log(f"垂直下降 · 落差 {f.y - bottom.y:.1f} 米 · 单击左键下落攻击")
            self.d.key("left")

        def landed(v):
            if v.mode != "play" or v.world != f.world or v.mounted:
                raise RetrySegment("下落中导航状态变化")
            return v.mount == 0 and v.grounded is True

        if not landed(air):
            air = self.d.wait(landed, after=air.seq, timeout=25,
                              msg="未确认下落着地，停止导航")
        self.log(f"已确认落地 · 高度 {air.y:.1f} 米 · 距路径底部 {bottom.flat(air):.1f} 米")
        self.walk_watch = WalkWatch()
        return air

    def settle_capture(self, f, goal):
        """A single frame inside the arrival radius can be a fly-through."""
        for attempt in range(3):
            self.keys()
            start = time.monotonic()
            anchor = f
            since = start
            while f.mounted and not f.in_battle:
                f = self.next(f)
                now = time.monotonic()
                if math.hypot(f.x - anchor.x, f.z - anchor.z) > 0.45:
                    anchor, since = f, now
                if now - since >= 0.2:
                    if goal.dist(f) <= 5:
                        return f
                    break
                if now - start >= 1.5:
                    break
            if not f.mounted or f.in_battle:
                return f
            if attempt == 2:
                raise RetrySegment("骑乘到站后未停稳，暂不进入捕捉")
            self.log(f"骑乘滑行 · 距点位 {goal.dist(f):.1f} 米，先停稳再捕捉")
            f = self.approach(f, goal, keep_mount=True)
            self.stop_at_destination(f)

    def descend(self, f, goal):
        self.keys()
        if f.y - goal.y >= PLUNGE_HEIGHT:
            landed = self.route_plunge(f, XYZ(goal.x, goal.y, goal.z))
            if landed is not None:
                f = landed
        watch = MotionWatch()
        try:
            while f.mounted and not f.mount_floor and f.y - goal.y > 5:
                if watch.stalled_vertical(f, time.monotonic(), True, -1):
                    f = self.recover_slow(f, goal, watch, vertical=True)
                    if f.mounted:
                        return self.approach(f, goal, keep_mount=True)
                    break
                self.keys({vk.VK_CONTROL})
                f = self.next(f)
            return f
        finally:
            self.keys()

    def rejoin(self, path, f, minimum=0.0):
        """Rejoin in XZ, then decide whether the remaining leg needs a mount."""
        from boss_avoid import crosses

        self.clear()
        stable = 0
        for _ in range(24):
            if f.in_battle and (f.mount == 0 or self.needs_battle(f)):
                break
            g = self.next(f)
            drift = math.hypot(g.x - f.x, g.z - f.z)
            stable = stable + 1 if g.mounted == f.mounted and drift < 0.45 else 0
            f = g
            if stable >= 2:
                break
        else:
            raise RetrySegment("接回路线前位置或骑乘状态未稳定")
        goal = None
        jumps = 0
        try:
            while True:
                if self.capture_check and (resume := self.capture_check(self, f)) is not None:
                    self.clear()
                    self.resume_nearest = False
                    f, goal = resume, None
                    continue
                if self.needs_battle(f):
                    f, goal = self.finish_battle(f), None
                    continue
                now = time.monotonic()
                if goal is None:
                    station = path.nearest_flat(f, minimum)
                    goal = path.at(station)
                    best, progress = goal.flat(f), now
                    ride_watch = MotionWatch()
                    deadline = now + max(10, best / 2 + 5)
                    self.log(f"接回路线 · 沿线 {station:.1f} m · 水平距离 {best:.1f} m")
                distance = goal.flat(f)
                if distance <= REJOIN_RADIUS:
                    self.clear()
                    station = path.nearest_flat(f, minimum)
                    offset = path.at(station).flat(f)
                    # Ignore travelled sections, including any earlier climbs or bends.
                    ahead = path.points[path.segment(station) + 1:]
                    if self.leaving_combat and f.in_battle:
                        self.log("已接回路线，沿路径步行脱战")
                        return station, f
                    if not f.mounted and short_ground_leg(f, ahead):
                        self.log(f"已接回路线 · 水平偏差 {offset:.1f} m · 下一站较近，沿路线步行")
                        return station, f
                    if f.in_battle:
                        if now - progress > 3:
                            raise RetrySegment("已接回路线，仍未脱战，无法骑乘")
                        f = self.next(f)
                        continue
                    self.log(f"已接回路线 · 水平偏差 {offset:.1f} m · 沿路线骑乘")
                    if not f.mounted:
                        f = self.restore_ride(f, initial=True)
                        if not f.mounted:
                            goal = None
                            continue
                    return station, f
                if now >= deadline:
                    raise RetrySegment("接回路线超时")
                horizontal = XYZ(goal.x, f.y, goal.z)
                if any(crosses(f, horizontal, zone) for zone in self.zones):
                    raise RetrySegment("接回路线会进入 BOSS 范围")
                if distance < best - 0.45:
                    best, progress = distance, now
                direction = toward(f, goal)
                if f.mounted:
                    # A chest can be opened while riding. Keep the mount and
                    # regain the line horizontally before following its bends.
                    if now - progress > 2.5:
                        self.keys()
                        f = self.recover_slow(f, horizontal, ride_watch)
                        progress = time.monotonic()
                        continue
                    self.keys(direction)
                    f = self.next(f)
                    continue
                walking = bool(self.held & MOVE_DIRECTIONS)
                if self.walk_watch.check(f, now, walking) or now - progress > 2.5:
                    if jumps >= 2:
                        raise RetrySegment("步行接回路线仍受阻")
                    jumps += 1
                    f = self.jump_obstacle(f, direction, return_goal=goal)
                    progress = time.monotonic()
                    continue
                self.keys(direction)
                f = self.next(f)
        finally:
            self.clear()

    def align_route(self, f, point, yaw=None):
        # Freeze the reference during a turn, even if the mount is coasting.
        if yaw is None:
            if math.hypot(point.x - f.x, point.z - f.z) <= 1.5:
                return f
            yaw = math.atan2(point.x - f.x, point.z - f.z)
        gain = self.yaw_gain
        previous = None
        feedback = background.CameraFeedback()
        for attempt in range(15):
            angle = yaw_delta(f, yaw)
            if abs(angle) <= (10 if attempt else 18):
                return f
            if not attempt:
                self.keys()
                self.log(f"对准录制路径 · 水平偏差 {angle:+.0f}°")
            if feedback.recover(f, self.log):
                previous = None
                f = self.next(f)
                continue
            if previous:
                old, move = previous
                measured = math.remainder(old - angle, 360) / move
                if 0.02 < measured < 0.6:
                    gain = self.yaw_gain = 0.4 * gain + 0.6 * measured
            move = round(max(-600, min(600, 0.82 * angle / gain)))
            self.d.turn(move)
            previous = angle, move
            g = self.next(f)
            # A queued background turn may still be settling on the first
            # sample. Do not steer again on a partial large rotation.
            if (background.enabled and abs(move) >= 180) or abs(math.remainder(yaw_delta(g, yaw) - angle, 360)) < 0.6:
                g = self.next(g)
            f = g
        raise RetrySegment("镜头无法对准录制路径")

    def follow_view(self, f, point, yaw):
        if yaw is None:
            # Vertical samples and tiny reversals do not define a stable course.
            if math.hypot(point.x - f.x, point.z - f.z) < 4:
                return f
            yaw = math.atan2(point.x - f.x, point.z - f.z)
        delta = yaw_delta(f, yaw)
        if background.enabled:
            # In the background a mouse pan can cancel forward movement even
            # with W still held. Steer gentle curves with the existing WASD
            # sectors and align the camera at departure or a sharp bend.
            if abs(delta) >= 60 or (not self.held and abs(delta) > 18):
                return self.align_route(f, point, yaw)
            return f
        if abs(delta) >= 60:
            return self.align_route(f, point, yaw)
        if abs(delta) > 10 and self.last_pan_seq != f.seq:
            # Gentle curves: pan while moving, capped at six degrees per Lua update.
            move = round(max(-6, min(6, 0.25 * delta)) / self.yaw_gain)
            self.d.turn(move)
            self.last_pan_seq = f.seq
        return f

    def replay_speed(self, f, keys, runway, now):
        if not f.mounted:
            self.sprint(f, keys, runway, now)
            return
        self.walk_start = None
        self.keys(keys)
        if not f.boost_ready:
            self.boost_armed = True
        elif (
            self.boost_armed
            and now - self.last_boost > f.sprint_duration
            and runway >= 32
            and abs(f.forward[1]) < 0.3
            and keys == {ord("W")}
        ):
            self.log("前方路线平直，坐骑加速")
            self.d.key(vk.VK_SHIFT)
            self.last_boost = now
            self.boost_armed = False

    def replay(self, route, f, *, direct=False):
        joining = self.rejoin_route and self.transit and not self.departure and not direct
        from_here = (self.departure or self.live_start) and not direct and not joining
        if from_here:
            import safe_route

            # The previous stop is an origin, not a waypoint to revisit.
            targets = safe_route.departure_targets(route, f)
            samples = [XYZ(f.x, f.y, f.z), *targets]
            if self.zones:
                samples = safe_route.guide(samples, f.world, zones=self.zones)
            self.log("从当前位置前往" + ("下一顶点" if len(targets) > 1 else "目标点"))
        else:
            samples = route.points
            if joining and self.zones:
                import safe_route

                samples = safe_route.guide(samples, f.world, zones=self.zones)
        system = hasattr(route, "knots") and not getattr(route, "recorded", False)
        diversion = bool(getattr(route, "preserve", False))
        edited = system and bool(getattr(route, "edited", False) or getattr(route, "knots", ()))
        cruise = self.transit and not self.strict
        vertices = getattr(route, "knots", ())[1:-1]
        if self.strict and not vertices and not direct:
            vertices = getattr(self.navigation, "vertices", ())
        path = Path(
            samples, preserve=diversion or self.strict or from_here or joining, edited=edited, strict=self.strict,
            strict_height=self.strict_height,
            vertices=vertices,
        )
        kind = "默认曲线" if system else "录制坐标"
        self.log(
            f"沿{kind}跟随 · {len(samples)} 个采样 → {len(path.points)} 个路点 · {path.length:.1f} m"
        )
        s = 0.0
        if joining and len(path.points) > 1:
            s, f = self.rejoin(path, f)
            if self.navigation is not None:
                self.navigation.advance(path, s)
        else:
            joining = False
        self.rejoin_route = False
        walking_join = joining and not f.mounted
        if walking_join and not self.strict:
            # A high recorded start behind us must not force a takeoff on level ground.
            foot = path.at(s)
            path = Path(
                [XYZ(foot.x, f.y, foot.z), *path.points[path.segment(s) + 1:]],
                preserve=True, edited=path.edited,
            )
            s = 0.0
        if cruise and f.mounted:
            path, s = cruise_path(path, f.y, s), 0.0
        first = path.at(s)
        if not from_here and not joining and first.distance(f) > 18:
            self.log("先接回指定路线")
            f = self.align_route(f, first)
            f = self.approach(f, first, keep_mount=f.mounted or path.length - s > MOUNT_DISTANCE)

        # navigate() has already gained clearance on an actual transfer.
        # Only apply the legacy launch guide when replay starts without lift_off.
        launch_y = (
            samples[0].y + TAKEOFF_CLEARANCE
            if not self.strict and system and route.transfer and f.mounted and not self.departure
            else None
        )
        watch = MotionWatch()
        best = math.inf
        progress = time.monotonic()
        next_report = 0
        summoned = False
        turns = 0
        corrections = 0
        last_sector = None
        interruption = getattr(self.d, "interrupted", 0)
        while True:
            if interruption != getattr(self.d, "interrupted", 0):
                interruption = self.d.interrupted
                best, progress, turns = math.inf, time.monotonic(), 0
                last_sector = None
                watch = MotionWatch()
            if self.capture_check and (resume := self.capture_check(self, f)) is not None:
                f = resume
                if self.resume_nearest:
                    self.resume_nearest = False
                    s, f = self.rejoin(path, f, minimum=s)
                    if self.navigation is not None:
                        self.navigation.advance(path, s)
                    next_report = s
                best, progress, turns = math.inf, time.monotonic(), 0
                last_sector = None
                watch = MotionWatch()
                continue
            if cruise and f.mounted and not path.cruise and launch_y is None:
                # A user recording may start on foot and only later need a mount.
                path, s = cruise_path(path, f.y, s), 0.0
                best, next_report = math.inf, 0
            if launch_y is not None and f.mounted:
                path, s = takeoff_path(path, s, launch_y)
                if self.transit:
                    path, s = cruise_path(path, max(f.y, launch_y), s), 0.0
                self.log(f"默认路径起飞 · 当前高度 {f.y:.1f} m · 引导高度 {path.at(s).y:.1f} m")
                launch_y = None
                best = math.inf
                next_report = s + 25
            previous = s
            s = path.locate(f, s)
            if self.at_combat_station(f, path.end, path, s):
                self.keys()
                return f
            if f.mounted and path.climbs:
                for base, end in path.climbs:
                    if path.marks[base] > s + 1.5:
                        break
                    if s >= path.marks[end] or path.points[base].flat(f) > 3:
                        continue
                    top = path.points[end]
                    if top.y - f.y > 0.8:
                        f = self.vertical_climb(f, top)
                        best, progress, turns = math.inf, time.monotonic(), 0
                        last_sector = None
                        watch = MotionWatch()
                    if f.mounted and top.y - f.y <= 0.8:
                        s = path.marks[end]
                    break
            if f.mounted and path.drops:
                # Look at the original heights even when cruising has flattened
                # this column. Never skip an earlier bend on a stacked route.
                refs = getattr(path, "references", path.points)
                for top, end in path.drops:
                    if path.marks[top] > s + 1.5:
                        break
                    if previous > path.marks[end] or path.points[top].flat(f) > 3:
                        continue
                    bottom = refs[end]
                    landed = self.route_plunge(f, bottom)
                    if landed is None:
                        break
                    path.drops.remove((top, end))
                    f = landed
                    if not f.mounted and f.grounded is True:
                        if abs(f.y - bottom.y) > 7:
                            raise RetrySegment("垂直下降落在其他高度，未跳过后续路点")
                        if path.cruise:
                            path = Path(refs[end:], preserve=True, edited=path.edited)
                            s = next_report = 0
                        else:
                            s = path.marks[end]
                    best, progress, turns = math.inf, time.monotonic(), 0
                    last_sector = None
                    watch = MotionWatch()
                    break
            if self.navigation is not None and not direct:
                self.navigation.advance(path, s)
            foot = path.at(s)
            remaining = path.length - s
            air = f.mounted
            if floor_limited(f, path.end.y):
                altitude_ok = True
            elif self.strict:
                altitude_ok = abs(path.end.y - f.y) <= self.strict_height
            elif walking_join and not air:
                altitude_ok = abs(path.end.y - f.y) <= FLIGHT_HEIGHT
            else:
                altitude_ok = (self.transit and air and f.y >= path.end.y - 4.8) or abs(
                    path.end.y - f.y
                ) <= (4.8 if diversion else 1.2 if air else 2.8)
            # A boost can outrun the projection's 7 m per-sample window. On
            # the final straight we can use the actual arrival immediately.
            last_edge = self.transit and air and path.segment(s) == len(path.points) - 2
            arrival = 2.8 if (path.edited and path.cruise) or (self.strict and air) else 1.5
            final_walk = walking_join and not air and path.segment(s) == len(path.points) - 2
            over_end = (remaining <= max(2, arrival) or last_edge or final_walk) and path.end.flat(f) <= arrival
            if over_end and altitude_ok:
                self.keys()
                if self.transit:
                    return f
                self.d.pause(0.25)
                f = self.next(f)
                settled_height = self.strict_height if self.strict else (
                    5 if diversion else 1.8 if f.mounted else 2.8
                )
                if path.end.flat(f) <= 2 and (
                    abs(path.end.y - f.y) <= settled_height or floor_limited(f, path.end.y)
                ):
                    break
                corrections += 1
                if corrections > 2:
                    raise RetrySegment("终点处滑行偏移过大")
                self.log("松键后偏离手动终点，低速修正")
                progress = time.monotonic()
                watch.sample = None
                last_sector = None
                continue
            now = time.monotonic()
            if s >= next_report:
                self.log(
                    f"跟随路线 {s:.1f}/{path.length:.1f} m · 偏离 {foot.flat(f):.1f} m · 高差 {foot.y - f.y:+.1f} m"
                )
                next_report = s + 25
            goal, yaw = path.target(f, s, air)
            height_gate = None
            if self.strict:
                if over_end:
                    height_gate = path.end
                else:
                    edge = path.segment(s) + 1
                    if (path.corner(edge) and path.points[edge].flat(f) <= (2.8 if edited else 1.5)
                            and abs(path.points[edge].y - f.y) > self.strict_height):
                        height_gate = path.points[edge]
            # Remaining length is measured along the path, never across a hairpin.
            vertical = max(abs(foot.y - f.y), path.elevation(s, f.y))
            nearby_height = FLIGHT_HEIGHT if walking_join and not self.strict else 2.8
            climb = (
                vertical > FLIGHT_HEIGHT
                or (height_gate is not None and abs(height_gate.y - f.y) > self.strict_height)
                or (goal.flat(f) < 1.5 and abs(goal.y - f.y) > nearby_height)
                or (foot.flat(f) < 1.5 and abs(foot.y - f.y) > nearby_height)
            )
            # short_ground_leg already checked the horizontal length, including turns.
            long_run = not walking_join and remaining > MOUNT_DISTANCE
            deviation = path.deviation(foot, f) if air else foot.distance(f)
            if deviation > 25 and not ((self.strict or joining) and air and foot.flat(f) <= REJOIN_RADIUS):
                if self.transit and not air and foot.y - f.y > 5:
                    raise RetrySegment(f"角色落到路径下方，当前高差 {foot.y - f.y:.1f} 米")
                raise RetrySegment("偏离当前路径超过 25 米")
            if self.needs_battle(f):
                f = self.finish_battle(f)
                progress = time.monotonic()
                watch.sample = last_sector = None
                best = math.inf
                continue
            if (recovered := self.check_walk(f, now)) is not None:
                f = recovered
                best, progress, last_sector = math.inf, time.monotonic(), None
                watch = MotionWatch()
                continue
            if self.leaving_combat:
                # Keep tracking the next bend. A purely vertical waypoint
                # cannot be climbed on foot, so look ahead along this leg.
                ahead = goal if goal.flat(f) > 0.85 else path.at(s + 5)
                self.sprint(f, toward(f, ahead) if ahead.flat(f) > 0.85 else (), path.straight(s), now)
                f = self.next(f)
                continue
            if not air and (climb or long_run):
                self.log("前方有高度差，准备起飞" if climb else "长距离路段，准备骑乘")
                if system and not self.departure and not self.strict:
                    launch_y = f.y + TAKEOFF_CLEARANCE
                f = self.restore_ride(f, initial=not summoned)
                summoned = True
                progress = time.monotonic()
                watch.sample = None
                last_sector = None
                continue
            error = remaining + deviation
            if error < best - 0.45:
                best, progress, turns = error, now, 0
            # Lead a system climb a little farther. Keep the short lookahead
            # for descents and recorded heights so we do not cut over a ledge.
            target_y = path.at(s + 1.6).y if foot.flat(f) <= 4 else foot.y
            if system and target_y > foot.y:
                target_y = max(target_y, min(foot.y + 2.2, goal.y))
            if height_gate is not None:
                target_y = height_gate.y
            elif cruise and air:
                target_y = max(target_y, f.y)
            if air and f.mount_floor and target_y < f.y and (
                floor_limited(f, target_y) or (height_gate is None and goal.flat(f) > 1.2)
            ):
                target_y = f.y
                height_gate = None
            dy = target_y - f.y
            steer = goal.flat(f) > (1.2 if air else 0.85)
            if air and (abs(dy) > (self.strict_height if self.strict else 2.4) or height_gate is not None):
                steer = False
            if steer:
                turned = self.follow_view(f, goal, yaw)
                if turned is not f:
                    turns += 1
                    if turns > 3:
                        raise RetrySegment("反复转向仍未接近路线")
                    f = turned
                    progress = time.monotonic()
                    watch.sample = None
                    last_sector = None
                    continue
            else:
                watch.sample = None
            vertical_limit = min(0.8, self.strict_height) if self.strict else 0.8
            vertical_stall = watch.stalled_vertical(
                f, now, not steer and abs(dy) > vertical_limit, -1 if dy < 0 else 1,
            )
            if (
                vertical_stall
                or now - progress > 3.5
                or (
                    steer
                    and (air or not self.transit)
                    and watch.slow(
                        f,
                        now,
                        advancing=bool(self.held & MOVE_DIRECTIONS),
                        ride_seq=self.ride_seq,
                        boosting=not f.boost_ready or now - self.last_boost < f.sprint_duration,
                    )
                )
            ):
                if (
                    air
                    and not vertical_stall
                    and not steer
                    and not (diversion and remaining > 8 and goal.flat(f) > 2)
                ):
                    raise RetrySegment(f"路径高度调整受阻 · 沿线 {s:.1f} m · 高差 {dy:+.1f} m")
                if not air and self.transit:
                    f = self.jump_obstacle(f, toward(f, goal))
                    best = math.inf
                    watch = MotionWatch()
                elif not air:
                    self.log("地面前进受阻，尝试切换飞行")
                    if system and not self.departure and not self.strict:
                        launch_y = f.y + TAKEOFF_CLEARANCE
                    f = self.restore_ride(f, initial=not summoned)
                    summoned = True
                else:
                    if steer and not vertical_stall:
                        f, resumed = self.check_flight_input(f, watch)
                        if resumed:
                            progress = time.monotonic()
                            continue
                    before_y = f.y
                    if vertical_stall:
                        goal = XYZ(goal.x, target_y, goal.z)
                    elif path.cruise and len(path.references) > 1:
                        vertex = path.references[path.segment(s) + 1]
                        goal = XYZ(goal.x, vertex.y, goal.z)
                    f = self.recover_slow(f, goal, watch, vertical=vertical_stall)
                    if cruise and f.mounted:
                        # Rebase all remaining climbs on the obstacle clearance,
                        # including recorded routes. Keep every detour anchor.
                        path, s = cruise_path(path, f.y, s, lowered=f.y < before_y), 0.0
                        best, next_report = math.inf, 0
                    elif system and not self.strict:
                        launch_y = f.y
                progress = time.monotonic()
                watch.sample = None
                last_sector = None
                continue

            keys = set()
            runway = 0.0
            if steer:
                angle = heading(f, goal) / (math.pi / 4)
                signed = (angle + 4) % 8 - 4
                sector = round(angle) % 8
                if abs(signed) < 1 and foot.flat(f) > 0.85:
                    # Use a diagonal for lateral recovery before the error grows into a wide turn.
                    if abs(signed) > 0.32:
                        sector = 1 if signed > 0 else 7
                elif last_sector is not None and abs((angle - last_sector + 4) % 8 - 4) < 0.56:
                    sector = last_sector
                last_sector = sector
                keys = {ord(k) for k in DIRECTIONS[sector]}
                if not air or (sector == 0 and foot.flat(f) < 1.6 and abs(dy) < 1.5):
                    runway = path.straight(s)
            if air:
                # Don't pulse Ctrl/Space inside the accepted height band.
                # Keep vertical-only paths moving even with a short lookahead.
                if self.strict and abs(dy) > self.strict_height:
                    keys.add(vk.VK_SPACE if dy > 0 else vk.VK_CONTROL)
                elif not (self.strict and steer):
                    height_goal = XYZ(goal.x, target_y, goal.z)
                    keys = recorded_flight(f, height_goal, keys)
                if cruise or f.mount_floor:
                    keys.discard(vk.VK_CONTROL)
                if system:
                    # While advancing on level or rising ground, allow a
                    # little overshoot instead of actively diving back down.
                    if not self.strict and steer and target_y >= foot.y:
                        keys.discard(vk.VK_CONTROL)
                    watch.steer(f, keys)
            if air and len(watch.cruise) < 2:
                runway = 0
            self.replay_speed(f, keys, runway, now)
            f = self.next(f)
        if f.mounted:
            if self.spot.dist(f) < 12:
                f = self.descend(f, self.spot)
            if f.y - self.spot.y > 24:
                raise RetrySegment("终点落差过大")
            f = self.dismount()
        return f

    def lift_off(self, f):
        start = f.y
        if not f.mounted:
            f = self.restore_ride(f, initial=True)
        # Strict routes use the actual post-mount height, including on retries.
        if self.strict:
            return f
        end = time.monotonic() + 2.3
        watch = MotionWatch()
        try:
            while f.mounted and f.y - start < TRANSFER_LIFT and time.monotonic() < end:
                if watch.stalled_vertical(f, time.monotonic(), True):
                    f = self.recover_slow(f, self.spot, watch, vertical=True, takeoff=True)
                    break
                self.keys({vk.VK_SPACE})
                f = self.next(f)
        finally:
            self.keys()
        if f.mounted and f.y - start < TRANSFER_LIFT - 0.5:
            raise RetrySegment(f"传送后升空受阻，仅升高 {f.y - start:.1f} 米")
        self.log(f"传送后起飞 · 已升高 {f.y - start:.1f} 米")
        return f

    def navigate(self, route=None):
        f = self.d.wait(
            lambda a: a.mode == "play" and a.forward and a.mount >= 0,
            timeout=7,
            msg="未收到方向数据，请重连新版 Lua 模块",
        )
        require_flight(f)
        if self.departure and transfer_needs_lift(f, self.spot, route):
            if self.capture_check:
                f = self.capture_check(self, f) or f
            f = self.lift_off(f)
        self.log(f"前往{self.spot.title}  ·  水平距离 {self.spot.dist(f):.1f} m")
        pools = water.active(self.d)
        if route and pools and pools.zones:
            import safe_route
            points = (safe_route.departure_targets(route, f) if self.departure or self.live_start
                      else route.points[1:] or route.points)
            path = pools.path([f, *points], self.zones)
            if path:
                route = safe_route.Flight(path, self.departure)
        if route:
            self.report(self.replay(route, f), recorded=not hasattr(route, "knots"))
        else:
            self.report(self.approach(f, self.spot, keep_mount=self.transit))

    def approach(self, f, goal, keep_mount=False):
        if self.at_combat_station(f, goal):
            self.keys()
            return f
        pools = water.active(self.d)
        if pools and keep_mount and (path := pools.path([f, goal], self.zones)):
            import safe_route
            return self.replay(safe_route.Flight(path, self.departure), f, direct=True)
        if self.strict and keep_mount:
            # Unedited straight legs have no saved curve but still need the same
            # XYZ controller and arrival check, including vertical-only legs.
            from safe_route import Flight

            return self.replay(Flight([f, goal], False), f, direct=True)
        # Dismount as before, then close the last few metres on foot for a calibrated slot.
        precision = isinstance(goal, Spot) and goal.exact and not goal.members
        line = [XYZ(f.x, f.y, f.z), XYZ(goal.x, goal.y, goal.z)]
        vertical = any(vertical_runs(line))
        climb = any(vertical_runs(line, ascending=True))
        long_leg = math.hypot(goal.x - f.x, goal.z - f.z) > 52 or abs(goal.y - f.y) > 7
        launch_y = f.y
        want_ride = long_leg or f.mounted
        if self.needs_battle(f):
            f = self.finish_battle(f)
        if long_leg and f.mount == 0 and not f.in_battle:
            f = self.restore_ride(f, goal, initial=True)
        start = time.monotonic()
        progress = last_report = start
        best = math.inf
        watch = MotionWatch()
        settle = None
        last_sector = None
        dismounted = False
        interruption = getattr(self.d, "interrupted", 0)
        while True:
            if self.capture_check and (resume := self.capture_check(self, f)) is not None:
                if self.resume_nearest:
                    self.resume_nearest = False
                    path = Path(line, preserve=True)
                    _, f = self.rejoin(path, resume, minimum=path.nearest_flat(f))
                else:
                    f = resume
                start = progress = time.monotonic()
                best, last_sector, settle = math.inf, None, None
                watch = MotionWatch()
                continue
            f = self.next(f)
            now = time.monotonic()
            if interruption != getattr(self.d, "interrupted", 0):
                interruption = self.d.interrupted
                start = progress = now
                best, last_sector, settle = math.inf, None, None
                watch = MotionWatch()
            if now - start >= 85:
                raise RetrySegment("移动超时")
            dx, dz = goal.x - f.x, goal.z - f.z
            dist = math.hypot(dx, dz)
            if self.at_combat_station(f, goal):
                self.keys()
                return f
            dy = goal.y - f.y
            flying = f.mounted
            if flying and floor_limited(f, goal.y):
                dy = 0
            if self.needs_battle(f) and (dist > 5 or abs(dy) > 5):
                f = self.finish_battle(f)
                progress = time.monotonic()
                watch.sample = last_sector = None
                best = math.inf
                continue
            if (recovered := self.check_walk(f, now)) is not None:
                f = recovered
                best, progress, last_sector = math.inf, time.monotonic(), None
                watch = MotionWatch()
                continue
            if self.leaving_combat and (dist > 5 or abs(dy) > 5):
                self.sprint(f, toward(f, goal) if dist > 1 else (), dist, now)
                continue
            if flying and climb and dy > 0.8:
                climb = False
                f = self.vertical_climb(f, line[-1])
                progress = time.monotonic()
                best, last_sector, watch = math.inf, None, MotionWatch()
                continue
            if flying and vertical:
                landed = self.route_plunge(f, line[-1])
                if landed is not None:
                    vertical = False
                    f = landed
                    dismounted = not f.mounted
                    if dismounted and abs(f.y - goal.y) > 7:
                        raise RetrySegment("垂直下降未到达目标高度")
                    progress = time.monotonic()
                    best, last_sector, watch = math.inf, None, MotionWatch()
                    continue
            if (not dismounted and want_ride and not flying and (dist > 5 or abs(dy) > 5)
                    and not short_ground_leg(f, [goal])):
                launch_y = max(launch_y, f.y)
                f = self.restore_ride(f, goal)
                progress = time.monotonic()
                best = math.inf
                last_sector = None
                watch.sample = None
                continue
            if now - last_report >= 1.25 or best == math.inf:
                self.log(
                    f"{'飞行' if flying else '地面'}  X {f.x:.1f}  Y {f.y:.1f}  Z {f.z:.1f}  ·  剩余 {dist:.1f} m  高差 {dy:+.1f} m"
                )
                last_report = now
            if flying and self.transit and dist <= 2.8 and dy <= 5:
                self.keys()
                return f
            error = math.hypot(dist, max(0, dy) if self.transit and flying else dy)
            if error < best - 0.5:
                best = error
                progress = now
            if f.mounted and dist <= 5 and abs(dy) <= 5 and not dismounted and not keep_mount:
                self.keys()
                f = self.dismount()
                dismounted = True
                watch = MotionWatch()
                progress = time.monotonic()
                best = math.inf
                continue
            if (
                dist <= (1.5 if precision and not f.mounted else 5)
                and abs(dy) <= 5
                and not (self.transit and flying)
            ):
                self.keys()
                watch.sample = None
                if settle is None:
                    settle = now
                if now - settle > 0.35:
                    return f
                continue
            settle = None
            if not flying and dist < 4 and abs(dy) > 5:
                self.keys()
                if now - progress > WALK_STALL:
                    if self.transit:
                        if dist > 0.85:
                            f = self.jump_obstacle(f, toward(f, goal))
                            best, progress, last_sector = math.inf, time.monotonic(), None
                            watch = MotionWatch()
                            continue
                        raise RetrySegment(f"地面无法接近目标，高差 {dy:+.1f} 米")
                    raise RuntimeError(f"水平位置已接近，但高差 {dy:+.1f} m，停止移动")
                continue
            if flying and dist <= (2.8 if self.transit else 3.5):
                watch.sample = None
            vertical_stall = watch.stalled_vertical(
                f, now, dist <= (2.8 if self.transit else 3.5) and abs(dy) > 5,
                -1 if dy < 0 else 1,
            )
            if (
                vertical_stall
                or now - progress > 2.3
                or (
                    dist > ((2.8 if self.transit else 5) if flying else 0)
                    and (flying or not self.transit)
                    and watch.slow(
                        f,
                        now,
                        advancing=bool(self.held & MOVE_DIRECTIONS),
                        ride_seq=self.ride_seq,
                        boosting=not f.boost_ready or now - self.last_boost < f.sprint_duration,
                    )
                )
            ):
                if flying and not vertical_stall and dist >= (2.8 if self.transit else 5):
                    f, resumed = self.check_flight_input(f, watch)
                    if resumed:
                        progress = time.monotonic()
                        continue
                self.keys()
                if flying and not vertical_stall and dist < (2.8 if self.transit else 5):
                    raise RetrySegment("升降受阻，未达到目标高度")
                if self.transit and not flying:
                    f = self.jump_obstacle(f, toward(f, goal))
                    watch = MotionWatch()
                else:
                    f = self.recover_slow(f, goal, watch, vertical=vertical_stall)
                if self.transit and f.mounted:
                    launch_y = f.y
                last_sector = None
                best = math.inf
                progress = time.monotonic()
                continue
            # Select camera-relative WASD, with a dead band at 22.5 degree boundaries.
            if flying and dist <= (2.8 if self.transit else 3.5):
                self.keys(flight_keys(f, goal, set(), exact=True))
                continue
            angle = heading(f, goal) / (math.pi / 4)
            sector = round(angle) % 8
            if last_sector is not None and abs((angle - last_sector + 4) % 8 - 4) < 0.59:
                sector = last_sector
            last_sector = sector
            keys = {ord(k) for k in DIRECTIONS[sector]}
            if flying:
                keys = flight_keys(
                    f,
                    goal,
                    keys,
                    exact=keep_mount and (not self.transit or watch.clearance_sign < 0),
                    launch_y=None if self.transit or self.departure else launch_y,
                    minimum=launch_y if self.transit else None,
                )
                if self.transit:
                    keys.discard(vk.VK_CONTROL)
                    if dist <= 3.5:
                        keys.update(toward(f, goal))
                self.keys(watch.steer(f, keys))
                if not f.boost_ready:
                    self.boost_armed = True
                if (
                    f.boost_ready
                    and len(watch.cruise) >= 2
                    and self.boost_armed
                    and now - self.last_boost > f.sprint_duration
                    and dist > 55
                    and now - start > 0.5
                    and error - best < 1
                    and abs(f.forward[1]) < 0.45
                ):
                    self.log("飞行加速就绪，按 Shift")
                    self.d.key(vk.VK_SHIFT)
                    self.last_boost = now
                    self.boost_armed = False
            else:
                self.sprint(f, keys, dist, now)
