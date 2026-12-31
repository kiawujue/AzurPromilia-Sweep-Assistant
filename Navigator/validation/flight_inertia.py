"""Deterministic flight-controller regression. No game session or OS inputs.

Run with the assistant's Python from Navigator: python validation/flight_inertia.py
"""
import itertools
import json
import math
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

import win32con as vk

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import airpath
import background
import chests
import travel
from safe_route import Flight
from following import XYZ
from model import Frame, Spot


def simulate(points, dt, inertia, climb, latency, *, boarding=None, angle=40, trace=None,
             chest_world=None, departure=False, rejoin_from=None, max_frames=None, allow_join=True,
             pickup=None, mount_below=0., stop=None, auto_after=None, floor=None):
    end = points[-1]
    world = chest_world or 100
    spot = Spot(world, 500001, "模拟", "固定", 1, end.x, end.y, end.z)
    driver = Mock(spot=spot, interrupted=0)
    kind = chests.ChestTravel if chest_world else travel.Travel
    mover = kind(driver, lambda *_: None, transit=True)
    mover.departure = departure
    mover.auto_terrain = True
    if pickup:
        mover.pickup = chests.PickupInput(pickup, pickup.id, stop=stop)
        end = stop or XYZ(end.x, end.y + min(3.2, mount_below + .32), end.z)
    yaw = math.radians(angle)
    pitch = 0.
    now = 1.0
    velocity = (0, 0, 0)
    previous = set()
    held_time = 0.
    cruising = False
    triggered = cancelled = 0
    limit = max_frames if max_frames is not None else (2000 if chest_world else 520)
    spawn = points[0]
    if rejoin_from is not None:
        spawn = rejoin_from
        mover.rejoin_route = True
    if boarding:
        spawn, velocity = boarding
    initial = Frame(1, world, spawn.x, spawn.y, spawn.z, 1920, 1080, "play", mount=6,
                    mount_feet=(spawn.x, spawn.y, spawn.z) if chest_world else None,
                    foot_sweep=bool(chest_world), mount_below=mount_below, surface_nav=bool(pickup),
                    in_battle=False, boost_ready=not chest_world, forward=(math.sin(yaw), 0, math.cos(yaw)))
    def begin(query):
        raise AssertionError("navigation issued physics query " + query.kind)

    def keys(pressed=()):
        mover.held = set(pressed)
        mover.used_forward |= ord("W") in mover.held

    def tap(key):
        nonlocal cruising, held_time, cancelled, previous
        if auto_after is not None and key == 87:
            assert key not in mover.held, "W was never released"
            cancelled += int(cruising)
            cruising = False
            held_time = 0.
            previous = previous - {87}

    def turn(dx, dy=0):
        nonlocal yaw, pitch
        yaw += math.radians(dx * 0.10)
        pitch = max(-1.15, min(1.15, pitch - math.radians(dy*.112)))

    def step(frame):
        nonlocal now, velocity, previous, held_time, cruising, triggered
        if frame.seq > limit:
            raise AssertionError("flight stalled")
        if trace is not None:
            trace.append((now, frame, mover.held.copy(), velocity, math.degrees(yaw)))
        now += dt
        position = XYZ(frame.x, frame.y, frame.z)
        # Ten integration steps per sample. Keep the preceding command until
        # the simulated input latency has elapsed, then ramp to the new speed.
        for tick in range(10):
            active = previous if tick * dt < 10 * latency else mover.held
            if auto_after is not None:
                held_time = held_time + dt/10 if 87 in active else 0.
                if held_time >= auto_after and not cruising:
                    triggered += 1
                    cruising = True
                if cruising:
                    active = active | {87}
            forward = int(87 in active) - int(83 in active)
            side = int(68 in active) - int(65 in active)
            up = int(vk.VK_SPACE in active) - int(vk.VK_CONTROL in active)
            scale = (8.66 if up else 10) / max(1, math.hypot(forward, side))
            tilt = pitch if not up and abs(pitch) >= math.radians(30) else 0.
            desired = (
                scale * (forward * math.cos(tilt)*math.sin(yaw) + side * math.cos(yaw)),
                climb * up * (0.55 if forward or side else 1) + scale*forward*math.sin(tilt),
                scale * (forward * math.cos(tilt)*math.cos(yaw) - side * math.sin(yaw)),
            )

            def accelerate(axis, old, new):
                if not new and abs(old) > 0.01:
                    decel = (climb if axis == 1 else 10) / (2 * inertia)
                    return math.copysign(max(0, abs(old) - decel * dt / 10), old)
                return old + max(-1.9 * dt, min(1.9 * dt, new - old))

            velocity = tuple(accelerate(i, *pair) for i, pair in enumerate(zip(velocity, desired)))
            position = XYZ(position.x + velocity[0]*dt/10, position.y + velocity[1]*dt/10,
                           position.z + velocity[2]*dt/10)
            if floor is not None and position.y < floor(position):
                position = replace(position, y=floor(position))
                velocity = velocity[0], 0., velocity[2]
        previous = mover.held
        return replace(frame, x=position.x, y=position.y, z=position.z, seq=frame.seq + 1,
                       airpath="READY",
                       mount_feet=(position.x, position.y, position.z) if chest_world else None,
                       mount_speed=math.hypot(velocity[0], velocity[2]) if chest_world else frame.mount_speed,
                       forward=(math.sin(yaw)*math.cos(pitch), math.sin(pitch), math.cos(yaw)*math.cos(pitch)),
                       motion_ms=int(now * 1000))

    driver.turn = turn
    driver.key = tap
    mover.next, mover.keys = step, keys
    if boarding:
        mover.rejoin_route = True
        mover.rejoin = lambda path, f: (path.nearest_flat(initial), initial)
    with (patch("travel.time.monotonic", new=lambda: now),
          patch.object(airpath.Passage, "begin", begin),
          patch.object(background, "enabled", bool(boarding)),
          patch("airpath.LiveQuery", side_effect=AssertionError("unexpected terrain request")),
          patch("travel.win32api.keybd_event", side_effect=AssertionError("unexpected OS input"))):
        incoming = replace(initial, mount=0) if boarding else initial
        result = mover.follow_leg(incoming, spot, Flight(points, departure))
    if chest_world:
        assert end.flat(result) <= travel.FOOT_RADIUS and abs(end.y-result.y) <= travel.FOOT_HEIGHT, result
        if pickup:
            assert chests.in_key_range(pickup, result)
            assert result.mounted and result.y - pickup.y <= 3.5
    else:
        assert end.flat(result) <= 2.8 and abs(end.y - result.y) <= 1.1, result
    if auto_after is not None:
        assert triggered and triggered == cancelled and not cruising, (triggered, cancelled)


