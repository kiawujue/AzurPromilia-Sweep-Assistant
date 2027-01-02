"""Fixed World/Air routes for sweep stops. No recorded route replay."""
import math
from recovery import clock as time
import uuid
from contextlib import contextmanager, suppress

import win32con as vk

import airpath
import path_cache
import route_preview
from boss_avoid import Blocked, detour
from following import XYZ
from mixed_sweep import WALK_LIMIT, mixed_leg
from model import transfer_nodes
from travel import (Travel, REJOIN_RADIUS, FlightStalled, MountUnavailable, RetrySegment, SectionBlocked,
                    flight_feet, recovery_node, require_flight)


ENGAGE_RADIUS = 7.0
LAUNCH_RETURN_RADIUS = 6.0
KIBO_LAND_HEIGHT = 10.0
KIBO_LAND_BOTTOM = -2.0
LAND_RADIUS = 2.0
MIMIC_INNER_RADIUS = .8
EGG_LAND_RADIUS = 1.8
LAND_HEIGHT = 5.0
KEYS = {"W": ord("W"), "A": ord("A"), "D": ord("D"), "S": ord("S"),
        "Space": vk.VK_SPACE, "LeftCtrl": vk.VK_CONTROL, "LeftShift": vk.VK_SHIFT}


def distance(frame, goal):
    p = flight_feet(frame)
    return math.hypot(p.x-goal.x, p.y-goal.y, p.z-goal.z)


def codes(names):
    return set() if names == "-" else {KEYS[name] for name in names.split(",")}


def landing_radius(goal):
    return EGG_LAND_RADIUS if goal.kind.startswith("Egg") else LAND_RADIUS


def inside_kibo(frame, goal):
    foot = flight_feet(frame)
    return (goal.y is not None and KIBO_LAND_BOTTOM <= foot.y - goal.y <= KIBO_LAND_HEIGHT
            and math.hypot(foot.x - goal.x, foot.z - goal.z) <= ENGAGE_RADIUS)


def landing_row(goal, *, engage=False):
    if engage:
        return f"Z C {route_preview.xyz(goal)} {ENGAGE_RADIUS:g} {KIBO_LAND_HEIGHT:g}"
    if route_preview.is_chest(goal) and goal.kind != "ChestSilver":
        inner = f" {MIMIC_INNER_RADIUS:g}" if goal.kind == "ChestEnemies" else ""
        return f"Z C {route_preview.xyz(goal)} {landing_radius(goal):g} {LAND_HEIGHT:g}{inner}"
    return ""


@contextmanager
def landing_preview(box, number):
    """Keep the landing outline after the flight request closes, through pickup."""
    row = landing_row(box) if box.kind != "ChestSilver" else ""
    if not row:
        yield
        return
    text = (f"{box.world}\nG fixed\n{row}\n"
            f"M fixed:end H {route_preview.xyz(box)} {route_preview.point_label(box.point, number)}")
    previous = ""
    with suppress(OSError):
        previous = route_preview.LIVE.read_text("utf8")
    with suppress(OSError):
        route_preview.write(route_preview.LIVE, text)
    try:
        yield
    finally:
        with suppress(OSError):
            if route_preview.LIVE.read_text("utf8") == text:
                if previous:
                    route_preview.write(route_preview.LIVE, previous)
                else:
                    route_preview.LIVE.unlink(missing_ok=True)


