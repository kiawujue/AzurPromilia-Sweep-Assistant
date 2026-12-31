from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import airpath
import route_preview
import safe_route
import task_flights
import travel
from following import XYZ
from test_ground_route import mounted


class TaskFlights(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        for module, name in ((airpath, "SWEEP"), (route_preview, "PLAN"), (route_preview, "FLIGHT")):
            self.enterContext(patch.object(module, name, root / name))
        self.frame = mounted(airpath="READY")
        self.driver = SimpleNamespace(spot=SimpleNamespace(line=2), wait=self.read)
        self.replies = []
        self.start = XYZ(0,10,0)
        self.goal = XYZ(70,10,0)
        self.route = safe_route.Flight([self.start,self.goal],False)

    def read(self, **kwargs):
        token, _, kind, *_ = airpath.SWEEP.read_text().split()
        self.assertEqual(kind, "ROUTES")
        return replace(self.frame,seq=kwargs["after"]+1,airpath=token+" "+self.replies.pop(0))

    def test_batch_never_connects_separate_transfers(self):
        pairs = {i:[XYZ(100*i,10,0),XYZ(100*i+8,10,0)] for i in range(65)}
        self.replies = ["ROUTES"+"|D"*64, "ROUTES|G 6404 14 5"]
        task_flights.prepare(self.driver,self.frame,100,pairs,Mock())
        lines = self.driver.task_flights[1]
        self.assertEqual(len(lines),65)
        self.assertEqual(lines[64],(pairs[64][0],XYZ(6404,14,5),pairs[64][-1]))
        self.assertFalse(airpath.SWEEP.exists())

    def test_repair_does_not_mutate_shared_vertices_or_next_station(self):
        self.replies = ["ROUTES|D|G 32 16 5"]
        self.driver.itinerary = {"100":{"3":[[70,10,0],[80,10,0]]}}
        task_flights.prepare(self.driver,self.frame,100,{2:self.route.points},Mock())
        mover = travel.Travel(self.driver,Mock(),transit=True)
        plan = self.driver.task_flights[1]
        before = route_preview.PLAN.read_bytes()
        candidate, tail = task_flights.candidate(mover,self.frame,self.route)
        self.assertFalse(tail)
        self.assertEqual(candidate[1],XYZ(32,16,5))
        candidate[1] = XYZ(30,22,5)
        candidate.pop()
        self.assertEqual(plan[2],(self.start,XYZ(32,16,5),self.goal))
        self.assertEqual(plan[2][-1],plan[3][0])
        with self.assertRaises(TypeError):
            plan[2] = tuple(candidate)
        self.assertEqual(route_preview.PLAN.read_bytes(),before)
        self.assertEqual(self.route.points,[self.start,self.goal])
        route_preview.clear_plan()
        self.assertFalse(route_preview.PLAN.exists())

    def test_long_route_keeps_future_bends(self):
        self.goal = XYZ(180,10,0)
        self.route.points[-1] = self.goal
        self.replies = ["ROUTES|G 118 26 10"]
        task_flights.prepare(self.driver,self.frame,100,{2:self.route.points},Mock())
        mover = travel.Travel(self.driver,Mock(),transit=True)
        part, tail = task_flights.candidate(mover,self.frame,self.route)
        p = part[-1]
        self.assertLessEqual(self.start.flat(p),96)
        current = replace(self.frame,mount_feet=(p.x,p.y,p.z))
        following,_ = task_flights.candidate(mover,current,self.route,tail)
        self.assertEqual(following[1],XYZ(118,26,10))

    def test_invalid_or_old_reader_preserves_endpoints_only(self):
        for response in ("ERR request","ROUTES|G nan 3 4","ROUTES|G 4 3","ROUTES|D|D"):
            self.replies = [response]
            task_flights.prepare(self.driver,self.frame,100,{2:self.route.points},Mock())
            self.assertEqual(self.driver.task_flights[1][2],(self.start,self.goal))
            self.assertFalse(airpath.SWEEP.exists())

    def test_automatic_bends_are_suggestions_and_direct_always_wins(self):
        mover = travel.Travel(self.driver, Mock(), transit=True)
        pts = [self.start, XYZ(20,22,7), XYZ(30,20,8), self.goal]
        mover.passage_query = Mock(return_value=(self.frame,airpath.Inspection("CLEAR",1)))
        self.assertEqual(mover.checked_template(self.frame,pts)[1],[self.start,self.goal])
        mover.passage_query.assert_called_once_with(self.frame,[self.start,self.goal],"SWEEP")
        short = (self.start,XYZ(30,12,6),self.goal)
        mover.passage_query = Mock(side_effect=[
            (self.frame,airpath.Inspection("HIT",1,"LINE")),
            (self.frame,airpath.PassagePlan(short))])
        self.assertEqual(mover.checked_template(self.frame,pts)[1],list(short))
        self.assertEqual(mover.passage_query.call_args.args[1],pts)
        self.assertEqual(len(pts),4)

    def test_long_leg_uses_whole_checked_chord_or_crops_unknown_terrain(self):
        goal = XYZ(175,10,0)
        self.driver.task_flights = (100,{2:(self.start,goal)})
        mover = travel.Travel(self.driver,Mock(),transit=True)
        route = safe_route.Flight([self.start,goal],False)
        local,tail = task_flights.candidate(mover,self.frame,route)
        full,_ = task_flights.candidate(mover,self.frame,route,whole=True)
        self.assertTrue(tail)
        self.assertLessEqual(local[-1].x,96)
        self.assertEqual(full[-1].x,175)
        mover.passage_query = Mock(return_value=(self.frame,airpath.PassagePlan(tuple(full))))
        mover.follow_flight_path = Mock(return_value=self.frame)
        mover.generated_flight(self.frame,route)
        mover.passage_query.assert_called_once_with(self.frame, full, "SHORTCUT")
        self.assertEqual(mover.follow_flight_path.call_args.args[0].points,full)
        mover.passage_query = Mock(side_effect=[airpath.QueryError("unloaded"),
                                                 (self.frame,airpath.Inspection("CLEAR",1))])
        mover.track_chest_path = Mock(side_effect=StopIteration)
        with self.assertRaises(StopIteration):
            mover.generated_flight(self.frame,route)
        self.assertEqual(mover.track_chest_path.call_args.args[0].points,local)
        self.assertTrue(mover.track_chest_path.call_args.args[0].partial)

    def test_wider_search_cannot_replace_a_shorter_clear_approach_or_fly_unknown(self):
        mover = travel.Travel(self.driver,Mock(),transit=True)
        route = [self.start,XYZ(30,10,5),self.goal]
        far = airpath.PassagePlan((self.start,XYZ(30,40,0),self.goal))
        hit = self.frame,airpath.Inspection("HIT",1,"LINE")
        mover.passage_query = Mock(side_effect=[hit,(self.frame,far),
            (self.frame,airpath.Inspection("CLEAR",2)),hit,airpath.QueryError("unloaded"),
            (self.frame,airpath.Inspection("UNKNOWN",1))])
        self.assertEqual(mover.checked_template(self.frame,route)[1],route)
        self.assertIsNone(mover.checked_template(self.frame,route)[1])
