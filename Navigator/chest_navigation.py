"""Wild chest routing. The chest marker identifies an interaction, not a landing."""

import math
from itertools import pairwise
from uuid import uuid4

import win32con as vk

import airpath
import boss_avoid
import ground_route
import route_preview
import safe_route
import terrain_routes
from following import FOOT_HEIGHT, FOOT_RADIUS, Path, XYZ
from travel import FlightRoute, ReplanFlight, FlightStalled, RetrySegment, SectionBlocked, SurfaceBlocked, Travel, exit_headings, flight_feet, yaw_delta


def pickup_path(path, points):
    revised = Path(points, preserve=True, strict=True, vertices=points[1:-1],
                   strict_height=path.strict_height)
    revised.hover_stops = path.hover_stops
    revised.drops.clear()
    revised.climbs.clear()
    return revised


def hover(pin, below):
    # The seated hero's sole can be several metres above the mount bottom.
    # Leave room for idle motion, within the pickup loop's 3.5 m height band.
    return XYZ(pin.x, pin.y + min(3.2, below + .32), pin.z)


def mimic_survey(pin, start, survey, layer):
    """Spread samples over area, without repeating spokes on successive passes."""
    inner, outer = (1.2, 3.5) if layer else (.9, 1.98)
    turn = math.pi * (3 - math.sqrt(5))
    angle = math.atan2(start.z-pin.z, start.x-pin.x) + (survey * 4 + layer) * turn * 48
    heights = (2.6, 4.2, 1.35) if not layer else (4.5, 1.5, 6.3)
    points = []
    for i in range(48):
        radius = math.sqrt(inner**2 + (outer**2-inner**2) * (i+.5)/48)
        yaw = angle + i*turn
        height = heights[i % 3] if not layer else heights[layer-1]
        points.append(XYZ(pin.x+radius*math.cos(yaw), pin.y+height, pin.z+radius*math.sin(yaw)))
    return points


