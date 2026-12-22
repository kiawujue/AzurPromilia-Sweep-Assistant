"""Per-map chest recordings and system route geometry."""

import json
from itertools import pairwise
from math import hypot, isfinite
from types import SimpleNamespace

import sweep
import sharing
from following import XYZ
from model import DATA, MAPS, WORLDS
from path_library import Capture, Library
from system_path import Edge, Knot, Shape, filename


def library(world):
    book = Library(DATA / "routes" / f"chest-records-{world}.json")
    if not book.records:
        book.records = {"system": {"name": "默认路径", "data": None}}
        book.selected = "system"
    elif "system" in book.records and book.records["system"]["data"] is None:
        book.records["system"]["name"] = "默认路径"
    return book


class Recording(Capture):
    def __init__(self, frame, world, nodes, boxes):
        super().__init__(frame, world, nodes)
        self.boxes = dict(boxes)

    def checkpoint(self, ident=None):
        p = self.points[-1]
        b = (
            self.boxes.get(ident)
            if ident
            else min(self.boxes.values(), key=lambda b: b.distance(p), default=None)
        )
        if not b or b.distance(p) > 8 or abs(b.y - p.y) > 8:
            raise ValueError("请在宝箱附近 8 米内标记")
        if b.id in self.lines:
            raise ValueError("该宝箱已标记")
        if len(self.points) - 1 <= self.cuts[-1]:
            raise ValueError("请移动后再标记")
        self.lines.append(b.id)
        self.cuts.append(len(self.points) - 1)

    def document(self):
        section = super().document()["sections"][0]
        section["boxes"] = [[self.boxes[k].x, self.boxes[k].y, self.boxes[k].z] for k in self.lines]
        return section


def document(world, book, chart):
    record = book.records[book.selected]
    data = record["data"]
    if book.selected == "system":
        if not chart.shape or not chart.route or chart.shape.error:
            raise ValueError("当前地图没有可导出的默认路径")
        # Preserve control handles and heights, without the player's daily history.
        data = {"legs": []}
        for spot, edge in zip(chart.route, chart.shape.edges, strict=True):
            node = chart.transfers.get(spot.line)
            data["legs"].append({
                "id": spot.line, "box": [spot.x, spot.y, spot.z],
                "node": node.id if node else None,
                "knots": [k.geometry() for k in edge.knots],
            })
    return {"format": "wild-chest-v1", "world": world, "name": record["name"], "route": data}


def _snapshot(data, active, nodes, world):
    legs, seen = [], set()
    _, cx, cz, size = MAPS[world]
    if not isinstance(data["legs"], list) or not 1 <= len(data["legs"]) <= 1000:
        raise ValueError
    total = 0
    for row in data["legs"]:
        ident, node = row["id"], row["node"]
        if type(ident) is not int or ident <= 0 or ident in seen:
            raise ValueError
        seen.add(ident)
        if node is not None and (type(node) is not int or node not in nodes or node in sweep.BORDERS):
            raise ValueError
        total += len(row["knots"])
        if len(row["knots"]) < 2 or total > 5000:
            raise ValueError
        knots = []
        for x, y, z, left, right in row["knots"]:
            if (len(left) != 2 or len(right) != 2 or not abs(x-cx) <= size/2
                    or not abs(z-cz) <= size/2 or not abs(y) <= 10000
                    or not all(abs(v) <= size for v in (*left, *right))):
                raise ValueError
            knots.append(Knot(x, y, z, tuple(left), tuple(right)))
        x, y, z = row["box"]
        if not all(isfinite(v) for v in (x, y, z)) or hypot(x-knots[-1].x, z-knots[-1].z) > 8.1:
            raise ValueError
        box = active.get(ident)
        if box is None:
            continue
        if hypot(box.x-x, box.y-y, box.z-z) > 0.5:
            raise ValueError
        knots[-1].line = ident
        knots[0].warp = node is not None
        edge = Edge(str(ident), knots, node is not None)
        edge.rebuild()
        legs.append(sweep.Leg(box.point, 0, node, edge))
    return legs


