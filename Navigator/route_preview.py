"""World-space route exchange. Coordinates and plain-text labels for Unity."""

import math
import os
import time
from contextlib import contextmanager, suppress
from tempfile import NamedTemporaryFile
from uuid import uuid4

import terrain_routes
from following import XYZ, mix, project, simplify
from region_bosses import boss_for
from userdata import DATA

FOLDER = DATA / "routes"
SETTING = FOLDER / "preview-enabled"
LIVE = FOLDER / "navigation.route"
TARGET = FOLDER / "navigation.target"
FLIGHT = FOLDER / "navigation.flight"
PLAN = FOLDER / "navigation.plan"
COMPARISON = FOLDER / "navigation.compare"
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


@contextmanager
def mount_check(frame):
    """One short-lived request for the hero about to press Space."""
    path = FOLDER / "mount.request"
    token = uuid4().hex
    data = f"{token} {frame.world} {frame.current} {frame.motion_ms}"
    write(path, data)
    try:
        yield token
    finally:
        with suppress(OSError):
            if path.read_text("utf8") == data:
                path.unlink(missing_ok=True)


def reset_navigation():
    for file in (TARGET, LIVE, FLIGHT, PLAN, COMPARISON):
        with suppress(OSError):
            file.unlink(missing_ok=True)


def clear_plan():
    with suppress(OSError):
        PLAN.unlink(missing_ok=True)


def publish_plan(world, lines):
    """Temporary worker-to-UI snapshot. Corrections use FLIGHT exclusively."""
    with suppress(OSError):
        write(PLAN, "\n".join([str(world), *(f"{key} " + "|".join(xyz(p) for p in pts)
                                              for key, pts in lines.items())]))


def with_plan(text, targets=None):
    if not text:
        return text
    try:
        world, *lines = PLAN.read_text("utf8").splitlines()
    except (OSError, ValueError):
        return text
    if not text.startswith(world + "\n"):
        return text
    for row in lines:
        line, _, values = row.partition(" ")
        key = line if targets is None else targets.get(line, "").partition(":")[0]
        if not key or not values:
            continue
        before, mark, rest = text.partition(f"\nG {key}\n")
        group, sep, tail = rest.partition("\nG ")
        if not mark or not group.startswith("L 4\n"):
            continue
        labels = [r for r in group.splitlines() if r.startswith("M ")]
        coords = values.split("|")
        if len(coords) < 2:
            continue
        body = "\n".join(["L 4", *("P " + p for p in coords), *labels])
        text = before + mark + body + sep + tail
    return text


def xyz(point):
    if not all(math.isfinite(v) for v in (point.x, point.y, point.z)):
        raise ValueError("路径坐标无效")
    return f"{point.x:.3f} {point.y:.3f} {point.z:.3f}"


