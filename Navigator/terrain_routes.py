"""Directed air-graph geometry. The optimizer still owns the order of stops."""

import json
import math
from functools import lru_cache
from hashlib import sha256

from following import FLIGHT_HEIGHT, MOUNT_DISTANCE, XYZ
from userdata import BASE, DATA

VERSION = 2
FOLDER = DATA / "routes"
DISABLED = FOLDER / "disable-auto-avoidance"
ALTITUDE = 5.5
CHEST_KEY_HEIGHT = 5.0


def key(a, b):
    return f"{position(a)},{position(b)}"


def position(p):
    return f"{p.x:.3f},{p.y:.3f},{p.z:.3f}"


def erase_loops(points):
    """Splice only at an identical 3D vertex. Every surviving edge already existed."""
    chain, index = [], {}
    for p in points:
        key = p.x, p.y, p.z
        if key in index:
            while len(chain) > index[key] + 1:
                q = chain.pop()
                del index[q.x, q.y, q.z]
        else:
            index[key] = len(chain)
            chain.append(p)
    return tuple(chain)


@lru_cache(maxsize=8)
def _filenames(base, folder, world):
    return (base / "maps" / f"air_routes_{world}.json",
            folder / f"air-routes-v{VERSION}-{world}.json")


def cache_file(world):
    return _filenames(BASE, FOLDER, world)[1]


@lru_cache(maxsize=4)
def _read(file, world):
    try:
        doc = json.loads(file.read_text("utf8"))
        if doc["version"] == VERSION and doc["world"] == world and isinstance(doc["paths"], dict):
            return doc
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {"paths": {}}


@lru_cache(maxsize=2)
def atlas(world):
    return catalog(world)["paths"]


def catalog(world):
    return _read(_filenames(BASE, FOLDER, world)[0], world)


def endpoints(name):
    x, y, z, u, v, w = map(float, name.split(","))
    return XYZ(x, y, z), XYZ(u, v, w)


def passages(world):
    return catalog(world).get("passages", {})


def pending_pairs(world, *, include_refine=True):
    """Include inactive pages so entering the map or cave is enough to retry."""
    data = catalog(world)
    for name in data.get("low_roofs", ()):
        if needs_survey(world, name):
            yield endpoints(name)
    for field in (("refine", "provisional") if include_refine else ("provisional",)):
        for name in data.get(field, ()):
            if needs_survey(world, name):
                yield endpoints(name)
    for name, alternatives in passages(world).items():
        if alternatives or generation_pending(world, name):
            yield endpoints(name)
    for name in data.get("local", ()):
        if needs_survey(world, name):
            yield endpoints(name)


def needs_survey(world, name):
    if name not in additions(world):
        return True
    # Earlier geometry caches contain no information about the rider's
    # clearance. Preserve them for preview while scheduling a new check.
    cache = _read(cache_file(world), world)
    revision = catalog(world).get("body", 0)
    return (name in cache.get("graph", {}) or
            bool(revision and cache.get("checked", {}).get(name) != revision))


def provisional(data, name):
    return any(name in data.get(group, ()) for group in ("local", "low_roofs", "provisional", "refine", "partial"))


def generation_pending(world, name):
    """An installed route is final unless the atlas marks it as provisional."""
    if blocked(world, name) or changed_contacts(world, name):
        return True
    if not needs_survey(world, name):
        return False
    if uses_local_path(world, name) or name not in atlas(world):
        return True
    data = catalog(world)
    return data.get("direct_baselines", False) or provisional(data, name)


def survey_path(world, a, b):
    """Split only for local generation. A long air chord can span several tiles."""
    path = corridor(world, a, b)
    if key(a, b) in passages(world):
        return path
    return survey_samples(path)


def survey_samples(path):
    from following import mix

    result = [path[0]]
    for start, end in zip(path, path[1:]):
        count = max(1, math.ceil(start.flat(end) / 72))
        result.extend(mix(start, end, i / count) for i in range(1, count))
        result.append(end)
    return tuple(result)


