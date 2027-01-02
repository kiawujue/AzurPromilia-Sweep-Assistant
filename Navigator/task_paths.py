"""Task-local paths. A link belongs to a specific base leg and two directed endpoints."""

import math
import re
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass, replace
from itertools import groupby, pairwise
from types import SimpleNamespace

from following import XYZ
from mixed_sweep import boss_pickups, connections, map_order, mixed_leg, timed_legs
from model import MAPS, NODE_LANDINGS, waypoints
from system_path import Edge, Knot, Shape
import terrain_routes

TAGS = {"BOSS 扫荡": "b", "奇波扫荡": "k", "特殊奇波捕捉": "r", "野生宝箱": "c", "奇波蛋扫荡": "e", "一键扫图": "m"}


def tag(stop):
    return TAGS[stop.kind] + str(stop.ident)


@dataclass
class Link:
    key: str
    stop: object
    points: list
    node: object
    mixed: bool
    planned: bool = False
    generated: bool = False


# Saved task keys use the original map marker, even when the actual flight
# starts at the landing. Resolve by coordinates since the worker omits node.
def _coords(x, y, z):
    return f"p{x:.2f},{y:.2f},{z:.2f}"


_markers = {_coords(n.x, n.y, n.z): n for pins in waypoints().values()
            for n in pins.values() if n.id in NODE_LANDINGS}
_legacy_starts = {key: NODE_LANDINGS[n.id] for key, n in _markers.items()}
_marker_keys = {_coords(*xyz): key for key, xyz in _legacy_starts.items()}


def split_links(primary, points, batches, node=None, *, after=()):
    if not points or any(v.y is None for v in points):
        return
    world = primary.point.world
    base = tag(primary)
    first = points[0]
    start = _coords(first.x, first.y, first.z)
    start = _marker_keys.get(start, start)
    path = [first]
    selected = dict(batches)
    for i, end in enumerate(points[1:]):
        for extra in selected.get(i, ()):
            dest = tag(extra)
            yield Link(f"{world}:{base}:{start}>{dest}", extra, [*path, extra.point], node, True)
            start, path, node = dest, [extra.point], None
        path.append(end)
    yield Link(f"{world}:{base}:{start}>{base}", primary, path, node, bool(batches))
    start, origin = base, primary.point
    for extra in after:
        dest = tag(extra)
        yield Link(f"{world}:{base}:{start}>{dest}", extra, [origin, extra.point], None, True)
        start, origin = dest, extra.point


def base_key(key):
    return key.rsplit(":", 1)[0]


def related(edits, keys, *, backwards=False):
    """Track dependencies of manually reconnected stations across task boundaries."""
    found = set(keys)
    children = defaultdict(set)
    for key, data in edits.items():
        source = source_of(data)
        if isinstance(source, str):
            a, b = (key, source) if backwards else (source, key)
            children[a].add(b)
    pending = list(found)
    while pending:
        for key in children[pending.pop()] - found:
            found.add(key)
            pending.append(key)
    return found


def validate_pins(pins):
    if not isinstance(pins, dict):
        raise TypeError("保留路径格式错误")
    for key, batches in pins.items():
        if not re.fullmatch(r"(100|101):[krcmeb]-?\d+", key) or not isinstance(batches, list):
            raise ValueError("保留路径编号无效")
        for i, tags in batches:
            if (
                type(i) is not int
                or i < 0
                or not isinstance(tags, list)
                or any(not re.fullmatch(r"[krcmeb]-?\d+", v) for v in tags)
            ):
                raise ValueError("保留路径连接无效")


def assign(paths, candidates, radius, bases, pins):
    air_only = {line for line, base in bases.items() if base.partition(":")[2].startswith(("c", "e"))}
    if not pins:
        return connections(paths, candidates, radius, air_only=air_only)
    by_tag = {f"{s.point.world}:{tag(s)}": s for s in candidates}
    reserved = set(pins)
    for base, batches in pins.items():
        reserved.update(base[:4] + name for _, names in batches for name in names)
    result = connections(
        {k: v for k, v in paths.items() if bases[k] not in pins},
        [s for key, s in by_tag.items() if key not in reserved],
        radius,
        air_only=air_only,
    )
    for line, base in bases.items():
        if line in paths and base in pins:
            result[line] = []
            for i, names in pins[base]:
                stops = [by_tag[base[:4] + t] for t in names if base[:4] + t in by_tag]
                if stops and i + 1 < len(paths[line]):
                    result[line].append((i, stops))
    return result


