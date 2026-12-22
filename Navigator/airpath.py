"""Request a flight corridor from the active game's read-only navigation queries."""

import math
import time
from dataclasses import dataclass
from uuid import uuid4

from bridge import Endpoint
from model import BASE, ROOT

RADIUS = 3.5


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


ERRORS = {
    "no_path": "游戏未返回可用的空中路线",
    "world": "当前世界与目标不符",
    "partial": "游戏只返回了部分路线，无法抵达目标",
    "start": "出发处净空不足，请移到更开阔的位置",
    "goal": "目标上方净空不足，请另选落点",
    "long": "路线过长，请选择近一些的目标",
    "blocked": "当前候选路线无法留足坐骑空间",
    "changed": "复查时发现障碍，已放弃路线",
    "moved": "规划时角色移动或切图，请停稳后再试",
}


def parse(data):
    head, *rows = data.strip().splitlines()
    if head.startswith("ERR "):
        code = head.split()[1]
        raise ValueError(ERRORS.get(code, head[:180]))
    tag, raw, narrow = head.split()
    pts = []
    for row in rows:
        x, y, z, status = row.split()
        v = Vertex(float(x), float(y), float(z), status)
        if not all(map(math.isfinite, (v.x, v.y, v.z))) or status not in (
            ("CLEAR", "UNKNOWN") if pts else ("START",)
        ):
            raise ValueError("飞行路点无效")
        pts.append(v)
    if tag != "OK" or not 2 <= len(pts) <= 480:
        raise ValueError("空中路线数据不完整")
    return Corridor(int(raw), int(narrow), tuple(pts))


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
