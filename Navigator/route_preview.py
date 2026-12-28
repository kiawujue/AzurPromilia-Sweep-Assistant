"""World-space route exchange. Coordinates and plain-text labels for Unity."""

import math
import os
import time
from contextlib import contextmanager, suppress
from tempfile import NamedTemporaryFile

import terrain_routes
from following import XYZ, mix, project, simplify
from region_bosses import boss_for
from userdata import DATA

FOLDER = DATA / "routes"
SETTING = FOLDER / "preview-enabled"
LIVE = FOLDER / "navigation.route"
TARGET = FOLDER / "navigation.target"
FLIGHT = FOLDER / "navigation.flight"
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
    for file in (TARGET, LIVE, FLIGHT):
        with suppress(OSError):
            file.unlink(missing_ok=True)


def xyz(point):
    if not all(math.isfinite(v) for v in (point.x, point.y, point.z)):
        raise ValueError("路径坐标无效")
    return f"{point.x:.3f} {point.y:.3f} {point.z:.3f}"


@contextmanager
def flight(spot, points):
    """Publish the actual checked prefix independently of the editable chart."""
    with suppress(OSError):
        write(FLIGHT, "\n".join([f"{spot.world} {spot.line}", *("P " + xyz(p) for p in points)]))
    try:
        yield
    finally:
        with suppress(OSError):
            FLIGHT.unlink(missing_ok=True)


def write_chest_path(spot, track, number):
    from types import SimpleNamespace

    line = spot.line
    chart = SimpleNamespace(chest_numbers={line: number}, ignored=set())
    body, _ = geometry(spot.world, [spot], {line: track.points[0]} if track.transfer else {},
                       tracks={line: track}, detours={line: track.points}, chest_chart=chart)
    write(FLIGHT, f"{spot.world} {line}\n" + body.partition("\n")[2])


def active_chest():
    """Only accept a complete worker leg whose cursor belongs to that leg."""
    try:
        header, body = FLIGHT.read_text("utf8").split("\n", 1)
        world, line = header.split()
        if not body.startswith(f"G {line}\n"):
            return None
        target = TARGET.read_text("utf8")
        if target.partition(":")[0] != line or f"\nM {target} " not in body:
            return None
        return int(world), body, target
    except (OSError, ValueError):
        return None


def chest_chart_leg(world):
    active = active_chest()
    if not active or active[0] != world:
        return None
    rows = active[1].splitlines()
    points = [XYZ(*map(float, row[2:].split())) for row in rows if row.startswith("P ")]
    if len(points) >= 2:
        return points, "L 1" in rows, "L 4" in rows


@contextmanager
def chest_detour(spot, track, number):
    """A new transfer replaces the original leg, including its labelled bends."""
    if track is None:
        yield
        return
    with suppress(OSError):
        write_chest_path(spot, track, number)
    try:
        yield
    finally:
        with suppress(OSError):
            FLIGHT.unlink(missing_ok=True)


def with_flight(text, target, targets=None):
    """Replace only the active group's lines. Leave pins and other legs intact."""
    if not text:
        return text, target
    try:
        head, points = FLIGHT.read_text("utf8").split("\n", 1)
        world, line = head.split()
    except (OSError, ValueError):
        return text, target
    if not text.startswith(world + "\n"):
        return text, target
    ident = f"{line}:end" if targets is None else targets.get(line)
    if not ident or f"\nG {ident.partition(':')[0]}\n" not in text:
        return text, target
    key = ident.partition(":")[0]
    if points.startswith(f"G {line}\n"):
        before, mark, tail = text.partition(f"\nG {key}\n")
        _, sep, rest = tail.partition("\nG ")
        body = points.partition("\n")[2].replace(f"M {line}:", f"M {key}:")
        active = target if target.startswith(f"{key}:") and f"M {target} " in body else ident
        return before + mark + body.rstrip() + sep + rest, active
    return replace_leg(text, key, points), ident


def replace_leg(text, key, points):
    before, mark, rows = text.partition(f"\nG {key}\n")
    if not mark:
        return text
    leg, sep, rest = rows.partition("\nG ")
    lines = leg.splitlines()
    style = next((row for row in lines if row.startswith("L ")), "L 0")
    new = "\n".join([style, points, *(row for row in lines if row.startswith("M "))])
    return before + mark + new + sep + rest


def point_label(spot, number):
    boss = boss_for(spot) if spot.pet else None
    name = boss.name if boss else spot.title
    return " ".join(name.split()) + str(number)


def chest_vertices(track):
    if not track:
        return []
    if getattr(track, "knots", ()):
        return track.knots[1:-1]
    if getattr(track, "preserve", False):
        # Daily flights already contain the selected bends and launch gates.
        return track.points[1:-1]
    return simplify(track.points)[1:-1]