def _insertions(groups, radius, pins, snapshot, legacy=None):
    used = set()
    for index, group in enumerate(groups):
        # Already cleared stations still belong to the original flight corridor.
        # Keep their approach as transit geometry, never as another action.
        legs, prefixes = [], {}
        prefix, departure = [], None
        for leg in group:
            if leg.node:
                prefix, departure = [], leg.node
            if (leg.transit_to or leg.stop.key) in used:
                prefix.extend(leg.points[1:-1] if prefix else leg.points[:-1])
                continue
            if prefix:
                prefixes[len(legs)] = prefix, departure
            legs.append(leg)
            prefix, departure = [], None
        insertions = {}
        if radius and legs:
            candidates = [
                leg.stop
                for later in groups[index + 1 :]
                for leg in later
                if not leg.transit_to and leg.stop.key not in used
            ]
            bases = {i: f"{leg.stop.point.world}:{tag(leg.stop)}" for i, leg in enumerate(legs)}
            paths = {i: leg.points for i, leg in enumerate(legs)}
            if legacy:
                # Recover old insertion ownership only. Never put the marker
                # in split_links, the editor, or the worker's flight samples.
                for i, leg in enumerate(legs):
                    if leg.node and leg.node.id in legacy and leg.points:
                        paths[i] = [legacy[leg.node.id], *leg.points[1:]]
            insertions = assign(paths, candidates, radius, bases, pins)
            if snapshot is not None:
                for i, base in bases.items():
                    snapshot[base] = [[j, [tag(s) for s in batch]] for j, batch in insertions.get(i, ())]
        for i, leg in enumerate(legs):
            batches, after = insertions.get(i, ()), ()
            if batches and leg.stop.kind == "BOSS 扫荡" and not pins:
                batches, after = boss_pickups(leg.points, batches, radius)
            for link in split_links(leg.stop, leg.points, batches, leg.node, after=after):
                if i in prefixes:
                    prefix, departure = prefixes.pop(i)
                    path = [*prefix, *link.points[1:]]
                    link = replace(link, node=departure, points=path)
                if link.stop is not leg.stop:
                    used.add(link.stop.key)
                yield link


def _point(p):
    return XYZ(p.x, p.y, p.z)


def optimized_routes(links, origins, owners, fixed, radius, nodes, originals, legacy=None):
    """Pool eligible approaches across landings, never across unrelated tasks."""
    # Each original departure starts separate. An actual distance-qualified
    # insertion joins two approaches, even when their landing pads differ.
    labels = {}
    by_tag = {}
    for link in links:
        key = link.stop.key
        group = owners[key]
        labels.setdefault(group, group)
        by_tag[tag(link.stop)] = group
    if legacy:
        # Inserted stops retained by an edit belong to the run they were
        # inserted into, even if their standalone route now joins two runs.
        parents = defaultdict(set)
        for link in links:
            base = link.key.split(":")[1]
            node = origins.get(link.stop.key)
            if node and node.id in legacy and base in by_tag and base != tag(link.stop):
                parents[owners[link.stop.key]].add(by_tag[base])
        for link in links:
            base = link.key.split(":")[1]
            if len(parents[owners[link.stop.key]]) > 1 and base in by_tag:
                by_tag[tag(link.stop)] = by_tag[base]
    for link in links:
        base = link.key.split(":")[1]
        if base in by_tag:
            a, b = labels[by_tag[base]], labels[by_tag[tag(link.stop)]]
            if a != b:
                labels = {i: a if v == b else v for i, v in labels.items()}
    components = defaultdict(list)
    for link in links:
        components[labels[by_tag[tag(link.stop)]]].append(link)
    plans = {}
    for component, members in components.items():
        if not any(l.mixed for l in members):
            continue
        if any(l.stop.key in fixed or l.stop.key not in origins for l in members):
            continue
        # Different spawner tables can use the same numeric line. Retain
        # the tagged insertion order when the route optimizer cannot tell them apart.
        if len({l.stop.point.line for l in members}) != len(members):
            continue
        pool = nodes or {origins[l.stop.key].id: origins[l.stop.key] for l in members}
        spots = tuple(sorted((l.stop.point for l in members), key=lambda p: p.line))
        avoid = any(l.stop.avoid for l in members)
        if avoid and any(l.stop.include_boss for l in members):
            import boss_avoid
            # A multi-family plan has no global arena exemption. Keep the
            # per-leg approaches for explicitly permitted destinations.
            if any(l.stop.include_boss and boss_avoid.unsafe(l.stop.point) for l in members):
                continue
        has_pickup = any(l.stop.kind in ("野生宝箱", "奇波蛋扫荡") for l in members)
        legs = timed_legs(spots, tuple(pool.values()), avoid, False, distance_only=has_pickup)
        lookup = {l.stop.point.line: l for l in members}
        plan = []
        previous = None
        for leg in legs:
            node = pool.get(leg.node)
            link = lookup[leg.spot.line]
            start = node or previous
            # Retain the full sampled curve whenever the original directed
            # connection survived optimization (including its landing ID).
            source, original = originals[link.stop.key]
            predecessor = ("pad", node.id) if node else ("spot", previous.line)
            unchanged = source == predecessor and not link.mixed
            if unchanged:
                points = original.points
            elif avoid:
                import safe_route

                points = safe_route.guide([_point(start), _point(leg.spot)], leg.spot.world)
            else:
                points = [start, leg.spot]
            plan.append(replace(link, node=node, points=points, mixed=not unchanged, planned=True))
            previous = leg.spot
        plans[component] = plan
    for link in links:
        component = labels[by_tag[tag(link.stop)]]
        if component in plans:
            yield from plans[component]
            plans[component] = []
        else:
            yield link


