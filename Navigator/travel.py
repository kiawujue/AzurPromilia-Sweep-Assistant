"""Short range position feedback for an optional last leg. No game writes."""

import math
from recovery import clock as time
from collections import deque
from dataclasses import dataclass, replace

import win32api
import win32con as vk

import airpath
import background
import ground_route
import route_preview
import terrain_routes
import water
from aiming import active_attacker
from following import (
    FLIGHT_HEIGHT,
    FOOT_HEIGHT,
    FOOT_RADIUS,
    MOUNT_DISTANCE,
    PLUNGE_HEIGHT,
    PLUNGE_RADIUS,
    XYZ,
    Path,
    bearing,
    bend,
    floor_limited,
    mix,
    project,
    vertical_runs,
)
from model import Spot, alive, site_count, status_for
from userdata import DEFAULT_STRICT_HEIGHT


def flight_feet(f):
    """A navigation-only view. Keep the source frame for combat and pickup."""
    if not f.mounted or not getattr(f, "mount_feet", None) or f.tracking_feet:
        return f
    x, y, z = f.mount_feet
    return replace(f, x=x, y=y, z=z, tracking_feet=True)


class SpawnGone(RuntimeError):
    pass


class CombatStalled(RuntimeError):
    """No verified way to finish an encounter before resuming travel."""


class RetrySegment(RuntimeError):
    """Release local controls and let the sweep replay from its planned transfer."""


class NewFlightTarget(Exception):
    """Return to generation when a live floor replaces the estimated pin."""

    def __init__(self, frame):
        self.frame = frame


class ReplanFlight(Exception):
    """A generated edge no longer describes the live flight."""

    def __init__(self, frame, reason, *, resume_index=None):
        super().__init__(reason)
        self.frame = frame
        self.resume_index = resume_index


class ReplanLanding(ReplanFlight):
    """The arrival candidate was reached but the live drop is still obstructed."""


class ReplanStall(ReplanFlight):
    def __init__(self, frame, reason, toward):
        super().__init__(frame,reason)
        self.toward = toward


class SectionBlocked(RetrySegment):
    """No checked continuation from this transfer. Try a different approach."""


class DepartureBlocked(RetrySegment):
    """A confirmed departure failure must not send us back to the same pad."""


class FlightStalled(RetrySegment):
    """No progress on a checked flight after local steering and repair."""

    def __init__(self, message, *, edge=None, departure=False):
        super().__init__(message)
        self.edge = edge
        self.departure = departure


ChestFlightStalled = FlightStalled


class SurfaceBlocked(Exception):
    """The optional shortcut stalled. Rejoin flight from this live frame."""

    def __init__(self, frame):
        self.frame = frame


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


MOUNT_GROUND_CHECK = 0.90
MOUNT_HOLD_SECONDS = 3.0  # Allow an airborne jump or delayed transition to finish.
TRANSFER_MOUNT_DELAY = 0.85
WALK_STALL = 0.75
REJOIN_RADIUS = 3.0
SPAWN_RADIUS = 3.0
SPAWN_DROP_HEIGHT = 100.0
JUMP_PRESS = 0.035
JUMP_INTERVAL = 0.09
OBSTACLE_LIMIT = 12.0
MOUNT_RETRIES = 1
DISMOUNT_RETRIES = 2
DISMOUNT_ACK = 0.60  # After key-up. T itself takes about 0.1 s.
WALK_DISMOUNT_SPEED = 2.0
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

    if getattr(frame, "surface_nav", False) is True:
        # Compare the local mesh from the actual transfer position before
        # calling mount(). A default vertical pair is not a required climb.
        if frame.mounted:
            return False
        if goal.y is not None and ground_route.eligible(XYZ(frame.x,frame.y,frame.z), goal, False):
            return False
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


def view_grade(f, keys):
    """Vertical metres per horizontal metre along the camera-relative input."""
    if not f.forward:
        return 0.
    x, y, z = f.forward
    forward = int(87 in keys) - int(83 in keys)
    side = int(68 in keys) - int(65 in keys)
    return forward*y / (max(.25, math.hypot(x,z)) * max(1., math.hypot(forward,side)))


def flight_keys(f, goal, keys, *, exact=False, launch_y=None, minimum=None):
    """Compensate camera pitch for the next short leg, then close vertical error."""
    dist = math.hypot(goal.x - f.x, goal.z - f.z)
    # Stop horizontal input before the final vertical correction.
    keys = set(keys) if dist > (1.5 if exact else 3.5) else set()
    projected_rise = min(6, dist) * view_grade(f, keys)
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
    rise = min(6, dist) * view_grade(f, keys)
    dy = goal.y - f.y
    error = dy - rise
    limit = 0.55
    if rise*dy > 0 and abs(error) <= limit:
        return keys
    if dy > 0.8 or (abs(dy) <= 0.8 and error > limit):
        keys.add(vk.VK_SPACE)
    elif (dy < -0.8 or error < -limit) and not f.mount_floor:
        keys.add(vk.VK_CONTROL)
    return keys


# With W alone the tested mount stayed level at 29 degrees, followed the
# view at 32..61, and coasted for roughly another third of a second.
PITCH_ON = 32.
PITCH_LIMIT = 62.
AUTO_FLIGHT_HOLD = 3.


class FlightView:
    """Follow a line using the camera actually reported on each fresh frame."""

    def __init__(self):
        self.sent = -math.inf
        self.seq = None
        self.feedback = background.CameraFeedback()
        self.chest_guide = False
        self.tracking = False
        self.pending_yaw = None
        self.sent_from = None

    @staticmethod
    def guide_yaw(f, a, b):
        """Correct lateral error with a small turn, independent of the grade."""
        run = a.flat(b)
        if run < FOOT_RADIUS:
            return None
        ux, uz = (b.x-a.x)/run, (b.z-a.z)/run
        # Positive is to the right of the directed edge. Intercept the
        # centre line ahead of the feet, even when the vertex is very close.
        side = (f.x-a.x)*uz - (f.z-a.z)*ux
        ahead = (b.x-f.x)*ux + (b.z-f.z)*uz
        if ahead <= 0 or abs(side) > 3.:
            return None
        correction = math.atan2(side, max(4., min(8., ahead)))
        limit = math.radians(22)
        return bearing(a,b) - max(-limit, min(limit, correction))

    @staticmethod
    def guide_pitch(f, a, b, pitch):
        """Base pitch is the slope of the active, collision-checked edge."""
        run = a.flat(b)
        if run < FOOT_RADIUS:
            return None
        rise = b.y-a.y
        angle = math.degrees(math.atan2(rise,run))
        along = ((f.x-a.x)*(b.x-a.x)+(f.z-a.z)*(b.z-a.z))/(run*run)
        error = a.y + rise*max(0.,min(1.,along))-f.y
        left = run*(1.-along)
        remaining = b.y-f.y
        # Do not aim down at a passed crest, or up at a passed trough.
        if abs(remaining) < .5 or (rise*remaining < 0 and abs(error) <= 2.):
            return 0.
        if rise*remaining > 0 and abs(angle) >= 30.:
            trim = math.degrees(math.atan2(error, max(8.,min(22.,left))))
            desired = angle + max(-6., min(6.,trim))
            return math.copysign(min(67.,max(30.9,abs(desired))),angle)
        if abs(angle) < 1. and abs(error) < 1.1:
            return 0.
        # Below 30 degrees W stays level. Repeatedly crossing the camera
        # threshold interrupts the drive on some mounts. Keep a stable
        # view of the slope and close the vertical error with Space/Ctrl.
        return max(-24.,min(24.,angle))

    @staticmethod
    def pitch_target(f, a, b, pitch, *, preview=False):
        run = a.flat(b)
        rise = b.y-a.y
        left = run if preview else b.flat(f)
        if left < FOOT_RADIUS or run < FOOT_RADIUS:
            return None
        # The saved grade is stable at a bend. Farther away, aim through the
        # remaining height so a late climb or dive corrects itself in flight.
        angle = math.degrees(math.atan2(rise, run))
        if not preview and rise and (b.y-f.y)*rise <= 0:
            # Boarding can already clear the top of the first ramp.
            return 0.
        if not preview and left >= 4 and rise:
            angle = math.degrees(math.atan2(b.y-f.y, left))
        if not preview and left < 5 and (b.x-f.x)*f.forward[0]+(b.z-f.z)*f.forward[2] < 0:
            return 0.
        # W stays level inside the dead zone. Cross it deliberately on a
        # ramp, with hysteresis so two samples cannot flap across the limit.
        threshold = 27 if angle*pitch > 0 and abs(pitch) >= 31 else 29
        if abs(angle) >= threshold and a.distance(b) >= 5:
            return math.copysign(min(PITCH_LIMIT, max(PITCH_ON, abs(angle))), angle)
        return max(-25., min(25., angle))

    def aim(self, f, points, index, now, *, at_rest, yaw=None, gain=.112):
        if not f.forward or f.locked:
            return
        x, y, z = f.forward
        if math.hypot(x,z) < .1:
            return
        pitch = math.degrees(math.atan2(y, math.hypot(x,z)))
        target = None
        if points:
            edge = index
            # Use a vertical launch to face the next horizontal leg.
            while edge < len(points)-1 and points[edge-1].flat(points[edge]) < FOOT_RADIUS:
                edge += 1
            a, b = points[edge-1:edge+1]
            start, end = points[index-1:index+1]
            vertical = (self.tracking and f.mounted and start.flat(end) < FOOT_RADIUS
                        and abs(end.y-start.y) > max(.5,start.flat(end))
                        and abs(end.y-f.y) > 1. and end.flat(f) <= FOOT_RADIUS)
            if vertical:
                # A vertical segment has no yaw. Use the exit heading or
                # keep the current heading during the final descent.
                yaw = bearing(a,b) if a.flat(b) >= FOOT_RADIUS else math.atan2(x,z)
                target = math.copysign(PITCH_LIMIT,end.y-f.y)
            elif a.flat(b) < FOOT_RADIUS or (not self.tracking and edge == index and b.flat(f) < FOOT_RADIUS):
                return
            elif yaw is None or edge != index:
                yaw = bearing(a,b)
            if f.mounted and not vertical:
                if self.chest_guide and edge == index:
                    target = self.guide_pitch(f, a, b, pitch)
                else:
                    target = self.pitch_target(f, a, b, pitch, preview=edge != index)
        if yaw is None:
            return
        if not f.mounted and abs(pitch)>30:
            target = -10.
        turn = yaw_delta(f, yaw)
        dy = 0. if target is None else pitch-target
        if abs(turn) <= (1. if self.tracking else 2.5):
            turn = 0.
        # Follow shallow slopes too. Keep just the small jitter band so a
        # gentle ascent followed by a descent still changes camera pitch.
        if abs(dy) <= (1. if self.tracking else 2.5) and not (
                target and abs(target) >= PITCH_ON and abs(pitch)<31):
            dy = 0.
        if not turn and not dy:
            return
        if now-self.sent < (.075 if self.tracking else .14) or f.seq == self.seq:
            return (0, 0)
        # Send a single large turn. Chopping a U-turn into small drags
        # changes the camera-relative WASD sector on every other frame.
        if now-self.sent > 1.2:
            self.feedback = background.CameraFeedback()
        self.sent, self.seq = now, f.seq
        dx = turn * (.96 if abs(turn) >= 12. else .76)
        return round(dx/gain), round(max(-103., min(103.,dy))/.112)

    def pan(self, driver, log, f, now, points, index=1, *, yaw=None, gain=.1, at_rest=False):
        """Share the actual camera command and expected turn across navigation modes."""
        delta = self.aim(f, points, index, now, at_rest=at_rest, yaw=yaw, gain=gain)
        if not delta:
            self.pending_yaw = None
            return 0.
        if delta == (0, 0):
            # Hold the same heading through the delayed camera sample.
            # Never issue another mouse command on an unadvanced frame.
            if self.pending_yaw is not None and not f.locked and now-self.sent < .18:
                if (f.seq != self.seq and self.sent_from is not None
                        and abs(yaw_delta(f, self.sent_from)) < .6):
                    # The boarding animation may ignore a large drag.
                    # Choose WASD from the observed bearing in that case.
                    self.pending_yaw = None
                    return 0.
                return math.radians(yaw_delta(f, self.pending_yaw))
            return 0.
        dx, dy = delta
        check_yaw = dx and (not self.chest_guide or abs(dx*gain) >= 3.)
        flying = self.chest_guide and f.mounted
        if (background.enabled and background.channel.pid and (check_yaw or flying and abs(dy) >= 80)
                and self.feedback.recover(f, log, flying=flying)):
            self.pending_yaw = None
            return 0.
        if dy:
            driver.turn(dx, dy)
        else:
            driver.turn(dx)
        pan = math.radians(dx*gain) if self.feedback.misses == 0 else 0.
        self.sent_from = math.atan2(f.forward[0], f.forward[2])
        self.pending_yaw = self.sent_from+pan if pan else None
        return pan


@dataclass
class FlightRoute:
    """Replay state has only geometry and arrival tolerances, no query channel."""

    path: Path
    end: float
    arrival: tuple | None

    def retarget(self, frame, progress, point):
        old = self.path
        points = ground_route.destination(old.points,point)
        moved_gate = len(points) > 2 and points[-2] != old.points[-2]
        start = old.marks[-3 if moved_gate else -2]
        if progress >= start:
            keep_gate = moved_gate and progress < old.marks[-2] and point.flat(frame) > 3.
            points = [XYZ(frame.x,frame.y,frame.z), *points[-2 if keep_gate else -1:]]
            progress = 0.
        self.path = Path(points,preserve=True,strict=True,strict_height=old.strict_height,
                         vertices=points[1:-1])
        self.end = self.path.length
        return progress


class FlightStillness:
    """Measure actual foot displacement, including short gaps between corrections."""

    def __init__(self):
        self.anchor = self.previous = self.last_press = None

    def observe(self, f, keys, *, pulsed=False):
        stamp = f.motion_ms
        moving = keys.intersection(MOVE_DIRECTIONS | {vk.VK_SPACE, vk.VK_CONTROL})
        if moving:
            self.last_press = stamp
        if (stamp is None or f.in_battle is not False or not f.mounted
                or not moving and (not pulsed or self.last_press is None
                                   or not 0<=stamp-self.last_press<=500)):
            self.anchor = self.previous = self.last_press = None
            return 0.
        previous = self.previous
        self.previous = stamp
        if (self.anchor is None or not 0 <= stamp-previous <= 500
                or self.anchor.mount_entity != f.mount_entity or self.anchor.world != f.world
                or math.dist((self.anchor.x,self.anchor.y,self.anchor.z),(f.x,f.y,f.z)) >= .5):
            self.anchor = f
        return (stamp-self.anchor.motion_ms)/1000.


class FlightMotion:
    """Estimate coasting from position samples taken on the game's clock."""

    def __init__(self):
        self.previous = self.step_start = None
        self.vertical = self.horizontal = self.launch = 0.0
        self.vx = self.vz = 0.0
        self.origin = None
        self.lifting = True
        self.free_flight = 0.0
        self.slope_start = None
        self.last_correction = 0, -math.inf
        self.run_on = 0.
        self.idle_hold = None
        self.brake_drift = None
        self.last_resume = None
        self.drive_loss = 0
        self.height_key = self.last_height_key = None
        self.height_since = self.height_off = -math.inf
        self.vertical_release = None

    def trim_altitude(self, f, keys, a, b, now, *, column=False, docking=False):
        """Limit vertical input independently of the held direction and camera."""
        key = (vk.VK_SPACE if vk.VK_SPACE in keys else
               vk.VK_CONTROL if vk.VK_CONTROL in keys else None)
        if self.height_key is not None and key != self.height_key:
            self.height_off = now
            self.height_key = None
        if key is None:
            return
        sign = 1 if key == vk.VK_SPACE else -1
        run = a.flat(b)
        vertical = column or not keys.intersection(MOVE_DIRECTIONS)
        error = b.y-f.y
        rate = 0.
        if not vertical and not docking and run >= FOOT_RADIUS and b.flat(f) > 3.:
            ux, uz = (b.x-a.x)/run, (b.z-a.z)/run
            slope = (b.y-a.y)/run
            along = min(run, max(0., (f.x-a.x)*ux+(f.z-a.z)*uz))
            error = a.y+slope*along-f.y
            rate = slope*max(0., self.vx*ux+self.vz*uz)
        # Measure closure relative to the current slope. A key-up does not
        # instantly cancel a climb, especially just before levelling out.
        closing = sign*(self.vertical-rate) if self.step_start is not None else 0.
        gap = sign*error
        if vertical:
            # A shaft is one continuous hold until the measured stopping
            # distance reaches its exit. Never cycle it on a timer. Coast
            # through the remaining distance without re-pressing on decay.
            if self.vertical_release == b and self.step_start is not None and abs(self.vertical) <= .45:
                self.vertical_release = None
            coast = self.vertical_release == b
            if closing > 1.2 and gap <= closing*(.08+min(.30, .028*closing)):
                self.vertical_release = b
                coast = True
        else:
            self.vertical_release = None
            duration = .26 if gap > 2.5 else .16
            wait = .32 if key == self.last_height_key else .72
            if (self.step_start is not None and sign*rate>1.8 and gap>.7
                    and b.flat(f)>7. and closing<1.5):
                # At 10 m/s on a 20° ramp the guide climbs ~3.6 m/s,
                # while W alone stays level. Shorten the gap between
                # same-direction trims only while falling behind the grade.
                duration = .38
                if key==self.last_height_key:
                    wait = .13
            coast = (now-self.height_off < wait or gap <= max(.20, closing*.30)
                     or self.height_key is not None and now-self.height_since >= duration)
        if coast:
            keys.discard(key)
            if self.height_key is not None:
                self.height_off = now
                self.height_key = None
            return
        if self.height_key is None:
            self.height_since = now
            self.height_key = self.last_height_key = key

    def resume_needed(self, f, held, desired, *, stalled=False):
        """Detect a cancelled movement action while there is still forward speed."""
        old = self.step_start
        if (old is None or not held or desired != held
                or not f.mounted or f.mount_entity != old.mount_entity or f.world != old.world
                or f.motion_ms is None or old.motion_ms is None
                or not 0 < f.motion_ms-old.motion_ms <= 260
                or f.mount_speed is None or old.mount_speed is None
                or f.in_battle is not False or f.swimming or f.walk_enabled is False
                or f.top_page not in ("", "pageMainCity")):
            self.drive_loss = 0
            return False
        # A ramp trades horizontal for vertical speed. A controller losing
        # the held action instead decelerates on both axes over several ticks.
        loss = old.mount_speed - f.mount_speed
        dropping = (loss >= .65 and loss*1000 >= 7*(f.motion_ms-old.motion_ms)
                    and math.hypot(f.mount_speed,self.vertical) < 8.1)
        self.drive_loss = self.drive_loss+1 if dropping else 0
        if not stalled and (not dropping or self.drive_loss < 2 and loss < 1.2):
            return False
        if self.last_resume and f.motion_ms-self.last_resume.motion_ms < (430 if stalled else 300):
            return False
        self.last_resume = f
        self.drive_loss = 0
        return True

    def moving_after_brake(self, f, held):
        """Check for sustained uncommanded travel after tapping the brake."""
        old = self.step_start
        if (held or old is None or f.in_battle is not False or f.swimming
                or f.walk_enabled is False or f.mount_entity != old.mount_entity
                or f.current != old.current or f.world != old.world
                or f.motion_ms is None or old.motion_ms is None
                or not 0 < f.motion_ms - old.motion_ms <= 260
                or min(f.mount_speed or 0, old.mount_speed or 0) < 5
                or f.mount_speed < old.mount_speed - .35 or not f.forward):
            self.brake_drift = None
            return False
        dx, dz = f.x-old.x, f.z-old.z
        fx, _, fz = f.forward
        speed = math.hypot(dx, dz) * 1000 / (f.motion_ms-old.motion_ms)
        along = dx*fx + dz*fz
        if speed < 4 or abs(along) < .75 * math.hypot(dx, dz) * max(.25, math.hypot(fx, fz)):
            self.brake_drift = None
            return False
        # A reversal starts a new observation window. One delayed frame
        # or ordinary deceleration after key-up must never prompt a tap.
        if self.brake_drift is None or self.brake_drift[0] != (along < 0):
            self.brake_drift = along < 0, old.motion_ms, 0
        reverse, start, samples = self.brake_drift
        self.brake_drift = reverse, start, samples + 1
        return samples + 1 >= 3 and f.motion_ms - start >= 400

    def lost_movement(self, f, keys):
        """Detect a held direction with no response across fresh game ticks."""
        old = self.step_start
        if (not keys or old is None or f.motion_ms is None or old.motion_ms is None
                or not 0 < f.motion_ms - old.motion_ms <= 260
                or f.in_battle is not False or f.swimming or f.walk_enabled is False
                or (f.mount_speed or 0.) > .25 or self.horizontal > .25 or abs(self.vertical) > .25):
            self.idle_hold = None
            return False
        if self.idle_hold is not None:
            held, start = self.idle_hold
            if (keys == held and start.mount_entity == f.mount_entity
                    and math.dist((start.x,start.y,start.z),(f.x,f.y,f.z)) < .075):
                return f.motion_ms - start.motion_ms >= 550
        self.idle_hold = frozenset(keys), f
        return False

    def slope(self, f, keys, a, b, closing, height, now):
        """Let camera-guided travel supply the grade, then correct measured drift."""
        dx, dz = b.x-a.x, b.z-a.z
        run = max(.1, math.hypot(dx,dz))
        grade = (b.y-a.y)/run
        along = min(run,max(0., ((f.x-a.x)*dx+(f.z-a.z)*dz)/run))
        error = a.y + grade*along - f.y
        pitch = view_grade(f, keys)
        if self.slope_start is None or self.slope_start[0] != b:
            self.slope_start = b, now
            self.last_correction = 0, -math.inf
        # A camera-guided dive can exceed 8 m/s vertically. Judge it by
        # cross-track drift before applying the manual climb-rate limit.
        speed = max(0., closing)
        predicted = error + .23*(grade*speed-self.vertical)
        guided = grade*pitch > 0 and abs(pitch-grade) <= max(.06,.36*abs(grade))
        if guided:
            band = height*math.hypot(1, grade)
            # After a U-turn the mount can start climbing before its body
            # rotates into the new bearing. Catch that lead on the first
            # reliable samples instead of waiting for a full metre of drift.
            turning = (speed < 1 and grade*self.vertical > 0 and abs(self.vertical) > 3
                       and error*grade < 0 and abs(predicted) > 1.5*band)
            if not turning and now-self.slope_start[1] < .35 and abs(error) <= band:
                return
            if not turning and grade*self.vertical > 0:
                if (abs(error) <= band or abs(predicted) <= band
                        or abs(predicted) < abs(error) and predicted*error > 0):
                    return
        desired = grade*(speed if guided and grade*self.vertical > 0 else max(2.8, speed))
        if speed > 1 and abs(predicted) <= height*.8 and (
                abs(self.vertical-desired) < 1.5 or grade*self.vertical>0 and grade*pitch>0):
            return
        # The current pitch persists while steering. Do not alternate
        # opposite impulses just because the measured speed briefly overshoots.
        rate = desired + 2*error
        if not guided:
            rate = min(5., max(-5., rate))
        correction = rate-self.vertical
        previous, when = self.last_correction
        # Boost can change the sampled climb rate within a single tick.
        # Give the previous input time to settle before reversing it.
        if previous*correction < 0 and now-when < .26 and abs(error) < 2*height:
            return
        if correction > 1.35 and (grade >= 0 or predicted > height and error > height*.5):
            keys.add(vk.VK_SPACE)
            self.last_correction = 1, now
        elif correction < -1.35 and (grade <= 0 or predicted < -height and error < -height*.5) and not f.mount_floor:
            keys.add(vk.VK_CONTROL)
            self.last_correction = -1, now

    def observe(self, f, now, *, released=False, max_interval=0.26):
        previous, self.previous = self.previous, (f, now)
        self.step_start = None
        if not released:
            self.run_on = 0.
        if previous is not None:
            old, then = previous
            dt = MotionWatch.elapsed(old, f, now - then)
            if (0.025 <= dt <= max_interval and old.mount == f.mount
                    and getattr(old, "tracking_feet", False) == getattr(f, "tracking_feet", False)):
                # Discard implausible jumps and give the latest sample most
                # of the weight so the first release is not a frame late.
                vy = (f.y - old.y) / dt
                vh = math.hypot(f.x - old.x, f.z - old.z) / dt
                if abs(vy) <= 22 and vh <= 32:
                    self.step_start = old
                    # On a vertical launch the sampled speed lags the speed
                    # at key-up by about one frame. Only lead acceleration.
                    gain = vy - self.vertical
                    self.launch = max(-4, min(4, 1.4 * gain)) if gain * vy > 0 else 0
                    self.vertical = 0.8 * vy + 0.2 * self.vertical
                    # A long hold of W can switch on mounted auto-flight.
                    # Distinguish it from the brief run-out after key-up by
                    # requiring sustained, non-decelerating forward motion.
                    forward = f.forward
                    # The speed reported by the mount is much less noisy
                    # than finite differences while the body is turning.
                    facing = (math.hypot(forward[0],forward[2]) if forward else 0.)
                    advance = ((f.x-old.x)*forward[0]+(f.z-old.z)*forward[2]) if forward else 0.
                    # mount_speed is horizontal. In a 62 degree dive it
                    # stays below 5 m/s even at full forward speed.
                    threshold = max(3., 5*facing)
                    if (released and facing > .1 and (getattr(f, "mount_speed", None) or 0) > threshold
                            and (getattr(old, "mount_speed", None) or 0) > threshold and f.mount_speed >= old.mount_speed-.35
                            and advance > .60*vh*dt*facing):
                        self.run_on += min(.13, dt)
                    else:
                        self.run_on = 0.
                    if (released and facing > .1 and vh >= 4.0 and vh >= 0.90 * self.horizontal
                            and advance > 0.78 * vh * dt * facing):
                        # A single long sample during a reward or actor scan
                        # never proves that movement continued after key-up.
                        self.free_flight += min(dt, 0.35)
                    else:
                        self.free_flight = 0.0
                    self.horizontal = 0.8 * vh + 0.2 * self.horizontal
                    self.vx = 0.8 * (f.x-old.x) / dt + 0.2 * self.vx
                    self.vz = 0.8 * (f.z-old.z) / dt + 0.2 * self.vz
                    return
        self.vertical = self.horizontal = self.launch = 0.0
        self.vx = self.vz = 0.0
        self.free_flight = 0.0
        self.run_on = 0.

    @property
    def auto_flying(self):
        return self.free_flight >= 0.45

    def takeoff(self, f, a, b):
        """Let boarding supply height on an initial level or rising section."""
        if self.origin is None:
            self.origin = XYZ(f.x, f.y, f.z)
        if (self.origin.flat(f) > 9 or b.y < a.y - 0.25
                or b.y < self.origin.y - 3.5):
            # A real descent into a cave must take over immediately.
            self.lifting = False
        return self.lifting

    def clears_launch(self, f, gate, *, short):
        """Predict the first vertical rise while the mount starts accelerating."""
        rise = max(0, self.vertical + self.launch)
        lead = min(1.7, 0.31 * rise)
        if short and self.vertical > 2:
            # Short generated takeoffs begin with a strong upward impulse.
            # Turn into the outgoing chord as soon as the observed climb can
            # cover this first gate. Keep the tighter lead on tall columns.
            lead = min(4.6, 0.27 * rise + rise * rise / 27)
        return f.y + lead >= gate.y - 0.2

    def brake_rise(self, f, gate, outgoing):
        """Counter a measured launch impulse only above a shallow exit."""
        if f.mount_floor or self.vertical < 3.5 or f.y < gate.y:
            return False
        # Lead along the new chord, never counter a climb the path needs.
        run = gate.flat(outgoing)
        if run < 4 or outgoing.y - gate.y > .22 * run:
            return False
        ahead = min(1, (gate.flat(f) + 5) / run)
        required = gate.y + ahead * max(0, outgoing.y - gate.y)
        return f.y + .30 * self.vertical > required + 1.6

    @staticmethod
    def steep(a, b):
        # The mount rises much more slowly when it is also moving forward.
        return abs(b.y-a.y) >= 0.72 * a.flat(b) and abs(b.y-a.y) > 0.01

    def crossed_turn(self, f, gate, tolerance, radius=1.5):
        """Check the same turn cylinder between consecutive motion samples."""
        a = self.step_start
        if (a is None or a.world != f.world or a.mount_entity != f.mount_entity
                or a.current != f.current or a.in_battle or f.in_battle):
            return False
        # Clip to the allowed height first, then minimize horizontal
        # distance on that interval. Independent XZ and Y minima can occur
        # at different times, notably on a dive past a low ceiling.
        lo, hi = 0., 1.
        dy = f.y - a.y
        if abs(dy) > 1e-6:
            t = (gate.y - a.y) / dy
            h = tolerance / abs(dy)
            lo, hi = max(lo, t-h), min(hi, t+h)
            if lo > hi:
                return False
        elif abs(gate.y - a.y) > tolerance:
            return False
        dx, dz = f.x - a.x, f.z - a.z
        x, z = gate.x - a.x, gate.z - a.z
        u = min(hi, max(lo, (x*dx + z*dz) / max(1e-8, dx*dx + dz*dz)))
        return math.hypot(x - u*dx, z - u*dz) <= radius

    def approach_turn(self, f, vertex, radius):
        """Aim against sideways drift and bound the next horizontal input."""
        dx, dz = vertex.x-f.x, vertex.z-f.z
        distance = math.hypot(dx, dz)
        if distance <= radius:
            return vertex, 0.
        ux, uz = dx/distance, dz/distance
        closing = self.vx*ux + self.vz*uz
        # Compensate sideways motion only. Subtracting all velocity can
        # put the aim behind the rider just before a sharp turn.
        lead = min(.22, distance / max(1., self.horizontal))
        aim = XYZ(vertex.x - (self.vx-closing*ux)*lead, vertex.y,
                  vertex.z - (self.vz-closing*uz)*lead)
        room = distance - radius*.65 - max(0., closing)*.22
        if room <= 0:
            return aim, 0.
        # A fresh sample always supersedes this limit. If it arrives late,
        # release WASD before a short correction runs past the waypoint.
        return aim, max(.045, min(.24, room / max(7., self.horizontal)))

    def pitch(self, f, keys, target_y, tolerance, *, column=False):
        # The mount keeps climbing/diving after key-up. Release while the
        # measured momentum can still carry it to the requested height.
        error = target_y - f.y
        vertical = self.vertical + (self.launch if column else 0)
        # Releasing horizontal input removes the mount's climb-speed cap.
        # Account for this while braking into a crest or a cave entrance.
        horizon = 0.29 if keys else 0.40 if self.horizontal > 3 else 0.34
        if column and not keys and abs(vertical) >= 7:
            horizon = 0.36
        coast = vertical * horizon
        band = min(tolerance, 0.8)
        if error > band and error - coast > band:
            keys.add(vk.VK_SPACE)
        elif error < -band and error - coast < -band and not f.mount_floor:
            keys.add(vk.VK_CONTROL)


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