def passage_edges(world, points):
    # Key the completed part by actual geometry. A changed bend, or a new
    # rider envelope version, leaves just the affected edges outstanding.
    revision = catalog(world).get("body", 0)
    return {f"{revision}/{key(a, b)}" for a, b in zip(points, points[1:])}


def passage_done(world, name, points):
    done = _read(cache_file(world), world).get("passage_edges", {}).get(name, ())
    return passage_edges(world, points).issubset(done)


def finish_passage(world, name, points):
    from route_preview import write

    cache = _read(cache_file(world), world)
    coverage = dict(cache.get("passage_edges", {}))
    valid = passage_edges(world, survey_path(world, *endpoints(name)))
    # A single validated shortcut can cover several survey intervals.
    checked = points if name in passages(world) else survey_samples(points)
    done = (set(coverage.get(name, ())) | passage_edges(world, checked)) & valid
    coverage[name] = sorted(done)
    doc = dict(cache, version=VERSION, world=world, passage_edges=coverage)
    if valid and done == valid and name not in passages(world):
        a, b = endpoints(name)
        doc["contacts"] = {**cache.get("contacts", {}), name: key(landing(world, a), landing(world, b))}
        if name not in additions(world):
            doc["paths"] = {**additions(world), name: atlas(world)[name]}
        doc["checked"] = {**cache.get("checked", {}), name: catalog(world).get("body", 0)}
        doc["graph"] = {k: v for k, v in cache.get("graph", {}).items() if k != name}
        doc["blocked"] = {k: v for k, v in cache.get("blocked", {}).items() if k != name}
    write(cache_file(world), json.dumps(doc, allow_nan=False, separators=(",", ":")))
    additions(world).update(doc["paths"])
    cache.update(doc, paths=additions(world))


def wants_graph(world, name):
    data = catalog(world)
    if name not in data.get("refine", ()) and name not in data.get("provisional", ()):
        return False
    # A remote graph is useful once. Keep it in the local survey queue until
    # the actual swept boxes, including takeoff and landing, have cleared it.
    cache = _read(cache_file(world), world)
    return (cache.get("graph", {}).get(name) != data.get("body", 0)
            and not blocked(world, name)
            and not any(edge.startswith(f"{data.get('body', 0)}/")
                        for edge in cache.get("passage_edges", {}).get(name, ()))
            and needs_survey(world, name))


def awaiting_local(world, a, b):
    """An air graph passing a low cave mouth is only a hint until locally swept."""
    roofs = catalog(world).get("low_roofs", ())
    if not roofs or a.y is None or b.y is None:
        return False
    name = key(a, b)
    return name in roofs and needs_survey(world, name)


@lru_cache(maxsize=2)
def additions(world):
    cache = _read(cache_file(world), world)
    paths = cache["paths"]
    data = catalog(world)
    revision = data.get("body", 0)
    if revision and paths:
        # Versioned local sweeps may improve the atlas. A stale result for
        # the same two markers must not put a replaced corner back. Keep
        # unique off-atlas geometry available for preview and regeneration.
        checked, graph = cache.get("checked", {}), cache.get("graph", {})
        for name in paths.keys() & data.get("paths", {}).keys():
            if checked.get(name) == revision:
                continue
            # A graph hint can predate a corrected flight in the same body
            # revision. Keep local measurements, including unfinished sweeps,
            # but never let an untouched remote hint undo a final atlas route.
            if (graph.get(name) != revision
                    or (not cache.get("passage_edges", {}).get(name)
                        and name not in cache.get("contacts", {})
                        and not provisional(data, name))):
                del paths[name]
    return paths


def mounted_stop(world, p):
    """A surveyed airborne interaction point, keyed by the actual chest."""
    if p.y is None:
        return None
    stops = catalog(world).get("mounted_stops")
    row = stops and stops.get(position(p))
    return XYZ(*row) if row else None