def draft_lines(shape):
    """Only publish live connections, never the old line behind a cut or wire."""
    mixed = shape.mixed_knots()
    pending = getattr(shape, "unchecked", ())
    unavailable = getattr(shape, "awaiting_terrain", ())
    yield "G draft"
    for a, b, edge, i in shape.lines():
        if edge and edge.knots[-1].line in unavailable:
            continue
        samples = edge.samples[i] if edge else shape.wire_curve(i).samples[0]
        style = int(a.warp or b.warp) + 2 * int(a in mixed or b in mixed)
        yield f"L {4 if (a, b) in pending else style}"
        yield from ("P " + xyz(p) for _, p in samples)


def geometry(world, route, transfers, shape=None, tracks=None, detours=None, *, chest_chart=None, draft=False):
    """Use the chart's samples for lines, and its knots, never curve samples, for labels."""
    stops = [p for p in route if hasattr(p, "line")]
    edges = {}
    if shape:
        active = (shape.execution_edges() if hasattr(shape, "execution_edges")
                  and not getattr(chest_chart, "editing", False) else shape.edges)
        edges = {e.knots[-1].line: e for e in active}
    rows, markers = [], {}
    cruise = terrain_routes.cruise_paths(shape, detours) if not draft and not chest_chart else {}
    unavailable = getattr(shape, "awaiting_terrain", ())
    if draft:
        rows.extend(draft_lines(shape))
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
        if getattr(track, "knots", ()) and not shape:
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
        pending = (not draft and len(points) > 1
                   and (getattr(track, "pending_terrain", False) is True
                        or terrain_routes.awaiting_local(world, points[0], points[-1]))
                   and not (edge and shape and hasattr(shape, "changed") and shape.changed(edge)))
        if detours and line in detours:
            points = detours[line]
            dashed = bool(node)
        elif track and not edge and node:
            rows.extend(("L 1", "P " + xyz(node), "P " + xyz(points[0])))
        if line in cruise:
            points = cruise[line]
            vertices = [v for v in vertices if v.point().distance(points[0]) > 0.02
                        and v.point().distance(points[-1]) > 0.02]
        if not points:
            continue
        if line in unavailable:
            vertices = []
        elif not draft:
            rows.append("L 4" if pending else f"L {int(dashed)}")
            rows.extend("P " + xyz(p) for p in points)
        if node or index == 1:
            origin = node if node and track and not edge and not detours else points[0]
            rows.append(f"M {line}:0 B {xyz(origin)} 起点")
        markers[line] = list(vertices)
        gate = None if chest_chart else terrain_routes.walk_in(world, points)
        foot = None if chest_chart else terrain_routes.walk_out(world, points)
        labels = {}
        if gate is not None:
            labels[xyz(points[gate])] = "下骑点"
            labels[xyz(points[gate+1])] = "地面入口"
        if foot is not None:
            labels[xyz(points[foot])] = "上骑点"
        if gate is not None or foot is not None:
            for i in range(1,len(points)-1):
                if ((foot is not None and i < foot or gate is not None and i > gate+1)
                        and terrain_routes.ground_jump(*points[i-1:i+2])):
                    labels[xyz(points[i])] = "二段跳"
        for j, point in enumerate(vertices, 1):
            label = labels.get(xyz(point), "顶点")
            rows.append(f"M {line}:{j} O {xyz(point)} {label}")
        last = index == len(stops) or stops[index].line in transfers
        color = "R" if last else "O"
        if chest_chart:
            label = point_label(item, chest_chart.chest_numbers[line])
            if line in chest_chart.ignored:
                color = "D"
                label += "(已领取)"
        else:
            label = point_label(item, index)
        if line in unavailable or pending:
            label += "（待复查）"
        rows.append(f"M {line}:end {color} {xyz(points[-1])} {label}")
        previous, bends = points[-1], []
    return (str(world) + "\n" + "\n".join(rows) if rows else ""), markers


