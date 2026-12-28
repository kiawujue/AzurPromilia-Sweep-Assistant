"""Request a flight corridor from the active game's read-only navigation queries."""

import math
import time
from contextlib import suppress
from dataclasses import dataclass
from itertools import pairwise
from uuid import uuid4

import route_preview
import terrain_routes
from boss_avoid import crosses
from bridge import Endpoint
from following import XYZ
from model import BASE, ROOT

RADIUS = 3.5
# Leave a little for delayed key-up inside the extra 2.4 m / 1.65 m
# swept in airpath.lua. These are tracking limits, not the rider's size.
TRACK_XZ = 2.15
TRACK_Y = 1.45
MAX_LIFT = 11.0  # airpath.lua permits 22 half-metre steps with no lateral input.
ALTITUDE = terrain_routes.ALTITUDE
DISABLED = terrain_routes.DISABLED
REQUEST = route_preview.FOLDER / "airpath.request"


def occupants(frame):
    """A change of rider or mount invalidates the measured collision envelope."""
    return (getattr(frame, "current", None), getattr(frame, "mount", None),
            getattr(frame, "mount_entity", None))


def within_track(a, b, frame):
    """Is any point of this checked chord close enough in both XZ and Y?"""
    # The shortest 3-D projection can have excessive Y error on a diagonal
    # even when the same position is well within the swept boxes.
    dy = b.y - a.y
    if abs(dy) < 1e-6:
        if abs(frame.y - a.y) > TRACK_Y:
            return False
        lo, hi = 0.0, 1.0
    else:
        t, span = (frame.y - a.y) / dy, TRACK_Y / abs(dy)
        lo, hi = max(0.0, t - span), min(1.0, t + span)
        if lo > hi:
            return False
    dx, dz = b.x - a.x, b.z - a.z
    x, z = frame.x - a.x, frame.z - a.z
    t = min(hi, max(lo, (x * dx + z * dz) / max(1e-12, dx * dx + dz * dz)))
    return math.hypot(x - t * dx, z - t * dz) <= TRACK_XZ


@dataclass(frozen=True)
class Vertex:
    x: float
    y: float
    z: float
    status: str

    def distance(self, p):
        return math.hypot(self.x - p.x, self.y - p.y, self.z - p.z)


@dataclass(frozen=True)
class Corridor:
    raw_count: int
    narrow: int
    points: tuple[Vertex, ...]
    landing: XYZ | None = None
    hover: XYZ | None = None
    ground: tuple[XYZ, ...] = ()
    walk_at: int | None = None
    board_at: int | None = None

    @property
    def length(self):
        return sum(p.distance(q) for p, q in zip(self.points, self.points[1:]))

    @property
    def confirmed(self):
        length = 0
        for p, q in zip(self.points, self.points[1:]):
            if q.status != "CLEAR":
                break
            length += p.distance(q)
        return length

    def prefix(self):
        """Only the continuous checked part may be used for movement."""
        points = []
        for v in self.points:
            if v.status == "UNKNOWN":
                break
            points.append(XYZ(v.x, v.y, v.z))
        return points


ERRORS = {
    "no_path": "游戏未返回可用的空中路线",
    "world": "当前世界与目标不符",
    "partial": "游戏只返回了部分路线，无法抵达目标",
    "start": "未找到可直升并转向的飞行通道",
    "floor": "落脚位置与附近地面尚未吻合",
    "no_exit": "未找到可展开坐骑的步行出口",
    "goal": "目标上方净空不足，请另选落点",
    "long": "路线过长，请选择近一些的目标",
    "blocked": "当前候选路线无法留足坐骑空间",
    "collision": "原路径与地形或障碍物碰撞，未找到安全绕行",
    "changed": "复查时发现障碍，已放弃路线",
    "moved": "规划时角色移动或切图，请停稳后再试",
    "unloaded": "路段地形尚未完全加载",
    "request": "地形查询请求无效",
    "query": "游戏碰撞查询不可用",
    "timeout": "地形查询超时",
}


class QueryError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(ERRORS.get(code, ERRORS["query"]))