def _layout(groups, radius, pins=None, snapshot=None, *, single=False, nodes=None, edits=None):
    links = list(_insertions(groups, radius, pins, snapshot))
    legacy = None
    if radius and edits and nodes:
        # A pad shift can move an insertion to another run and orphan both
        # edited neighbours. Recover the old order only if it restores edits.
        starts = {_coords(*rows[0][:3]) for rows in edits.values() if rows}
        starts = {_marker_keys.get(k, k) for k in starts}
        markers = {n.id: n for key, n in _markers.items() if key in starts and n.id in nodes}
        current_keys = {l.key for l in links} & edits.keys()
        if markers and len(current_keys) < len(edits):
            previous = {}
            old = list(_insertions(groups, radius, pins, previous, markers))
            if current_keys < ({l.key for l in old} & edits.keys()):
                links, legacy = old, markers
                if snapshot is not None:
                    snapshot.update(previous)
    if not radius:
        yield from links
        return
    # Identify the original departure runs before discarding inserted stops.
    # Otherwise a stop already visited on another path remains as a phantom
    # origin of the surviving suffix, creating a third line at that stop.
    origins, owners, fixed, originals = {}, {}, set(), {}
    for i, group in enumerate(groups):
        node = previous = None
        for index, leg in enumerate(group):
            if leg.node or index == 0:
                # Multiple independent runs can depart from the same pad.
                run = (i, index)
            source = ("pad", leg.node.id) if leg.node else ("spot", previous)
            originals[leg.stop.key] = source, leg
            previous = leg.stop.point.line
            node = leg.node or node
            key = leg.stop.key
            if node:
                origins[key] = node
            owners[key] = run
            if not getattr(leg, "automatic", False):
                fixed.add(key)
    yield from optimized_routes(links, origins, owners, fixed, radius, nodes, originals, legacy)


def layout(groups, radius, pins=None, snapshot=None, *, single=False, nodes=None, edits=None):
    """A mixed optimization can create new pairs not in either original route."""
    enabled = not terrain_routes.DISABLED.is_file()
    eligible = {id(leg.stop) for group in groups for leg in group if getattr(leg, "automatic", False)}
    if single and radius and not edits and not pins:
        # An inserted stop retains its task even if the optimizer changes its
        # predecessor or landing. Idle breaks must also separate the preview.
        priority = {id(leg.stop): i for i, group in enumerate(groups) for leg in group}
        def ordered_blocks():
            for _, block in groupby((g for g in groups if g), lambda g: getattr(g[0], "block", 0)):
                routes = _layout(list(block), radius, pins, snapshot, single=single, nodes=nodes, edits=edits)
                yield from map_order(routes, lambda link: link.stop.point,
                                     priority=lambda link: priority[id(link.stop)])
        links = ordered_blocks()
    else:
        links = _layout(groups, radius, pins, snapshot, single=single, nodes=nodes, edits=edits)
    for link in links:
        if link.stop.kind == "奇波扫荡" or (single and link.stop.kind == "特殊奇波捕捉"):
            # Keep the supplied overview geometry for the editor. Workers
            # receive station identities only, never generated terrain bends.
            yield link
            continue
        if enabled and id(link.stop) in eligible and link.key not in (edits or {}) and len(link.points) >= 2:
            path = link.points
            a, b = path[0], path[-1]
            if len(path) == 2 or (link.mixed and link.planned):
                world = link.stop.point.world
                bends = terrain_routes.automatic_points(world, a, b)
                if bends:
                    path = [a, *bends, b]
                    if link.stop.avoid:
                        import safe_route

                        zones = None
                        if link.stop.kind in ("野生宝箱", "奇波蛋扫荡"):
                            import chests
                            zones = chests.approach_zones(link.stop.point)
                        path = safe_route.guide([_point(p) for p in path], world, zones=zones)
            if len(path) > 2 and terrain_routes.level_link(path):
                path = [a, b]
            link = replace(link, points=path, generated=True)
        yield link


def bypass_finished(parts, *, keep_through=False, cruise=False):
    """Cancel only matching outbound/return segments across skipped stops."""
    path = []
    shortened = False
    for part in parts:
        if not isinstance(part, (list, tuple)) or not part:
            return None
        if path and path[-1].distance(part[0]) > 0.001:
            return None
        if cruise and (joined := terrain_routes.connect_gates(path, part)):
            path, part = joined
        for point in part:
            p = _point(point)
            if path and path[-1].distance(p) <= 0.001:
                continue
            if len(path) > 1 and path[-2].distance(p) <= 0.001:
                path.pop()
                shortened = True
            else:
                path.append(p)
    return path if (shortened or keep_through) and len(path) >= 2 else None


def visit_order(links, shape):
    """Return stable link indices in traversal order, including edited branches."""
    if not shape:
        return list(range(len(links)))
    return shape.visit_indices()


def _visit_indices(edges, sources):
    # Keep the identity of each destination stable for saving edits. Only the
    # display and traversal order follow the new predecessor relationships.
    successors = {start: i for i, start in enumerate(sources) if start and not start.warp}
    result = []
    for i, start in enumerate(sources):
        if not start or not start.warp:
            continue
        while i is not None:
            result.append(i)
            i = successors.pop(edges[i].knots[-1], None)
    # Keep disconnected stations accessible while the user is rewiring them.
    seen = set(result)
    result.extend(i for i in range(len(edges)) if i not in seen)
    return result


