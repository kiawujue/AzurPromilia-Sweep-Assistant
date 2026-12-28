"""Editable geometry layered on the optimizer's ordered, directed legs."""

import json
import math
from copy import deepcopy
from dataclasses import dataclass, field
from itertools import pairwise

import sweep
import terrain_routes
from following import XYZ, mix, simplify
from model import MAPS


def filename(world, pet, mode):
    return sweep.drawing(world, pet, mode).with_name(
        f"system-{world}-{pet}-{mode}.json"
    )


@dataclass(eq=False)
class Knot:
    x: float
    y: float
    z: float
    left: tuple = (0.0, 0.0)
    right: tuple = (0.0, 0.0)
    line: int | None = None
    warp: bool = False

    @property
    def vertex(self):
        return self.line is None and not self.warp

    def point(self, side=None):
        dx, dz = getattr(self, side) if side else (0, 0)
        return XYZ(self.x + dx, self.y, self.z + dz)

    def move_handle(self, side, dx, dz, *, single=False):
        other = "left" if side == "right" else "right"
        setattr(self, side, (dx, dz))
        if not single:
            setattr(self, other, (-dx, -dz))

    def geometry(self):
        return self.x, self.y, self.z, self.left, self.right


def split(a, b, t):
    """de Casteljau split, preserving the two neighbouring tangents."""
    p, q, r, s = a.point(), a.point("right"), b.point("left"), b.point()
    u, v, w = mix(p, q, t), mix(q, r, t), mix(r, s, t)
    j, k = mix(u, v, t), mix(v, w, t)
    return u, j, mix(j, k, t), k, w


def section(a, b):
    start, end = a.point(), b.point()
    if a.right == (0, 0) and b.left == (0, 0):
        return [(0.0, start), (1.0, end)]
    controls = (start, a.point("right"), b.point("left"), end)
    length = sum(p.flat(q) for p, q in pairwise(controls))
    steps = min(512, max(32, math.ceil(length / 2)))
    pts = [split(a, b, i / steps)[2] for i in range(steps + 1)]
    marks = [0.0]
    for p, q in pairwise(pts):
        marks.append(marks[-1] + p.flat(q))
    # Y follows actual distance along the curve, not the Bézier parameter.
    return [
        (
            i / steps,
            XYZ(
                p.x,
                a.y + (b.y - a.y) * (marks[i] / marks[-1] if marks[-1] else i / steps),
                p.z,
            ),
        )
        for i, p in enumerate(pts)
    ]


@dataclass(eq=False)
class Edge:
    key: str
    knots: list
    transfer: bool
    samples: list = field(default_factory=list)
    recorded: bool = False

    @property
    def preserve(self):
        return self.recorded

    def rebuild(self):
        self.samples = [section(a, b) for a, b in pairwise(self.knots)]

    @property
    def points(self):
        return [self.knots[0].point()] + [
            p for part in self.samples for _, p in part[1:]
        ]

    def insert(self, i, t, y):
        a, b = self.knots[i : i + 2]
        if a.right == (0, 0) and b.left == (0, 0):
            p = mix(a.point(), b.point(), t)
            scale = min(t, 1 - t) * 0.42
            dx, dz = (b.x - a.x) * scale, (b.z - a.z) * scale
            knot = Knot(p.x, y, p.z, (-dx, -dz), (dx, dz))
        else:
            u, j, p, k, w = split(a, b, t)
            a.right = (u.x - a.x, u.z - a.z)
            b.left = (w.x - b.x, w.z - b.z)
            knot = Knot(p.x, y, p.z, (j.x - p.x, j.z - p.z), (k.x - p.x, k.z - p.z))
        self.knots.insert(i + 1, knot)
        self.rebuild()
        return knot


