"""World-space route exchange. Coordinates and plain-text labels for Unity."""

import math
import os
import time
from contextlib import suppress
from tempfile import NamedTemporaryFile

from following import XYZ, mix, project, simplify
from region_bosses import boss_for
from userdata import DATA

FOLDER = DATA / "routes"
SETTING = FOLDER / "preview-enabled"
LIVE = FOLDER / "navigation.route"
TARGET = FOLDER / "navigation.target"
CONTROL = FOLDER / "preview.status"
GEOMETRY = FOLDER / "preview.route"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf8", dir=path.parent, delete=False, newline="\n") as tmp:
        tmp.write(text)
    try:
        os.replace(tmp.name, path)
    finally:
        with suppress(OSError):
            os.unlink(tmp.name)


def reset_navigation():
    for file in (TARGET, LIVE):
        with suppress(OSError):
            file.unlink(missing_ok=True)


def xyz(point):
    if not all(math.isfinite(v) for v in (point.x, point.y, point.z)):
        raise ValueError("路径坐标无效")
    return f"{point.x:.3f} {point.y:.3f} {point.z:.3f}"


def point_label(spot, number):
    boss = boss_for(spot) if spot.pet else None
    name = boss.name if boss else spot.title
    return " ".join(name.split()) + str(number)


def chest_vertices(track):
    if not track:
        return []
    if hasattr(track, "knots"):
        return track.knots[1:-1]
    return simplify(track.points)[1:-1]


def geometry(world, route, transfers, shape=None, tracks=None, detours=None, *, chest_chart=None):
    """Use the chart's samples for lines, and its knots, never curve samples, for labels."""
    stops = [p for p in route if hasattr(p, "line")]
    edges = {}
    if shape:
        active = (shape.execution_edges() if hasattr(shape, "execution_edges")
                  and not getattr(chest_chart, "editing", False) else shape.edges)
        edges = {e.knots[-1].line: e for e in active}
    rows, markers = [], {}
    previous = getattr(chest_chart, "route_start", None)
    bends = []
    index = 0
    for item in route:
        if not hasattr(item, "line"):
            bends.append(item)
            continue
        index += 1
        line = item.line
        node = transfers.get(line)
        track = (tracks or {}).get(line)
        edge = edges.get(line)
        if hasattr(track, "knots") and not shape:
            edge = track
        source = node or previous
        dashed = bool(node)
        if edge:
            points = edge.points
            vertices = [k for k in edge.knots[1:-1] if k.vertex]
            dashed = edge.transfer
        elif track:
            points = track.points
            vertices = chest_vertices(track) if chest_chart else points[1:-1]
            dashed = False
        else:
            if bends and source:
                # Older hand-drawn paths only store XZ; match sweep.resolve's heights.
                bends = [
                    XYZ(p.x, source.y + (item.y - source.y) * j / (len(bends) + 1), p.z)
                    for j, p in enumerate(bends, 1)
                ]
            points = ([source] if source else []) + bends + [item]
            vertices = bends
        rows.append(f"G {line}")
        if detours and line in detours:
            points = detours[line]
            dashed = bool(node)
        elif track and not edge and node:
            rows.extend(("L 1", "P " + xyz(node), "P " + xyz(points[0])))
        if not points:
            continue
        rows.append(f"L {int(dashed)}")
        rows.extend("P " + xyz(p) for p in points)
        if node or index == 1:
            origin = node if node and track and not edge and not detours else points[0]
            rows.append(f"M {line}:0 B {xyz(origin)} 起点")
        markers[line] = list(vertices)
        for j, point in enumerate(vertices, 1):
            rows.append(f"M {line}:{j} O {xyz(point)} 顶点")
        last = index == len(stops) or stops[index].line in transfers
        color = "R" if last else "O"
        if chest_chart:
            label = point_label(item, chest_chart.chest_numbers[line])
            if line in chest_chart.ignored:
                color = "D"
                label += "(已领取)"
        else:
            label = point_label(item, index)
        rows.append(f"M {line}:end {color} {xyz(points[-1])} {label}")
        previous, bends = points[-1], []
    return (str(world) + "\n" + "\n".join(rows) if rows else ""), markers


class Navigation:
    """Worker-side hints, advanced by the same path cursor as the flight controller."""

    def __init__(self, log, world, route, origins, shape, tracks, *, samples=None,
                 include_boss=True):
        import safe_route
        import sweep

        self.markers = {}
        self.current = None
        try:
            detours = None
            if tracks and not shape:
                # Keep edited knots exactly. Only raw sections need simplification.
                shape = sweep.recording_shape(
                    route, tracks, [getattr(origins.get(p.line), "id", None) for p in route],
                    {"schema": 2},
                )
                shape.edges = [
                    tracks[e.knots[-1].line] if hasattr(tracks[e.knots[-1].line], "knots") else e
                    for e in shape.edges
                ]
            if samples:
                detours = {
                    stop.line: safe_route.guide(
                        samples[stop.line], world, stop.pet if include_boss else None
                    )
                    for stop in route
                }
            text, self.markers = geometry(world, route, origins, shape, tracks, detours)
            write(LIVE, text)
        except Exception as exc:
            self.markers = {}
            log(f"游戏内路线预览不可用 · {exc}")

    @classmethod
    def for_chest(cls, ident, track):
        # The page owns the two-map preview. Only publish the exact live cursor.
        nav = cls.__new__(cls)
        nav.current = None
        nav.markers = {ident: chest_vertices(track)}
        nav.begin(ident)
        return nav

    def select(self, key):
        if self.markers and self.current != key:
            with suppress(OSError):
                write(TARGET, key)
                self.current = key

    def begin(self, line, *, passed_bends=False):
        self.line = line
        self.vertices = [] if passed_bends else self.markers.get(line, [])
        self.path = None
        self.index = 0
        self.select(f"{line}:1" if self.vertices else f"{line}:end")

    def advance(self, path, s):
        if self.index >= len(self.vertices):
            return
        if path is not self.path:
            self.path = path
            self.marks = []
            # Simplification can remove a knot, so project it onto the flight
            # segments in route order instead of waiting for an exact sample.
            i = 0
            for v in self.vertices[self.index:]:
                best, mark = math.inf, path.length
                for j in range(i, len(path.points) - 1):
                    a, b = path.points[j:j + 2]
                    t = project(a, b, v, cruise=path.cruise)
                    p = mix(a, b, t)
                    distance = p.flat(v) if path.cruise else p.distance(v)
                    if distance < best:
                        best, i = distance, j
                        mark = path.marks[j] + t * (path.marks[j + 1] - path.marks[j])
                    if distance < 0.05:
                        break
                self.marks.append(max(mark, self.marks[-1] if self.marks else 0))
            self.offset = self.index
        # Strict paths only advance past a vertex once its height is satisfied.
        lead = 0 if path.strict else 1.5
        while self.index < len(self.vertices) and s + lead >= self.marks[self.index - self.offset]:
            self.index += 1
        self.select(f"{self.line}:{self.index + 1}" if self.index < len(self.vertices) else f"{self.line}:end")


