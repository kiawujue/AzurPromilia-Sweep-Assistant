"""Offline regressions for interaction stops and shared graph splices."""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

import airpath
import chests
import daily_chests
import safe_route
import travel
from chest_navigation import hover
from following import Path, XYZ
from test_ground_route import mounted


class ChestNavigationTests(TestCase):
    def setUp(self):
        self.pin = XYZ(188.82, 216.99, 378.41)
        self.gate = XYZ(188.82, 220.99, 378.41)
        self.box = chests.Chest(101, 10001486, "ChestSilver", self.pin.x, self.pin.y, self.pin.z)
        self.path = Path([XYZ(178, 230, 366), self.gate, self.pin], preserve=True, strict=True)
        self.frame = mounted(world=101, mount_feet=(178, 230, 366), mount_below=2.554779,
                             top_page="pageMainCity", mount_speed=0)
        self.driver = Mock(spot=self.box.point, interrupted=0)
        self.mover = chests.ChestTravel(self.driver, Mock())
        self.mover.auto_terrain = True
        self.mover.pickup = chests.PickupInput(self.box, 14)
        self.mover.keys = Mock()

    def test_shelf_uses_one_checked_forward_move_and_stops_inside_radius(self):
        a=XYZ(self.pin.x,self.pin.y+4.92,self.pin.z-3.21)
        b=XYZ(a.x,a.y,a.z+.39)
        f=replace(self.frame,mount_feet=(a.x,a.y,a.z),forward=(0.,0.,1.))
        end=replace(f,mount_feet=(b.x,b.y,b.z))
        mover=self.mover
        mover.passage_query=Mock(return_value=(f,(a,b)))
        mover.align_route=Mock(return_value=f)
        mover.hold=Mock()
        mover.next=Mock(return_value=end)
        self.assertEqual(mover.finish_shelf(f),end)
        mover.passage_query.assert_called_once_with(f,[a,self.box],"NOSE")
        mover.hold.assert_called_once()
        self.assertEqual(mover.hold.call_args.args[0],ord('W'))
        self.assertLess(mover.hold.call_args.args[1],.12)

    def test_shelf_brakes_before_a_short_final_drop(self):
        end=XYZ(self.pin.x,self.pin.y+4.92,self.pin.z-4.08)
        top=XYZ(end.x,end.y+.5,end.z)
        path=Path([XYZ(top.x,top.y,top.z-12),top,end],preserve=True,strict=True)
        path.surveyed=True
        self.mover.pickup.stop=end
        f=replace(self.frame,x=top.x,y=top.y,z=top.z-3.4,mount_speed=10.)
        self.assertEqual(self.mover.steer_chest(f,path,path.points,1,.72,3.,1.,1.,tight=False),set())

    def test_shelf_levels_the_view_then_checks_height_before_forward(self):
        a=XYZ(self.pin.x,self.pin.y+4.7,self.pin.z-3.5)
        f=replace(self.frame,mount_feet=(a.x,a.y,a.z),forward=(0.,-.41,.91))
        level=replace(f,forward=(0.,0.,1.))
        raised=replace(level,mount_feet=(a.x,a.y+.2,a.z))
        mover=self.mover
        mover.passage_query=Mock(side_effect=[(level,airpath.Inspection('CLEAR',1)),
                                               airpath.QueryError('blocked')])
        mover.hold=Mock()
        mover.next=Mock(side_effect=[level,level]+[raised]*6)
        self.assertEqual(mover.finish_shelf(f),raised)
        self.driver.turn.assert_called_once()
        self.assertEqual([c.args[2] for c in mover.passage_query.call_args_list],['SWEEP','NOSE'])
        mover.hold.assert_called_once_with(32,.071)

    def test_shelf_rejects_an_unrelated_sweep_reply(self):
        a=XYZ(self.pin.x,self.pin.y+4.9,self.pin.z-3.4)
        f=replace(self.frame,mount_feet=(a.x,a.y,a.z),foot_sweep=True)
        q=airpath.Passage(f,[a,self.pin],kind='NOSE')
        q.deadline=float('inf')
        for data in ['CLEAR 1','NOSE 0 0 0 1 0 0',f'NOSE {a.x} {a.y} {a.z} {a.x} {a.y} {a.z-1}']:
            with self.assertRaises(airpath.QueryError):
                q.check(replace(f,airpath=q.token+' '+data))

    def test_no_shelf_input_on_blocked_or_stale_pose(self):
        a=XYZ(self.pin.x,self.pin.y+4.92,self.pin.z-3.21)
        f=replace(self.frame,mount_feet=(a.x,a.y,a.z),forward=(0.,0.,1.))
        mover=self.mover
        mover.hold=Mock()
        mover.passage_query=Mock(side_effect=airpath.QueryError("blocked"))
        self.assertEqual(mover.finish_shelf(f),f)
        mover.passage_query=Mock(return_value=(f,(a,self.pin)))
        mover.align_route=Mock(return_value=replace(f,mount_speed=1.))
        mover.finish_shelf(f)
        mover.hold.assert_not_called()

    def test_last_resort_join_respects_short_cliff_and_verifies_the_composed_line(self):
        start,goal = XYZ(413.885,172.564,347.24),XYZ(430.4,318.64,349.43)
        frame = replace(self.frame,mount_feet=(start.x,start.y,start.z))
        def probe(f,points,kind):
            if kind=="AHEAD":
                self.assertLessEqual(len(points),98)
                self.assertTrue(all(q.distance(goal)<start.distance(goal)-5 for q in points[1:]))
                i = next(i for i,q in enumerate(points) if q.flat(start)<.01)
                return frame,(i,start)
            self.assertEqual(kind,"SWEEP")
            return frame,airpath.Inspection(status,1)
        self.mover.passage_query = Mock(side_effect=probe)
        for status in ("HIT","UNKNOWN","CLEAR"):
            _,leg = self.mover.advance_from_feet(frame,start,goal,True)
            if status=="CLEAR":
                self.assertTrue(leg.pending_terrain)
                self.assertEqual(leg.points,self.mover.passage_query.call_args.args[1])
            else:
                self.assertIsNone(leg)

    def test_valley_cliff_offers_swept_level_exit_before_short_downhill_hops(self):
        start,goal = XYZ(371.52,162.985,-305.177),XYZ(451.59,102.692,-298.098)
        frame = replace(self.frame,mount_feet=(start.x,start.y,start.z))
        def probe(f,points,kind):
            if kind=="AHEAD":
                self.assertLessEqual(len(points),98)
                i = next(i for i,q in enumerate(points) if q.y==start.y and q.flat(start)>45)
                self.assertTrue(all(p.flat(start)>=20 for p in points[1:i]))
                return frame,(i,start)
            self.assertEqual(kind,"SWEEP")
            return frame,airpath.Inspection("CLEAR",1)
        self.mover.passage_query = Mock(side_effect=probe)
        _,leg = self.mover.advance_from_feet(frame,start,goal,True)
        self.assertEqual(leg.points[-1].y,start.y)
        self.assertTrue(leg.pending_terrain)

    def test_cleared_departure_accepts_only_confirmed_incidental_aggro(self):
        m = travel.Travel(self.driver,Mock(),transit=True)
        m.sweep_leg = True
        self.driver.departing = True
        hit = replace(self.frame,in_battle=True)
        self.assertFalse(m.travel_clear(hit))
        self.driver.departure_battle = Mock()
        self.driver.departure_battle.needs_check.return_value = False
        self.assertTrue(m.travel_clear(hit))
        self.assertFalse(m.travel_clear(replace(hit,in_battle=None)))
        # The chest route ignores incidental aggro until the interaction area.
        self.assertTrue(self.mover.travel_clear(hit))
        self.assertFalse(self.mover.travel_clear(replace(hit,mount_feet=(self.pin.x,self.pin.y+2,self.pin.z))))
        self.assertFalse(self.mover.travel_clear(replace(hit,in_battle=None)))
        self.driver.departure_battle.needs_check.return_value = True
        self.assertFalse(m.travel_clear(hit))

    def test_navmesh_move_refreshes_once_and_does_not_accept_an_old_mesh(self):
        start = XYZ(*self.frame.mount_feet)
        end = XYZ(start.x+16,start.y,start.z)
        moved = replace(self.frame,mount_feet=(start.x+2,start.y,start.z))
        error = airpath.QueryError("moved")
        error.frame = moved
        self.mover.next = Mock(return_value=moved)
        self.mover.passage_query = Mock(side_effect=error)
        result = self.mover.choose_surface(self.frame,[start,end],blocked=True)
        self.assertEqual(result,(moved,None))
        self.mover.next.assert_called_once_with(moved)
        self.assertEqual(self.mover.passage_query.call_count,2)
        self.assertEqual(self.mover.passage_query.call_args.args[1][0],XYZ(*moved.mount_feet))

    def test_city_6_trapped_sole_uses_another_origin_before_starting_7(self):
        here = XYZ(691.125,248.724,1007.317)
        pin = XYZ(708.020,228.280,960.200)
        raw = replace(self.frame,airpath="READY",mount_feet=(here.x,here.y,here.z),forward=(1.,0.,0.))
        box = replace(self.box,x=pin.x,y=pin.y,z=pin.z)
        section = safe_route.Flight([here,pin],False)
        board = Mock(system=True)
        board.restart.return_value = 1010005,safe_route.Flight([XYZ(600,230,900),pin],True)
        hit = raw,airpath.Inspection("HIT",1,"START")
        clear = raw,airpath.Inspection("CLEAR",1)
        for probes in ([clear],[hit,clear],[hit]*4+[(raw,(1,here))]):
            self.mover.passage_query = Mock(side_effect=probes)
            self.assertEqual(self.mover.select_origin(raw,board,box,section),(raw,None,section))
        board.restart.assert_not_called()
        self.mover.passage_query = Mock(side_effect=[hit]*4+[airpath.QueryError("no_exit")])
        self.assertEqual(self.mover.select_origin(raw,board,box,section),(raw,*board.restart.return_value))
        board.restart.assert_called_once_with(box.id)

    def test_valley_cliff_uses_level_pad_only_when_both_approaches_fail(self):
        here = XYZ(155.7,188.89,-479.43)
        pin = XYZ(202.15,131.04,-499.49)
        box = chests.Chest(100,90000033,"Chest",pin.x,pin.y,pin.z)
        raw = replace(self.frame,world=100,airpath="READY",mount_feet=(here.x,here.y,here.z))
        board = Mock(system=True)
        board.restart.return_value = 1000002,safe_route.Flight([XYZ(294,147,-338),pin],True)
        section = safe_route.Flight([here,pin],False)
        hit = raw,airpath.Inspection("HIT",1,"START")
        clear = raw,airpath.Inspection("CLEAR",1)
        self.mover.passage_query = Mock(side_effect=[hit,clear,hit,clear])
        self.assertEqual(self.mover.select_origin(raw,board,box,section),(raw,None,section))
        board.restart.assert_not_called()
        self.mover.passage_query = Mock(side_effect=[hit,clear,hit,hit])
        self.assertEqual(self.mover.select_origin(raw,board,box,section),(raw,*board.restart.return_value))

    def test_stalled_climb_search_does_not_reoffer_the_same_vertical(self):
        start = XYZ(-574.302,139.79,-165.582)
        top = XYZ(start.x,start.y+22,start.z)
        goal = XYZ(-623.,175.,-160.)
        raw = replace(self.frame,mount_feet=(start.x,start.y,start.z))
        def query(f,pts,kind):
            if kind=="AHEAD":
                self.assertTrue(all(p.flat(start)>1 for p in pts[1:]))
                return f,(1,start)
            self.assertEqual(kind,"SWEEP")
            return f,airpath.Inspection("CLEAR",1)
        self.mover.passage_query = Mock(side_effect=query)
        _,flight = self.mover.advance_from_feet(raw,start,goal,False,avoid=[(start,top)])
        self.assertTrue(flight.pending_terrain)
        self.assertLess(flight.points[-1].distance(goal),start.distance(goal)-5)

    def test_long_w_to_ctrl_releases_then_taps_once(self):
        taps = []
        def hold(keys=()):
            self.mover.held = set(keys)
        self.mover.keys = hold
        self.driver.key.side_effect = lambda key: taps.append((key, self.mover.held.copy()))
        for t, keys in [(0.,{87}), (1.,{87,68}), (2.9,{87,32}), (3.2,{17}), (3.4,{17})]:
            self.mover.replay_speed(self.frame, keys, 0., t)
            self.assertEqual(self.mover.held, keys)
        self.assertEqual(taps, [(87,set())])
        self.mover.replay_speed(self.frame,{87},0.,4.)
        self.mover.replay_speed(self.frame,set(),0.,4.2)
        self.assertEqual(len(taps),1)

    def test_valley_32_compares_entire_pad_route_and_never_docks_at_30(self):
        board = daily_chests.Board(100,daily_chests.Board(100,{},{}).boxes,{},avoid=True)
        ident = next(k for k,n in board.numbers.items() if n == 32)
        _, pad, _, points = board.shortest()[ident]
        self.assertEqual(pad,1000013)
        start, end = points[0], points[-1]
        frame = replace(self.frame, world=100, airpath="READY",
                        mount_feet=(start.x,start.y,start.z))
        route = safe_route.Flight(list(points),True)
        self.mover.departure = True
        self.mover.pickup = chests.PickupInput(board.boxes[ident],32)
        self.assertEqual(len(points),2)
        self.assertLess(end.distance(board.boxes[ident]),.001)
        def direct(f, pts, mode):
            self.assertEqual(mode,"SHORTCUT")
            self.assertEqual(len(pts),2)
            probe = airpath.Passage(f, pts, kind=mode)
            with patch("airpath.route_preview.write"):
                probe.begin()
            data = "|".join(f"{p.x} {p.y} {p.z} {tag}" for p,tag in ((pts[0],"START"),(pts[-1],"CLEAR")))
            return f,probe.check(replace(f,airpath=f"{probe.token} OK 2 0|{data}"))
        self.mover.passage_query = Mock(side_effect=direct)
        _, shorter = self.mover.plan_departure(frame,route)
        self.assertEqual(shorter.points,[start,hover(end,frame.mount_below)])
        self.assertAlmostEqual(start.distance(end),167.834,places=2)
        self.assertEqual(tuple(route.points),points)
        self.mover.track_chest_path = Mock(return_value=frame)
        self.mover.passage_query.reset_mock()
        self.mover.follow_leg(frame,board.boxes[ident].point,route)
        path = self.mover.track_chest_path.call_args.args[0]
        self.assertFalse(path.near_hover(start))
        self.assertEqual(path.end,hover(end,frame.mount_below))
        self.mover.passage_query.assert_called_once()
        raised = replace(end,y=end.y+3.45)
        self.mover.passage_query.side_effect = [airpath.QueryError("contact"),
                                               (frame,airpath.PassagePlan((start,raised)))]
        _, kept = self.mover.plan_departure(frame,route)
        self.assertEqual(kept.points,[start,raised])
        self.assertEqual(self.mover.passage_query.call_args.args[1],[start,raised])
        self.assertEqual(self.mover.pickup.stop,raised)
        self.assertEqual(self.mover.pickup.box,board.boxes[ident])
        self.mover.pickup.stop = None
        self.mover.passage_query.side_effect = airpath.QueryError("launch")
        with self.assertRaisesRegex(travel.RetrySegment,'未执行候选线'):
            self.mover.follow_leg(frame,board.boxes[ident].point,route)
        self.mover.track_chest_path.assert_called_once()
        self.mover.passage_query.side_effect = direct
        self.mover.passage_query.reset_mock()
        self.mover.go = Mock(return_value=frame)
        self.mover.fly(frame,board.boxes[ident].point,(),list(points))
        self.mover.passage_query.assert_not_called()
        self.mover.go.assert_called_once_with(frame, board.boxes[ident].point, air_only=True)

    def test_valley_6_takes_direct_sweep_or_just_the_required_takeoff(self):
        board = daily_chests.Board(100,daily_chests.Board(100,{},{}).boxes,{},avoid=True)
        ident = next(k for k,n in board.numbers.items() if n == 6)
        _, pad, _, pts = board.shortest()[ident]
        self.assertEqual(pad,1000003)
        start = pts[0]
        frame = replace(self.frame, world=100, airpath="READY",
                        mount_feet=(start.x,start.y,start.z))
        route = safe_route.Flight(list(pts),True)
        self.mover.departure = True
        self.mover.pickup = chests.PickupInput(board.boxes[ident],6)
        self.mover.passage_query = Mock(side_effect=[airpath.QueryError("query"),(frame,airpath.Inspection("CLEAR",1))])
        _, direct = self.mover.plan_departure(frame,route)
        self.assertEqual(direct.points,[start,hover(pts[-1],frame.mount_below)])
        self.assertEqual(self.mover.passage_query.call_args.args[2],"SWEEP")
        self.assertEqual(len(pts),2)
        lift = replace(start, y=start.y+1)
        self.mover.passage_query.side_effect = [(frame,airpath.PassagePlan(
            (start,lift,hover(pts[-1],frame.mount_below))))]
        _, lifted = self.mover.plan_departure(frame,route)
        self.assertEqual(lifted.points,[start,lift,hover(pts[-1],frame.mount_below)])

    def test_distant_target_never_appends_an_unloaded_suffix(self):
        start = XYZ(self.pin.x-288,self.pin.y+20,self.pin.z)
        frame = replace(self.frame,airpath="READY",mount_feet=(start.x,start.y,start.z))
        route = safe_route.Flight([start,self.pin],True,pending_terrain=True)
        self.mover.passage_query = Mock(side_effect=lambda f,pts,mode: (f,airpath.PassagePlan(tuple(pts))))
        _, flight = self.mover.plan_departure(frame,route)
        a,b = self.mover.passage_query.call_args.args[1]
        self.assertAlmostEqual(a.flat(b),96)
        self.assertEqual(flight.points,[start,b])
        self.assertTrue(flight.pending_terrain)
        bend = replace(b,x=b.x-40,y=b.y+6)
        self.mover.passage_query.side_effect = [(frame,airpath.PassagePlan((start,bend,b)))]
        _, flight = self.mover.plan_departure(frame,route)
        self.assertEqual(flight.points,[start,bend,b])
        self.assertTrue(flight.pending_terrain)
        self.mover.passage_query.side_effect = airpath.QueryError("contact")
        with self.assertRaises(airpath.QueryError):
            self.mover.plan_departure(frame,route)
        self.assertIsNone(self.mover.pickup.stop)

    def test_valley_9_new_section_starts_at_actual_sole_and_never_flies_the_guide(self):
        start = XYZ(-384.625,166.983,-60.744)
        join = XYZ(-446.383,158.983,-43.952)
        pin = XYZ(-729.770,116.760,33.100)
        box = chests.Chest(100,10001169,"ChestSilver",pin.x,pin.y,pin.z)
        self.mover.pickup = chests.PickupInput(box,9)
        frame = replace(self.frame,world=100,airpath="READY",mount_feet=(start.x,start.y,start.z))
        moved = replace(frame,mount_feet=(join.x,join.y,join.z))
        route = safe_route.Flight([start,pin],True,pending_terrain=True)
        self.mover.track_chest_path = Mock(return_value=moved)
        self.mover.passage_query = Mock(side_effect=[
            (frame,airpath.PassagePlan((start,join))),*[airpath.QueryError("blocked") for _ in range(4)],
            (moved,False)])
        with self.assertRaises(travel.SectionBlocked):
            self.mover.generated_flight(frame,route)
        self.mover.track_chest_path.assert_called_once()
        self.assertEqual(self.mover.track_chest_path.call_args.args[0].points,[start,join])
        calls = self.mover.passage_query.call_args_list
        self.assertEqual([c.args[2] for c in calls],["PREFIX","PREFIX","MEND","MEND","MEND","AHEAD"])
        self.assertEqual(calls[-1].args[1][0],join)
        self.assertIsNone(self.mover.pickup.stop)

    def test_climbing_prefix_counts_new_horizontal_progress_but_rejects_stalls(self):
        a = XYZ(165.132,121.809,500.129)
        b = XYZ(161.860,170.994,525.923)
        pin = XYZ(151.416,105.507,610.132)
        frame = replace(self.frame,world=100,airpath="READY",mount_feet=(a.x,a.y,a.z))
        moved = replace(frame,mount_feet=(b.x,b.y,b.z))
        route = safe_route.Flight([a,pin],True)
        first = safe_route.Flight([a,b],True,pending_terrain=True)
        second = safe_route.Flight([b,pin],True)
        self.mover.track_chest_path = Mock(return_value=moved)
        self.mover.follow_chest_path = Mock(return_value=moved)
        self.mover.plan_departure = Mock(side_effect=[(frame,first),(moved,second)])
        self.assertIs(self.mover.generated_flight(frame,route),moved)
        self.assertEqual(self.mover.plan_departure.call_count,2)
        self.mover.track_chest_path.return_value = frame
        self.mover.plan_departure = Mock(return_value=(frame,first))
        with self.assertRaisesRegex(travel.SectionBlocked,"分段生成后没有接近"):
            self.mover.generated_flight(frame,route)
        self.mover.plan_departure.assert_called_once()

    def test_summit_approach_uses_checked_prefix_before_cliff(self):
        start = XYZ(355.1,288.7,245.3)
        target = XYZ(430.4,318.64,349.43)
        frame = replace(self.frame,world=100,mount_feet=(start.x,start.y,start.z))
        box = chests.Chest(100,90000041,"Chest",target.x,target.y,target.z)
        self.mover.pickup = chests.PickupInput(box,47)
        self.mover.zones = chests.approach_zones(box.point)
        self.mover.passage_query = Mock(side_effect=[
            (frame,airpath.Inspection("HIT",1)),(frame,airpath.Inspection("CLEAR",2))])
        _,leg = self.mover.plan_departure(frame,safe_route.Flight([start,target],True))
        self.assertTrue(leg.pending_terrain)
        self.assertEqual(leg.points,self.mover.passage_query.call_args.args[1])
        self.assertGreater(leg.points[-1].y,330.)
        self.assertIsNone(self.mover.pickup.stop)

    def test_relaunch_at_pad_needs_same_clear_dry_drop_and_verified_walk(self):
        from pathlib import Path as FilePath
        from tempfile import TemporaryDirectory
        frame = self.frame
        x,y,z = frame.mount_feet
        foot = XYZ(x,y-frame.mount_below,z)
        off = replace(frame,mount=0,mount_feet=None,grounded=True,x=x,y=foot.y,z=z)
        free = replace(off,z=z+3.)
        self.mover.dismount = Mock(return_value=off)
        self.mover.can_walk_to_launch = Mock(return_value=True)
        self.mover.walk_clear_of_mount_obstacle = Mock(return_value=(free,True))
        self.mover.restore_ride = Mock(return_value=frame)
        with TemporaryDirectory() as tmp, patch.object(airpath,"PIN",FilePath(tmp)/"pad.pin"):
            def sample(_):
                token = airpath.PIN.read_text("utf8").split()[0]
                return replace(frame,support=(token,x,foot.y,z),drop_clear=token,**extra)
            self.mover.next = sample
            for extra in (dict(swimming=True),dict(in_battle=True),dict(mount_speed=2.)):
                self.assertIsNone(self.mover.leave_blocked_pad(frame))
                self.assertFalse(airpath.PIN.exists())
            self.mover.dismount.assert_not_called()
            extra = {}
            self.assertIs(self.mover.leave_blocked_pad(frame),frame)
            self.assertFalse(airpath.PIN.exists())
            self.mover.restore_ride.assert_called_once_with(free,initial=True)

    def test_long_transfer_launch_requires_clear_turn_after_lift(self):
        start = XYZ(269.,257.9,152.55)
        goal = XYZ(430.4,322.74,349.43)
        frame = replace(self.frame,world=100,airpath="READY",mount_feet=(start.x,start.y,start.z))
        def probe(raw,line,kind):
            if kind=="SWEEP":
                a,b,c = line
                self.assertEqual(a,start)
                self.assertEqual(a.flat(b),0.)
                self.assertLess(c.distance(goal),start.distance(goal)-5)
                return raw,airpath.Inspection("CLEAR" if b.y>start.y+6 else "HIT",2)
            failure = airpath.QueryError("launch" if kind=="PREFIX" else "blocked")
            failure.frame = raw
            raise failure
        self.mover.passage_query = Mock(side_effect=probe)
        _,part = self.mover.plan_section(frame,start,goal)
        self.assertEqual(part.source,"prefix")
        self.assertEqual(part.flight[1].y,start.y+9.)
        self.assertEqual(self.mover.passage_query.call_args.args[1],part.flight)

    def test_prefix_accepts_swept_side_exit_only_with_forward_progress(self):
        start,goal = XYZ(0,10,0),XYZ(96,2,0)
        frame = replace(self.frame,airpath="READY",mount_feet=(0,10,0))
        probe = airpath.Passage(frame,iter([start,goal]),kind="PREFIX")
        header = "OK 2 0|0 10 0 START|"
        plan = probe.plan(header+"28 7.667 6 CLEAR")
        self.assertEqual(plan.source,"prefix")
        self.assertEqual(plan.flight,(start,XYZ(28,7.667,6)))
        for row in ("-28 8 6 CLEAR","28 8 6 UNKNOWN","180 10 0 CLEAR","50 80 0 CLEAR"):
            with self.assertRaises(airpath.QueryError):
                probe.plan(header+row)

    def test_chest_blocked_unloaded_and_timeout_never_reuse_the_input_line(self):
        frame = replace(self.frame,airpath="READY")
        route = safe_route.Flight(self.path.points,True)
        self.mover.track_chest_path = Mock()
        self.mover.passage_query = Mock()
        for reason in ("blocked","unloaded","timeout","launch","contact"):
            self.mover.passage_query.side_effect = airpath.QueryError(reason)
            with self.assertRaises(travel.RetrySegment):
                self.mover.generated_flight(frame,route)
        self.mover.track_chest_path.assert_not_called()
        route.edited = True
        self.assertIs(self.mover.plan_departure(frame,route)[1],route)

    def test_mixed_sweep_four_samples_and_held_forward_cannot_bypass_preflight(self):
        # 11:57:40 and 11:58:15, preview groups s4 through s6.
        start = XYZ(-308.841,119.918,-196.822)
        end = XYZ(-518.369,131.565,-160.326)
        line = [XYZ(-309.460,118.570,-200.260),XYZ(-389.395,128.428,-154.914),
                XYZ(-391.826,128.633,-154.616),end]
        self.assertAlmostEqual(Path(line,preserve=True).length,221.6,places=1)
        frame = mounted(airpath="READY",mount_feet=(start.x,start.y,start.z))
        mover = travel.Travel(self.driver,Mock(),transit=True)
        mover.auto_terrain = True
        mover.held = {87}
        mover.keys = Mock()
        mover.follow_flight_path = Mock(return_value=frame)
        route = safe_route.Flight(line,False)
        for reason in ("blocked","unloaded","launch","timeout"):
            mover.passage_query = Mock(side_effect=airpath.QueryError(reason))
            with self.assertRaises(travel.RetrySegment):
                mover.replay(route,frame)
            mover.follow_flight_path.assert_not_called()
        bend = XYZ(-370,144,-128)
        mover.passage_query = Mock(side_effect=lambda f,p,k:(f,airpath.PassagePlan((p[0],bend,p[-1]))))
        mover.replay(route,frame)
        path = mover.follow_flight_path.call_args.args[0]
        self.assertEqual(path.points,[start,bend,replace(end,y=end.y+frame.mount_below+.65)])
        self.assertTrue(path.surveyed)
        self.assertEqual(route.points,line)

    def test_unloaded_tail_is_generated_from_new_feet_or_not_flown(self):
        mover = travel.Travel(self.driver,Mock(),transit=True)
        mover.auto_terrain = True
        mover.keys = Mock()
        start,pin = XYZ(0,20,0),XYZ(285,17,0)
        route = safe_route.Flight([start,pin],True)
        frame = mounted(airpath="READY",mount_feet=(0,20,0))
        moved = replace(frame,mount_feet=(95,20,0))
        mover.track_chest_path = Mock(return_value=moved)
        mover.follow_flight_path = Mock(return_value=moved)
        def sweep(f,p,k):
            self.assertEqual(k,"PREFIX" if f is frame else "SHORTCUT")
            return f,airpath.PassagePlan(tuple(p))
        mover.passage_query = Mock(side_effect=sweep)
        mover.replay(route,frame)
        partial = mover.track_chest_path.call_args.args[0]
        self.assertTrue(partial.partial)
        self.assertEqual(partial.end.x,96)
        self.assertNotIn(pin,partial.points)
        self.assertEqual(mover.passage_query.call_args.args[1][0],XYZ(*moved.mount_feet))
        final = mover.follow_flight_path.call_args.args[0]
        self.assertFalse(final.partial)
        self.assertEqual(final.end.flat(pin),0)
        self.assertEqual(final.points[0],XYZ(*moved.mount_feet))

    def test_city_14_uses_physical_hover_and_keeps_identity_and_atlas(self):
        old = airpath.FlightWindow(self.path, self.path.length, (), arrival=(1., .5))
        self.assertAlmostEqual(old.approach(self.gate, self.pin, old.end).y, 217.49)
        self.mover.track_chest_path = Mock(return_value=self.frame)
        with (patch.object(travel.Travel, "follow_leg", side_effect=AssertionError("sweep leg")),
              patch.object(travel.Travel, "follow_flight_path", side_effect=AssertionError("sweep arrival")),
              patch.object(self.mover, "choose_surface", side_effect=AssertionError("replace graph"))):
            self.mover.follow_leg(self.frame, self.box.point, safe_route.Flight(self.path.points, False))
        call = self.mover.track_chest_path.call_args
        path, window = call.args[0], call.kwargs["window"]
        self.assertIsInstance(window, travel.FlightRoute)
        self.assertEqual(self.path.end, self.pin)
        self.assertEqual(self.mover.pickup.box, self.box)
        self.assertIsNone(self.mover.pickup.stop)
        self.assertEqual(self.mover.pickup.presses, 0)
        self.assertEqual(path.points[:-1], self.path.points[:-1])
        self.assertAlmostEqual(path.end.y, 219.864779)
        self.assertLess(window.arrival[1], path.end.y-self.pin.y-self.frame.mount_below)
        self.driver.key.assert_not_called()

    def test_lid_raises_only_the_checked_stop_and_not_the_box(self):
        start = XYZ(*self.frame.mount_feet)
        high = replace(self.pin,y=self.pin.y+4.1)
        self.mover.passage_query = Mock(side_effect=[
            airpath.QueryError("contact"),airpath.QueryError("contact"),
            (self.frame,airpath.PassagePlan((start,high)))])
        route = safe_route.Flight([start,self.box.point],True)
        _,flight = self.mover.plan_departure(self.frame,route)
        self.assertEqual(flight.points,[start,high])
        self.assertEqual(self.mover.passage_query.call_args.args[1][-1],high)
        self.assertEqual(self.mover.pickup.stop,high)
        self.assertEqual(self.mover.pickup.box,self.box)

    def test_failure_or_no_reader_never_leads_to_unsurveyed_movement(self):
        import model
        frame = model.parse("1\nP\t100\t0\t10\t0\t1920\t1080\tplay\nEND\t100")
        self.assertEqual(frame.airpath,"UNAVAILABLE")
        self.mover.track_chest_path = Mock()
        self.mover.passage_query = Mock()
        route = safe_route.Flight(self.path.points,True,pending_terrain=True)
        for reply in ("","UNAVAILABLE"):
            with self.assertRaises(travel.RetrySegment):
                self.mover.replay(route,replace(self.frame,airpath=reply))
        self.mover.passage_query.assert_not_called()
        self.mover.track_chest_path.assert_not_called()

    def test_fixed_stops_walk_gates_and_other_endpoints_do_not_move(self):
        for case in ("fixed", "gate", "edited", "other", "world"):
            with self.subTest(case=case):
                path = Path(self.path.points, preserve=True, edited=case == "edited")
                box = replace(self.box, x=191 if case == "other" else self.box.x,
                              world=100 if case == "world" else 101)
                self.mover.pickup = chests.PickupInput(box, 14, stop=self.pin if case == "fixed" else None)
                self.mover.track_chest_path = Mock(return_value=self.frame)
                self.mover.follow_chest_path(path, self.frame, 0, walk_gate=1 if case == "gate" else None)
                call = self.mover.track_chest_path.call_args
                self.assertIs(call.args[0], path)
                self.assertIs(call.kwargs['window'].path, path)

    def test_vertical_gate_lower_than_hover_cannot_force_a_dive_then_climb(self):
        corner = XYZ(184, 220, 372)
        gate = XYZ(self.pin.x, self.pin.y+1.659, self.pin.z)
        path = Path([corner, gate, self.pin], preserve=True)
        self.mover.track_chest_path = Mock(return_value=self.frame)
        self.mover.follow_chest_path(path, self.frame, 0)
        revised = self.mover.track_chest_path.call_args.args[0]
        self.assertEqual(revised.points, [corner, hover(self.pin, self.frame.mount_below)])
        self.assertEqual(path.points, [corner, gate, self.pin])

    def test_recessed_chest_rechecks_low_side_contact_and_limits_docking_error(self):
        start = XYZ(*self.frame.mount_feet)
        failure = airpath.QueryError("contact")
        failure.frame = self.frame
        route = safe_route.Flight([start,self.pin],True)
        def inspect(f,points,kind):
            if kind=="AHEAD":
                i = next(i for i,p in enumerate(points) if p.flat(self.pin)>2.
                         and 0 < p.y-self.pin.y < 1.)
                return f,(i,start)
            self.assertEqual(kind,"SWEEP")
            clear = points[-1].y<self.pin.y+1 or points[-1].flat(start)<.01
            return f,airpath.Inspection("CLEAR" if clear else "HIT",1)
        self.mover.passage_query = Mock(side_effect=inspect)
        _,result = self.mover.local_approach(failure,start,self.pin,route)
        self.assertEqual(result.points[0],start)
        self.assertEqual(self.mover.passage_query.call_args.args[1],result.points)

        self.assertEqual(self.mover.pickup.stop,result.points[-1])
        path = Path(result.points,preserve=True,strict=True)
        path.surveyed=True
        self.assertLessEqual(self.mover.flight_arrival(path)[0]+path.end.flat(self.pin),3.)
        self.assertEqual(self.mover.pickup.box,self.box)

    def test_dense_lid_search_rejects_changed_contact_before_selecting_next(self):
        start = XYZ(*self.frame.mount_feet)
        failure = airpath.QueryError("contact")
        failure.frame = self.frame
        route = safe_route.Flight([start,self.pin],True)
        tried = []
        def inspect(f,points,kind):
            if kind=="AHEAD":
                if len(points)<70:
                    return f,False
                tried.append(points[1])
                return f,(1,start)
            self.assertEqual(kind,"SWEEP")
            clear = points[-1].flat(start)<.01 or (len(tried)>1 and points[-1]==tried[-1])
            return f,airpath.Inspection("CLEAR" if clear else "HIT",1)
        self.mover.passage_query = Mock(side_effect=inspect)
        _,result = self.mover.local_approach(failure,start,self.pin,route)
        self.assertEqual(len(tried),2)
        self.assertNotEqual(tried[0],tried[1])
        self.assertEqual(result.points,[start,tried[-1]])
        self.assertLess(tried[-1].flat(self.pin),3.)
        self.assertEqual(self.mover.pickup.stop,result.points[-1])
        path = Path(result.points,preserve=True,strict=True)
        path.surveyed=True
        self.assertLessEqual(self.mover.flight_arrival(path)[0]+path.end.flat(self.pin),3.)
        self.assertEqual(self.mover.pickup.box,self.box)

    def test_generated_flight_passed_turn_and_missed_join_do_not_steer_back(self):
        a,b,c = XYZ(0,40,0),XYZ(24,40,0),XYZ(24,40,20)
        for mover in (self.mover,travel.Travel(self.driver,Mock(),transit=True)):
            mover.keys = Mock()
            mover.steer_chest = Mock(side_effect=AssertionError("steered back"))
            mover.passage_query = Mock(side_effect=AssertionError("query in controller"))
            for xyz,partial in (((27,44,1),True),((26,40,0),False),((12,40,-4),False)):
                raw = replace(self.frame,mount_feet=xyz)
                path = Path([a,b] if partial else [a,b,c],preserve=True,strict=True)
                path.partial,path.surveyed = partial,True
                window = travel.FlightRoute(path,path.length,(3.,3.))
                if partial:
                    self.assertIs(mover.track_chest_path(path,raw,0.,window=window),raw)
                else:
                    with self.assertRaises(travel.ReplanFlight) as raised:
                        mover.track_chest_path(path,raw,0.,window=window)
                    self.assertIs(raised.exception.frame,raw)

    def test_crossed_vertex_already_on_adjacent_verified_chord_keeps_flying(self):
        a,b = XYZ(0,40,0),XYZ(24,40,0)
        for c,xyz in ((XYZ(24,40,20),(24,40,2)), (XYZ(48,40,0),(25.5,40,0)),
                      (XYZ(44,40,20),(26,40,2))):
            mover=travel.Travel(self.driver,Mock(),transit=True)
            mover.keys=Mock()
            mover.replay_speed=Mock()
            mover.pan_route=Mock(return_value=0.)
            mover.passage_query=Mock(side_effect=AssertionError("unexpected replan"))
            mover.next=Mock(side_effect=StopIteration)
            mover.steer_chest=Mock(return_value={87})
            path=Path([a,b,c],preserve=True,strict=True)
            path.surveyed=True
            f=replace(self.frame,mount_feet=xyz,forward=(0.,0.,1.))
            with self.assertRaises(StopIteration):
                mover.follow_flight_path(path,f,23.)
            self.assertTrue(any('已接上后续路径线' in row.args[0] for row in mover.log.call_args_list))
            self.assertFalse(any(not row.args[1] for row in mover.replay_speed.call_args_list))

    def test_valley_47_short_horizontal_crossing_does_not_finish_long_ascent(self):
        a,b = XYZ(407.926,221.663,353.722),XYZ(410.633,248.343,353.205)
        path = Path([a,b],preserve=True,strict=True)
        path.partial = path.surveyed = True
        window = travel.FlightRoute(path,path.length,(3.,3.))
        raw = replace(self.frame,mount_feet=(411.,225.27,353.44))
        end = replace(raw,mount_feet=(411.,248.4,353.44))
        self.mover.next = Mock(return_value=end)
        self.mover.pan_route = Mock(return_value=0.)
        self.mover.replay_speed = Mock()
        result = self.mover.track_chest_path(path,raw,0.,window=window)
        self.assertIs(result,end)
        self.assertEqual(self.mover.replay_speed.call_args_list[0].args[1],{32})

    def test_valley_36_stationary_sole_ignores_reported_speed_and_pulse_gaps(self):
        still = travel.FlightStillness()
        for i in range(31):
            f = replace(self.frame,motion_ms=100*i,x=548.24+.05*(i%2),y=224.71,
                        z=-343.78,mount_speed=9.12)
            elapsed = still.observe(f,{87} if i%3==0 else set(),pulsed=True)
        self.assertEqual(elapsed,3.)
        self.assertEqual(still.observe(replace(f,motion_ms=3600),set(),pulsed=True),0.)
        self.assertEqual(still.observe(replace(f,motion_ms=3700),{87},pulsed=True),0.)

    def test_retry_leaves_lid_then_sweeps_from_actual_offset(self):
        f=replace(self.frame,mount_feet=(self.pin.x,self.pin.y+3,self.pin.z))
        lines=[]
        def query(frame,points,mode):
            self.assertEqual(points[0],XYZ(*frame.mount_feet))
            if mode=='AHEAD':
                return frame,(1,points[0])
            self.assertEqual(mode,'SWEEP')
            lines.append(points)
            return frame,airpath.Inspection('CLEAR',len(points)-1)
        def fly(path,frame,*args,**kwargs):
            self.assertEqual(path.points,lines[-1])
            return replace(frame,mount_feet=(path.end.x+.15,path.end.y,path.end.z))
        self.mover.passage_query=Mock(side_effect=query)
        self.mover.track_chest_path=Mock(side_effect=fly)
        self.mover.zones=()
        f,ok=self.mover.retry_pickup(f,self.mover.pickup,Mock(),(),1)
        self.assertTrue(ok)
        self.assertGreater(lines[0][-1].flat(self.pin),6)
        self.assertAlmostEqual(lines[1][0].flat(lines[0][-1]),.15)
        self.assertAlmostEqual(lines[1][-1].flat(self.pin),1.85)
        self.assertEqual(self.mover.pickup.stop,lines[1][-1])
        self.assertIsNone(self.mover.retry_watch)

    def test_retry_rejects_obstruction_after_choosing_exit(self):
        a=XYZ(*self.frame.mount_feet)
        self.mover.passage_query=Mock(side_effect=[(self.frame,(1,a)),
                (self.frame,airpath.Inspection('HIT',1,'LINE'))])
        self.mover.track_chest_path=Mock()
        self.assertFalse(self.mover.pickup_retry_leg(self.frame,self.box,1,returning=False)[1])
        self.mover.track_chest_path.assert_not_called()

    def test_rejoin_ignores_passed_turn_and_rechecks_ahead_detour(self):
        a,b,c,d=XYZ(0,20,0),XYZ(1,20,0),XYZ(19,20,0),XYZ(32,20,8)
        f=replace(self.frame,mount_feet=(2,20,1))
        start=XYZ(*f.mount_feet)
        turn=XYZ(9,20,4)
        self.mover.passage_query=Mock(side_effect=[
            (f,airpath.Inspection('HIT',1,'LINE')),(f,(1,start,turn)),
            (f,airpath.Inspection('CLEAR',3))])
        _,line=self.mover.replan_suffix(f,start,[b,c,d])
        self.assertEqual(line,[start,turn,c,d])
        self.assertEqual(self.mover.passage_query.call_args.args[1],line)
        self.assertNotIn(a,line)

    def test_rejoin_updates_feet_only_inside_verified_margin(self):
        start = XYZ(0, 20, 0)
        end = XYZ(18, 20, 0)
        f = replace(self.frame, mount_feet=(0, 20, 0), mount_speed=10.)
        for drift in (2.6, 2.8):
            fresh = replace(f, mount_feet=(0, 20, drift))
            self.mover.passage_query = Mock(return_value=(
                fresh, airpath.Inspection("BUFFERED", 1, margin=2.7)))
            _, line = self.mover.replan_suffix(f, start, [end])
            self.assertEqual(self.mover.passage_query.call_args.args[-1], "REJOIN")
            self.assertEqual(line, [XYZ(*fresh.mount_feet) if drift < 2.7 else start, end])

    def test_blocked_continuation_does_not_use_unverified_suffix(self):
        start=XYZ(*self.frame.mount_feet)
        self.mover.passage_query=Mock(return_value=(self.frame,airpath.Inspection('HIT',2,'END')))
        _,line=self.mover.replan_suffix(self.frame,start,[self.gate,self.pin])
        self.assertIsNone(line)
        self.mover.passage_query.assert_called_once()

    def test_coast_rechecks_connector_skipping_only_crossed_bends(self):
        line = [XYZ(0,40,0),XYZ(2,40,0),XYZ(7,40,6),XYZ(14,41,12)]
        raw = replace(self.frame,mount_feet=(3,40,1))
        self.mover.passage_query = Mock(side_effect=[
            (raw,airpath.Inspection("CLEAR",2)),(raw,airpath.Inspection("HIT",1,"LINE"))])
        _,result = self.mover.refresh_flight_start(raw,line)
        self.assertEqual(result,[XYZ(3,40,1),*line[2:]])
        self.mover.passage_query.assert_called_once_with(raw,result,"SWEEP")
        self.assertIsNone(self.mover.refresh_flight_start(raw,line)[1])
        self.assertEqual(line[0],XYZ(0,40,0))

    def test_generated_replan_uses_current_feet_and_original_destination(self):
        start,turn = self.path.points[:2]
        raw = replace(self.frame,airpath="READY")
        shifted = replace(raw,mount_feet=(193,222,375))
        end = hover(self.pin,raw.mount_below)
        foot = XYZ(*shifted.mount_feet)
        self.mover.passage_query = Mock(side_effect=[
            (raw,airpath.PassagePlan((start,turn,end))),
            (shifted,airpath.PassagePlan((foot,end)))])
        self.mover.track_chest_path = Mock(side_effect=[travel.ReplanFlight(shifted,"偏航"),shifted])
        route = safe_route.Flight([start,self.pin],True)
        self.assertIs(self.mover.generated_flight(raw,route),shifted)
        self.assertEqual(self.mover.passage_query.call_args.args[1],[foot,end])
        self.assertEqual(self.mover.track_chest_path.call_args.args[0].points,[foot,end])
        self.assertEqual(route.points,[start,self.pin])

    def test_chest_and_sweep_navigation_never_query_physics(self):
        for mover in (self.mover, travel.Travel(self.driver, Mock(),transit=True)):
            path = Path([self.gate, self.pin],preserve=True)
            mover.keys = Mock()
            mover.pan_route = Mock(return_value=0.)
            mover.next = Mock(side_effect=AssertionError("unexpected motion"))
            raw = replace(self.frame,mount_feet=(self.pin.x,self.pin.y,self.pin.z))
            mover.auto_terrain = False
            follow = mover.follow_chest_path if mover.mounted_route else mover.follow_flight_path
            with patch.object(airpath.Passage, "begin", side_effect=AssertionError("live physics")):
                self.assertIs(follow(path,raw,0.), raw)

    def test_valley_42_can_rest_on_lid_without_dismount_or_unverified_f(self):
        box = chests.Chest(100,42,"ChestSilver",426.86,153.52,20.03)
        self.mover.pickup = chests.PickupInput(box,42)
        top = replace(self.frame,world=100,x=box.x,y=box.y+3.7,z=box.z,locked=0)
        self.assertFalse(self.mover.stopped_at_pickup(replace(top,mount=0)))
        self.assertFalse(self.mover.stopped_at_pickup(replace(top,y=box.y+5.5)))
        self.assertTrue(self.mover.stopped_at_pickup(top))
        self.assertEqual(self.mover.pickup.stop,XYZ(top.x,top.y,top.z))
        self.driver.key.assert_not_called()

    def test_resting_on_lid_ends_descent_even_without_a_held_key(self):
        box = chests.Chest(100,42,"ChestSilver",426.86,153.52,20.03)
        self.mover.pickup = chests.PickupInput(box,42)
        pin = XYZ(box.x,box.y,box.z)
        path = Path([replace(pin,y=159.02),pin],preserve=True)
        top = replace(self.frame,world=100,mount_feet=(pin.x,pin.y+3.7,pin.z),
                      locked=0,mount_floor=True,motion_ms=1000)
        now = 1.
        def step(f):
            nonlocal now
            now += .1
            self.assertLess(now, 3.)
            return replace(f,seq=f.seq+1,motion_ms=f.motion_ms+100)
        self.mover.next = step
        self.mover.pan_route = Mock(return_value=0.)
        self.mover.replay_speed = Mock()
        with (patch("travel.time.monotonic",new=lambda: now),
              patch.object(airpath.Passage,"begin",side_effect=AssertionError("physics during replay"))):
            end = self.mover.follow_chest_path(path,top,0.)
        self.assertEqual(self.mover.pickup.stop,XYZ(*top.mount_feet))
        self.assertTrue(end.mounted)
        self.driver.key.assert_not_called()

    def test_half_metre_relay_can_request_forward_cast_only_on_checked_route(self):
        a, b = XYZ(0, 233.67, 0), XYZ(0, 233.17, 0)
        path = Path([a, b, XYZ(2, 229.50, 18)], preserve=True)
        sole = XYZ(.83, 234.73, -.68)
        self.assertFalse(path.recovery_marks(sole, 0., 1, .5))
        self.assertTrue(path.recovery_marks(sole, 0., 1, path.length))
        path.hover_stops = (b,)
        self.assertFalse(path.recovery_marks(sole, 0., 1, path.length))