def worker_chains(links, current, edits, shape=None):
    """Split the map's chains at worker-owned combat stops. Keep the final extension."""
    runs = []
    for link in links:
        if not link.planned:
            continue
        if link.node:
            runs.append([])
        runs[-1].append(link)
    if shape and any(
        link.planned and link.key in edits and source_of(edits[link.key]) is not None for link in links
    ):
        # Follow the same station objects as the editor after a user changes
        # a transfer or swaps neighbours. Never add a shortcut to the old order.
        pairs = [(link, edge) for link, edge in zip(links, shape.edges, strict=True) if link.planned]
        following = {e.knots[0]: (l, e) for l, e in pairs if not e.transfer}
        runs = []
        for link, edge in pairs:
            if not edge.transfer:
                continue
            pad = shape.source_id(edge)
            runs.append([replace(link, node=SimpleNamespace(id=pad))])
            while edge.knots[-1] in following:
                link, edge = following.pop(edge.knots[-1])
                runs[-1].append(link)
    result = {}
    last_by_node = {}
    for run in runs:
        node = run[0].node.id
        # Explicit predecessor changes have their own approach and transfer handling.
        if not shape and any(link.key in edits and source_of(edits[link.key]) is not None for link in run):
            continue
        if not any(link.stop.kind == "奇波扫荡" and link.stop.ident in current for link in run):
            if node in last_by_node:
                result[last_by_node[node]]["departures"].append(
                    [node, [[link.stop.ident, link.key] for link in run]]
                )
            continue
        previous = None
        pending = []
        for link in run:
            ident = link.stop.ident
            pending.append([ident, link.key])
            if link.stop.kind == "奇波扫荡" and ident in current:
                result[str(ident)] = {
                    "node": run[0].node.id if previous is None else None,
                    "previous": previous,
                    "before": pending,
                    "after": [],
                    "departures": [],
                }
                previous = ident
                pending = []
        result[str(previous)]["after"] = pending
        last_by_node[node] = str(previous)
    return result


def source_of(data):
    if len(data[0]) == 5:
        return None
    if len(data[0]) != 6:
        raise ValueError("路径起点格式错误")
    src = data[0][5]
    if type(src) is not int and not isinstance(src, str):
        raise ValueError("路径起点无效")
    return src


def read_edge(key, data, transfer=False):
    if not re.fullmatch(r"(100|101):[krcmeb]-?\d+:(?:p[-.\d,]+|[krcmeb]-?\d+)>[krcmeb]-?\d+", key):
        raise ValueError("混合路段编号无效")
    _, cx, cz, size = MAPS[int(key[:3])]
    if not isinstance(data, list) or not 2 <= len(data) <= 1500:
        raise ValueError("混合路段顶点数量无效")
    knots = []
    source = source_of(data)
    for i, row in enumerate(data):
        x, y, z, left, right = row[:5] if i == 0 else row
        if (
            len(left) != 2
            or len(right) != 2
            or not all(type(v) in (float, int) and math.isfinite(v) for v in (x, y, z, *left, *right))
            or abs(y) > 10000
            or max(map(abs, (*left, *right))) > size
        ):
            raise ValueError("混合路段高度或手柄无效")
        if i == 0 and not isinstance(source, str):
            # Rebuild the curve from the pad, without moving user vertices.
            x, y, z = _legacy_starts.get(_coords(x, y, z), (x, y, z))
        knots.append(Knot(x, y, z, tuple(left), tuple(right)))
    edge = Edge(key, knots, transfer)
    edge.rebuild()
    if any(abs(v.x - cx) > size / 2 or abs(v.z - cz) > size / 2 for v in edge.points):
        raise ValueError("混合路径超出地图范围")
    return edge


def validate_edits(edits):
    if not isinstance(edits, dict):
        raise TypeError("混合路径格式错误")
    for key, data in edits.items():
        read_edge(key, data)
        source = source_of(data)
        if isinstance(source, str) and (source == key or not source.startswith(key[:4])):
            raise ValueError("路径起点与目标不匹配")


