"""Daily candidate map, global corridors and explicit skip links.

Source: https://azurpromiliawiki.net/data/map.json, English layer
Daily Chest (possible spots). Coordinates are transformed with model.MAPS.
Only live IDs are used for collection. Wiki IDs remain stable for editing.
"""
import json
from heapq import heappop, heappush
from itertools import combinations, count, pairwise
from functools import lru_cache
from types import SimpleNamespace

import boss_avoid
import chest_routes
import chests
import safe_route
import sharing
import sweep
import terrain_routes
from datetime import date
from following import XYZ
from model import BASE, DATA, transfer_nodes


@lru_cache(None)
def rows(world):
    data = json.loads((BASE / "maps" / "daily_chests.json").read_text("utf8"))
    return data[str(world)]


def read_pad_radius():
    try:
        value = json.loads((DATA / "routes" / "chest-radii.json").read_text("utf8"))
        if isinstance(value, list) and value:  # Legacy [transfer radius, chest radius].
            value = value[0]
        if type(value) is int and 0 <= value <= 2000:
            return value
    except (ValueError, OSError):
        pass
    return 150


def save_pad_radius(pad):
    path = DATA / "routes" / "chest-radii.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    sharing.write_json(path, pad)


def filename(world):
    return DATA / "routes" / f"daily-paths-{world}.json"


def read(world):
    path = filename(world)
    if path.is_file():
        return json.loads(path.read_text("utf8"))
    return {"world": world, "format": "daily-chests-v1", "global": {}, "links": {}}


def save(shape):
    doc = read(shape.world)
    edits = shape.edits(current_only=True)
    if shape.shortcut:
        doc["links"][shape.shortcut] = edits
    else:
        doc["global"] = edits
    filename(shape.world).parent.mkdir(parents=True, exist_ok=True)
    sharing.write_json(filename(shape.world), doc)


def shortcut(a, b):
    return f"{a}>{b}"


def landing_path(world, start, end, zones, *, contacts=True):
    if terrain_routes.DISABLED.is_file():
        return protected_path(world, (start, end), zones)
    bends = terrain_routes.points(world, start, end, return_hint=True)
    if contacts:
        start = terrain_routes.landing(world, start)
        end = terrain_routes.landing(world, end)
    return protected_path(world, (start, *bends, end), zones)


@lru_cache(maxsize=4096)
def protected_path(world, path, zones):
    if not zones:
        return path
    try:
        return tuple(safe_route.guide(list(path), world, zones=zones))
    except boss_avoid.Blocked:
        return ()


