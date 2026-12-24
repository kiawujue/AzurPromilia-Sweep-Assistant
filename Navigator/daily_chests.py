"""Daily candidate map, global corridors and explicit skip links.

Source: https://azurpromiliawiki.net/data/map.json, English layer
Daily Chest (possible spots). Coordinates are transformed with model.MAPS.
Only live IDs are used for collection. Wiki IDs remain stable for editing.
"""
import json
from heapq import heappop, heappush
from itertools import combinations, pairwise
from functools import lru_cache
from types import SimpleNamespace

import boss_avoid
import chest_routes
import chests
import safe_route
import sharing
import sweep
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


@lru_cache(maxsize=4096)
def landing_path(world, start, end, zones):
    if not zones:
        return (start,end)
    try:
        return tuple(safe_route.guide([start,end], world, zones=zones))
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
        for box in seen.values():
            key = min(self.boxes, key=lambda k: self.boxes[k].distance(box))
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
        self.fallback = set()
        self.rebuild_network()

    def anchor(self, key):
        from dataclasses import replace
        box = self.boxes[key] if key in self.boxes else self.extra[key]
        p = self.anchors.get(key,box)
        return replace(box.point,x=p.x,y=p.y,z=p.z)

    def build(self, a=None, b=None):
        name = shortcut(a,b) if a else None
        if a and (a not in self.boxes or b not in self.boxes or self.numbers[a] >= self.numbers[b]):
            raise ValueError("直连终点编号必须大于起点编号")
        ids = [b] if a else list(self.boxes)
        spots = [self.anchor(k) for k in ids]
        origins = {b: a} if a else self.origins
        tracks = {}
        prev = self.anchor(a) if a else None
        for spot in spots:
            if not a and spot.line in origins:
                prev = self.nodes[origins[spot.line]]
            tracks[spot.line] = SimpleNamespace(points=[prev, spot])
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
        if self.fallback:
            self.connect_missing(arrivals)
            arrivals = self.shortest()
        self.used.clear()
        self.used_global.clear()
        self.departures.clear()
        blocks = []
        previous = None
        corridor = []
        pad = None
        for key, edge in zip(self.boxes, self.shape.edges, strict=True):
            if key in self.origins:
                corridor, pad = [], self.origins[key]
            corridor.append((key, edge))
            if key not in self.active:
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
            else:
                blocks.append([(key, box, None, None)])
            previous = key
            corridor, pad = [], None
        for key, box in self.extra.items():
            if key in arrivals:
                blocks.append([(key, box, None, None)])
            else:
                self.fallback.add(key)
        remaining = {k:b for k,b in self.extra.items() if k in self.fallback}
        def extra_legs():
            if not remaining:
                return []
            legs = chests.plan(remaining, self.nodes, avoid)
            result = []
            for leg in legs:
                start = self.nodes[leg.node] if leg.node else result[-1].spot
                path = [XYZ(p.x,p.y,p.z) for p in (start,leg.spot)]
                if avoid:
                    path = safe_route.guide(path,self.world,zones=chests.approach_zones(leg.spot))
                flight = safe_route.Flight(path,leg.node is not None,edited=True)
                result.append(sweep.Leg(leg.spot,leg.seconds,leg.node,flight))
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
                if key in direct and direct[key][0] <= choice[0]:
                    choice = direct[key]
                row.append(choice[0])
                choices[i,j] = choice
            costs.append(tuple(row))

        order = sweep.system_order(tuple(costs))
        result = []
        before = len(blocks)
        for j in order:
            for key, box, pad, path in blocks[j]:
                if path is None:
                    _, pad, first, path = choices[before,j]
                    if pad is not None:
                        self.departures[box.id] = first if first > 0 else key
                elif avoid:
                    path = safe_route.guide(path,self.world,zones=chests.approach_zones(box.point))
                flight = safe_route.Flight(list(path),pad is not None,edited=True)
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

        def segment(a, b):
            zones = chests.approach_zones(b.point) if self.avoid else ()
            a = self.anchors.get(a.id,a) if isinstance(a,chests.Chest) else a
            b = self.anchors.get(b.id,b)
            return landing_path(self.world, XYZ(a.x,a.y,a.z), XYZ(b.x,b.y,b.z), zones)

        from chest_graph import install, pair
        install(self)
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

        def distance(a, b):
            return (a.x - b.x) ** 2 + (a.z - b.z) ** 2

        candidates = sorted((distance(points[a], points[b]), a, b)
                            for a, b in combinations(sorted(spots), 2))
        for _, a, b in candidates:
            if root(a) == root(b) or (a, b) in removed:
                continue
            forward = segment(spots[a], spots[b])
            reverse = segment(spots[b], spots[a])
            if forward and reverse:
                self.network[a][b] = forward
                self.network[b][a] = reverse
                self.neighbors[a, b] = forward
                parent[root(a)] = root(b)

        # Respect the requested landing radius. Only a component without any
        # entrance needs one nearest usable landing outside it.
        served = {root(k) for entries in self.entries.values() for k in entries}
        landings = []
        for n in self.nodes.values():
            if n.unlocked is False or n.id in sweep.BORDERS:
                continue
            for k, box in spots.items():
                if (k in self.entries[n.id] or (f"p{n.id}", k) in removed
                        or not sweep.usable_landing(n.id, box.point)):
                    continue
                landings.append((distance(n, points[k]), n.id, k))
        for d, node, k in sorted(landings):
            if d > self.pad_radius ** 2 and root(k) in served:
                continue
            if path := segment(self.nodes[node], spots[k]):
                self.entries[node][k] = path
                served.add(root(k))
        self.candidates = {n:list(paths.values()) for n,paths in self.entries.items()}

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

    def shortest(self, source=None):
        """Time to each chest from any landing or the previous pickup."""
        best, queue = {}, []

        def offer(key, cost, pad, first, prefix, segment):
            cost += sum(sweep.moving(a,b) for a,b in pairwise(segment))
            if key not in best or cost < best[key][0]:
                best[key] = cost, pad, first, prefix[:-1] + segment
                heappush(queue,(cost,key))

        if source is None:
            for node, entries in self.entries.items():
                for key, path in entries.items():
                    offer(key, sweep.RECORDING_TRANSFER_SECONDS, node, key, (), path)
        else:
            best[source] = (0, None, source, ())
            heappush(queue,(0,source))
        while queue:
            cost, key = heappop(queue)
            if cost != best[key][0]:
                continue
            _, pad, first, path = best[key]
            for dest, segment in self.network[key].items():
                offer(dest, cost, pad, first, path, segment)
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
