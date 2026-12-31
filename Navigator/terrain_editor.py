"""Validate the actual editable chords, including branches and Bézier handles."""

import time
from collections import defaultdict, deque
from itertools import accumulate, chain, pairwise

import airpath
import terrain_routes
from following import XYZ
from model import WORLDS
from system_path import Knot


def segments(shape):
    # Geometry, not object identity: undo reconstructs knots, and inserting a
    # detour changes indices on all subsequent pieces of the same edge.
    result = {}
    lines = shape.lines() if hasattr(shape, "lines") else (
        (a, b, edge, i) for edge in shape.edges for i, (a, b) in enumerate(pairwise(edge.knots))
    )
    for a, b, edge, i in lines:
        sides = (a.right, b.left) if edge else shape.wire_handles(a, b)
        signature = (edge.key if edge else None, a.x, a.y, a.z, b.x, b.y, b.z, *sides)
        result[signature] = a, b, edge, i
    return result


def ground(shape, k):
    if k.warp:
        return True
    if k.line in getattr(shape, "airborne_stations", ()):
        return False
    if getattr(k, "surface_y", None) == k.y:
        return True
    original = shape.base.get(k.line)
    if original:
        return abs(original[1] - k.y) < 0.01
    pin = shape.catalogue.get(k.line)
    return bool(pin and abs(pin.y - k.y) < 0.01)


def replace_segment(shape, segment, plan):
    """Join both neighbours to the same real knot. Reuse the gesture's undo."""
    a, b, edge, i = segment
    points = plan.points
    if any(k.warp and end.distance(k) > 0.01 for k, end in ((a, points[0]), (b, points[-1]))):
        raise ValueError("传送点不能移动")
    changed = set()
    for k, end in ((a, points[0]), (b, points[-1])):
        if not k.warp and end.distance(k) > 0.005:
            if ground(shape, k):
                # A corrected landing is also the next leg's takeoff.
                k.surface_y = end.y
            k.x, k.y, k.z = end.x, end.y, end.z
            changed.add(k)
    knots = []
    previous = a
    for p in points[1:-1]:
        if p.distance(previous) > 0.02 and p.distance(b) > 0.02:
            previous = Knot(p.x, p.y, p.z)
            knots.append(previous)
    # Do not clear the incoming handle at a or the outgoing handle at b.
    sides = ("right", "left") if edge else shape.wire_sides(a, b)
    for k, side in zip((a, b), sides):
        if side:
            setattr(k, side, (0, 0))
    chain = [a, *knots, b]
    if edge:
        edge.knots[i+1:i+1] = knots
        if hasattr(shape, "cuts"):
            shape.cuts = {(key, j + (len(knots) if key == edge.key and j > i else 0))
                          for key, j in shape.cuts}
        edge.rebuild()
    elif knots:
        shape.vertices.extend(knots)
        shape.wires[i:i+1] = list(pairwise(chain))
    if changed:
        shape.update(changed)
    return chain, changed


def connected(frame, world):
    return bool(frame and frame.world == world and frame.mode == "play"
                and getattr(frame, "airpath", "") not in ("", "UNAVAILABLE", None))


def mounted_route(chart):
    # The chest overlay may have no labels when all visible boxes are claimed.
    return bool(hasattr(getattr(chart, "shape", None), "terrain_pairs")
                or getattr(chart, "chest_numbers", None) or getattr(chart, "daily_numbers", None))