def has_endpoint(world, p):
    """A measured or rejected live pin must take precedence over an estimate."""
    name = position(p)
    for table in (catalog(world), _read(cache_file(world), world)):
        if name in table.get("landings", {}) or name in table.get("mounted_stops", {}):
            return True
        for field in ("paths", "blocked"):
            if any(edge.startswith(name + ",") or edge.endswith("," + name)
                   for edge in table.get(field, {})):
                return True
    return False


def connects_hover(stop, gate):
    """Only a short, level approach may connect to a covered interaction."""
    return gate.flat(stop) <= 6 and abs(gate.y - stop.y) <= 1.5


def landing(world, p):
    """Keep the catalogue ID even when the marker lies slightly underground."""
    if p.y is None:
        return p
    if stop := mounted_stop(world, p):
        return stop
    name = position(p)
    data, cache = catalog(world), _read(cache_file(world), world)
    # A former sweep may stop on a roof or too close to a branch. Retire
    # that one contact, while retaining any different local measurement.
    retired = data.get("superseded_landings", {}).get(name)
    newer = ((data.get("body", 0) and cache.get("landing_revision", {}).get(name) != data["body"])
             or (retired is not None and retired == cache.get("landings", {}).get(name)))
    for table in ((data, cache) if newer else (cache, data)):
        try:
            pos = XYZ(*table["landings"][name])
            # Old local sweeps could save a clear roof above an interaction.
            # Transfer pads and ordinary route markers can be on higher decks.
            if (table is cache and pos.y - p.y > CHEST_KEY_HEIGHT
                    and name in cache.get("hover_pins", ())):
                continue
            if pos.flat(p) <= 3.02 and -0.02 <= pos.y - p.y <= 8.02:
                return pos
        except (TypeError, ValueError, KeyError, OverflowError):
            continue
    return p


def hover_stops(world):
    """Include only current generated chest stops and fixed atlas stops."""
    data = catalog(world)
    stops = {name: XYZ(*row) for name, row in data.get("mounted_stops", {}).items()}
    cache = _read(cache_file(world), world)
    local = set(cache.get("hover_pins", ()))
    for name in local.union(data.get("hover_pins", ())):
        if name in stops:
            continue
        pin = XYZ(*map(float, name.split(",")))
        contact = landing(world, pin)
        # A bundled hover is valid at its recorded position only. Do not
        # put a newly surveyed ground entrance into precision flight mode.
        if name not in local and data.get("landings", {}).get(name) != [contact.x, contact.y, contact.z]:
            continue
        if contact.distance(pin) > .01 and abs(contact.y - pin.y) <= CHEST_KEY_HEIGHT:
            stops[name] = contact
    return stops


def uses_local_path(world, name):
    """Keep local measurements except for an exact, known failed sweep."""
    local = additions(world)
    if name not in local:
        return False
    data = catalog(world)
    contacts = data.get("contacts", {}).get(name)
    if not contacts or name not in atlas(world) or provisional(data, name):
        return True
    # A collision sweep can miss a low branch. Only retire the exact
    # sequence that failed in flight. A later re-survey with even one
    # different bend still wins and the local file is never rewritten.
    if not needs_survey(world, name) and data.get("superseded", {}).get(name) != local[name]:
        previous = _read(cache_file(world), world).get("contacts", {}).get(name)
        if not previous or previous == contacts:
            return True
    # Compare the two physical stops, not just the marker IDs. A different
    # landing still needs a local sweep. Keep the partial work in the cache.
    a, b = endpoints(name)
    return contacts != key(landing(world, a), landing(world, b))