class ChestNavigation(Travel):
    mounted_route = True
    pickup = None

    def pickup_perch(self, frame, pickup, current):
        """Return (pose, verified sole) or a new pose requiring another survey."""
        box = pickup.box
        pickup.beside = False
        pin = XYZ(box.x, box.y, box.z)
        start = XYZ(*frame.mount_feet)
        # Prefer the middle of an open sector, away from the wall and lid.
        # An already valid position is checked first, even with a visible F.
        def moved(f, tolerance):
            return (not f.mount_feet or XYZ(*f.mount_feet).distance(start) > tolerance
                    or (f.mount_speed or 0) > .5)

        if current:
            frame, clear = self.passage_query(frame, [start, start, pin], "PERCH")
            if moved(frame, .12):
                return frame, None
            if clear:
                return frame, start

        if box.kind == "ChestEnemies":
            # Recheck the live position before moving, including a hover below
            # the lid. A planned endpoint alone never authorizes dismounting.
            side = 1.2 <= start.flat(pin) <= 3.5 and -3 <= start.y-pin.y <= 7
            if side:
                frame, clear = self.passage_query(frame, [start, start, pin], "BESIDE")
                if moved(frame, .12):
                    return frame, None
                if start in clear:
                    pickup.beside = True
                    self.log(f"{pickup.label} · 侧面落点已复核 · 水平 {start.flat(pin):.2f} 米"
                             f" · 坐骑脚底 Y {start.y:.2f} · 箱体 Y {pin.y:.2f}")
                    return frame, start
            found = 0
            for layer in range(4):
                probes = mimic_survey(pin, start, pickup.surveys, layer)
                mode = "BESIDE" if layer else "PERCH"
                frame, clear = self.passage_query(frame, [start, *probes, pin], mode)
                if moved(frame, .12):
                    return frame, None
                if not clear:
                    continue
                found += len(clear)
                # Prefer a patch with room to brake. If its flight is blocked,
                # test a different part of the surrounding ground next.
                options = list(clear)
                for _ in range(4):
                    if not options:
                        break
                    def rank(p):
                        nearby = sum(p.flat(q) < 1 for q in clear)
                        return (any(p.flat(q) < .7 for q in pickup.tried_perches),
                                -nearby, start.distance(p))
                    end = min(options, key=rank)
                    options = [p for p in options if p.flat(end) >= 1]
                    pickup.tried_perches.append(end)
                    result = self.fly_to_perch(frame, start, end, pickup, moved)
                    if result is not None:
                        return result
            detail = "备选落点均无可通行的飞行路线" if found else "未找到有支撑且无遮挡的降落位置"
            raise RetrySegment(f"{pickup.label} · {detail} · 箱体 Y {pin.y:.2f}，坐骑脚底 Y {start.y:.2f}"
                               f" · 水平 {start.flat(pin):.2f} 米 · 192 个位置中 {found} 个可落脚，保持骑乘")

        ring = []
        radius = min(1.45, pickup.radius - .4)
        for height in (2.6, 4.2, 1.35):
            for i in range(16):
                a = math.pi*i/8
                ring.append(XYZ(pin.x+radius*math.cos(a), pin.y+height, pin.z+radius*math.sin(a)))
        frame, clear = self.passage_query(frame, [start, *ring, pin], "PERCH")
        if moved(frame, .12):
            return frame, None
        def rank(i):
            j = i % 16
            neighbours = sum(ring[i-j+(j+k)%16] in clear for k in (-1, 1))
            return i%16 in pickup.tried_angles, -neighbours, i//16, start.distance(ring[i])

        candidates = sorted((i for i, p in enumerate(ring) if p in clear), key=rank)
        if not candidates:
            raise RetrySegment(f"{pickup.label} · 未找到有支撑且无遮挡的降落位置，保持骑乘")
        # Change direction after a blocked route or a failed final approach.
        for i in candidates[:3]:
            end = ring[i]
            pickup.tried_angles.add(i%16)
            result = self.fly_to_perch(frame, start, end, pickup, moved)
            if result is not None:
                return result
        raise RetrySegment(f"{pickup.label} · 备选落点均无可通行的飞行路线")

    def fly_to_perch(self, frame, start, end, pickup, moved):
        try:
            frame, plan = self.passage_query(frame, [start, end], "SHORTCUT")
        except airpath.QueryError as exc:
            frame = getattr(exc, "frame", frame)
            if exc.code == "launch" and not pickup.slid:
                fan = exit_headings(frame, end)
                if fan:
                    pickup.slid = True
                    frame, choice = self.passage_query(frame, fan, "EXIT")
                    return self.slide_exit(frame, fan, choice), None
            if exc.code not in ("blocked", "contact"):
                raise
            return None
        if moved(frame, .25):
            return frame, None
        vertices = list(plan.flight)
        path = Path(vertices, preserve=True, strict=True, vertices=vertices[1:-1])
        path.surveyed = True
        self.log(f"{pickup.label} · 从平台开口侧接近 · 飞行 {path.length:.1f} 米，转折 {len(vertices)-2} 次"
                 f" · 目标 X {end.x:.2f} Y {end.y:.2f} Z {end.z:.2f}")
        window = FlightRoute(path, path.length, (.33, .55))
        try:
            return self.track_chest_path(path, frame, 0., window=window), None
        except ReplanFlight as exc:
            return exc.frame, None
        except FlightStalled:
            self.keys()
            return self.next(frame), None

    def generated_flight(self, frame, route):
        try:
            return super().generated_flight(frame,route)
        except SectionBlocked as error:
            cause = error.__cause__
            raw = getattr(cause,"frame",None)
            if (not route.transfer or not self.departure or not self.pickup or not raw
                    or getattr(cause,"code",None)!="launch" or not raw.mount_feet
                    or not frame.mount_feet or raw.world!=frame.world or not raw.surface_nav
                    or not raw.current or not raw.mount_entity or raw.mount_entity!=frame.mount_entity
                    or raw.current!=frame.current or (raw.mount_speed or 0.)>=.7
                    or XYZ(*frame.mount_feet).distance(XYZ(*raw.mount_feet))>1.
                    or XYZ(*raw.mount_feet).flat(self.pickup.box)<12.):
                raise
            fresh = self.leave_blocked_pad(raw)
            if fresh is None:
                raise
        # Only one relaunch. The new boarding position and the entire
        # outgoing flight must be checked afresh.
        return super().generated_flight(fresh,route)

    def leave_blocked_pad(self, raw):
        """Only dismount at a stationary transfer with verified support."""
        if airpath.PIN.exists():
            return None
        at = XYZ(*raw.mount_feet)
        token = uuid4().hex
        def safe(v):
            return (v.world==raw.world and v.current==raw.current and v.mode=="play"
                    and v.mount_entity==raw.mount_entity and v.mounted and v.in_battle is False
                    and not v.swimming and v.mount_feet and at.distance(XYZ(*v.mount_feet))<.35
                    and (v.mount_speed or 0.)<.7 and v.drop_clear==token
                    and v.support and v.support[0]==token and not (v.deep_water and v.deep_water[0]==token)
                    and at.flat(XYZ(*v.support[1:]))<.3
                    and abs(at.y-raw.mount_below-v.support[2])<.65)
        try:
            route_preview.write(airpath.PIN,f"{token} {raw.world} {at.x:.6f} {at.y-raw.mount_below:.6f} {at.z:.6f}")
            f = raw
            for _ in range(6):
                f = self.next(f)
                if safe(f):
                    break
            else:
                return None
            self.log("传送落点限制起飞 · 已验证脚下地面与下落通道，换到空旷处起飞")
            off = self.dismount(walk_in=True,only_if=safe,arrival=f)
        finally:
            try:
                if airpath.PIN.read_text("utf8").startswith(token+" "):
                    airpath.PIN.unlink(missing_ok=True)
            except OSError:
                pass
        for _ in range(42):
            if off.mounted or off.swimming or off.in_battle is not False or off.world!=raw.world:
                return None
            if self.can_walk_to_launch(off):
                off,reached = self.walk_clear_of_mount_obstacle(off,[XYZ(off.x,off.y,off.z)])
                if not reached or at.flat(off)<1.5:
                    return None
                return self.restore_ride(off,initial=True)
            off = self.next(off)
        return None

    def select_origin(self, frame, board, box, section):
        """Compare live departure and transfer before committing to a leg."""
        if (not frame.mounted or not frame.mount_feet or not frame.foot_sweep
                or not frame.airpath or frame.in_battle is not False or frame.swimming
                or frame.world!=box.world or not board.system or section.edited):
            return frame,None,section
        here = XYZ(*frame.mount_feet)
        pin = XYZ(box.x,box.y,box.z)
        if here.distance(pin)<6:
            return frame,None,section
        alternate = None
        if abs(here.y-pin.y)>100 or here.flat(pin)>155:
            try:
                alternate = board.restart(box.id)
            except RetrySegment:
                pass
            if alternate:
                path = alternate[1].points
                # Prefer a comparable approach on the correct shelf to a
                # long blind ascent from the foot of a cliff or vice versa.
                length = sum(a.distance(b) for a,b in pairwise(path))
                if length + 105 < here.distance(pin):
                    self.log(f"计入传送时间后仍可缩短航程 · 起点选用传送点 #{alternate[0]}")
                    return frame,*alternate
                if (abs(here.y-pin.y)>100 and abs(path[0].y-pin.y)<.45*abs(here.y-pin.y)
                        and length<1.3*here.distance(pin)):
                    self.log(f"跨层高差 {abs(here.y-pin.y):.1f} m · 起点选用同高度附近的传送点 #{alternate[0]}")
                    return frame,*alternate
        try:
            for dy in (.08,3.,9.,18.):
                top = XYZ(here.x,here.y+dy,here.z)
                frame,check = self.passage_query(frame,[here,top],"SWEEP")
                if check.status!="HIT" or check.contact!="START":
                    if (dy>1. and check.status=="CLEAR" and here.y-pin.y>42.
                            and here.flat(pin)<65. and here.y-pin.y>.9*here.flat(pin)):
                        # A chest against a cliff lip may allow a vertical
                        # exit but block the steep descent on the far side.
                        contact = hover(pin,frame.mount_below)
                        gate = XYZ(pin.x,top.y,pin.z)
                        for line in ([here,top,contact],[here,top,gate,contact]):
                            frame,leg = self.passage_query(frame,line,"SWEEP")
                            if leg.status=="CLEAR":
                                return frame,None,section
                        try:
                            node,path = alternate or board.restart(box.id)
                        except RetrySegment:
                            return frame,None,section
                        if (abs(path.points[0].y-pin.y)<.5*(here.y-pin.y)
                                and path.points[0].flat(pin)<3*here.distance(pin)):
                            self.log(f"崖边直降与平飞入口均受阻 · 改从同层传送点 #{node} 出发")
                            return frame,node,path
                    return frame,None,section
            fan = exit_headings(frame,pin)
            if not fan:
                return frame,None,section
            frame,(index,_) = self.passage_query(frame,fan,"EXIT")
            if fan[index].flat(pin)>here.flat(pin)+2 and here.flat(pin)<65:
                # A blind alley may have room to back away but no turn
                # towards the next chest. Compare the transfer before moving.
                try:
                    node,path = alternate or board.restart(box.id)
                except RetrySegment:
                    return frame,None,section
                self.log(f"侧移出口背离下一宝箱 · 起点选用传送点 #{node}")
                return frame,node,path
        except airpath.QueryError as exc:
            frame = getattr(exc,"frame",frame)
            if exc.code in ("no_exit","blocked") and frame.mount_feet and here.distance(XYZ(*frame.mount_feet))<.24:
                try:
                    node,path = alternate or board.restart(box.id)
                except RetrySegment:
                    return frame,None,section
                self.log(f"上一宝箱停点无转向或平移空间 · 起点选用传送点 #{node}")
                return frame,node,path
        return frame,None,section

    def plan_departure(self, frame, route):
        """Only a swept mounted contact may enter the follower."""
        if route.edited:
            return frame,route
        start = XYZ(*frame.mount_feet)
        last = route.points[-1]
        pin = XYZ(last.x,last.y,last.z)
        pickup = self.pickup
        live = pickup and pin.distance(pickup.box)<.05
        end = (pickup.stop or hover(pin,frame.mount_below)) if live else pin
        if live and 72<start.flat(end)<310 and end.y>start.y+1:
            # Cross a summit exclusion at altitude while there is still
            # room for a slope. Near the wall even a pure climb can be blocked.
            run = start.flat(end)
            for zone in self.zones or ():
                if not (end.y-10<zone.top<end.y+24 and boss_avoid.crosses(start,end,zone)):
                    continue
                dx,dz = (end.x-start.x)/run,(end.z-start.z)/run
                travel = min(run*.66,78.)
                for side in (0.,-18.,18.,-38.,38.):
                    gate = XYZ(start.x+travel*dx-side*dz,min(zone.top+9.,start.y+60.),
                               start.z+travel*dz+side*dx)
                    if gate.distance(end)>start.distance(end)-8:
                        continue
                    turn = XYZ(start.x,gate.y,start.z)
                    for line in ([start,gate],[start,turn,gate]):
                        if ground_route.flight_grades(line)!=line:
                            continue
                        frame,check = self.passage_query(frame,line,"SWEEP")
                        if check.status=="CLEAR":
                            self.log("前方高地有首领避让区 · 已验证提前爬升路线")
                            return frame,safe_route.Flight(line,route.transfer,pending_terrain=True)
        # A solid lid may be higher than the nominal hover. Only try
        # contacts in F range, and sweep each entire approach independently.
        candidates = [end]
        if live:
            candidates.extend(XYZ(pin.x,pin.y+h,pin.z) for h in (3.45,4.1,4.65)
                              if end.y < pin.y+h and h < terrain_routes.CHEST_KEY_HEIGHT)
        for contact in candidates:
            try:
                frame,plan = self.plan_chord(frame,start,contact)
            except airpath.QueryError as exc:
                if (live and contact==candidates[-1] and exc.code=="contact"
                        and 105<=start.flat(pin)<=215 and hasattr(exc,"frame")):
                    frame,part = self.plan_section(exc.frame,start,contact)
                    return frame,safe_route.Flight(list(part.flight),route.transfer,pending_terrain=True)
                if (live and (exc.code in ("blocked","launch") or
                              exc.code=="contact" and contact==candidates[-1]) and start.flat(pin)<105
                        and hasattr(exc,"frame")):
                    return self.local_approach(exc,start,pin,route)
                if exc.code!="contact" or contact==candidates[-1]:
                    raise
                frame = getattr(exc,"frame",frame)
                continue
            if live and contact!=end and plan.source!="prefix":
                pickup.stop = contact
            if (live and plan.source=="prefix" and contact.y<=start.y+8.
                    and plan.flight[-1].y>max(start.y,contact.y)+28.
                    and start.flat(contact)>96.):
                # A highly elevated prefix can enter the wrong storey of
                # a cave. Price a lower passage against the whole detour.
                frame,low = self.advance_from_feet(frame,start,contact,route.transfer)
                if low and low.points[-1].y<=max(start.y,contact.y)+15.:
                    cost = sum(a.distance(b) for a,b in pairwise(low.points))+low.points[-1].distance(contact)
                    if cost<plan.length+plan.flight[-1].distance(contact):
                        self.log("过高绕行会偏离宝箱所在楼层 · 已验证更短的低空通道")
                        return frame,low
            return frame,safe_route.Flight(list(plan.flight),route.transfer,pending_terrain=plan.source=="prefix")

    def local_approach(self, failure, start, pin, route):
        """Search from both ends when the usual approach hits a lid or overhang."""
        frame = failure.frame
        end = XYZ(pin.x,pin.y+4.1,pin.z)
        angle = math.atan2(end.z-start.z,end.x-start.x)
        sign = 1 if end.y>=start.y else -1

        def query(points,kind):
            nonlocal frame
            if not frame.mount_feet or start.distance(XYZ(*frame.mount_feet))>.35:
                changed = airpath.QueryError("moved")
                changed.frame = frame
                raise changed
            try:
                frame,result = self.passage_query(frame,points,kind)
                return result
            except airpath.QueryError as exc:
                if exc.code not in ("blocked","launch","contact","unloaded"):
                    raise
                frame = getattr(exc,"frame",frame)

        def test(points):
            if ground_route.flight_grades(points)!=points:
                return False
            check = query(points,"SWEEP")
            return check is not None and check.status=="CLEAR"

        def accept(points):
            self.pickup.stop = points[-1]
            self.log("直达受阻 · 已验证宝箱侧向入口和末段净空")
            return frame,safe_route.Flight(points,route.transfer)

        def clear_pads(candidates):
            if frame.airpath:
                try:
                    confirmed=query([start,*candidates],"PADS")
                    if confirmed is not None:
                        yield from confirmed
                        return
                except airpath.QueryError as exc:
                    if exc.code not in ("query","request"):
                        raise
            for p in candidates:
                if test([p,XYZ(p.x,p.y+.06,p.z)]):
                    yield p

        def offset(p,turn,r,h):
            a = angle + math.radians(turn)
            return XYZ(p.x+r*math.cos(a),p.y+h,p.z+r*math.sin(a))

        if test([start,end]):
            return accept([start,end])
        # A mount can be facing out of a recess with insufficient space
        # to turn in place. SWEEP allows a verified straight lift using
        # its real pose and requires full turn clearance at the top.
        lift = None
        if not test([start,offset(start,0,0,.08)]):
            for dy in (.5,1.,2.,5.,9.,14.,20.):
                top = offset(start,0,0,dy)
                if test([start,top]):
                    lift = top
                    break
            if lift is None:
                # SHORTCUT can report a bad goal before it inspects the
                # start. The blocked live origin must still get its EXIT
                # fan, even if the lid will need a side approach too.
                blocked = airpath.QueryError("launch")
                blocked.frame = frame
                raise blocked from failure
        approach = lift or start
        head = [start] if lift else []
        if lift:
            plan = query([lift,end],"MEND")
            if plan and test([start,*plan.flight]):
                return accept([start,*plan.flight])
            if pin.y-start.y>20:
                # A parked mount lacks turn clearance for an AHEAD fan.
                # Validate a useful part of the ascent in its actual pose.
                for dy in (min(48.,(pin.y-start.y)*.6),18.,10.):
                    top = offset(start,0,0,dy)
                    if start.distance(pin)-top.distance(pin)>7 and test([start,top]):
                        self.log("窄处原地起飞 · 已验证直升通道，到达后按实际脚底续算")
                        return frame,safe_route.Flight([start,top],route.transfer,pending_terrain=True)
        if failure.code in ("contact","blocked","launch"):
            # A low ceiling can rule out every elevated centre. Test the
            # full mount at lower heights too. All candidates stay in range.
            stops = [offset(pin,t,-r,h) for r in (0.,1.6,2.65)
                     for h in (3.2,4.1,4.65,1.55,.15)
                     for t in ((0,) if not r else (0,60,-60,120,-120,180))]
            prior = self.pickup.stop
            if (prior and prior.flat(pin)<=3. and abs(prior.y-pin.y)<terrain_routes.CHEST_KEY_HEIGHT):
                # Keep the exact last good offset in the candidate set.
                # Rotating the fan after a deviation can miss a narrow lid.
                stops.insert(0,prior)
            ahead = not lift and query([start,*stops],"AHEAD")
            if ahead:
                i,_,*via = ahead
                points = [start,*via,stops[i-1]]
                if test(points):
                    return accept(points)
            if not lift and start.flat(pin)>48:
                # Don't probe dozens of offsets at an entrance on the
                # opposite side of an unloaded ridge. Close in first.
                frame,near = self.advance_from_feet(frame,start,end,route.transfer)
                if near:
                    return frame,near
        if failure.code=="contact":
            # Cap the number of graph searches, not the physical sweep.
            available = []
            for side in clear_pads(stops):
                if any(side.flat(q)<.5 and abs(side.y-q.y)<1.5 for q in available):
                    continue
                available.append(side)
                plan = query([approach,side],"MEND")
                if plan and test([*head,*plan.flight]):
                    return accept([*head,*plan.flight])
                if len(available)>=5:
                    break
            if not available:
                # A sloped lid may leave a narrow arc just inside the
                # interaction radius. Search in batches and sweep again
                # after the rider's pose has updated.
                if not lift:
                    for r,h in ((2.7,4.85),(2.91,4.94),(2.94,4.46)):
                        ring = [offset(pin,t,-r,h) for t in range(0,360,5)]
                        for _ in range(3):
                            choice = query([start,*ring],"AHEAD")
                            if not choice:
                                break
                            i,_,*via = choice
                            line = [start,*via,ring.pop(i-1)]
                            if test(line):
                                return accept(line)
                # Fill gaps between the first six bearings, including the
                # upper rim of the contact cylinder. A short scan is enough
                # to reject an obstructed end before a full graph search.
                rim = [offset(pin,t,-2.84,h) for h in (4.78,3.6,2.35)
                       for t in range(15,360,30)]
                ahead = not lift and query([start,*rim],"AHEAD")
                if ahead:
                    i,_,*via = ahead
                    line = [start,*via,rim[i-1]]
                    if test(line):
                        return accept(line)
                for side in clear_pads(rim):
                    plan = query([approach,side],"MEND")
                    if plan and test([*head,*plan.flight]):
                        return accept([*head,*plan.flight])
                # Some markers are under a solid shelf. A verified edge
                # beside it can still show F. Never infer pickup from this
                # offset, and never substitute the roof over the marker.
                # Prefer the near edge, with the final heading pointing
                # into the marker rather than across its rim.
                # Fan out by five degrees first so a rider reaching the
                # edge at full speed still has room on either side.
                turns=(185,175,180,190,170,*sorted(range(0,360,15),key=lambda t:abs(t-180))[1:])
                sides=[offset(pin,t,4.08,4.92) for t in turns]
                for side in clear_pads(sides):
                    turn=turns[sides.index(side)]
                    inner = [offset(pin,turn+d,2.82,4.86) for d in (0,10,-10,20,-20)]
                    inner = [p for p in inner if test([side,p])]
                    line = [*head,approach,side]
                    if test(line):
                        for p in inner:
                            if test([*line,p]):
                                return accept([*line,p])
                        return accept(line)
                    for height in (0.,5.,12.,20.):
                        level = max(approach.y,side.y)+height
                        over = XYZ(side.x,level,side.z)
                        top = XYZ(start.x,level,start.z)
                        line = [start]
                        for p in (top,over,side):
                            if p.distance(line[-1])>.02:
                                line.append(p)
                        if test(line):
                            for p in inner:
                                if test([*line,p]):
                                    return accept([*line,p])
                            self.log("上层有遮挡 · 已验证侧边停点，仍需核实目标宝箱提示")
                            return accept(line)
                failure.frame = frame
                raise failure
            end = available[0]
        # On an almost level route a negative grade can still start under
        # a branch. Search level, rising and falling exits on both sides.
        # AHEAD tests a fan in one reader tick. Every composed path must
        # still pass a full sweep from the measured start.
        if start.flat(end)>12 and test([end,offset(end,0,0,.08)]):
            for zone in self.zones or ():
                if not boss_avoid.crosses(approach,end,zone):
                    continue
                # Retain the exclusion cylinder on a fresh plan. A straight
                # connector to a chest on its other side can never work.
                bearing = math.atan2(approach.z-zone.z,approach.x-zone.x)
                arc = math.remainder(math.atan2(end.z-zone.z,end.x-zone.x)-bearing,math.tau)
                level = max(approach.y,end.y)
                # On a lower floor the enclosure may be much wider than
                # the boss radius. Try parallel passages at floor height,
                # including a square entry into the far recess.
                for width in (zone.radius+4.,zone.radius+10.,zone.radius+18.,zone.radius+28.):
                    for side in (1,-1):
                        for y in (end.y+3.,end.y,level+4.,level+15.,level+22.):
                            x = zone.x + side*width
                            z = zone.z + side*width
                            if abs(approach.x-end.x)>abs(approach.z-end.z):
                                u = XYZ(approach.x,y,z)
                                v = XYZ(end.x+math.copysign(.16*abs(z-end.z),end.x-approach.x),y,z)
                            else:
                                u = XYZ(x,y,approach.z)
                                v = XYZ(x,y,end.z+math.copysign(.16*abs(x-end.x),end.z-approach.z))
                            line = [*head,approach,u,v,end]
                            if not any(boss_avoid.crosses(a,b,zone) for a,b in pairwise(line)) and test(line):
                                return accept(line)
                for turn in (arc,arc-math.copysign(math.tau,arc)):
                    if abs(turn)>math.pi*1.55:
                        continue
                    count = max(1,math.ceil(abs(turn)/(math.pi/2.6)))
                    for rise in (0.,5.,12.,22.):
                        radius = zone.radius+5
                        bends = [XYZ(zone.x+radius*math.cos(a),level+rise,zone.z+radius*math.sin(a))
                                 for a in (bearing+turn*i/count for i in range(count+1))]
                        joins = [p for p in bends if min(p.flat(approach),p.flat(end))>2]
                        line = [*head,approach,*joins,end]
                        if not any(boss_avoid.crosses(a,b,zone) for a,b in pairwise(line)) and test(line):
                            return accept(line)
            # A turn-sized pocket may have a vertical exit but no clear
            # low arc to the destination. Try both slopes and the plateau
            # before committing to a short, disconnected partial route.
            for height in (4.,12.,24.,40.):
                y = max(approach.y,end.y)+height
                top = XYZ(start.x,y,start.z)
                over = XYZ(end.x,y,end.z)
                mid = XYZ((start.x+end.x)*.5,y,(start.z+end.z)*.5)
                for line in ([*head,approach,mid,end],[*head,approach,over,end],
                             [start,top,end],[start,top,over,end]):
                    if test(line):
                        return accept(line)
        if not lift:
            turns = (0,35,-35,70,-70,105,-105,140,-140,180)
            exits = [offset(start,t,r,h) for r in (8.,15.) for h in (0.,6.,-6.,12.) for t in turns]
            exits.extend(offset(start,0,0,h) for h in (5.,10.,18.,28.))
            exits.sort(key=lambda q:q.distance(start)+q.distance(end))
            for _ in range(6):
                if not exits:
                    break
                choice = query([start,*exits],"AHEAD")
                if not choice:
                    break
                i,_,*via = choice
                mid = exits[i-1]
                exits = [p for p in exits if p.distance(mid)>7.]
                if test([start,*via,mid,end]):
                    return accept([start,*via,mid,end])
                plan = query([mid,end],"MEND")
                if plan and test([start,*via,*plan.flight]):
                    return accept([start,*via,*plan.flight])
        if start.flat(end)<65:
            # A low entrance can be invisible from the current altitude.
            # Try a sloping descent from outside the crown before entering
            # a short dead end beneath it. Both chords must be clear.
            if test([end,offset(end,0,0,.08)]):
                for reach,rise in ((24.,15.),(16.,10.),(32.,24.)):
                    for turn in (0,30,-30,60,-60,90,-90):
                        gate = offset(end,turn,-reach,rise)
                        if approach.flat(gate)<1.:
                            continue
                        line = [*head,approach,gate,end]
                        if test(line):
                            return accept(line)
                        top = XYZ(start.x,gate.y,start.z)
                        if top.y>approach.y+1. and test([start,top,gate,end]):
                            return accept([start,top,gate,end])
            # A clear point above a canopy doesn't imply a clear descent.
            # Find a mouth from the inside then verify the entire approach.
            for reach in (18,30,10):
                for turn in (0,30,-30,60,-60,90,-90,120,-120,150,-150,180):
                    mouth = offset(end,turn,-reach,min(5.,reach*.18))
                    if not test([end,mouth]):
                        continue
                    if test([*head,approach,mouth,end]):
                        return accept([*head,approach,mouth,end])
                    plan = query([approach,mouth],"MEND")
                    if plan and test([*plan.flight,end]):
                        points = [*head,*plan.flight,end]
                        if not lift or test(points):
                            return accept(points)
        for reach,rise in ((7,6),(12,8),(5,3),(14,0)):
            for turn in (60,-60,90,-90,30,-30,0):
                points = [*head,approach,offset(approach,turn,reach,sign*rise),end]
                if test(points):
                    return accept(points)
        for turn in (105,-105,135,-135,75,-75,45,-45,0,180):
            mid = offset(start,turn,9,sign*6)
            if not test([start,mid]):
                continue
            plan = query([mid,end],"MEND")
            if plan and test([start,*plan.flight]):
                return accept([start,*plan.flight])
        failure.frame = frame
        raise failure

    def pickup_retry_leg(self, frame, box, attempt, *, returning):
        """Generate the exit and the return separately from measured, stationary feet."""
        start=XYZ(*frame.mount_feet)
        bearing=math.atan2(start.z-box.z,start.x-box.x)
        if not returning:
            bearing+=math.pi/2 if attempt==1 else -math.pi/2
        radius=1.85 if returning else 6.8
        level=hover(box,frame.mount_below).y if returning else max(start.y,box.y+frame.mount_below+.55)
        options=[]
        for rise in ((0.,.6,1.2) if returning else (0.,1.5)):
            if returning and level+rise>box.y+4.9:
                continue
            for turn in (0,30,-30,60,-60,90,-90,135,-135,180):
                angle=bearing+math.radians(turn)
                options.append(XYZ(box.x+radius*math.cos(angle),level+rise,box.z+radius*math.sin(angle)))
        if not options:
            return frame,False
        frame,choice=self.passage_query(frame,[start,*options],"AHEAD")
        if choice:
            i,origin,*via=choice
            points=[origin,*via,options[i-1]]
        elif not returning:
            # A lid can leave room to rise vertically but no room to turn.
            top=XYZ(start.x,start.y+2.,start.z)
            for side in options[:10]:
                points=[start,top,XYZ(side.x,top.y,side.z)]
                frame,check=self.passage_query(frame,points,"SWEEP")
                if check.status=="CLEAR":
                    break
            else:
                return frame,False
        else:
            return frame,False
        frame,check=self.passage_query(frame,points,"SWEEP")
        if (check.status!="CLEAR" or not frame.mount_feet or (frame.mount_speed or 0.)>.5
                or XYZ(*frame.mount_feet).distance(points[0])>.25
                or ground_route.flight_grades(points)!=points):
            return frame,False
        path=Path(points,preserve=True,strict=True,vertices=points[1:-1])
        path.surveyed=True
        if returning:
            self.pickup.stop=path.end
        window=FlightRoute(path,path.length,(.7,.55) if returning else (1.,.8))
        if self.navigation is not None:
            self.navigation.advance(path,0.)
        return self.track_chest_path(path,frame,0.,window=window),True

    def resume_uphill(self, f, path, index, immobile):
        """Recover the foot of a short ramp without changing its XZ bends."""
        if (not self.pickup or self.pickup.stop or not self.auto_terrain or path.edited
                or index >= len(path.points)-1 or not path.column(index)
                or not f.tracking_feet or f.swimming or f.in_battle is not False
                or f.walk_enabled is False or f.top_page not in ("", "pageMainCity")):
            return
        a,b,c = path.points[index-1:index+2]
        if (a.y <= b.y or b.flat(f) > 3. or b.flat(c) < 1. or c.y <= b.y
                or path.length-path.marks[index] > 15. or f.y <= b.y+FOOT_HEIGHT
                or f.y > a.y+.5 or f.y-b.y > f.mount_below+1.):
            return
        if not f.mount_floor and (immobile < 1.2 or self.held != {vk.VK_CONTROL}):
            return
        tail = path.points[index:]
        if any(q.y < p.y for p,q in pairwise(tail)):
            return
        # Preserve the small upslope relative to the measured sole. Never
        # lower the last interaction stop or substitute a new chest target.
        offset = f.y-b.y
        ramp = [XYZ(f.x,f.y,f.z)]
        ramp.extend(XYZ(p.x,min(p.y+offset,path.end.y),p.z) for p in tail[1:-1])
        ramp.append(path.end)
        return pickup_path(path, ramp)

    def follow_leg(self, f, goal, route):
        """Keep the chest graph and its gates independent of sweep station selection."""
        self.ground_destination = self.surface_route = None
        if getattr(f, "surface_nav", False) is True and f.foot_sweep:
            at = flight_feet(f)
            here = XYZ(at.x, at.y, at.z)
            points = route.points if route and len(route.points) >= 2 else [here, goal]
            self.launch_target = ground_route.launch_target(points) or goal
            if not route:
                route = safe_route.Flight(points, self.departure)
            # Only substitute a short walk when already on foot. A mounted
            # graph leg must retain its surveyed airborne and cave approaches.
            if (not f.mounted and f.grounded and not f.swimming and self.auto_terrain
                    and not self.drawing and not getattr(route, "edited", False)
                    and not (self.pickup and self.pickup.stop)
                    and terrain_routes.walk_in(f.world, points) is None
                    and terrain_routes.walk_out(f.world, points) is None):
                f, walk = self.choose_surface(f, points)
                if walk:
                    try:
                        return self.walk_surface(f, walk)
                    except SurfaceBlocked as blocked:
                        self.surface_route = None
                        f = self.board(self.next(blocked.frame))
                        self.live_start = True
        return self.follow_geometry(f, goal, route)

    def shelf_end(self, path):
        return (getattr(path,"surveyed",False) and self.pickup and self.pickup.stop==path.end
                and 3.<path.end.flat(self.pickup.box)<=4.1)

    def steer_chest(self, f, path, points, index, t, now, radius, height, *, tight):
        if (self.shelf_end(path) and index>=len(points)-2 and points[index].flat(path.end)<1.
                and path.end.flat(f)<3.7 and abs(path.end.y-f.y)<1.5 and (f.mount_speed or 0.)>1.):
            # The last two vertices may form a tiny drop. Brake before
            # either one so the mount never has to reverse away from the lid.
            return set()
        return super().steer_chest(f,path,points,index,t,now,radius,height,tight=tight)

    def finish_shelf(self, f):
        """A shelf edge is only a staging point. Keep the mount facing forward."""
        pin = self.pickup.box
        def parked(frame):
            return (frame.world==pin.world and frame.mounted and frame.mount_feet
                    and frame.top_page=="pageMainCity" and frame.in_battle is False
                    and not frame.swimming and not frame.locked and frame.forward
                    and frame.mount_speed is not None and frame.mount_speed<.25)

        self.keys()
        for _ in range(7):
            if parked(f):
                break
            f=self.next(f)
        # A short drop can leave the camera looking straight down.
        # Level it at rest, before requesting a horizontal pose sweep.
        for _ in range(3):
            if not parked(f) or abs(f.forward[1])<.035:
                break
            x,y,z=f.forward
            pitch=math.degrees(math.atan2(y,math.hypot(x,z)))
            self.d.turn(0,round(pitch/.112))
            f=self.next(self.next(f))
        corrected=False
        for _ in range(6):
            if not parked(f):
                break
            start=XYZ(*f.mount_feet)
            gap=start.flat(pin)
            if not 3.<gap<=4.85 or abs(start.y-pin.y)>5.35:
                break
            try:
                dy=start.y-pin.y
                if not corrected and 4.45<=dy<=5.35 and not 4.81<=dy<=4.99:
                    up=dy<4.81
                    limit=XYZ(start.x,start.y+(.36 if up else -.31),start.z)
                    f,check=self.passage_query(f,[start,limit],"SWEEP")
                    if check.status!="CLEAR" or not parked(f) or XYZ(*f.mount_feet).distance(start)>.12:
                        break
                    corrected=True
                    self.hold(vk.VK_SPACE if up else vk.VK_CONTROL,.071)
                    for _ in range(6):
                        f=self.next(f)
                    continue
                if abs(start.y-pin.y)>5:
                    break
                f,(a,b)=self.passage_query(f,[start,pin],"NOSE")
            except airpath.QueryError as exc:
                if exc.code not in ("blocked","moved","changed","request"):
                    raise
                self.log(f"宝箱侧边无法保持当前朝向前进 · {exc.code}")
                return getattr(exc,"frame",f)
            if not parked(f):
                break
            yaw=math.atan2(b.x-a.x,b.z-a.z)
            f=self.align_route(f,b,yaw,tolerance=1.)
            if (not parked(f) or XYZ(*f.mount_feet).distance(a)>.12
                    or abs(yaw_delta(f,yaw))>1. or abs(f.forward[1])>.06):
                break
            # Limit the move by the stopped mount's measured short-key
            # travel, including release. No turn, sprint or altitude input.
            distance=min(gap-2.88, a.flat(b)-.035)
            if distance<.12:
                break
            duration=min(.184, .164*math.sqrt(distance))
            self.log(f"宝箱侧边固定朝向接近 · 净空 {a.flat(b):.2f} m · 距标记 {gap:.2f} m")
            self.hold(ord('W'),duration)
            for tick in range(9):
                f=self.next(f)
                if tick>=4 and parked(f):
                    break
            if not parked(f) or XYZ(*f.mount_feet).flat(pin)>=gap-.06:
                break
        return f

    def flight_arrival(self, path):
        if path.near_hover(path.end):
            return .55, min(.25, path.strict_height)
        if getattr(path,"surveyed",False) and self.pickup:
            # Preserve the interaction band even at an offset stop.
            dx = self.pickup.box.distance(path.end)
            dy = abs(self.pickup.box.y-path.end.y)
            if self.shelf_end(path):
                return .75,.25
            return min(FOOT_RADIUS,max(.2,2.95-dx)),min(FOOT_HEIGHT,path.strict_height,max(.18,4.9-dy))
        return FOOT_RADIUS, min(FOOT_HEIGHT, path.strict_height)

    def follow_chest_path(self, path, raw, s, *, walk_gate=None):
        if not getattr(raw, "foot_sweep", False):
            # Older snapshots use the legacy movement format.
            return self.track_chest_path(path, raw, s, walk_gate=walk_gate)

        adjusted = False
        if (walk_gate is None and self.auto_terrain and not path.edited and not getattr(path,'surveyed',False)
                and self.pickup and self.pickup.stop is None
                and self.pickup.box.world == raw.world and path.end.distance(self.pickup.box) < .05):
            pin = path.end
            if raw.mount_below > 0:
                # Change only this run's last vertex. Never rewrite the atlas,
                # the next leg's origin or the ID used to verify the F prompt.
                stop = hover(pin, raw.mount_below)
                points = path.points[:-1]
                # Some short descent columns (valley #26) have an entrance
                # below the new hover. Do not dive through it and climb back.
                # Retain every lateral bend, changing only the final height.
                while (len(points) > 1 and points[-1].flat(pin) < .02
                       and pin.y <= points[-1].y <= stop.y):
                    points.pop()
                points.append(stop)
                path = pickup_path(path, points)
                adjusted = True
                if len(path.points) == 1:
                    self.keys()
                    return raw
                s = min(s, math.nextafter(path.length, 0.))
                if self.navigation is not None:
                    self.navigation.bind_chest_path(path)
                self.log(f"宝箱 #{self.pickup.number} · 按坐骑净空调整交互停点 · 脚底高于标记 {stop.y-pin.y:.2f} m")
        end = path.length if walk_gate is None else path.marks[walk_gate]
        arrival = self.flight_arrival(path) if walk_gate is None else None
        if adjusted:
            arrival = arrival[0], min(.25, arrival[1])
        window = FlightRoute(path, end, arrival)
        result = self.track_chest_path(path, raw, s, walk_gate=walk_gate, window=window)
        if walk_gate is None and self.shelf_end(path):
            return self.finish_shelf(result)
        return result