def chest_flights(timings):
    # 1010004 to city #14. The seated mount would hit the ground if the
    # follower cast to the old end at 217.49 instead of a reachable hover.
    route = [XYZ(*p) for p in [
        (86.474,256.756,316.856), (86.499,260.01,316.843), (94,258,334),
        (99.5,252.5,340.5), (178,230,366), (188.82,220.99,378.41), (188.82,216.99,378.41)]]
    box = chests.Chest(101,10001486,"ChestSilver",188.82,216.99,378.41)
    for timing in timings:
        simulate(route,*timing,chest_world=101,departure=True,pickup=box,mount_below=2.554779)
    print(f"{len(timings)} city #14 seated approaches passed")
    # The #32 surveyed side stop used to trigger a mid-flight collision
    # query and repeat the transfer at the very same final segment.
    import daily_chests
    board = daily_chests.Board(100,daily_chests.Board(100,{},{}).boxes,{},avoid=True)
    ident = next(k for k,n in board.numbers.items() if n==32)
    route = board.shortest()[ident][3]
    for timing in timings:
        simulate(list(route),*timing,chest_world=100,departure=True,pickup=board.boxes[ident],
                 mount_below=2.546)
    print(f"{len(timings)} valley #32 direct approaches without flight queries passed")
    for delay, timing in itertools.product((2.8, 3., 3.2), timings):
        pad, pin = route
        for points in (list(route), [XYZ(pad.x,pad.y+3,pad.z),pin]):
            simulate(points, *timing, chest_world=100, departure=True, pickup=board.boxes[ident],
                     mount_below=2.546, auto_after=delay, max_frames=520)
    print(f"{len(timings)*6} valley #32 normal and elevated latched W flights passed")
    ident = next(k for k,n in board.numbers.items() if n==6)
    route = board.shortest()[ident][3]
    ramp = [route[0],XYZ(-411.86,151.49,-49.14),XYZ(-411.86,145.60,-49.14),
            XYZ(-414.66,146.23,-46.34),route[-1]]
    for timing, below in itertools.product(timings,(2.54,2.84)):
        # Single apex from test_terrain.lua's synthetic wall, translated
        # from the relative fixture back to valley #6 coordinates.
        for leg, support in (([route[0],route[-1]],None),
                             ([route[0],XYZ(-402.798,161.036,-50.908),route[-1]],None),
                             (ramp,lambda p: ramp[2].y+below+min(.9,p.flat(ramp[2])*.1))):
            simulate(leg,*timing,chest_world=100,departure=True,pickup=board.boxes[ident],
                     mount_below=below, floor=support, max_frames=350)
    print(f"{len(timings)*6} valley #6 direct, single bend and rising floor approaches passed")

    routes = {
        101: [(641.436,241.547,80.599), (641.436,250.547,80.599), (702,250,82),
              (739.5,243.5,60.5), (754,238,50), (762,238,50),
              (766.21,234.1,33.76), (766.21,230.1,33.76)],
        100: [(-161.552,104.159,-367.479), (-161.552,114.159,-367.479),
              (-172.149,111.74,-328.818), (-172.066,111.429,-323.676),
              (-146.6,106.23,-241.38), (-146.6,101.23,-241.38)],
    }
    for (world, route), timing in itertools.product(routes.items(), timings):
        simulate([XYZ(*p) for p in route], *timing, chest_world=world, departure=True)
    print(f"{len(routes)*len(timings)} chest flights passed")

    # Picking up city #14 can leave the rider two metres from the
    # departure column. Exercise the actual join, including its braking.
    path = [XYZ(188.82,216.99,378.41), XYZ(188.82,222.49,378.41),
            XYZ(206,226,274), XYZ(220.37,223.44,249.79), XYZ(220.37,217.94,249.79)]
    poses = [(1.7,.45,134), (2.3,1.57,-47), (3.25,2.99,89), (4.3,5.5,-160)]
    for (dist, bearing, angle), timing in itertools.product(poses, timings):
        start = XYZ(path[0].x + dist*math.sin(bearing), path[0].y+.35,
                    path[0].z + dist*math.cos(bearing))
        simulate(path, *timing, angle=angle, chest_world=101, rejoin_from=start)
    print(f"{len(poses)*len(timings)} mounted chest rejoins passed")