def import_document(path, world, book, boxes, nodes):
    if path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("宝箱路径文件超过 16 MB")
    doc = json.loads(path.read_text("utf-8-sig"))
    if not isinstance(doc, dict) or doc.get("format") != "wild-chest-v1":
        raise ValueError("请选择野生宝箱路径文件")
    if doc.get("world") != world:
        raise ValueError(f"地图不匹配，请选择{WORLDS[world]}的宝箱路径")
    data = doc.get("route")
    if not isinstance(data, dict):
        raise ValueError("宝箱路径内容缺失")
    name = sharing.unique_name(doc.get("name"), (r["name"] for r in book.records.values()), 40)
    if "legs" in data:
        _snapshot(data, boxes, nodes, world)
    else:
        ids = data["lines"]
        if not ids or any(type(i) is not int or i <= 0 for i in ids) or len(set(ids)) != len(ids):
            raise ValueError("宝箱编号无效或重复")
        if type(data["node"]) is not int or data["node"] in sweep.BORDERS:
            raise ValueError("无效的宝箱传送点")
        if any(type(i) is not int for i in data["cuts"]):
            raise ValueError("录制路径分段无效")
        if any(len(p) != 3 or not all(isfinite(v) for v in p) for p in data["boxes"]):
            raise ValueError("无效的宝箱位置")
        recorded(SimpleNamespace(selected="new", records={"new": {"data": data}}), boxes, nodes)
    book.save(name, data)
    return name


def recorded(book, active, nodes):
    if book.selected == "system":
        return []
    try:
        data = book.records[book.selected]["data"]
        if "legs" in data:
            if not active:
                return []
            return _snapshot(data, active, nodes, next(iter(active.values())).world)
        node = data["node"]
        pts = [XYZ(p["x"], p["y"], p["z"]) for p in data["points"]]
        cuts = data["cuts"]
        if (
            node not in nodes
            or not pts
            or cuts[0] != 0
            or cuts[-1] != len(pts) - 1
            or any(not all(isfinite(v) for v in (p.x, p.y, p.z)) for p in pts)
        ):
            raise ValueError
        if pts[0].flat(nodes[node]) > 100 or any(a.distance(b) > 14.01 for a, b in pairwise(pts)):
            raise ValueError
        legs = []
        start = 0
        for line, xyz, a, b in zip(data["lines"], data["boxes"], cuts[:-1], cuts[1:], strict=True):
            if not 0 <= a < b < len(pts):
                raise ValueError
            box = active.get(line)
            if box is None:
                continue
            if (
                hypot(box.x - xyz[0], box.y - xyz[1], box.z - xyz[2]) > 0.5
                or box.distance(pts[b]) > 8.1
                or abs(box.y - pts[b].y) > 8.1
            ):
                raise ValueError
            legs.append(
                sweep.Leg(
                    box.point,
                    0,
                    node if not legs else None,
                    SimpleNamespace(points=pts[start : b + 1]),
                )
            )
            start = b
        return legs
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError("宝箱位置或录制路径已变化，请重新录制或选默认路径") from exc


def save_geometry(shape):
    # Curve keys include the preceding stop (or warp). Save that topology
    # atomically with the handles, so moving the player cannot orphan edits.
    stops, transfers = shape.source
    if any(shape.changed(edge) for edge in shape.edges):
        p = shape.start
        shape.data["chest_layout"] = {
            "start": [p.x, p.y, p.z] if p is not None else None,
            "stops": [
                [s.line, s.x, s.y, s.z, transfers[s.line].id if s.line in transfers else None]
                for s in stops
            ],
        }
    else:
        shape.data.pop("chest_layout", None)
    shape.save()


def saved_layout(world, boxes, nodes):
    path = filename(world, 0, "chests")
    if not boxes or not path.is_file():
        return None
    data = json.loads(path.read_text("utf8")).get("chest_layout")
    if not data:
        return None
    start = XYZ(*data["start"]) if data["start"] is not None else None
    legs = []
    for ident, x, y, z, node in data["stops"]:
        box = boxes.get(ident)
        if box is None or hypot(box.x-x, box.y-y, box.z-z) > 0.5:
            return None
        if node is not None and node not in nodes:
            return None
        legs.append(sweep.Leg(box.point, 0, node))
    if not legs or (start is None and legs[0].node is None):
        return None
    # Older saves sometimes captured the mounted player's position instead
    # of the pad. Match surveyed landings, never the boss arena centre.
    if start is not None and legs[0].node is None:
        first = legs[0]
        matches = [
            n for n in nodes.values()
            if start.flat(n) <= 3 and abs(start.y - n.y) <= 8
            and sweep.usable_landing(n.id, first.spot)
        ]
        if len(matches) == 1:
            legs[0] = sweep.Leg(first.spot, 0, matches[0].id)
            start = None
    return legs, start


def geometry(world, legs, nodes, start):
    transfers = {leg.spot.line: nodes[leg.node] for leg in legs if leg.node is not None}
    return Shape(
        world,
        0,
        "chests",
        [leg.spot for leg in legs],
        transfers,
        start=start if legs and legs[0].node is None else None,
    )