def toward(f, goal, pan=0.):
    sector = round((heading(f, goal)-pan) / (math.pi / 4)) % 8
    return {ord(k) for k in DIRECTIONS[sector]}


def exit_headings(f, goal):
    """Reachable bearings without moving the camera inside a narrow pocket."""
    if not f.mount_feet or not f.forward or math.hypot(f.forward[0], f.forward[2]) < .1:
        return ()
    start = XYZ(*f.mount_feet)
    angle = math.atan2(f.forward[0], f.forward[2])
    candidates = []
    for i, direction in enumerate(DIRECTIONS):
        if abs(f.forward[1]) >= .48 and ("W" in direction or "S" in direction):
            continue
        yaw = angle+i*math.pi/4
        for run in (3.6, 5.6, 7.6, 9.4):
            candidates.append(XYZ(start.x+math.sin(yaw)*run, start.y, start.z+math.cos(yaw)*run))
    candidates.sort(key=lambda p: p.flat(start)+p.distance(goal))
    return (start, *candidates, goal)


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
        if (not direction or frame.mount != 0 or frame.grounded is False
                or frame.walk_enabled is False):
            self.start = self.previous = None
            return False
        previous = self.previous
        self.previous = frame, now
        if not previous or direction != held & MOVE_DIRECTIONS or previous[0].current != frame.current:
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


def recovery_node(nodes, f, goal, zones, *, excluded=()):
    import sweep

    pool = [n for n in nodes.values() if n.id not in sweep.BORDERS and n.id not in excluded]
    alternatives = [n for n in pool if math.hypot(n.x - f.x, n.z - f.z) > 10]
    landing, _ = sweep.best_transfer(alternatives, goal, zones)
    if landing is None and not excluded:
        landing, _ = sweep.best_transfer(pool, goal, zones)
    if landing is None:
        raise RetrySegment("未找到可用的重试传送点")
    return landing.id