def parse(data):
    head, *rows = data.strip().splitlines() or [""]
    if head.startswith("ERR "):
        raise QueryError(head.split()[1])
    tag, raw, narrow = head.split()
    pts = []
    ground = []
    landing = hover = walk_at = board_at = None
    for i, row in enumerate(rows):
        x, y, z, status = row.split()
        if status == "BOARD":
            if board_at is not None or walk_at is not None or not pts or i == len(rows) - 1:
                raise ValueError("上骑衔接位置无效")
            board_at = len(pts)
            status = "CLEAR"
        if status == "LAND":
            if walk_at is not None or not pts or i == len(rows) - 1:
                raise ValueError("下骑衔接位置无效")
            walk_at = len(pts)
            status = "CLEAR"
        v = Vertex(float(x), float(y), float(z), status)
        if status == "GROUND" and all(map(math.isfinite, (v.x, v.y, v.z))):
            ground.append(XYZ(v.x, v.y, v.z))
            continue
        if ground:
            raise ValueError("步行路点必须位于飞行段之后")
        if status == "HOVER" and i == len(rows) - 2 and all(map(math.isfinite, (v.x, v.y, v.z))):
            hover = XYZ(v.x, v.y, v.z)
            continue
        if status == "CONTACT" and i == len(rows) - 1 and all(map(math.isfinite, (v.x, v.y, v.z))):
            landing = XYZ(v.x, v.y, v.z)
            continue
        if not all(map(math.isfinite, (v.x, v.y, v.z))) or status not in (
            ("CLEAR", "UNKNOWN") if pts else ("START",)
        ):
            raise ValueError("飞行路点无效")
        pts.append(v)
    if tag != "OK" or not 2 <= len(pts) <= 480:
        raise ValueError("空中路线数据不完整")
    if hover and (not landing or hover.flat(landing) > 8.02 or hover.y > pts[-1].y + 0.02
                  or not 1.33 <= hover.y - landing.y <= 12.02
                  or any(v.status != "CLEAR" for v in pts[1:])):
        raise ValueError("坐骑悬停位置无效")
    if ground and (len(ground)>32 or any(v.status != "CLEAR" for v in pts[1:])
                   or ground[0].flat(pts[-1]) > 0.03 or not 1 <= pts[-1].y - ground[0].y <= 12.02
                   or sum(a.distance(b) for a, b in pairwise(ground)) > 35.1):
        raise ValueError("下骑位置或步行路线无效")
    if walk_at is not None:
        gate, foot = pts[walk_at-1:walk_at+1]
        if (ground or landing or hover or math.hypot(gate.x-foot.x, gate.z-foot.z) > 0.1
                or not 1 <= gate.y-foot.y <= 12.02):
            raise ValueError("下骑衔接位置无效")
    if board_at is not None:
        foot, gate = pts[board_at:board_at+2]
        if (ground or landing or hover or (walk_at is not None and walk_at <= board_at + 1)
                or math.hypot(gate.x-foot.x, gate.z-foot.z) > 0.1
                or not 1 <= gate.y-foot.y <= 12.02):
            raise ValueError("上骑衔接位置无效")
    return Corridor(int(raw), int(narrow), tuple(pts), landing, hover, tuple(ground), walk_at, board_at)


