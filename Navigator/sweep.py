"""Map drawings and route geometry for sweeps."""

import math
import time
from dataclasses import dataclass
from functools import lru_cache

import boss_avoid
import terrain_routes
from following import Path
from model import BORDERS, BOSSES, Spot, alive, located, singles, transfer_nodes, landing_node
from routes import Route

TRANSFER_MARGIN = 25.0  # metres saved before interrupting continuous riding
CRUISE_SPEED = 11.0
RECORDING_TRANSFER_SECONDS = 16.5


def available(spots, frame, pet):
    return [
        located(s, frame)
        for s in spots
        if s.object_id
        and s.group_id
        and s.world == frame.world
        and s.y is not None
        and alive(s, frame, pet)
    ]


def moving(a, b, zones=()):
    # Use the same speed on both approaches so their comparison depends
    # only on 3D distance, with no mount-time discontinuity for short legs.
    if zones:
        return boss_avoid.distance(a, b, zones) / CRUISE_SPEED
    return math.hypot(b.x - a.x, b.y - a.y, b.z - a.z) / CRUISE_SPEED


def usable_landing(node_id, dest):
    # 怯影之翼 lands below a rock ceiling. Keep the boss and nearby cave
    # spawns reachable, but never start an outdoor flight under that roof.
    if node_id != 1001005:
        return True
    cave = BOSSES[node_id]
    return dest.world == cave.world and cave.dist(dest) <= 100 and abs(dest.y - cave.y) <= 12


def best_transfer(nodes, dest, zones):
    """The closest landing in a straight line may require a long detour."""
    nodes = [n for n in nodes if usable_landing(n.id, dest)]
    if not zones:
        node = min(nodes, key=lambda n: (moving(n, dest), n.id), default=None)
        return node, moving(node, dest) if node else math.inf
    best, cost = None, math.inf
    for direct, _, candidate in sorted((moving(n, dest), n.id, n) for n in nodes):
        # A straight line is a lower bound for every possible safe approach.
        if direct > cost:
            break
        actual = moving(candidate, dest, zones)
        if actual < cost or (best and actual == cost and candidate.id < best.id):
            best, cost = candidate, actual
    return best, cost


@dataclass(frozen=True)
class Leg:
    spot: Spot
    seconds: float
    node: int | None
    recording: Route | None = None


def passage_cost(world, a, b, zones):
    if not terrain_routes.known(world, a, b):
        return math.inf
    path = terrain_routes.corridor(world, a, b)
    if zones:
        try:
            path = boss_avoid.detour(path, zones)
        except boss_avoid.Blocked:
            return math.inf
    return sum(moving(p, q) for p, q in zip(path, path[1:]))


def compare_passages(legs, nodes, zones):
    """Keep the visit order. Price the cave exit and usable surface approaches."""
    world = getattr(legs[0].spot, "world", None)
    choices = terrain_routes.passages(world)
    if not choices or terrain_routes.DISABLED.is_file():
        return
    pool = {n.id: n for n in nodes if getattr(n, "unlocked", None) is not False}
    for i in range(1, len(legs)):
        a, b = legs[i-1].spot, legs[i].spot
        if legs[i].node or not (pads := choices.get(terrain_routes.key(a, b))):
            continue
        best = passage_cost(world, a, b, zones)
        selected = None
        for pad in pads:
            if pad not in pool or not usable_landing(pad, b):
                continue
            cost = passage_cost(world, pool[pad], b, zones) + TRANSFER_MARGIN / CRUISE_SPEED
            if cost < best - 1e-9:
                best, selected = cost, pad
        if math.isfinite(best):
            legs[i] = Leg(b, best, selected)


