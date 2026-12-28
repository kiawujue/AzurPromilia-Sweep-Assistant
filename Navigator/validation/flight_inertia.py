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
import background
import travel
from safe_route import Flight
from following import XYZ
from model import Frame, Spot


def simulate(points, dt, inertia, climb, latency, *, boarding=None, angle=40, trace=None):
    end = points[-1]
    spot = Spot(100, 500001, "模拟", "固定", 1, end.x, end.y, end.z)
    driver = Mock(spot=spot, interrupted=0)
    mover = travel.Travel(driver, lambda *_: None, transit=True)
    mover.auto_terrain = True
    yaw = math.radians(angle)
    pitch = 0.
    now = 1.0
    velocity = (0, 0, 0)
    previous = set()
    spawn = points[0]
    if boarding:
        spawn, velocity = boarding
    initial = Frame(1, 100, spawn.x, spawn.y, spawn.z, 1920, 1080, "play", mount=6,
                    in_battle=False, boost_ready=True, forward=(math.sin(yaw), 0, math.cos(yaw)))

    def keys(pressed=()):
        mover.held = set(pressed)
        mover.used_forward |= ord("W") in mover.held

    def turn(dx, dy=0):
        nonlocal yaw, pitch
        yaw += math.radians(dx * 0.10)
        pitch = max(-1.15, min(1.15, pitch - math.radians(dy*.112)))

    def step(frame):
        nonlocal now, velocity, previous
        if frame.seq > 520:
            raise AssertionError("flight stalled")
        if trace is not None:
            trace.append((now, frame, mover.held.copy(), velocity, math.degrees(yaw)))
        now += dt
        position = XYZ(frame.x, frame.y, frame.z)
        # Ten integration steps per sample. Keep the preceding command until
        # the simulated input latency has elapsed, then ramp to the new speed.
        for tick in range(10):
            active = previous if tick * dt < 10 * latency else mover.held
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
        previous = mover.held
        return replace(frame, x=position.x, y=position.y, z=position.z, seq=frame.seq + 1,
                       forward=(math.sin(yaw)*math.cos(pitch), math.sin(pitch), math.cos(yaw)*math.cos(pitch)),
                       motion_ms=int(now * 1000))

    driver.turn = turn
    mover.next, mover.keys = step, keys
    if boarding:
        mover.rejoin_route = True
        mover.rejoin = lambda path, f: (path.nearest_flat(initial), initial)
    with (patch("travel.time.monotonic", side_effect=lambda: now),
          patch.object(background, "enabled", bool(boarding)),
          patch("airpath.LiveQuery", side_effect=AssertionError("unexpected terrain request")),
          patch("travel.win32api.keybd_event", side_effect=AssertionError("unexpected OS input"))):
        incoming = replace(initial, mount=0) if boarding else initial
        result = mover.follow_leg(incoming, spot, Flight(points, False))
    assert end.flat(result) <= 2.8 and abs(end.y - result.y) <= 1.1, result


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