class LiveQuery:
    """The connected reader answers through the normal navigation frames."""

    def __init__(self, frame, goal, zones=(), *, origin=None, walk=False,
                 segment=None, ground=(True, True), graph=False, trace=None, dock=False, drop=False,
                 depart=False, detour=False, park=False, escape=False, mounted_only=False, pins=None,
                 chest_ends=(False, False), scan_ground=False, system_path=False):
        self.world = frame.world
        self.occupants = occupants(frame)
        self.edit = origin is not None
        self.start = XYZ(origin.x, origin.y, origin.z) if self.edit else XYZ(frame.x, frame.y, frame.z)
        self.goal = XYZ(goal.x, goal.y, goal.z)
        self.walk = walk
        self.segment = tuple(segment) if segment is not None else None
        self.mounted_only = mounted_only
        self.pins = pins
        self.chest_ends = chest_ends
        self.scan_ground = scan_ground
        self.system_path = system_path
        self.ground = ground
        self.kind = ("FIX" if segment is not None else "GRAPH" if graph else "EDIT" if self.edit
                     else "WALK" if walk else "FLY")
        if self.kind == "WALK" and detour:
            self.kind = "HIKE"
        if escape:
            if self.kind != "HIKE" or frame.mounted:
                raise ValueError("需要在地面复查步行通道")
            self.kind = "ESCAPE"
        if park:
            if self.kind != "FLY" or not frame.mounted or self.start.distance(self.goal) > 0.02:
                raise ValueError("需要在当前骑乘位置复查落脚点")
            self.kind = "PARK"
        if dock:
            if self.kind != "FLY" or self.start.flat(goal) > 15:
                raise ValueError("已离开宝箱落点范围")
            self.kind = "DOCK"
        if drop:
            if self.kind != "FLY" or self.start.flat(goal) > 3.5 or not frame.mounted:
                raise ValueError("已离开下骑位置")
            self.kind = "DROP"
        if depart:
            if self.kind != "FLY" or frame.mounted:
                raise ValueError("需要在步行状态检查起飞位置")
            self.kind = "DEPART"
        if trace is not None:
            if self.kind != "FLY" or not trace or self.goal.distance(trace[-1]) > 0.01:
                raise ValueError("路径引导点与目标不符")
            self.kind = "TRACE"
            self.ground = (False, False)
            self.segment = (self.start, *trace)
        self.zones = tuple(zones)
        # Only local cylinders can intersect a checked chord. Keep the full
        # set for the independent validation of the returned polyline.
        self.nearby = [z for z in self.zones if math.hypot(z.x-frame.x, z.z-frame.z) < 125+z.radius]
        self.token = uuid4().hex
        if frame.mode != "play" or self.world != getattr(goal, "world", self.world):
            raise ValueError(ERRORS["world"])
        if not frame.airpath or frame.airpath == "UNAVAILABLE":
            raise ValueError("请重新连接新版 Lua 读取模块")
        if self.kind == "EDIT" and self.start.flat(frame) > 105:
            raise ValueError("请靠近本段起点再生成绕行")
        if self.segment is not None and not 2 <= len(self.segment) <= 513:
            raise ValueError("线段采样数无效")
        if not all(v is not None and math.isfinite(v) for p in (self.start, self.goal) for v in (p.x,p.y,p.z)):
            raise ValueError("缺少目标三维坐标")

    def begin(self):
        coords = f"{route_preview.xyz(self.start)} {route_preview.xyz(self.goal)} {RADIUS}"
        if self.segment is not None:
            flags = int(self.ground[0]) + 2 * int(self.ground[1]) + 4 * int(self.mounted_only)
            if self.system_path:
                flags |= 128
            if self.pins:
                flags |= 8
            if self.mounted_only:
                flags |= 16 * int(self.chest_ends[0]) + 32 * int(self.chest_ends[1])
                if self.scan_ground:
                    flags |= 64
            coords += f" {flags} {len(self.segment) - 2}"
            coords += "".join(f" {route_preview.xyz(p)}" for p in self.segment[1:-1])
            if self.pins:
                coords += "".join(f" {route_preview.xyz(p)}" for p in self.pins)
        # Allow steering error in addition to the protected radius.
        zones = "".join(f" {z.x:.3f} {z.z:.3f} {z.top+1.5:.3f} {z.radius+2:.3f}" for z in self.nearby)
        route_preview.write(REQUEST, f"{self.token} {self.world} {self.kind} {coords}{zones}")
        timeout = {"WALK": 5, "PARK": 3, "HIKE": 4, "DEPART": 6, "ESCAPE": 6}.get(self.kind, 18)
        self.deadline = time.monotonic() + timeout

    def __enter__(self):
        self.begin()
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        with suppress(OSError):
            if REQUEST.read_text("utf8").startswith(self.token + " "):
                REQUEST.unlink(missing_ok=True)

    def check(self, frame):
        if time.monotonic() > self.deadline:
            raise QueryError("timeout")
        if frame.mode != "play" or frame.world != self.world:
            raise QueryError("world")
        if self.occupants != occupants(frame):
            raise QueryError("moved")
        token, _, data = frame.airpath.partition(" ")
        if token != self.token or data == "WAIT":
            return None
        if self.walk and data in ("WALK", "RIDE"):
            if data == "WALK" and self.start.distance(frame) > 0.5:
                raise QueryError("moved")
            return data
        if self.kind == "PARK" and not data.startswith("ERR "):
            if not frame.mounted or self.start.distance(frame) > 0.35:
                raise QueryError("moved")
            tag, _, y = data.partition(" ")
            point = XYZ(self.start.x, float(y), self.start.z)
            if (tag != "PARK" or not 0 < self.start.y - point.y <= 12.02
                    or any(crosses(self.start, point, zone) for zone in self.zones)):
                raise ValueError("下骑位置不在已验证的垂直通道内")
            return point
        if self.kind in ("DEPART", "HIKE", "ESCAPE") and not data.startswith("ERR "):
            if frame.mounted or self.start.distance(frame) > 0.5:
                raise QueryError("moved")
            if self.kind == "DEPART" and data == "BOARD":
                return ()
            tag, *rows = data.split(";")
            if tag != "EXIT" or not 1 <= len(rows) <= 32:
                raise ValueError("未收到起飞位置")
            path = tuple(XYZ(*map(float, row.split(","))) for row in rows)
            edges = list(pairwise((self.start, *path)))
            hike = self.kind in ("HIKE", "ESCAPE")
            limit = {"DEPART": 35.1, "HIKE": 60.1, "ESCAPE": 125.1}[self.kind]
            if (not all(math.isfinite(v) for p in path for v in (p.x, p.y, p.z))
                    or sum(a.distance(b) for a, b in edges) > limit
                    or (hike and (path[-1].flat(self.goal)>0.03 or abs(path[-1].y-self.goal.y)>1.21))
                    or any(crosses(a,b,z) for a,b in edges for z in self.zones)):
                raise ValueError("步行路线超出安全范围")
            return path
        if self.kind == "DROP" and not data.startswith("ERR "):
            if data != "LAND" or not frame.mounted or self.start.distance(frame) > 0.35:
                raise QueryError("moved")
            return data
        if self.kind == "DOCK" and not (data in ("OPEN", "FOOT") or data.startswith(("EDGE;", "ERR "))):
            raise ValueError("未收到宝箱落点检查结果")
        if self.kind == "DOCK" and (data in ("OPEN", "FOOT") or data.startswith("EDGE;")):
            if self.start.distance(frame) > (0.35 if data == "FOOT" else 0.85):
                raise QueryError("moved")
            if data == "FOOT" and not frame.mounted:
                raise ValueError("已处于步行状态")
            rows = data.split(";")[1:]
            if len(rows) > 32:
                raise ValueError("宝箱落点过多")
            for row in rows:
                x, z, margin = map(float, row.split(","))
                if not 1.8 <= math.hypot(x, z) <= 3 or margin not in (0, 1):
                    raise ValueError("宝箱落点超出范围")
            return data
        if self.kind == "FIX" and data in ("KEEP", "PENDING"):
            if self.mounted_only and data == "PENDING":
                raise QueryError("unloaded")
            return data
        if self.kind == "TRACE" and data == "KEEP":
            if XYZ(frame.x, frame.y, frame.z).distance(self.start) > 0.5:
                raise QueryError("moved")
            points = tuple(Vertex(p.x, p.y, p.z, "CLEAR" if i else "START")
                           for i, p in enumerate(self.segment))
            if any(crosses(a, b, z) for a, b in pairwise(points) for z in self.zones):
                raise ValueError("编辑路线会进入 BOSS 或水池范围")
            return Corridor(len(points), 0, points)
        plan = parse(data.replace("|", "\n"))
        if self.mounted_only and len(plan.prefix()) != len(plan.points):
            raise QueryError("unloaded")
        if plan.board_at is not None and (self.kind != "FIX" or not self.ground[0]):
            raise ValueError("上骑标记不属于生成的出发段")
        if plan.walk_at is not None and (self.kind != "FIX" or not self.ground[1]):
            raise ValueError("下骑标记不属于生成的落地段")
        if self.mounted_only and (plan.walk_at is not None or plan.board_at is not None or plan.ground):
            raise ValueError("宝箱路径不允许下骑或地面入口")
        first, last = plan.points[0], plan.points[-1]
        if plan.landing and (self.kind != "FLY" or self.goal.flat(plan.landing) > 3.02
                             or not -0.02 <= plan.landing.y - self.goal.y <= 8.02
                             or plan.landing.flat(last) > 8.02
                             or not 3.48 <= last.y - plan.landing.y <= 28.02
                             or len(plan.prefix()) != len(plan.points)):
            raise ValueError("起降引导点与目标不符")
        if plan.ground:
            end = plan.ground[-1]
            if (self.kind != "FLY" or self.start.flat(first) > 2 or abs(first.y-self.start.y) > MAX_LIFT+0.02
                    or self.goal.flat(end) > 3.02 or abs(self.goal.y-end.y) > 1.4):
                raise ValueError("步行终点与请求不符")
        elif self.kind == "FIX":
            for fixed, anchor, end in zip(self.ground, self.pins or (self.start, self.goal), (first, last)):
                if fixed:
                    if anchor.flat(end) > 3.02 or not -0.02 <= end.y - anchor.y <= 8.02:
                        raise ValueError("绕行会改动固定站点")
                elif anchor.flat(end) > 16.1 or abs(anchor.y - end.y) > 160.1:
                    raise ValueError("自动修正距离过大")
        elif self.kind == "TRACE":
            if (self.start.flat(first) > 2 or abs(first.y - self.start.y) > MAX_LIFT+0.02
                    or self.goal.flat(last) > 16.1 or abs(last.y - self.goal.y) > 160.1):
                raise ValueError("编辑路线的校正距离过大")
        elif self.kind == "GRAPH":
            lifts = (4, 5, ALTITUDE, 8.5, 13, 18, 25)
            for pin, gate in ((self.start, first), (self.goal, last)):
                if pin.flat(gate) > 0.02 or not any(abs(gate.y - pin.y - h) <= 0.02 for h in lifts):
                    raise ValueError("空中路线与请求不符")
        elif (self.walk or self.start.flat(first) > (0.02 if self.edit else 2)
                or abs(first.y - self.start.y - (ALTITUDE if self.edit else 0)) > (0.02 if self.edit else MAX_LIFT+0.02)
                or (self.edit and (self.goal.flat(last) > 0.02 or abs(last.y - self.goal.y - ALTITUDE) > 0.02))
                or (not self.edit and (self.goal.flat(last) > 11.02 or not 3.48 <= last.y-self.goal.y <= 36.02))):
            raise ValueError("绕行起终点与请求不符")
        if not self.edit and (math.hypot(first.x-frame.x, first.z-frame.z) > 0.35
                              or not -1 <= first.y-frame.y <= MAX_LIFT+0.02):
            raise QueryError("moved")
        provisional = self.kind in ("FIX", "GRAPH")
        points = list(plan.points) if provisional else plan.prefix()
        if len(points) < 2 or (len(points) < len(plan.points) and self.start.flat(points[-1]) < 8):
            raise ValueError("附近地形尚未确认")
        checked = [self.start, *points]
        if plan.hover:
            checked.append(plan.hover)
        if plan.landing:
            checked.append(plan.landing)
        checked.extend(plan.ground)
        if any(crosses(a, b, zone) for a, b in pairwise(checked) for zone in self.zones):
            raise ValueError("绕行会进入 BOSS 或水池范围")
        return plan