class TerrainEditor:
    """One outstanding read. A new gesture invalidates the old token immediately."""

    def __init__(self):
        self.chart = self.shape = self.query = None
        self.original = {}
        self.reopened_pending = set()
        self.enabled = False
        self.known = set()
        self.pending = {}
        self.deferred = {}
        self.blocked = set()
        self.rechecking = False
        self.note = ""
        self.due = 0
        self.added = self.moved = 0
        self.provisional = False

    def cancel_request(self):
        if self.query:
            self.query.close()
            self.query = None

    def close(self):
        self.cancel_request()
        self.chart = self.shape = None
        self.original.clear()
        self.reopened_pending.clear()
        self.enabled = False
        self.pending.clear()
        self.deferred.clear()
        self.blocked.clear()
        self.rechecking = False
        self.known.clear()
        self.note = ""

    def reopen(self, current):
        pending = set()
        for edge in self.shape.edges:
            if len(edge.knots) < 2:
                continue
            points = edge.points
            self.original[edge.key] = terrain_routes.drawing_id(points)
            saved = terrain_routes.drawing(self.chart.world, points)
            if saved and saved["pending"]:
                self.reopened_pending.add(edge.key)
                pending.update((edge.key, i) for i in saved["pending"])
        for sig, (_, _, edge, i) in current.items():
            if edge and (edge.key, i) in pending:
                self.deferred[sig] = 0
        if self.deferred:
            self.note = f"自动避障 · {len(self.deferred)} 段待靠近后复查"

    def saved(self, chart):
        """Called only after the normal file save. Cancelling never opts a path in."""
        if self.chart is not chart or not self.enabled:
            return
        # Joining wires can copy or reverse their endpoints during save.
        untested = {frozenset((a.point(), b.point())) for a, b in getattr(self.shape, "unchecked", ())}
        guides = {}
        for edge in self.shape.edges:
            if len(edge.knots) < 2:
                continue
            key = terrain_routes.drawing_id(edge.points)
            # A successful KEEP changes only the pending mask. Persist that
            # result too, without enrolling untouched system/recorded lines.
            if self.original.get(edge.key) == key and edge.key not in self.reopened_pending:
                continue
            guides[key] = {
                "ends": list(accumulate(len(part) - 1 for part in edge.samples)),
                "ground": ground(self.shape, edge.knots[-1]),
                "pending": [i for i, (a, b) in enumerate(pairwise(edge.knots))
                            if frozenset((a.point(), b.point())) in untested],
            }
        try:
            terrain_routes.remember_drawings(chart.world, guides)
        except OSError as exc:
            return f"路径已保存，但无法保存待复查状态 · {exc}"

    def sync_segments(self, current):
        # A repaired shared vertex also invalidates its other side. An old
        # blocked / pending signature must not keep a valid new draft locked.
        self.last = set(current)
        self.known.difference_update(self.deferred.keys() - current.keys())
        self.deferred = {sig: due for sig, due in self.deferred.items() if sig in current}
        self.blocked.intersection_update(current)
        self.pending = {sig: part for sig, part in current.items() if sig not in self.known}

    def observe(self, chart, frame, enabled):
        """Called by both editors, on drag, release, height input and undo."""
        shape = chart.shape
        current = segments(shape)
        if self.shape is not shape or self.enabled != enabled or not enabled:
            self.close()
            self.chart, self.shape = chart, shape
            self.enabled = enabled
            self.known = set(current)
            self.last = set(current)
            self.added = self.moved = 0
            self.provisional = False
            if enabled and getattr(shape, "fresh_shortcut", False):
                # Creating a shortcut is itself an edit, even without a drag.
                self.known.clear()
                self.last.clear()
            elif enabled:
                self.reopen(current)
        if set(current) != self.last:
            self.cancel_request()
            self.rechecking = False
            # Undo can bring back an unverified curve after a different
            # gesture removed it. Its provisional result is not a clearance.
            self.sync_segments(current)
            self.due = time.monotonic() + 0.12
            self.added = self.moved = 0
            self.provisional = False
            self.note = ""
        shape.unchecked = {
            part[:2] for sig, part in current.items() if sig in self.pending or sig in self.deferred
        }
        if not self.pending and self.blocked:
            return "自动避障 · 虚线处没有安全通道，请移动顶点或撤销", True
        if not self.pending:
            return self.note, False
        if not connected(frame, chart.world):
            return "自动避障 · 当前地图未连接，修改尚未检查", False
        return f"自动避障 · 正在检查 {len(self.pending)} 段，完成后可保存", True

    def busy(self, chart, frame):
        return self.chart is chart and bool(self.blocked or (self.pending and connected(frame, chart.world)))

    def defer(self, signature, reason, *, blocked=False):
        # A delayed answer may concern an older gesture. Never undo another
        # part of the drawing just because terrain has since streamed in.
        self.cancel_request()
        self.known.add(signature)
        self.pending.pop(signature, None)
        self.deferred[signature] = time.monotonic() + (12 if blocked else 4)
        if blocked:
            self.blocked.add(signature)
        self.note = f"自动避障 · {reason}，稍后复查"
        self.chart.edited.emit()

    def fail(self, reason):
        self.cancel_request()
        # Known obstruction and no safe alternative: revert only this gesture.
        # Re-diff the previous draft in case another edit hadn't finished yet.
        if self.shape.history:
            self.shape.undo()
            self.note = f"未找到安全通道，已撤销本次修改 · {reason}"
        else:
            self.note = f"地形未通过检查 · {reason}"
        self.sync_segments(segments(self.shape))
        self.chart.edited.emit()

    def tick(self, frame):
        chart, shape = self.chart, self.shape
        if chart is None:
            return
        if not chart.editing or chart.shape is not shape:
            self.close()
            return
        if not connected(frame, chart.world) or frame.in_battle:
            self.cancel_request()
            return
        dragging = chart.dragging() if hasattr(chart, "dragging") else chart.drag
        if time.monotonic() < self.due or dragging:
            return
        if not self.pending:
            if not self.deferred:
                return
            for sig, due in tuple(self.deferred.items()):
                _, x, _, z, u, _, w, *_ = sig
                if (time.monotonic() >= due and (x-frame.x)**2 + (z-frame.z)**2 < 105**2
                        and (u-frame.x)**2 + (w-frame.z)**2 < 105**2):
                    self.known.discard(sig)
                    self.deferred.pop(sig)
                    # Give each delayed correction its own undo boundary.
                    break
            self.pending = {sig: part for sig, part in segments(shape).items() if sig not in self.known}
            if not self.pending:
                return
            self.provisional = False
            self.rechecking = True
            chart.edited.emit()
        current = segments(shape)
        if set(current) != self.last:
            self.observe(chart, frame, True)
            return
        signature = next(iter(self.pending))
        # Discard old references after undo even if geometry was identical.
        segment = current[signature]
        a, b, edge, i = segment
        try:
            if self.query is None:
                part = edge.samples[i] if edge else shape.wire_curve(i).samples[0]
                self.query = airpath.LiveQuery(
                    frame, b, origin=a, segment=[p for _, p in part],
                    ground=(ground(shape, a), ground(shape, b)),
                    mounted_only=mounted_route(chart),
                )
                self.query.begin()
                return
            answer = self.query.check(frame)
            if answer is None:
                return
            self.cancel_request()
            self.blocked.discard(signature)
            if answer in ("KEEP", "PENDING"):
                self.known.add(signature)
                self.provisional |= answer == "PENDING"
                if answer == "PENDING":
                    self.deferred[signature] = time.monotonic() + 6
            else:
                if self.rechecking:
                    shape.checkpoint()
                    self.rechecking = False
                chain, changed = replace_segment(shape, segment, answer)
                shape.validate()
                terrain_routes.remember_walk_in(chart.world, answer)
                self.added += len(chain) - 2
                self.moved += len(changed)
                self.provisional |= len(answer.prefix()) < len(answer.points)
                accepted = set(pairwise(chain))
                current = segments(shape)
                updated = {sig for sig, part in current.items() if part[:2] in accepted}
                self.known.update(updated)
                if len(answer.prefix()) != len(answer.points):
                    self.deferred.update(dict.fromkeys(updated, time.monotonic() + 6))
                # An endpoint may have moved out of a tree. Its *other*
                # outgoing/incoming sections need a new sweep as well.
            self.sync_segments(current)
            if not self.pending:
                action = (f"新增 {self.added} 个绕行顶点，调整 {self.moved} 个点"
                          if self.added or self.moved else "保留原线")
                status = "远处待加载复查" if self.provisional or self.deferred else "碰撞检查通过"
                self.note = f"自动避障 · {action} · {status}"
            chart.edited.emit()
        except (OSError, ValueError) as exc:
            if isinstance(exc, OSError) or (isinstance(exc, airpath.QueryError)
                    and exc.code in {"world", "moved", "unloaded", "query", "timeout"}):
                self.defer(signature, exc)
            elif self.rechecking or not self.shape.history:
                self.defer(signature, exc, blocked=True)
            else:
                self.fail(exc)