class Navigation:
    """Worker-side hints, advanced by the same path cursor as the flight controller."""

    chest = None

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
    def for_chest(cls, ident, track, *, spot=None, number=None, transfer=False):
        nav = cls.__new__(cls)
        nav.current = None
        if spot is not None:
            nav.chest = spot, number, transfer, getattr(track, "pending_terrain", False)
        nav.markers = {ident: chest_vertices(track)}
        nav.begin(ident)
        return nav

    def bind_chest_path(self, path):
        """Use the final controller points, including any joined or replaced legs."""
        if not self.chest or self.path is path:
            return
        from safe_route import Flight

        spot, number, transfer, pending = self.chest
        track = Flight(path.points, transfer, pending_terrain=pending)
        self.vertices = self.markers[self.line] = path.points[1:-1]
        self.path = path
        self.index = 0
        with suppress(OSError):
            write_chest_path(spot, track, number)
        self.select(f"{self.line}:1" if self.vertices else f"{self.line}:end")

    def select(self, key):
        if key == "-" and self.chest and self.path is not None:
            with suppress(OSError):
                FLIGHT.unlink(missing_ok=True)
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
        if self.chest:
            self.bind_chest_path(path)
            # The controller already resolved which edge is next. Projecting
            # the original recording again is ambiguous at repeated vertices.
            self.index = path.segment(s)
            self.select(f"{self.line}:{self.index + 1}" if self.index < len(self.vertices) else f"{self.line}:end")
            return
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

    def segment(points, dashed, mixed, pending):
        rows.append("L 4" if pending else f"L {int(bool(dashed)) + 2 * int(bool(mixed))}")
        rows.extend("P " + xyz(p) for p in points)

    mixed = chart.shape.mixed_knots()
    draft = getattr(chart, "editing", False)
    if draft:
        rows.extend(draft_lines(chart.shape))

    starts = set()
    unavailable = getattr(chart.shape, "awaiting_terrain", ())
    for i, link in enumerate(chart.links):
        stop = link.stop
        key = f"s{i}"
        is_mixed = anchors[i + 1] in mixed
        pending = (not draft and getattr(link, "generated", False) and len(link.points) > 1
                   and terrain_routes.awaiting_local(chart.world, link.points[0], link.points[-1])
                   and not chart.shape.changed(chart.shape.edges[i]))
        rows.append(f"G {key}")
        if not draft and i + 1 not in unavailable:
            for points, dashed in chart.leg_parts[i]:
                segment(points, dashed, is_mixed, pending)
                if dashed and points:
                    origin = xyz(points[0])
                    if origin not in starts:
                        starts.add(origin)
                        rows.append(f"M {key}:0 B {origin} 起点")
        number = chart.chest_numbers.get(i + 1, chart.visit_numbers.get(i, i + 1))
        label = point_label(stop.point, number)
        if i + 1 in unavailable or pending:
            label += "（待复查）"
        anchor = anchors[i + 1]
        rows.append(f"M {key}:end {'P' if is_mixed else 'O'} {xyz(anchor)} {label}")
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
        if running and self.publish_chest():
            return
        target = "-"
        if running and not chest:
            # Do not leak the selected catalogue entry into another task's
            # loading, skipped, pause or resume phases.
            text = LIVE.read_text("utf8") if LIVE.exists() else ""
            if text and TARGET.exists():
                target = TARGET.read_text("utf8") or "-"
            text, target = with_flight(text, target)
        elif chart.trace and len(chart.trace) > 1:
            trace = chart.trace
            text = "\n".join([
                str(chart.world), "G trace", "L 0", *("P " + xyz(p) for p in trace),
                f"M trace:0 B {xyz(trace[0])} 起点", f"M trace:end R {xyz(trace[-1])} 终点",
            ])
        elif chest and hasattr(chart, "daily_legs") and not chart.editing:
            # Use live IDs for the navigation cursor and stable map numbers for labels.
            from types import SimpleNamespace
            legs = chart.daily_legs
            text, _ = geometry(
                chart.world, [l.spot for l in legs],
                {l.spot.line: chart.nodes[l.node] for l in legs if l.node},
                tracks={l.spot.line: l.recording for l in legs},
                detours={l.spot.line:l.recording.points for l in legs},
                chest_chart=SimpleNamespace(chest_numbers=chart.daily_numbers, ignored=set()),
            )
        else:
            text, _ = geometry(
                chart.world, chart.route, chart.transfers, chart.shape, chart.tracks,
                chart.detours if chart.showing_detours else None,
                chest_chart=chart if chest else None,
                draft=chart.editing and hasattr(chart.shape, "lines"),
            )
        if chest and running:
            if TARGET.exists():
                target = TARGET.read_text("utf8") or "-"
            text, target = with_flight(text, target)
        self.publish(text, target)

    def publish_chest(self):
        # The page can change its itinerary as soon as a chest disappears.
        # During execution draw only the path owned by the current worker.
        active = active_chest()
        if not active:
            return False
        world, body, target = active
        self.publish(f"{world}\n{body}", target)
        return True

    def update_schedule(self, data, running):
        if running and self.publish_chest():
            return
        text, targets = data
        target = "-"
        if running and TARGET.exists():
            target = targets.get(TARGET.read_text("utf8").partition(":")[0], "-")
        if running:
            text, target = with_flight(text, target, targets)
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