def changed_contacts(world, name):
    """A shared landing can move after another corridor has been checked."""
    cache = _read(cache_file(world), world)
    if uses_local_path(world, name):
        previous = cache.get("contacts", {}).get(name)
        if previous is None:
            return False
        a, b = endpoints(name)
    else:
        data = catalog(world)
        previous = data.get("contacts", {}).get(name)
        if name not in data.get("paths", {}) or not (previous or cache.get("landings")):
            return False
        a, b = endpoints(name)
        def original(pin):
            row = data.get("landings", {}).get(position(pin))
            return mounted_stop(world, pin) or (XYZ(*row) if row else pin)
        if not previous:
            previous = key(original(a), original(b))
    return previous != key(landing(world, a), landing(world, b))


def pieces(world, a, b):
    """The air graph cannot see underground. Request its outdoor part separately."""
    exits = catalog(world).get("exits", {})
    if exits and a.y is not None and b.y is not None:
        left, right = exits.get(position(a)), exits.get(position(b))
        if bool(left) != bool(right):
            gate = XYZ(*(left or right))
            if gate.distance(a) > 0.02 and gate.distance(b) > 0.02:
                return ((a, gate), (gate, b))
    return ((a, b),)


def candidate(world, a, b):
    """Use the return path as a hint until this direction has its own survey."""
    if a.y is None or b.y is None:
        return ()
    name = key(a, b)
    if name in additions(world) or name in atlas(world):
        return bends(world, a, b)
    return tuple(reversed(bends(world, b, a)))


def points(world, a, b, *, return_hint=False):
    # Only a two-way chest link may borrow its opposite direction.
    # Ordered routes have distinct departure, arrival and transfer rules.
    lookup = candidate if return_hint else bends
    parts = pieces(world, a, b)
    if len(parts) == 1:
        return lookup(world, a, b)
    left, right = (lookup(world, x, y) for x, y in parts)
    gate = parts[0][1]
    if not left or not right:
        # A missing approach still has to aim at the entrance. Never turn
        # missing graph data into permission to descend through the roof.
        via = XYZ(gate.x, gate.y + 4, gate.z)
        return (*left, via, *right)
    if left[-1].distance(right[0]) < 0.02:
        right = right[1:]
    return (*left, *right)


def bends(world, a, b):
    """Return actual interior vertices, including takeoff and landing gates.

    Values are finalized during generation. Playback only needs the
    saved vertices and the actual position at the start of the leg.
    """
    if a.y is None or b.y is None:
        return ()
    name = key(a, b)
    local = uses_local_path(world, name)
    rows = (additions(world) if local else atlas(world)).get(name)
    # A roof may have older, high vertical entries in either the local
    # cache or the remote graph. Use only a short, level terminal approach.
    stops = catalog(world).get("mounted_stops")
    if stops:
        for pin, index in ((a, 0), (b, -1)):
            hover = stops.get(position(pin))
            if not hover:
                continue
            stop = XYZ(*hover)
            for vertices in (rows, atlas(world).get(name)):
                try:
                    if vertices and connects_hover(stop, XYZ(*vertices[index])):
                        rows = vertices
                        break
                except (TypeError, ValueError, IndexError):
                    continue
            else:
                return ()
    if not isinstance(rows, list) or not 1 <= len(rows) <= 480:
        return ()
    try:
        path = tuple(XYZ(*xyz) for xyz in rows)
        # A swept diagonal can remove either or both old vertical gates.
        # Retain the legacy endpoint constraints on unsurveyed graph hints.
        table = _read(cache_file(world), world) if local else catalog(world)
        measured = name in table.get("contacts", {})
        legacy = len(path) >= 2 and path[0].flat(a) <= 11.02 and path[-1].flat(b) <= 11.02
        if (measured or legacy) and all(math.isfinite(v) and abs(v) <= 10000 for row in rows for v in row):
            if measured:
                return path
            # Retain full precision on the station's XZ. A rounding error
            # there turns a vertical climb into a tiny horizontal segment.
            first = XYZ(a.x, path[0].y, a.z) if path[0].flat(a) < 0.01 else path[0]
            last = XYZ(b.x, path[-1].y, b.z) if path[-1].flat(b) < 0.01 else path[-1]
            return (first, *path[1:-1], last)
    except (TypeError, ValueError, OverflowError):
        pass
    return ()