class Request:
    """A token owns a frozen polyline, including the measured initial pose."""
    def __init__(self, f, goal, radius, zones, *, mounted_walk=False, chest_number=None, mixed=False,
                 overview=False, cache=False, refresh=False, anchor=None):
        self.token = uuid.uuid4().hex
        self.world = f.world
        self.mounted_walk = mounted_walk
        self.join_logged = False
        self.walk = mounted_walk or not f.mounted
        self.deadline = time.monotonic() + 5
        kind = "FIXEDT" if mounted_walk else "FIXEDW" if self.walk else "FIXEDA"
        if kind == "FIXEDA" and chest_number is not None and route_preview.is_chest(goal):
            kind = "FIXEDC"
        self.leg = None
        if cache and path_cache.fixed(goal):
            with suppress(*path_cache.ERRORS):
                self.leg = path_cache.Leg(f.world, flight_feet(f), goal, self.walk, radius, zones,
                                          mounted_walk, anchor)
                if refresh:
                    self.leg.hit = ""
                    self.leg.join = self.leg.preview = False
        via = []
        if zones and not self.walk and not (self.leg and self.leg.hit):
            top = XYZ(goal.x, goal.y+min(3.2, radius*.8), goal.z)
            try:
                via = detour([flight_feet(f), top], zones)[1:-1]
            except Blocked as exc:
                raise SectionBlocked("无法避开其他 BOSS") from exc
        text = f"{self.token} {f.world} {kind} {goal.x:.5f} {goal.y:.5f} {goal.z:.5f} {radius:g} {len(via)}"
        text += "".join(f" {p.x:.5f} {p.y:.5f} {p.z:.5f}" for p in via)
        text += "".join(f" {z.x:.3f} {z.z:.3f} {z.top:.3f} {z.radius:.3f}" for z in zones)
        if not self.walk and radius == ENGAGE_RADIUS:
            # Avoidance zones are quadruples. One extra value is the landing height.
            text += f" {KIBO_LAND_HEIGHT:g}"
        if len(text) > 32768 or len(via) > 64:
            raise SectionBlocked("绕行范围超出单段限制")
        if self.leg:
            extra = " | " + ("J " if self.leg.join else "") + (self.leg.hit or "-")
            if len(text) + len(extra) > 32768:
                raise SectionBlocked("缓存路径超过单段限制")
            text += extra
        # Keep the overlay heartbeat alive only when the user enabled it.
        # Lua supplies the actual frozen points, never a straight placeholder.
        self.overlay = f"{f.world}\nG fixed\n"
        if mixed:
            self.overlay += "Q mixed\n"
        elif overview:
            self.overlay += "Q normal\n"
        if not self.walk:
            zone = landing_row(goal, engage=radius == ENGAGE_RADIUS)
            if zone:
                self.overlay += zone + "\n"
        kibo = bool(getattr(goal, "pet", 0))
        if kibo:
            label = " ".join(goal.title.split())
            self.overlay += f"M fixed:end K {route_preview.xyz(goal)} {label}"
        elif chest_number is not None and route_preview.is_chest(goal):
            label = route_preview.point_label(goal, chest_number)
            self.overlay += f"M fixed:end H {route_preview.xyz(goal)} {label}"
        with suppress(OSError):
            route_preview.write(route_preview.LIVE, self.overlay)
            route_preview.write(route_preview.TARGET, "fixed:end" if kibo else "-")
        route_preview.write(airpath.SWEEP, text)

    def read(self, f):
        if self.world != f.world:
            raise RetrySegment("固定路线已跨图失效")
        prefix = self.token + " "
        if f.airpath.startswith(prefix):
            command, _, sample = f.airpath[len(prefix):].partition(" | ")
            if self.leg and sample:
                self.leg.sample = sample
            data = command.split()
            if data and data[0] != "WAIT":
                self.deadline = time.monotonic() + 2
                return data
        if time.monotonic() >= self.deadline:
            raise SectionBlocked("固定路线响应超时，请检查游戏连接")
        return ["WAIT"]

    def close(self):
        with suppress(OSError):
            if airpath.SWEEP.read_text("utf8").startswith(self.token + " "):
                airpath.SWEEP.unlink(missing_ok=True)
                if route_preview.LIVE.read_text("utf8") == self.overlay:
                    route_preview.LIVE.unlink(missing_ok=True)
                    if route_preview.TARGET.read_text("utf8") == "fixed:end":
                        route_preview.TARGET.unlink(missing_ok=True)


def remember_station(driver, point):
    # A prompt can be in reach before a navigation request is needed.
    driver.cleared_launch = None
    schedule = getattr(driver, "mixed", None)
    if getattr(schedule, "enabled", False) is True:
        schedule.previous_point = point
        schedule.previous_dynamic = not path_cache.fixed(point)


class TakeoffFailed(MountUnavailable):
    """The departure from a cleared station needs one local recovery."""


