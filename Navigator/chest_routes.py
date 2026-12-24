"""Per-map chest recordings and system route geometry."""

import json
from copy import deepcopy
from datetime import datetime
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
        for spot, edge in zip(chart.route, chart.shape.execution_edges(), strict=True):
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
    matches = match_stops(((r["id"], *r["box"]) for r in data["legs"]), active)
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
        ident = matches.get(ident, ident)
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
        matches = match_stops(((k, *xyz) for k, xyz in zip(data["lines"], data["boxes"])), active)
        for line, xyz, a, b in zip(data["lines"], data["boxes"], cuts[:-1], cuts[1:], strict=True):
            if not 0 <= a < b < len(pts):
                raise ValueError
            box = active.get(matches.get(line, line))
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
    if hasattr(shape, "shortcut"):
        import daily_chests
        return daily_chests.save(shape)
    if getattr(shape, "editing_old", False):
        shape.validate()
        data = json.loads(shape.file.read_text("utf8"))
        edges = {
            shape.fallback_ids[edge.key]: [k.geometry() for k in edge.knots]
            for edge in shape.edges
        }
        data.setdefault("chest_versions", []).append({
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "points": sorted(shape.spawn_set),
            "edges": edges,
        })
        sharing.write_json(shape.file, data)
        shape.saved_geometry = shape.geometry()
        return
    stops, transfers = shape.source
    p = shape.start
    layout = {
        "start": [p.x, p.y, p.z] if p is not None else None,
        "stops": [
            [s.line, s.x, s.y, s.z, transfers[s.line].id if s.line in transfers else None]
            for s in stops
        ],
    }
    # Keep the original layouts, never the subset rebound to today's live IDs.
    history = []
    if shape.file.is_file():
        original = json.loads(shape.file.read_text("utf8"))
        history = layouts(original, shape.world)
        shape.data["chest_versions"] = original.get("chest_versions", [])
    def signature(data):
        return [row[1:] for row in data["stops"]]
    shape.data["chest_history"] = [
        h for h in history if signature(h["chest_layout"]) != signature(layout)
    ]
    shape.data["chest_layout"] = layout
    shape.save()


def layouts(data, world):
    """Oldest first. Recover orphaned pre-migration edges from confirmed pickup XYZs."""
    history = list(data.get("chest_history", []))
    layout = data.get("chest_layout")
    if not layout:
        return history
    current = {k: v for k, v in data.items() if k not in ("chest_history", "chest_versions")}
    ids = {s[0] for s in layout["stops"]}
    orphan = {k: v for k, v in data.get("curves", {}).items() if int(k.split("-")[1]) not in ids}
    if orphan:
        positions = {}
        for path in sorted((DATA / "routes" / "chests").glob("????-??-??.json")):
            try:
                for w, ident, _, x, y, z in json.loads(path.read_text("utf8")):
                    if w == world:
                        positions[ident] = [ident, x, y, z, None]
            except (OSError, TypeError, ValueError):
                continue
        old = {}
        for key in orphan:
            origin, end = key.split("-")
            target = int(end)
            if target not in positions:
                continue
            if origin.startswith("n"):
                positions[target][-1] = int(origin[1:])
            elif int(origin[1:]) in positions:
                source = int(origin[1:])
                old[source] = positions[source]
            old[target] = positions[target]
        if old:
            history.insert(0, {"chest_layout": {"start": None, "stops": list(old.values())},
                               "curves": orphan})
    # Recovered pre-migration curves are independent edges. Their dictionary
    # order never established a route between unrelated endpoints.
    result = []
    for saved in history:
        if set(saved) != {"chest_layout", "curves"}:
            result.append(saved)
            continue
        stops = {row[0]: row for row in saved["chest_layout"]["stops"]}
        for key, curve in saved["curves"].items():
            source, target = key.split("-")
            ids = ([] if source.startswith("n") else [int(source[1:])]) + [int(target)]
            if all(i in stops for i in ids):
                rows = [list(stops[i]) for i in ids]
                rows[0][-1] = int(source[1:]) if source.startswith("n") else None
                result.append({"chest_layout": {"start": None, "stops": rows},
                               "curves": {key: curve}})
    result.append(current)
    return result