def remounts():
    # Station 6 after battle. The mount has already lifted the rider over
    # the old pin. Neither a U-turning camera nor the steep next gate should
    # cause a pause or a dive back towards the ground.
    path = [XYZ(*p) for p in [
        (-587.02,136.76,3.92), (-591.17,141.26,-0.41), (-602.72,154.03,-12.45),
        (-611.02,154.26,-28.08), (-632.01,153.36,-39.68), (-637.26,149.61,-42.59),
    ]]
    for angle, dt, delay, rise in itertools.product(
            (39, 136, -45, 10, 24, 0, -115), (0.093, 0.125), (0.04, 0.09), (0, 6)):
        trace = []
        spawn = XYZ(-586.7, 141.8, 3.4)
        simulate(path, dt, 0.32, 10, delay, boarding=(spawn, (0, rise, 0)), angle=angle, trace=trace)
        assert trace
        course = math.degrees(math.atan2(path[2].x-path[1].x,path[2].z-path[1].z))
        for stamp, f, keys, _, yaw in trace:
            if f.x <= -600:
                break
            assert keys & travel.MOVE_DIRECTIONS, (angle, dt, delay, rise, f.seq)
            assert vk.VK_CONTROL not in keys
            if stamp-trace[0][0] > 1.8:
                assert abs(math.remainder(yaw-course,360)) < 4, (angle, yaw, course)
    print("56 continuous remounts passed")


def main():
    remounts()
    samples = json.loads(Path(__file__).with_name("air-flight-samples.json").read_text("utf8"))
    timings = list(itertools.product((0.093, 0.125), (0.25, 0.32, 0.38), (9, 11), (0.04, 0.09)))
    assert len(samples) == len(timings) == 24
    chest_flights(timings)
    for sample, timing in itertools.product(samples, timings):
        simulate([XYZ(*p) for p in sample], *timing)
    print("576 sampled flights passed")
    for rise, timing in itertools.product(range(1, 23), timings):
        h = 10 + rise / 2
        simulate([XYZ(0,10,0), XYZ(0,h,0), XYZ(0,h,21)], *timing)
    print("528 vertical starts passed")
    # Night owl approach and two simulated mount poses at the #17 transfer.
    # The latter stop at the last streamed gate, before the unknown suffix.
    approaches = [
        [(90.59,152.5,-330.06), (90.59,154,-330.06), (96.68375,159.86874,-338.89124),
         (120.52585,159.73167,-342.26093), (141.20151,155.61362,-348.42508),
         (166.23935,138.515,-368.44934), (166.23935,138.215,-368.44934)],
        [(-32.18,123.30,-584.16), (-32.18,126.8,-584.16), (6.52275,128.78123,-582.30627),
         (13.21454,137.64391,-634.63696), (2,144,-678)],
        [(-32.18,123.90,-584.16), (-32.18,126.9,-584.16), (2.96708,128.73611,-582.77094),
         (17.83521,138.21831,-636.29449), (2,144,-678)],
    ]
    for approach, timing in itertools.product(approaches, timings):
        simulate([XYZ(*p) for p in approach], *timing)
    print("72 transfer and cave approaches passed")
    for h, run, sign, bend in itertools.product((6, 16), (0, 0.5, 2, 4, 8, 16), (1, -1),
                                               (0, math.pi/2, math.pi)):
        y = 36 + sign * h
        path = [XYZ(0,36,0), XYZ(0,36,20), XYZ(0,y,20+run),
                XYZ(18*math.sin(bend),y,20+run+18*math.cos(bend))]
        for dt, inertia, latency in ((0.093,0.32,0.04),(0.125,0.38,0.09),(0.125,0.25,0.04)):
            simulate(path, dt, inertia, 10, latency)
    print("216 slope and reversal cases passed")


if __name__ == "__main__":
    main()