class TaskShape(Shape):
    """Keep new lines separate until every original approach can be traversed."""

    def __init__(self, *args, template=None, single=False, **kwargs):
        if template is not None:
            self.__dict__.update(template.draft().__dict__)
        self.single = single
        self.route_owners = {}
        self.mix_points = {}
        self.drawing = True
        self.cuts = set()
        self.vertices = []
        self.wires = []
        self.pending = None
        self.notice = ""
        self.gaps = set()
        self.pads = {}
        self.extra_pads = []
        if template is None:
            super().__init__(*args, **kwargs)
        else:
            self.saved_geometry = self.geometry()

    def modified(self):
        return bool(self.cuts or self.wires or super().modified())

    def can_save(self):
        if not self.modified() and not self.vertices:
            return False
        try:
            self.routes()
            self.validate()
        except ValueError:
            return False
        return True

    def checkpoint(self):
        edges = [Edge(e.key, e.knots, e.transfer, recorded=e.recorded) for e in self.edges]
        self.history.append(deepcopy((edges, self.cuts, self.vertices, self.wires, self.extra_pads)))
        self.history = self.history[-50:]
        self.gaps.clear()

    def clear_pick(self):
        self.pending = None
        self.notice = ""
        self.gaps.clear()
        self.select([])

    def undo(self):
        if self.history:
            self.edges, self.cuts, self.vertices, self.wires, self.extra_pads = self.history.pop()
            for e in self.edges:
                e.rebuild()
        self.clear_pick()

    def reset(self):
        self.checkpoint()
        self.cuts.clear()
        self.vertices.clear()
        self.wires.clear()
        self.clear_pick()
        self.build({})
        self.refresh_pads()

    def lines(self):
        for edge in self.edges:
            for i, (a, b) in enumerate(pairwise(edge.knots)):
                if (edge.key, i) not in self.cuts:
                    yield a, b, edge, i
        for i, (a, b) in enumerate(self.wires):
            yield a, b, None, i

    def mixed_segments(self):
        """Trace from each pad, ending a colour decision at every actual stop."""
        segments, ends = set(), set()
        if not self.mix_points:
            return segments, ends
        adjacent = defaultdict(list)
        for a, b, _, _ in self.lines():
            adjacent[a].append(b)
            adjacent[b].append(a)
        stack = [(pad, None, None) for pad in adjacent if pad.warp]
        parents = {}
        while stack:
            knot, parent, origin = stack.pop()
            if knot in parents:
                continue
            parents[knot] = parent
            if not knot.warp and knot.line in self.mix_points:
                if origin and mixed_leg(self.mix_points[origin.line], self.mix_points[knot.line]):
                    ends.add(knot)
                    tip = knot
                    while tip is not origin:
                        prev = parents[tip]
                        segments.add(frozenset((prev, tip)))
                        tip = prev
                origin = knot
            stack.extend((other, knot, origin) for other in adjacent[knot]
                         if not other.warp and other not in parents)
        return segments, ends

    def mixed_knots(self):
        return self.mixed_segments()[1]

    def is_pad(self, knot):
        return knot.warp and knot.geometry()[:3] in self.pads

    def refresh_pads(self):
        used = {edge.knots[0].geometry()[:3] for edge in self.edges if edge.transfer}
        self.extra_pads = [Knot(*pos, warp=True) for pos in self.pads if pos not in used]

    def degree(self, knot):
        return sum(knot in (a, b) for a, b, _, _ in self.lines())

    def cut(self, edge, index):
        self.checkpoint()
        if edge is None:
            self.wires.pop(index)
        else:
            self.cuts.add((edge.key, index))
        self.clear_pick()
        self.notice = "已删线，依次点击两端重新连接"

    def place(self, x, z):
        self.checkpoint()
        nearby = min((k for e in self.edges for k in e.knots), key=lambda k: math.hypot(x - k.x, z - k.z))
        knot = Knot(x, nearby.y, z)
        self.vertices.append(knot)
        self.select([knot])
        self.notice = "已添加顶点，切换到线编辑连接端点"
        return knot

    def wire_sides(self, a, b):
        # A junction already has tangents on its original curve. Only use
        # free handles for new segments; pick the same sides on a reverse walk.
        def handle(k, other):
            if k in self.vertices:
                neighbours = [v if u is k else u for u, v in self.wires if k in (u, v)]
                if len(neighbours) == 1:
                    return "right" if k is a else "left"
                return "left" if neighbours[0] is other else "right"
            if not k.warp:
                left = right = False
                for edge in self.edges:
                    for i, (u, v) in enumerate(pairwise(edge.knots)):
                        if (edge.key, i) not in self.cuts:
                            left |= v is k
                            right |= u is k
                if not left and (right or k is b):
                    return "left"
                if not right:
                    return "right"
            return None

        return handle(a, b), handle(b, a)

    def wire_handles(self, a, b):
        left, right = self.wire_sides(a, b)
        return getattr(a, left) if left else (0, 0), getattr(b, right) if right else (0, 0)

    def wire_curve(self, index):
        a, b = self.wires[index]
        left, right = self.wire_handles(a, b)
        curve = Edge("", [replace(a, right=left), replace(b, left=right)], False)
        curve.rebuild()
        return curve

    def insert_on_line(self, edge, index, t, y):
        self.checkpoint()
        if edge:
            knot = edge.insert(index, t, y)
            self.cuts = {(key, i + int(key == edge.key and i > index)) for key, i in self.cuts}
        else:
            a, b = self.wires[index]
            knot = self.wire_curve(index).insert(0, t, y)
            self.vertices.append(knot)
            self.wires[index : index + 1] = [(a, knot), (knot, b)]
        return knot

    def compatible(self, *knots):
        """A shared landing never connects the task components on its sides."""
        if not self.route_owners:
            return True
        neighbours = defaultdict(list)
        for a, b, _, _ in self.lines():
            if not a.warp and not b.warp:
                neighbours[a].append(b)
                neighbours[b].append(a)
        pending = [k for k in knots if k and not k.warp]
        seen, owners = set(), set()
        while pending:
            k = pending.pop()
            if k in seen:
                continue
            seen.add(k)
            if k.line in self.route_owners:
                owners.add(self.route_owners[k.line])
            pending.extend(neighbours[k])
        if len(owners) > 1:
            self.notice = "未开启混合扫荡，不能连接不同种族或任务的点位"
            return False
        return True

    def branch_at(self, edge, index, t, y):
        """Split the clicked curve or draft line and keep both halves connected."""
        if self.single:
            self.notice = "单线模式不允许分支，请先删线再接两端"
            return
        a, b = edge.knots[index : index + 2] if edge else self.wires[index]
        if t <= 0 or t >= 1 or self.pending in (a, b):
            self.notice = "请选择线段中间的其他位置"
            return
        if self.pending and not self.compatible(self.pending, a, b):
            return
        knot = self.insert_on_line(edge, index, t, y)
        if self.pending:
            self.wires.append((self.pending, knot))
            self.clear_pick()
            self.notice = "已从线段接出分支"
        else:
            self.pending = knot
            self.select([knot])
            self.notice = "已定位分叉处，点击目标点或空白处接出支线"

    def connect(self, knot):
        first = self.pending
        if first is knot:
            self.clear_pick()
            return
        if self.single and not self.is_pad(knot) and self.degree(knot) >= 2:
            self.notice = "单线模式不允许分支，请先删线再连接"
            return
        if first is None:
            self.pending = knot
            self.select([knot])
            self.notice = "请选择另一端，再点原点取消"
            return
        if not self.compatible(first, knot):
            return
        if any({first, knot} == {a, b} for a, b, _, _ in self.lines()):
            self.notice = "这两个点已相连"
            return
        if first.warp and knot.warp:
            self.notice = "无法连接，请重新选择端点"
            return
        self.checkpoint()
        self.wires.append((first, knot))
        self.clear_pick()
        self.notice = "已连接"

    def delete(self):
        selected = {k for k in self.selection if k.vertex}
        if not selected:
            return
        self.checkpoint()
        for k in selected:
            ends = [b if a is k else a for a, b, _, _ in self.lines() if k in (a, b)]
            bridge = len(ends) == 2 and ends[0] is not ends[1] and not all(v.warp for v in ends)
            self.wires = [(a, b) for a, b in self.wires if k not in (a, b)]
            if k in self.vertices:
                self.vertices.remove(k)
            for edge in self.edges:
                if k not in edge.knots:
                    continue
                i = edge.knots.index(k)
                if i in (0, len(edge.knots) - 1):
                    # Saved chest graph vertices can be shared edge endpoints.
                    self.cuts.add((edge.key, 0 if not i else i - 1))
                    continue
                # Removing an interior knot shifts every later segment index.
                # Preserve an existing cut on either side of the removed knot.
                key = edge.key
                broken = (key, i - 1) in self.cuts or (key, i) in self.cuts
                self.cuts = {(name, j - int(name == key and j > i))
                             for name, j in self.cuts if name != key or j != i}
                if broken:
                    self.cuts.add((key, i - 1))
                edge.knots.pop(i)
                edge.rebuild()
            if bridge and not any({a, b} == set(ends) for a, b, _, _ in self.lines()):
                self.wires.append(tuple(ends))
        self.clear_pick()

    def routes(self, *, preview=False):
        """Trace each independent departure. A pad does not join unrelated branches."""
        gaps = set() if preview else self.gaps
        gaps.clear()
        adj = defaultdict(list)
        for a, b, edge, i in self.lines():
            left, right = (a.right, b.left) if edge or preview else self.wire_handles(a, b)
            adj[a].append((b, left, right))
            adj[b].append((a, right, left))
        if self.route_owners and not preview:
            seen = set()
            for root in adj:
                if root.warp or root in seen:
                    continue
                pending, component = [root], set()
                while pending:
                    k = pending.pop()
                    if k in seen or k.warp:
                        continue
                    seen.add(k)
                    component.add(k)
                    pending.extend(v for v, _, _ in adj[k])
                if len({self.route_owners[k.line] for k in component if k.line in self.route_owners}) > 1:
                    gaps.update(component)
                    raise ValueError("未开启混合扫荡，不能连接不同种族或任务的点位")
        # Compile each rooted tree to a walk. Reverse edges swap their
        # Bezier handles. Revisited stations are waypoints, never actions.
        if self.single and not preview:
            # A saved return walk can contain several waypoint copies of
            # the same junction. Treat all copies as one physical location.
            neighbours = defaultdict(set)
            for k, adjacent in adj.items():
                pos = k.geometry()[:3]
                neighbours[pos].update(v.geometry()[:3] for v, _, _ in adjacent if v.geometry()[:3] != pos)
            gaps.update(
                k
                for k, adjacent in adj.items()
                if not k.warp and (len(adjacent) > 2 or len(neighbours[k.geometry()[:3]]) > 2)
            )
            if gaps and not preview:
                raise ValueError("单线模式不允许分支，请先删除多余连线")
        routes, visited = {}, set()
        for pad in [k for k in adj if k.warp]:
            for first in adj[pad]:
                start, trail = pad, []
                stack = [(pad, first, False)]
                while stack:
                    parent, (k, outgoing, incoming), returning = stack.pop()
                    if returning:
                        trail.append((parent, incoming, outgoing))
                        continue
                    if k.warp or k in visited:
                        gaps.update((parent, k))
                        continue
                    visited.add(k)
                    trail.append((k, outgoing, incoming))
                    if k.line is not None:
                        routes[k] = start, trail
                        start, trail = k, []
                    children = [item for item in adj[k] if item[0] is not parent]
                    if not children and k.vertex and start is not pad:
                        gaps.add(k)
                    stack.append((parent, (k, outgoing, incoming), True))
                    stack.extend((k, child, False) for child in reversed(children))
        for e in self.edges:
            end = e.knots[-1]
            if end not in routes:
                gaps.add(end)
        if gaps and not preview:
            raise ValueError("存在断点、孤立点位、闭环或重复起点，请检查红圈处的路线")
        return routes

    def visit_indices(self, routes=None):
        if not (self.cuts or self.wires):
            sources = [edge.knots[0] for edge in self.edges]
        else:
            if routes is None:
                routes = self.routes(preview=True)
            sources = [routes.get(edge.knots[-1], (None,))[0] for edge in self.edges]
        return _visit_indices(self.edges, sources)

    def profile_edges(self):
        """Show the live graph without applying the draft or replacing editable knots."""
        if not (self.cuts or self.wires):
            for index in self.visit_indices():
                yield self.edges[index]
            return
        routes = self.routes(preview=True)
        segments = {}
        for a, b, edge, i in self.lines():
            samples = edge.samples[i] if edge else self.wire_curve(i).samples[0]
            segments[a, b] = samples
        used = set()
        visible = set()
        for index in self.visit_indices(routes):
            end = self.edges[index].knots[-1]
            if end not in routes:
                continue
            start, trail = routes[end]
            knots = [start, *(k for k, _, _ in trail)]
            parts = []
            for a, b in pairwise(knots):
                if (a, b) in segments:
                    used.add((a, b))
                    parts.append(segments[a, b])
                else:
                    used.add((b, a))
                    parts.append([(1 - t, p) for t, p in reversed(segments[b, a])])
            visible.update(knots)
            yield Edge("", knots, start.warp, parts)
        # A cut or unfinished connection must never draw a fictitious bridge.
        for (a, b), samples in segments.items():
            if (a, b) not in used:
                yield Edge("", [a, b], a not in visible, [samples])
                visible.update((a, b))
        for edge in self.edges:
            end = edge.knots[-1]
            if end not in visible:
                yield Edge("", [end], True)

    def apply_lines(self):
        routes = self.routes()
        if self.cuts or self.wires:
            self.checkpoint()
            for e in self.edges:
                start, trail = routes[e.knots[-1]]
                knots = [replace(start) if start.warp else start]
                for index, (k, outgoing, incoming) in enumerate(trail):
                    if index != len(trail) - 1:
                        k = replace(k, line=None, warp=False)
                    knots[-1].right = outgoing
                    k.left = incoming
                    knots.append(k)
                e.knots = knots
                e.transfer = start.warp
                e.rebuild()
            self.refresh_pads()
        self.cuts.clear()
        self.wires.clear()
        self.vertices.clear()
        self.clear_pick()

    def source_id(self, edge):
        k = edge.knots[0]
        return self.pads.get(k.geometry()[:3]) if k.warp else self.keys[k.line]

    def geometry(self):
        return super().geometry(), tuple((e.knots[0].line, e.knots[0].geometry()[:3]) for e in self.edges)

    def changed(self, edge):
        return super().changed(edge) or (
            hasattr(self, "sources") and self.source_id(edge) != self.sources[edge.key]
        )