def known(world, a, b):
    """Whether geometry exists, including provisional graph candidates."""
    for start, end in pieces(world, a, b):
        name = key(start, end)
        rows = (additions(world) if uses_local_path(world, name) else atlas(world)).get(name)
        if (rows != [] or mounted_stop(world, start) or mounted_stop(world, end)) and not bends(world, start, end):
            return False
    return True


def verified(world, a, b):
    """All directed parts, including cave gates, have final geometry."""
    return (known(world, a, b) and all(not generation_pending(world, key(start, end))
                                     for start, end in pieces(world, a, b)))


def blocked(world, name):
    """A local obstruction outranks the remote graph until a new sweep clears it."""
    data = catalog(world)
    revision = data.get("body", 0)
    cache = _read(cache_file(world), world)
    return (cache.get("blocked", {}).get(name) == revision
            or (data.get("blocked", {}).get(name) == revision and needs_survey(world, name)))


def obstructed(world, start, end):
    """A rejected entrance also rules out the complete cave crossing."""
    name = key(start, end)
    return blocked(world, name) or any(
        blocked(world, key(a, b)) for a, b in pieces(world, start, end)
        if a != start or b != end
    )


def reject(world, name, *, section=()):
    """Keep the candidate for editing and retries, exclude it from auto-routing."""
    if not section and blocked(world, name):
        return False
    from route_preview import write

    cache = _read(cache_file(world), world)
    rejected = {**cache.get("blocked", {}), name: catalog(world).get("body", 0)}
    doc = dict(cache, version=VERSION, world=world, blocked=rejected)
    if section:
        # A later KEEP for another section must not revive this collision.
        coverage = dict(cache.get("passage_edges", {}))
        coverage[name] = sorted(set(coverage.get(name, ())) - passage_edges(world, section))
        doc["passage_edges"] = coverage
    write(cache_file(world), json.dumps(doc, allow_nan=False, separators=(",", ":")))
    cache["blocked"] = rejected
    if section:
        cache["passage_edges"] = coverage
    return True


def corridor(world, a, b):
    """Use the same takeoff, bends and landing as the map for costing a leg."""
    start, end = landing(world, a), landing(world, b)
    return (XYZ(start.x, start.y, start.z), *points(world, a, b), XYZ(end.x, end.y, end.z))


def flyby(start, station, following=None):
    """Choose one airborne crossing, separate from the interaction on the ground.

    For a fixed XZ, interpolating by horizontal distance minimizes the two
    adjoining 3D chords. Keep small pitch changes inside a deadband.
    """
    height = start.y
    if following is not None and following.y is not None:
        inbound = math.hypot(start.x - station.x, start.z - station.z)
        outbound = math.hypot(following.x - station.x, following.z - station.z)
        rise = (following.y + ALTITUDE - start.y) * inbound / max(0.01, inbound + outbound)
        if abs(rise) > 1.1:
            height += rise
    # On a local crest leave space for the rider to settle. Aiming for the
    # lowest possible crossing can make the next departure start in the floor.
    crest = (following is not None and following.y is not None
             and start.y < station.y + ALTITUDE and following.y < station.y)
    low = ALTITUDE if crest else 4.5
    return XYZ(station.x, min(station.y + 7.5, max(station.y + low, height)), station.z)


def air_gate(pin, gate):
    """Generated approaches can be vertical or a short diagonal ramp."""
    run = math.hypot(gate.x - pin.x, gate.z - pin.z)
    rise = gate.y - pin.y
    return (run <= 0.02 and 0.25 < rise <= 28.02) or (run <= 6.05 and 3.4 <= rise <= 6.5)