class Travel:
    mounted_route = False
    navigation = None
    zones = ()
    combat_radius = 0.0

    def at_combat_station(self, f, goal, path=None, s=0):
        """Only relax the final approach to a combat station, in the XZ plane."""
        if self.spawn_pin:
            return False
        radius = self.combat_radius
        if not self.transit or not radius or self.spot.dist(goal) > 0.1 or self.spot.dist(f) > radius:
            return False
        if self.following_vertices and abs(f.y - goal.y) > 8:
            return False
        # A route can pass the station before swinging around an obstacle.
        return path is None or all(
            self.spot.dist(p) <= radius for p in path.points[path.segment(s) + 1:]
        )

    def __init__(self, driver, log, *, transit=False, after_battle=False):
        self.rejoin_route = after_battle
        self.resume_nearest = False
        # A mounted chest route must never fall through to the normal
        # destination dismount, even when replayed outside the collector.
        self.transit = transit or self.mounted_route
        # Free travel has no fixed altitude profile. Sweep controllers
        # opt into height tracking without changing takeoff and recovery.
        self.strict = False
        self.strict_height = DEFAULT_STRICT_HEIGHT
        self.departure = False
        self.live_start = False
        self.sweep_leg = False
        self.defenses = 0
        self.direct_system_leg = False
        self.auto_terrain = False
        self.pass_through = False
        self.next_station = None
        self.scan_station = None
        self.flown_past = self.joining_air = False
        self.drawing = None
        self.capture_check = None
        self.confirm_spawn = None
        self.keep_for_capture = False
        self.battle_check = None
        self.leaving_combat = False
        self.walk_watch = WalkWatch()
        self.walking_corridor = False
        self.d = driver
        self.spot = driver.spot
        self.spawn_pin = self.ground_destination = None
        self.launch_target = None
        self.surface_route = None
        self.route_test = False
        self.dismount_position = None
        self.log = log
        self.held = set()
        self.dashes = []
        self.last_boost = -math.inf
        self.boost_armed = True
        self.walk_start = None
        self.forward_run = ForwardRun()
        self.used_forward = False
        self.flight_w_since = None
        self.ride_seq = None
        self.direction_until = None
        self.recoveries = []
        self.yaw_gain = 0.1
        self.camera_retry_at = 0.0
        self.following_vertices = False
        self.view = FlightView()
        if hasattr(driver, "register"):
            driver.register(self)

    def clear(self):
        self.keys()
        self.walk_watch = WalkWatch()

    def walk_to_interaction(self, frame, target, aim):
        """Short on-foot finish. Keep the same displacement watch as a route."""
        if not frame.forward or math.hypot(frame.x-target.x, frame.z-target.z) <= .35:
            self.keys()
        elif aim.align_point(frame, target, self.d.turn, lambda *_: None):
            self.keys({ord("W")})
        else:
            self.keys()
        return self.check_walk(frame, time.monotonic())

    def check_walk(self, frame, now, *, return_goal=None):
        if self.walk_watch.check(frame, now, bool(self.held & MOVE_DIRECTIONS)):
            direction = self.held & MOVE_DIRECTIONS
            if return_goal is not None:
                return self.jump_obstacle(frame, direction, return_goal=return_goal)
            return self.jump_obstacle(frame, direction)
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
            self.log("二段跳仍受阻，松开方向键，落地后召唤坐骑")
            try:
                current = self.restore_ride(start, initial=True)
            except MountUnavailable as exc:
                raise RetrySegment("二段跳后原地重试仍未能召唤坐骑") from exc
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
                rescue if return_goal is None and not getattr(self, "pickup", None) else None,
                return_goal=return_goal,
            )
        finally:
            self.keys()
            self.walk_watch = WalkWatch()

    def keys(self, desired=()):
        keys = set(desired)
        if ord("W") in keys:
            self.used_forward = True
        else:
            self.flight_w_since = None
        direction = MOVE_DIRECTIONS.intersection(keys)
        if not direction:
            self.walk_start = None
        if background.enabled and keys - self.held:
            self.d.guard()
        # A new ground Shift must never introduce its own direction.
        if not direction or (vk.VK_SHIFT not in self.held and not direction.issubset(self.held)):
            keys.discard(vk.VK_SHIFT)
        if background.enabled:
            background.channel.replace_keys(self.held, keys)
            self.held = keys
            return
        for code in sorted(self.held - keys, key=lambda k: k != vk.VK_SHIFT):
            win32api.keybd_event(code, win32api.MapVirtualKey(code, 0), vk.KEYEVENTF_KEYUP, 0)
            self.held.discard(code)
        for code in sorted(keys - self.held, key=lambda k: k == vk.VK_SHIFT):
            self.d.guard()
            if code == vk.VK_SHIFT and not direction.issubset(self.held):
                continue  # Focus recovery released the direction during guard().
            win32api.keybd_event(code, win32api.MapVirtualKey(code, 0), 0, 0)
            self.held.add(code)

    def hold(self, key, duration):
        self.keys({key})
        try:
            self.d.pause(duration)
        finally:
            self.keys()

    def next_with_direction_limit(self, f, seconds):
        if seconds and self.held & MOVE_DIRECTIONS:
            self.direction_until = time.monotonic() + seconds
        try:
            return self.next(f)
        finally:
            self.direction_until = None

    def motion_frame(self, f):
        if self.direction_until is not None and self.held & MOVE_DIRECTIONS:
            remaining = self.direction_until - time.monotonic()
            if remaining > 0:
                try:
                    return self.d.wait(after=f.seq, timeout=remaining, timeout_error=TimeoutError)
                except TimeoutError:
                    pass
            self.keys(self.held - MOVE_DIRECTIONS)
        if f.mounted and self.held & MOVE_DIRECTIONS and not f.in_battle:
            # A full actor scan can cost ~0.37 s under load. Give the
            # driver's stall guard ownership of release and recovery rather
            # than dropping WASD for one tick just before a fresh sample.
            return self.d.wait(after=f.seq, timeout=0.85, stale_after=0.5,
                               msg="飞行坐标更新中断，已释放按键")
        if self.held and self.following_vertices:
            try:
                timeout = 0.33 if f.mounted else 0.18
                return self.d.wait(after=f.seq, timeout=timeout, timeout_error=TimeoutError)
            except TimeoutError:
                self.keys()
        return self.d.wait(after=f.seq, timeout=0.85, msg="坐标更新中断，已释放按键")

    def next(self, f):
        g = self.motion_frame(f)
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
        if self.spawn_pin:
            self.spawn_pin.update(g)
        if not self.transit and g.groups_ready and self.spot.object_id:
            pet = getattr(self.d, "pet", None)
            if alive(self.spot, g, pet) == 0:
                raise SpawnGone("所选形态已无存活成员，已停止移动")
            if self.spot.conditional and not status_for(self.spot, g):
                raise SpawnGone("条件组已切换或状态失效，已停止移动")
        if self.sweep_leg and self.defend_in_transit(g):
            # Never use the pre-defense control flags to start a jump or hold.
            g = self.d.wait(lambda v: v.mode == "play" and v.mount >= 0 and v.forward,
                            after=g.seq, timeout=1, timeout_error=RetrySegment,
                            msg="防御后无法确认角色状态")
        # Chest combat must be able to dismount even if flight has just ended.
        if g.mounted and self.needs_battle(g):
            return g
        return require_flight(g)

    def defend_in_transit(self, f):
        watch = vars(self.d).get("travel_watch")
        if (not watch or f.top_page not in ("", "pageMainCity") or f.capture_active
                or f.mount < 0 or f.swimming):
            return False
        action = watch.travel_key(f)
        if not action:
            return False
        from combat import Inputs, defense_input

        self.keys()
        self.defenses += 1
        key = "right" if action == "right" else vk.VK_LSHIFT
        self.log("赶路中格挡，不反击" if action == "right" else "赶路中闪避，不反击")
        with defense_input(Inputs(self.d), key, f, self.spot):
            self.d.pause(0.075)
        return True

    @property
    def departing(self):
        return self.sweep_leg and vars(self.d).get("departing") is True

    def departure_target(self, frame):
        check = vars(self.d).get("departure_battle") if self.departing else None
        return check if frame.mount == 0 and check and check.needs_check(frame) else None

    def combat_blocks_mount(self, f):
        if self.departing:
            return self.departure_target(f) is not None
        return f.in_battle is True

    def travel_clear(self, f):
        """Carry the sweep's cleared-station decision into route generation."""
        if f.in_battle is False:
            return True
        if (f.in_battle is not True or not self.departing or self.mounted_route
                or not vars(self.d).get("departure_battle")):
            return False
        return not self.d.departure_battle.needs_check(f)

    @staticmethod
    def ready_to_mount(f, *, preparing=False):
        hero = next((h for h in f.team if h.entity == f.current), None)
        return (f.mode == "play" and f.top_page in ("", "pageMainCity")
                and f.mount == 0 and (f.mount_permission == "ready"
                                      or preparing and f.mount_permission == "idle")
                and f.grounded is True and f.mount_controls is True
                and f.walk_enabled is not False and not f.swimming
                and (not hero or (hero.hp > 0 and not hero.switching)))

    def can_walk_to_launch(self, f):
        return (f.mode == "play" and f.mount == 0 and f.surface_nav and f.foot_sweep
                and f.mount_permission in ("idle", "space", "ready") and f.grounded is True
                and f.walk_enabled is True and not f.swimming
                and self.travel_clear(f)
                and f.top_page in ("", "pageMainCity"))

    def walk_clear_of_mount_obstacle(self, f, failed):
        """Find a reachable launch column without returning to a rejected spot."""
        here = XYZ(f.x, f.y, f.z)
        goal = self.launch_target or self.spot
        forward = math.atan2(goal.x-f.x, goal.z-f.z)
        candidates = [here]
        for radius in (3.25, 5.5, 8.0):
            for angle in (0, 45, -45, 90, -90, 135, -135, 180):
                a = forward + math.radians(angle)
                p = XYZ(here.x+radius*math.sin(a), here.y, here.z+radius*math.cos(a))
                if all(p.flat(old) >= 2.5 for old in failed):
                    candidates.append(p)
        try:
            f, (_, mesh) = self.passage_query(f, candidates, "BOARD")
        except airpath.QueryError as exc:
            if exc.code == "moved":
                return self.next(f), False
            raise MountUnavailable(f"附近没有确认可步行到达的开阔起飞点（{exc.code}）") from exc
        if not self.can_walk_to_launch(f) or here.flat(f) > .35:
            return f, False
        path = Path(mesh, preserve=True, strict=True)
        if len(path.points) < 2:
            raise MountUnavailable("未找到可步行到达的开阔起飞点")
        self.log(f"步行到空旷起飞点 · {path.length:.1f} m · 已检查地面、净空和起飞空间")
        try:
            f = self.walk_corridor(f, path, 0, len(path.points)-1,
                                   require_floor=True, optional=True, boarding=True)
            return f, path.end.flat(f) <= .65 and abs(f.y-path.end.y) <= .8
        except SurfaceBlocked as stopped:
            return stopped.frame, False

    def mount(self, f):
        if f.mount != 0 or self.combat_blocks_mount(f):
            return require_flight(f)
        # Send a separate neutral input frame, including after a failed hold or
        # a handoff from another controller. Never combine WASD with takeoff.
        self.keys()
        self.d.release_inputs()
        ready_at = vars(self.d).pop("mount_ready_at", 0)
        if ready_at and f.motion_ms is None:
            remaining = ready_at - time.monotonic()
            if remaining > 0:
                self.log(f"传送后等待起飞操作恢复 · {remaining:.2f} 秒")
                self.d.pause(remaining)
        taps = 2 if getattr(self.d, "mount_mode", "hold") == "repeat" else 0
        deadline = time.monotonic() + 10
        waiting = None
        failed = []
        must_move = aligned = False
        try:
            while True:
                f = self.next(f)
                if f.mount != 0 or self.combat_blocks_mount(f):
                    return require_flight(f)
                if time.monotonic() >= deadline:
                    if must_move or f.mount_permission != "ready":
                        raise MountUnavailable("未能确认安全起飞位置或上骑许可，已停止召唤")
                    raise RetrySegment("起飞超时，角色未落地、无法行动或操作持续被中断")
                if f.mount_permission == waiting == "space" and f.grounded is True:
                    must_move = True
                if must_move and self.can_walk_to_launch(f) and not self.walking_corridor:
                    if len(failed) >= 2:
                        raise MountUnavailable("两次更换起飞位置仍受阻，停止重复召唤")
                    failed.append(XYZ(f.x, f.y, f.z))
                    f, reached = self.walk_clear_of_mount_obstacle(f, failed)
                    if f.mount != 0 or self.combat_blocks_mount(f):
                        return require_flight(f)
                    must_move = not reached or any(p.flat(f) < 1.5 for p in failed)
                    aligned = False
                    waiting = None
                    deadline += 4
                    continue
                if must_move or not self.ready_to_mount(f, preparing=True):
                    if waiting != f.mount_permission:
                        waiting = f.mount_permission
                        self.log({
                            "cooldown": "等待游戏内坐骑冷却结束",
                            "transition": "等待下坐骑动作结束",
                            "space": "当前上骑位置有碰撞，复核周围地面",
                            "ready": "等待角色落地并恢复移动和跳跃操作",
                            "": "等待游戏返回上坐骑许可",
                        }.get(waiting, "等待游戏允许上坐骑"))
                    continue
                waiting = None
                if f.surface_nav and f.foot_sweep and not aligned and not f.locked:
                    aligned = True
                    target = self.launch_target or self.spot
                    if target is not None and isinstance(target.x, (int, float)):
                        # The boarding animation can lock the camera. Turn
                        # while on foot and recheck permission on a new frame.
                        g = self.align_route(f, target, attempts=5)
                        self.yaw_gain = .1
                        if g is not f:
                            f = g
                            continue
                # On readers with live controls, align and validate while the
                # transfer guard elapses. Never issue Space before it expires.
                if ready_at and f.motion_ms is not None and time.monotonic() < ready_at:
                    continue
                self.ride_seq = f.seq
                f, interrupted = self.summon_when_allowed(f, taps)
                if f.mount != 0 or self.combat_blocks_mount(f):
                    return f
                if not interrupted and ready_at and f.grounded is True:
                    previous = vars(self.d).get("transfer_mount_delay", TRANSFER_MOUNT_DELAY)
                    self.d.transfer_mount_delay = min(1.5, previous + 0.35)
                if f.surface_nav and f.foot_sweep:
                    self.keys()
                    # A delayed mount can still complete while we wait for
                    # ground. Never start another Space sequence at this spot.
                    must_move = True
                    self.log("空格未确认上骑 · 等待落地，步行换到开阔处再试")
                    for _ in range(2):
                        f = self.next(f)
                        if f.mount != 0 or self.combat_blocks_mount(f):
                            return require_flight(f)
                    continue
                if not interrupted:
                    return f
                self.keys()
                self.log("起飞被中断，重新确认落地和行动状态")
        finally:
            self.keys()

    def summon_when_allowed(self, f, taps):
        # Older readers already include permission with every pose.
        if f.mount_permission == "ready" and not f.mount_request:
            return self.summon(f, taps)
        if f.motion_ms is None or not f.current:
            raise MountUnavailable("缺少角色或动作时间，未请求上骑")
        with route_preview.mount_check(f) as token:
            until = time.monotonic() + 1.5
            while time.monotonic() < until:
                f = self.next(f)
                if f.mount != 0 or self.combat_blocks_mount(f):
                    return f, False
                if f.mount_request != token:
                    continue
                if f.mount_permission == "space":
                    self.log("上骑位置有碰撞，未按空格")
                    return f, True
                if not self.ready_to_mount(f):
                    raise MountUnavailable("游戏暂不允许上骑，已停止本次召唤")
                return self.summon(f, taps)
        raise MountUnavailable("未收到本次上骑许可，未按空格")

    def summon(self, f, taps):
        """Return the latest frame and whether the input sequence was interrupted."""
        initial = self.d.interrupted, self.defenses
        permission = f.mount_request

        def interrupted():
            return (initial != (self.d.interrupted, self.defenses)
                    or f.top_page not in ("", "pageMainCity"))

        # Only the start of the sequence needs ground contact. The second
        # jump and final hold are normally issued in the air.
        for i in range(taps):
            self.log(f"召唤坐骑 · 轻点空格 {i + 1}/{taps}")
            self.hold(vk.VK_SPACE, 0.06)
            self.d.pause(JUMP_INTERVAL)
            f = self.next(f)
            # A single blocked sample can occur during a jump. Wait for
            # clearance with Space up, never tap again after landing.
            if f.surface_nav and f.mount_permission == "space" and f.grounded is False:
                for _ in range(2):
                    if f.mount != 0 or self.combat_blocks_mount(f) or interrupted():
                        break
                    f = self.next(f)
                    if f.mount_permission != "space" or f.grounded is not False:
                        break
                if f.mount == 0 and f.grounded is not False:
                    return f, True
            if f.mount != 0 or self.combat_blocks_mount(f):
                return require_flight(f), False
            if (interrupted() or f.mount_permission != "ready" or f.mount_request != permission
                    or (f.grounded is True and not self.ready_to_mount(f))):
                return f, True
        self.log(f"长按空格召唤坐骑 · {MOUNT_GROUND_CHECK:g} 秒后复核是否仍在地面")
        self.keys({vk.VK_SPACE})
        press_seq = f.seq
        start = time.monotonic()
        while True:
            held = vk.VK_SPACE in self.held
            f = self.next(f)
            if f.mounted:
                require_flight(f)
                self.log(f"已确认骑乘 · 状态 {f.mount}")
                return f, False
            if self.combat_blocks_mount(f):
                return f, False
            if interrupted() or (held and vk.VK_SPACE not in self.held):
                return f, True
            elapsed = time.monotonic() - start
            if (elapsed >= MOUNT_GROUND_CHECK and f.seq != press_seq
                    and f.mount == 0 and f.grounded is True):
                self.log(f"长按空格 {elapsed:.2f} 秒仍在地面，松键复核")
                return f, False
            if elapsed >= MOUNT_HOLD_SECONDS:
                self.log(f"召唤等待 {elapsed:.2f} 秒未确认，松键复核骑乘状态")
                return f, False

    def finish_battle(self, frame):
        self.keys()
        self.walk_watch = WalkWatch()
        if check := self.departure_target(frame):
            self.log("起飞前发现参战任务目标，停止召唤坐骑")
            result = check.finish(frame)
            if result.locked:
                self.d.release_lock()
            return result
        if self.battle_check is None:
            raise RetrySegment("非战斗路径途中遇敌，直接回传")
        self.log("仍在战斗，停止召唤坐骑并核对交战目标")
        result = self.battle_check(frame)
        # A full scan can be empty before the combat flag clears. Move on
        # foot in that gap, without trying to mount or suppressing new threats.
        self.leaving_combat = result.in_battle is True
        return result

    def departure_state(self, f):
        """A just-cleared enemy can leave a stale combat flag for several frames."""
        if f.in_battle and self.needs_battle(f):
            f = self.finish_battle(f)
        if not f.in_battle:
            return f
        self.keys()
        self.log("离站复核 · 等待脱战标记更新")
        until = time.monotonic() + 2.5
        for _ in range(28):
            if time.monotonic() >= until:
                break
            f = self.next(f)
            if self.needs_battle(f):
                f = self.finish_battle(f)
            if f.in_battle is False:
                self.leaving_combat = False
                return f
        raise RetrySegment("离站后仍在战斗中，无法安全起飞")

    def needs_battle(self, frame):
        if self.departing:
            self.leaving_combat = False
            return self.departure_target(frame) is not None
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
            keys = self.direction(f, goal) if remaining > 1.5 else set()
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
            keys = self.direction(f, goal)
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

    def check_flight_input(self, f, watch, *, path=None, station=0):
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
            at = flight_feet(f) if self.mounted_route and self.auto_terrain else f
            origin = flight_feet(start) if self.mounted_route and self.auto_terrain else start
            advance = moved_along(at, direction, origin.x, origin.z)
            if path is not None:
                # Sliding around a blocked vertex can move a metre in the
                # requested WASD direction without advancing on the route.
                foot = path.at(station)
                along = path.locate(at, station) - station
                closing = path.deviation(foot, origin) - path.deviation(foot, at)
                advance = min(advance, max(along, closing))
            if advance >= 1.0:
                self.log(f"方向输入已恢复 · 有效前进 {advance:.1f} 米 · 继续沿线飞行")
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
            return frame.mount == 0 and not self.combat_blocks_mount(frame)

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
                self.log(f"仍未骑乘，原地重试召唤坐骑 {attempt}/{MOUNT_RETRIES}")
            f = self.mount(f)
            if not needed(f):
                return f
            # Space is up. Observe the transition without moving or sleeping.
            # mount() checks landing and controls again before the next press.
            for _ in range(2):
                f = self.next(f)
                if not needed(f):
                    if f.mounted:
                        self.log(f"松键后已确认骑乘 · 状态 {f.mount}")
                    return f
        raise MountUnavailable("原地重试后仍无法召唤坐骑")

    def cancel_auto_flight(self, motion=None):
        """Send one fresh W down/up after releasing the long hold."""
        held = ord("W") in self.held
        self.keys()
        self.flight_w_since = None
        if motion is not None:
            motion.run_on = motion.free_flight = 0.
            self.log(f"松键后仍前飞 {motion.horizontal:.1f} m/s · 轻点 W 取消自动飞行")
        else:
            self.log("结束长按前进 · 单击 W 取消自动飞行")
        self.used_forward = False
        if held and not background.enabled:
            # Foreground key-up has no acknowledgement. Let the game
            # observe it before sending the cancelling press.
            self.d.pause(.04)
        self.d.key(ord("W"))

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
        # The live pin has already been resolved during the approach.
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
        label = f"{self.spot.title}路径终点" if recorded else self.spot.title
        self.log(f"已到达{label}  ·  距目标点 {dist:.1f} m  ·  {observed}")

    def launch_direction(self, f, target, now):
        # Repeated tiny turns postpone the background Shift safety check.
        # Keep a stable camera-relative direction on a short aligned run.
        if (f.forward and target.flat(f) <= 10
                and abs(math.remainder(heading(f, target), math.pi/4)) <= math.radians(9)):
            return toward(f, target)
        return self.direction(f, target, now)

    def sprint(self, f, keys, dist, now, *, brake=7):
        # Ground Shift starts a dash. Avoid consuming charges near a target.
        keys = set(keys) - {vk.VK_SHIFT}
        hero = next((h for h in f.team if h.entity == f.current), None)
        direction = MOVE_DIRECTIONS.intersection(keys)
        if (not direction or f.mount != 0 or f.grounded is False
                or f.walk_enabled is False or (hero and hero.switching)):
            self.walk_start = None
            self.keys(keys)
            return
        running = vk.VK_SHIFT in self.held
        can_dash = self.forward_run.ready(f, now, direction, self.held)
        if (
            not self.walk_start
            or not direction.intersection(self.held)
            or self.walk_start[1].current != f.current
            or (not running and (self.walk_start[2] != direction
                                 or self.held & MOVE_DIRECTIONS != direction))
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
        elif (not background.enabled and dist > 16 and direction.issubset(self.held)
              and (not self.dashes or (len(self.dashes) < 3 and now - self.dashes[-1] > 0.56))):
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
        if not route:
            route = safe_route.flight(f, [f, target], target.world, True, zones=self.zones)
        elif (not self.live_start and not self.auto_terrain and not self.drawing
              and XYZ(first.x, first.y, first.z).distance(f) > 18):
            # A recovery pad can differ from the original one. Keep the
            # original entry as a waypoint and check the approach to it.
            route = safe_route.flight(f, [f, *route.points], target.world, True, zones=self.zones)
        return self.follow_leg(f, target, route)

    def inherit_flight(self, f, route):
        if f.surface_nav and not f.mounted and route:
            self.launch_target = ground_route.launch_target(route.points)
        previous = vars(self.d).pop("_crossing_flight", None)
        if previous is None:
            return
        if (self.departure or not self.auto_terrain or not route or not f.mounted
                or f.in_battle is not False or not previous.held):
            previous.clear()
            return
        self.held, previous.held = previous.held, set()
        self.used_forward, previous.used_forward = previous.used_forward, False
        self.flight_w_since, previous.flight_w_since = previous.flight_w_since, None
        self.rejoin_route, self.live_start = False, True
        self.joining_air = True

    def pass_station(self, f, path, s):
        """Skip only the final approach. Never shortcut an earlier turn."""
        if (not self.auto_terrain or not self.transit or not f.mounted
                or f.in_battle is not False or self.spot is None):
            return False
        if self.spawn_pin and (not self.spawn_pin.confirmed or self.route_test):
            return False
        inactive = self.scan_station and self.scan_station(f)
        through = self.pass_through and self.next_station is not None
        if not through and not inactive:
            return False
        at = flight_feet(f) if getattr(f,"foot_sweep",False) else f
        if path.end.flat(at) > (7.5 if inactive else 3.0):
            return False
        if any(p.flat(path.end) > 6.1 for p in path.points[path.segment(s)+1:]):
            return False
        height = min(3.,path.strict_height) if getattr(at,"tracking_feet",False) else 4.
        if abs(path.end.y - at.y) > (12 if inactive else height):
            return False
        self.flown_past = True
        reason = "现场未见对应实体，保留未清理状态" if inactive else "仅途经"
        self.log(f"空中通过 · {self.spot.title} · {reason} · 不降落")
        if self.next_station is not None and self.held & MOVE_DIRECTIONS:
            # Retain the same movement state for the very next automatic leg.
            # Keep a strong reference until it is adopted or explicitly cleared.
            self.keys(self.held & MOVE_DIRECTIONS)
            self.d._crossing_flight = self
        return True

    def run(self, route=None):
        try:
            self.navigate(route)
        except MountUnavailable:
            # Only the sweep knows the transfer and the preceding legs.
            # A different pad cannot be spliced onto this flight's last few points.
            if self.sweep_leg:
                raise
            self.report(
                self.restart_leg(self.spot, route),
                recorded=bool(route and not hasattr(route, "knots")),
            )
        finally:
            if vars(self.d).get("_crossing_flight") is not self:
                self.keys()

    def dismount(self, *, capture=False, for_combat=False, plunge=False, only_if=None, walk_in=False,
                 arrival=None):
        self.keys()
        if not self.transit and not plunge and arrival is None:
            self.d.pause(0.3)

        def known(a):
            return a.mode == "play" and a.mount >= 0 and (not for_combat or a.in_battle is not None)

        current = arrival if arrival is not None else self.d.wait(known, 1, "无法确认骑乘状态")

        def on_foot(a):
            nonlocal last_seq
            last_seq = a.seq
            return a.mode == "play" and a.mount == 0

        for attempt in range(DISMOUNT_RETRIES + 1):
            if not current.mounted or (only_if and not only_if(current)):
                return current
            if self.transit and not (capture or for_combat or plunge or walk_in or arrival is not None):
                if not site_count(self.spot, current):
                    return current
                if self.confirm_spawn and not self.confirm_spawn(self.d, self.spot, current):
                    return current
            self.log("按 T 下坐骑" if not attempt else f"仍在骑乘，补按 T 下坐骑（{attempt}/{DISMOUNT_RETRIES}）")
            last_seq = current.seq
            pressed = self.d.key(ord("T"))
            try:
                off = self.d.wait(on_foot, DISMOUNT_ACK if attempt < DISMOUNT_RETRIES else 1.0,
                                  "下坐骑回执延迟", timeout_error=TimeoutError)
            except TimeoutError:
                # T toggles the mount. Require a new, settled reading after
                # the timeout so a late dismount cannot trigger a remount.
                current = self.d.wait(
                    lambda a: a.seq != last_seq and known(a), .5,
                    "骑乘状态未更新，暂停补按 T", timeout_error=RetrySegment,
                )
                if current.mounted:
                    continue
                off = current
            break
        else:
            raise RetrySegment(f"按 T {DISMOUNT_RETRIES + 1} 次后仍在骑乘")
        if plunge:
            delay = pressed + PLUNGE_DELAY - time.monotonic()
            if delay > 0:
                self.d.pause(delay)
        return off

    def over_spawn(self, raw):
        """An airborne Kibo arrival is independent of the remaining knots."""
        p = self.ground_destination
        if (p is None or self.mounted_route or not raw.mounted or not raw.mount_feet
                or raw.world != self.spot.world or raw.swimming or raw.mode != "play"):
            return False
        at = flight_feet(raw)
        # A small uphill slope is still a local landing. A cave underneath
        # the target is not an aerial arrival at the surface above it.
        pin = self.spawn_pin
        return bool(p.flat(at) <= SPAWN_RADIUS and -3. <= at.y-p.y <= SPAWN_DROP_HEIGHT
                    and pin and pin.token and raw.drop_clear == pin.token and raw.support
                    and raw.support[0] == pin.token and p.distance(XYZ(*raw.support[1:])) <= .1)

    def reach_spawn(self, raw):
        if not self.over_spawn(raw):
            return None
        if self.pass_through and not self.route_test:
            self.flown_past = True
            if self.next_station is not None and self.held & MOVE_DIRECTIONS:
                # Transfer both W and its original timestamp to the next
                # leg. A bare key-up here can leave auto-flight latched.
                self.keys(self.held & MOVE_DIRECTIONS)
                self.d._crossing_flight = self
            elif self.held:
                self.replay_speed(raw,set(),0.,time.monotonic())
            self.log("经过已跳过的奇波点位 · 保持骑乘")
            return raw
        self.replay_speed(raw,set(),0.,time.monotonic())
        if self.keep_for_capture or getattr(self.d, "capture_only", False) is True:
            # The full live group, including filtered siblings, is checked
            # by prepare_station_capture after the approach. A radius match
            # must never spend T before that decision.
            self.log("已到达奇波点位上方 · 保留骑乘，等待核对全站捕捉目标")
            return raw
        self.used_forward = False
        if not self.route_test and self.transit:
            # Ignore empty stations without spending a dismount or a fight.
            if site_count(self.spot,raw) == 0:
                return raw
            if self.confirm_spawn and not self.confirm_spawn(self.d,self.spot,raw):
                return raw
        at = self.dismount_position = XYZ(*raw.mount_feet)
        dest = self.ground_destination
        self.log(f"进入奇波点位上方 · 水平 {at.flat(dest):.2f} m · 高差 {at.y-dest.y:+.2f} m")
        off = self.dismount(arrival=raw,only_if=self.over_spawn)
        if off.mounted:
            self.dismount_position = None
            return None
        # OnMount and even grounded may change before the downward movement
        # starts. Do not route the next walk from the old attachment point.
        anchor = off
        def settled(v):
            nonlocal anchor
            if v.mode != "play" or v.world != raw.world or v.mount != 0:
                return False
            if v.swimming is True:
                return True
            if v.grounded is not True or abs(v.y-anchor.y) > .10 or anchor.grounded is not True:
                anchor = v
                return False
            if v.motion_ms is None or anchor.motion_ms is None:
                return v.seq-anchor.seq >= 3
            return v.motion_ms-anchor.motion_ms >= 200

        landed = self.d.wait(
            settled,
            timeout=18, after=off.seq, msg="奇波点位下骑后未确认落地",
        )
        if (landed.in_battle is False and not landed.swimming and landed.grounded
                and landed.surface_nav and 3. < dest.flat(landed) <= 9.
                and abs(dest.y-landed.y) < 2.8):
            # A coast after T can move the feet out of the arrival circle.
            # Close just this distance on verified ground, never remount.
            for kind in ("GLIDE","WALKTO"):
                here = XYZ(landed.x,landed.y,landed.z)
                if (dest.flat(here) <= SPAWN_RADIUS or not landed.grounded or landed.swimming
                        or landed.mounted or landed.in_battle is not False):
                    break
                try:
                    landed, (_, mesh) = self.passage_query(landed,(here,dest),kind)
                except airpath.QueryError as exc:
                    if exc.code not in ("floor","blocked","changed"):
                        raise
                    continue
                if landed.grounded is not True or landed.swimming or landed.mounted:
                    break
                self.log(f"落地后距奇波 {dest.flat(landed):.2f} m · 沿已验通地面步行接近")
                try:
                    return self.walk_surface(landed,mesh,allow_detour=kind=="GLIDE")
                except SurfaceBlocked as exc:
                    landed = self.next(exc.frame)
            if (dest.flat(landed)>SPAWN_RADIUS and not landed.in_battle
                    and not landed.swimming and not landed.mounted):
                self.log(f"落地后尚距奇波 {dest.flat(landed):.2f} m，未确认进入到站范围")
        return landed

    def land_for_walk(self, f, foot, *, require_floor=False):
        """Exit the mount over the saved landing before following a narrow floor."""
        self.keys()
        self.log("已到下骑点，落地后沿生成的地面路线接近")
        if (self.mounted_route or f.foot_sweep) and f.mount_feet:
            # The last glide or a delayed T acknowledgement can carry the
            # rider past the entrance. Recheck before each toggle, too.
            start = XYZ(*f.mount_feet)
            def still_safe(v):
                return (v.world == f.world and v.current == f.current and v.mount_entity == f.mount_entity
                        and v.in_battle is False and not v.swimming and v.mount_feet is not None
                        and start.distance(flight_feet(v)) <= 1 and (v.mount_speed or 0) < WALK_DISMOUNT_SPEED
                        and (not require_floor or v.mount_floor is True))

            landed = self.dismount(walk_in=True, only_if=still_safe)
            if landed.mounted:
                raise RetrySegment("下骑前位置或贴地状态已改变，取消下骑")
        else:
            landed = self.dismount(walk_in=True)
        if landed.grounded is not True or landed.mount != 0:
            landed = self.d.wait(
                lambda v: v.mode == "play" and v.mount == 0 and v.grounded is True,
                after=landed.seq, timeout=8, timeout_error=RetrySegment,
                msg="下骑后未能确认着地",
            )
        if foot.flat(landed) > 4 or abs(foot.y - landed.y) > 2.8:
            raise RetrySegment("下骑后实际落点偏离地面入口")
        self.walk_watch = WalkWatch()
        return landed

    def cross_step(self, f, start, target):
        """One short double jump over a low step with a generated landing."""
        if f.mounted or f.grounded is not True or start.flat(f) > 2:
            raise RetrySegment("未对准地面起跳点")
        self.log("沿已生成的地面路线二段跳越过矮坎")
        direction = self.direction(f, target)
        try:
            for _ in range(2):
                self.keys(direction | {vk.VK_SPACE})
                self.d.pause(JUMP_PRESS)
                self.keys(direction)
                self.d.pause(JUMP_INTERVAL)
                f = self.next(f)
                if f.mounted or f.in_battle:
                    raise RetrySegment("地面跨越被打断")
            deadline = time.monotonic() + 2.5
            while f.grounded is not True:
                if f.mounted or f.in_battle or time.monotonic() > deadline:
                    raise RetrySegment("跨越后未确认落地")
                self.keys(self.direction(f, target) if target.flat(f) > 0.9 else ())
                f = self.next(f)
            if target.flat(f) > 3 or abs(f.y - target.y) > 1.3:
                raise RetrySegment("跨越后偏离已生成的地面路线")
            return f
        finally:
            self.keys()

    def settle_drop(self, f, gate, motion, *, shaft):
        """Brake above a narrow descent. Do not carry turn speed into its walls."""
        deadline = time.monotonic() + 7
        pulse = None
        settle_until = 0
        try:
            while True:
                now = time.monotonic()
                distance = gate.flat(f)
                aligned = distance <= .78 and motion.horizontal <= 1.7
                if aligned and abs(f.y-gate.y) <= 1.35 and abs(motion.vertical) < 4:
                    return f
                if not f.mounted or distance > 7 or now > deadline:
                    raise RetrySegment("未能在下骑点上方对齐")
                # Near the drop a held correction can overshoot by several
                # metres. Wait for the previous glide, then adjust the tap
                # using how far the previous one actually carried the mount.
                keys = set()
                if aligned or not shaft:
                    motion.pitch(f, keys, gate.y, self.strict_height, column=True)
                if now >= settle_until and distance > .78 and motion.horizontal < 1.7:
                    # Preserve room for one final correction. A longer
                    # run-out, e.g. auto-flight, needs more than an ankle tap.
                    limit = min(.32, .12 + .04 * (distance - .78))
                    duration = min(limit, .04 + distance * .048)
                    if pulse:
                        x, z, last = pulse
                        moved = max(.08, math.hypot(f.x-x, f.z-z))
                        duration = min(limit, max(.035, last * math.sqrt((distance-.42) / moved)))
                    pulse = f.x, f.z, duration
                    self.keys(keys | self.direction(f, gate))
                    self.d.pause(duration)
                    settle_until = time.monotonic() + .22
                self.keys(keys)
                f = self.next(f)
                motion.observe(f, time.monotonic(), released=(
                    self.used_forward and not (self.held & MOVE_DIRECTIONS)), max_interval=.52)
                if motion.auto_flying:
                    self.cancel_auto_flight(motion)
        finally:
            self.keys()

    def walk_to_launch(self, f, path, foot):
        """Retrace the measured ground approach before mounting under a roof."""
        self.log("沿已生成的地面路线离开狭窄处，到起飞点再骑乘")
        if (path.points[0].flat(f) > 10 or abs(f.y - path.points[0].y) > 4) and (
                path.forward_contact(f, 0, stop_at=foot, include_current=True) is None):
            raise RetrySegment("当前位置偏离地面出口")
        f = self.walk_corridor(f, path, 0, foot, launch=True)
        return self.restore_ride(f, initial=True)

    def walk_surface(self, f, mesh, *, allow_detour=True):
        """Try one proven side approach if a live actor blocks a short walk."""
        def follow(frame, points):
            walk = Path(points,preserve=True,strict=True,vertices=points[1:-1])
            return self.walk_corridor(frame,walk,0,len(walk.points)-1,require_floor=True,optional=True)

        try:
            return follow(f,mesh)
        except SurfaceBlocked as stopped:
            pin = self.ground_destination
            if not (allow_detour and self.spawn_pin and self.spawn_pin.confirmed and pin):
                raise
            f = self.next(stopped.frame)
        # A dash at the end of combat can carry us several metres away from
        # the mesh start. Reacquire the floor before selecting a detour.
        pushed = pin.flat(f) > pin.flat(mesh[0]) + .85
        if pushed:
            for _ in range(8):
                if (f.swimming or f.mount != 0 or not self.travel_clear(f)
                        or f.grounded is True and f.walk_enabled is not False):
                    break
                f = self.next(f)
        if (f.grounded is not True or f.swimming or f.mount != 0 or not self.travel_clear(f)
                or f.walk_enabled is False or not f.surface_nav):
            raise SurfaceBlocked(f)
        if pin.flat(f)<=SPAWN_RADIUS and abs(pin.y-f.y)<=2.8:
            return f
        here = XYZ(f.x,f.y,f.z)
        attempts = [(here,via,pin) for via in ground_route.walk_shoulders(f,pin)]
        if pushed and ground_route.eligible(here,pin,False):
            attempts.insert(0,(here,pin))
        for points in attempts:
            try:
                f, (_, line) = self.passage_query(f,points,"WALKTO")
            except airpath.QueryError as exc:
                if exc.code not in ("floor","blocked","changed","moved"):
                    raise
                continue
            if (f.grounded is not True or f.swimming or f.mount!=0 or not self.travel_clear(f)
                    or f.walk_enabled is False
                    or here.distance(f)>.45 or not self.spawn_pin.confirmed):
                break
            if len(points)==2:
                self.log(f"角色偏离步行起点 · 从当前地面重算至原刷新点 {here.flat(pin):.1f} m")
            else:
                self.log(f"步行前方受阻 · 侧向绕行 {here.flat(points[1]):.1f} m，接近原刷新点")
            return follow(f,line)
        raise SurfaceBlocked(f)

    def walk_corridor(self, f, path, start, end, *, require_floor=False, optional=False, boarding=False,
                      launch=False):
        """Walk only the specified floor vertices, keeping the full route cursor."""
        self.walk_watch = WalkWatch()
        self.walking_corridor = True
        entry = optional
        try:
            for i in range(start + 1, end + 1):
                target = path.points[i]
                if path.forward_contact(f, path.marks[i-1], stop_at=end) is not None:
                    continue
                if not optional and i < end and terrain_routes.ground_jump(*path.points[i-1:i+2]):
                    f = self.cross_step(f, path.points[i-1], path.points[i+1])
                    continue
                if optional:
                    if self.navigation is not None:
                        self.navigation.advance(path, path.marks[i-1])
                best, progress = math.inf, time.monotonic()
                retries = 0
                while True:
                    now = time.monotonic()
                    if require_floor and (f.grounded is not True or f.swimming):
                        if optional and not f.swimming:
                            raise SurfaceBlocked(f)
                        raise ChestFlightStalled("窄段步行时离开地面，已停止移动", edge=(path.points[i-1], target))
                    distance = target.flat(f)
                    if boarding and not self.can_walk_to_launch(f):
                        return f
                    radius = .6 if boarding else 1.1
                    ground_pin = optional and self.spawn_pin and not boarding and self.ground_destination
                    if ground_pin:
                        # A near-side approach is already offset from the
                        # pin. Never apply the arrival radius twice.
                        if (self.ground_destination.flat(f) <= SPAWN_RADIUS
                                and abs(f.y-self.ground_destination.y) <= 2.8):
                            if self.navigation is not None:
                                self.navigation.advance(path,path.marks[end])
                            return f
                        if i == end:
                            radius = min(.48, max(0., SPAWN_RADIUS - target.flat(ground_pin)))
                    if distance <= radius and abs(f.y - target.y) <= 2.8:
                        if self.navigation is not None:
                            self.navigation.advance(path, path.marks[i])
                        break
                    if entry:
                        # The first few NavMesh vertices can already be in
                        # reach. Align once, to the first real movement only.
                        entry = False
                        if distance > 1.1 and not f.locked:
                            f = self.align_route(f,target,yaw=math.atan2(target.x-f.x,target.z-f.z),attempts=3)
                            progress = time.monotonic()
                            continue
                    if distance < best - (.12 if ground_pin else .25):
                        # Count consecutive misses. Separate losses of input
                        # can happen on the same straight stretch of floor.
                        best, progress, retries = distance, now, 0
                    if optional and (f.mounted or now-progress >= WALK_STALL
                            or (not ground_pin and self.walk_watch.check(f, now, bool(self.held & MOVE_DIRECTIONS)))):
                        raise SurfaceBlocked(f)
                    if f.mounted or now - progress > 3.5:
                        if self.mounted_route:
                            raise ChestFlightStalled(
                                f"未能通过宝箱地面通道 · 顶点 {i}/{end} · 水平 {distance:.1f} m"
                                f" · 位置 {terrain_routes.position(f)} · 已重新输入 {retries} 次",
                                edge=(path.points[i-1], target))
                        raise RetrySegment("未能通过已生成的地面通道")
                    if path.forward_contact(f, path.marks[i-1], stop_at=end) is not None:
                        break
                    # A direction held through landing can be ignored on
                    # either side of a chest corridor, including a launch.
                    if (self.mounted_route and not optional and retries < 2
                            and now - progress >= (retries + 1) * WALK_STALL
                            and f.mount == 0 and f.grounded is True and not f.swimming
                            and f.in_battle is False and self.held & MOVE_DIRECTIONS):
                        retries += 1
                        self.log(f"宝箱步行停滞 · 顶点 {i}/{end} · 位置 {terrain_routes.position(f)}"
                                 f" · 松键后重新输入 {retries}/2")
                        self.reset_chest_input(f, (path.points[i-1], target), departure=False)
                        f = self.next(f)
                        continue
                    if optional or launch:
                        # A NavMesh may emit a vertex every 80 cm. Measure
                        # straight distance across them, never across a turn.
                        a = path.points[i-1]
                        station = path.marks[i-1] + project(a,target,f)*a.distance(target)
                        runway = min(path.straight(station), path.marks[end]-station)
                        if self.spawn_pin and not (boarding or launch):
                            runway = min(runway, max(0., path.points[end].flat(f)-SPAWN_RADIUS))
                        if boarding or launch:
                            direction = self.launch_direction(f, target, now)
                            self.sprint(f, direction, runway, now, brake=3.5)
                        else:
                            self.sprint(f, self.direction(f, target, now), runway, now, brake=4.)
                    elif self.mounted_route:
                        self.sprint(f, self.direction(f, target, now), distance, now)
                    else:
                        self.sprint(f, self.direction(f, target), distance, now, brake=3)
                    f = self.next(f)
            return f
        finally:
            self.walking_corridor = False
            self.keys()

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
        if self.mounted_route or self.keep_for_capture or getattr(self.d, "capture_only", False) is True:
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
            f = self.follow_leg(f, goal, None)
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
                        return self.follow_leg(f, goal, None)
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
                position = flight_feet(f) if self.mounted_route and self.auto_terrain else f
                measured = getattr(position, "tracking_feet", False)
                # A drift or interruption can carry us across several bends
                # while we are still steering toward the original join.
                contact = path.forward_contact(position, minimum) if f.mounted else None
                if contact is not None:
                    self.clear()
                    self.log(f"已接上后续路径线 · 沿线 {contact:.1f} m")
                    return contact, f
                if goal is None:
                    station = path.nearest_flat(position, minimum)
                    goal = path.at(station)
                    best, progress = goal.flat(position), now
                    retries = 0
                    ride_watch = MotionWatch()
                    join_motion = FlightMotion()
                    braking = False
                    deadline = now + max(10, best / 2 + 5)
                    self.log(f"接回路线 · 沿线 {station:.1f} m · 水平距离 {best:.1f} m")
                elif measured and f.mounted and path.strict:
                    # Coasting after a pickup can move the rider along the
                    # exit while correcting sideways. Aim at the current
                    # projection on the same checked edge, not a stale point
                    # behind us. Keep the original stall timer and retries.
                    station = path.nearest_flat(position, minimum)
                    goal = path.at(station)
                distance = goal.flat(position)
                radius = (.30 if path.near_hover(goal) else FOOT_RADIUS) if measured else REJOIN_RADIUS
                if distance <= radius:
                    self.clear()
                    station = path.nearest_flat(position, minimum)
                    offset = path.at(station).flat(position)
                    # Ignore travelled sections, including any earlier climbs or bends.
                    ahead = path.points[path.segment(station) + 1:]
                    if self.leaving_combat and f.in_battle:
                        self.log("已接回路线，沿路径步行脱战")
                        return station, f
                    if not f.mounted and not (f.in_battle and self.departing) and short_ground_leg(f, ahead):
                        self.log(f"已接回路线 · 水平偏差 {offset:.1f} m · 下一站较近，沿路线步行")
                        return station, f
                    if self.combat_blocks_mount(f):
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
                if not measured and now >= deadline:
                    raise RetrySegment("接回路线超时")
                horizontal = XYZ(goal.x, position.y, goal.z)
                if any(crosses(position, horizontal, zone) for zone in self.zones):
                    raise RetrySegment("接回路线会进入 BOSS 范围")
                if distance < best - 0.45:
                    best, progress, retries = distance, now, 0
                if (measured and f.mounted and retries < 2 and now - progress >= (retries + 1) * 1.25
                        and f.in_battle is False and not f.swimming and now - progress < 12):
                    retries += 1
                    self.log(f"宝箱接线停滞 · 差 {distance:.1f} 米 · 松键后重新输入 {retries}/2")
                    self.reset_chest_input(f, None, departure=False)
                    f = self.next(f)
                    continue
                # A short lateral correction after a pickup has no runway
                # for a camera turn. Steering while accelerating around the
                # same pin can keep the mount in a permanent circle.
                short_join = measured and f.mounted and distance <= 4.5
                if not f.mounted:
                    direction = self.launch_direction(position, horizontal, now)
                else:
                    direction = toward(position, horizontal) if short_join else self.direction(position, horizontal, now)
                if f.mounted:
                    # A chest can be opened while riding. Keep the mount and
                    # regain the line horizontally before following its bends.
                    if measured:
                        if now - progress >= 12:
                            self.keys()
                            raise ChestFlightStalled(
                                f"持续 12 秒未接近原路线 · 位置 {terrain_routes.position(position)}"
                                f" · 水平差 {distance:.1f} 米 · 高差 {goal.y-position.y:+.2f} 米")
                        join_motion.observe(position, now, released=not self.held)
                        speed = max(join_motion.horizontal, min(join_motion.horizontal + 2, f.mount_speed or 0.))
                        stopping = .12 * speed + speed**2 / 38
                        if speed > 1 and distance <= stopping + .6 * radius:
                            braking = True
                        if braking and join_motion.horizontal > .85:
                            self.keys()
                            f = self.next(f)
                            continue
                        braking = False
                        self.replay_speed(position, direction, distance, now, rejoining=True)
                        limit = max(.045, min(.24, (distance-radius*.65)/max(8., f.mount_speed or 0.)))
                        if short_join:
                            limit = min(limit, .11)
                        f = self.next_with_direction_limit(f, limit)
                        continue
                    if now - progress > 2.5:
                        self.keys()
                        f = self.recover_slow(f, horizontal, ride_watch)
                        progress = time.monotonic()
                        continue
                    self.replay_speed(f, direction, distance, now, rejoining=True)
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
                # Release before entering the join radius. No stationary
                # Shift or second dodge during the final mount animation.
                if (direction and distance > REJOIN_RADIUS + .5 and f.mount == 0
                        and f.grounded is not False and f.walk_enabled is not False
                        and not f.in_battle):
                    self.sprint(f, direction, distance, now, brake=REJOIN_RADIUS + .5)
                else:
                    self.keys(direction)
                f = self.next(f)
        finally:
            self.clear()

    def align_route(self, f, point, yaw=None, *, tolerance=None, attempts=15):
        # Freeze the reference during a turn, even if the mount is coasting.
        if yaw is None:
            if math.hypot(point.x - f.x, point.z - f.z) <= 1.5:
                return f
            yaw = math.atan2(point.x - f.x, point.z - f.z)
        # Directional controls are camera-relative. A busy camera need not
        # send the entire sweep back to its transfer, even on a U-turn.
        relative = background.enabled and tolerance is None
        if relative and time.monotonic() < self.camera_retry_at:
            return f
        gain = self.yaw_gain
        previous = None
        feedback = background.CameraFeedback()
        for attempt in range(attempts):
            angle = yaw_delta(f, yaw)
            if abs(angle) <= (tolerance or (10 if attempt else 18)):
                return f
            if not attempt:
                self.keys()
                mode = "步行" if tolerance is not None or self.walking_corridor else "导航"
                self.log(f"对准{mode}路径 · 水平偏差 {angle:+.0f}°")
            if relative and attempt >= 5 and feedback.resets >= 2:
                break
            if feedback.recover(f, self.log):
                previous = None
                f = self.next(f)
                continue
            if previous:
                old, move = previous
                measured = math.remainder(old - angle, 360) / move
                if 0.02 < measured < 0.6:
                    gain = self.yaw_gain = 0.4 * gain + 0.6 * measured
            if not attempt and not f.mounted and background.enabled:
                gain = .079
            move = round(max(-2250, min(2250, .96 * angle / gain)))
            self.d.turn(move)
            previous = angle, move
            g = self.next(f)
            # A queued background turn may still be settling on the first
            # sample. Do not steer again on a partial large rotation.
            if (background.enabled and abs(move) >= 180) or abs(math.remainder(yaw_delta(g, yaw) - angle, 360)) < 0.6:
                g = self.next(g)
            f = g
        # The last submitted turn has fresh feedback too. Check it before
        # declaring a failure or falling back to relative movement.
        if f.forward and abs(yaw_delta(f, yaw)) <= (tolerance or 10):
            return f
        if relative and f.forward:
            self.camera_retry_at = time.monotonic() + 5
            self.log("镜头转向受限，按当前视角用方向键继续跟线")
            return f
        mode = "步行" if tolerance is not None or self.walking_corridor else "导航"
        raise RetrySegment(f"镜头无法对准{mode}路径")

    def pan_route(self, f, yaw, now, *, points=None, index=1, at_rest=False):
        """Pan without dropping W. Steer relative to the requested change."""
        return self.view.pan(self.d, self.log, f, now, points, index, yaw=yaw,
                             gain=self.yaw_gain, at_rest=at_rest)

    def point_pan(self, f, goal, now):
        """Apply the same camera guidance to a destination without a polyline."""
        start = XYZ(f.x, f.y, f.z)
        if start.flat(goal) < 1.5:
            return 0.
        end = XYZ(goal.x, goal.y if goal.y is not None else f.y, goal.z)
        return self.pan_route(f, None, now, points=(start,end))

    def direction(self, f, goal, now=None):
        return toward(f, goal, self.point_pan(f, goal, time.monotonic() if now is None else now))

    def follow_view(self, f, point, yaw):
        if yaw is None:
            # Vertical samples and tiny reversals do not define a stable course.
            if math.hypot(point.x - f.x, point.z - f.z) < 4:
                return f
            yaw = math.atan2(point.x - f.x, point.z - f.z)
        delta = yaw_delta(f, yaw)
        if not f.locked and not self.held and (abs(delta) >= 60 or (background.enabled and abs(delta)>18)):
            return self.align_route(f, point, yaw)
        self.pan_route(f, yaw, time.monotonic())
        return f

    def flight_runway(self, f, window, path, s, index):
        """Only accelerate on a long, nearly level straight before the next gate."""
        if window is None or not f.forward or path.column(index):
            return 0.
        runway = min(path.straight(s,airborne=True), path.points[index].flat(f), window.end-s)
        if (runway < 38. or path.at(s).flat(f) > 1.2
                or path.elevation(s,f.y,span=runway) > 2.5
                or abs(math.remainder(heading(f,path.points[index]),math.tau)) > math.radians(7.)):
            return 0.
        return runway

    def replay_speed(self, f, keys, runway, now, *, rejoining=False):
        if f.mounted:
            self.walk_start = None
            keys = set(keys) - {vk.VK_SHIFT}
            if ord("W") in keys:
                if self.flight_w_since is None or ord("W") not in self.held:
                    self.flight_w_since = now
            else:
                since, self.flight_w_since = self.flight_w_since, None
                if (since is not None and now-since >= AUTO_FLIGHT_HOLD
                        and ord("W") in self.held and f.mount == 6 and f.in_battle is False
                        and not f.swimming and f.mode == "play" and f.top_page in ("","pageMainCity")):
                    self.cancel_auto_flight()
            if not f.boost_ready:
                self.boost_armed = True
            duration = max(.5,f.sprint_duration)
            if (not rejoining and f.boost_ready and self.boost_armed
                    and keys == self.held == {ord("W")} and now-self.last_boost > duration
                    and runway >= max(38.,18.*duration+9.) and f.forward and abs(f.forward[1]) < .2
                    and 6 <= (f.mount_speed or 0.) <= 11 and not f.locked
                    and f.in_battle is False and not f.swimming and f.walk_enabled is not False):
                # One state change adds Shift without clearing W. The next
                # navigation frame removes only Shift; no pause or key tap.
                keys.add(vk.VK_SHIFT)
                self.last_boost, self.boost_armed = now, False
                self.log(f"前方 {runway:.1f} m 直线平缓 · 保持前进并冲刺")
            self.keys(keys)
        else:
            self.flight_w_since = None
            self.sprint(f, keys, runway, now)

    def at_pickup(self, frame):
        return False

    def stopped_at_pickup(self, frame):
        return self.at_pickup(frame)

    def reset_chest_input(self, f, edge, *, departure):
        """Release a potentially lost key-down before retrying the current edge."""
        self.keys()
        if f.top_page not in ("", "pageMainCity") or f.walk_enabled is False:
            raise FlightStalled("跟线时角色暂时无法移动", edge=edge, departure=departure)
        if background.enabled and background.channel.pid and not background.channel.held:
            self.d.guard()
            background.channel.send("probe")
        self.view = FlightView()

    def grounded_chest_exit(self, f, path, index):
        """Find a short, level run of saved bends from a stationary, grounded mount."""
        if (f.mount_floor is not True or f.in_battle is not False or f.swimming
                or (f.mount_speed or 0) > 1 or path.near_hover(f)):
            return None
        last, distance, end = f, 0., None
        for i in range(index, len(path.points)):
            target = path.points[i]
            distance += target.flat(last)
            if (distance > MOUNT_DISTANCE or target.flat(last) > 12
                    or abs(target.y-f.y) > 1.5 or path.near_hover(target)
                    or abs(target.y-last.y) > max(.5, .35*target.flat(last))):
                break
            last, end = target, i
        return end if distance and end is not None and path.points[end].flat(f) > 1.1 else None

    def plan_chord(self, frame, start, end):
        """Return only swept edges. Never concatenate an unloaded suffix."""
        run = start.flat(end)
        if run <= 215:
            try:
                return self.query_chord(frame, start, end)
            except airpath.QueryError as exc:
                frame = getattr(exc, "frame", frame)
                if run <= 105 and exc.code in ("blocked","timeout"):
                    # Try the visibility graph with the measured yaw envelope.
                    # It sweeps both bodies and the sole, without requiring
                    # the extra 45 cm steering reserve on every narrow turn.
                    try:
                        frame, graph = self.passage_query(frame,[start,end],"MEND")
                        if ground_route.flight_grades(graph.flight)==list(graph.flight):
                            self.log("直达通道受限 · 已按骑乘体积验证局部绕行")
                            return frame,graph
                    except airpath.QueryError as blocked:
                        frame = getattr(blocked,"frame",frame)
                        if blocked.code not in ("blocked","timeout","launch","contact","unloaded"):
                            raise
                # PREFIX is a 96 m projection, not a local detour. For a
                # closer goal try the actual entrance before any partial.
                if run <= 96 or exc.code not in ("unloaded","blocked","timeout","launch"):
                    raise
                self.log(f"整段规划受阻（{exc}）· 从当前脚底搜索局部绕行")
        return self.plan_section(frame,start,end)

    def advance_from_feet(self, frame, start, end, transfer, *, avoid=()):
        """Find a swept approach when the remote entrance can't be resolved yet."""
        import safe_route

        length,run = start.distance(end),start.flat(end)
        if length<21:
            return frame,None
        # Unlike PREFIX, this fan cannot overshoot a nearby destination.
        # Approach the cliff at its own height if its foot is obstructed.
        dx,dz = (end.x-start.x)/max(run,.01),(end.z-start.z)/max(run,.01)
        options = []
        if length>54 and run>42:
            mid = mix(start,end,min(.68,62./run))
            for rise in (24.,38.,52.):
                for side in (0.,18.,-18.,32.,-32.):
                    p = XYZ(mid.x-side*dz,mid.y+rise,mid.z+side*dx)
                    if p.distance(end)<length-7:
                        options.append(p)
        for distance in (min(66.,length*.67),min(32.,length*.44),12.):
            centre = mix(start,end,distance/length)
            for rise in (0.,6.,-6.,15.,-15.):
                for offset in (0.,6.,-6.,14.,-14.):
                    p = XYZ(centre.x-offset*dz,centre.y+rise,centre.z+offset*dx)
                    if (p.distance(end)<length-6 and p.distance(start)>8
                            and abs(p.y-start.y)<=2.15*start.flat(p)):
                        options.append(p)
            if abs(end.y-start.y)>18:
                p = XYZ(start.x,start.y+math.copysign(distance,end.y-start.y),start.z)
                if p.distance(end)<length-6:
                    options.append(p)
        shelf = []
        if start.y-end.y>18 and run>24:
            # From a cliff, aiming down at the valley can put every long
            # chord into the plateau. Keep a level option past the lip.
            for along in (min(62.,run*.8),min(36.,run*.56)):
                for dy in (0.,3.):
                    p = XYZ(start.x+along*dx,start.y+dy,start.z+along*dz)
                    if p.distance(end)<length-6:
                        shelf.append(p)
        def different(p):
            v = (p.x-start.x,p.y-start.y,p.z-start.z)
            for origin,blocked in avoid:
                if origin.distance(start)>6:
                    continue
                w = (blocked.x-origin.x,blocked.y-origin.y,blocked.z-origin.z)
                if sum(a*b for a,b in zip(v,w))>.93*math.hypot(*v)*math.hypot(*w):
                    return False
            return True
        if avoid:
            options = [p for p in options if different(p)]
            shelf = [p for p in shelf if different(p)]
        if not options and not shelf:
            return frame,None
        options.sort(key=lambda p: start.distance(p)+p.distance(end)-.04*start.distance(p))
        if shelf:
            options = ([p for p in options if p.flat(start)>=20] + shelf
                       + [p for p in options if p.flat(start)<20])[:97]
        try:
            frame,choice = self.passage_query(frame,[start,*options],"AHEAD")
            if not choice:
                return frame,None
            index,_,*via = choice
            line = ground_route.flight_grades([start,*via,options[index-1]])
            if avoid and not different(line[1]):
                return frame,None
            frame,check = self.passage_query(frame,line,"SWEEP")
            if check.status=="CLEAR":
                self.log("远端入口暂不可达 · 已验证向目标接近的局部通道")
                return frame,safe_route.Flight(line,transfer,pending_terrain=True)
        except airpath.QueryError as exc:
            frame = getattr(exc,"frame",frame)
        return frame,None

    def plan_section(self,frame,start,end):
        run = start.flat(end)
        # The 96 m projection gives the search its heading, not a mandatory
        # waypoint. Lua chooses a reachable join with room to continue.
        join = mix(start,end,96/run)
        join = XYZ(join.x,min(start.y+40,max(join.y,start.y-8)),join.z)
        try:
            frame,part = self.passage_query(frame,[start,join],"PREFIX")
        except airpath.QueryError as exc:
            # A join is not a chest contact. Never raise the pickup marker
            # in response to an obstruction hundreds of metres away.
            if exc.code in ("request","query"):
                frame,part = self.query_chord(getattr(exc,"frame",frame),start,join)
            elif exc.code in ("launch","blocked","timeout"):
                frame = getattr(exc,"frame",frame)
                for metres, lift in ((64,8),(40,18),(28,0)):
                    if metres>=run-5:
                        continue
                    mid = mix(start,end,metres/run)
                    mid = XYZ(mid.x,max(mid.y,start.y+lift),mid.z)
                    try:
                        frame,part = self.passage_query(frame,[start,mid],"MEND")
                    except airpath.QueryError as error:
                        if error.code not in ("blocked","timeout","launch","contact","unloaded"):
                            raise
                        frame = getattr(error,"frame",frame)
                        continue
                    if ground_route.flight_grades(part.flight)==list(part.flight):
                        self.log("起点或续段空间受限 · 已验证局部绕行")
                        break
                else:
                    if exc.code=="launch" and hasattr(exc,"frame") and run>=96:
                        # A transfer can leave the mount on its belly with
                        # room to rise in the current pose, but none to yaw.
                        # Verify both the lift and the exit before pressing Space.
                        base = mix(start,end,36/run)
                        for dy in (3.,9.,18.,30.):
                            top = XYZ(start.x,start.y+dy,start.z)
                            mid = XYZ(base.x,max(top.y,base.y),base.z)
                            if mid.distance(end)>=start.distance(end)-5:
                                continue
                            line = (start,top,mid)
                            if ground_route.flight_grades(line)!=list(line):
                                continue
                            frame,check = self.passage_query(frame,line,"SWEEP")
                            if check.status=="CLEAR":
                                self.log("传送落点转向受限 · 已验证原位直升及前方续段")
                                return frame,airpath.PassagePlan(line,source="prefix")
                    exc.frame = frame
                    raise
            else:
                raise
        if (part.flight[-1].distance(end)>=start.distance(end)-5
                or run<96 and (part.flight[-1].x-start.x)*(end.x-start.x)
                    +(part.flight[-1].z-start.z)*(end.z-start.z) >= run*(run-3)):
            error = airpath.QueryError("blocked")
            error.frame = frame
            raise error
        return frame,replace(part,source="prefix")

    def plan_departure(self, frame, route):
        """Sweep from the mounted sole to an airborne contact, not into the floor."""
        import safe_route

        start = XYZ(*frame.mount_feet)
        pin = self.ground_destination or route.points[-1]
        contact = XYZ(pin.x,pin.y+frame.mount_below+.65,pin.z)
        confirmed = self.spawn_pin and self.spawn_pin.confirmed and start.flat(pin)<=100
        if confirmed and 32 <= start.flat(pin) <= 100 and not self.mounted_route:
            # A newly streamed spawn can replace the target at a prefix
            # boundary. Do not block on a distant landing search if we can
            # already prove the next stretch of the approach.
            direct = ground_route.flight_grades([start, contact])
            try:
                frame, check = self.passage_query(frame, direct, "SWEEP")
            except airpath.QueryError as exc:
                if exc.code not in ("blocked", "timeout", "unloaded", "contact"):
                    raise
                frame, check = getattr(exc, "frame", frame), None
            if check and check.status == "CLEAR":
                return frame, safe_route.Flight(direct, route.transfer)
            if frame.mount_feet and start.distance(XYZ(*frame.mount_feet)) <= .35:
                frame, part = self.advance_from_feet(frame, start, contact, route.transfer)
                if part is not None:
                    return frame, part
            if frame.mount_feet and start.distance(XYZ(*frame.mount_feet)) > .35:
                error = airpath.QueryError("moved")
                error.frame = frame
                raise error
        try:
            if confirmed and start.flat(pin)<=24:
                # A spawn has an arrival cylinder. Near a roof, search
                # the clear drop columns before insisting on its centre.
                frame,plan = self.passage_query(frame,(start,pin),"LAND")
            else:
                frame,plan = self.plan_chord(frame,start,contact)
        except airpath.QueryError as exc:
            if self.spawn_pin and exc.code=="contact" and start.flat(pin)>100:
                frame,part = self.plan_section(getattr(exc,"frame",frame),start,contact)
                return frame,safe_route.Flight(list(part.flight),route.transfer,pending_terrain=True)
            if not confirmed or exc.code not in ("blocked","contact","changed","launch","floor","no_exit","goal"):
                raise
            frame = getattr(exc,"frame",frame)
            try:
                if start.flat(pin)<=24:
                    frame,plan = self.plan_chord(frame,start,contact)
                else:
                    frame,plan = self.passage_query(frame,(start,pin),"LAND")
            except airpath.QueryError as blocked:
                if blocked.code not in ("blocked","contact","changed","launch","floor","no_exit","goal"):
                    raise
                frame = getattr(blocked,"frame",frame)
                for height in (3.,7.,12.,20.):
                    top = XYZ(start.x,start.y+height,start.z)
                    frame,check = self.passage_query(frame,(start,top),"SWEEP")
                    if check.status!="CLEAR":
                        continue
                    try:
                        frame,tail = self.passage_query(frame,(top,pin),"LAND")
                    except airpath.QueryError as err:
                        if err.code not in ("blocked","floor","no_exit","goal","contact","launch"):
                            raise
                        frame = getattr(err,"frame",frame)
                        continue
                    line = [start,*tail.flight]
                    if ground_route.flight_grades(line)!=line or len(line)>98:
                        continue
                    frame,check = self.passage_query(frame,line,"SWEEP")
                    if check.status=="CLEAR":
                        self.log("转向空间不足 · 已验证起飞、绕行和下落通道")
                        return frame,safe_route.Flight(line,route.transfer)
                blocked.frame = frame
                raise
        return frame,safe_route.Flight(list(plan.flight),route.transfer,pending_terrain=plan.source=="prefix")

    def refresh_flight_start(self, frame, line):
        """Recheck a short join from the current feet, discarding passed bends."""
        start = XYZ(*frame.mount_feet)
        if line[0].distance(start)>8 or start.flat(line[-1])>105 or len(line)>98:
            return frame,None
        i = 1
        while i<len(line)-1:
            a,b = line[i-1:i+1]
            if a.flat(b)<FOOT_RADIUS:
                passed = (start.y-b.y)*(b.y-a.y)>=0
            else:
                passed = (start.x-b.x)*(b.x-a.x)+(start.z-b.z)*(b.z-a.z)>=0
            if not passed:
                break
            i += 1
        points = [start,*line[i:]]
        if points[0].distance(points[1])<.02 or ground_route.flight_grades(points)!=points:
            return frame,None
        try:
            frame,check = self.passage_query(frame,points,"SWEEP")
        except airpath.QueryError as exc:
            # A stale join is expendable. The caller must regenerate if
            # the measured sole is no longer on the original start.
            if exc.code not in ("changed","moved","unloaded","blocked","timeout"):
                raise RetrySegment(f"重接起点时无法确认净空（{exc}）") from exc
            return getattr(exc,"frame",frame),None
        if (check.status!="CLEAR" or not frame.mounted or not frame.mount_feet or not frame.foot_sweep
                or not self.travel_clear(frame) or frame.swimming or start.distance(XYZ(*frame.mount_feet))>.35):
            return frame,None
        self.log(f"已从实际脚底重接前方路段 · 跳过 {i-1} 个已越过的顶点")
        return frame,points

    def replan_suffix(self, frame, start, remaining):
        """Keep only forward bends. Certify the new chord and all remaining edges together."""
        points = [start, *remaining]
        while len(points)>2:
            a,b = points[1:3]
            # If we have already entered the next edge, do not fly back
            # to its start. Only skip a shaft after clearing its height.
            if a.flat(b)<FOOT_RADIUS or (start.x-a.x)*(b.x-a.x)+(start.z-a.z)*(b.z-a.z)<=0:
                break
            if mix(a,b,project(a,b,start)).distance(start)>3:
                break
            points.pop(1)
        if (not 2<=len(points)<=98 or start.distance(points[1])<.05
                or any(start.flat(p)>105 for p in points[1:])
                or ground_route.flight_grades(points)!=points):
            return frame,None
        try:
            moving=(frame.mount_speed or 0.)>2 and start.distance(points[1])>=6
            frame,check=self.passage_query(frame,points,"REJOIN" if moving else "SWEEP")
            if moving and check.status=="BUFFERED":
                if frame.mount_feet:
                    from boss_avoid import crosses
                    actual=XYZ(*frame.mount_feet)
                    updated=[actual,*points[1:]]
                    if (actual.distance(start)<=check.margin and ground_route.flight_grades(updated)==updated
                            and not any(crosses(actual,updated[1],zone) for zone in self.zones or ())):
                        return frame,updated
                # The original line still passed the normal sweep.
                return frame,points
            if (check.status=="HIT" and check.edge==1 and check.contact=="LINE"
                    and len(points)>2 and 6<=start.flat(points[1])<=46
                    and frame.mount_feet and start.distance(XYZ(*frame.mount_feet))<=.35):
                # Try a short detour to the next bend or an unobstructed
                # later bend. Never skip the entrance to a vertical shaft.
                fan=[start,points[1]]
                for p in points[2:5]:
                    if p.flat(fan[-1])<FOOT_RADIUS or start.flat(p)>46:
                        break
                    fan.append(p)
                if len(fan)>2:
                    frame,choice=self.passage_query(frame,fan,"AHEAD")
                    if choice:
                        i,actual,*via=choice
                        joined=[start,*via,*points[i:]]
                        if (actual.distance(start)<=.35 and len(joined)<=98
                                and ground_route.flight_grades(joined)==joined):
                            frame,check=self.passage_query(frame,joined,"SWEEP")
                            points=joined
        except airpath.QueryError as exc:
            if exc.code not in ("blocked","moved","changed","unloaded","timeout","request","query"):
                raise
            return getattr(exc,"frame",frame),None
        return frame,points if check.status=="CLEAR" else None

    def generated_flight(self, frame, route):
        """Generate one loaded section at a time outside the movement controller."""
        from contextlib import nullcontext

        restarts = 0
        replans = launch_retries = slides = 0
        drift_since = None
        drift_braked = False
        new_landing = False
        last_replan = None
        last_location = None
        blocked_exits = []
        continuation = replan_started = None
        local_resets = 0
        previous = None
        use_template = True
        template_tail = None
        best_flat = math.inf
        while True:
            if (not frame.mounted or not frame.mount_feet or not frame.foot_sweep
                    or not frame.airpath or frame.airpath=="UNAVAILABLE"
                    or frame.swimming or not self.travel_clear(frame)):
                self.keys()
                raise RetrySegment("无法确认坐骑净空，未执行候选线")
            if self.spawn_pin:
                self.apply_ground_destination()
                if (landing := self.reach_spawn(frame)) is not None:
                    return landing
            origin = XYZ(*frame.mount_feet)
            target = self.ground_destination or route.points[-1]
            if previous is not None and origin.distance(target) >= previous.distance(target)-5:
                # A climb over a ridge can mask forward progress. Measure
                # against the closest approach so circling cannot earn it twice.
                if origin.flat(target) >= best_flat-5:
                    raise SectionBlocked("分段生成后没有接近目标，取消重复飞行")
                self.log(f"跨越障碍期间水平推进 {best_flat-origin.flat(target):.1f} m · 从脚底续算")
            best_flat = min(best_flat,origin.flat(target))
            preview_base = ()
            self.template_direct_hit = False
            try:
                flight = None
                if use_template:
                    import task_flights
                    use_template = False
                    candidate = task_flights.candidate(self, frame, route, template_tail)
                    if candidate:
                        import safe_route
                        section, tail = candidate
                        full = (task_flights.candidate(self, frame, route, template_tail, whole=True)
                                if tail else None)
                        prepared = None
                        if full:
                            frame, prepared = self.checked_template(frame, full[0], extended=True)
                        if prepared:
                            template_tail = ()
                            preview_base = full[0]
                        else:
                            if not frame.mount_feet or origin.distance(XYZ(*frame.mount_feet))>.35:
                                continue
                            frame, prepared = self.checked_template(frame, section)
                            template_tail = tail
                            preview_base = section
                        if prepared:
                            flight = safe_route.Flight(prepared, route.transfer, pending_terrain=bool(template_tail))
                            use_template = bool(template_tail)
                            self.log("基础路线净空通过 · 按本轮预生成路线飞行")
                        elif frame.mount_feet and origin.distance(XYZ(*frame.mount_feet))>.35:
                            continue
                if continuation is not None:
                    old_target, remaining, partial = continuation
                    continuation = None
                    if target==old_target:
                        frame,joined=self.replan_suffix(frame,origin,remaining)
                        if joined:
                            import safe_route
                            origin=joined[0]
                            flight=safe_route.Flight(joined,route.transfer,pending_terrain=partial)
                            self.log("已验证前方剩余路段 · 从实际脚底续飞")
                        elif not frame.mount_feet or origin.distance(XYZ(*frame.mount_feet))>.35:
                            continue
                if flight is None and blocked_exits and origin.distance(blocked_exits[-1][0])<=6:
                    frame,flight = self.advance_from_feet(frame,origin,target,route.transfer,avoid=blocked_exits)
                    if flight is not None:
                        self.log("先前方向持续无位移 · 选用已验通的不同方向")
                if flight is None and new_landing and self.spawn_pin and self.spawn_pin.confirmed and self.ground_destination:
                    import safe_route
                    frame,plan = self.passage_query(frame,(origin,self.ground_destination),"LAND")
                    flight = safe_route.Flight(list(plan.flight),route.transfer)
                elif flight is None:
                    frame, flight = self.plan_departure(frame, route)
            except (OSError, ValueError) as exc:
                self.keys()
                fresh = getattr(exc,"frame",frame)
                moved = fresh.mount_feet and origin.distance(XYZ(*fresh.mount_feet))>.35
                if ((moved or getattr(exc,"code",None) in ("launch","moved")) and fresh.seq!=frame.seq
                        and launch_retries < 2):
                    launch_retries += 1
                    frame = self.next(fresh)
                    self.log(f"起点净空待复核 · 刷新脚底和坐骑姿态 {launch_retries}/2")
                    continue
                if ((getattr(exc,"code",None)=="launch" or
                        getattr(exc,"code",None)=="blocked" and self.spawn_pin and self.spawn_pin.confirmed
                        and not self.mounted_route and origin.flat(target)<100) and hasattr(exc,"frame")
                        and not moved and slides<2 and fresh.mounted and fresh.mount_feet
                        and fresh.in_battle is False and not fresh.swimming):
                    fan = exit_headings(fresh,target)
                    if fan:
                        try:
                            fresh,choice = self.passage_query(fresh,fan,"EXIT")
                        except airpath.QueryError:
                            pass
                        else:
                            frame = self.slide_exit(fresh,fan,choice)
                            slides += 1
                            previous = None
                            continue
                flight = None
                if (hasattr(exc,"frame") and not moved and fresh.mounted and fresh.mount_feet
                        and getattr(exc,"code",None) in ("blocked","launch","contact","unloaded","no_exit")
                        and self.travel_clear(fresh) and not fresh.swimming):
                    frame,flight = self.advance_from_feet(fresh,origin,target,route.transfer)
                if flight is None:
                    if previous is not None:
                        raise SectionBlocked(f"从当前脚底 {terrain_routes.position(origin)} 未找到安全续段（{exc}）") from exc
                    if getattr(exc,"code",None) in ("blocked","launch","timeout","contact","no_exit","unloaded"):
                        raise SectionBlocked(f"起飞前未找到完整净空通道（{exc}）· 未执行候选线") from exc
                    raise RetrySegment(f"起飞前未找到完整净空通道（{exc}）· 未执行候选线") from exc
            if (not frame.mount_feet or not frame.mounted or not frame.foot_sweep
                    or frame.swimming or not self.travel_clear(frame)):
                raise RetrySegment("生成期间骑乘状态改变，取消飞行")
            line = flight.points
            launch_retries = 0
            if (flight is route or len(line)<2 or line[0].distance(origin)>.02
                    or ground_route.flight_grades(line)!=line):
                raise RetrySegment("飞行段未通过净空或坡度检查，取消候选线")
            if origin.distance(XYZ(*frame.mount_feet))>.35:
                frame,joined = self.refresh_flight_start(frame,line)
                if joined:
                    line,origin = joined,joined[0]
            if not frame.mounted or not frame.mount_feet:
                raise RetrySegment("重接时骑乘状态改变，取消过期路径")
            if origin.distance(XYZ(*frame.mount_feet))>.35:
                # Several short queries can finish during a single coast.
                # Bound by elapsed motion, not the number of reader ticks.
                now = time.monotonic()
                if drift_since is None:
                    drift_since = now
                if (not drift_braked and now-drift_since>.6 and (frame.mount_speed or 0.)>=6.
                        and frame.mount==6 and not self.held and frame.in_battle is False
                        and not frame.swimming and frame.top_page in ("","pageMainCity")):
                    # A skipped station can hand off an already latched W
                    # even when the previous controller has released it.
                    self.cancel_auto_flight()
                    drift_braked = True
                    frame = self.next(frame)
                    continue
                if now-drift_since > 2.5:
                    raise SectionBlocked("脚底持续移动，无法确认安全的动态起点")
                self.keys()
                if (frame.mount_speed or 0.)>2:
                    frame = self.next(frame)
                continue
            drift_since = None
            drift_braked = False
            if self.spawn_pin and self.apply_ground_destination():
                restarts += 1
                if restarts>3:
                    raise RetrySegment("生成时起点或目标仍在移动，取消过期路径")
                continue
            restarts = 0
            new_landing = False
            path = Path(line,preserve=True,strict=True,strict_height=self.strict_height,vertices=line[1:-1])
            path.drops.clear()
            path.climbs.clear()
            path.surveyed = True
            path.partial = flight.pending_terrain
            if replan_started is not None:
                self.log(f"重新规划完成 · 含等待游戏返回 {(time.monotonic()-replan_started)*1000:.0f} ms")
                replan_started = None
            self.log(f"净空检查通过 · {'分段' if path.partial else '整段'} {path.length:.1f} m"
                     f" · {len(line)-2} 个绕障点 · {terrain_routes.position(origin)} → {terrain_routes.position(path.end)}")
            if self.navigation is not None:
                self.navigation.advance(path,0.)
            overlay = (route_preview.flight(self.spot,line) if self.navigation is not None
                       and not self.mounted_route and not self.spawn_pin else nullcontext())
            compare = (route_preview.comparison(frame.world, line, preview_base,
                         blocked=self.template_direct_hit and bool(preview_base)
                         and origin.distance(preview_base[0])<.02 and path.end.distance(preview_base[-1])<.02)
                       if self.navigation is not None and (len(line)>2 or len(preview_base)>2)
                       else nullcontext())
            with overlay, compare:
                try:
                    if path.partial:
                        previous = origin
                        frame = self.track_chest_path(path,frame,0.,window=FlightRoute(path,path.length,(3.,3.)))
                        continue
                    follow = self.follow_chest_path if self.mounted_route else self.follow_flight_path
                    return follow(path,frame,0.)
                except ReplanFlight as change:
                    use_template = False
                    frame = change.frame
                    replan_started = time.monotonic()
                    if change.resume_index is not None:
                        continuation = target, path.points[change.resume_index:], path.partial
                    new_landing = isinstance(change,ReplanLanding)
                    location = XYZ(*frame.mount_feet)
                    remaining = location.distance(target)
                    if last_replan is None or remaining < last_replan-5:
                        last_replan,last_location,replans,local_resets = remaining,location,0,0
                    elif last_location.distance(location)>12 and local_resets<2:
                        # A real climb around a cliff can temporarily move
                        # away from the goal. Don't charge the old stall to
                        # the new location. Bound detours until net progress.
                        last_location,replans = location,0
                        local_resets += 1
                    if isinstance(change,ReplanStall):
                        blocked_exits = [(p,q) for p,q in blocked_exits if p.distance(location)<6]
                        blocked_exits.append((location,change.toward))
                        self.reset_chest_input(frame,(location,change.toward),departure=False)
                    replans += 1
                    if replans>4:
                        raise SectionBlocked("连续重规划未接近目标，取消原地循环")
                    previous = None
                    self.log(f"{change} · 从脚底 {terrain_routes.position(XYZ(*frame.mount_feet))} 重新规划至目标")
                except NewFlightTarget as changed:
                    frame = changed.frame
                    previous = None
                    restarts += 1
                    if restarts>3:
                        raise RetrySegment("目标连续变化，取消过期路径")

    def checked_template(self, frame, points, *, extended=False):
        """Compare a local, swept shortcut with the automatic graph hints."""
        fallback = None
        if not extended and len(points)>2:
            direct = [points[0], points[-1]]
            if ground_route.flight_grades(direct)==direct:
                frame, check = self.passage_query(frame, direct, "SWEEP")
                if check.status == "CLEAR":
                    return frame, direct
                self.template_direct_hit = check.status=="HIT"
        if extended or len(points)>2:
            try:
                frame, plan = self.passage_query(frame, points, "SHORTCUT")
            except airpath.QueryError as exc:
                if exc.code not in ("blocked","unloaded","timeout","launch","contact",
                                    "changed","request","query"):
                    raise
                frame = getattr(exc,"frame",frame)
            else:
                short = list(plan.flight)
                original = sum(p.distance(q) for p,q in zip(points,points[1:]))
                if ground_route.flight_grades(short)==short:
                    if (plan.length < original-.005 or
                            (plan.length <= original+.005 and len(short)<=len(points))):
                        self.log(f"净空航线 · {original:.1f} → {plan.length:.1f} m · "
                                 f"中间点 {len(points)-2} → {len(short)-2}")
                        return frame, short
                    fallback = short
        if extended:
            # Beyond the normal sweep radius only the extended check can
            # certify a line. Unknown terrain falls back to the local prefix.
            return frame, fallback
        # A tight corridor may pass the normal body sweep but not the wider
        # steering reserve. Compare only complete, independently swept paths.
        frame, check = self.passage_query(frame, points, "SWEEP")
        return frame, points if check.status=="CLEAR" else fallback

    def query_chord(self, frame, start, end):
        try:
            return self.passage_query(frame, [start,end], "SHORTCUT")
        except airpath.QueryError as exc:
            frame = getattr(exc, "frame", frame)
            if (exc.code not in ("query","request") and exc.code in airpath.ERRORS
                    or start.flat(end)>105):
                raise
            frame, check = self.passage_query(frame, [start,end], "SWEEP")
            if check.status == "CLEAR":
                return frame, airpath.PassagePlan((start,end))
            reason = {"START":"launch","END":"contact"}.get(check.contact,"blocked")
            error = airpath.QueryError("unloaded" if check.status=="UNKNOWN" else reason)
            error.frame = frame
            raise error from exc

    def passage_query(self, raw, points, kind):
        """Wait at rest for a repair, or for a landing/foot confirmation."""
        if raw.mounted and ord("W") in self.held:
            self.replay_speed(raw,set(),0.,time.monotonic())
        else:
            self.keys()
        probe = airpath.Passage(raw, points, self.zones, kind=kind)
        probe_origin = XYZ(*raw.mount_feet) if raw.mount_feet else None
        started = time.monotonic()
        waiting = False
        try:
            probe.begin()
            while True:
                raw = self.next(raw)
                if raw.swimming or not self.travel_clear(raw):
                    raise RetrySegment("复查通道时战斗或水面状态变化")
                answer = probe.check(raw)
                if answer is not None:
                    return raw, answer
                elapsed = time.monotonic() - started
                if elapsed >= .65 and not waiting:
                    waiting = True
                    self.log(f"等待地形查询 · {kind} · {points[0].flat(points[-1]):.1f} m")
                if (elapsed >= .35 and kind in ("SHORTCUT", "LAND", "MEND")
                        and self.spawn_pin and raw.mount_feet and not self.mounted_route
                        and XYZ(*raw.mount_feet).distance(points[0]) > .35
                        and probe_origin and probe_origin.distance(points[0]) <= .35):
                    raise airpath.QueryError("moved")
        except airpath.QueryError as exc:
            exc.frame = raw
            raise
        finally:
            probe.close()
            if waiting:
                self.log(f"地形查询结束 · {kind} · {(time.monotonic()-started)*1000:.0f} ms")

    def slide_exit(self, raw, candidates, exit_choice):
        """Leave an obstructed turn in one checked direction without panning."""
        i, origin = exit_choice
        exit_point = candidates[i]
        f = flight_feet(raw)
        if not f.tracking_feet or origin.distance(f) > .24 or not f.forward:
            raise RetrySegment("实测起点变化，取消窄处平移")
        direction = toward(f,exit_point)
        length = origin.flat(exit_point)
        dx, dz = (exit_point.x-origin.x)/length, (exit_point.z-origin.z)/length
        yaw = math.atan2(f.forward[0],f.forward[2])
        rig = airpath.occupants(raw)
        self.log(f"原地转向受阻 · 保持朝向平移 {length:.1f} m 至已验通的转向区")
        if self.navigation is not None:
            self.navigation.advance(Path([origin,exit_point], preserve=True, strict=True),0.)
        try:
            for _ in range(23):
                self.keys(direction)
                raw = self.next(raw)
                f = flight_feet(raw)
                if (not f.tracking_feet or airpath.occupants(raw) != rig or not f.forward
                        or f.in_battle is not False or f.swimming or f.walk_enabled is False
                        or abs(yaw_delta(f,yaw)) > 8):
                    raise RetrySegment("平移过程中状态或视角变化，取消转向")
                x, z = f.x-origin.x, f.z-origin.z
                advance = x*dx + z*dz
                if advance < -.45 or abs(x*dz-z*dx) > .8 or abs(f.y-origin.y) > 1.35:
                    break
                if advance >= length-min(1.,.12*(raw.mount_speed or 0)):
                    break
        finally:
            self.keys()
        # The pair can turn once the entire yaw envelope is free. The
        # follow-up query will use the actual sole after key-up, never
        # assume we arrived at the predicted end of this slide.
        for _ in range(12):
            raw = self.next(raw)
            if (not raw.mounted or not raw.mount_feet or raw.in_battle is not False
                    or raw.swimming or airpath.occupants(raw) != rig):
                raise RetrySegment("平移后骑乘状态变化")
            if (raw.mount_speed or 0) < 1.:
                return raw
        raise RetrySegment("窄处平移后未能确认实际位置")

    def stop_for_repair(self, hit, raw):
        self.keys()
        for _ in range(20):
            last = flight_feet(raw)
            raw = self.next(raw)
            f = flight_feet(raw)
            if not f.tracking_feet or f.in_battle is not False or f.swimming:
                raise RetrySegment("绕行前骑乘状态变化")
            here = XYZ(f.x, f.y, f.z)
            if here.distance(last) < .12 and (raw.mount_speed or 0) < 2:
                break
        else:
            raise RetrySegment("重新规划前未能停稳")
        a, b = hit.edge
        if hit.contact == "VERTICAL":
            self.log(f"升降输入重置后仍未移动 · 从脚底 {terrain_routes.position(here)} 另找通道")
        elif hit.contact == "REJOIN":
            self.log(f"越点后直连受阻 · 从当前脚底重新接向 {terrain_routes.position(b)}")
        else:
            self.log(f"脚底线碰撞 · {terrain_routes.position(a)} → {terrain_routes.position(b)}"
                     f" · {dict(START='起点', END='终点', LINE='线段')[hit.contact]}")
        return raw, here

    def repair_flight(self, window, hit, raw, s, *, terminal):
        """Retain the graph beyond the repair. Only try walking after air fails."""
        raw, here = self.stop_for_repair(hit, raw)
        path = window.path
        a, b = hit.edge
        if (hit.contact != "VERTICAL" and terminal and self.spawn_pin and self.ground_destination and not self.surface_route
                and raw.surface_nav and here.flat(self.ground_destination) <= 100):
            # A canopy may cover both a bend and the old high approach.
            # Search the ground graph to the real station before treating
            # the obstructed air gate as a required endpoint.
            raw, low = self.choose_surface(raw, path.points, blocked=True)
            if low and len(low) >= 2:
                self.log("上方受阻 · 改沿已复查的地面路线低飞")
                return raw, airpath.PassagePlan(tuple(low))
            here = XYZ(*raw.mount_feet)

        def attempt(mode, points):
            nonlocal raw
            try:
                raw, result = self.passage_query(raw, points, mode)
                return result
            except airpath.QueryError as exc:
                if exc.code not in ("blocked", "no_exit", "goal", "floor", "changed"):
                    raise
                raw = self.next(raw)

        def suffix(mark):
            return tuple(p for p, m in zip(path.points, path.marks) if mark < m <= window.end)

        if hit.contact == "VERTICAL":
            # The game did not move along a clear shaft. Do not report a
            # wall or return the identical vertical chord from a MEND query.
            tail = suffix(hit.beyond)
            if tail and not path.edited and not path.near_hover(b):
                next_point = tail[0]
                run = b.flat(next_point)
                if run >= 3.:
                    join = mix(b, next_point, min(1., 10./run))
                    if abs(join.y-here.y) <= 1.65*here.flat(join):
                        direct = attempt("AHEAD", (here, join))
                        if direct:
                            _, start, *via = direct
                            rest = tail[1:] if run <= 10. else tail
                            self.log("直升降无响应 · 已复查斜向接回下一段")
                            return raw, airpath.PassagePlan((start, *via, join, *rest))
            # Keep a mandatory gate. Check both chords, including the
            # departure from the measured sole, before taking a side exit.
            heading = math.atan2(tail[0].x-b.x, tail[0].z-b.z) if tail else 0.
            for angle in (90, -90, 0, 180):
                axis = heading + math.radians(angle)
                side = XYZ(here.x+3.5*math.sin(axis), here.y, here.z+3.5*math.cos(axis))
                route = (here, side, b)
                clear = attempt("SWEEP", route)
                if clear and clear.status == "CLEAR":
                    self.log("直升降无响应 · 已复查侧向绕行和接入段")
                    return raw, airpath.PassagePlan((*route, *tail))
            # Continue with the normal air and supported walk search,
            # leaving the stalled column behind.
            hit = airpath.Obstruction(hit.edge, hit.at, hit.beyond, "REJOIN")

        spawn_approach = (terminal and self.spawn_pin and self.spawn_pin.confirmed and self.ground_destination
                          and here.flat(self.ground_destination) <= 92 and window.arrival
                          and window.arrival[1] == SPAWN_DROP_HEIGHT)
        if spawn_approach and (hit.contact == "REJOIN" or
                               hit.contact == "END" and b.flat(self.ground_destination) < 4):
            landing = attempt("LAND",(here,self.ground_destination))
            if landing:
                self.log("原进场点空间不足 · 已验证侧向进场与角色下落通道")
                return raw, airpath.PassagePlan((*landing.flight,self.ground_destination))
        if hit.contact == "LINE" and s <= hit.at + .01:
            choices = attempt("OPTIONS", (a, b))
            if choices:
                name, best = choices[0]
                label = {"LEFT": "左绕", "RIGHT": "右绕", "OVER": "上绕", "UNDER": "下绕"}[name]
                self.log(f"可行方案 {len(choices)} 条 · 选用{label} {best.length:.1f} m")
                prefix = tuple(p for p, m in zip(path.points, path.marks) if s < m < hit.at)
                line = (here, *prefix, *best.flight, *suffix(hit.beyond))
                return raw, airpath.PassagePlan(line)
            if hit.at > s+2.:
                # When an artificial scan boundary lies inside an obstacle,
                # repair from the last clear corner, not across earlier turns.
                prefix = tuple(p for p,m in zip(path.points,path.marks) if s+.01<m<hit.at-.01)
                for join,point in window.beyond_obstacle(hit,hit.at):
                    fixed = attempt("MEND",(a,point))
                    if fixed:
                        self.log(f"已从前方转角绕过连续障碍 · 局部路线 {fixed.length:.1f} m")
                        return raw,airpath.PassagePlan((here,*prefix,*fixed.flight,*suffix(join)))

        # A blocked vertex cannot be the endpoint of either adjacent
        # bypass. Advance to a safe station on the far side of that vertex.
        end = hit.beyond
        if hit.contact == "REJOIN":
            end = window.forward_join(here,end)
        if hit.contact == "END" and end < window.end:
            end = min(window.end, path.marks[path.segment(end)+1], end+18)
            if hit.at > s+2. and hit.at-s < 90. and end-hit.at <= 94.:
                # Repair the obstructed section locally. The new flight
                # window re-sweeps from the actual feet to the retained bends.
                cut = path.at(hit.at)
                join = window.approach(cut,path.at(end),end)
                if cut.distance(join)>.35:
                    local = attempt("MEND",(cut,join))
                    if local:
                        head = tuple(p for p,m in zip(path.points,path.marks) if s+.01<m<hit.at-.01)
                        tail = (path.at(end),) if end==window.end and window.arrival else suffix(end)
                        self.log(f"保留前方通道 · 仅绕开局部受阻线段 {end-hit.at:.1f} m")
                        return raw, airpath.PassagePlan((here,*head,*local.flight,*tail))
        end = min(end, s+94)
        marks = window.stations(s, end)
        end = marks[-1]
        part = (here, *(path.at(m) for m in marks[1:]))
        final = terminal and end == window.end
        part = (*part[:-1],window.approach(part[-2],part[-1],end))
        fixed = attempt("MEND", part)
        if fixed:
            self.log(f"已复查空中绕行 · {fixed.length:.1f} m")
            tail = (path.at(end),) if final and window.arrival else suffix(end)
            return raw, airpath.PassagePlan(fixed.flight + tail)
        for join, point in window.beyond_obstacle(hit,s):
            fixed = attempt("MEND", (here,point))
            if fixed:
                self.log(f"绕开连续受阻顶点 · 已复查 {fixed.length:.1f} m · 接回前方路径")
                return raw, airpath.PassagePlan(fixed.flight + suffix(join))
        if hit.contact in ("START", "REJOIN"):
            # The failed vertical spur is expendable. Search toward the
            # next useful chord without ever restoring an overrun vertex.
            join, target = end, part[-1]
            for p, mark in zip(path.points, path.marks):
                if target.flat(here) >= 1. or mark > window.end:
                    break
                if mark > join and here.flat(p) < 90.:
                    join, target = mark, window.approach(here,p,mark)
            for _ in range(3):
                fan = exit_headings(raw,target)
                choice = attempt("EXIT",fan) if fan else None
                if not choice:
                    break
                prev = here
                raw = self.slide_exit(raw,fan,choice)
                here = XYZ(*raw.mount_feet)
                if spawn_approach:
                    landing = attempt("LAND",(here,self.ground_destination))
                    if landing:
                        self.log("已移出窄处 · 已复查直达目标的进场与下落通道")
                        return raw, airpath.PassagePlan((*landing.flight,self.ground_destination))
                later = window.forward_join(here,join)
                if later > join:
                    join, target = later, window.approach(here,path.at(later),later)
                fixed = attempt("MEND",(here,target))
                if fixed:
                    self.log("已移出窄处 · 从实际脚底接回前方路线")
                    tail = (path.at(join),) if terminal and join == window.end and window.arrival else suffix(join)
                    return raw, airpath.PassagePlan(fixed.flight + tail)
                part = (here,*part[1:])
                if here.flat(prev)<.45:
                    break
        if (hit.contact in ("START", "REJOIN") and part[-1].y > here.y+.3
                and here.flat(part[-1]) > .5):
            # A transfer slab or ledge can intersect the yaw envelope at
            # the live origin. Prove a vertical exit in the current pose
            # and the whole outgoing chord before commanding any movement.
            for rise in (1.25, 2.5, 4., 6.):
                lift = XYZ(here.x, here.y+rise, here.z)
                tested = attempt("SWEEP", (here, lift, part[-1]))
                if tested and tested.status == "CLEAR":
                    self.log(f"当前位置转向空间不足 · 已复查直升 {rise:.2f} m 后接回前方")
                    tail = (path.at(end),) if final and window.arrival else suffix(end)
                    return raw, airpath.PassagePlan((here, lift, part[-1], *tail))
        if terminal and self.spawn_pin and self.ground_destination and here.flat(self.ground_destination) <= 85:
            # A covered station may have no airborne contact at the gate.
            # Preserve the pin, search lower approaches, then a floor walk.
            p = self.ground_destination
            for gap in (1.1, .55, 1.85):
                low = XYZ(p.x, p.y+raw.mount_below+gap, p.z)
                fixed = attempt("MEND", (here, low))
                if fixed:
                    self.log(f"上方受阻 · 选用低位进场，坐骑底部离地 {gap:.2f} m")
                    return raw, airpath.PassagePlan((*fixed.flight, p))
            if not self.keep_for_capture and getattr(self.d,"capture_only",False) is not True:
                mixed = attempt("HYBRID",(here,p))
                if mixed:
                    name = {"UNITY":"Unity 导航网格","WORLD":"世界导航网格","DIRECT":"连续地面通道"}[mixed.source]
                    self.log(f"已复查下骑点 · 飞行接{name}步行至奇波地面位置")
                    return raw,mixed
            bridge = attempt("FINISH", (here, p))
            if bridge and not bridge.resume:
                return raw, bridge
        bridge = attempt("FINISH" if final else "CROSS", part)
        if not bridge:
            raise ChestFlightStalled("坐骑无法绕行，未找到有地面支撑的步行通道",
                                     edge=hit.edge, departure=self.departure and hit.at < .1)
        self.log("空中无可用通道，已复查落脚点、步行路段及出口")
        return raw, airpath.PassagePlan(bridge.flight, bridge.walk, bridge.resume + suffix(end))

    def checked_walk(self, raw, points):
        """Revalidate the real drop position, then the actual walking pose."""
        raw, check = self.passage_query(raw, points, "STRIDE")
        if check.status != "CLEAR" or (raw.mount_speed or 0) >= WALK_DISMOUNT_SPEED:
            raise RetrySegment("下骑口未能通过复查")
        off = self.land_for_walk(raw, points[0])
        walk = (XYZ(off.x, off.y, off.z), *points[1:])
        off, check = self.passage_query(off, walk, "STRIDE")
        if check.status != "CLEAR" or off.mount != 0 or off.grounded is not True:
            raise RetrySegment("实际落脚点与已测步道不符")
        floor = Path(walk, preserve=True, strict=True, vertices=walk[1:-1])
        return self.walk_corridor(off, floor, 0, len(floor.points)-1, require_floor=True)

    def flight_arrival(self, path):
        if self.spawn_pin:
            return SPAWN_RADIUS, SPAWN_DROP_HEIGHT
        return 3., min(3.,path.strict_height)

    def follow_flight_path(self, path, raw, s, *, walk_gate=None):
        end = path.length if walk_gate is None else path.marks[walk_gate]
        arrival = self.flight_arrival(path) if walk_gate is None else None
        window = FlightRoute(path, end, arrival)
        return self.track_chest_path(path, raw, s, walk_gate=walk_gate, window=window)

    def steer_chest(self, f, path, points, index, t, now, radius, height, *, tight):
        """Track a checked chord from the current feet. No velocity projection."""
        a, b = points[index-1:index+1]
        flat, run = b.flat(f), a.flat(b)
        aim = mix(a, b, min(1., t+6./max(.01,run)))
        if aim.flat(f) < .35:
            aim = b
        keys = set()
        shaft = path.column(index) or (getattr(path,"surveyed",False) and run<=3.
            and abs(b.y-a.y)>max(3.,2.15*run) and flat<=3.)
        final = index == len(points)-1
        passed = run >= FOOT_RADIUS and (b.x-f.x)*(b.x-a.x)+(b.z-f.z)*(b.z-a.z) <= 0
        docking = ((final and not getattr(path,"partial",False) and (flat <= 3. or passed))
                   or (path.near_hover(b) and flat <= 3. and not shaft))
        delta = b.y-f.y
        self.view.tracking = True
        self.view.chest_guide = not (tight or shaft)
        if docking:
            # S reverses a steep camera grade too. Level only the pitch so
            # small lateral dock corrections cannot send us up or down.
            if shaft and abs(delta)>1. and flat <= radius:
                self.pan_route(f,None,now,points=points,index=index)
            elif f.forward and not f.locked and (not shaft or abs(f.forward[1]) >= .48):
                start = XYZ(f.x,f.y,f.z)
                level = XYZ(f.x+10*f.forward[0],f.y,f.z+10*f.forward[2])
                self.pan_route(f,bearing(a,b) if not shaft else None,now,points=(start,level))
            if flat > radius and (flat > 3. or abs(delta) <= max(1.,flat)):
                keys = toward(f,b)
            if delta > height:
                keys.add(vk.VK_SPACE)
            elif delta < -height and not f.mount_floor:
                keys.add(vk.VK_CONTROL)
            return keys
        yaw = self.view.guide_yaw(f,a,b) if self.view.chest_guide else None
        if self.view.chest_guide and (arc_yaw := path.arc_yaw(index,t,f)) is not None:
            yaw = arc_yaw
        pan = self.pan_route(f, yaw, now, points=points, index=index,
                             at_rest=not self.held)
        if not shaft or (flat > radius and (flat > 3. or abs(b.y-f.y) <= height or tight)):
            course = heading(f,aim)
            if (passed or flat <= radius) and flat <= 3.:
                # A near miss on a ramp is not a vertical shaft. Keep the
                # directed heading and let the next checked chord take over.
                course = math.radians(yaw_delta(f,bearing(a,b))) if run >= .25 else course
            if yaw is not None and not f.locked and flat > 3.:
                corrected = math.radians(yaw_delta(f,yaw))
                if abs(math.remainder(corrected-heading(f,b),2*math.pi)) < math.radians(45):
                    course = corrected
            angle = math.remainder(course-pan, 2*math.pi)
            sector = round(angle/(math.pi/4)) % 8
            if not tight and not shaft and flat > 3 and ord("W") in self.held:
                if (yaw is not None and not f.locked and abs(angle) <= math.radians(52)
                        and abs(math.remainder(heading(f,b)-pan,2*math.pi)) <= math.radians(60)):
                    # Keep W through a pan. One frame of A/D followed by
                    # its release can cancel forward movement in the game.
                    sector = 0
                elif (sector in (2,6) and abs(angle) <= math.radians(96)
                      and not getattr(path,"surveyed",False)):
                    sector = 1 if sector == 2 else 7
            keys.update(map(ord, DIRECTIONS[sector]))
        # For ordinary flight the camera supplies the slope. Keep both
        # altitude keys up throughout the height band. Outside it correct
        # the actual cross-track error, never alternate on opposite sides
        # of the centre line. Narrow approaches retain their own tolerance.
        if keys and not shaft:
            if self.view.chest_guide and not f.locked:
                if run >= FOOT_RADIUS:
                    # A steep ramp can start while boarding still locks
                    # pitch. Compare the measured sole to the grade at the
                    # current XZ, never a projected velocity or old vertex.
                    along = ((f.x-a.x)*(b.x-a.x)+(f.z-a.z)*(b.z-a.z))/(run*run)
                    grade = (b.y-a.y)/run
                    error = a.y+(b.y-a.y)*min(1.,max(0.,along))-f.y
                    assist = vk.VK_SPACE if error > 0 else vk.VK_CONTROL
                    # Use a smaller release band so a slow camera neither
                    # toggles height keys nor sacrifices forward motion.
                    band = .35 if assist in self.held else (.75 if abs(grade) >= .28 else 1.1)
                    if (abs(error) > band and error*delta > 0 and abs(delta) > .55
                            and (error > 0 or not f.mount_floor)):
                        keys.add(assist)
                return keys
            guide = a.y + t*(b.y-a.y)
            band = min(path.strict_height, 3.)
            if tight:
                band = min(band, .65)
            if flat > 3:
                delta = guide-f.y
                height = band
            elif index < len(points)-1 and not tight:
                height = band
        if delta > height:
            keys.add(vk.VK_SPACE)
        elif delta < -height and not f.mount_floor:
            keys.add(vk.VK_CONTROL)
        return keys

    def track_chest_path(self, path, raw, s, *, walk_gate=None, window=None):
        """Follow one directed edge at a time, in the rider's foot coordinates."""
        points = path.points if walk_gate is None else path.points[:walk_gate+1]
        partial = getattr(path,"partial",False)

        def next_vertex(progress):
            # Contact exactly at an intermediate gate must still pass the
            # stop check before we let go of the mount.
            return min(path.segment(progress) + 1, len(points)-1)

        def switch_route(station):
            nonlocal path, points, walk_gate, index, s, best, progress, sector, trim_index, report, reset_at
            path = window.path
            if walk_gate is not None:
                walk_gate = min(range(len(path.marks)), key=lambda j: abs(path.marks[j]-window.end))
            points = path.points if walk_gate is None else path.points[:walk_gate+1]
            s = report = station
            index = next_vertex(s)
            best, progress, sector, trim_index, reset_at = math.inf, now, None, None, None
            if self.navigation is not None:
                self.navigation.advance(path, s)

        if len(points) < 2:
            self.keys()
            return raw
        index = next_vertex(s)
        motion = FlightMotion()
        interrupted = getattr(self.d, "interrupted", 0)
        best, progress = math.inf, time.monotonic()
        sector = missing = None
        braking = False
        self.view = FlightView()
        reset_at = None
        trim_index, settle_until = None, 0.
        walked = False
        forward_since = None
        check_brake = False
        report = s
        still = FlightStillness()
        still_index = index
        settled_at = None
        landing_since = None
        align_until = time.monotonic()+.65 if getattr(path,"surveyed",False) and not self.held else 0.
        try:
            while index < len(points):
                now = time.monotonic()
                if self.capture_check and (resume := self.capture_check(self, raw)) is not None:
                    raw = resume
                    if self.resume_nearest:
                        self.resume_nearest = False
                        s, raw = self.rejoin(path, raw, minimum=s)
                        index = next_vertex(s)
                    interrupted = None
                    continue
                if interrupted != getattr(self.d, "interrupted", 0):
                    still = FlightStillness()
                    interrupted = getattr(self.d, "interrupted", 0)
                    best, progress, sector, motion = math.inf, now, None, FlightMotion()
                    self.view = FlightView()
                    trim_index = None
                    reset_at = None
                    braking = False
                    check_brake = False
                f = flight_feet(raw)
                if not f.tracking_feet or not f.mounted:
                    self.keys()
                    if missing is None:
                        missing = now
                    if now - missing > 1:
                        raise ChestFlightStalled("骑乘脚下坐标持续不可用，已停止移动")
                    raw = self.next(raw)
                    continue
                missing = None
                if not self.mounted_route and walk_gate is None and not partial:
                    if self.spawn_pin and self.apply_ground_destination() and window:
                        if getattr(path,"surveyed",False):
                            raise NewFlightTarget(raw)
                        if path.end.distance(self.ground_destination) > .05:
                            revised = window.retarget(f,s,self.ground_destination)
                            switch_route(revised)
                            if len(points)<2:
                                return raw
                    if self.spawn_pin and not self.spawn_pin.confirmed and path.end.flat(f) <= 5:
                        self.keys()
                        if now-progress > 4:
                            raise SectionBlocked("未读到奇波位置下方的地面，未按空中坐标到站")
                        raw = self.next(raw)
                        continue
                    if (self.spawn_pin and (not self.pass_through or self.route_test) and not self.keep_for_capture
                            and getattr(self.d,"capture_only",False) is not True
                            and getattr(path,"surveyed",False) and self.over_spawn(raw)
                            and (raw.mount_speed or 0.)>2.5):
                        # A valid drop at 10 m/s can drift onto an upper
                        # platform during T. Recheck the actual column after
                        # releasing movement before committing to the drop.
                        self.replay_speed(raw,set(),0.,now)
                        for _ in range(9):
                            raw = self.next(raw)
                            if not raw.mounted or not raw.mount_feet or raw.swimming:
                                raise RetrySegment("减速时骑乘状态改变，取消下落")
                            if not self.over_spawn(raw) or (raw.mount_speed or 0.)<=2.5:
                                break
                        if not self.over_spawn(raw) or (raw.mount_speed or 0.)>2.5:
                            raise ReplanLanding(raw,"减速时离开下落通道，复查实际脚底至地面")
                        f = flight_feet(raw)
                    if self.spawn_pin and (landing := self.reach_spawn(raw)) is not None:
                        return landing
                    if (window and self.ground_destination and index == len(points)-1
                            and path.end.flat(f) <= SPAWN_RADIUS and window.arrival
                            and window.arrival[1] == SPAWN_DROP_HEIGHT):
                        # A roof blocks the jump. Verify the whole remaining
                        # approach, including the route under the overhang.
                        self.log("下方未确认可落地 · 保持骑乘，沿原路线接近")
                        window.arrival = (.65, 1.)
                    if self.pass_station(raw,path,s) or (
                            (not self.spawn_pin or self.spawn_pin.confirmed)
                            and self.at_combat_station(raw,path.end,path,s)):
                        return raw
                if ord("W") not in self.held:
                    forward_since = None
                motion.observe(f, now, released=self.used_forward and not self.held)
                if check_brake:
                    if self.held or (motion.step_start is not None and motion.horizontal < .85):
                        check_brake = False
                    elif motion.moving_after_brake(f, self.held):
                        # Never toggle auto-flight twice on the same release.
                        self.log("取消自动飞行后仍持续移动，重置输入并按当前位置修正")
                        self.reset_chest_input(f, None, departure=False)
                        check_brake = False
                        raw = self.next(raw)
                        continue
                if self.used_forward and (motion.run_on >= .18 or motion.auto_flying):
                    self.cancel_auto_flight(motion)
                    motion.brake_drift = None
                    check_brake = True
                    # Preserve the velocity history. Resetting it here would
                    # report a false stop if the next sample crosses the goal.
                    braking = True
                    raw = self.next(raw)
                    continue

                # Check an actual handoff before treating a crossed plane
                # as a miss. A distant crossing or another floor is not a join.
                contact = path.forward_contact(f, s, stop_at=walk_gate, previous=motion.step_start)
                if window and walk_gate is None and getattr(path,"surveyed",False):
                    a,b = points[index-1:index+1]
                    through = partial or index < len(points)-1
                    run = a.flat(b)
                    # Crossing the XZ plane of a tall, narrow shaft does
                    # not mean we have climbed it. A 2.7 m run on a 27 m
                    # ascent can be traversed in three frames.
                    steep = run<=3. and abs(b.y-a.y)>max(3.,2.15*run)
                    crossed = ((f.y-b.y)*(b.y-a.y) >= 0 if path.column(index) or steep
                               else run > .01 and (f.x-b.x)*(b.x-a.x)+(f.z-b.z)*(b.z-a.z) >= 0)
                    if partial and index == len(points)-1 and (crossed or
                            (b.flat(f)<=3 and abs(b.y-f.y)<=3)):
                        self.log("已越过分段衔接点 · 从当前脚底续算" if crossed else "已进入衔接范围 · 从当前脚底续算")
                        self.replay_speed(raw,set(),0.,now)
                        return raw
                    joined = (index < len(points)-1 and not path.column(index)
                              and not path.column(index+1) and contact is not None
                              and path.marks[index] < contact <= path.marks[index+1]
                              and path.at(contact).distance(f) <= FOOT_RADIUS
                              and b.distance(f)<=4.)
                    if through and crossed and not joined and not path.column(index) and not path.column(index+1):
                        self.replay_speed(raw,set(),0.,now)
                        raise ReplanFlight(raw,f"越过顶点 {index}，不折返",resume_index=index+1)
                    q = mix(a,b,project(a,b,f))
                    if (not joined and b.distance(f)>3 and (q.flat(f)>3 or abs(q.y-f.y)>3)
                            and not (not through and b.flat(f)<=3)):
                        self.replay_speed(raw,set(),0.,now)
                        raise ReplanFlight(raw,f"偏离第 {index} 段 {q.distance(f):.1f} m",resume_index=index)
                if contact is not None:
                    s = contact
                    index = next_vertex(s)
                    best, progress, sector = math.inf, now, None
                    braking = False
                    self.log(f"已接上后续路径线 · 沿线 {s:.1f} m · 继续前往顶点 {index}")
                while index < len(points):
                    a, b = points[index-1:index+1]
                    final = index == len(points)-1
                    tight = path.near_hover(b) and (final or a.distance(b) < 3
                                                    or b.distance(points[index+1]) < 3)
                    radius = (.55 if final else .48) if tight else FOOT_RADIUS
                    height = min(.25 if tight else FOOT_HEIGHT, path.strict_height)
                    if final and window and window.arrival:
                        radius, height = window.arrival
                    if final and not partial and self.spawn_pin and self.ground_destination is not None:
                        # Until a same-frame clear vertical column is seen,
                        # continue to the next approach instead of assuming
                        # that an overhead XZ match reaches the cave floor.
                        margin = SPAWN_RADIUS-b.flat(self.ground_destination)
                        radius = min(radius, .75, max(.15,margin-.05))
                        height = min(height, 1.)
                    inside = b.flat(f) <= radius and abs(b.y-f.y) <= height
                    if (window and not final and not path.edited and a.distance(b) <= .55
                            and b.flat(f) <= 3.):
                        # Graph joins can contain two nearly identical
                        # vertices. Do not orbit a sub-metre height seam.
                        inside = True
                    if (window and self.mounted_route and walk_gate is None
                            and index == len(points)-2 and window.arrival
                            and path.column(index+1) and points[-1].flat(f) <= window.arrival[0]
                            and abs(points[-1].y-f.y) <= window.arrival[1]):
                        # Coast can carry the sole straight into a short final
                        # drop. Retire its entrance, then check the normal
                        # terminal speed and position on the next iteration.
                        inside = True
                    if inside and final and not partial and walk_gate is None and self.spawn_pin and not self.over_spawn(raw):
                        self.replay_speed(raw,set(),0.,now)
                        if landing_since is None:
                            landing_since = now
                        if now-landing_since<.55:
                            raw = self.next(raw)
                            break
                        if getattr(path,"surveyed",False):
                            raise ReplanLanding(raw,"下方未确认净空，保持骑乘并换落点")
                        raise RetrySegment("下方通道被遮挡或落地层未确认，已保留骑乘状态")
                    if (window and not final and not tight and not path.edited
                            and not path.near_hover(b)):
                        # The follower can pass a straight splice without
                        # stopping to match its coordinates exactly.
                        after = points[index+1]
                        if path.column(index+1) and b.flat(f) <= radius:
                            inside |= abs(b.y-f.y) <= min(3.,path.strict_height)
                        elif (not path.column(index+1) and not path.column(index)
                              and b.flat(f) <= airpath.TRACK_XZ and abs(b.y-f.y) <= airpath.TRACK_Y):
                            inside = True
                        elif (not path.column(index+1) and airpath.within_track(b,after,f)
                              and (path.passing_turn(f,index) or path.beyond_vertex(f,index))):
                            # The feet already occupy the swept outgoing
                            # chord. A delayed intercept must not brake or
                            # steer back to this bend.
                            inside = True
                        elif path.passed_forward(motion.step_start, f, index):
                            inside = True
                            self.log(f"已顺向越过顶点 {index} · 继续沿下一段飞行")
                        elif bend(a,b,after) < math.radians(45):
                            inside |= b.flat(f) <= radius and abs(b.y-f.y) <= min(3., path.strict_height)
                    if final and inside and not partial and (self.mounted_route or walk_gate is not None):
                        # Entering the end cylinder at speed is not a stop.
                        inside = ((not braking or motion.step_start is not None)
                                  and motion.horizontal < 2 and abs(motion.vertical) < 1.5)
                        if walk_gate is not None:
                            # At a short turn the measured displacement can
                            # lag the mount's speed. Let go before handing
                            # off to the same speed check used by dismount.
                            inside = (inside and (f.mount_speed or 0) < WALK_DISMOUNT_SPEED
                                      and not self.held.intersection(MOVE_DIRECTIONS))
                    if not inside and (final or not motion.crossed_turn(f, b, height, radius)):
                        break
                    s = path.marks[index]
                    index += 1
                    # Crossing a crest does not cancel braking. Keep the
                    # outgoing view steady until we have checked for auto-
                    # flight against the same bearing as the released W.
                    if index < len(points):
                        after = points[index]
                        reverse = ((b.x-a.x)*(after.x-b.x) + (b.y-a.y)*(after.y-b.y)
                                   + (b.z-a.z)*(after.z-b.z)) < 0
                        braking = ((braking and (reverse or motion.run_on > 0))
                                   or (b.flat(after) < FOOT_RADIUS and motion.horizontal > 2))
                    best, progress = math.inf, now
                if landing_since is not None and inside and index < len(points):
                    continue
                landing_since = None
                if index == len(points):
                    if self.navigation is not None:
                        self.navigation.advance(path, path.marks[index-1])
                    if partial and self.held:
                        self.replay_speed(raw,set(),0.,now)
                    return raw
                if (window and not final and not tight and not path.edited
                        and not path.near_hover(b) and (path.beyond_vertex(f,index)
                            or (not path.column(index) and a.flat(b) >= FOOT_RADIUS
                                and (f.x-b.x)*(b.x-a.x)+(f.z-b.z)*(b.z-a.z) >= a.flat(b)))):
                    # Retire only the crossed vertex. Join the next edge
                    # from the live feet without skipping a later bend.
                    s = path.marks[index]
                    index += 1
                    best, progress, sector = math.inf, now, None
                    self.log(f"已越过顶点 {index-1} · 顺向跟随下一段")
                    continue
                t = project(a, b, f)
                s = max(s, min(math.nextafter(path.marks[index], 0),
                               path.marks[index-1] + t * a.distance(b)))
                if self.navigation is not None:
                    self.navigation.advance(path, s)
                distance = b.distance(f)
                # On a diagonal final descent the mount can cross the lid
                # before it enters the 3 m vertical band. Brake the horizontal
                # approach early enough for the remaining height correction.
                brake = (window and self.mounted_route and final and not partial and not walk_gate
                         and getattr(path,"surveyed",False) and motion.horizontal>6
                         and b.flat(f)<=4.8 and abs(b.y-f.y)<=6.5)
                docking = (window and not partial and (self.mounted_route or walk_gate is not None)
                           and (brake or b.flat(f) <= 3. and abs(b.y-f.y) <= 3.)
                           and (final or (path.near_hover(b) and not path.column(index))))
                if (docking and settled_at != (path,index) and motion.horizontal < 1.5
                        and abs(motion.vertical) < 1.5 and not self.held):
                    # A moving pass can briefly graze the exact point. Only
                    # judge final adjustments from the first slow sample.
                    settled_at = path,index
                    best, progress, reset_at = math.inf, now, None
                idle = (background.enabled or window is not None) and motion.lost_movement(f, self.held)
                unresponsive = background.enabled and reset_at is None and idle
                if index != still_index:
                    still, still_index = FlightStillness(), index
                immobile = still.observe(f,self.held,pulsed=getattr(path,"surveyed",False))
                if (window and self.mounted_route and walk_gate is None and not final and not getattr(path,'surveyed',False)
                        and (f.mount_floor or immobile >= 1.2)
                        and (ramp := self.resume_uphill(f,path,index,immobile)) is not None):
                    self.log(f"宝箱坡底 · 顶点 {index}/{len(points)-1} · 已到地面或持续无法下降"
                             f" · 脚底高于顶点 {f.y-b.y:.2f} m · 从当前位置沿坡继续")
                    window.path, window.end = ramp, ramp.length
                    if self.navigation is not None:
                        self.navigation.bind_chest_path(ramp)
                    switch_route(0.)
                    still, braking = FlightStillness(), False
                    continue
                # A supported mount cannot descend any farther. In that
                # case there may be no held key to start the stall timer.
                resting = (docking and f.mount_floor and motion.step_start is not None
                           and motion.horizontal < .5 and abs(motion.vertical) < .5
                           and now-progress >= .5)
                if (window and final and walk_gate is None and (resting or immobile >= 3.)
                        and self.stopped_at_pickup(f)):
                    self.keys()
                    self.log("已停在宝箱交互范围内，保持骑乘并复核提示")
                    return raw
                if window and immobile >= 3.:
                    held = sorted(self.held)
                    if (docking and final and self.mounted_route and self.pickup and not partial
                            and walk_gate is None and getattr(path,"surveyed",False)
                            and self.pickup.box.distance(f)<=3.
                            and abs(f.y-self.pickup.box.y)<terrain_routes.CHEST_KEY_HEIGHT):
                        self.replay_speed(raw,set(),0.,now)
                        self.log("末段微调连续 3 秒脚底位移不足 0.5 m · 已在宝箱附近，停止点按并复核交互提示")
                        return raw
                    if getattr(path,"surveyed",False) and walk_gate is None and not docking:
                        self.replay_speed(raw,set(),0.,now)
                        raise ReplanStall(raw,f"持续移动 {immobile:.1f} 秒位移不足 0.5 m",b)
                    self.keys()
                    raise ChestFlightStalled(
                        f"持续移动输入 {immobile:.1f} 秒，脚底位移不足 0.5 m · 顶点 {index}/{len(points)-1}"
                        f" · 水平 {b.flat(f):.2f} m · 高差 {b.y-f.y:+.2f} m · 贴地 {f.mount_floor}"
                        f" · 脚底 {terrain_routes.position(f)} · 按键 {held}",
                        edge=(a,b), departure=self.departure and index == 1)
                if distance < best - .08:
                    best, progress = distance, now
                    reset_at = None
                elif (window and idle and not docking and now-progress >= .65
                      and self.held in ({vk.VK_SPACE}, {vk.VK_CONTROL})
                      and b.flat(f) <= radius and abs(b.y-f.y) > height):
                    # Re-sending an already held Space/Ctrl has no down
                    # edge. Only a sustained, measured standstill qualifies.
                    if reset_at is None:
                        self.log("直升降持续无位移 · 松开升降键一帧后重新长按")
                        self.keys()
                        reset_at = now
                        motion.idle_hold = None
                        raw = self.next(raw)
                        continue
                elif now - progress >= 1.25 or (unresponsive and now - progress >= .55):
                    stalled = now - progress
                    descending = b.y < f.y-height and (
                        vk.VK_CONTROL in self.held or b.flat(f) <= radius or
                        (self.held & MOVE_DIRECTIONS and f.forward and f.forward[1] < -.5))
                    stopped = motion.horizontal < 1 and abs(motion.vertical) < 1
                    if (final and walk_gate is None and not tight and stopped and stalled >= 1.25
                            and not path.edited and b.flat(f) <= 2 and abs(b.y-f.y) <= 1.25
                            and self.at_pickup(f)):
                        # A ground marker can lie below the mount's feet. Hand
                        # the last metre to the live prompt loop, never to a
                        # second transfer or a blind press of the pickup key.
                        self.log("已停在宝箱附近，转入交互提示复核")
                        return raw
                    if window is None and reset_at is None and (descending or (stopped and self.held)):
                        self.log(f"跟线停滞 · 顶点 {index} · 松键后重新输入")
                        self.reset_chest_input(f, (a, b), departure=self.departure and index == 1)
                        # Recover a lost press earlier, without shortening
                        # the original collision or descent timeout.
                        reset_at, sector, braking = max(now, progress + 1.25), None, False
                        motion.idle_hold = None
                        raw = self.next(raw)
                        continue
                    if window is None and stopped and not walked and walk_gate is None and stalled >= 2.5:
                        exit_index = self.grounded_chest_exit(f, path, index)
                        if exit_index is not None:
                            self.log("坐骑贴地受阻，沿原路径步行通过窄段")
                            self.keys()
                            landed = self.land_for_walk(raw, XYZ(f.x, f.y, f.z), require_floor=True)
                            raw = self.walk_corridor(landed, path, index-1, exit_index, require_floor=True)
                            if exit_index == len(points)-1:
                                return raw
                            raw = self.restore_ride(raw, initial=True)
                            walked, s, index = True, path.marks[exit_index], exit_index + 1
                            interrupted = None
                            continue
                    retry_age = now-reset_at if reset_at is not None else 0.
                    if not window and ((descending and retry_age >= 1.25) or stalled >= 12 or (stopped and retry_age >= 2.5)):
                        reason = "下降受阻" if descending else f"持续 {stalled:.1f} 秒未接近下一顶点"
                        raise ChestFlightStalled(
                            f"沿线 {s:.1f} 米处{reason} · 顶点 {index}/{len(points)-1}"
                            f" · 水平 {b.flat(f):.1f} m · 高差 {b.y-f.y:+.2f} m · 贴地 {f.mount_floor}"
                            f" · 位置 {terrain_routes.position(f)} · 坐骑速度 {f.mount_speed}",
                            edge=(a, b), departure=self.departure and index == 1)
                if s >= report:
                    self.log(f"骑乘跟线 {s:.1f}/{path.length:.1f} m · 顶点 {index}/{len(points)-1}"
                             f" · 脚下高差 {b.y-f.y:+.2f} m")
                    report = s + 15

                flat, run = b.flat(f), a.flat(b)
                if window:
                    if (getattr(path,"surveyed",False) and not final and path.column(index+1)
                            and not path.column(index) and motion.horizontal>5.5
                            and flat<=3.6 and abs(b.y-f.y)<=3.):
                        # Release on entry to a vertical shaft. Waiting for
                        # the exact centre carries the mount past a narrow
                        # drop before the first Ctrl sample can take effect.
                        self.replay_speed(raw,set(),0.,now)
                        raw = self.next(raw)
                        continue
                    if (now<align_until and index==1 and not self.held and (f.mount_speed or 0.)<.7
                            and f.forward and not f.locked and run>=3. and flat>3.
                            and abs(yaw_delta(f,bearing(a,b)))>28.):
                        # A large pan after transfer may not apply on the
                        # first sample. Don't start W on the previous bearing.
                        self.view.tracking = self.view.chest_guide = True
                        self.pan_route(f,bearing(a,b),now,points=points,index=index,at_rest=True)
                        raw = self.next(raw)
                        continue
                    keys = self.steer_chest(f, path, points, index, t, now, radius, height, tight=tight)
                    # In the interaction area check the actual stop, including
                    # a walk gate. Intermediate points never use this mode.
                    if docking:
                        # The signed flight segment is complete. Meter the
                        # last metre from measured rest, including a chest
                        # directly under a vertical approach. Never apply
                        # the en-route climb controller to this manoeuvre.
                        if (motion.horizontal >= .7 or abs(motion.vertical) >= .7
                                or self.held and (keys != self.held or distance < 1.5)):
                            keys.clear()
                    else:
                        motion.trim_altitude(f,keys,a,b,now,column=path.column(index))
                    runway = self.flight_runway(f,window,path,s,index) if not tight and not docking else 0.
                    if (not docking and keys.intersection(MOVE_DIRECTIONS)
                            and background.enabled and background.channel.pid
                            and motion.resume_needed(f,self.held,keys,stalled=unresponsive)):
                        self.d.guard()
                        correction = math.remainder(heading(f,b),math.tau) if f.forward else 0.
                        if background.channel.resume_motion(keys,correction):
                            self.log(f"保持方向 · 刷新骑乘输入 · 当前速度 {f.mount_speed:.2f} m/s")
                    self.replay_speed(f, keys, runway, now)
                    raw = self.next(raw)
                    continue
                if final and walk_gate is not None and flat <= radius and abs(b.y-f.y) <= height:
                    self.keys()
                    raw = self.next(raw)
                    continue
                # A high-inertia mount can repeatedly coast through a close
                # vertex. After an observed overshoot, separate corrections
                # by neutral frames so delayed input cannot build up speed.
                if (trim_index != index and best <= 2.5 and best+.4 < distance <= 5
                        and now-progress >= (.45 if final or tight else 1.5)):
                    # A fast pass may have set a near-zero minimum. Measure
                    # the return from rest instead, once for this vertex.
                    trim_index, best, progress, reset_at = index, distance, now, None
                if trim_index == index and distance <= 5:
                    keys = set()
                    if now >= settle_until and motion.horizontal < 1 and abs(motion.vertical) < 1:
                        if flat > radius:
                            keys = toward(f, b)
                        if abs(b.y-f.y) > height:
                            motion.pitch(f, keys, b.y, height*.85, column=not keys)
                        if keys:
                            settle_until = now + .35
                    self.keys(keys)
                    raw = self.next_with_direction_limit(raw, .13)
                    continue
                shaft = run < FOOT_RADIUS and abs(b.y-a.y)>run
                if braking and motion.horizontal < .85 and abs(motion.vertical)<1.5:
                    braking = False
                sharp = final or shaft or bend(a, b, points[index+1]) > math.radians(56)
                lead = min(5., max(1.5, .35 * motion.horizontal))
                aim = mix(a, b, min(1., t + lead / max(.01, run)))
                keys = set()
                closing = ((b.x-f.x)*motion.vx + (b.z-f.z)*motion.vz) / max(flat, .01)
                speed = motion.horizontal
                # The mount turns gradually. Reversing input during run-out
                # can put it into a widening circle around a close target.
                # Include one input/sample delay and the measured deceleration.
                approach_speed = max(speed, min(speed + 2, f.mount_speed or 0))
                # After about three seconds of uninterrupted W, auto-flight
                # can persist through release. Reserve two samples to verify
                # it, without sending S unless the speed actually persists.
                auto = forward_since is not None and now-forward_since >= 3.05
                delay = .21 if auto else 0.
                stopping = (.105+delay)*approach_speed + approach_speed**2/38
                rise = b.y-a.y
                diagonal = not shaft and abs(rise) > .5*run and motion.vertical*rise > 0
                # Check the height we will actually cross at, not just yaw.
                # A crest before a short dive needs room to change pitch.
                eta = flat / max(.1, closing)
                miss = abs(b.y - (f.y + motion.vertical * min(.30, eta))) > height
                if not final:
                    after = points[index+1]
                    sharp |= (after.flat(b) < stopping + 1.5 or
                              (after.y-b.y)*(b.y-a.y)<0 and abs(after.y-b.y) > height)
                should_coast = flat <= stopping + radius*.60
                if diagonal and closing > .70*speed and (b.y-f.y)*motion.vertical > 0:
                    # Compare the full remaining slope with the observed
                    # run-out. Stop earlier if coasting would miss the gate
                    # in either dimension even after one more sample.
                    velocity = math.hypot(speed, motion.vertical)
                    horizon = .075 + delay + velocity/38
                    should_coast = (distance <= velocity*horizon
                                    or flat + radius*.6 <= closing*horizon
                                    or abs(b.y-f.y)+height <= abs(motion.vertical)*horizon)
                if speed > 1 and should_coast and (
                        sharp or miss or closing < .70*speed):
                    braking = True
                # A steep slope magnifies vertical error. Keep flying when
                # the mount is catching up, brake only for real lateral drift.
                track_y = a.y + t*rise
                behind = (track_y-f.y)*math.copysign(1.,rise)
                catching = diagonal and abs(motion.vertical)*run >= abs(rise)*max(0.,closing)
                steep_lag = (not shaft and abs(rise) > .42*run and behind > 1.25
                             and flat > radius and (not catching or behind > 2))
                if steep_lag and speed > 1.5:
                    braking = True
                pan = 0.
                if not braking and (shaft or flat > radius):
                    pan = self.pan_route(f, None, now, points=points, index=index,
                                         at_rest=not self.held and speed < 1 and abs(motion.vertical)<3)
                vertical = flat <= FOOT_RADIUS and abs(b.y-f.y) > height
                if flat > radius and not braking and not vertical and not steep_lag:
                    if speed > 1 and not shaft:
                        dx, dz = (b.x-f.x)/flat, (b.z-f.z)/flat
                        horizon = .5 if diagonal and closing < .7*speed else .27
                        aim = XYZ(aim.x-horizon*(motion.vx-closing*dx), aim.y,
                                  aim.z-horizon*(motion.vz-closing*dz))
                    # Do not let facing jitter toggle a diagonal each frame.
                    angle = (heading(f, b if shaft or aim.flat(f)<.25 else aim) - pan) / (math.pi/4)
                    if sector is None or abs(math.remainder(angle-sector, 8)) > .60:
                        sector = round(angle) % 8
                    keys.update(map(ord, DIRECTIONS[sector]))
                else:
                    sector = None
                target_y = track_y if steep_lag else b.y
                # Pitch input also sustains horizontal momentum. Coast with
                # all controls released, then finish any vertical correction.
                if keys and not shaft and t < .99:
                    motion.slope(f, keys, a, b, closing, height, now)
                elif not braking:
                    motion.pitch(f, keys, target_y, height*.85, column=not keys)
                runway = min(flat, path.straight(s, airborne=True)) if keys & MOVE_DIRECTIONS else 0
                self.replay_speed(f, keys, runway, now)
                if forward_since is None and ord("W") in self.held:
                    forward_since = now
                raw = self.next(raw)
            return raw
        finally:
            if vars(self.d).get("_crossing_flight") is not self:
                self.keys()

    def replay(self, route, f, *, direct=False):
        from boss_avoid import crosses

        joining = self.rejoin_route and self.transit and not self.departure and not direct
        from_here = (self.departure or self.live_start) and not direct and not joining
        saved_chest = self.mounted_route and self.auto_terrain
        checked = getattr(f, "foot_sweep", False)
        use_feet = checked or saved_chest and self.following_vertices
        if from_here and not (use_feet and terrain_routes.walk_out(f.world, route.points) is not None):
            import safe_route

            # Resolve contact on the original geometry before inserting a
            # connector. The connector always contains our current position
            # and would otherwise send us backwards to the first old bend.
            start = flight_feet(f) if use_feet else f
            targets = safe_route.departure_targets(route, start)
            if (checked and self.auto_terrain and ground_route.lift_column(route.points)
                    and targets and targets[0] == route.points[1]):
                targets = ground_route.departure(route.points, XYZ(start.x, start.y, start.z))[1:]
            if len(route.points) > 2:
                original = Path(route.points, preserve=True, strict_height=self.strict_height)
                stop = terrain_routes.walk_in(f.world, original.points) if use_feet else None
                contact = original.forward_contact(start, 0., stop_at=stop)
                if contact is not None:
                    targets = original.points[original.segment(contact)+1:]
            samples = [XYZ(start.x, start.y, start.z), *targets]
            if self.zones and not saved_chest:
                samples = safe_route.guide(samples, f.world, zones=self.zones)
            self.log("从当前位置前往" + ("下一顶点" if len(targets) > 1 else "目标点"))
        else:
            samples = route.points
            if joining and self.zones and not saved_chest:
                import safe_route

                samples = safe_route.guide(samples, f.world, zones=self.zones)
        if checked and len(samples) > 1:
            samples = ground_route.flight_grades(samples)
        system = hasattr(route, "knots") and not getattr(route, "recorded", False)
        diversion = bool(getattr(route, "preserve", False))
        edited = system and bool(getattr(route, "edited", False) or getattr(route, "knots", ()))
        cruise = self.transit and not self.strict and not checked
        vertices = getattr(route, "knots", ())[1:-1]
        if self.following_vertices:
            vertices = samples[1:-1]
        elif self.strict and not vertices and not direct:
            vertices = getattr(self.navigation, "vertices", ())
        path = Path(
            samples, preserve=diversion or self.strict or from_here or joining, edited=edited, strict=self.strict,
            strict_height=self.strict_height,
            vertices=vertices,
        )
        if self.following_vertices:
            # A generated vertical edge is a flight target. Do not turn
            # it into a dismount or a plunge through a cave entrance.
            path.drops.clear()
            path.climbs.clear()
            if saved_chest:
                # Only this leg's stop requires precision. Valley #32 passes
                # within 12 m of #30, which must never trigger docking here.
                path.hover_stops = tuple(p for p in terrain_routes.hover_stops(f.world).values()
                                         if p.distance(path.end) < .05)
        allow_walk = self.following_vertices and (not self.mounted_route or saved_chest)
        walk_gate = terrain_routes.walk_in(f.world, path.points) if allow_walk else None
        walking_in = False
        generate = (not getattr(route,"edited",False) and not self.drawing and not self.surface_route
                    and (self.auto_terrain or diversion or self.sweep_leg)
                    and walk_gate is None and terrain_routes.walk_out(f.world,path.points) is None
                    and terrain_routes.catalog(f.world).get("direct_baselines")
                    and bool((f.foot_sweep and f.airpath) or f.airpath=="UNAVAILABLE"
                             or getattr(route,"pending_terrain",False)))
        # Baselines are only headings. The planner and returned chords
        # enforce the zones even when a straight heading crosses one.
        if not generate and saved_chest and self.zones and any(
            crosses(a, b, zone) for a, b in zip(samples, samples[1:]) for zone in self.zones
        ):
            self.keys()
            raise RetrySegment("已保存的宝箱路线进入避让区域，请重新生成路径")
        kind = "待检查路径" if generate else "已生成路径" if self.following_vertices else "默认曲线" if system else "录制坐标"
        self.log(
            f"沿{kind}跟随 · {len(samples)} 个采样 → {len(path.points)} 个路点 · {path.length:.1f} m"
        )
        s = 0.0
        if self.mounted_route and self.navigation is not None and not generate:
            self.navigation.bind_chest_path(path)
        walk_exit = (terrain_routes.walk_out(f.world, path.points)
                     if allow_walk and self.auto_terrain and (not f.mounted or saved_chest) else None)
        if walk_exit is not None:
            if f.mounted:
                start = path.points[0]
                at = flight_feet(f)
                if start.flat(at) > 3 or abs(at.y - start.y) > 3:
                    raise RetrySegment("当前位置偏离已测步行出口，取消下骑")
                f = self.land_for_walk(f, start)
            self.rejoin_route = False
            f = self.walk_to_launch(f, path, walk_exit)
            s = path.marks[walk_exit]
            joining = False
        elif (generate and joining and not f.mounted and not self.mounted_route
              and checked and self.spawn_pin and self.spawn_pin.confirmed and self.ground_destination
              and abs(f.y-self.ground_destination.y)>2.8 and self.travel_clear(f)):
            # A generated baseline through a steep bank isn't a walkable
            # corridor. The measured surface alternative already ran first.
            self.log("刷新点跨层且未选中地面通道 · 从当前脚底规划飞行")
            f = self.restore_ride(f,initial=True)
            if not f.mounted:
                raise SectionBlocked("未能确认跨层起飞，取消步行接回空中路线")
            joining = False
        elif generate and f.mounted:
            # The only valid departure is the measured sole, including after combat.
            joining = False
        elif joining and len(path.points) > 1:
            if checked and f.mounted and f.mount_feet:
                # Join from the actual feet without steering back to a passed vertex.
                at = flight_feet(f)
                s = path.forward_contact(at,0.,stop_at=walk_gate,include_current=True)
                if s is None:
                    s = path.nearest_flat(at)
                    if walk_gate is not None:
                        s = min(path.marks[walk_gate],s)
            else:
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
        # Resolve a real contact before the legacy "go back to the start"
        # check, and before cruise can flatten a recorded downhill section.
        position = flight_feet(f) if use_feet else f
        if not joining and len(path.points)>1 and path.at(s).distance(position)>18:
            contact = path.forward_contact(position, s, stop_at=walk_gate, include_current=True)
            if contact is not None:
                s = contact
                self.log(f"当前位置已在路径线上 · 从沿线 {s:.1f} m 继续")
        if cruise and f.mounted:
            path, s = cruise_path(path, f.y, s), 0.0
        first = path.at(s)
        if not generate and not from_here and not joining and walk_exit is None and first.distance(position) > 18 and not direct:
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
        motion = FlightMotion() if self.following_vertices and f.mounted else None
        departure_gate = None
        first_mounted = f
        short_lift = False
        if (motion and not (use_feet and f.mount_feet) and s == 0 and len(path.points) > 2 and path.points[1].flat(f) <= 0.65
                and path.points[0].flat(path.points[1]) <= 0.35
                and path.points[1].y > path.points[0].y + 0.25):
            departure_gate = path.points[1]
            short_lift = (self.auto_terrain and departure_gate.y - path.points[0].y <= 6.6
                          and departure_gate.flat(path.points[2]) >= 4)
            departure_timeout = time.monotonic() + 5
        best = math.inf
        progress = time.monotonic()
        next_report = 0
        summoned = False
        turns = 0
        corrections = 0
        recovery_mark, repeated = -math.inf, 0
        correction_edge = probed_edge = None
        last_sector = None
        last_position = None
        interruption = getattr(self.d, "interrupted", 0)
        while True:
            # Older readers may supply only a rider centre. Switch as soon
            # as the feet are available and never switch back mid-flight.
            if generate and f.mounted and (not f.foot_sweep or not f.mount_feet or not f.airpath
                                          or f.airpath=="UNAVAILABLE"):
                self.keys()
                raise RetrySegment("缺少脚底坐标或地形检测服务，取消未验证的飞行")
            if use_feet and f.mounted and (f.mount_feet or checked):
                # Boarding can relocate the player after the ground path was
                # prepared. A saved vertical gate must never become a U-turn.
                if (not generate and checked and self.auto_terrain and f.mount_feet and s < .01
                        and walk_gate is None and ground_route.lift_column(path.points)):
                    sole = XYZ(*f.mount_feet)
                    if path.points[0].flat(sole) > .25 or (self.spawn_pin and path.points[0].distance(sole) > .25):
                        line = ground_route.departure(path.points, sole)
                        pin = self.ground_destination
                        if self.spawn_pin and line[1].y <= sole.y+1.5 and len(line)>2:
                            # The boarding jump already reached this short
                            # gate. Sweep the outgoing edge from the sole
                            # before using it, without a second Space input.
                            line.pop(1)
                        steep = any(abs(b.y-a.y) > .45*a.flat(b) and a.flat(b)>1.
                                    for a,b in zip(line,line[1:]))
                        if (not self.mounted_route and pin and self.spawn_pin and self.spawn_pin.confirmed
                                and (path.points[0].flat(sole) > 1.25 or steep) and 3. < pin.flat(sole) <= 92.
                                and (f.mount_speed or 0) < 1. and not self.held.intersection(MOVE_DIRECTIONS)):
                            # A changed launch can turn a previously straight
                            # climb into a right angle under a ledge. Compare
                            # the whole remaining approach from the new sole.
                            try:
                                f, fresh = self.passage_query(f,(sole,pin),"LAND")
                                old = sum(a.distance(b) for a,b in zip(line,line[1:]))
                                if fresh.length+.12*fresh.flight[-1].distance(pin) <= old+.05:
                                    line = [*fresh.flight,pin]
                                    self.log("起飞点改变 · 已按新起点选择更短的无碰撞进场路线")
                            except airpath.QueryError as exc:
                                if exc.code not in ("blocked","floor","no_exit","goal","changed"):
                                    raise
                        revised = Path(line, preserve=True, strict=True, strict_height=path.strict_height,
                                       vertices=line[1:-1])
                        revised.hover_stops = path.hover_stops
                        revised.drops.clear()
                        revised.climbs.clear()
                        path = revised
                        self.log("起飞位置已改变 · 从当前脚底复查直升和出弯路线")
                follow = self.follow_chest_path if self.mounted_route else self.follow_flight_path
                if walk_gate is None:
                    result = self.generated_flight(f,route) if generate else follow(path, f, s)
                    if (not self.transit and not direct and result.mounted
                            and not self.keep_for_capture and getattr(self.d, "capture_only", False) is not True):
                        if self.spot.dist(result) < 12:
                            result = self.descend(result,self.spot)
                        if result.mounted:
                            result = self.dismount()
                    return result
                if s > path.marks[walk_gate]:
                    raise RetrySegment("接回位置已越过下骑点，取消进入地面通道")
                f = follow(path, f, s, walk_gate=walk_gate)
                at, top = flight_feet(f), path.points[walk_gate]
                if top.flat(at) > FOOT_RADIUS or abs(at.y - top.y) > FOOT_HEIGHT:
                    raise RetrySegment("未停稳在已测地面入口上方，取消下骑")
                foot = walk_gate + 1
                f = self.land_for_walk(f, path.points[foot])
                return self.walk_corridor(f, path, foot, len(path.points)-1)
            if self.following_vertices and bool(motion) != f.mounted:
                motion = FlightMotion() if f.mounted else None
                departure_gate = None
            if interruption != getattr(self.d, "interrupted", 0):
                interruption = self.d.interrupted
                best, progress, turns = math.inf, time.monotonic(), 0
                last_position = None
                last_sector = None
                watch = MotionWatch()
            if self.capture_check and (resume := self.capture_check(self, f)) is not None:
                f = resume
                motion = FlightMotion() if self.following_vertices and f.mounted else None
                departure_gate = None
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
            # Use the same world-space point for projection, gate checks,
            # velocity and pitch. Pickup/combat still receive the raw sample.
            raw = f
            on_feet = use_feet and getattr(f, "tracking_feet", False)
            tolerance = min(FOOT_HEIGHT, self.strict_height) if on_feet else self.strict_height
            previous = s
            if motion is not None:
                motion.observe(f, time.monotonic(), released=(
                    self.used_forward and not (self.held & MOVE_DIRECTIONS) and not f.in_battle
                ))
                if motion.auto_flying:
                    self.cancel_auto_flight(motion)
                    f = self.next(f)
                    watch = MotionWatch()
                    continue
                # Follow a vertical first edge before turning. If we drift
                # away during boarding, resume steering to the same gate.
                if departure_gate is not None and (
                        departure_gate.flat(f) > 0.85 or time.monotonic() > departure_timeout
                        or f.in_battle):
                    departure_gate = None
                if departure_gate is not None:
                    # Hold lift continuously. Hand over to horizontal steering
                    # as soon as the rising rider will coast through the gate.
                    rise = max(0, motion.vertical + motion.launch)
                    if self.ride_seq is not None and not self.held and rise == 0 and f is first_mounted:
                        # Observe the game's automatic boarding lift before
                        # requesting another Space press on the same tick.
                        f = self.next(f)
                        continue
                    if not motion.clears_launch(f, departure_gate, short=short_lift):
                        self.keys({vk.VK_SPACE})
                        f = self.next(f)
                        continue
                    s = path.marks[1]
                    departure_gate = None
            s = path.locate(f, s, stop_at=None if walking_in else walk_gate, previous=last_position)
            last_position = f
            lifting = False
            if motion is not None:
                edge = path.segment(s)
                a, b = path.points[edge:edge + 2]
                # A descending turn can fall between two samples. Consume
                # only the current bend, never a second bend, shaft or landing.
                tight = path.near_hover(b)
                turn_radius = .30 if tight else FOOT_RADIUS if on_feet else 1.5
                if (self.auto_terrain and (on_feet or not tight) and edge < len(path.points)-2
                        and edge == path.segment(previous) and edge+1 != walk_gate
                        and (on_feet or (not edited and edge > 0 and a.flat(b) > 2 and b.flat(path.points[edge+2]) > 2))
                        and path.marks[edge+1]-s <= 4
                        and motion.crossed_turn(f, b, .20 if tight else tolerance, turn_radius)):
                    s = path.marks[edge+1]
                    edge += 1
                    a, b = path.points[edge:edge+2]
                # A chest pickup can leave the rider beside the first
                # column. Once inside the steering allowance and above
                # that gate, advance onto the next climb. Reacquiring the
                # old height here can make the mount circle and dive.
                passed_lift = (not on_feet and self.auto_terrain and edge == 0
                               and (a.flat(b) <= 0.35 or terrain_routes.air_gate(a,b)) and a.y < b.y
                               and b.flat(f) <= 2.35 and b.y <= f.y
                               and edge + 2 < len(path.points)
                               and path.points[edge + 2].y >= b.y
                               and b.flat(path.points[edge + 2]) >= 4)
                if self.auto_terrain and not on_feet and not passed_lift:
                    lifting = motion.takeoff(f, a, b)
                if passed_lift or (lifting and edge + 2 < len(path.points)
                                   and b.flat(f) <= 1.5 and b.y < f.y <= b.y + 3.5):
                    # Already above the launch gate. Its horizontal turn is
                    # reached, so track the outgoing edge, not the old pin.
                    s = path.marks[edge + 1]
                    edge += 1
                    a, b = path.points[edge:edge + 2]
                    lifting = motion.takeoff(f, a, b)
            if walk_gate is not None and not walking_in:
                top = path.points[walk_gate]
                approach = path.points[max(0, walk_gate-1)]
                shaft = approach.flat(top) < .1 and approach.y - top.y > 3
                entry = approach if shaft else top
                if (f.mounted and path.segment(s) >= walk_gate - (2 if shaft else 1)
                        and top.flat(f) <= max(2.4, min(4.6, .44 * motion.horizontal))
                        and (abs(entry.y - f.y) <= 3.5 or (shaft and top.y <= f.y <= entry.y))):
                    f = self.settle_drop(f, top, motion, shaft=shaft)
                    foot = walk_gate + 1
                    f = self.land_for_walk(f, path.points[foot])
                    if foot+2 < len(path.points) and terrain_routes.ground_jump(*path.points[foot:foot+3]):
                        f = self.cross_step(f, path.points[foot], path.points[foot+2])
                        foot += 2
                    s = path.marks[foot]
                    watch, best, progress = MotionWatch(), math.inf, time.monotonic()
                    walking_in = True
                    continue
                if not f.mounted and s >= path.marks[walk_gate + 1] - 0.1:
                    walking_in = True
            if self.pass_station(f, path, s):
                return raw
            if self.at_combat_station(f, path.end, path, s):
                self.keys()
                return raw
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
            if not on_feet:
                # A legacy plunge can yield a new frame within this tick.
                raw = f
            foot = path.at(s)
            remaining = path.length - s
            air = f.mounted
            if walking_in and not air:
                altitude_ok = abs(f.y - path.end.y) <= 2.8
            elif floor_limited(f, path.end.y):
                altitude_ok = True
            elif self.strict:
                altitude_ok = abs(path.end.y - f.y) <= tolerance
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
            if on_feet:
                arrival = FOOT_RADIUS
            if air and path.near_hover(path.end):
                arrival = 0.35
                altitude_ok = abs(f.y-path.end.y) <= .25 or floor_limited(f, path.end.y)
            final_walk = (walking_join or walking_in) and not air and path.segment(s) == len(path.points) - 2
            over_end = (remaining <= max(2, arrival) or last_edge or final_walk) and path.end.flat(f) <= arrival
            if on_feet:
                over_end = last_edge and path.end.flat(f) <= arrival
            if over_end and altitude_ok:
                self.keys()
                if self.transit:
                    return raw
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
                            and abs(path.points[edge].y - f.y) > tolerance):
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
                motion = None
                departure_gate = None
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
                self.sprint(f, self.direction(f, ahead) if ahead.flat(f) > 0.85 else (), path.straight(s), now)
                f = self.next(f)
                continue
            if not air and not walking_in and (climb or long_run):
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
            chest_flight = self.mounted_route and air and motion is not None
            if (motion is not None or self.following_vertices) and correction_edge != path.segment(s):
                correction_edge, probed_edge = path.segment(s), None
                # The old edge's stall samples and retry budget cannot
                # describe progress after intercepting another line.
                recovery_mark, repeated = s, 0
                best = math.inf
                watch = MotionWatch()
                last_sector = None
            if error < best - 0.45:
                best, progress, turns = error, now, 0
            # Lead a system climb a little farther. Keep the short lookahead
            # for descents and recorded heights so we do not cut over a ledge.
            target_y = path.at(s + 1.6).y if foot.flat(f) <= 4 else foot.y
            if motion is not None:
                # Look ahead by the coasting time, never beyond the next
                # checked turn. A vertical column has no horizontal speed.
                corner = path.segment(s) + 1
                vertex = path.points[corner]
                lead = max(1.2, min(4.0, 0.32 * motion.horizontal))
                # A remount during rejoin already raises the rider. Correct
                # towards the first air gate, never back down to the old
                # interaction pin behind us on the same takeoff slope.
                joining_gate = (lifting and f.y > foot.y and height_gate is None
                                and terrain_routes.air_gate(a, vertex))
                if joining_gate:
                    lead = path.marks[corner] - s
                elif vertex.flat(foot) < 0.25:
                    lead = 4.0
                elif motion.steep(a, b):
                    lead = max(3.5, lead)
                target_y = path.at(min(s + lead, path.marks[corner])).y
            elif system and target_y > foot.y:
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
            if lifting and not over_end and f.y >= target_y and vertex.flat(f) > 0.85:
                target_y = f.y
                height_gate = None
            dy = target_y - f.y
            narrow = bool(motion and path.near_hover(f))
            steer = goal.flat(f) > (1.2 if air else 0.85)
            if air:
                # Keep one movement state through a horizontal leg. A change
                # of direction is sent as a single WASD + lift/dive state.
                column = motion and vertex.flat(f) <= 1.5 and (
                    height_gate is not None or a.flat(b) < 0.25 or abs(b.y-a.y) > a.flat(b) * 1.6
                )
                at_height = abs(dy) <= tolerance
                steer = not ((column or over_end) and not at_height)
                if not motion:
                    # At the end of a recorded drop, finish descending before
                    # closing the last metres horizontally. Otherwise the mount
                    # passes through the endpoint while still far above it.
                    drop = (path.end.flat(f) < 4 and f.y - path.end.y > 6
                            and path.segment(s) >= len(path.points) - 2)
                    steer = steer and not drop and goal.flat(f) > 0.8
                elif narrow:
                    # No lookahead through a wall. Slow down to each stored
                    # bend and correct height before advancing to the next.
                    goal = vertex
                    steer = not over_end and goal.flat(f) > .25
                elif steer and not over_end:
                    distance = vertex.flat(f)
                    if distance < 4.5 and corner < len(path.points) - 1:
                        out = path.points[corner + 1]
                        if (not on_feet and out.flat(vertex) > 0.3 and abs(vertex.y - f.y) <= self.strict_height
                                and distance <= 2.4):
                            goal = path.at(path.marks[corner] + min(3.0, vertex.flat(out)))
                        else:
                            goal = XYZ(vertex.x - 0.26 * motion.vx, vertex.y,
                                       vertex.z - 0.26 * motion.vz)
                    elif goal.flat(f) < 1:
                        goal = vertex
            vertical_only = (air and motion is not None and path.points[corner-1].flat(vertex) < .25
                             and abs(vertex.y - path.points[corner-1].y) > .25
                             and vertex.flat(f) <= (.30 if narrow else .85))
            direction_time = None
            if chest_flight and not vertical_only and not over_end and vertex.flat(f) <= 8:
                goal, direction_time = motion.approach_turn(f, vertex, .25 if narrow else .85)
                steer = direction_time > 0
            if vertical_only:
                steer = False
                goal = vertex
                last_sector = None
            pan = 0.
            if steer and (air or self.held & MOVE_DIRECTIONS):
                pan = self.pan_route(f, yaw, now, points=path.points, index=path.segment(s)+1)
            elif steer:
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
                if motion is not None:
                    # A deliberate pause for a climb / brake starts a new
                    # acceleration phase, not a stall at the old cruise speed.
                    watch.cruise.clear()
            vertical_limit = min(0.8, tolerance) if self.strict else 0.8
            pinned = (height_gate is not None and height_gate.flat(f) < 1.2
                      and abs(dy) > 2.8 and (vk.VK_CONTROL if dy < 0 else vk.VK_SPACE) in self.held)
            vertical_stall = watch.stalled_vertical(
                f, now, (not steer or pinned) and abs(dy) > vertical_limit, -1 if dy < 0 else 1,
            )
            if (not chest_flight and self.auto_terrain and self.transit and air and over_end and vertical_stall
                    and 0 <= f.y - path.end.y <= 3.5):
                # The mount may bottom out above a ground marker. Let the
                # owner handle interaction, landing or confirmation here.
                self.keys()
                self.log("已抵达终点上方，结束下降并复核目标")
                return f
            if chest_flight:
                # A bend, braking pulse or pitch change can halve XZ speed
                # while making good progress. Keep steering on the saved
                # edge without entering the obstacle climb / teleport loop.
                stalled = now - progress
                if stalled >= 12:
                    self.keys()
                    raise ChestFlightStalled(f"沿线 {s:.1f} 米处持续 12 秒未接近下一顶点")
                if (background.enabled and steer and stalled >= 1.5 and probed_edge != correction_edge
                        and watch.slow(f, now, advancing=bool(self.held & MOVE_DIRECTIONS),
                                       ride_seq=self.ride_seq) and watch.slow_start):
                    probed_edge = correction_edge
                    f, _ = self.check_flight_input(raw, watch, path=path, station=s)
                    continue
            elif (
                vertical_stall
                or now - progress > 3.5
                or (
                    steer
                    and not narrow and (air or not self.transit)
                    and watch.slow(
                        f,
                        now,
                        advancing=bool(self.held & MOVE_DIRECTIONS),
                        ride_seq=self.ride_seq,
                        boosting=False,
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
                    # Count a device retry against the same limit as a
                    # physical recovery, even if the probe moved sideways.
                    if self.following_vertices:
                        if s > recovery_mark + 2:
                            recovery_mark, repeated = s, 0
                        if repeated >= 2:
                            self.keys()
                            raise RetrySegment(f"连续调整未能接回路径 · 沿线 {s:.1f} m")
                        repeated += 1
                    if steer and not vertical_stall and height_gate is None:
                        raw, resumed = self.check_flight_input(raw, watch, path=path, station=s)
                        f = raw
                        if resumed:
                            progress = time.monotonic()
                            continue
                        if on_feet:
                            f = flight_feet(raw)
                    if pinned:
                        vertical_stall = True
                    before_y = f.y
                    if vertical_stall:
                        goal = XYZ(goal.x, target_y, goal.z)
                    elif path.cruise and len(path.references) > 1:
                        vertex = path.references[path.segment(s) + 1]
                        goal = XYZ(goal.x, vertex.y, goal.z)
                    if on_feet:
                        goal = XYZ(goal.x+raw.x-f.x, goal.y+raw.y-f.y, goal.z+raw.z-f.z)
                    f = self.recover_slow(raw, goal, watch, vertical=vertical_stall)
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
                angle = (heading(f, goal) - pan) / (math.pi / 4)
                signed = (angle + 4) % 8 - 4
                sector = round(angle) % 8
                if abs(signed) < 1 and foot.flat(f) > 0.85:
                    # Use a diagonal for lateral recovery before the error grows into a wide turn.
                    if abs(signed) > 0.32:
                        sector = 1 if signed > 0 else 7
                elif motion is None and last_sector is not None and abs((angle - last_sector + 4) % 8 - 4) < 0.56:
                    sector = last_sector
                last_sector = sector
                keys = {ord(k) for k in DIRECTIONS[sector]}
                if not air:
                    runway = path.straight(s)
                elif (foot.flat(f) < 1.8 and abs(dy) < 2.2
                      and not height_gate and not watch.clearance):
                    runway = path.straight(s, airborne=True)
            if air:
                # Don't pulse Ctrl/Space inside the accepted height band.
                # Keep vertical-only paths moving even with a short lookahead.
                level_cruise = (motion is not None and abs(target_y - foot.y) <= 0.02
                                and abs(dy) <= min(0.93, tolerance))
                if motion is not None:
                    if (short_lift and lifting and corner == 2
                            and motion.brake_rise(f, a, vertex)):
                        # Keep horizontal input held while arresting only
                        # the excess upward speed on a short transfer lift.
                        keys.add(vk.VK_CONTROL)
                    elif narrow:
                        motion.pitch(f, keys, target_y, .14, column=True)
                    elif not level_cruise:
                        ramp = vertex.y - a.y
                        horizontal = a.flat(vertex)
                        if (horizontal >= 3 and abs(ramp) >= 0.45 * horizontal
                                and (vertex.y-f.y)*ramp > 0 and (f.y-foot.y)*math.copysign(1,ramp) < 1.1):
                            # The short pitch lookahead is inside the braking
                            # distance on a sustained climb. Lead up the ramp
                            # without pulsing both axes at the same time.
                            target_y = vertex.y
                        if (keys & MOVE_DIRECTIONS and horizontal >= 4 and vertex.flat(f)>1
                                and ramp*view_grade(f, keys)>0 and not height_gate
                                and (vertex.x-f.x)*(vertex.x-a.x)+(vertex.z-f.z)*(vertex.z-a.z)>0
                                and not (short_lift and lifting)):
                            closing = (motion.vx*(vertex.x-f.x)+motion.vz*(vertex.z-f.z))/vertex.flat(f)
                            motion.slope(f, keys, a, vertex, closing, min(.5,tolerance), now)
                        elif not (short_lift and lifting and corner == 2 and motion.vertical > 2
                                  and target_y <= a.y + 1.0 and f.y < a.y):
                            motion.pitch(f, keys, target_y, tolerance, column=horizontal < 2)
                elif self.strict and abs(dy) > self.strict_height:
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
            if vertical_only:
                keys.difference_update(MOVE_DIRECTIONS)
            if air and not keys and not over_end and not narrow and not vertical_only and direction_time is None:
                if not steer and abs(dy) > 0.8 and not (dy < 0 and f.mount_floor):
                    keys.add(vk.VK_SPACE if dy > 0 else vk.VK_CONTROL)
                else:
                    keys = toward(f, goal, pan) or (self.held & MOVE_DIRECTIONS)
            # A first sample of real forward/sideways speed is enough.
            # Waiting for a cruise average loses the launch on shorter legs.
            if air and len(watch.cruise) < 2 and max(
                    f.mount_speed or 0, motion.horizontal if motion else 0) < 2.5:
                runway = 0
            if path.hover_stops and any(stop.distance(f) < 14 for stop in path.hover_stops):
                runway = 0
                if motion and motion.horizontal > (1.2 if narrow else 3.5):
                    keys.difference_update(MOVE_DIRECTIONS)
            if chest_flight:
                # A long straight can contain several mandatory short legs.
                # Reserve room to coast before the *next* vertex, even if
                # the following segment has exactly the same bearing.
                runway = min(runway, vertex.flat(f), path.marks[corner]-s)
                if (runway < max(24., max(10., motion.horizontal)*f.sprint_duration + 8.)
                        or now-progress > .8 or foot.flat(f) > 1.0):
                    runway = 0.
            self.replay_speed(f, keys, runway, now)
            f = self.next_with_direction_limit(raw, direction_time)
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
        if self.strict or self.auto_terrain or self.drawing or f.foot_sweep:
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

    def follow_leg(self, f, goal, route):
        """Choose a route only for this leg. Never persist a moving target."""
        if getattr(f, "surface_nav", False) is not True or not f.foot_sweep or self.spawn_pin:
            return self.follow_geometry(f, goal, route)
        import safe_route
        from region_bosses import boss_site

        self.ground_destination = self.surface_route = None
        at = flight_feet(f)
        here = XYZ(at.x,at.y,at.z)
        points = list(route.points) if route else [here, goal]
        if len(points) < 2:
            points = [here, goal]
        self.launch_target = ground_route.launch_target(points) or goal
        walking = (terrain_routes.walk_in(f.world, points) is not None
                   or terrain_routes.walk_out(f.world, points) is not None)
        automatic = (self.auto_terrain or not route) and not self.drawing
        try:
            if (not self.mounted_route and isinstance(goal, Spot) and goal.pet and goal.object_id
                    and not boss_site(goal)):
                self.spawn_pin = ground_route.SpawnPin(goal)
                if isinstance(self.navigation, route_preview.Navigation):
                    self.navigation.pin = self.spawn_pin
                self.spawn_pin.update(f)
                if here.flat(goal) < 96:
                    # Only the spawn snapshot selects the pin. A roaming
                    # actor cannot pull the follower off the chosen route.
                    for _ in range(5):
                        if self.spawn_pin.confirmed:
                            break
                        f = self.next(f)
                if self.apply_ground_destination():
                    # A recorded ground exit describes the old departure,
                    # never the newly selected member or its bank.
                    points = ground_route.destination(points,self.ground_destination)
                    route = safe_route.Flight(points,self.departure)
                    if (landing := self.reach_spawn(f)) is not None:
                        return landing
                    if (not f.mounted and f.grounded and ground_route.eligible(here, points[-1],False)):
                        # Compare a complete local walk before committing to
                        # the old walk-to-launch, flight and landing sequence.
                        walking = False
                    if (automatic and f.mounted and f.mount_feet and not self.departure and not self.held
                            and (walking or here.flat(points[0]) > 6) and here.flat(points[-1]) <= 92
                            and (f.mount_speed or 0) < 1.):
                        # A resumed station can be far beyond the first
                        # launch. Never pull it back to the old transfer gate.
                        here = XYZ(*f.mount_feet)
                        remaining = ground_route.remaining(points,here) if not walking else None
                        if remaining:
                            points = remaining
                        else:
                            try:
                                f, approach = self.passage_query(f,(here,points[-1]),"LAND")
                                points = [*approach.flight,points[-1]]
                            except airpath.QueryError as exc:
                                if exc.code not in ("blocked","no_exit","floor","goal","changed"):
                                    raise
                                pin = points[-1]
                                points = [here, XYZ(pin.x,pin.y+f.mount_below+3.,pin.z),pin]
                        route = safe_route.Flight(points,False)
                        walking = False
                        self.live_start = self.rejoin_route = False
                        self.log("从当前脚底重新规划剩余进场路线")
            if automatic and not walking and f.in_battle is False and not f.swimming:
                if not route:
                    route = safe_route.Flight(points,self.departure)
                if (not f.mounted and f.grounded is True and not ground_route.eligible(here,points[-1],False)
                        and ground_route.eligible(here,points[-1],True)
                        and (not self.spawn_pin or self.spawn_pin.confirmed)):
                    # The leg needs a mount but can still use Unity's
                    # low corridor. Measure the actual pair before scoring it.
                    f = self.restore_ride(f, initial=True)
                f, choice = self.choose_surface(f,points)
                if choice:
                    if not f.mounted:
                        try:
                            return self.walk_surface(f,choice)
                        except SurfaceBlocked as blocked:
                            self.surface_route = None
                            self.log("步行未能持续前进 · 从当前位置重新规划飞行")
                            f = self.next(blocked.frame)
                            if not f.mounted:
                                f = self.restore_ride(f, initial=True)
                            at = flight_feet(f)
                            choice = (XYZ(at.x, at.y, at.z), points[-1])
                    route = safe_route.Flight(list(choice), self.departure)
                    self.live_start, self.rejoin_route = True, False
            result = self.follow_geometry(f, goal, route)
            if self.spawn_pin and not self.spawn_pin.confirmed and not self.flown_past:
                for _ in range(5):
                    result = self.next(result)
                    if self.spawn_pin.confirmed:
                        self.apply_ground_destination()
                        break
                if not self.spawn_pin.confirmed:
                    raise SectionBlocked("奇波脚下地面尚未确认，暂停到站判定")
            return result
        except MountUnavailable as blocked:
            if not (self.spawn_pin and self.spawn_pin.confirmed and self.ground_destination
                    and not self.mounted_route):
                raise
            fresh = self.next(f)
            dest = self.ground_destination
            if (fresh.mount!=0 or fresh.swimming or not fresh.grounded or not fresh.surface_nav
                    or fresh.in_battle is not False or fresh.walk_enabled is False
                    or dest.flat(fresh)>MOUNT_DISTANCE):
                raise
            # The normal ground-vs-flight estimate can reject a steep
            # walk. At a blocked takeoff allow any fully verified walk
            # within the pedestrian planner's distance limit.
            here = XYZ(fresh.x,fresh.y,fresh.z)
            try:
                fresh,(_,mesh) = self.passage_query(fresh,(here,dest),"WALKTO")
                if fresh.mounted or fresh.swimming or not fresh.grounded:
                    raise blocked
                self.log("上骑受限 · 改沿已验证的地面路径前往刷新点")
                return self.walk_surface(fresh,mesh)
            except (airpath.QueryError,SurfaceBlocked) as failure:
                raise blocked from failure
        finally:
            if self.spawn_pin:
                self.spawn_pin.close()
                self.spawn_pin = None

    def apply_ground_destination(self):
        pin = self.spawn_pin
        if not pin or not pin.confirmed or pin.point == self.ground_destination:
            return False
        point = self.ground_destination = pin.point
        self.spot = replace(self.spot,x=point.x,y=point.y,z=point.z)
        if pin.water:
            self.log(f"刷新点超过当前角色可涉水深度（{pin.water[2]:.3f} m）"
                     f" · 改至附近可站立地面，水平偏移 {pin.reference.flat(point):.2f} m")
        self.log(f"奇波地面定位 · 刷新位置 #{pin.key[0]} 成员 {pin.key[2]+1} · {terrain_routes.position(point)}")
        return True

    def choose_surface(self, f, points, *, blocked=False, refreshed=False):
        at = flight_feet(f)
        here = XYZ(at.x,at.y,at.z)
        b = points[-1]
        end = XYZ(b.x,b.y,b.z)
        if ((not blocked and not ground_route.eligible(here,end,f.mounted))
                or here.flat(end) > 100 or f.in_battle is not False
                or f.mounted and not f.mount_feet or not f.mounted and f.grounded is not True
                or self.spawn_pin and not self.spawn_pin.confirmed):
            return f, None
        if (not f.mounted and not self.mounted_route and here.flat(end) <= 3
                and abs(here.y-end.y) <= min(3.,self.strict_height)):
            self.log("已在地面点位范围内 · 无需起飞")
            return f,(here,end)
        try:
            try:
                f, (source, mesh) = self.passage_query(f, (here,end), "GLIDE")
            except airpath.QueryError as exc:
                if (exc.code not in ("blocked","floor") or not self.spawn_pin or f.mounted
                        or not self.spawn_pin.confirmed or here.flat(end)>MOUNT_DISTANCE):
                    raise
                f, (source, mesh) = self.passage_query(f,(here,end),"WALKTO")
                self.log(f"刷新中心步行受限 · 改从同层可达一侧接近，距点位 {mesh[-1].flat(end):.2f} m")
            raw_mesh = mesh
            if f.mounted:
                if self.spawn_pin:
                    # The NavMesh ends on the ground. Keep the mounted
                    # soles above it even when the rider sits high up.
                    contact = XYZ(end.x,end.y+f.mount_below+1.05,end.z)
                    mesh = (*ground_route.compact((*mesh[:-1],contact)),end)
                else:
                    mesh = ground_route.compact(mesh)
            direct = (here, *(XYZ(p.x,p.y,p.z) for p in points[1:]))
            # A two-point local preview has already omitted the redundant
            # vertical pair. Compare against the original airborne alternative.
            if len(direct) == 2 and terrain_routes.level_link(direct):
                direct = (here, XYZ(here.x,here.y+terrain_routes.ALTITUDE,here.z),
                          XYZ(end.x,end.y+terrain_routes.ALTITUDE,end.z), end)
            air = ground_route.seconds(direct, board=not f.mounted)
            ground = ground_route.seconds(mesh[:-1] if f.mounted and self.spawn_pin else mesh,
                                          walk=not f.mounted)
            label = {"UNITY":"Unity 导航网格", "WORLD":"世界地面导航网格", "DIRECT":"直连地面"}[source]
            if not blocked and ground > air + .01:
                self.log(f"{label}预计 {ground:.2f} 秒 · 飞行 {air:.2f} 秒 · 选用飞行")
                return f,None
            if f.mounted:
                # NavMesh is for pedestrians. Recheck the actual rider and
                # mount all the way to the arrival boundary before changing legs.
                path = Path(mesh,preserve=True,strict=True,strict_height=self.strict_height)
                if self.mounted_route:
                    path.hover_stops = tuple(p for p in terrain_routes.hover_stops(f.world).values()
                                             if p.distance(path.end) < .05)
                check = airpath.FlightWindow(path,path.length,self.zones,arrival=self.flight_arrival(path))
                last = check.approach(mesh[-2],mesh[-1],path.length)
                cast = mesh[:-1] if len(mesh)>2 and last.distance(mesh[-2]) < .001 else (*mesh[:-1],last)
                f, clear = self.passage_query(f,cast,"SWEEP")
                if clear.status == "HIT" and self.spawn_pin:
                    # Near the foot of a slope a straight line to the
                    # ground crosses the slope before the arrival circle.
                    # Search through the mesh corners with room for the rig.
                    here = XYZ(*f.mount_feet)
                    contact = XYZ(end.x,end.y+f.mount_below+1.05,end.z)
                    samples = [p for p in raw_mesh[1:-1] if p.flat(end)>.5 and p.flat(here)>.5]
                    f, repaired = self.passage_query(f,(here,*samples,contact),"MEND")
                    mesh = (*repaired.flight,end)
                    ground = ground_route.seconds(repaired.flight)
                    self.log(f"{label}局部绕障 · 正反向复查角色和坐骑后保留 {len(repaired.flight)} 点")
                    if not blocked and ground > air+.01 and len(points)>2:
                        self.log(f"地面绕行预计 {ground:.2f} 秒 · 飞行 {air:.2f} 秒 · 选用飞行")
                        return f,None
                elif clear.status != "CLEAR":
                    self.log(f"{label}坐骑净空不足 · 继续规划空中绕行")
                    return f,None
            elif f.grounded is not True or f.swimming or f.mount != 0:
                return f,None
            self.surface_route = source
            kind = "骑乘低飞" if f.mounted else "步行"
            self.log(f"{label}预计 {ground:.2f} 秒 · 飞行 {air:.2f} 秒 · 选用{kind}")
            return f, mesh
        except airpath.QueryError as exc:
            if exc.code=="moved":
                latest = getattr(exc,"frame",f)
                if (latest.world!=f.world or latest.mode!="play" or latest.swimming
                        or not self.travel_clear(latest)):
                    raise RetrySegment(f"地面路线复查时状态变化 · {exc}") from exc
                if refreshed:
                    return latest,None
                self.log("地面规划期间位置变化 · 从实际脚底复核")
                return self.choose_surface(self.next(latest),points,blocked=blocked,refreshed=True)
            if exc.code not in ("floor","blocked","unloaded","changed"):
                raise RetrySegment(f"地面路线复查失败 · {exc}") from exc
            self.log(f"未获得可通行地面路线 · {exc}")
            f = self.next(f)
            if f.mount == 0 and f.in_battle is False and not f.swimming:
                f = self.restore_ride(f,initial=True)
                if f.mounted:
                    return self.choose_surface(f,points,blocked=blocked)
            return f,None

    def follow_geometry(self, f, goal, route):
        """Follow the selected geometry without querying flight collisions."""
        if not route:
            return self.approach(f, goal, keep_mount=self.transit)
        points = route.points
        if (self.auto_terrain or self.drawing or f.foot_sweep) and len(points) >= 2:
            if self.auto_terrain and terrain_routes.high_exit(points):
                # The generator deliberately omits these incomplete cave
                # edges from the map. Do not execute an unbuilt connection.
                self.keys()
                raise RetrySegment("洞内连线尚未生成，暂不进入高空候选线")
            # On a through station the interaction pin is not a landing.
            # Keep both air gates and all lateral bends on a cave approach.
            if self.auto_terrain and len(points) > 2:
                import safe_route
                adjusted = points
                # A real stop keeps its original XYZ even when the next
                # task follows immediately. Only bypass a landing for a
                # skipped station or a legacy, centre-based recording.
                if self.pass_through and self.next_station is not None and not f.foot_sweep:
                    adjusted = terrain_routes.pass_over(points)
                if (f.mounted and not (self.mounted_route and f.mount_feet)
                        and not self.departure and (self.rejoin_route or self.live_start)
                        and terrain_routes.air_gate(points[0], points[1])
                        and f.y > points[0].y + 1.5):
                    # We stayed mounted over the previous station. Do not
                    # seek the ground pin again on the first outgoing slope.
                    start = XYZ(points[0].x, min(f.y, points[1].y), points[0].z)
                    adjusted = [start, *adjusted[1:]]
                    if self.joining_air and len(adjusted) > 2:
                        p = adjusted[1]
                        gate = XYZ(p.x, p.y, p.z)
                        # The previous stop was bypassed while already
                        # airborne. Remove a redundant overhead point on a
                        # straight line, but preserve any actual lateral turn.
                        if (gate.flat(start) < 0.02 and gate.y <= f.y + 1.1
                                and (gate.flat(f) < 1.5 or
                                     bend(XYZ(f.x, f.y, f.z), gate, adjusted[2]) < math.radians(20))):
                            adjusted.pop(1)
                        elif gate.y < f.y and gate.flat(f) <= 9:
                            adjusted[1] = XYZ(gate.x, f.y, gate.z)
                if adjusted is not points:
                    route = safe_route.Flight(adjusted, self.departure)
            # Ordinary cruise would flatten descents into cave mouths. Follow
            # saved heights, including on links for which flight is optional.
            saved = self.strict, self.strict_height, self.following_vertices
            self.strict, self.following_vertices = True, True
            if not self.mounted_route and not f.foot_sweep:
                self.strict_height = min(1.1, self.strict_height)
            try:
                return self.replay(route, f)
            finally:
                self.strict, self.strict_height, self.following_vertices = saved
        return self.replay(route, f)

    def navigate(self, route=None):
        f = self.d.wait(
            lambda a: a.mode == "play" and a.forward and a.mount >= 0,
            timeout=7,
            msg="未收到方向数据，请重连新版 Lua 模块",
        )
        require_flight(f)
        self.inherit_flight(f, route)
        if self.departing and f.in_battle and f.mount == 0:
            f = self.restore_ride(f, initial=True)
            if self.needs_battle(f):
                f = self.finish_battle(f)
        if (self.departure and transfer_needs_lift(f, self.spot, route)):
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
        arrived = self.follow_leg(f, self.spot, route)
        self.drawing = None
        if self.flown_past:
            return
        self.report(arrived, recorded=bool(route and not hasattr(route, "knots")))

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
        if long_leg and f.mount == 0 and not self.combat_blocks_mount(f):
            f = self.restore_ride(f, goal, initial=True)
        if f.mounted and f.foot_sweep:
            from safe_route import Flight, guide
            sole = flight_feet(f)
            line[0] = XYZ(sole.x,sole.y,sole.z)
            if self.zones:
                line = guide(line, f.world, zones=self.zones)
            f = self.replay(Flight(line,False),f,direct=True)
            if keep_mount or self.transit or not f.mounted:
                return f
            f = self.dismount()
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
                self.sprint(f, self.direction(f, goal) if dist > 1 else (), dist, now)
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
                    raise SectionBlocked(f"水平位置已接近，但高差 {dy:+.1f} m，停止移动")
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
                        boosting=False,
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
            pan = self.point_pan(f, goal, now)
            angle = (heading(f, goal)-pan) / (math.pi / 4)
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
                        keys.update(toward(f, goal, pan))
                self.keys(watch.steer(f, keys))
            else:
                self.sprint(f, keys, dist, now)