def catalogue_draft(template, nodes, transfers):
    shape = TaskShape(template=template)
    shape.keys = {e.knots[-1].line: e.key for e in shape.edges}
    shape.pads = {(n.x, n.y, n.z): n.id for n in nodes.values() if n.y is not None}
    for edge in shape.edges:
        if edge.transfer:
            shape.pads[edge.knots[0].geometry()[:3]] = transfers[edge.knots[-1].line].id
    shape.refresh_pads()
    shape.sources = {e.key: shape.source_id(e) for e in shape.edges}
    return shape


def catalogue_document(shape, *, pads=None):
    """Freeze the edited chains in the existing portable user-route format."""
    import sweep

    spots = shape.source[0]
    roots = [edge for edge in shape.edges if edge.transfer]
    following = {edge.knots[0]: edge for edge in shape.edges if not edge.transfer}
    ordered = []
    for edge in roots:
        while edge is not None:
            ordered.append(edge)
            edge = following.pop(edge.knots[-1], None)
    if len(ordered) != len(spots):
        raise ValueError("路线有断点或孤立点位，请重新连接")
    lines = [e.knots[-1].line for e in ordered]
    transfers = [
        (shape.source_id(e) if pads is None else pads.get(e.knots[0].geometry()[:3])) if e.transfer else None
        for e in ordered
    ]
    data = {"schema": 3, "lines": lines, "transfers": transfers, "stations": sweep.coordinates(lines, spots)}
    _, tracks, _ = sweep.decode_user(data, spots, set(), raw=True)
    lookup = {s.line: s for s in spots}
    result = sweep.recording_shape([lookup[line] for line in lines], tracks, transfers, data)
    for dest, src in zip(result.edges, ordered, strict=True):
        knots = list(src.knots)
        if src.transfer and dest.knots[0].point().distance(knots[0]) > 1:
            knots = [dest.knots[0], replace(knots[0], warp=False), *knots[1:]]
        dest.knots = knots
        dest.rebuild()
    data["edits"] = result.edits(current_only=True)
    sweep.decode_user(data, spots, set())
    return data