def level_link(points):
    """A short link with no turn other than a default pair of lift gates."""
    if len(points) not in (2, 4):
        return False
    a, b = points[0], points[-1]
    if (a.y is None or b.y is None or abs(a.y-b.y) > FLIGHT_HEIGHT
            or math.hypot(a.x-b.x, a.z-b.z) > MOUNT_DISTANCE):
        return False
    return len(points) == 2 or all(
        math.hypot(pin.x-gate.x, pin.z-gate.z) < .02
        and abs(gate.y-pin.y-ALTITUDE) < .02
        for pin, gate in ((a, points[1]), (b, points[-2]))
    )


def automatic_points(world, a, b):
    """Leave the measured atlas intact. The live mesh supplies local turns."""
    bends = points(world, a, b)
    if bends and level_link((a, *bends, b)):
        return ()
    return bends


def pass_over(points):
    """Remove only the final dip, keeping every XZ turn on the route."""
    if len(points) < 3 or not air_gate(points[-1], points[-2]):
        return points
    pin, gate = points[-1], points[-2]
    result = list(points[:-1])
    if math.hypot(gate.x - pin.x, gate.z - pin.z) > 0.02:
        result.append(XYZ(pin.x, gate.y, pin.z))
    return result


def connect_gates(left, right):
    """Keep the horizontal turns but skip a landing between two generated legs."""
    if len(left) < 3 or len(right) < 3:
        return None
    pin, enter, leave = left[-1], left[-2], right[1]
    if (XYZ(pin.x, pin.y, pin.z).distance(right[0]) > 0.02
            or not all(air_gate(pin, p) for p in (enter, leave))):
        return None
    over = pass_over(left)
    crossing = over[-1]
    same = XYZ(crossing.x, crossing.y, crossing.z).distance(leave) < 0.02
    return over, [crossing, *right[2 if same else 1:]]


def cruise_paths(shape, detours=None):
    """Join the air gates for previews, leaving the interaction pins intact."""
    if not getattr(shape, "automatic", False) or DISABLED.is_file():
        return {}
    joined = {}
    for incoming, outgoing in zip(shape.edges, shape.edges[1:]):
        if outgoing.transfer or incoming.knots[-1] is not outgoing.knots[0]:
            continue
        if shape.changed(incoming) or shape.changed(outgoing):
            continue
        before, after = incoming.knots[-1].line, outgoing.knots[-1].line
        left = joined.get(before) or (detours or {}).get(before) or incoming.points
        right = (detours or {}).get(after) or outgoing.points
        if linked := connect_gates(left, right):
            joined[before], joined[after] = linked
    return joined


def passage_guide(world, path):
    """Keep the exit on a multi-level route even if the target is just overhead."""
    if len(path) < 3:
        return None
    gates = {(x, z) for x, _, z in catalog(world).get("exits", {}).values()}
    # Keep the entrance as an explicit goal. When a chord on one side needs
    # repair, the local planner must still take us through the opening.
    ends = [i for i, p in enumerate(path[1:-1], 1)
            if any(math.hypot(p.x-x, p.z-z) < 0.02 for x, z in gates)]
    if ends:
        return path, {"ends": [*ends, len(path) - 1], "ground": True}
    for name in passages(world):
        a, b = endpoints(name)
        if (a.flat(path[0]) < 0.02 and b.flat(path[-1]) < 0.02
                and landing(world, a).distance(path[0]) < 0.05
                and landing(world, b).distance(path[-1]) < 0.05):
            return path, {"ends": [len(path) - 1], "ground": True}
    return None