def schedule_geometry(chart):
    """Use the overview's segment boundaries, including split landing curves."""
    if not chart.links:
        return "", {}
    rows = [str(chart.world)]
    targets = {}
    # Like the chart, anchor labels to editable endpoints, not spawn coordinates.
    anchors = {edge.knots[-1].line: edge.knots[-1] for edge in chart.shape.edges}

    def segment(points, dashed, mixed):
        rows.append(f"L {int(bool(dashed)) + 2 * int(bool(mixed))}")
        rows.extend("P " + xyz(p) for p in points)

    draft = getattr(chart, "editing", False)
    if draft:
        rows.append("G draft")
        colors = {edge.key: link.mixed for edge, link in zip(chart.shape.edges, chart.links)}
        for a, b, edge, j in chart.shape.lines():
            samples = edge.samples[j] if edge else chart.shape.wire_curve(j).samples[0]
            segment((p for _, p in samples), a.warp or b.warp, colors[edge.key] if edge else chart.is_mixed)

    starts = set()
    for i, link in enumerate(chart.links):
        stop = link.stop
        key = f"s{i}"
        rows.append(f"G {key}")
        if not draft:
            for points, dashed in chart.leg_parts[i]:
                segment(points, dashed, link.mixed)
                if dashed and points:
                    origin = xyz(points[0])
                    if origin not in starts:
                        starts.add(origin)
                        rows.append(f"M {key}:0 B {origin} 起点")
        number = chart.chest_numbers.get(i + 1, chart.visit_numbers.get(i, i + 1))
        label = point_label(stop.point, number)
        anchor = anchors[i + 1]
        rows.append(f"M {key}:end {'P' if link.mixed else 'O'} {xyz(anchor)} {label}")
        targets.setdefault(str(getattr(stop.point, "line", stop.ident)), f"{key}:end")
    return "\n".join(rows), targets


class Publisher:
    """UI owns visibility and the heartbeat, including while the worker is idle."""

    def __init__(self):
        self.text = self.header = ""
        self.revision = self.last = 0
        self.close()

    def close(self):
        with suppress(OSError):
            CONTROL.unlink(missing_ok=True)
        self.header = ""

    def update(self, chart, running, *, chest=False):
        target = "-"
        if running and not chest:
            # Do not leak the selected catalogue entry into another task's
            # loading, skipped, pause or resume phases.
            text = LIVE.read_text("utf8") if LIVE.exists() else ""
            if text and TARGET.exists():
                target = TARGET.read_text("utf8") or "-"
        elif chart.trace and len(chart.trace) > 1:
            trace = chart.trace
            text = "\n".join([
                str(chart.world), "G trace", "L 0", *("P " + xyz(p) for p in trace),
                f"M trace:0 B {xyz(trace[0])} 起点", f"M trace:end R {xyz(trace[-1])} 终点",
            ])
        elif chest and hasattr(chart, "daily_legs") and (not chart.editing or hasattr(chart.shape, "active_paths")):
            # Use live IDs for the navigation cursor and stable map numbers for labels.
            from types import SimpleNamespace
            legs = chart.daily_legs
            text, _ = geometry(
                chart.world, [l.spot for l in legs],
                {l.spot.line: chart.nodes[l.node] for l in legs if l.node},
                detours={l.spot.line:l.recording.points for l in legs},
                chest_chart=SimpleNamespace(chest_numbers=chart.daily_numbers, ignored=set()),
            )
        else:
            text, _ = geometry(
                chart.world, chart.route, chart.transfers, chart.shape, chart.tracks,
                chart.detours if chart.showing_detours else None,
                chest_chart=chart if chest else None,
            )
        if chest and running and TARGET.exists():
            target = TARGET.read_text("utf8") or "-"
        self.publish(text, target)

    def update_schedule(self, data, running):
        text, targets = data
        target = "-"
        if running and TARGET.exists():
            target = targets.get(TARGET.read_text("utf8").partition(":")[0], "-")
        self.publish(text, target)

    def publish(self, text, target="-"):
        if not text:
            if self.header:
                self.close()
            return
        if self.text != text or not self.header:
            revision = time.time_ns()
            write(GEOMETRY, f"{revision}\n{text}\n")
            self.revision = revision
            self.text = text
        header = f"{self.revision} {target}"
        now = time.monotonic()
        if self.header != header or now - self.last >= 1:
            write(CONTROL, f"{header} {time.time_ns()}")
            self.header, self.last = header, now