def shape_for(world, links, edits, nodes=None, *, single=False):
    spots, origins, tracks = [], {}, {}
    for i, link in enumerate(links, 1):
        spots.append(replace(link.stop.point, line=i))
        # A removed or inserted predecessor can leave two independent pieces.
        # Do not create an editable shortcut between their endpoints.
        start = link.points[0]
        prev = links[i - 2].points[-1] if i > 1 else None
        if link.node or prev is None or (prev.x, prev.y, prev.z) != (start.x, start.y, start.z):
            origins[i] = link.node.id if link.node else 1
        tracks[i] = SimpleNamespace(points=link.points, generated=link.generated)
    shape = TaskShape(world, 0, 0, spots, origins, recording=(tracks, {"schema": 3}), single=single)
    shape.keys = {i: link.key for i, link in enumerate(links, 1)}
    shape.pads = {e.knots[0].geometry()[:3]: link.node.id for link, e in zip(links, shape.edges) if link.node}
    for node in (nodes or {}).values():
        pos = node.x, node.y, node.z
        if pos not in shape.pads and node.y is not None:
            shape.pads[pos] = node.id
    shape.sources = {e.key: shape.source_id(e) for e in shape.edges}
    endpoints = {link.key: e.knots[-1] for link, e in zip(links, shape.edges)}
    pads = {v: k for k, v in shape.pads.items()}
    if shape.error:
        raise ValueError(shape.error)
    for link, edge in zip(links, shape.edges):
        if link.key not in edits:
            continue
        saved = read_edge(link.key, edits[link.key])
        source = source_of(edits[link.key])
        start, end = edge.knots[0], edge.knots[-1]
        if source is not None:
            if type(source) is int and source in pads:
                start = Knot(*pads[source], warp=True)
            elif source in endpoints:
                start = endpoints[source]
            else:
                continue
            edge.transfer = start.warp
        for knot, value in [(start, saved.knots[0]), (end, saved.knots[-1])]:
            if not knot.warp:
                knot.x, knot.y, knot.z, knot.left, knot.right = value.geometry()
        edge.knots = [start, *saved.knots[1:-1], end]
    for edge in shape.edges:
        edge.rebuild()
    shape.refresh_pads()
    shape.validate()
    shape.saved_geometry = shape.geometry()
    return shape


