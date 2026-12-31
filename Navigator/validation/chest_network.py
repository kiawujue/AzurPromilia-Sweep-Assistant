"""Read-only all-pairs checks for daily chest route planning.

Run with the assistant's Python from Navigator: python validation/chest_network.py
Use --simulate to exercise the flight controller on each planned air section.
Use --require-verified to fail on pending approaches or selected daily legs.
No emulator, input dispatch or live player data is required.
"""
import math
import sys
from itertools import pairwise
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import boss_avoid
import chests
import daily_chests
import sweep
import terrain_routes as terrain
from following import XYZ


def simulate_flight(world, points, departure, box):
    """Exercise the airborne part only. Walking and collision require separate checks."""
    from validation.flight_inertia import simulate

    launch = terrain.walk_out(world, points)
    gate = terrain.walk_in(world, points)
    air = list(points[launch or 0:None if gate is None else gate+1])
    if len(air) < 2:
        raise AssertionError(("no flight between walking sections", launch, gate, points))
    departure = departure and launch is None
    if departure:
        air[0] = XYZ(air[0].x, air[0].y - 2.5, air[0].z)
    # A map-wide sequence can be longer than a single corridor's frame
    # budget. Keep the controller's own progress and stall limits intact.
    length = sum(a.distance(b) for a, b in pairwise(air))
    limit = max(2000, math.ceil(length * 2 + len(air) * 15))
    pickup = box if gate is None and air[-1].distance(box) < .05 else None
    simulate(air, .11, .32, 10, .06, chest_world=world, departure=departure, max_frames=limit,
             pickup=pickup, mount_below=2.55)


def check(world, *, simulate=False, require_verified=False):
    boxes = daily_chests.Board(world, {}, {}).boxes
    board = daily_chests.Board(world, boxes, {}, avoid=True)
    if not board.system:
        raise ValueError("Choose the automatic system graph for this check")
    contacts = {key: terrain.landing(world, box) for key, box in boxes.items()}
    for key, point in contacts.items():
        # A flight can finish exactly at the planned gate on the wrong floor.
        assert chests.in_key_range(boxes[key], point), (world, key, point, boxes[key])
    directed = set()
    columns = set()
    for graph in (board.entries, board.network):
        for links in graph.values():
            for path in links.values():
                for a, b in pairwise(path):
                    directed.add(terrain.key(a, b))
                for pin, gate in ((path[0], path[1]), (path[-1], path[-2])):
                    if pin.flat(gate) <= .02 and terrain.air_gate(pin, gate):
                        columns.add(terrain.position(gate))

    def validate(row, source, target):
        cost, pad, _, points = row
        origin = terrain.landing(world, board.nodes[pad]) if pad else contacts[source]
        assert XYZ(origin.x, origin.y, origin.z).distance(points[0]) <= .02
        assert points[-1].distance(contacts[target]) <= .02
        assert len(set(points)) == len(points), (source, target, "cycle")
        duration = sweep.RECORDING_TRANSFER_SECONDS if pad else 0
        if board.direct_lines:
            zones = chests.approach_zones(boxes[target].point)
            chord = (points[0], points[-1])
            expected = tuple(boss_avoid.detour(chord, zones)) if zones else chord
            assert tuple(points) == expected, (world, source, target, points)
        for a, b in pairwise(points):
            duration += sweep.moving(a, b)
            if board.direct_lines or terrain.key(a, b) in directed:
                continue
            # Only the verified overlap of two vertical relay gates can
            # produce a transition shorter than an original saved edge.
            assert (a.flat(b) <= .02 and terrain.position(a) in columns
                    and terrain.position(b) in columns), (source, target, a, b)
        assert math.isclose(cost, duration, abs_tol=.001), (source, target, cost, duration)

    by_pad = board.shortest()
    assert set(by_pad) == set(boxes), set(boxes) - set(by_pad)
    pending = set()
    for dst, row in by_pad.items():
        validate(row, None, dst)
        if board.pending(row[3]):
            pending.add(board.numbers[dst])
        # A retry only accepts a complete route starting on the actual pad.
        # Exercise the same selection and contact checks as the live runner.
        pad, flight = board.restart(boxes[dst].id)
        points = tuple(flight.points)
        assert points[0].flat(board.nodes[pad]) <= .02, (world, pad, dst)
        cost = sweep.RECORDING_TRANSFER_SECONDS + sum(sweep.moving(a, b) for a, b in pairwise(points))
        validate((cost, pad, None, points), None, dst)
        if flight.pending_terrain:
            pending.add(board.numbers[dst])
        if simulate:
            simulate_flight(world, points, True, boxes[dst])
    connections = transfers = 0
    simulated = 0
    for src in boxes:
        via = board.shortest(src)
        for dst in boxes.keys() - {src}:
            if dst in via:
                validate(via[dst], src, dst)
                connections += 1
            else:
                validate(by_pad[dst], None, dst)
                transfers += 1
            if simulate:
                row = via.get(dst, by_pad[dst])
                try:
                    simulate_flight(world, row[3], row[1] is not None, boxes[dst])
                except Exception as exc:
                    raise AssertionError((world, board.numbers[src], board.numbers[dst])) from exc
                simulated += 1
                if simulated % 250 == 0:
                    print(f"Map {world} | {simulated} air sections simulated", flush=True)
    legs = board.route(True)
    assert len(legs) == len(boxes) and {leg.spot.line for leg in legs} == set(boxes)
    previous = None
    for leg in legs:
        dst = leg.spot.line
        assert leg.node is not None or previous is not None
        validate((leg.seconds, leg.node, None, leg.recording.points), previous, dst)
        if leg.recording.pending_terrain:
            pending.add(board.numbers[dst])
        previous = dst
    shared = len(board.junctions.exits) if board.junctions else 0
    print(f"Map {world} | {len(boxes)} targets | {shared} shared vertices"
          f" | {connections} connected pairs | {transfers} require transfer"
          f" | {len(by_pad)} transfer approaches | pending surveys {sorted(pending)}")
    if simulate:
        print(f"Map {world} | {simulated} air sections simulated")
    if require_verified and pending:
        raise AssertionError((world, "pending approaches or full-route legs", sorted(pending)))