def comparison_geometry(world, flown, original=(), *, blocked=False, original_hit=False):
    """Same endpoints only. Red is reserved for an observed direct hit."""
    if len(flown)<2:
        return ""
    rows = [str(world), "G compare"]
    def line(style, points):
        rows.append(f"L {style}")
        rows.extend("P " + xyz(p) for p in points)
    def label(key, color, p, name):
        rows.append(f"M compare:{key} {color} {xyz(p)} {name}")
    def length(points):
        return sum(a.distance(b) for a,b in zip(points,points[1:]))
    a,b = flown[0],flown[-1]
    if len(flown)>2 and blocked:
        line(7,(a,b))
        label("hit","R",mix(a,b,.48),f"直线受阻 {a.distance(b):.1f} m")
    if (len(original)>2 and a.distance(original[0])<.02 and b.distance(original[-1])<.02
            and (len(original)!=len(flown) or any(p.distance(q)>.05 for p,q in zip(original,flown)))):
        line(5,original)
        label("base","B",original[len(original)//2],
              f"候选{'受阻' if original_hit else ''} {length(original):.1f} m")
    line(6,flown)
    if len(flown)>2:
        label("turn","G",flown[1],"绕行")
    label("end","G",b,f"已验通 {length(flown):.1f} m")
    return "\n".join(rows)


@contextmanager
def comparison(world, flown, original=(), *, blocked=False):
    text = comparison_geometry(world,flown,original,blocked=blocked)
    with suppress(OSError):
        write(COMPARISON,text)
    try:
        yield
    finally:
        with suppress(OSError):
            if COMPARISON.read_text("utf8")==text:
                COMPARISON.unlink()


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


def ground_geometry(line, path, floor, label="奇波地面落点"):
    """Only a verified spawn floor owns the landing label, even during a detour."""
    points = path.points
    complete = floor is not None and points[-1].distance(floor) <= .10
    drop = (complete and len(points)>2 and points[-2].flat(floor)<=3.
            and points[-2].y>floor.y+.3)
    rows = [f"G {line}", "L 0"]
    rows.extend("P " + xyz(p) for p in (points[:-1] if drop else points))
    if drop:
        rows.extend(("L 1", "P " + xyz(points[-2]), "P " + xyz(floor)))
    rows.append(f"M {line}:0 B {xyz(points[0])} 起点")
    for i, p in enumerate(points[1:-1], 1):
        rows.append(f"M {line}:{i} P {xyz(p)} {i}")
    if not complete:
        rows.append(f"M {line}:via P {xyz(points[-1])} 途经点")
        if floor is not None and (getattr(path, "partial", False)
                                  or points[-1].flat(floor) <= 3 and points[-1].y > floor.y):
            rows.extend(("L 4", "P " + xyz(points[-1]), "P " + xyz(floor)))
    if floor is not None:
        rows.append(f"M {line}:end O {xyz(floor)} {label}")
    return "\n".join(rows)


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
    body, _, guide = active[1].partition("\nL 4\n")
    rows = body.splitlines()
    points = [XYZ(*map(float, row[2:].split())) for row in rows if row.startswith("P ")]
    pending = [XYZ(*map(float, row[2:].split())) for row in guide.splitlines() if row.startswith("P ")]
    if len(points) >= 2:
        leg = points, "L 1" in rows, False
        return (*leg, pending) if len(pending)>=2 else leg
    if len(pending)>=2:
        return pending, False, True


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
        world, line, *mode = head.split()
        if mode and mode != ["ground"]:
            return text, target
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
        if mode and f"M {active} " not in body:
            active = f"{key}:via"
        return before + mark + body.rstrip() + sep + rest, active
    return replace_leg(text, key, points), ident


def replace_leg(text, key, points):
    before, mark, rows = text.partition(f"\nG {key}\n")
    if not mark:
        return text
    leg, sep, rest = rows.partition("\nG ")
    lines = leg.splitlines()
    style = next((row for row in lines if row.startswith("L ")), "L 0")
    if style == "L 4":
        style = "L 0"  # The controller has now swept this section.
    new = "\n".join([style, points, *(row for row in lines if row.startswith("M "))])
    return before + mark + new + sep + rest


def is_chest(spot):
    return getattr(spot, "kind", "") in ("ChestSilver", "ChestEnemies", "EggPlain", "EggElement", "EggRare", "EggSpecial")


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
    mixed, _ = shape.mixed_segments()
    pending = getattr(shape, "unchecked", ())
    unavailable = getattr(shape, "awaiting_terrain", ())
    yield "G draft"
    for a, b, edge, i in shape.lines():
        if edge and edge.knots[-1].line in unavailable:
            continue
        samples = edge.samples[i] if edge else shape.wire_curve(i).samples[0]
        style = int(a.warp or b.warp) + 2 * int(frozenset((a, b)) in mixed)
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
        baseline = (not draft and len(points)>1 and terrain_routes.catalog(world).get("direct_baselines")
                    and (getattr(track,"pending_terrain",False) is True or
                         (shape and getattr(shape,"automatic",False) and edge and not shape.changed(edge)
                          and not terrain_routes.verified(world,points[0],points[-1]))))
        if line in unavailable or baseline:
            vertices = []
            if baseline and line not in unavailable:
                rows.extend(("L 4", "P " + xyz(points[0]), "P " + xyz(points[-1])))
        elif not draft:
            rows.append("L 4" if pending else f"L {int(dashed)}")
            rows.extend("P " + xyz(p) for p in points)
        if node or index == 1:
            origin = node if node and track and not edge and not detours else points[0]
            rows.append(f"M {line}:0 B {xyz(origin)} 起点")
        markers[line] = list(vertices)
        gate = terrain_routes.walk_in(world, points)
        foot = terrain_routes.walk_out(world, points)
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
            label = point_label(item, chest_chart.chest_numbers.get(line, ""))
            if line in chest_chart.ignored:
                color = "D"
                label += "(已领取)"
        else:
            label = point_label(item, index)
        if getattr(item, "pet", 0) and not chest_chart:
            color = "K"
        elif chest_chart and is_chest(item) and line not in chest_chart.ignored:
            color = "H"
        elif baseline and chest_chart and line not in unavailable:
            label += "（参考线·待检测）"
        elif line in unavailable or pending:
            label += "（待复查）"
        anchor = item if color in ("K", "H") and item.y is not None else points[-1]
        rows.append(f"M {line}:end {color} {xyz(anchor)} {label}")
        previous, bends = points[-1], []
    return (str(world) + "\n" + "\n".join(rows) if rows else ""), markers


class Navigation:
    """Worker-side hints, advanced by the same path cursor as the flight controller."""

    chest = None
    pin = None
    last_floor = None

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
    def for_station(cls, line):
        """Publish a mixed stop's actual flight without replacing the parent itinerary."""
        nav = cls.__new__(cls)
        nav.current = None
        nav.markers = {line: []}
        nav.begin(line)
        return nav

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
        track = Flight(path.points, transfer, pending_terrain=pending and not getattr(path,"surveyed",False))
        self.vertices = self.markers[self.line] = path.points[1:-1]
        self.path = path
        self.index = 0
        with suppress(OSError):
            if getattr(path,"partial",False):
                body = ground_geometry(self.line,path,spot,point_label(spot,number)+"（待续算）")
                write(FLIGHT,f"{spot.world} {self.line}\n"+body)
            else:
                write_chest_path(spot, track, number)
        self.select_chest_target()

    def select_chest_target(self):
        end = "via" if getattr(self.path,"partial",False) else "end"
        self.select(f"{self.line}:{self.index+1 if self.index<len(self.vertices) else end}")

    def select(self, key):
        if key == "-" and (self.chest or self.pin):
            if self.path is not None:
                with suppress(OSError):
                    FLIGHT.unlink(missing_ok=True)
            self.pin = self.last_floor = None
        if self.markers and self.current != key:
            with suppress(OSError):
                write(TARGET, key)
                self.current = key

    def begin(self, line, *, passed_bends=False):
        if self.pin:
            self.select("-")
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
            self.select_chest_target()
            return
        if self.pin:
            floor = self.pin.point if self.pin.confirmed else None
            if self.path is not path or self.last_floor != floor:
                body = ground_geometry(self.line, path, floor)
                if floor is None and getattr(path, "partial", False) and self.pin.station.y is not None:
                    body += "\nL 4\nP " + xyz(path.end) + "\nP " + xyz(self.pin.station)
                with suppress(OSError):
                    write(FLIGHT, f"{self.pin.station.world} {self.line} ground\n" + body)
                    self.last_floor, self.path = floor, path
            i = path.segment(s) + 1
            end = "end" if floor and path.end.distance(floor) <= .10 else "via"
            self.select(f"{self.line}:{i if i<len(path.points)-1 else end}")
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


def nearby_zones(text, spots):
    """Attach only idle landing guides, using the same dimensions as the worker."""
    if not text:
        return text
    from fixed_sweep import landing_row
    zones = {}
    for spot in spots:
        if getattr(spot, "y", None) is None:
            continue
        pickup = is_chest(spot) and spot.kind != "ChestSilver"
        if pickup or getattr(spot, "pet", 0) or getattr(spot, "kind", "") in ("精英BOSS", "普通BOSS", "日常BOSS"):
            zones[landing_row(spot, engage=not pickup)] = None
    return text + "\nG nearby\n" + "\n".join(zones) if zones else text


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
        if is_mixed:
            rows.append("Q mixed")
        baseline = (not draft and getattr(link,"generated",False) and len(link.points)>1
                    and terrain_routes.catalog(chart.world).get("direct_baselines")
                    and not chart.shape.changed(chart.shape.edges[i])
                    and not terrain_routes.verified(chart.world,link.points[0],link.points[-1]))
        if not draft and i + 1 not in unavailable:
            for points, dashed in chart.leg_parts[i]:
                # Grey guides only describe the requested itinerary. Never
                # hand these points to the controller as a checked flight.
                segment(points, dashed, is_mixed, pending or baseline)
                if dashed and points:
                    origin = xyz(points[0])
                    if origin not in starts:
                        starts.add(origin)
                        rows.append(f"M {key}:0 B {origin} 起点")
        number = chart.chest_numbers.get(i + 1, chart.visit_numbers.get(i, i + 1))
        label = point_label(stop.point, number)
        kibo = stop.kind in ("奇波扫荡", "特殊奇波捕捉", "BOSS 扫荡")
        chest = is_chest(stop.point)
        if not kibo and not chest and (i + 1 in unavailable or pending):
            label += "（待复查）"
        anchor = stop.point if (chest or kibo) and stop.point.y is not None else anchors[i + 1]
        color = "K" if kibo else "H" if chest else "P" if is_mixed else "O"
        rows.append(f"M {key}:end {color} {xyz(anchor)} {label}")
        targets.setdefault(str(getattr(stop.point, "line", stop.ident)), f"{key}:end")
    return nearby_zones("\n".join(rows), (link.stop.point for link in chart.links)), targets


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

    def publish_fixed(self):
        # Maintain the heartbeat for the Lua fixed route while it is being
        # computed. Never fall back to the editor's polyline between MOVE frames.
        try:
            text = LIVE.read_text("utf8")
        except OSError:
            return False
        if text.splitlines()[1:2] != ["G fixed"]:
            return False
        self.publish(text, "fixed:end")
        return True

    def update(self, chart, running, *, chest=False):
        if running and self.publish_fixed():
            return
        if running and chest and getattr(chart, "egg_route", False) is True:
            self.publish(f"{chart.world}\nG idle\n")
            return
        if running and (not chest or not getattr(chart, "daily_legs", None)) and self.publish_chest():
            return
        target = "-"
        if running and not chest:
            # Do not leak the selected catalogue entry into another task's
            # loading, skipped, pause or resume phases.
            text = LIVE.read_text("utf8") if LIVE.exists() else ""
            if text and TARGET.exists():
                target = TARGET.read_text("utf8") or "-"
            text, target = with_flight(with_plan(text), target)
        elif chart.trace and len(chart.trace) > 1:
            trace = chart.trace
            text = "\n".join([
                str(chart.world), "G trace", "L 0", *("P " + xyz(p) for p in trace),
                f"M trace:0 B {xyz(trace[0])} 起点", f"M trace:end R {xyz(trace[-1])} 终点",
            ])
        elif chest and hasattr(chart, "daily_legs") and not chart.editing:
            # Use live IDs for the navigation cursor and the current visit order for labels.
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
        if not running and not getattr(chart, "editing", False) and isinstance(getattr(chart, "native_paths", None), dict):
            from sweep_network import decorate
            text = decorate(text, chart.native_paths)
        if not running:
            ignored = getattr(chart, "ignored", ()) if chest else ()
            text = nearby_zones(text, (p for p in getattr(chart, "route", ())
                                        if getattr(p, "line", None) not in ignored))
        if chest and running:
            if TARGET.exists():
                target = TARGET.read_text("utf8") or "-"
            text, target = with_flight(with_plan(text), target)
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

    def update_schedule(self, data, running, *, mixed=False):
        if running and self.publish_fixed():
            return
        text, targets = data
        if mixed and running:
            # No fixed request during teleport, handoff or path generation.
            # Keep the heartbeat and endpoints, never publish a draft chord.
            if text:
                from sweep_network import decorate
                text = decorate(text.partition("\nG nearby\n")[0], {}, native_only=True)
            self.publish(text)
            return
        if running and text:
            text = text.partition("\nG nearby\n")[0]
        if running and (not text or not targets or not TARGET.exists()
                        or TARGET.read_text("utf8").partition(":")[0] not in targets) and self.publish_chest():
            return
        target = "-"
        if running and TARGET.exists():
            target = targets.get(TARGET.read_text("utf8").partition(":")[0], "-")
        if running:
            text, target = with_flight(with_plan(text, targets), target, targets)
        self.publish(text, target)

    def publish(self, text, target="-"):
        if text and COMPARISON.is_file():
            with suppress(OSError):
                world,sep,extra = COMPARISON.read_text("utf8").partition("\n")
                if sep and text.startswith(world+"\n") and extra.startswith("G compare\n"):
                    text += "\n" + extra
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