def generated_legs(chart):
    """Use the same directed pair as the optimizer, before any saved offset."""
    shape = chart.shape
    if not shape:
        return
    if hasattr(shape, "terrain_pairs"):
        yield from shape.terrain_pairs
        # Picking up the previous chest can remove its incoming/outgoing
        # links from today's optimizer. Regeneration must still see those
        # saved routes when the player is standing at a blocked bend.
        pins = getattr(shape, "chest_pins", ())
        if pins:
            starts = set(pins).union(getattr(shape, "chest_pads", ()))
            saved = terrain_routes.additions(chart.world).keys()
            if not terrain_routes.catalog(chart.world).get("direct_baselines"):
                saved = saved | terrain_routes.atlas(chart.world).keys()
            for name in sorted(saved):
                a, b = terrain_routes.endpoints(name)
                if a != b and terrain_routes.position(b) in pins and terrain_routes.position(a) in starts:
                    yield a, b
    elif getattr(chart, "links", None):
        for i, link in enumerate(chart.links):
            if link.generated and not shape.changed(shape.edges[i]) and len(link.points) >= 2:
                yield link.points[0], link.points[-1]
    elif shape.automatic:
        for edge in shape.edges:
            if not shape.changed(edge):
                a, b = edge.knots[0], edge.knots[-1]
                yield shape.catalogue.get(a.line, a), shape.catalogue.get(b.line, b)