def check_spawns(world, *, rounds=24, require_verified=False):
    """Exercise sparse and dense daily layouts with new entity IDs."""
    from dataclasses import replace
    import random

    randomizer = random.Random(2301 + world)
    catalogue = list(daily_chests.Board(world, {}, {}).boxes.values())
    cases = [[box] for box in catalogue]
    for i in range(rounds):
        size = (2, 3, 7, 10, 13, 17, 22, 27)[i % 8]
        cases.append(randomizer.sample(catalogue, size))
    total = 0
    pending = set()
    for cycle, locations in enumerate(cases):
        live = {i: replace(box, id=i) for i, box in enumerate(locations, 10001)}
        remaining = [box for box in catalogue if box not in locations]
        randomizer.shuffle(remaining)
        history = {(world, box.id): box for box in remaining[::2]}
        board = daily_chests.Board(world, live, history, avoid=True)
        assert board.system
        legs = board.route(True)
        assert len(legs) == len(live) and {leg.spot.line for leg in legs} == set(live), (
            world, cycle, set(live) - {leg.spot.line for leg in legs})
        origin = None
        for leg in legs:
            pts = leg.recording.points
            if leg.node is not None:
                origin = terrain.landing(world, board.nodes[leg.node])
            assert origin is not None and pts[0].distance(origin) <= .02, (world, cycle, leg.spot)
            origin = terrain.landing(world, live[leg.spot.line])
            assert pts[-1].distance(origin) <= .02, (world, cycle, leg.spot)
            assert chests.in_key_range(live[leg.spot.line], pts[-1]), (world, cycle, leg.spot)
            assert len(set(pts)) == len(pts)
            if leg.recording.pending_terrain:
                pending.add(board.live_numbers()[leg.spot.line])
            total += 1
    print(f"Map {world} | {len(cases)} spawn layouts | {total} visits"
          f" | pending surveys {sorted(pending)}")
    if require_verified and pending:
        raise AssertionError((world, "pending spawn layouts", sorted(pending)))


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--simulate", action="store_true", help="simulate movement for every ordered pair")
    parser.add_argument("--require-verified", action="store_true",
                        help="fail if a selected approach or itinerary still needs a terrain survey")
    options = parser.parse_args()
    for world in (100, 101):
        check(world, simulate=options.simulate, require_verified=options.require_verified)
        check_spawns(world, require_verified=options.require_verified)