def match_stops(stops, points):
    """Daily object IDs rotate. Bind only unique 3D matches, once per chest."""
    available = dict(points)
    matches = {}
    for old, x, y, z, *_ in stops:
        near = [k for k, p in available.items() if hypot(p.x-x, p.y-y, p.z-z) <= 0.5]
        if old in near or len(near) == 1:
            current = old if old in near else near[0]
            matches[old] = current
            del available[current]
    return matches


def position_key(x, y, z):
    return f"{x:.2f},{y:.2f},{z:.2f}"


def skipped_segments(saved, mapping):
    """Turn missing intermediate chests into bends, never pickup targets."""
    origin, previous, bends, via = None, 0, [], []
    edited = False
    for ident, x, y, z, node in saved["chest_layout"]["stops"]:
        if node is not None:
            origin, bends, via, edited = f"n{node}", [], [], False
        source = f"n{node}" if node else f"s{previous}"
        curve = saved.get("curves", {}).get(f"{source}-{ident}", [])
        edited |= bool(curve)
        previous = ident
        if ident in mapping:
            if origin and bends and edited:
                yield f"{origin}-{mapping[ident]}", (via, bends + curve)
            origin, bends, via, edited = f"s{mapping[ident]}", [], [], False
        else:
            via.append(position_key(x, y, z))
            anchor = saved.get("anchors", {}).get(str(ident))
            if anchor:
                x, z, left, right = anchor
            else:
                left = right = (0, 0)
            height = saved.get("heights", {}).get(str(ident), y)
            edited |= bool(anchor) or height != y
            bends.extend(curve)
            bends.append([x, height, z, left, right])


def bind_geometry(data, spots):
    if not spots or not data.get("chest_layout"):
        return data
    points = {s.line: s for s in spots}
    result = {"heights": {}, "anchors": {}, "curves": {}, "_old": {},
              "chest_versions": data.get("chest_versions", [])}
    for saved in layouts(data, spots[0].world):
        layout = saved["chest_layout"]
        mapping = match_stops(layout["stops"], points)
        result["_old"].update(skipped_segments(saved, mapping))
        result["chest_layout"] = {**layout, "stops": [
            [mapping[k], *rest] for k, *rest in layout["stops"] if k in mapping
        ]}
        # Reuse an edge only when both endpoints match. An explicit reset
        # supersedes older edits for that exact edge, never other approaches.
        previous = 0
        for ident, *_, node in layout["stops"]:
            if ident in mapping and (node or not previous or previous in mapping):
                end = mapping[ident]
                for field in ("heights", "anchors"):
                    value = saved.get(field, {}).get(str(ident))
                    if value is None:
                        result[field].pop(str(end), None)
                    else:
                        result[field][str(end)] = value
                origin = f"n{node}" if node else f"s{previous}"
                current = f"n{node}" if node else f"s{mapping.get(previous, 0)}"
                key = f"{current}-{end}"
                handles = saved.get("curves", {}).get(f"{origin}-{ident}")
                if handles is None:
                    result["curves"].pop(key, None)
                else:
                    result["curves"][key] = handles
            previous = ident
    return result