def plan(
    frame,
    spots,
    *,
    overhead=None,
    guard=lambda: None,
    recordings=None,
    initial=True,
    preview_nodes=None,
    fixed_order=False,
    avoid_boss=False,
    include_boss=True,
    destination_zones=None,
    use_passages=True,
):
    zones = ()
    if avoid_boss and spots:
        # Only a sweep which includes its own bosses can cross their arenas.
        # A mixed-species planning request has no single exempt family.
        chain = spots[0].chain
        pet = spots[0].pet if include_boss and all(s.pet in chain for s in spots) else None
        zones = boss_avoid.zones_for(spots[0].world, pet)
        spots = [s for s in spots if s.y is not None and not boss_avoid.unsafe(s, pet)]
    if not spots:
        return []
    pool = frame.nodes if preview_nodes is None else preview_nodes
    nodes = [n for n in pool.values() if n.id not in BORDERS]
    if preview_nodes is None:
        nodes = [landing_node(n) for n in nodes]
    if initial and not nodes:
        raise RuntimeError("扫荡首站需要传送，未找到传送点")
    # A virtual origin has no walking edge. The solver chooses its first
    # destination jointly with every remaining leg of the open route.
    origins = [*spots, None if initial else frame]
    edges = []
    for dest in spots:
        if destination_zones is not None:
            zones = destination_zones(dest)
        recording = (recordings or {}).get(dest.line)
        if recording:
            start = recording.points[0]
            node = next((n for n in nodes if n.id == recording.node), None)
            samples = boss_avoid.detour(recording.points, zones) if zones else recording.points
            duration = Path(samples).duration()

            def approach(origin, start=start, zones=zones):
                return 0 if start.distance(origin) <= 18 else moving(origin, start, zones)

            if initial and node is None:
                node = min(nodes, key=lambda n: (approach(n), n.id))
            # A recorded approach has a timed trajectory, independent of system planning.
            delay = RECORDING_TRANSFER_SECONDS if overhead is None else overhead
            warp = delay + approach(node) if node else math.inf
            row = []
            for origin in origins:
                direct = math.inf if origin is None else approach(origin)
                use = warp < direct
                row.append(
                    Leg(
                        dest,
                        duration + (warp if use else direct),
                        node.id if use else None,
                        recording,
                    )
                )
            edges.append(row)
            continue
        node, arrival = best_transfer(nodes, dest, zones)
        if initial and node is None:
            raise RuntimeError("没有可避开 BOSS 的传送路线")
        margin = TRANSFER_MARGIN / CRUISE_SPEED if overhead is None else overhead
        warp = margin + arrival
        row = []
        for origin in origins:
            if origin is None:
                row.append(Leg(dest, warp, node.id))
                continue
            direct = moving(origin, dest)
            # Long flights already lose to the best transfer before detouring.
            if zones and direct <= warp + 1e-9:
                direct = moving(origin, dest, zones)
            use = warp < direct - 1e-9
            row.append(Leg(dest, warp, node.id) if use else Leg(dest, direct, None))
        edges.append(row)
    n = len(spots)
    costs = [[edges[j][i].seconds for j in range(n)] for i in range(n + 1)]
    if fixed_order:
        order = list(range(n))
    elif preview_nodes is not None:
        order = list(system_order(tuple(map(tuple, costs))))
    else:
        order = optimal(costs, guard, exact=initial)
    result = [edges[j][i] for i, j in zip([n] + order, order)]
    if use_passages and len(result) > 1 and not recordings and overhead is None and not destination_zones:
        compare_passages(result, nodes, zones)
    if (zones or destination_zones) and any(not math.isfinite(leg.seconds) for leg in result):
        raise RuntimeError("无法绕开 BOSS 到达所选位置")
    return result


def optimal(costs, guard, *, exact=True):
    # Last row is the virtual start or the current player. No return leg.
    n = len(costs) - 1
    if n > 10:
        return large_route(costs, guard, exact=exact)

    @lru_cache(None)
    def best(i, mask):
        if not mask:
            return 0, None
        return min(
            (costs[i][j] + best(j, mask ^ (1 << j))[0], j) for j in range(n) if mask & (1 << j)
        )

    order = []
    i, mask = n, (1 << n) - 1
    while mask:
        guard()
        i = best(i, mask)[1]
        order.append(i)
        mask ^= 1 << i
    best.cache_clear()
    return order