class FixedController:
    """Use the same steering as the in-game test, with the task's input channel."""
    station_state = None  # True = live, False = cleared, None = not confirmed
    walk_state = None     # Capture travel owns its own final approach and dismount.
    cache_route = False
    cache_origin = None

    def fixed_interaction(self, frame):
        return False

    def intent(self, data):
        try:
            _, x, y, names, ms, tail, brake = data
            dx, dy = round(float(x)), -round(float(y))
            duration = int(ms) / 1000
            keys, after = codes(names), codes(tail)
            if max(abs(dx), abs(dy)) > 2000 or not 0 <= duration <= .15 or brake not in ("0", "1"):
                raise ValueError
        except (ValueError, KeyError, OverflowError) as exc:
            raise RetrySegment("无效的跟线指令") from exc
        if brake == "1" and self.used_forward:
            self.cancel_auto_flight()
        if dx or dy:
            self.d.turn(dx, dy)
        # Shift must follow the initial W-down in both input modes.
        if vk.VK_SHIFT in keys and ord("W") not in self.held:
            self.keys(keys - {vk.VK_SHIFT})
        self.keys(keys)
        if duration:
            try:
                self.d.pause(duration)
            finally:
                self.keys(after)

    def stop_motion(self, f):
        if f.mounted and self.used_forward:
            self.cancel_auto_flight()
        else:
            self.keys()
            self.used_forward = False

    def go(self, f, goal, *, air_only=False):
        schedule = getattr(self.d, "mixed", None)
        if getattr(schedule, "enabled", False) is not True:
            schedule = None
        try:
            result = self._follow_leg(f, goal, air_only, schedule)
        except TakeoffFailed as exc:
            # Close the outgoing route before opening a World path back to the last clear.
            origin = self.d.cleared_launch
            self.log(f"清站后原地上骑失败 · {exc}")
            try:
                f = self.recover_takeoff(origin, goal, schedule)
            finally:
                self.d.cleared_launch = None
            result = self._follow_leg(f, goal, air_only, schedule)
        if not self.flown_past and getattr(goal, "world", None) == result.world:
            remember_station(self.d, goal)
        return result

    def walk_clear_of_mount_obstacle(self, f, failed):
        if vars(self.d).get("cleared_launch") is not None:
            raise MountUnavailable("上骑位置受阻")
        return super().walk_clear_of_mount_obstacle(f, failed)

    def walk_back_to_launch(self, f, origin, schedule):
        """World path only. Never summon at a blocked bend or circle back by air."""
        goal = XYZ(origin.x, origin.y, origin.z)
        self.clear()
        request = Request(f, origin, 1.25, self.zones, overview=schedule is not None)
        deadline = time.monotonic() + 30
        try:
            while True:
                self.d.guard()
                require_flight(f)
                if f.world != origin.world or f.mode != "play" or f.mount < 0:
                    raise RetrySegment("回靠时地图或角色状态已变化")
                if f.mounted or self.needs_battle(f) or distance(f, goal) <= 1.25:
                    return f
                if f.swimming or time.monotonic() >= deadline:
                    raise SectionBlocked("未能步行回到起飞点")
                data = request.read(f)
                if data[0] == "DONE":
                    if goal.flat(f) <= LAUNCH_RETURN_RADIUS:
                        return f
                    raise SectionBlocked("回靠结束时已离开点位范围")
                if data[0] == "MOVE":
                    self.intent(data)
                    resumed = self.check_walk(f, time.monotonic(), return_goal=goal)
                    if resumed is not None:
                        f = resumed
                        if goal.flat(f) <= REJOIN_RADIUS:
                            return f
                        # A two-stage jump can take longer than the response timeout.
                        request.deadline = time.monotonic() + 2
                        continue
                elif data[0] == "WAIT":
                    self.keys()
                else:
                    raise SectionBlocked("回靠步行路线不完整或受阻")
                f = self.next(f)
        finally:
            request.close()
            self.clear()
            self.used_forward = False

    def recover_takeoff(self, origin, goal, schedule):
        def pose():
            return require_flight(self.d.wait(
                lambda v: v.mode == "play" and v.mount >= 0 and v.forward,
                timeout=7, msg="无法复核上骑后的角色状态"))

        f = pose()
        if f.world != origin.world:
            raise RetrySegment("已离开清扫点所在地图")
        if f.mounted or self.needs_battle(f):
            return f
        gap = origin.dist(f)
        if gap > LAUNCH_RETURN_RADIUS and origin.y is not None:
            self.log(f"距刚清空的奇波点位 {gap:.1f} m，步行回靠后重试上骑")
            try:
                f = self.walk_back_to_launch(f, origin, schedule)
                if not f.mounted and not self.needs_battle(f):
                    self.log("已回到奇波点位，再次尝试上骑")
                    f = self.mount(f)
                if f.mounted or self.needs_battle(f):
                    return f
            except (RetrySegment, MountUnavailable) as exc:
                self.log(f"回靠或再次上骑失败 · {exc}")
            f = pose()
            if f.world != origin.world:
                raise RetrySegment("回靠后地图已变化")
            if f.mounted or self.needs_battle(f):
                return f
        else:
            self.log(f"距刚清空的奇波点位 {gap:.1f} m，跳过回靠")
        self.stop_motion(f)
        if self.station_state and self.station_state(f) is False:
            return f
        nodes = {k: n for k, n in transfer_nodes(f.world, f.nodes).items() if n.unlocked is not False}
        node = recovery_node(nodes, f, goal, self.zones)
        # The previous leg may have only seconds left after the walk back.
        self.d.deadline = time.monotonic() + 180
        self.log(f"上骑受阻，从传送点 #{node} 接入下一站")
        self.d.transfer(goal, f, node)
        self.departure = True
        return pose()

    def _follow_leg(self, f, goal, air_only, schedule):
        if goal.y is None:
            raise SectionBlocked("点位高度未确认")
        kibo = bool(self.station_state or (self.walk_state and self.keep_for_capture))
        radius = ENGAGE_RADIUS if kibo else 4.0
        previous = getattr(schedule, "previous_point", None)
        anchor = previous or self.cache_origin
        landing = getattr(schedule, "landing", None)
        if previous is None and isinstance(landing, tuple) and landing[0] == f.world:
            anchor = transfer_nodes(f.world).get(landing[1]) or anchor
        cache_route = (self.cache_route and not getattr(schedule, "previous_dynamic", False)
                       and (previous is None or path_cache.fixed(previous)))
        cache_failed = False
        self.flown_past = False
        request = None
        near = distance(f, goal) <= WALK_LIMIT
        if self.route_test and (a := getattr(self, "test_origin", None)) and a.y is not None:
            near = near or math.hypot(a.x-goal.x, a.y-goal.y, a.z-goal.z) <= WALK_LIMIT
        test_walk = self.route_test and near and not air_only
        # Decide once per departure, never halfway through a long flight.
        state_reader = self.station_state or self.walk_state
        walk_check = getattr(state_reader, "for_walk", state_reader)
        # A capture stop must reach the live task check before either the
        # short walking shortcut or the arrival radius can spend T.
        defer_landing = bool(state_reader) and self.keep_for_capture and not self.route_test
        choose_station = (bool(walk_check) and not self.route_test and near and not air_only
                          and not (f.mounted and defer_landing))
        scan_pending = choose_station
        try_walk = test_walk
        fly = not test_walk and (air_only or f.mounted or not near)
        landed = False
        graph_retries = launch_retries = mount_retries = 0
        try:
            while True:
                self.d.guard()
                require_flight(f)
                if f.mode != "play" or f.world != getattr(goal, "world", f.world) or f.mount < 0:
                    raise RetrySegment("固定路线所在地图或角色状态已变化")
                if not self.route_test and not self.station_state and self.fixed_interaction(f):
                    return f
                reach = 1.25 if test_walk else radius
                airborne_kibo = kibo and f.mounted and not test_walk
                inside = (inside_kibo(f, goal) if airborne_kibo else
                          distance(f, goal) <= reach and not (test_walk and f.mounted))
                # Resolve the live group before combat, capture, mount or any
                # subsequent steering input. An unloaded group is not empty.
                status = self.station_state(f) if self.station_state else None
                data = ["WAIT"] if inside or status is False or not request else request.read(f)
                walk_live = status
                if not inside and (choose_station or data[0] == "DISMOUNT"):
                    if walk_live is None and walk_check:
                        walk_live = walk_check(f)
                    if walk_live is None and scan_pending and not f.scanned:
                        # Pose-only frames can omit actors. Allow one fresh scan per decision.
                        scan_pending = False
                        try:
                            f = self.d.wait(lambda v: v.mode == "play" and v.mount >= 0 and v.forward and v.scanned,
                                            after=f.seq, timeout=.45, timeout_error=TimeoutError)
                            continue
                        except TimeoutError:
                            pass
                    if choose_station:
                        choose_station = False
                        try_walk = walk_live is True and distance(f, goal) <= WALK_LIMIT
                        scan_pending = try_walk
                        fly = not try_walk
                        if fly and status is not False:
                            self.log("近站未确认剩余目标，飞行接近并继续复核")
                if airborne_kibo and not inside and data[0] == "DONE":
                    # Drift between the Lua arrival sample and this fresh pose.
                    data = ["ERR", "接入时已离开下坐骑范围"]
                if request and request.leg and request.leg.join and data[0] in ("NO_WALK", "ERR"):
                    self.stop_motion(f)
                    if request.walk and not test_walk:
                        self.log("步行线无法安全接入，保留原路线，尝试飞行")
                        request.close()
                        request = None
                        try_walk, fly = False, True
                        continue
                    raise SectionBlocked("未能安全接入已有路线 · " + " ".join(data[1:]))
                if (request and request.leg and request.leg.hit and data[0] in ("NO_WALK", "ERR")
                        and not cache_failed):
                    self.stop_motion(f)
                    with suppress(*path_cache.ERRORS):
                        request.leg.discard()
                    request.close()
                    request = None
                    cache_failed = True
                    self.log("缓存路径已失效，按当前位置重新规划")
                    continue
                if status is False or inside or data[0] == "DONE":
                    self.stop_motion(f)
                    if status is not False and request and request.leg and request.leg.sample:
                        try:
                            request.leg.save()
                        except path_cache.ERRORS:
                            self.log("路径缓存写入失败，本次扫荡继续")
                    if status is False:
                        self.flown_past = True
                        self.log("确认点位已清空，跳过本站")
                    elif f.mounted and status is True and defer_landing:
                        self.log("已到达奇波点位 · 保持骑乘，核对本站扫荡目标")
                    elif f.mounted and status is True:
                        f = self.dismount(arrival=f, only_if=lambda frame: (
                            self.station_state(frame) is True and (not airborne_kibo or inside_kibo(frame, goal))))
                        if airborne_kibo and f.mounted and not inside_kibo(f, goal):
                            if request:
                                request.close()
                                request = None
                            continue
                    return f
                if self.needs_battle(f):
                    self.stop_motion(f)
                    f = self.finish_battle(f)
                elif self.capture_check and (resume := self.capture_check(self, f)) is not None:
                    f = resume
                    self.used_forward = False
                elif fly and not f.mounted:
                    self.stop_motion(f)
                    origin = vars(self.d).get("cleared_launch")
                    after_clear = not self.route_test and origin is not None and origin.world == f.world
                    try:
                        f = self.mount(f)
                        if not f.mounted and not self.needs_battle(f):
                            raise MountUnavailable("未能确认飞行坐骑")
                    except MountUnavailable as exc:
                        if after_clear:
                            raise TakeoffFailed(str(exc)) from exc
                        if "游戏暂不允许上骑" not in str(exc) and "未收到本次上骑许可" not in str(exc):
                            raise
                        if mount_retries >= 3:
                            raise FlightStalled("原地等待后仍未恢复上骑许可", departure=True) from exc
                        mount_retries += 1
                        self.log(f"等待上骑许可恢复 · 原地重试 {mount_retries}/3")
                        self.d.pause(.6 * mount_retries)
                        f = self.next(f)
                        continue
                    if f.mounted:
                        self.d.cleared_launch = None
                    if f.mounted and f.foot_sweep and f.motion_ms is not None:
                        self.d.pause(.4)
                        f = self.next(f)
                elif try_walk and request and request.mounted_walk and data[0] == "DISMOUNT":
                    self.stop_motion(f)
                    if f.mounted:
                        if landed and test_walk:
                            raise SectionBlocked("步行段重新骑乘，停止本段测试")
                        if test_walk or (walk_live is True and not defer_landing):
                            self.log("已确认系统步行路径，先下坐骑再步行")
                            check = None if test_walk else lambda frame: walk_check(frame) is True
                            f = self.dismount(arrival=f, walk_in=True, only_if=check)
                            if f.mounted and test_walk:
                                raise SectionBlocked("无法确认下坐骑，停止本段测试")
                        if f.mounted:
                            self.log("未确认本站存活或未能落地，保留骑乘并改用飞行")
                            request.close()
                            request = None
                            try_walk, fly = False, True
                            continue
                        landed = True
                        request.deadline = time.monotonic() + 6
                    f = self.next(f)
                    continue
                elif request and request.walk == f.mounted and not request.mounted_walk:
                    self.stop_motion(f)
                elif data[0] == "NO_WALK" or (data[0] == "ERR" and request.walk):
                    if test_walk and (landed or data[0] == "ERR"):
                        self.stop_motion(f)
                        raise SectionBlocked("步行测试路径失效，停止本段测试")
                    self.log("系统步行路线不完整或无法通过，改用固定飞行路线")
                    self.stop_motion(f)
                    test_walk = try_walk = False
                    fly = True
                elif (data[0] == "ERR" and not request.walk
                      and any(word in " ".join(data[1:]) for word in ("接入", "未能继续前进", "等待角色可移动", "长时间未接近终点"))):
                    self.stop_motion(f)
                    if launch_retries >= 2:
                        raise FlightStalled("原地重算两次仍无法接线")
                    launch_retries += 1
                    request.close()
                    request = None
                    self.log(f"飞行未接线 · 从当前脚底重新生成飞行路线 {launch_retries}/2")
                    self.d.pause(.45)
                    f = self.next(f)
                    continue
                elif data == ["ERR", "graph"] and not request.walk and graph_retries < 2:
                    # The landing can be readable before the local Air tiles.
                    # Retry this node with the new feet and streamed colliders.
                    self.stop_motion(f)
                    graph_retries += 1
                    request.close()
                    request = None
                    self.log(f"等待本地飞行路线加载，原地重试 {graph_retries}/2")
                    self.d.pause(.55 * graph_retries)
                    f = self.next(f)
                    continue
                elif data[0] in ("WAIT", "MOVE"):
                    if not request:
                        number = getattr(self, "chest_number", None) or getattr(getattr(self, "pickup", None), "number", None)
                        request = Request(f, goal, reach, self.zones, mounted_walk=try_walk and f.mounted,
                                          chest_number=number,
                                          cache=cache_route, refresh=cache_failed, anchor=anchor,
                                          mixed=schedule is not None and mixed_leg(
                                              getattr(schedule, "previous_point", None), goal),
                                          overview=schedule is not None)
                        mode = "验证步行" if request.mounted_walk else "固定步行" if request.walk else "固定飞行"
                        source = "复用缓存 · " if request.leg and request.leg.hit else ""
                        if request.leg and request.leg.join:
                            source = "接入预览路径 · " if request.leg.preview else "接入实跑路径 · "
                        self.log(f"{source}{mode}路线 · 直线 {distance(f, goal):.1f} m")
                    elif data[0] == "MOVE":
                        if len(data) == 8 and data[-1] == "JOIN":
                            data = data[:-1]
                            if not request.join_logged:
                                self.log("主动接线 · 调整高度，向已有飞行路线靠拢")
                                request.join_logged = True
                        if request.walk and f.mounted:
                            self.stop_motion(f)
                            raise SectionBlocked("步行前未确认下坐骑")
                        self.intent(data)
                        if request.walk:
                            resumed = self.check_walk(f, time.monotonic())
                            if resumed is not None:
                                f = resumed
                                continue
                    else:
                        self.keys()
                    f = self.next(f)
                    continue
                else:
                    self.stop_motion(f)
                    raise SectionBlocked("系统飞行路线未完成 · " + " ".join(data[1:]))
                # A new origin is allowed only after an interruption or mode switch.
                if request:
                    request.close()
                    request = None
                if distance(f, goal) > WALK_LIMIT and not test_walk:
                    try_walk = False
                    fly = True
                fly = not try_walk and (fly or f.mounted)
        finally:
            if request:
                request.close()
            self.keys()


class FixedTravel(FixedController, Travel):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.strict = True

    def needs_battle(self, frame):
        # The route test must never start the combat workflow at a chest.
        if self.route_test:
            return False
        return super().needs_battle(frame)

    def walk_clear_of_mount_obstacle(self, f, failed):
        raise MountUnavailable("当前点无法召唤坐骑，需换传送点接入")

    def run(self):
        f = self.d.wait(lambda v: v.mode == "play" and v.mount >= 0 and v.forward,
                        timeout=7, msg="未收到导航姿态")
        return self.go(f, self.spot)