class Query(Endpoint):
    script_name = "airpath.lua"
    manifest = (
        Endpoint.manifest.replace(b"kibo.endpoint", b"kibo.airpath")
        .replace("临时查询".encode(), "飞行净空检查".encode())
        .replace("只读查询".encode(), "只读查询空中路径和碰撞".encode())
    )

    def __init__(self, root=ROOT):
        self.folder = root / "mods/kibo.airpath"
        self.source = None
        self.output = root / "state/kibo.airpath" / (uuid4().hex + ".txt")

    def begin(self, frame, spot):
        if not frame or frame.mode != "play" or frame.world != spot.world or frame.mount < 0:
            raise ValueError("请在目标世界停稳后再规划")
        if not all(v is not None and math.isfinite(v) for v in (spot.x, spot.y, spot.z)):
            raise ValueError("缺少目标三维坐标")
        if self.folder.exists():
            raise ValueError("已有飞行规划模块，请等待其结束")
        lift = 0 if frame.mounted else 5.5
        header = f"local output='{self.output.name}'\nlocal script=[==[\nlocal world,tx,ty,tz,lift,radius={int(spot.world)},{spot.x:.6f},{spot.y:.6f},{spot.z:.6f},{lift},{RADIUS}\n"
        script = (BASE / self.script_name).read_text("utf-8-sig")
        bridge = (BASE / "airpath_bridge.lua").read_text("utf-8-sig")
        self.publish((header + script + "\n]==]\n" + bridge).encode())
        self.deadline = time.monotonic() + 18

    def check(self):
        if time.monotonic() > self.deadline:
            raise ValueError("飞行规划超时，请确认只读模块已连接")
        try:
            data = self.output.read_text("utf-8-sig")
        except (FileNotFoundError, PermissionError):
            return None
        return parse(data) if data.strip() else None

    def close(self):
        super().close()
        self.output.unlink(missing_ok=True)