def large_route(costs, guard, *, exact=True):
    # Assignment relaxation with a zero-cost return to the origin. Break each
    # disconnected subtour by branching on its first excluded edge.
    import heapq

    import numpy as np
    from scipy.optimize import linear_sum_assignment

    start = len(costs) - 1
    matrix = np.column_stack((costs, np.zeros(start + 1)))
    np.fill_diagonal(matrix, np.inf)
    if exact:
        return exact_route(matrix, guard)

    def cost(route):
        return sum(matrix[i, j] for i, j in zip([start] + route, route))

    def greedy(first):
        path = [first]
        remaining = set(range(start)) - {first}
        while remaining:
            path.append(min(remaining, key=lambda j: matrix[path[-1], j]))
            remaining.remove(path[-1])
        return path

    answer = min(map(greedy, range(start)), key=cost)
    limit = cost(answer)
    queue = []
    serial = 0

    def solve(m):
        nonlocal serial, answer, limit
        try:
            rows, cols = linear_sum_assignment(m)
        except ValueError:
            return
        bound = m[rows, cols].sum()
        if bound >= limit - 1e-8:
            return
        unseen = set(range(start + 1))
        cycles = []
        while unseen:
            cycle = []
            i = min(unseen)
            while i in unseen:
                unseen.remove(i)
                cycle.append(i)
                i = int(cols[i])
            cycles.append(cycle)
        if len(cycles) == 1:
            path = cycles[0]
            k = path.index(start)
            answer = path[k + 1 :] + path[:k]
            limit = bound
        else:
            serial += 1
            heapq.heappush(queue, (bound, serial, m, min(cycles, key=len)))

    solve(matrix.copy())
    end = time.monotonic() + 1.25
    while queue and len(queue) < 4000 and time.monotonic() < end:
        guard()
        bound, _, m, cycle = heapq.heappop(queue)
        if bound >= limit - 1e-8:
            continue
        for i, j in zip(cycle, cycle[1:] + cycle[:1]):
            child = m.copy()
            child[i, j] = np.inf
            solve(child)
            value = m[i, j]
            m[i, :] = np.inf
            m[i, j] = value
    return answer


def exact_route(matrix, guard):
    # Solve the assignment problem, cutting off every disconnected cycle.
    # A connected integer optimum proves optimality for the entire open path.
    import numpy as np
    from scipy.optimize import Bounds, LinearConstraint, milp
    from scipy.sparse import coo_matrix

    size = len(matrix)
    src, dst = np.where(np.isfinite(matrix))
    cols = np.arange(len(src))
    constraints = coo_matrix(
        (np.ones(2 * len(src)), (np.r_[src, dst + size], np.r_[cols, cols])),
        shape=(2 * size, len(src)),
    ).tocsr()
    rows = [LinearConstraint(constraints, 1, 1)]
    while True:
        guard()
        result = milp(
            matrix[src, dst],
            integrality=1,
            bounds=Bounds(0, 1),
            constraints=rows,
            options={"mip_rel_gap": 0.0},
        )
        if not result.success:
            guard()
            raise RuntimeError("未能确认全局最优路线，已停止扫荡")
        nxt = dict(zip(src[result.x > 0.5].tolist(), dst[result.x > 0.5].tolist()))
        unseen = set(range(size))
        while unseen:
            i = min(unseen)
            cycle = []
            while i in unseen:
                cycle.append(i)
                unseen.remove(i)
                i = nxt[i]
            if len(cycle) == size:
                k = cycle.index(size - 1)
                return cycle[k + 1 :] + cycle[:k]
            if size - 1 not in cycle:
                inside = np.isin(src, cycle) & np.isin(dst, cycle)
                rows.append(LinearConstraint(inside.astype(float), ub=len(cycle) - 1))