class Board:
    def __init__(self, world, active, history, nodes=None, data=None):
        self.world = world
        self.nodes = nodes or transfer_nodes(world)
        self.doc = read(world) if data is None else data
        if not isinstance(self.doc, dict) or not isinstance(self.doc.get("links"), dict) or not isinstance(self.doc.get("global"), dict):
            raise ValueError("每日宝箱路线文件无效")
        if self.doc["format"] != "daily-chests-v1" or self.doc["world"] != world:
            raise ValueError("请选择当前地图的每日宝箱路线")
        self.boxes = {}
        self.numbers = {}
        self.origins = {}
        self.estimated = set()
        for i, (key, node, wiki, estimated, kind, x, y, z) in enumerate(rows(world), 1):
            self.numbers[key] = i
            self.boxes[key] = chests.Chest(world, key, kind, x, y, z)
            if node:
                self.origins[key] = node
            if estimated:
                self.estimated.add(key)
        self.active, self.claimed, self.extra = {}, set(), {}
        seen = {b.id:b for b in history.values() if b.world == world}
        seen.update(active)
        taken = set()
        occupied = set()
        # A new spawn can replace yesterday's entity at the same pin.
        for box in sorted(seen.values(), key=lambda b: (world, b.id) in history):
            location = terrain_routes.position(box)
            if location in occupied:
                continue
            occupied.add(location)
            key = min(self.boxes, key=lambda k: (self.boxes[k].distance(box), abs(self.boxes[k].y-box.y)))
            if key in taken or self.boxes[key].distance(box) > 1:
                if box.id in active and (world, box.id) not in history:
                    self.extra[box.id] = box
                continue
            taken.add(key)
            self.boxes[key] = chests.Chest(world, key, box.kind, box.x, box.y, box.z)
            self.estimated.discard(key)
            if (world, box.id) in history:
                self.claimed.add(key)
            elif box.id in active:
                self.active[key] = box
        self.anchors = {int(k):XYZ(*v) for k,v in self.doc.get("network",{}).get("anchors",{}).items()}
        self.shape = self.build()
        self.links = {}
        for name in self.doc["links"]:
            a, b = map(int, name.split(">"))
            if not a or name != shortcut(a,b):
                raise ValueError("直连编号无效")
            self.links[name] = self.build(a, b).edges[0]
        self.pad_radius = read_pad_radius()
        self.avoid = False
        self.used = set()
        self.used_global = set()
        self.departures = {}
        self.automatic = not terrain_routes.DISABLED.is_file()
        self.system = (self.automatic and not self.doc.get("network")
                       and not self.doc["global"] and not self.doc["links"])
        self.fallback = set()
        self.rebuild_network()

    def anchor(self, key):
        from dataclasses import replace
        box = self.boxes[key] if key in self.boxes else self.extra[key]
        p = self.anchors.get(key,box)
        return replace(box.point,x=p.x,y=p.y,z=p.z)

    def route_contact(self, key, box):
        if self.automatic and (stop := terrain_routes.mounted_stop(self.world, box)):
            return stop
        return terrain_routes.landing(self.world, box) if self.system else box

    def build(self, a=None, b=None):
        name = shortcut(a,b) if a else None
        if a and (a not in self.boxes or b not in self.boxes or self.numbers[a] >= self.numbers[b]):
            raise ValueError("直连终点编号必须大于起点编号")
        ids = [b] if a else list(self.boxes)
        spots = [self.anchor(k) for k in ids]
        origins = {b: a} if a else self.origins
        tracks = {}
        prev = self.anchor(a) if a else None
        generated = not terrain_routes.DISABLED.is_file()
        for spot in spots:
            if not a and spot.line in origins:
                prev = self.nodes[origins[spot.line]]
            bends = terrain_routes.points(self.world, prev, spot, return_hint=True) if generated else ()
            tracks[spot.line] = SimpleNamespace(points=[prev, *bends, spot], generated=generated)
            prev = spot
        edits = self.doc["links"].get(name,{}) if a else self.doc["global"]
        shape = chest_routes.ChestShape(self.world,0,"chests",spots,origins,
                    recording=(tracks, {"schema":3,"edits":edits}))
        if shape.error:
            raise ValueError(shape.error)
        shape.shortcut = name
        shape.alternatives = {}
        if a:
            shape.edges[0].transfer = False
        return shape

    def route(self, avoid):
        """Keep edited corridors together and optimize the remaining daily links."""
        if self.avoid != avoid or self.fallback:
            self.avoid = avoid
            self.rebuild_network()
        self.fallback.clear()
        arrivals = self.shortest()
        self.fallback.update(self.active.keys() - arrivals.keys())
        if self.fallback and not self.system:
            # The global layout may be just a two-point display line. Only
            # edited layouts may depend on its original section geometry.
            self.connect_missing(arrivals)
            arrivals = self.shortest()
        self.used.clear()
        self.used_global.clear()
        self.departures.clear()
        blocks = []
        previous = None
        corridor = []
        pad = None
        fixed = set()
        for name in self.links:
            start, end = map(int, name.split(">"))
            if start in self.active and end in self.active:
                # A shortcut 1 → 3 is dormant while 2 is pending. Keep that
                # run together even if the reverse air route costs less.
                fixed.update(k for k in self.active
                             if self.numbers[start] < self.numbers[k] <= self.numbers[end])
        for key, edge in zip(self.boxes, self.shape.edges, strict=True):
            if key in self.origins:
                corridor, pad = [], self.origins[key]
            corridor.append((key, edge))
            if key not in self.active:
                continue
            if self.system and key not in arrivals:
                # No generated way in. Keep it pending instead of flying the
                # editor's default chord through a rejected wall.
                continue
            box = self.active[key]
            name = shortcut(previous, key)
            if name in self.links:
                self.used.add(name)
                blocks[-1].append((key, box, None, self.links[name].points))
            elif key not in arrivals or any(self.shape.changed(e) for _, e in corridor):
                if key not in arrivals:
                    self.fallback.add(key)
                # Manual global curves must retain their actual starting point.
                if pad is not None:
                    blocks.append([])
                    self.departures[box.id] = corridor[0][0]
                path = []
                for k, e in corridor:
                    self.used_global.add(k)
                    path.extend(e.points[1:] if path else e.points)
                blocks[-1].append((key, box, pad, path))
            elif key in fixed and previous is not None:
                arrival = arrivals[key]
                direct = self.shortest(previous).get(key, arrival)
                _, pad, first, path = min((direct, arrival), key=lambda row: row[0])
                if pad is not None:
                    self.departures[box.id] = first if first > 0 else key
                blocks[-1].append((key, box, pad, path))
            else:
                blocks.append([(key, box, None, None)])
            previous = key
            corridor, pad = [], None
        for key, box in self.extra.items():
            if key in arrivals:
                blocks.append([(key, box, None, None)])
            else:
                self.fallback.add(key)
        remaining = {} if self.system else {k:b for k,b in self.extra.items() if k in self.fallback}
        def extra_legs():
            if not remaining:
                return []
            legs = chests.plan(remaining, self.nodes, avoid)
            result = []
            for leg in legs:
                start = self.nodes[leg.node] if leg.node else result[-1].spot
                a, b = (XYZ(p.x,p.y,p.z) for p in (start,leg.spot))
                path = landing_path(self.world, a, b, chests.approach_zones(leg.spot) if avoid else ())
                if not path:
                    raise boss_avoid.Blocked("没有可用的宝箱接近路线")
                flight = safe_route.Flight(list(path),leg.node is not None)
                seconds = sum(sweep.moving(a,b) for a,b in pairwise(path))
                result.append(sweep.Leg(leg.spot,seconds + (sweep.RECORDING_TRANSFER_SECONDS if leg.node else 0),
                                        leg.node,flight))
            return result
        if not blocks:
            return extra_legs()

        # A block ends at its last chest. The cost inside it is constant, so
        # only the links between blocks affect the best visiting order.
        costs, choices = [], {}
        for i in range(len(blocks) + 1):
            direct = self.shortest(blocks[i][-1][0]) if i < len(blocks) else {}
            row = []
            for j, block in enumerate(blocks):
                key, box, pad, path = block[0]
                if path is not None:
                    row.append(0)  # An edited departure has a fixed cost.
                    continue
                choice = arrivals[key]
                if key in direct:
                    through = direct[key]
                    if self.system and self.checked_paths:
                        # Route cost cannot make an unknown shortcut beat a
                        # fully measured way to the same destination.
                        paths = (through, choice)
                        choice = min(paths, key=lambda row: (self.pending(row[3]), row[0]))
                    elif through[0] <= choice[0]:
                        choice = through
                row.append(choice[0])
                choices[i,j] = choice
            costs.append(tuple(row))

        order = sweep.system_order(tuple(costs))
        result = []
        before = len(blocks)
        for j in order:
            for key, box, pad, path in blocks[j]:
                edited = path is not None
                if path is None:
                    _, pad, first, path = choices[before,j]
                    edited = any((p, q) in self.manual_segments for p, q in pairwise(path))
                    if pad is not None:
                        self.departures[box.id] = first if first > 0 else key
                elif avoid:
                    path = safe_route.guide(path,self.world,zones=chests.approach_zones(box.point))
                flight = self.flight(path, pad is not None, edited=edited)
                seconds = sum(sweep.moving(a,b) for a,b in pairwise(path))
                if pad is not None:
                    seconds += sweep.RECORDING_TRANSFER_SECONDS
                result.append(sweep.Leg(box.point,seconds,pad,flight))
            before = j
        result.extend(extra_legs())
        return result

    def rebuild_network(self):
        spots = {**self.boxes, **self.extra}
        self.network = {key: {} for key in spots}
        self.entries = {node: {} for node in self.nodes}
        self.neighbors = {}
        self.terrain_pairs = {}
        self.pending_paths = set()
        self.checked_paths = set()
        self.checked_routes = set()
        self.walk_gates = {}

        def segment(a, b):
            zones = chests.approach_zones(b.point) if self.avoid else ()
            a = self.anchors.get(a.id,a) if isinstance(a,chests.Chest) else a
            b = self.anchors.get(b.id,b)
            start, end = XYZ(a.x,a.y,a.z), XYZ(b.x,b.y,b.z)
            if start == end:
                return ()
            name = terrain_routes.key(start, end)
            self.terrain_pairs[name] = start, end
            covered = self.automatic and (terrain_routes.mounted_stop(self.world, start)
                                          or terrain_routes.mounted_stop(self.world, end))
            if self.automatic and terrain_routes.obstructed(self.world, start, end):
                return ()
            if self.system and any(terrain_routes.changed_contacts(self.world, terrain_routes.key(a, b))
                                   for a, b in terrain_routes.pieces(self.world, start, end)):
                # A different leg moved the shared stop. Keep this pair in
                # the generation queue, never fly its new unchecked chord.
                return ()
            if ((self.system or covered) and not terrain_routes.known(self.world, start, end)
                    and (terrain_routes.obstructed(self.world, end, start)
                         or not terrain_routes.known(self.world, end, start))):
                # No route is different from an explicitly checked straight
                # one. The missing pair stays on the generation queue.
                return ()
            path = landing_path(self.world, start, end, zones, contacts=self.system or covered)
            if covered and path != terrain_routes.corridor(self.world, start, end):
                return ()  # Never replace the covered entrance with a new avoidance chord.
            if self.system and path:
                if (terrain_routes.verified(self.world, start, end)
                        and path == terrain_routes.corridor(self.world, start, end)):
                    self.checked_paths.add(path)
                else:
                    self.pending_paths.add(path)
            return path

        from chest_graph import install, pair
        install(self)
        self.manual_segments = {(p, q) for graph in (self.entries, self.network)
                                for links in graph.values() for path in links.values()
                                for p, q in pairwise(path)}
        removed = {pair(a, b) for a, b in self.doc.get("network", {}).get("removed", [])}

        # Start with the user's connected components, including hand-drawn vertices.
        # Kruskal adds only the shortest missing links, never a deleted edge.
        parent = {k: k for k in self.network}

        def root(k):
            while parent[k] != k:
                parent[k] = parent[parent[k]]
                k = parent[k]
            return k

        for a, links in self.network.items():
            for b in links:
                parent[root(a)] = root(b)
        points = {k: self.anchors.get(k, box) for k, box in spots.items()}

        def flat_squared(a, b):
            return (a.x - b.x) ** 2 + (a.z - b.z) ** 2

        def distance(a, b):
            return flat_squared(a,b) + ((a.y - b.y) ** 2 if self.automatic else 0)

        candidates = sorted((distance(points[a], points[b]), a, b)
                            for a, b in combinations(sorted(spots), 2))
        # The straight length is a lower bound. Reinsert a candidate with its
        # full bidirectional cost before allowing it to join two components.
        # This avoids selecting a short vertical chord through a cave ceiling.
        queue = [(d, a, b, None) for d, a, b in candidates]
        while queue:
            bound, a, b, paths = heappop(queue)
            if root(a) == root(b) or (a, b) in removed:
                continue
            if paths is None:
                forward = segment(spots[a], spots[b])
                reverse = segment(spots[b], spots[a])
                if not forward or not reverse:
                    continue
                if self.automatic:
                    length = max(sum(p.distance(q) for p, q in pairwise(path)) for path in (forward, reverse))
                    if length ** 2 > bound + 1e-6:
                        heappush(queue, (length ** 2, a, b, (forward, reverse)))
                        continue
            else:
                forward, reverse = paths
            self.network[a][b] = forward
            self.network[b][a] = reverse
            self.neighbors[a, b] = forward
            parent[root(a)] = root(b)

        if self.system:
            # On a ridge, one approach may end on foot while the other
            # starts above a different ledge. The tree connects the pins,
            # not necessarily the two gates in the air. Offer a known link
            # around such a relay, without drawing a new straight chord.
            for relay, links in tuple(self.network.items()):
                if len(links) < 2:
                    continue
                for left, right in combinations(tuple(links), 2):
                    if right in self.network[left]:
                        continue
                    for a, b in ((left, right), (right, left)):
                        incoming = self.network[a].get(relay)
                        if not incoming:
                            continue
                        outgoing = links[b]
                        arrival = terrain_routes.walk_in(self.world, incoming)
                        launch = terrain_routes.walk_out(self.world, outgoing)
                        if arrival is None and launch is None:
                            continue
                        if (arrival is not None and launch is not None and
                                incoming[arrival].distance(outgoing[launch+1]) <= .02):
                            continue
                        if path := segment(spots[a], spots[b]):
                            self.network[a][b] = path

        # Respect the requested landing radius. Only a component without any
        # entrance needs one nearest usable landing outside it.
        served = {root(k) for entries in self.entries.values() for k in entries}
        landings = []
        entrances = terrain_routes.catalog(self.world).get("exits", {}) if self.system else {}
        for n in self.nodes.values():
            if n.unlocked is False or n.id in sweep.BORDERS:
                continue
            for k, box in spots.items():
                if (k in self.entries[n.id] or (f"p{n.id}", k) in removed
                        or not sweep.usable_landing(n.id, box.point)):
                    continue
                d = flat_squared(n, points[k])
                # A measured cave mouth is an airborne relay. The radius
                # applies to that entrance, but the route cost still includes
                # the complete journey through the cave to the chest.
                if entrances and k in self.active:
                    entrance = entrances.get(terrain_routes.position(points[k]))
                    if entrance:
                        entry = flat_squared(n, XYZ(*entrance))
                        if (entry < d and entry <= self.pad_radius ** 2
                                and terrain_routes.verified(self.world, n, points[k])):
                            d = entry
                landings.append((d, n.id, k))
        fallback_entries = {}
        for d, node, k in sorted(landings):
            if d > self.pad_radius ** 2 and root(k) in served:
                continue
            if path := segment(self.nodes[node], spots[k]):
                # A legacy walking tail can strand a mounted route at an
                # offset gate. Prefer a flight as the component's only entry.
                if (self.system and d > self.pad_radius ** 2
                        and terrain_routes.walk_in(self.world, path) is not None):
                    fallback_entries.setdefault(root(k), (node, k, path))
                    continue
                self.entries[node][k] = path
                served.add(root(k))
        for component, (node, k, path) in fallback_entries.items():
            if component not in served:
                self.entries[node][k] = path
        self.candidates = {n:list(paths.values()) for n,paths in self.entries.items()}
        if self.automatic:
            # A spanning tree keeps the editor readable, but forcing today's
            # few active boxes through it can send the rider across a mountain.
            # Also price direct active links, without bypassing a hand-wired
            # network, deleted edges or a deliberately fixed corridor.
            active = set(self.active) | set(self.extra)
            if self.system:
                # A checked pad-to-destination flight may bypass a relay, but
                # only when the relay itself is within the user's pad radius.
                # Do not connect a far pad just because a path file exists.
                by_position = {terrain_routes.position(p): k for k, p in points.items()}
                pads = {terrain_routes.position(p): n for n, p in self.nodes.items()}
                for name, via in terrain_routes.catalog(self.world).get("flyovers", {}).items():
                    start, end = terrain_routes.endpoints(name)
                    node = pads.get(terrain_routes.position(start))
                    relay = by_position.get(via)
                    dst = by_position.get(terrain_routes.position(end))
                    if (node is None or relay not in self.entries[node] or dst not in active
                            or relay in active or dst in self.entries[node]
                            or terrain_routes.generation_pending(self.world, name)
                            or not terrain_routes.known(self.world, start, end)):
                        continue
                    if path := segment(self.nodes[node], spots[dst]):
                        self.entries[node][dst] = path
                arrivals = self.shortest()
                for d, a, b in candidates:
                    if a not in active and b not in active:
                        continue
                    for src, dst in ((a, b), (b, a)):
                        if dst in self.network[src]:
                            continue
                        # A claimed chest can still be the first bend after a
                        # transfer. Keep confirmed shortcuts from it available.
                        if src not in active or dst not in active:
                            if (dst not in active or not terrain_routes.verified(
                                    self.world, points[src], points[dst])):
                                continue
                        # A straight chord is already a lower bound. There is
                        # no reason to query it if a transfer wins even then.
                        if dst in arrivals and d >= (arrivals[dst][0] * sweep.CRUISE_SPEED) ** 2:
                            continue
                        path = segment(spots[src], spots[dst])
                        if not path:
                            continue
                        # Keep this pair queued for a survey. An unmeasured
                        # chord must not undercut a known way around a wall.
                        start, end = points[src], points[dst]
                        if (terrain_routes.known(self.world, start, end)
                                or terrain_routes.known(self.world, end, start)):
                            self.network[src][dst] = path

    def connect_missing(self, reachable):
        """Bridge disconnected runs with the global path up to the nearest
        reachable chest on each side. Keep these out of the radius preview."""
        keys = list(self.boxes)
        removed = {tuple(v) for v in self.doc.get("network",{}).get("removed",[])}
        for key in self.fallback:
            start = self.numbers[key] - 1
            lo = hi = start
            while lo and keys[lo] not in self.origins and keys[lo-1] not in reachable:
                lo -= 1
            while (hi+1 < len(keys) and keys[hi+1] not in self.origins
                   and keys[hi+1] not in reachable):
                hi += 1
            if hi+1 < len(keys) and keys[hi+1] not in self.origins:
                hi += 1
            for i in range(lo,hi+1):
                dest = keys[i]
                edge = self.shape.edges[i]
                pair = ((f"p{self.origins[dest]}",dest) if dest in self.origins
                        else tuple(sorted((keys[i-1],dest))))
                if pair in removed:
                    continue
                points = edge.points
                if self.avoid:
                    points = safe_route.guide(points,self.world,
                                zones=chests.approach_zones(self.boxes[dest].point))
                if dest in self.origins:
                    self.entries[self.origins[dest]][dest] = tuple(points)
                else:
                    source = keys[i-1]
                    self.network[source][dest] = tuple(points)
                    reverse = list(reversed(edge.points))
                    if self.avoid:
                        reverse = safe_route.guide(reverse,self.world,
                                      zones=chests.approach_zones(self.boxes[source].point))
                    self.network[dest][source] = tuple(reverse)

    def pending(self, path):
        # Retain the result of the sweep-constrained search. At a relay the
        # shortened vertical overlap isn't an independent saved edge.
        return self.system and tuple(path) not in self.checked_routes

    def flight(self, path, transfer, *, edited=False):
        pending = not edited and self.pending(path)
        return safe_route.Flight(list(path),transfer,edited=edited,pending_terrain=pending)

    def restart(self, ident, *, excluded=()):
        """Use an entire saved approach when transferring in the middle of a run."""
        key = next((k for k,b in self.active.items() if b.id == ident), ident)
        arrival = self.shortest(excluded=excluded).get(key)
        if arrival is None:
            raise chests.RetrySegment("没有可用的宝箱传送路线")
        _, node, _, path = arrival
        if not path or path[0].flat(self.nodes[node]) > 0.02:
            raise chests.RetrySegment("未找到从传送点出发的完整路线")
        edited = any(edge in self.manual_segments for edge in pairwise(path))
        return node, self.flight(path, True, edited=edited)

    def shortest(self, source=None, *, excluded=()):
        """Prefer a fully swept route. Compare real 3D lengths within each class."""
        routes = self._shortest(source, excluded)
        if self.system and self.checked_paths:
            checked = self._shortest(source, excluded, checked_only=True)
            self.checked_routes.update(row[3] for row in checked.values())
            routes.update(checked)
        return routes

    def _shortest(self, source, excluded, *, checked_only=False):
        """Price landings only at destinations, retaining the approach for each one."""
        best, queue, arrivals = {}, [], {}
        serial = count()

        def enqueue(key, gate, cost, pad, first, path):
            # Distinct approach heights have different onward costs. The
            # cheapest way to collect here need not be the cheapest way past.
            state = key, gate
            if state in arrivals and arrivals[state] <= cost:
                return
            arrivals[state] = cost
            heappush(queue, (cost, next(serial), state, pad, first, path))

        def gate(pin, point):
            # Only join two existing vertical columns. Never invent a lateral
            # shortcut through rock, or remove part of a hand-drawn curve.
            return point.flat(pin) <= 0.02 and terrain_routes.air_gate(pin, point)

        def offer(key, cost, pad, first, prefix, segment, airborne=False):
            if checked_only and segment not in self.checked_paths:
                return
            automatic = (self.automatic and len(segment) > 2
                         and not (self.manual_segments and any(
                             edge in self.manual_segments for edge in pairwise(segment))))
            walk = None
            if automatic and self.system:
                if segment not in self.walk_gates:
                    arrival = terrain_routes.walk_in(self.world, segment)
                    departure = terrain_routes.walk_out(self.world, segment)
                    tail = None if arrival is None else (segment[arrival], segment[arrival:])
                    self.walk_gates[segment] = departure, tail
                launch, walk = self.walk_gates[segment]
                if prefix and launch is not None:
                    # A ground section serves the chest, not an unused
                    # relay. Join the actual surveyed gate on both sides.
                    if not airborne or prefix[-1].distance(segment[launch+1]) > 0.02:
                        return
                    segment = segment[launch+1:]
                elif airborne and prefix[-1].flat(segment[0]) > 0.02:
                    # Never invent a chord from an offset dismount to the pin.
                    return
                elif airborne and gate(segment[0], segment[1]):
                    segment = segment[1:]
            elif airborne and automatic and gate(segment[0], segment[1]):
                segment = segment[1:]
            if prefix:
                # Different heights share a portion of the same verified
                # column. Fly only the difference, without touching the pin.
                if prefix[-1].distance(segment[0]) < 0.02:
                    segment = segment[1:]
                segment = (prefix[-1], *segment)
            cost += sum(sweep.moving(a, b) for a, b in pairwise(segment))
            path = prefix[:-1] + segment
            if self.system and walk is None and not self.manual_segments:
                # Two corridors can share an entire tunnel in reverse.
                # Price the actual remaining edges before comparing arrivals.
                simple = terrain_routes.erase_loops(path)
                if len(simple) < len(path):
                    if len(simple) < 2:
                        return
                    path = segment = simple
                    cost = (sweep.RECORDING_TRANSFER_SECONDS if pad is not None else 0)
                    cost += sum(sweep.moving(a, b) for a, b in pairwise(path))
            if key not in best or cost < best[key][0]:
                best[key] = cost, pad, first, path
            if walk is not None:
                top, tail = walk
                onward = cost - sum(sweep.moving(a, b) for a, b in pairwise(tail))
                enqueue(key, top, onward, pad, first, path[:len(path)-len(tail)+1])
            elif automatic and len(segment) >= 2 and gate(segment[-1], segment[-2]):
                top = segment[-2]
                enqueue(key, top, cost - sweep.moving(top, segment[-1]), pad, first, path[:-1])
            else:
                enqueue(key, None, cost, pad, first, path)

        if source is None:
            for node, entries in self.entries.items():
                if node in excluded:
                    continue
                for key, path in entries.items():
                    offer(key, sweep.RECORDING_TRANSFER_SECONDS, node, key, (), path)
        else:
            best[source] = (0, None, source, ())
            enqueue(source, None, 0, None, source, ())
        while queue:
            cost, _, state, pad, first, path = heappop(queue)
            if cost != arrivals[state]:
                continue
            key, top = state
            for dest, segment in self.network[key].items():
                offer(dest, cost, pad, first, path, segment, top is not None)
        return best

    def landing_paths(self):
        return self.candidates

    def dim_paths(self):
        return [*self.neighbors.values(),
                *(e.points for key,e in zip(self.boxes,self.shape.edges)
                  if self.shape.changed(e) and key not in self.used_global),
                *(e.points for name,e in self.links.items() if name not in self.used)]

    def live_numbers(self):
        return {**{box.id:self.numbers[key] for key,box in self.active.items()},
                **{key:i for i,key in enumerate(self.extra,len(self.boxes)+1)}}

    def display(self, chart, legs, *, overlay=False):
        chart.landing_paths = self.landing_paths()
        chart.dim_paths = self.dim_paths()
        chart.inactive, chart.ignored, chart.chest_numbers = set(), set(), {}
        if overlay:
            chart.nodes.update(self.nodes)
        if not overlay:
            from route_view import display_legs
            edges = dict(zip(self.boxes, self.shape.edges))
            chart.spots, chart.overview, chart.transfers = [], [], {}
            chart.nodes = dict(self.nodes)
            chart.daily_legs = legs
            chart.daily_numbers = self.live_numbers()
            previous = None
            for leg in legs:
                first = self.departures.get(leg.spot.line, leg.spot.line)
                if leg.node:
                    previous = self.nodes[leg.node]
                    chart.transfers[first] = previous
                    chart.nodes[leg.node] = previous
                path = leg.recording.points if leg.recording else [previous,leg.spot]
                entry = self.entries.get(leg.node, {}).get(first)
                # An edited continuation can replace the offset landing with
                # the actual pin while retaining every bend of the transfer.
                if entry and (tuple(path[:len(entry)]) == entry or (
                        len(path) >= len(entry) and tuple(path[:len(entry)-1]) == entry[:-1]
                        and first in self.boxes and self.boxes[first].distance(path[len(entry)-1]) < .02
                )):
                    # A generated lift is a bend, not a pickup. The landing
                    # indicator ends at the first actual chest on this run.
                    chart.overview.append((path[:len(entry)], True, False))
                    if len(path) > len(entry):
                        chart.overview.append((path[len(entry)-1:], False, False))
                else:
                    for points, transfer in display_legs(edges.get(first), bool(leg.node), path):
                        chart.overview.append((points, transfer, False))
                previous = leg.spot
        from dataclasses import replace
        for key,box in self.boxes.items():
            if overlay and key in self.active:
                continue
            line = -key if overlay else key
            chart.chest_numbers[line] = self.numbers[key]
            if key in self.claimed:
                chart.ignored.add(line)
            elif key not in self.active:
                chart.inactive.add(line)
            chart.spots.append(replace(self.anchor(key),line=line))
        if not overlay:
            for key,box in self.extra.items():
                chart.spots.append(self.anchor(key))
                chart.chest_numbers[key] = len(chart.spots)
            chart.route = list(chart.spots)



def supports(world, nodes):
    return world in (100, 101) and all(not r[1] or r[1] in nodes for r in rows(world))


def cached(world):
    """Distinguish an empty live list from a map we have not observed today."""
    try:
        doc = json.loads((DATA / "chest-overview.json").read_text("utf8"))
        if doc["day"] == date.today().isoformat():
            active = {b["id"]: chests.Chest(**b) for b in doc["maps"][str(world)]}
            claimed = {(world,b["id"]): chests.Chest(**b)
                       for b in doc.get("claimed", []) if b["world"] == world}
            return active, claimed
    except (ValueError, OSError, KeyError, TypeError):
        pass
    return None, {}