class TerrainSurvey:
    """Generate missing links and finish provisional map data while idle."""

    def __init__(self):
        self.query = None
        self.retry = {}
        self.index_world = self.rig = None
        self.cells = defaultdict(list)
        self.pending = deque()

    def index_path(self, world, a, b):
        path = terrain_routes.survey_path(world, a, b)
        cells = {(p.x//108, p.z//108) for p in path}
        for cell in cells:
            self.cells[cell].append((a, b, True))

    def background_pairs(self, frame, now):
        # Index both ends and the middle of long loaded routes. A player
        # can cross a ridge without ever seeing both stations together.
        world = frame.world
        if self.index_world != world:
            self.index_world = world
            self.cells.clear()
            # A baseline lists possible endpoint pairs, not requested surveys.
            # Active paths still enter candidates() independently of this index.
            data = terrain_routes.catalog(world)
            for name in (data.get("local", ()) if data.get("direct_baselines")
                         else terrain_routes.atlas(world)):
                if not terrain_routes.generation_pending(world, name):
                    continue
                a, b = terrain_routes.endpoints(name)
                if a.flat(b) > 105 and not terrain_routes.wants_graph(world, name):
                    self.index_path(world, a, b)
                else:
                    self.cells[a.x//108, a.z//108].append((a, b, False))
            self.pending = deque(terrain_routes.catalog(world).get("refine", ()))
        for dx in (-1, 0, 1):
            for dz in (-1, 0, 1):
                cell = frame.x//108 + dx, frame.z//108 + dz
                for a, b, section in self.cells.get(cell, ()):
                    if section or (a.flat(frame) <= 106 and b.flat(frame) <= 106):
                        yield a, b
        # Rotate past failed and unavailable tiles. A completed query is
        # persisted in the geometry cache, so restarting resumes the queue.
        for _ in range(len(self.pending)):
            name = self.pending.popleft()
            if not terrain_routes.wants_graph(world, name):
                continue
            self.pending.append(name)
            if self.retry.get((world, name, False), 0) <= now:
                yield terrain_routes.endpoints(name)
                break

    def close(self):
        if self.query:
            self.query.close()
            self.query = None

    def air_section(self, world):
        """Keep the measured floor at either end out of the riding sweep."""
        start, end = self.key[3:]
        launch = terrain_routes.walk_out(world, self.path)
        arrival = terrain_routes.walk_in(world, self.path)
        if launch is not None:
            start = max(start, launch + 1)
        if arrival is not None:
            end = min(end, arrival + 1)
        self.key = (*self.key[:3], start, end)
        if end - start < 2:
            return False
        if launch is not None and start == launch + 1:
            self.floor_before = tuple(self.path[:start])
        if arrival is not None and end == arrival + 1:
            self.floor_after = tuple(self.path[end:])
        return True

    def finish_section(self, world, points):
        # Unchanged, surveyed floor edges remain part of this same passage.
        # A cut through the middle must not validate other airborne edges.
        terrain_routes.finish_passage(world, self.key[1], (*self.floor_before, *points, *self.floor_after))

    def candidates(self, chart, frame, now):
        world = frame.world
        current = generated_legs(chart) if chart and chart.world == world else ()
        seen = set()
        parts = chain.from_iterable(terrain_routes.pieces(world, a, b) for a, b in current)
        urgent = chain(parts, terrain_routes.pending_pairs(world, include_refine=False))
        pairs = chain(((a, b, 0) for a, b in urgent),
                      ((a, b, 10000) for a, b in self.background_pairs(frame, now)))
        for a, b, priority in pairs:
            if a.y is None or b.y is None:
                continue
            name = terrain_routes.key(a, b)
            if name in seen:
                continue
            seen.add(name)
            distance = max(((p.x-frame.x)**2 + (p.z-frame.z)**2)**0.5 for p in (a, b))
            local = distance <= 106
            key = world, name, local
            pending = terrain_routes.generation_pending(world, name)
            # A finished chest passage can include a walk to the actual
            # boarding spot. Do not resubmit it as an all-air repair. Only
            # routes with alternate transfer nodes require fresh comparisons.
            passages = terrain_routes.passages(world)
            passage = name in passages and (pending or bool(passages[name]))
            # Keep a verified near end of a long flight when the other end
            # is outside the streamed scene. Never treat a distant air graph
            # as proof that a rider fits through a locally loaded doorway.
            if passage or (pending and not local and (a.x-b.x)**2 + (a.z-b.z)**2 > 105**2
                            and (name in terrain_routes.additions(world) or name in terrain_routes.atlas(world))
                            and terrain_routes.known(world, a, b)
                            and not terrain_routes.wants_graph(world, name)):
                path = terrain_routes.survey_path(world, a, b)
                start = 0
                for i in range(len(path) + 1):
                    if i < len(path) and path[i].flat(frame) <= 104:
                        continue
                    if i - start >= 2:
                        part = world, name, True, start, i
                        if (self.retry.get(part, 0) <= now and not
                                terrain_routes.passage_done(world, name, path[start:i])):
                            yield priority + min(p.flat(frame) for p in path[start:i]), part, a, b, path
                    start = i + 1
            elif (self.retry.get(key, 0) <= now and pending
                  and (local or terrain_routes.wants_graph(world, name)
                       or not terrain_routes.known(world, a, b))):
                if local and terrain_routes.awaiting_local(world, a, b):
                    priority = -200
                yield priority + distance, key, a, b, None

    def tick(self, chart, frame):
        if (not frame or frame.world not in WORLDS or not connected(frame, frame.world) or frame.in_battle
                or (chart and chart.editing)):
            self.close()
            return
        world = frame.world
        now = time.monotonic()
        rig = world, airpath.occupants(frame)
        if self.rig != rig:
            self.close()
            self.rig = rig
            self.retry = {key: due for key, due in self.retry.items() if not key[2]}
        try:
            if not self.query:
                choice = min(self.candidates(chart, frame, now), default=None, key=lambda row: row[0])
                if not choice:
                    return
                rank, self.key, a, b, self.path = choice
                self.background = rank >= 10000
                self.pair = a, b
                self.retry[self.key] = now + (180 if self.background else 12)
                options = {"segment": (a, b)} if self.key[2] else {"graph": True}
                self.floor_before = self.floor_after = ()
                if self.path and mounted_route(chart) and not self.air_section(world):
                    return
                if self.path:
                    i, j = self.key[3:]
                    part = self.path[i:j]
                    a, b = part[0], part[-1]
                    options = {"segment": part, "ground": (i == 0, j == len(self.path))}
                if "segment" in options:
                    options["system_path"] = True
                if "segment" in options and mounted_route(chart):
                    options["mounted_only"] = True
                    # A stored hover is already an air vertex. Treating it
                    # as ground adds another lift straight through the roof.
                    endpoints = options.get("ground", (True, True))
                    options["ground"] = tuple(
                        fixed and not terrain_routes.mounted_stop(world, pin)
                        for fixed, pin in zip(endpoints, self.pair)
                    )
                    # Sweep the saved line as drawn, but bound any replacement
                    # contact relative to the catalogue pin, not an old offset.
                    pins = tuple(pin if fixed else point for fixed, pin, point in
                                 zip(options["ground"], self.pair, (a, b)))
                    if any(p.distance(q) > .01 for p, q in zip(pins, (a, b))):
                        options["pins"] = pins
                    markers = getattr(getattr(chart, "shape", None), "chest_pins", ())
                    options["chest_ends"] = tuple(
                        end and (not fixed or terrain_routes.position(pin) in markers)
                        for end, fixed, pin in zip(endpoints, options["ground"], self.pair)
                    )
                    options["scan_ground"] = getattr(chart, "scan_ground", False)
                self.chest_ends = options.get("chest_ends", ())
                self.query = airpath.LiveQuery(frame, b, origin=a, **options)
                self.query.begin()
                return
            plan = self.query.check(frame)
            if plan is None:
                return
            a, b = self.pair
            self.close()
            contacts = ()
            if plan in ("KEEP", "PENDING"):
                if plan == "KEEP":
                    self.retry[self.key] = now + 120
                    if not self.path:
                        return terrain_routes.remember(world, a, b, ())
                    i, j = self.key[3:]
                    was_done = terrain_routes.passage_done(world, self.key[1], self.path[i:j])
                    self.finish_section(world, self.path[i:j])
                    return not was_done
                return
            points = plan.points
            if self.key[2]:
                points = plan.prefix()
                if len(points) != len(plan.points):
                    return
                if self.path:
                    i, j = self.key[3:]
                    if ((i and points[0].distance(self.path[i]) > 0.01)
                            or (j < len(self.path) and points[-1].distance(self.path[j-1]) > 0.01)):
                        return
                    # A floor marker is keyed by the exact vertical pair.
                    # Even a small lateral adjustment can break that link.
                    if ((self.floor_before and terrain_routes.position(points[0]) != terrain_routes.position(self.path[i]))
                            or (self.floor_after and terrain_routes.position(points[-1]) != terrain_routes.position(self.path[j-1]))):
                        return
                    checked = points
                    # Preserve the junctions of the checked span, but never
                    # turn distant streaming probes into permanent bends.
                    original = set(terrain_routes.corridor(world, a, b))
                    before = (p for p in self.path[:i] if p in original)
                    after = (p for p in self.path[j:] if p in original)
                    points = (*before, *points, *after)
                contacts = points[0], points[-1]
                for pin, contact, gate in zip((a, b), contacts, (points[1], points[-2])):
                    stop = terrain_routes.mounted_stop(world, pin)
                    if stop and (stop.distance(contact) > .01 or not terrain_routes.connects_hover(stop, gate)):
                        return
                points = points[1:-1]
                # Keep the previous file when the proposed gates cannot
                # be read back by terrain_routes.bends().
                if len(points) > 480:
                    return
            self.retry[self.key] = now + (600 if self.background else 120)
            if len(points) >= 2 or (self.key[2] and (contacts or getattr(self, "manual", False))):
                terrain_routes.remember_walk_in(world, plan)
                changed = terrain_routes.remember(world, a, b, points, contacts=contacts,
                                                  verified=self.key[2], partial=bool(self.path),
                                                  chest_ends=getattr(self, "chest_ends", ()))
                if self.path:
                    self.finish_section(world, checked)
                elif changed and not self.key[2] and (a.x-b.x)**2 + (a.z-b.z)**2 > 105**2:
                    self.index_path(world, *terrain_routes.endpoints(self.key[1]))
                return changed
        except airpath.QueryError as exc:
            self.close()
            if (exc.code == "unloaded" and self.path and getattr(self, "manual", False)
                    and mounted_route(chart)):
                # Streaming can stop short of the nominal survey radius.
                # Trim only the far boundary of a partial span. Never
                # count the discarded edge as checked or replace its shape.
                i, j = self.key[3:]
                if j-i > 2 and (i > 0 or j < len(self.path)):
                    if self.path[i].flat(frame) > self.path[j-1].flat(frame):
                        i += 1
                    else:
                        j -= 1
                    self.queue.appendleft((0, (*self.key[:3], i, j), *self.pair, self.path))
                return
            if exc.code == "collision" and self.path and getattr(self, "manual", False):
                # The query checked the actual saved samples, including turns.
                # Keep their coordinates available for another generation pass.
                try:
                    terrain_routes.reject(world, self.key[1], section=self.path[slice(*self.key[3:])])
                    self.collisions.add(self.key[1])
                except OSError:
                    pass
                return
            if not getattr(self, "manual", False) and self.key[2] and exc.code in ("blocked", "changed"):
                try:
                    return terrain_routes.reject(world, self.key[1])
                except OSError:
                    pass
        except (OSError, ValueError):
            self.close()


class Regeneration(TerrainSurvey):
    """A finite, user-requested pass over the visible route's loaded geometry."""

    manual = True

    def __init__(self):
        super().__init__()
        self.owner = None
        self.queue = deque()
        self.updated_paths = {}
        self.collisions = set()
        self.total = self.changed = 0

    def prepare(self, chart, frame):
        if not connected(frame, chart.world) or frame.in_battle:
            raise ValueError("请连接游戏并在当前地图脱战后重新生成")
        pairs = {}
        for start, end in generated_legs(chart):
            if start.y is None or end.y is None or start == end:
                continue
            start, end = (XYZ(p.x, p.y, p.z) for p in (start, end))
            for a, b in terrain_routes.pieces(chart.world, start, end):
                pairs[terrain_routes.key(a, b)] = a, b
        jobs = []
        for name, (a, b) in pairs.items():
            world = chart.world
            known = terrain_routes.known(world, a, b)
            if (max(a.flat(frame), b.flat(frame)) <= 104 and not (known and mounted_route(chart)) and
                    not (terrain_routes.mounted_stop(world, a) or terrain_routes.mounted_stop(world, b))):
                jobs.append((0, (world, name, True), a, b, None))
                continue
            if not known:
                continue
            path = terrain_routes.survey_path(world, a, b)
            sections = []
            i = 0
            for j in range(len(path) + 1):
                if j < len(path) and path[j].flat(frame) <= 104:
                    continue
                if j - i >= 2:
                    sections.append((0, (world, name, True, i, j), a, b, path))
                i = j + 1
            # A bend can leave and re-enter the loaded area. Work backwards
            # so replacing a later span never changes the earlier indices.
            jobs.extend(reversed(sections))
        if not jobs:
            raise ValueError("附近没有可重新生成的系统路段，请靠近路径后重试")
        return jobs

    def begin(self, chart, jobs):
        self.cancel()
        self.owner = chart
        self.key_world = chart.world
        self.queue.extend(jobs)
        self.total, self.changed = len(jobs), 0

    def cancel(self):
        self.close()
        self.owner = None
        self.queue.clear()
        self.updated_paths.clear()
        self.collisions.clear()

    def candidates(self, chart, frame, now):
        if self.queue:
            rank, key, a, b, path = self.queue.popleft()
            path = self.updated_paths.get(key[1], path)
            if path and mounted_route(chart):
                # A preceding repair may have moved a shared contact. Never
                # restore the old contact from the queued snapshot.
                path = (terrain_routes.landing(key[0], a), *path[1:-1],
                        terrain_routes.landing(key[0], b))
            yield rank, key, a, b, path

    def tick(self, chart, frame):
        if self.owner is None:
            return False
        if (chart is not self.owner or not frame or frame.world != chart.world
                or frame.world != self.key_world or not connected(frame, chart.world)
                or frame.in_battle or chart.editing):
            self.cancel()
            return False
        changed = super().tick(chart, frame)
        if changed and self.path:
            self.updated_paths[self.key[1]] = terrain_routes.survey_path(chart.world, *self.pair)
        self.changed += int(bool(changed))
        if not self.queue and not self.query:
            self.owner = None
            return True
        return False