def save_links(links, shape, edits):
    shape.apply_lines()
    shape.validate()
    updated = dict(edits)
    for link, edge in zip(links, shape.edges, strict=True):
        if shape.changed(edge):
            updated[link.key] = [[k.x, k.y, k.z, list(k.left), list(k.right)] for k in edge.knots]
            src = shape.source_id(edge)
            if src != shape.sources[edge.key] and src is not None:
                updated[link.key][0].append(src)
            read_edge(link.key, updated[link.key])
        else:
            updated.pop(link.key, None)
    return updated


def approaches(links, shape, edits):
    """Supply a complete approach for a rewired destination, even after an earlier stop was skipped."""
    result = {}
    for i, link in enumerate(links):
        if link.key not in edits or source_of(edits[link.key]) is None:
            continue
        edge = shape.edges[i]
        seen = {i}
        previous = []
        while not edge.transfer:
            j = edge.knots[0].line - 1
            if j in seen:
                raise ValueError("编辑路线形成闭环，缺少传送起点")
            seen.add(j)
            edge = shape.edges[j]
            previous.append(edge.points if shape.changed(edge) else links[j].points)
        pad = shape.source_id(edge)
        points = [[p.x, p.y, p.z] for part in reversed(previous) for p in part[1:]]
        result[link.key] = [pad, points]
    return result


def ordered_links(links, edits):
    """Insertions on the same approach follow their edited predecessors before the main action."""
    by_key = {link.key: link for link in links}
    parents = {}
    for i, link in enumerate(links):
        data = edits.get(link.key)
        src = source_of(data) if data else None
        if src is None and i:
            src = links[i - 1].key
        if src in by_key:
            parents[link.key] = src
    result = []
    pending = {link.key for link in links[:-1]}
    while pending:
        key = next((key for key in by_key if key in pending and parents.get(key) not in pending), None)
        if key is None:
            raise ValueError("混合路径连线形成闭环，请重新编辑")
        result.append(by_key[key])
        pending.remove(key)
    return [*result, links[-1]]