@lru_cache(maxsize=768)
def system_order(costs):
    # Only reuse a solution if every directed cost (including the first transfer) matches.
    return tuple(optimal(costs, lambda: None, exact=True))


def system_path(spots, nodes=None, avoid_boss=False, include_boss=True):
    targets = [s for s in spots if s.y is not None and s.object_id and s.group_id]
    if not targets:
        return []
    if nodes is None:
        nodes = transfer_nodes(targets[0].world)
    return plan(
        None, targets, preview_nodes=nodes, avoid_boss=avoid_boss, include_boss=include_boss,
        use_passages=False,
    )


def drawing(world, pet, view):
    from model import DATA

    return DATA / "routes" / f"map-{world}-{pet}-{view}.json"


def resolve(path, spots):
    from following import XYZ
    from model import MAPS

    lookup = {s.line: s for s in spots if s.object_id and s.group_id and s.y is not None}
    route = []
    bends = []
    seen = set()
    if not isinstance(path, list) or len(path) > 400:
        raise ValueError("路径无效或超过 400 个节点")
    for item in path:
        if type(item) is int:
            if item not in lookup or item in seen:
                raise ValueError("目标已变化，请重新录制路径")
            seen.add(item)
            stop = lookup[item]
            if bends:
                last = route[-1]
                for i, (x, z) in enumerate(bends, 1):
                    route.append(XYZ(x, last.y + (stop.y - last.y) * i / (len(bends) + 1), z))
                bends.clear()
            route.append(stop)
        else:
            if not route or not isinstance(item, list) or len(item) != 2:
                raise ValueError("路径须从奇波标记开始")
            _, cx, cz, size = MAPS[route[-1].world]
            if not all(
                type(v) in (float, int) and abs(v - c) <= size / 2 for v, c in zip(item, (cx, cz))
            ):
                raise ValueError("转折点超出地图")
            bends.append(item)
    if bends or not route:
        raise ValueError("请以奇波标记结束路径")
    return route


def member_ids(spot, pet):
    """A group toggle covers only this form, including its single-view rows."""
    if pet is None:
        # Family mode ignores the location even if its conditional group changes.
        return {spot.object_id if spot.conditional else spot.line}
    return {s.line for s in singles(spot) if s.pet == pet}


def excluded_lines(spots, pet, ignored):
    return {s.line for s in spots if (keys := member_ids(s, pet)) and keys <= ignored}


def validate_drawing(path, spots, ignored):
    route = resolve(path, spots)
    if any(isinstance(stop, Spot) and stop.line in ignored for stop in route):
        raise ValueError("录制位置已被忽略")
    return route


def coordinates(path, spots):
    lookup = {s.line: s for s in spots}
    return [
        [v, round(lookup[v].x, 3), round(lookup[v].y, 3), round(lookup[v].z, 3)]
        for v in path
        if type(v) is int
    ]


def load_user(file, spots, ignored, legacy=None, record_id=None):
    from path_library import Library

    library = Library(file, legacy)
    key = record_id or library.selected
    return decode_user(library.records[key]["data"], spots, ignored) if key else ([], {}, [])