def saved_layout(world, boxes, nodes):
    path = filename(world, 0, "chests")
    if not boxes or not path.is_file():
        return None
    candidates = []
    for saved in layouts(json.loads(path.read_text("utf8")), world):
        data = saved["chest_layout"]
        matches = match_stops(data["stops"], boxes)
        # Detached curves can extend an existing route only after its
        # transfer sections have been placed.
        detached = data["start"] is None and not any(row[-1] for row in data["stops"])
        candidates.append(((detached, -len(matches)), data, matches))
    start, legs, used = None, [], set()
    # Prefer the most complete match, newest first for ties. Additional
    # layouts must start a new section at an actual transfer point.
    for _, data, matches in sorted(reversed(candidates), key=lambda c: c[0]):
        pending_node = None
        insert_at = None
        for ident, x, y, z, node in data["stops"]:
            if node is not None:
                pending_node = node
                insert_at = None
            if ident not in matches:
                continue
            if matches[ident] in used:
                # Continue at the shared chest only if this preserves the
                # next saved approach. Otherwise leave the branch to plan().
                pending_node = None
                index = next(i for i, leg in enumerate(legs) if leg.spot.line == matches[ident]) + 1
                insert_at = index if index == len(legs) or legs[index].node is not None else None
                continue
            if pending_node is not None and pending_node not in nodes:
                continue
            if legs and insert_at is None and pending_node is None:
                continue
            if not legs and pending_node is None:
                if data["start"] is None:
                    continue
                start = XYZ(*data["start"])
            box = boxes[matches[ident]]
            if insert_at is None:
                insert_at = len(legs)
            legs.insert(insert_at, sweep.Leg(box.point, 0, pending_node))
            insert_at += 1
            used.add(box.id)
            pending_node = None
        if len(used) == len(boxes):
            break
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


class ChestShape(Shape):
    editing_old = False

    def load_alternatives(self):
        self.alternatives = {}
        self.fallback_ids = {}
        old = self.data.pop("_old", {})
        self.spawn_set = {position_key(*coords[:3]) for coords in self.base.values()}
        self.versions = self.data.pop("chest_versions", [])
        self.templates = {}
        for edge in self.edges:
            if edge.key not in old:
                continue
            start, end = edge.knots[0], edge.knots[-1]
            via, vertices = old[edge.key]
            origin = edge.key.split("-")[0] if edge.transfer else position_key(*self.base[start.line][:3])
            key = ">".join([origin, *via, position_key(*self.base[end.line][:3])])
            self.fallback_ids[edge.key] = key
            knots = [deepcopy(start)]
            knots.extend(Knot(x, y, z, tuple(l), tuple(r)) for x, y, z, l, r in vertices)
            knots.append(deepcopy(end))
            alt = Edge(edge.key, knots, edge.transfer)
            alt.rebuild()
            self.templates[edge.key] = deepcopy(alt)
            self.alternatives[edge.key] = alt
        if self.alternatives:
            # Most similar set of daily spawn coordinates wins. For equal
            # overlap prefer the user's most recently saved revision.
            def score(version):
                points = set(version["points"])
                return len(points & self.spawn_set) / len(points | self.spawn_set)
            keys = set(self.fallback_ids.values())
            self.versions = [v for v in self.versions if keys.intersection(v["edges"])]
            for version in sorted(self.versions, key=score):
                self.apply_version(self.alternatives.values(), version)
            self.old_draft().validate()

    def apply_version(self, edges, version):
        for edge in edges:
            values = version["edges"].get(self.fallback_ids[edge.key])
            if values is None:
                continue
            start, end = edge.knots[0], edge.knots[-1]
            start.right, end.left = tuple(values[0][4]), tuple(values[-1][3])
            edge.knots = [start, *(Knot(x, y, z, tuple(l), tuple(r))
                                    for x, y, z, l, r in values[1:-1]), end]
            edge.rebuild()

    def restore_version(self, index):
        self.checkpoint()
        self.apply_version(self.edges, self.versions[index])
        self.select([])

    def old_draft(self):
        draft = self.draft()
        draft.editing_old = True
        draft.edges = list(draft.alternatives.values())
        draft.alternatives = {}
        draft.saved_geometry = draft.geometry()
        draft.original_edges = list(draft.templates.values())
        return draft

    def reset(self):
        if not self.editing_old:
            return super().reset()
        self.checkpoint()
        self.edges = deepcopy(self.original_edges)
        self.select([])

    def execution_edges(self):
        return [edge if self.changed(edge) else self.alternatives.get(edge.key, edge)
                for edge in self.edges]


def geometry(world, legs, nodes, start):
    transfers = {leg.spot.line: nodes[leg.node] for leg in legs if leg.node is not None}
    shape = ChestShape(
        world,
        0,
        "chests",
        [leg.spot for leg in legs],
        transfers,
        start=start if legs and legs[0].node is None else None,
        bind_data=bind_geometry,
    )
    shape.load_alternatives()
    return shape
