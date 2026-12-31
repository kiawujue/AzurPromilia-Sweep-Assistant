"""Offline drift replay. Run from Navigator with lupa installed, no game or input devices."""
import argparse
import math
import statistics
import sys
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from lupa.lua55 import LuaRuntime

ROOT=Path(__file__).resolve().parents[1]
args=argparse.ArgumentParser()
args.add_argument("--source", type=Path, default=ROOT)
args.add_argument("--runs", type=int, default=15)
args.add_argument("--tick", type=int, default=110)
opt=args.parse_args()
sys.path[:0]=[str(opt.source.resolve()),str(ROOT)]
import airpath
import travel
import safe_route
from following import XYZ
from test_ground_route import mounted

lua=LuaRuntime()
solve=lua.execute(Path(__file__).with_name('test_terrain.lua').read_text(encoding='utf-8-sig'),
                  'benchmark',(opt.source/'airpath.lua').read_text(encoding='utf-8-sig'))
route=[XYZ(*p) for p in [(0,12,0),(18,12,0),(25,19,10),(42,19,10),
                          (48,14,-8),(66,14,-8),(70,20,0),(88,20,0)]]
def query(kind,points,blocked):
    return solve(kind,blocked,lua.table_from([n for p in points for n in (p.x,p.y,p.z)]))

class Resumed(Exception):
    pass

class Replay(travel.Travel):
    def __init__(self,blocked,offset):
        super().__init__(SimpleNamespace(interrupted=0,turn=Mock(),spot=None),lambda msg:None,transit=True)
        self.blocked=blocked
        self.offset=offset
        self.planned=None
        self.first=True
        self.queries=[]
        self.ticks=0
        self.frame=mounted(world=100,x=0,y=12,z=0,mount_feet=(0,12,0),mount_speed=0.,
                           forward=(1.,0.,0.),top_page="pageMainCity",airpath="READY")
        self.start_time=None

    def plan_departure(self,frame,original):
        if self.first:
            self.first=False
            return frame,safe_route.Flight(route.copy(),False)
        return super().plan_departure(frame,original)

    def next(self,f):
        self.ticks+=1
        assert self.ticks<140,"did not resume steering"
        if self.d.turn.called:
            dx=self.d.turn.call_args.args[0]
            yaw=math.atan2(f.forward[0],f.forward[2])+math.radians(dx*self.yaw_gain)
            f=replace(f,forward=(math.sin(yaw),0.,math.cos(yaw)))
            self.d.turn.reset_mock()
        return replace(f,seq=f.seq+1,motion_ms=f.motion_ms+opt.tick)

    def replay_speed(self,f,keys,*args,**kwargs):
        if self.planned is not None and keys:
            raise Resumed()

    def keys(self,desired=()):
        self.held=set(desired)

    def passage_query(self,f,points,kind):
        result,slices=query(kind,points,self.blocked)
        self.queries.append((kind,slices))
        for _ in range(max(1,math.ceil(slices*1000/60/opt.tick))):
            f=self.next(f)
        probe=airpath.Passage(f,points,kind=kind)
        probe.deadline=math.inf
        try:
            return f,probe.check(replace(f,airpath=probe.token+' '+result.replace('\n','|')))
        except airpath.QueryError as exc:
            exc.frame=f
            raise

    def track_chest_path(self,path,f,s,**kw):
        if self.start_time is None:
            f=replace(f,x=10,z=-self.offset,mount_feet=(10,12,-self.offset))
            self.start_time=time.perf_counter_ns()
            try:
                return super().track_chest_path(path,f,s,**kw)
            except travel.ReplanFlight as exc:
                assert '偏离' in str(exc),str(exc)
                self.detect=time.perf_counter_ns()
                raise
        self.planned=list(path.points)
        self.done=time.perf_counter_ns()
        self.plan_ticks=self.ticks
        return super().track_chest_path(path,f,s,**kw)

    def check(self):
        goal=replace(route[-1],y=route[-1].y-self.frame.mount_below-.65)
        try:
            self.generated_flight(self.frame,safe_route.Flight([route[0],goal],False))
        except Resumed:
            elapsed=(time.perf_counter_ns()-self.start_time)*1e-6
        else:
            raise AssertionError('no steering request')
        assert self.planned[0]==XYZ(10,12,-self.offset)
        assert self.planned[-1].distance(route[-1])<.01
        check,_=query('SWEEP',self.planned,self.blocked)
        assert check.startswith('CLEAR'), (self.planned,check)
        return (self.detect-self.start_time)*1e-6,(self.done-self.detect)*1e-6,elapsed

print('route',len(route)-1,'edges,',round(sum(a.distance(b) for a,b in zip(route,route[1:])),1),'m')
for blocked,offset in ((False,5),(False,9),(True,5)):
    assert query("SWEEP",route,blocked)[0]=="CLEAR 7"
    rows=[]
    for i in range(opt.runs+1):
        r=Replay(blocked,offset)
        row=r.check()
        if i:rows.append(row)
    med=[round(statistics.median(c),3) for c in zip(*rows)]
    print('blocked',blocked,'offset',offset,'median ms [detect,plan,to keys]',med,
          'p95 total',round(sorted(t[2] for t in rows)[math.ceil(.95*len(rows))-1],3),
          'queries',r.queries,'estimated ms [plan,to keys]',r.plan_ticks*opt.tick,r.ticks*opt.tick,
          'edges',len(r.planned)-1)