def remember_walk_in(world, plan):
    """Bind a verified dismount to its exact air/ground pair, not a station number."""
    arrival = getattr(plan, "walk_at", None)
    departure = getattr(plan, "board_at", None)
    if not (arrival or departure) or len(plan.prefix()) != len(plan.points):
        return
    from route_preview import write

    cache = _read(cache_file(world), world)
    entries = dict(cache.get("walk_in", {}))
    for index, points in ((arrival, plan.points),
                          (len(plan.points) - 1 - departure if departure else None, plan.points[::-1])):
        if index is None:
            continue
        pair = key(*points[index-1:index+1])
        stop = points[-1]
        entries[pair] = [stop.x, stop.y, stop.z]
    if entries != cache.get("walk_in", {}):
        doc = dict(cache, version=VERSION, world=world, walk_in=entries)
        write(cache_file(world), json.dumps(doc, allow_nan=False, separators=(",", ":")))
        cache["walk_in"] = entries


def ground_jump(a, apex, b):
    """Recognize only the symmetric jump saved in a measured walking section."""
    return (5.98 <= a.flat(b) <= 6.35 and abs(a.y-b.y) <= 2.17
            and abs(apex.x - (a.x+b.x)/2) <= .01
            and abs(apex.z - (a.z+b.z)/2) <= .01
            and abs(apex.y - (a.y+b.y)/2 - 3) <= .01)


def walk_out(world, points):
    """The reverse of a measured landing starts on foot, under the same roof."""
    if len(points) < 3:
        return None
    gate = walk_in(world, points[::-1])
    return None if gate is None else len(points) - 2 - gate


def walk_in(world, points):
    """Locate the last air vertex before a generated on-foot approach."""
    if DISABLED.is_file() or len(points) < 3:
        return None
    for table in (_read(cache_file(world), world), catalog(world)):
        entries = table.get("walk_in")
        if not isinstance(entries, dict) or not entries:
            continue
        for i in range(len(points) - 2):
            gate, foot = points[i:i+2]
            if (gate.y is None or foot.y is None or points[-1].y is None or
                    not 1 <= gate.y - foot.y <= 12.02 or math.hypot(gate.x-foot.x, gate.z-foot.z) > 0.1):
                continue
            row = entries.get(key(gate, foot))
            if row:
                try:
                    contact = XYZ(*row)
                    if (contact.distance(points[-1]) <= 0.08 or
                            contact.distance(landing(world, points[-1])) <= 0.08):
                        return i
                except (TypeError, ValueError, OverflowError):
                    continue
    return None


def high_exit(points):
    """A graph far above the pin cannot prove that the cave roof has an exit."""
    return len(points) >= 4 and any(
        gate.y - pin.y > 28.02 and math.hypot(gate.x - pin.x, gate.z - pin.z) < 0.02
        for pin, gate in ((points[0], points[1]), (points[-1], points[-2]))
    )


def drawing_id(points):
    """Match the actual curve, not a mutable stop number or an old route name."""
    coords = " ".join(f"{p.x:.4f},{p.y:.4f},{p.z:.4f}" for p in points)
    return sha256(coords.encode("ascii")).hexdigest()


def drawing(world, points):
    """Only opt in paths edited with avoidance on. Old recordings stay intact."""
    if DISABLED.is_file() or len(points) < 2:
        return None
    data = _read(cache_file(world), world).get("drawings", {})
    if not isinstance(data, dict) or not data:
        return None
    guide = data.get(drawing_id(points))
    if not isinstance(guide, dict):
        return None
    ends, pending = guide.get("ends"), guide.get("pending")
    if (not isinstance(ends, list) or not ends or ends[-1] != len(points) - 1
            or any(type(i) is not int or i <= 0 for i in ends) or ends != sorted(set(ends))
            or not isinstance(pending, list)
            or any(type(i) is not int or not 0 <= i < len(ends) for i in pending)
            or type(guide.get("ground")) is not bool):
        return None
    return guide


