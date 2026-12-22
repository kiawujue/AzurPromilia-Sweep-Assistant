"""User-recorded 3D paths, scoped to one species, habitat and entry node."""

import json
from dataclasses import asdict, dataclass, replace
from math import hypot, isfinite

from model import BORDERS, BOSSES, DATA, waypoints

DIRECTORY = DATA / "routes"


@dataclass(frozen=True)
class Point:
    x: float
    y: float
    z: float
    riding: bool
    flying: bool | None = None  # Older files only recorded riding.

    ms: int | None = None
    mount: int | None = None
    vertical: int = 0
    view: tuple[float, float, float] | None = None

    @classmethod
    def read(cls, row):
        if "view" in row and row["view"] is not None:
            row = dict(row, view=tuple(row["view"]))
        # Discard legacy input fields even for previously saved recordings.
        return cls(
            **{
                k: v
                for k, v in row.items()
                if k not in ("shift", "shift_presses", "jump", "descend")
            }
        )

    @property
    def ride_label(self):
        return "飞行" if self.flying else "骑乘" if self.riding else "步行"

    def valid_motion(self):
        return (
            self.vertical in (-1, 0, 1)
            and (self.view is None or (len(self.view) == 3 and 0.95 <= hypot(*self.view) <= 1.05))
            and (self.ms is None or (type(self.ms) is int and self.ms >= 0))
            and (self.mount is None or (type(self.mount) is int and self.mount >= 0))
        )

    def distance(self, other):
        return hypot(self.x - other.x, self.y - other.y, self.z - other.z)


def filename(s):
    return DIRECTORY / f"{s.world}-{s.pet}-{s.line}.json"


def binding(s):
    # Preserve pre-calibration area bindings. Individual slots have distinct negative IDs.
    def position(p):
        if p.line >= 0 and p.center:
            return p.center
        return (p.x, p.y, p.z)

    return [[p.world, p.pet, p.line, *position(p)] for p in s.sites]


def sample(frame, points):
    y = round(frame.y, 3)
    dy = y - points[-1].y if points else 0
    return Point(
        round(frame.x, 3),
        y,
        round(frame.z, 3),
        frame.mounted,
        frame.mounted,
        frame.motion_ms,
        frame.mount,
        1 if dy > 0.03 else -1 if dy < -0.03 else 0,
        tuple(round(c, 5) for c in frame.forward)
        if frame.forward and 0.95 <= hypot(*frame.forward) <= 1.05
        else None,
    )


def append_sample(points, p):
    # Only compare consecutive samples. A backtrack through a junction is meaningful.
    if points and p.ms is not None:
        prev = points[-1]
        if prev.ms == p.ms:
            return
        if abs(prev.y - p.y) > 0.03 or prev.mount != p.mount:
            points.append(p)
            return
    if points and points[-1].distance(p) < 0.2:
        if (points[-1].riding, points[-1].flying) != (p.riding, p.flying):
            points[-1] = p
        elif p.view and points[-1].view != p.view:
            # Keep the departure direction after turning in place, not duplicate positions.
            points[-1] = replace(points[-1], view=p.view)
        return
    points.append(p)


@dataclass
class Route:
    node: int
    points: list[Point]

    def validate(self, s):
        anchor = waypoints()[s.world].get(self.node)
        if self.node in BOSSES and BOSSES[self.node].world == s.world:
            anchor = BOSSES[self.node]
        if not anchor or anchor.id in BORDERS or not 2 <= len(self.points) <= 10000:
            raise ValueError("路线起点或长度无效")
        if any(
            not p.valid_motion()
            or not isinstance(p.riding, bool)
            or (p.flying is not None and not isinstance(p.flying, bool))
            or (p.flying and not p.riding)
            or not all(isfinite(v) for v in (p.x, p.y, p.z))
            for p in self.points
        ):
            raise ValueError("路线坐标无效")
        if any(a.distance(b) > 14 for a, b in zip(self.points, self.points[1:])):
            raise ValueError("轨迹不连续，请重新录制")

    def save(self, s):
        clean = []
        for p in self.points:
            append_sample(clean, p)
        if len(clean) < 2:
            raise ValueError("还没有移动，请走出一段路径后再结束录制")
        self.points = clean
        self.validate(s)
        path = filename(s)
        path.parent.mkdir(exist_ok=True)
        tmp = path.with_suffix(".tmp")
        data = dict(schema=2, area=binding(s), **asdict(self))
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
        if path.exists():
            path.with_suffix(".bak").write_bytes(path.read_bytes())
        tmp.replace(path)


def load(s):
    path = filename(s)
    if not path.exists():
        return None
    try:
        doc = json.loads(path.read_text("utf8"))
        if doc["schema"] != 2 or doc["area"] != binding(s):
            raise ValueError("群居位置数据已变更")
        route = Route(doc["node"], [Point.read(p) for p in doc["points"]])
        route.validate(s)
        return route
    except (KeyError, TypeError, ValueError, OSError, OverflowError) as exc:
        raise ValueError(f"录制路径无法使用：{exc}") from exc