class Shape:
    def __init__(
        self, world, pet, mode, stops, transfers, *, start=None, recording=None, bind_data=None
    ):
        self.start = start
        self.file = None if recording else filename(world, pet, mode)
        self.movable_stops = mode != "chests"
        self.originals = {}
        self.generated_lines = set()
        self.recorded = False
        if recording:
            tracks, document = recording
            self.recorded = document["schema"] == 2
            for line, track in tracks.items():
                # Reduce each F7 interval separately. Never simplify across a stop.
                if getattr(track, "generated", False):
                    self.generated_lines.add(line)
                    points = track.points
                else:
                    points = simplify(track.points)
                self.originals[line] = points
        self.world = world
        self.system = recording is None and mode in (0, 3)
        self.history = []
        self.active = None
        self.error = ""
        self.source = (stops, transfers)
        # The raw F7 marker is the reset target, never the catalogue reference.
        self.catalogue = {s.line: XYZ(s.x, s.y, s.z) for s in stops if s.y is not None}
        try:
            if recording:
                self.data = document.get("edits", {})
            else:
                self.data = (
                    json.loads(self.file.read_text("utf8"))
                    if self.file.is_file()
                    else {}
                )
            if bind_data is not None:
                self.data = bind_data(self.data, stops)
            self.build(self.data)
            self.validate()
        except (
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
            OverflowError,
            OSError,
        ) as exc:
            self.error = f"路径修改无法读取 · {exc}"
            self.data = {}
            self.build({})
        self.saved_geometry = self.geometry()

    def geometry(self):
        # The selection, undo history and sampled points are not saved edits.
        return tuple(
            (e.key, tuple(k.geometry() for k in e.knots[1:])) for e in self.edges
        )

    def modified(self):
        return self.geometry() != self.saved_geometry

    def can_save(self):
        if self.error or not self.modified():
            return False
        try:
            self.validate()
        except ValueError:
            return False
        return True

    def build(self, data):
        self.edges = []
        self.base = {}
        self.defaults = {}
        self.high_exits = set()
        self.selection = set()
        heights, curves = data.get("heights", {}), data.get("curves", {})
        anchors = data.get("anchors", {})
        # An older hand-edited file was drawn against straight defaults.
        # Keep that exact baseline, even for the parts it didn't serialize.
        self.automatic = self.system and (
            data.get("air_routes") == terrain_routes.VERSION or not (heights or curves or anchors)
        )
        generate = self.automatic and not terrain_routes.DISABLED.is_file()
        prev = None
        if self.start is not None:
            p = self.start
            prev = Knot(p.x, p.y, p.z, warp=True)
        stops, transfers = self.source
        for s in stops:
            original = self.originals.get(s.line)
            default = original[-1] if original else s
            if generate:
                default = terrain_routes.landing(self.world, s)
            self.base[s.line] = (default.x, default.y, default.z, (0, 0), (0, 0))
            x, z, left, right = anchors.get(
                str(s.line), (default.x, default.z, (0, 0), (0, 0))
            )
            end = Knot(
                x,
                heights.get(str(s.line), default.y),
                z,
                tuple(left),
                tuple(right),
                line=s.line,
            )
            node = transfers.get(s.line)
            if node:
                p = original[0] if original else node
                prev = Knot(p.x, p.y, p.z, warp=True)
            origin = f"n{node if original else node.id}" if node else f"s{prev.line}"
            if not node and prev.warp:
                origin = f"s{getattr(self.start, 'line', 0)}"
            key = f"{origin}-{s.line}"
            if not self.edges and node and not self.movable_stops:
                # Retain the handles of a chest start rebound to its landing.
                layout = data.get("chest_layout") or {}
                legacy = f"s0-{s.line}"
                if (layout.get("start") is not None and layout.get("stops")
                        and layout["stops"][0][0] == s.line and legacy in curves):
                    curves.setdefault(key, curves.pop(legacy))
            defaults = []
            if original:
                # Legacy recordings can resume at a separate point after combat.
                skip = node or self.base[prev.line][:3] == (
                    original[0].x,
                    original[0].y,
                    original[0].z,
                )
                defaults = [
                    (p.x, p.y, p.z, (0, 0), (0, 0))
                    for p in original[int(bool(skip)) : -1]
                ]
            elif generate:
                a = self.catalogue.get(prev.line, prev)
                defaults = [
                    (p.x, p.y, p.z, (0, 0), (0, 0))
                    for p in terrain_routes.points(self.world, a, s)
                ]
            self.defaults[key] = defaults
            vertices = [
                Knot(x, y, z, tuple(l), tuple(r))
                for x, y, z, l, r in curves.get(key, defaults)
            ]
            edge = Edge(
                key, [prev, *vertices, end], bool(node), recorded=self.recorded
            )
            edge.rebuild()
            self.edges.append(edge)
            if (generate or s.line in self.generated_lines) and terrain_routes.high_exit(edge.knots):
                self.high_exits.add(s.line)
            prev = end
        self.active = None

    @property
    def awaiting_terrain(self):
        if not self.high_exits:
            return set()
        return {e.knots[-1].line for e in self.edges
                if e.knots[-1].line in self.high_exits and not self.changed(e)}

    def validate(self):
        _, cx, cz, size = MAPS[self.world]
        for edge in self.edges:
            for knot in edge.knots:
                if (
                    len(knot.left) != 2
                    or len(knot.right) != 2
                    or not -10000 <= knot.y <= 10000
                    or not all(
                        math.isfinite(n) and abs(n) <= size
                        for n in (*knot.left, *knot.right)
                    )
                ):
                    raise ValueError("顶点或高度无效")
            if (len(edge.knots) > 2 or self.changed(edge)) and any(
                not (abs(p.x - cx) <= size / 2 and abs(p.z - cz) <= size / 2)
                for p in edge.points
            ):
                raise ValueError("曲线超出地图范围，请调整顶点或手柄")

    def changed(self, edge):
        return [k.geometry() for k in edge.knots[1:-1]] != self.defaults[
            edge.key
        ] or any(
            k.line is not None and k.geometry() != self.base[k.line]
            for k in (edge.knots[0], edge.knots[-1])
        )

    def select(self, knots, active=None):
        self.selection = set(knots)
        self.active = active if active in self.selection else next(iter(knots), None)

    def original_position(self, knot):
        if self.movable_stops and knot and knot.line is not None:
            origin = self.catalogue.get(knot.line)
            if origin and origin.distance(knot) > 0.001:
                return origin
        return None

    def draft(self):
        return deepcopy(self)

    def checkpoint(self):
        # Sampled polylines are derived and can dwarf the anchor list.
        self.history.append(
            deepcopy(
                (
                    [
                        Edge(e.key, e.knots, e.transfer, recorded=e.recorded)
                        for e in self.edges
                    ],
                    self.active,
                    self.selection,
                )
            )
        )
        self.history = self.history[-50:]

    def undo(self):
        if self.history:
            self.edges, self.active, self.selection = self.history.pop()
            for edge in self.edges:
                edge.rebuild()

    def reset(self):
        if not any(self.changed(edge) for edge in self.edges):
            return
        self.checkpoint()
        self.build({})

    def update(self, moved=None):
        moved = moved or {self.active}
        for e in self.edges:
            if not moved.isdisjoint(e.knots):
                e.rebuild()

    def delete(self):
        selected = {k for k in self.selection if k.vertex}
        if not selected:
            return
        self.checkpoint()
        for edge in self.edges:
            if not selected.isdisjoint(edge.knots[1:-1]):
                edge.knots = [k for k in edge.knots if k not in selected]
                edge.rebuild()
        self.select([])

    def edits(self, *, current_only=False):
        self.validate()
        if self.error:
            raise ValueError(self.error)
        data = {} if current_only else deepcopy(self.data)
        if self.automatic and not current_only:
            data["air_routes"] = terrain_routes.VERSION
        heights = data.setdefault("heights", {})
        anchors = data.setdefault("anchors", {})
        curves = data.setdefault("curves", {})
        for e in self.edges:
            k = e.knots[-1]
            x, y, z, left, right = self.base[k.line]
            if current_only and self.system:
                pin = self.catalogue[k.line]
                x, y, z = pin.x, pin.y, pin.z
            if (k.x, k.z, k.left, k.right) == (x, z, left, right):
                anchors.pop(str(k.line), None)
            else:
                anchors[str(k.line)] = [k.x, k.z, k.left, k.right]
            if k.y == y:
                heights.pop(str(k.line), None)
            else:
                heights[str(k.line)] = k.y
            vertices = [v.geometry() for v in e.knots[1:-1]]
            # Freeze the knots beside a moved station. A later background
            # survey of another route sharing the pair must not alter them.
            explicit = self.automatic and self.changed(e)
            if vertices == self.defaults[e.key] and not (self.system and vertices and (current_only or explicit)):
                curves.pop(e.key, None)
            else:
                curves[e.key] = vertices
        return data

    def save(self, library=None):
        data = self.edits()
        if self.originals:
            record = library.records[library.selected]
            document = dict(record["data"], edits=data)
            library.save(record["name"], document, library.selected)
        else:
            self.file.parent.mkdir(exist_ok=True, parents=True)
            tmp = self.file.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(data, allow_nan=False, separators=(",", ":")), "utf8"
            )
            tmp.replace(self.file)
        self.data = data
        self.saved_geometry = self.geometry()
        self.history.clear()