def remember_drawings(world, guides):
    if not guides or DISABLED.is_file():
        return
    from route_preview import write

    cache = _read(cache_file(world), world)
    previous = cache.get("drawings", {})
    updated = dict(previous) if isinstance(previous, dict) else {}
    updated.update(guides)
    if updated != previous:
        doc = dict(cache, version=VERSION, world=world, drawings=updated)
        write(cache_file(world), json.dumps(doc, allow_nan=False, separators=(",", ":")))
        cache["drawings"] = updated


def sections(points, guide):
    """Bound requests, retaining each explicit bend and the samples up to it.

    The last few metres of a ground approach need a fresh landing gate.
    None requests that gate, rather than an airborne waypoint inside the floor.
    """
    start = 0
    for end in guide["ends"]:
        landing = guide["ground"] and end == len(points) - 1
        part = [XYZ(p.x, p.y, p.z) for p in points[start+1:end+1]]
        if landing:
            while part and part[-1].distance(points[-1]) < 6:
                part.pop()
        chunk = []
        distance = 0
        for point in part:
            step = point.distance(chunk[-1] if chunk else points[start])
            if chunk and (len(chunk) >= 192 or distance + step > 76):
                yield chunk
                chunk, distance = [], 0
            distance += step
            chunk.append(point)
        if chunk:
            yield chunk
        if landing:
            yield None
        start = end


def remember(world, a, b, vertices, *, contacts=(), verified=True, partial=False, chest_ends=()):
    """Only store geometry. Never write a station, recording or user edit."""
    from route_preview import write

    paths = additions(world)
    name = key(a, b)
    rows = [[p.x, p.y, p.z] for p in vertices]
    cache = _read(cache_file(world), world)
    revision = catalog(world).get("body", 0)
    checked = dict(cache.get("checked", {}))
    graph = dict(cache.get("graph", {}))
    pending = generation_pending(world, name)
    if not verified and not partial and (not pending or not rows or contacts):
        return False  # A distant hint cannot replace a locally checked flight.
    landings = dict(cache.get("landings", {}))
    landing_revision = dict(cache.get("landing_revision", {}))
    hover_pins = set(cache.get("hover_pins", ()))
    for pin, contact, chest in zip((a,b), contacts, chest_ends):
        if chest:
            if abs(contact.y - pin.y) > CHEST_KEY_HEIGHT:
                return False
            if contact.distance(pin) > .01:
                hover_pins.add(position(pin))
            else:
                hover_pins.discard(position(pin))
    for p, corrected in zip((a, b), contacts):
        if corrected.distance(p) > 0.01 or corrected.distance(landing(world, p)) > 0.01:
            pin = position(p)
            landings[pin] = [corrected.x, corrected.y, corrected.z]
            landing_revision[pin] = revision
    if (hover_pins == set(cache.get("hover_pins", ()))
            and paths.get(name, atlas(world).get(name)) == rows and landings == cache.get("landings", {})
            and landing_revision == cache.get("landing_revision", {})
            and (not pending if verified else graph.get(name) == revision)):
        return False
    updated = dict(paths)
    updated[name] = rows
    doc = dict(cache, version=VERSION, world=world, paths=updated, landings=landings)
    if verified:
        ends = contacts or (landing(world, a), landing(world, b))
        doc["contacts"] = {**cache.get("contacts", {}), name: key(*ends)}
    if verified and not partial:
        doc["blocked"] = {k:v for k,v in cache.get("blocked", {}).items() if k != name}
        checked[name] = revision
        graph.pop(name, None)
    else:
        graph[name] = revision
        checked.pop(name, None)
    doc.update(checked=checked, graph=graph, landing_revision=landing_revision, hover_pins=sorted(hover_pins))
    write(cache_file(world), json.dumps(doc, allow_nan=False, separators=(",", ":")))
    paths[name] = rows
    if verified:
        cache["contacts"] = doc["contacts"]
    cache.update(landings=landings, checked=checked, graph=graph, landing_revision=landing_revision, hover_pins=doc["hover_pins"],
                 blocked=doc.get("blocked", {}))
    return True
