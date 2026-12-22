"""Named sweep records for a single world, view and target."""

import json
from dataclasses import asdict
from math import hypot
from uuid import uuid4

from model import BOSSES
from routes import append_sample, sample


class Library:
    def __init__(self, file, legacy=None):
        self.file = file
        self.records = {}
        self.selected = None
        if file.is_file():
            data = json.loads(file.read_text("utf8"))
            if isinstance(data, dict) and data.get("schema") == 4:
                self.records = data["records"]
                self.selected = data["selected"]
                if (
                    self.selected not in self.records if self.records else self.selected is not None
                ) or any(
                    not isinstance(r["name"], str) or "data" not in r for r in self.records.values()
                ):
                    raise ValueError("路径列表损坏")
                return
            self.records["map"] = {"name": "原绘制路径", "data": data}
        if legacy and legacy.is_file():
            self.records["legacy"] = {
                "name": "原录制路径",
                "data": json.loads(legacy.read_text("utf8")),
            }
        self.selected = next(iter(self.records), None)

    def delete(self, key):
        records = self.records.copy()
        del records[key]
        # Keep an empty library so deleted legacy routes stay deleted.
        self.commit(records, next(iter(records), None) if key == self.selected else self.selected)

    def default_name(self):
        names = {r["name"] for r in self.records.values()}
        return next(f"路线 {i}" for i in range(1, len(names) + 2) if f"路线 {i}" not in names)

    def commit(self, records, key):
        self.file.parent.mkdir(exist_ok=True, parents=True)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(
                {"schema": 4, "selected": key, "records": records},
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            "utf8",
        )
        tmp.replace(self.file)
        self.records, self.selected = records, key

    def check_name(self, name, key=None):
        name = name.strip()
        if not name or len(name) > 40:
            raise ValueError("请填写 1 到 40 个字的路径名")
        if any(
            k != key and r["name"].casefold() == name.casefold() for k, r in self.records.items()
        ):
            raise ValueError("路径名已存在，请换一个名称")
        return name

    def save(self, name, data, key=None):
        name = self.check_name(name, key)
        key = key or uuid4().hex
        self.commit({**self.records, key: {"name": name, "data": data}}, key)


class Capture:
    def __init__(self, frame, world, nodes):
        if not frame or frame.world != world or frame.mode != "play" or not nodes:
            raise ValueError("请先连接游戏，在所选世界的传送点附近开始录制")

        def distance(n):
            return hypot(frame.x - n.x, frame.z - n.z)

        anchors = [n for n in nodes.values() if distance(n) <= (100 if n.id in BOSSES else 35)]
        if not anchors:
            raise ValueError("请在传送点 35 米内或特殊首领传送点 100 米内开始录制")
        self.node = min(anchors, key=distance)
        self.world = world
        self.lines = []
        self.points = []
        self.cuts = [0]
        self.observe(frame)

    def observe(self, frame):
        if not frame or frame.world != self.world or frame.mode != "play" or frame.mount < 0:
            raise ValueError("暂停采样，请返回原世界并确认角色状态")
        point = sample(frame, self.points)
        if self.points and point.distance(self.points[-1]) > 14:
            raise ValueError("轨迹中断，请回到轨迹末端或保存已标记部分")
        if len(self.points) - self.cuts[-1] >= 10000:
            raise ValueError("单段采样已达上限，请保存已标记部分或重新录制")
        append_sample(self.points, point)

    def mark(self, spots):
        point = self.points[-1]
        spot = min(
            (s for s in spots if s.y is not None and s.object_id),
            key=lambda s: s.dist(point),
            default=None,
        )
        if not spot or spot.dist(point) > 12:
            raise ValueError("请移动到未忽略的奇波位置 12 米内再标记")
        if spot.line in self.lines:
            raise ValueError("最近的位置已标记")
        if self.cuts[-1] == len(self.points) - 1:
            raise ValueError("请移动后再标记")
        self.lines.append(spot.line)
        self.cuts.append(len(self.points) - 1)

    def document(self):
        if not self.lines:
            raise ValueError("请先标记到站")
        return {
            "schema": 2,
            "sections": [
                {
                    "node": self.node.id,
                    "lines": self.lines,
                    "cuts": self.cuts,
                    "points": [asdict(p) for p in self.points[: self.cuts[-1] + 1]],
                }
            ],
        }