def decode_user(data, spots, ignored, *, raw=False):
    """Drop ignored stops and their incident legs from the active route only."""
    from routes import Point

    def check_stations(lines):
        if isinstance(data, dict) and ("stations" in data or data.get("schema") != 2):
            saved = [row for row in data["stations"] if row[0] not in ignored]
            if saved != coordinates(lines, spots):
                raise ValueError("录制位置已改变")

    if isinstance(data, list) or "path" in data:
        original = data if isinstance(data, list) else data["path"]
        if not isinstance(original, list) or len(original) > 400:
            raise ValueError("路径无效或超过 400 个节点")
        path, bends = [], []
        for v in original:
            if type(v) is not int:
                if bends is not None:
                    bends.append(v)
            elif v in ignored:
                bends = None
            else:
                if bends is not None:
                    path.extend(bends)
                path.append(v)
                bends = []
        if bends:
            path.extend(bends)
        check_stations(path)
        if path or not original:
            validate_drawing(path, spots, ignored)
        return path, {}, []
    if data["schema"] == 3:
        lines, nodes_by_stop = data["lines"], data["transfers"]
        if (not isinstance(lines, list) or not isinstance(nodes_by_stop, list)
                or len(nodes_by_stop) != len(lines) or not nodes_by_stop or not nodes_by_stop[0]):
            raise ValueError("导入路径的传送安排不完整")
        path, transfers = [], []
        departure = None
        for line, node in zip(lines, nodes_by_stop):
            if node is not None:
                departure = node
            if line not in ignored:
                path.append(line)
                transfers.append(departure)
                departure = None
        check_stations(path)
        if not path:
            return [], {}, []
        stops = validate_drawing(path, spots, ignored)
        if not all(isinstance(s, Spot) for s in stops):
            raise ValueError("导入路径的站点已变化")
        nodes = transfer_nodes(stops[0].world)
        tracks = {}
        origin = transfers[0]
        for i, (s, node) in enumerate(zip(stops, transfers)):
            if node is not None:
                if type(node) is not int or node not in nodes:
                    raise ValueError("导入路径的传送点已失效")
                origin = node
            tracks[s.line] = Route(origin, [nodes[node] if node else stops[i - 1], s])
        if not raw:
            shape = recording_shape(stops, tracks, transfers, data)
            if shape.error:
                raise ValueError(shape.error)
            tracks = {e.knots[-1].line: e for e in shape.edges}
        return path, tracks, transfers
    if data["schema"] != 2:
        raise ValueError("旧路径格式不符")
    path = []
    tracks = {}
    transfers = []
    lookup = {s.line: s for s in spots}
    bridges = set()
    for section in data["sections"]:
        lines = section["lines"]
        cuts = section["cuts"]
        starts = section.get("starts", cuts[:-1])
        node = section["node"]
        samples = [Point.read(p) for p in section["points"]]
        if not lines or len(cuts) != len(lines) + 1 or len(starts) != len(lines):
            raise ValueError("录制分段不完整")
        previous = None
        for i, line in enumerate(lines):
            if line in ignored:
                continue
            s = lookup[line]
            start, end = starts[i], cuts[i + 1]
            if not 0 <= start < end < len(samples) or s.dist(samples[end]) > 12:
                raise ValueError("录制终点偏离当前分布")
            track = Route(node, samples[start : end + 1])
            track.validate(s)
            if i and lines[i - 1] in ignored:
                # Do not fly the old recording back through the skipped stop.
                start_point = tracks[previous].points[-1] if previous is not None else samples[0]
                track = Route(node, [start_point, samples[end]])
                bridges.add(line)
            path.append(line)
            transfers.append(node if previous is None else None)
            tracks[line] = track
            previous = line
    check_stations(path)
    if not path and ignored and data["sections"]:
        return [], {}, []
    validate_drawing(path, spots, ignored)
    if not raw and ("edits" in data or bridges):
        shape = recording_shape([lookup[line] for line in path], tracks, transfers, data)
        if shape.error:
            raise ValueError(shape.error)
        for edge in shape.edges:
            if shape.changed(edge) or edge.knots[-1].line in bridges:
                tracks[edge.knots[-1].line] = edge
    return path, tracks, transfers


def recording_shape(stops, tracks, transfers, document):
    from system_path import Shape

    origins = {s.line: node for s, node in zip(stops, transfers) if node}
    return Shape(stops[0].world, stops[0].pet, 0, stops, origins, recording=(tracks, document))
