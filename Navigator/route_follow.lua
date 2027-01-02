-- Only the next short piece may drive the player. Feet follow terrain
-- independently of the chord between the graph's two endpoint heights.
local function walkProbe(a,b)
    local P,ignore=U.Physics,U.QueryTriggerInteraction.Ignore
    local d=b-a
    local span=math.sqrt(d.x*d.x+d.z*d.z)
    local run=math.min(span,2.4)
    local prev=a
    local n=math.max(1,math.ceil(run/.38))
    for i=1,n do
        local q=a+d*(math.min(1,run/math.max(.001,span))*i/n)
        local p=below(V(q.x,prev.y+.48,q.z))
        if not p or p.y-prev.y>.68 or p.y-prev.y<-.80 then return '地面断层' end
        -- Ignore support brushing the feet, but check the torso in both
        -- directions so a wall cannot be mistaken for a walkable slope.
        local low,high=V(0,.90,0),V(0,1.32,0)
        local delta=p-prev
        if P.CheckCapsule(p+low,p+high,.24,153089,ignore) then return '前方有障碍' end
        if delta.magnitude>.01 and
            (P.CapsuleCast(prev+low,prev+high,.24,delta.normalized,delta.magnitude,153089,ignore)
            or P.CapsuleCast(p+low,p+high,.24,(prev-p).normalized,delta.magnitude,153089,ignore)) then
            return '前方有障碍'
        end
        prev=p
    end
end
-- Metres from the hero's feet. The horizontal disc and
-- the two signed Y limits are independent, including at their edges.
local laneXZ,laneLow,laneHigh=FlightLane.radius,FlightLane.low,FlightLane.high
local function inReach(d)
    return d.x*d.x+d.z*d.z<=laneXZ*laneXZ and d.y>=laneLow-.0001 and d.y<=laneHigh+.0001
end
-- Passing an endpoint or joining at the route itself is distinct from
-- accepting an offset for cruise. A low pass needs lift, never a U-turn.
local function nearGate(d)
    return d.x*d.x+d.z*d.z<=laneXZ*laneXZ and math.abs(d.y)<=laneHigh
end
local function flat(a,b)
    return math.sqrt((a.x-b.x)^2+(a.z-b.z)^2)
end
-- Sample the route Y at the feet's horizontal station. A height error
-- on a ramp must not also become a lateral steering error.
local function stationOnEdge(a,b,pos)
    local d=b-a
    local r=pos-a
    local horizontal=d.x*d.x+d.z*d.z
    local u
    if horizontal<.01 or d.y*d.y>7.5625*horizontal then
        u=(r.x*d.x+r.y*d.y+r.z*d.z)/math.max(.0001,d.sqrMagnitude)
    else
        u=(r.x*d.x+r.z*d.z)/horizontal
    end
    return a+d*math.max(0,math.min(1,u))
end
-- Project the live position once when acquiring a polyline. Do not jump
-- to a later leg at a crossing while tracking that same polyline.
local function acquire(p,pos,ride,fixed)
    local closest,index,point=math.huge,2,nil
    local limit=fixed and #p or math.min(#p,12)
    for i=2,limit do
        local a,b=p[i-1],p[i]
        local delta,x=b-a,pos-a
        local dot=x.x*delta.x+x.z*delta.z+(ride and x.y*delta.y or 0)
        local size=delta.x^2+delta.z^2+(ride and delta.y^2 or 0)
        local q=a+delta*math.max(0,math.min(1,dot/math.max(.0001,size)))
        local d=ride and (q-pos).magnitude or flat(q,pos)+math.max(0,math.abs(q.y-pos.y)-2.5)
        if d<closest-.05 then closest,index,point=d,i,q end
        if d<.25 then break end
    end
    -- Keep a small excursion under normal steering. Only a distant
    -- starting position needs a separate link to the fixed route.
    return index,fixed and closest>(ride and 6 or 1.1) and point or nil
end
local function wrap(angle)
    return (angle+180)%360-180
end
local function yaw(a,b)
    return math.deg(math.atan(b.x-a.x,b.z-a.z))
end
-- Look along the native polyline. Count short collinear edges toward
-- the runway but never aim through a sharp corner just to keep sprinting.
local function aimPoint(pos,p,i,first,joining)
    local range=flat(pos,first)
    if joining or i==#p then return first,range end
    local aim,runway=first,range
    local base=yaw(pos,first)
    for j=i+1,math.min(#p,i+30) do
        local a,b=p[j-1],p[j]
        local d=flat(a,b)
        if d>.05 then
            if math.abs(wrap(yaw(a,b)-base))>32 or math.abs(wrap(yaw(pos,b)-base))>17 then break end
            if runway<3.6 then aim=a+(b-a)*math.min(1,(3.6-runway)/d) end
            runway=runway+d
            if runway>22 then break end
        end
    end
    return aim,runway
end
local function canDash(hero)
    local d=hero.data
    local slot=CS.Lens.Gameplay.Modules.BigWorld.ESkillSlotType.Evade
    local skill=d.skillProperty:GetSkillBySlot(S.Convert.ToInt32(slot))
    if not skill or not skill.coolDown or d.IsInSwitch then return false end
    if skill.coolDown:InCD() then return false end
    local cost=skill.config.spCost
    return cost<=0 or d.aliveProperty.luaSp>=cost
end
local function walkControl(hero,pos,aim,runway,joining,t)
    local D=drive
    local w=D.walk or {gain=.079,lastDash=-100,charges=0}
    D.walk=w
    local f=U.Camera.main.transform.forward
    if f.x*f.x+f.z*f.z<.01 then D.stop('镜头过于垂直');return end
    local angle=math.deg(math.atan(f.x,f.z))
    local err=wrap(yaw(pos,aim)-angle)
    local abs=math.abs(err)
    local settled=true
    if w.dx then
        local measured=wrap(angle-w.angle)/w.dx
        if measured>.018 and measured<.55 then
            w.gain=w.gain*.65+measured*.35
            w.dx=nil
        elseif t-w.sent<.18 then settled=false
        else w.dx=nil end
    end
    if abs>1.7 and settled then
        local dx=math.max(-310,math.min(310,err*.70/w.gain))
        if not D.pan(dx) then return end
        w.angle,w.dx,w.sent=angle,dx,t
    end
    -- Align first. The only walking movement direction is forward.
    if abs>(w.start and 35 or 19) then
        w.start,w.running,w.rearm=nil,false,nil
        D.state=string.format('镜头对线 %.0f°',abs)
        D.hold('')
        return
    end
    if not w.start then w.start,w.from=t,pos end
    local left=flat(pos,target)
    local room=math.min(runway,left)
    local ok,available=pcall(canDash,hero)
    local ready=ok and available
    if t-w.lastDash>=1.55 then w.charges=0 end
    local safe=not joining and room>=8 and abs<=10 and t-w.start>=.2
        and flat(pos,w.from)>=.45 and hero.characterMovement.isGrounded
    if room<4.5 or abs>22 or joining then
        w.running,w.rearm=false,nil
    elseif w.running then
        -- A new down edge spends the next available dash. W stays held.
        if safe and ready and room>=14 and t-w.lastDash>=.85 and w.charges<3 then
            w.running,w.rearm=false,t+.055
        end
    elseif safe and ready and t-w.lastDash>=.56 and w.charges<3 and (not w.rearm or t>=w.rearm) then
        w.running,w.rearm,w.lastDash,w.charges=true,nil,t,w.charges+1
        w.total=(w.total or 0)+1
    end
    local text=joining and '接回路线' or w.running and '疾跑' or '步行'
    D.state=string.format('%s · %.1f m · 冲刺 %d',text,left,w.total or 0)
    D.hold(w.running and 'W,LeftShift' or 'W',left<1.5 and .072 or nil)
end
-- Air steering uses the actual camera axes. Positive MouseState.delta.y
-- looks up. Learn the two sensitivities independently as the view moves.
local function axis(a,angle,err,limit,t,precision)
    if a.delta then
        local gain=wrap(angle-a.before)/a.delta
        if gain>.018 and gain<.55 then
            a.gain=.65*a.gain+.35*gain
            a.delta=nil
        elseif t-a.sent<.18 then return 0
        else a.delta=nil end
    end
    if math.abs(err)<(precision or 1.25) then return 0 end
    a.delta=math.max(-limit,math.min(limit,err*(math.abs(err)>18 and .8 or .62)/a.gain))
    a.before,a.sent=angle,t
    return a.delta
end
local function project(a,b,pos)
    local d=b-a
    local r=pos-a
    local u=(r.x*d.x+r.y*d.y+r.z*d.z)/math.max(.0001,d.sqrMagnitude)
    return a+d*math.max(0,math.min(1,u))
end
-- A short forward chord only needs the two real bodies. The all-yaw
-- steering envelope is reserved for boost and speculative long shortcuts.
local function liveClear(ride,a,b)
    local P,ignore=U.Physics,U.QueryTriggerInteraction.Ignore
    local hero=E.ControllingHeroEntity.entity
    local box=hero.characterMovement.collider.bounds
    local origin=V(box.center.x,box.min.y,box.center.z)
    if heroSole then origin=heroSole(hero,origin) end
    local d=b-a
    if d.magnitude<.02 then return true end
    local function clear(entity)
        local c=entity.characterMovement.collider
        if not c.enabled or c.isTrigger then return false end
        local tr=c.transform
        local scale=tr.lossyScale
        local x,y,z=math.abs(scale.x),math.abs(scale.y),math.abs(scale.z)
        local axis,h,r=tr.up,y,math.max(x,z)
        if c.direction==0 then axis,h,r=tr.right,x,math.max(y,z)
        elseif c.direction==2 then axis,h,r=tr.forward,z,math.max(x,y) end
        r=r*c.radius
        local extent=axis*math.max(0,c.height*h*.5-r)
        local centre=tr:TransformPoint(c.center)-origin+a
        local lo,hi=centre-extent,centre+extent
        return not P.CapsuleCast(lo,hi,r,d.normalized,d.magnitude,153105,ignore)
            and not P.CheckCapsule(lo+d,hi+d,r,153105,ignore)
            and not P.CapsuleCast(lo+d,hi+d,r,(a-b).normalized,d.magnitude,153105,ignore)
    end
    return clear(hero) and clear(ride)
end
-- Keep the original graph intact. First try joining near the projection,
-- then a few forward stations. Never accept an unchecked snapped shortcut.
local function findLink(pos,p,i,ride,D)
    local job={start=pos}
    local near=stationOnEdge(p[i-1],p[i],pos)
    local candidates={}
    local function add(q,k)
        if (pos-q).magnitude<1.3 then return end
        if k<#p and (p[k]-q).magnitude<1.6 then k=k+1 end
        for _,c in ipairs(candidates) do if (c.q-q).magnitude<1 then return end end
        candidates[#candidates+1]={q=q,k=k}
    end
    local lead=p[i]-near
    if lead.magnitude>2 then
        add(near+lead*math.min(1,4/lead.magnitude),i)
    end
    if D.initialJoin then add(near,i) end
    local a,along=near,0
    for j=i,math.min(#p,i+9) do
        local d=p[j]-a
        local len=d.magnitude
        for _,offset in ipairs({4,9,16,23}) do
            if offset>along and offset<=along+len then add(a+d*((offset-along)/len),j) end
        end
        along=along+len
        if along<=24 and (along>1.6 or j==#p) then add(p[j],j) end
        if along>24 or #candidates>=6 then break end
        a=p[j]
    end
    if #candidates==0 and i==#p then add(p[i],i) end
    local function solve(test,graph,_,_,_,_,editAir)
        local function accept(path,c,native)
            if not path or #path<2 then return false end
            for k=2,#path do
                local a,b=path[k-1],path[k]
                if not FlightLane.clear(U,a,b,D.guard,D.pickupEnd,D.radius) then
                    -- Near a wall or floor the steering envelope can overlap
                    -- scenery at rest. Only allow a measured vertical exit.
                    if not D.initialJoin or k~=2 or flat(a,b)>.05 or b.y-a.y<1.1
                            or D.guard and D.guard(a,b) or not liveClear(ride,a,b)
                            or not FlightLane.clear(U,a+V(0,1.1,0),b,D.guard) then return false end
                end
            end
            local result=test(path)
            if result~='CLEAR '..(#path-1) then
                if not result:match('^HIT') or not native and (c.q-pos).magnitude>8 then return false end
                if #path>14 then return false end
                for k=2,#path do
                    if not liveClear(ride,path[k-1],path[k]) then return false end
                    if k%3==0 then coroutine.yield('WAIT') end
                end
            end
            job.link={path=path,index=2,resume=c.k}
            return true
        end
        for _,c in ipairs(candidates) do
            if accept({pos,c.q},c) then return 'OK' end
        end
        if D.initialJoin then
            -- A nearby wall may block every forward chord. Check a short
            -- vertical or side exit before asking for any local graph link.
            for _,step in ipairs({V(0,3,0),V(0,6,0),V(3,0,0),V(-3,0,0),V(0,0,3),V(0,0,-3)}) do
                local exit=pos+step
                for j=1,math.min(3,#candidates) do
                    local c=candidates[j]
                    if accept({pos,exit,c.q},c) then return 'OK' end
                end
                coroutine.yield('WAIT')
            end
        end
        for _,j in ipairs({1,math.min(3,#candidates),#candidates}) do
            local c=candidates[j]
            if not c then break end
            if (not D.initialJoin or ((c.q-pos).magnitude<=24 and (c.q-p[#p]).magnitude>1.25))
                    and accept(editAir(pos,c.q),c,true) then return 'OK' end
            if j==#candidates then break end
        end
        return 'BLOCKED'
    end
    job.run=query({pos,near},solve,ride)
    return job
end
local function stepJob(job)
    if job and not job.result then
        local r=job.run()
        if r~='WAIT' then job.result=r end
    end
end
local function boostInfo(ride)
    local m=ride.data
    if S.Convert.ToInt32(m.mountStatus)~=6 then return false end
    local cd=m.dodgeCoolDown
    if not cd or cd:InCD() or not cd:Ready() then return false end
    local v=ride.characterMovement.velocity
    local speed=v.magnitude
    local k=m.mountControlConfig.airMoveParam.sprintVelocityCurve.keys
    if k.Length==0 then return false end
    return true,speed,math.max(.5,k[k.Length-1].time)
end
-- Count collinear native edges together. A boost must fit before a bend
-- and the rider plus mount must clear the entire straight stopping distance.
local function straightEnd(pos,p,i)
    local a,q=p[i-1],p[i]
    local base=(q-a).normalized
    for j=i+1,math.min(#p,i+32) do
        local b=p[j]
        local edge=b-q
        if edge.magnitude>.05 then
            -- Use true 3-D angles: collinear climbs count in full, but
            -- a crest is a turn even if the yaw stays exactly the same.
            if V.Dot(base,edge.normalized)<.978 or V.Dot(base,(b-a).normalized)<.985 then break end
        end
        q=b
        if (pos-q).magnitude>65 then break end
    end
    return q
end
local function boost(D,w,ride,pos,p,i,t)
    local ok,ready,speed,duration=pcall(boostInfo,ride)
    if not ok then return false end
    if not ready then w.armed=true;D.boostCheck=nil;return false end
    if t-w.last<duration+.2 then return false end
    local q=straightEnd(pos,p,i)
    local room=(q-pos).magnitude
    local need=math.max(20,math.min(28,speed*duration*1.08+3))
    if room<need then return false end
    local delta=q-pos
    local travel=V(w.vx,w.vy,w.vz)
    if travel.magnitude<2.5 or V.Dot(delta.normalized,travel.normalized)<.86 then return false end
    local task=D.boostCheck
    if not task or t-task.at>.45 or (task.goal-q).magnitude>1 or (task.pos-pos).magnitude>4 then
        local b=pos+(q-pos)*(math.min(room,need+4)/room)
        task={pos=pos,goal=q,tip=b,at=t,run=query({pos,b},nil,ride)}
        D.boostCheck=task
    end
    stepJob(task)
    if not task.result or (pos-task.tip).magnitude<need-.1
        or (project(task.pos,task.tip,pos)-pos).magnitude>1.1 then return false end
    if not FlightLane.clear(U,pos,task.tip,D.guard,D.pickupEnd,D.radius) then return false end
    if task.result~='CLEAR 1' and (not task.result:match('^HIT') or not liveClear(ride,pos,task.tip)) then return false end
    w.armed,w.last,w.total=false,t,w.total+1
    D.boostCheck=nil
    return true
end
-- Work in metres along the current leg. Never make an intermediate
-- vertex a stopping target. Check a corner chord before flying through it.
local function motion(D,pos,t,hero,ride)
    local w=D.fly or {x={gain=.079},y={gain=.10},last=-100,total=0,armed=true,
        vx=0,vy=0,vz=0,speed=0}
    D.fly=w
    w.previous=w.prev
    local dt=t-(w.time or t)
    if dt>.025 and dt<=.28 then
        local d=(pos-w.prev)*(1/dt)
        if d.magnitude<38 then
            w.vx=.8*d.x+.2*w.vx
            w.vy=.8*d.y+.2*w.vy
            w.vz=.8*d.z+.2*w.vz
            w.speed=math.sqrt(w.vx^2+w.vz^2)
        end
    elseif dt>.28 then
        w.vx,w.vy,w.vz,w.speed=0,0,0,0
    end
    if dt>.28 then w.watch=nil end
    w.time,w.prev=t,pos
    return w
end
local function dot3(a,b) return a.x*b.x+a.y*b.y+a.z*b.z end
local function deadband(x,band)
    return x>band and x-band or x< -band and x+band or 0
end
local function flightClear(D,ride,a,b)
    return not (D.guard and D.guard(a,b)) and liveClear(ride,a,b)
end
local function tubeClear(D,ride,a,b)
    return FlightLane.clear(U,a,b,D.guard,D.pickupEnd,D.radius)
end
local function inspectLane(D,ride,pos,p,i,t)
    if D.scannedPath==p and D.scannedIndex==i and t<D.nextCheck then return true end
    D.scannedPath,D.scannedIndex,D.nextCheck=p,i,t+.2
    local origin=stationOnEdge(p[i-1],p[i],pos)
    local function clear(a,b) return tubeClear(D,ride,a,b) end
    local function exit(a,b) return flightClear(D,ride,a,b) end
    local ok,index=FlightLane.repair(U,p,i,origin,pos,clear,exit,inReach,48)
    if index then
        D.repaired=true
        D.best,D.boostCheck,D.scannedPath=nil,nil,nil
        D.progress=t
    end
    return ok,index
end
-- Circle colour uses the full tolerance. Steering aims at the centre
-- while there is still margin, but keeps a clear parallel pass over roofs.
local function lane(D,ride,pos,a,b,aim,joining,finish)
    local offset=pos-stationOnEdge(a,b,pos)
    local w=D.fly
    w.gap,w.offset=math.sqrt(offset.x^2+offset.z^2),nil
    w.heightFloor=nil
    if tubeClear(D,ride,pos,aim) then return aim,true end
    if not joining and flat(a,b)>.65 and finish>4 then
        local shift=V(0,math.min(laneHigh,math.max(0,offset.y)),0)
        if tubeClear(D,ride,pos,aim+shift) then
            w.offset,w.heightFloor=shift,shift.y
            return aim+shift,true
        end
        if inReach(offset) and tubeClear(D,ride,pos,aim+offset) then
            w.offset,w.heightFloor=offset,math.max(0,offset.y)
            return aim+offset,true
        end
    end
    return b,false
end
-- A crossing advances only adjacent gates. Horizontal progress and
-- signed height correction are independent.
local function advanceFlight(path,i,pos,w)
    local active=i
    while i<#path do
        local a,b,c=path[i-1],path[i],path[i+1]
        local d,r=b-a,pos-b
        local span=flat(a,b)
        local vertical=math.abs(d.y)>=math.max(.55,2.75*span)
        local passed=d.magnitude<.03
        if vertical then
            passed=flat(pos,b)<=3.6 and (r.y*d.y>=0 or math.abs(r.y)<=.7)
        elseif span>.01 then
            local along=(r.x*d.x+r.z*d.z)/span
            local cross=math.abs(r.x*d.z-r.z*d.x)/span
            local exit=stationOnEdge(b,c,pos)
            local advance=flat(b,exit)
            local gate=math.min(1.55,.8+.07*w.speed)
            -- Once past the active end plane, consume the vertex even
            -- outside the steering band. For additional edges require a
            -- crossing in this frame or a nearby projection, so the same
            -- update cannot skip an unrelated leg at a hairpin.
            if along>=0 then
                local prev=w.previous and w.previous-b
                local crossed=prev and prev.x*d.x+prev.z*d.z<0
                passed=i==active or crossed or (cross<=laneXZ and math.abs(r.y)<=laneHigh)
            end
            local outgoing=advance>.55 and nearGate(pos-exit)
                and flat(pos,exit)+.15<flat(pos,stationOnEdge(a,b,pos))
            passed=passed or outgoing or (cross<=laneXZ and math.abs(r.y)<=laneHigh+.5
                and along>=-gate and flat(b,c)>.65 and flat(pos,b)<=laneXZ)
        end
        if not passed then break end
        i=i+1
    end
    return i
end
local function course(path,i,pos,w)
    local a,b=path[i-1],path[i]
    local station=stationOnEdge(a,b,pos)
    local edge=b-a
    local sight=math.min(8,math.max(4,3+w.speed*.42))
    local left=(b-station).magnitude
    local aim=b
    if left>sight then
        aim=station+(b-station)*(sight/left)
    elseif i<#path and flat(a,b)>.65 then
        local budget=sight-left
        for j=i+1,math.min(i+8,#path) do
            local nextEdge=path[j]-path[j-1]
            local len=nextEdge.magnitude
            if len>.02 then
                if dot3(edge,nextEdge)<-.4*edge.magnitude*len or flat(path[j-1],path[j])<.65 then break end
                local q=path[j-1]+nextEdge*(math.min(budget,len)/len)
                -- A long sight line at a bend is useful only inside a
                -- narrow tube. Keep the corner close to the actual chord.
                local miss=(project(station,q,b)-b).magnitude
                if miss>1.55 and left>2.8 then
                    -- Enter a sharp corner progressively instead of
                    -- waiting for the last two metres to turn the view.
                    if j==i+1 then aim=b+nextEdge*(math.min(len,budget,1.55)/len) end
                    break
                end
                aim=q
                budget=budget-len
                if budget<=0 then break end
            end
        end
    end
    return aim
end
-- Reserve climb/dive keys for a true column on the source polyline.
-- A large Y residual at the end of an ordinary ramp never changes its type.
local function columnEdge(a,b)
    return math.abs(b.y-a.y)>=math.max(.55,2.75*flat(a,b))
end
-- Time the unresolved signed miss, independently of the key cooldown.
-- A pulse must not reset the clock. Unwind on convergence or reversal.
local function response(w,key,error,lead,t)
    local size=math.abs(error)
    local clock=w[key]
    if size<.55 or math.abs(lead)<.4 or error*lead<=0 then
        w[key]=nil
        return 0
    end
    if not clock or clock.sign*error<0 or t-clock.at>.35 then
        clock={sign=error,at=t,age=0,size=size}
        w[key]=clock
    end
    local dt=math.max(0,t-clock.at)
    local closing=math.abs(lead)<size-.24 or size<clock.size-dt*1.4
    clock.age=math.max(0,math.min(.72,clock.age+dt*(closing and -2.5 or 1)))
    clock.at,clock.size=t,size
    return closing and 0 or math.min(1,clock.age/.72)
end
local function altitude(w,pos,a,b,aim,pitch,run,final,lift)
    local delta=b-a
    local span=math.max(.05,flat(a,b))
    local rise=b.y-pos.y
    w.high,w.yForce=false,0
    if lift and columnEdge(a,b) then
        local coast=w.vy*(w.speed>3 and .4 or .34)
        local press=math.abs(rise)>.42 and rise*(rise-coast)>0 and math.abs(rise-coast)>.30
        w.trim,w.steep,w.shallow,w.recover=nil,nil,false,nil
        return 0,press and (rise>0 and 1 or -1) or 0,true
    end
    if w.offset then aim=aim-w.offset end
    local u=math.max(0,math.min(1,((pos.x-a.x)*delta.x+(pos.z-a.z)*delta.z)/(span*span)))
    local lineY=a.y+u*delta.y
    local raw=lineY-pos.y
    local slope=delta.y/span
    if dot3(aim-b,delta)>0 and run>1 then
        local blend=flat(a+delta*u,aim)
        if blend>.8 then slope=(aim.y-lineY)/blend end
    end
    local angle=math.deg(math.atan(slope))
    local coast=.26*w.vy
    local remaining=flat(pos,b)
    local closing=final and remaining<math.max(4,w.speed*.43)
    -- Only speed along the leg contributes to its required climb rate.
    -- Lateral motion, especially at a corner, must not pitch the view up.
    local along=math.max(0,(w.vx*delta.x+w.vz*delta.z)/span)
    local rate=math.max(-10,math.min(10,along*slope))
    local lead=closing and rise-coast or raw+.26*(rate-w.vy)
    local centre=w.heightFloor or 0
    -- A 0.38m inner band damps animation noise without using the full
    -- metre below the line as a dead zone.
    local band=.38
    raw,lead=raw+centre,lead+centre
    w.yLimit=band
    -- The shallow camera angle can yield almost level travel. Compare
    -- actual climb rate with the line before deciding to ease off.
    w.climbLag=rate-w.vy
    if closing or columnEdge(a,b) then w.yClock=nil
    else w.yForce=response(w,'yClock',raw,lead,w.time) end
    w.high=not closing and not columnEdge(a,b) and raw< -laneHigh and lead< -.75
        and (w.climbLag<1.4 or lead< -2.6)
    w.low=not closing and not columnEdge(a,b) and raw>1 and lead>.75
        and (w.climbLag> -1.4 or lead>2)
    local actual=math.deg(math.atan(w.vy,math.max(.1,along)))
    w.grade,w.actual,w.height,w.lead=angle,actual,raw,lead
    -- A mount may hold level on a gentle grade. Do not alternate between
    -- a level camera and a full climb/dive just to centre the feet.
    w.shallow=not columnEdge(a,b) and math.abs(angle)<=(w.shallow and 20 or 17)
    if w.shallow then
        w.steep,w.trim=false,nil
        -- Fly parallel to the grade. The centre is only a reference for
        -- the error calculation, never a mandatory altitude waypoint.
        if w.low or w.high then
            w.recover=w.lead>0 and 1 or -1
        elseif w.recover and w.lead*w.recover<w.yLimit+.36 then
            w.recover=nil
        end
        if w.recover==1 then
            local excess=math.max(0,lead-.65)
            local extra=math.min(34,6.5*excess+math.max(0,w.climbLag)*2+10*w.yForce)
            return math.min(52,math.max(angle,math.min(18,angle+15))+extra),0,false
        end
        if w.recover==-1 then
            -- Start a shallow leg with forward motion and Ctrl together.
            -- Do not wait for a steep camera angle to arm the first W.
            if not w.tracking and math.abs(pitch-angle)<=12 then return angle,0,false end
            local extra=math.min(34,6*math.max(0,-lead-.8)+math.max(0,-w.climbLag)*2+11*w.yForce)
            return math.max(-52,math.min(angle,math.max(-18,angle-15))-extra),0,false
        end
        return angle,0,false
    end
    w.recover=nil
    local ramp=math.abs(angle)>=(w.steep and 27 or 30)
    -- Coast through the transition out of a lift. If we're above a rising
    -- leg (or below a descent), let the slope catch up instead of reversing.
    if not closing and math.abs(angle)>4 and rise*angle>0 and lead*angle<0
            and math.abs(lead)>band and math.abs(raw)<4.2 then
        w.trim,w.steep=nil,false
        return math.max(-24,math.min(24,angle)),0,false
    end
    if ramp and math.abs(aim.y-pos.y)>.5 and (aim.y-pos.y)*angle>0 and not closing then
        local residual=deadband(lead,band*.65)
        local trim=math.deg(math.atan(residual,math.max(6,run)))
        if along>2 and math.abs(pitch-angle)<8 and pitch*actual>0 and math.abs(residual)>.1 then
            local feedback=math.max(-4,math.min(4,(angle-actual)*.24))
            if feedback*residual>0 then trim=trim+feedback end
        end
        trim=math.max(-12,math.min(12,trim))
        w.trim,w.steep=nil,true
        return (angle>0 and 1 or -1)*math.min(62,math.max(33,math.abs(angle+trim))),0,false
    end
    -- On medium grades the mount already follows the view. Drive the
    -- pitch from the measured height error continuously, without switching
    -- between level flight and a fixed 33 degree correction every frame.
    w.steep,w.trim=false,nil
    local residual=deadband(lead,band)
    local wanted=angle+math.deg(math.atan(residual,math.max(9,run)))
    if closing then
        wanted=math.deg(math.atan(rise-coast,math.max(2,remaining)))
    end
    wanted=math.max(-56,math.min(56,wanted))
    return wanted,0,false
end
-- Use a single short edge only when steering alone is not reducing
-- the predicted miss. Let the mount coast before issuing another one.
local function correction(w,ride,pos,a,b,t,forward,steer,final)
    local urgent=w.low or w.high or w.gap>laneXZ
    if not forward or steer>26 or t-w.last<(urgent and .12 or .32) then
        w.ySince,w.xSince=nil,nil
        return
    end
    local lead=w.lead or 0
    local dy=lead>0 and 1 or -1
    local height=w.height or 0
    local threshold=final and flat(pos,b)<5 and .85 or 1.35
    local force=w.yForce or 0
    local catchUp=(w.low and dy>0 and height>1 and lead>.8)
        or (w.high and dy<0 and height< -laneHigh and lead< -.8)
    local outside=height> -laneLow or height< -laneHigh
    if outside and not w.wasOutside then w.nextY=t end
    w.wasOutside=outside
    local gentle=w.shallow and not w.recover
    if w.yLimit then
        threshold=w.yLimit
    end
    local margin=gentle and 0 or .22
    if math.abs(lead)>threshold and math.abs(height)>threshold+margin and height*lead>0
            and (catchUp or math.abs(lead)>=math.abs(height)-.17) then
        if w.ySign~=dy then w.ySince=nil end
        w.ySign,w.ySince=dy,w.ySince or t
    else w.ySince=nil end
    local delay=(catchUp or outside) and 0 or gentle and (math.abs(lead)>.72 and 0 or .055) or .16
    if w.ySince and t-w.ySince>=delay and t>=(w.nextY or 0)
            and (dy>0 or not ride.characterMovement.isGrounded) then
        local up=V(0,dy*(catchUp and (1.25+.55*force) or .7),0)
        -- W remains held during the pulse. Sweep the forward motion too,
        -- so a clear vertical tap cannot put the mount into the next roof.
        local step=(b-a).normalized*math.min(flat(pos,b),math.max(1.5,w.speed*.32))
        if flightClear(drive,ride,pos,pos+up) and flightClear(drive,ride,pos,pos+up+step) then
            w.nextY,w.ySince=t+(catchUp and (.19-.045*force) or gentle and (math.abs(lead)>.72 and .21 or .31) or .38),nil
            w.nextX=math.max(w.nextX or 0,t+.08)
            local duration=math.min(.055,.035+.02*math.max(0,math.abs(lead)-.5))
            if catchUp then
                duration=math.min(.14,.075+.016*math.min(2.25,math.abs(lead)-.8)+.041*force)
            elseif gentle then
                duration=math.min(.075,duration+.018*force)
            end
            return dy>0 and 'Space' or 'LeftCtrl',duration
        end
    end
    local span=flat(a,b)
    if span<1.6 or flat(pos,b)<2.2 or steer>22 then w.xSince=nil;return end
    local rx,rz=(b.z-a.z)/span,(a.x-b.x)/span
    local side=(pos.x-a.x)*rx+(pos.z-a.z)*rz
    local lateral=w.vx*rx+w.vz*rz
    local predicted=side+.28*lateral
    w.sideError,w.sideSpeed=side,lateral
    local drift=math.abs(predicted)
    if w.sideEdge~=b then w.sideEdge,w.xClock,w.xOutside=b,nil,nil end
    local power=response(w,'xClock',side,predicted,t)
    local off=math.abs(side)>laneXZ
    if off and not w.xOutside then w.nextX=t end
    w.xOutside=off
    if math.abs(side)>.36 and drift>.64 and side*predicted>0 and drift>=math.abs(side)-.10 then
        if not w.xSign or side*w.xSign<0 then w.xSince=t end
        w.xSign,w.xSince=side,w.xSince or t
    else w.xSince=nil end
    if w.xSince and (drift>.88 or t-w.xSince>=.065) and t>=(w.nextX or 0) then
        local dx=side>0 and -1 or 1
        local shift=V(rx*dx,0,rz*dx)*(1+.45*power)
        local ahead=V(rz*(-1.3),0,rx*1.3)
        if flightClear(drive,ride,pos,pos+shift) and flightClear(drive,ride,pos,pos+shift+ahead) then
            w.nextX,w.xSince=t+math.max(.15,(off and .2 or .26)-.06*power),nil
            return side>0 and 'A' or 'D',math.min(.115,.035+.032*(drift-.6)+.04*power)
        end
    end
end
-- Only continue a turn if the live camera is following the command.
-- The next leg can change while the camera is still on the old heading.
local function cameraGuard(w,angle,turn,vertical,t)
    if vertical or math.abs(turn)<8 then
        w.turnStart,w.stale=nil,nil
        return false
    end
    if not w.turnStart or w.turnSign*turn<0 then
        w.turnStart,w.turnAngle,w.turnSign=t,angle,turn
    elseif t-w.turnStart>.20 then
        local changed=wrap(angle-w.turnAngle)*(turn>0 and 1 or -1)
        if changed<1 then w.stale=w.stale or w.turnStart
        elseif changed>2.5 then w.stale=nil end
        w.turnStart,w.turnAngle=t,angle
    end
    return w.stale~=nil
end
local function flyControl(D,ride,pos,path,i,aim,joining,t,lift)
    local w=D.fly
    local a,b=path[i-1],path[i]
    local f=U.Camera.main.transform.forward
    local angle=math.deg(math.atan(f.x,f.z))
    local pitch=math.deg(math.atan(f.y,math.sqrt(f.x^2+f.z^2)))
    local run=flat(pos,aim)
    local final=i==#path and not joining
    local wanted,cmd,vertical=altitude(w,pos,a,b,aim,pitch,run,final,lift)
    local remaining=flat(pos,b)
    local trimEnd=final and not vertical and remaining<2.5 and math.abs(b.y-pos.y)>.78
        and math.abs(b.y-pos.y-.27*w.vy)>.68
    local goal=D.airTarget or target
    local horizontal=flat(pos,goal)
    local terminal=final and not vertical and horizontal<20 and not D.airTarget
    if trimEnd then wanted=b.y>pos.y and 58 or -58 end
    if terminal then
        w.low,w.high,w.yClock,w.yForce=false,false,nil,0
        -- The hover point already includes ground clearance. Do not add
        -- another cruising offset or turn back to reach it from above.
        local drop=goal+V(0,math.min(1.8,(D.radius or 4)*.45),0)
        local rise=drop.y-pos.y
        local near=horizontal<=math.min(laneXZ,.55*math.abs(goal.y-pos.y))
        local probe=pos+V(0,math.max(-2,math.min(2,rise)),0)
        if near and math.abs(rise)>.5 and flightClear(D,ride,pos,probe) then
            vertical=true
            cmd=rise>0 and 1 or -1
            wanted=pitch
            w.shallow,w.recover=false,nil
        elseif flightClear(D,ride,pos,drop) then
            local lead=rise-.18*w.vy
            wanted=math.max(-57,math.min(57,math.deg(math.atan(lead,math.max(horizontal,2)))))
            w.height,w.lead=rise,lead
            w.shallow,w.yLimit,w.recover=true,1.2,nil
            if math.abs(rise)>1.7 and rise*lead>0 and math.abs(wanted)<19 then
                wanted=rise>0 and 19 or -19
            end
        end
    end
    local turn=run<.35 and 0 or wrap(yaw(pos,aim)-angle)
    if vertical and terminal then turn=0 end
    if vertical and i==2 and flat(a,b)<.01 and pos.y-a.y<1.6 and b.y>a.y then
        -- Clear the pad before turning the suspended rider toward the exit.
        turn,wanted=0,pitch
    elseif vertical and i<#path and flat(b,path[i+1])>1 then
        turn=wrap(yaw(b,path[i+1])-angle)
        local nextPitch=math.deg(math.atan(path[i+1].y-b.y,flat(b,path[i+1])))
        wanted=math.max(-61,math.min(61,nextPitch))
    end
    if w.wanted and not vertical and not trimEnd and not w.column and not w.shallow then
        wanted=math.max(w.wanted-10,math.min(w.wanted+10,wanted))
    end
    local tilt=wanted-pitch
    local frozen=cameraGuard(w,angle,turn,vertical,t)
    if frozen and t-w.stale>.38 and t>(w.retryCamera or 0) then
        D.release()
        w.x.delta,w.y.delta=nil,nil
        w.retryCamera=t+1.2
    end
    local dx=axis(w.x,angle,turn,385,t,.9)
    local dy=axis(w.y,pitch,tilt,225,t,w.shallow and not trimEnd and 3 or .75)
    if (dx~=0 or dy~=0) and not D.pan(dx,dy) then return end
    local steering=math.abs(turn)
    local tracing=w.tracking
    local steep=math.abs(wanted)>=32
    local aimed=not steep or (wanted*pitch>0 and math.abs(pitch)>=30.8 and math.abs(tilt)<10)
    -- Only the measured view can arm forward travel. A moving mount may
    -- still be coasting in the old direction when Tab is pressed.
    local align=steering>(tracing and 48 or 9) or (not tracing and (not aimed or math.abs(tilt)>12))
    if frozen then align=true end
    -- Once underway steer through each ordinary corner without releasing
    -- forward. A failed camera or actual loss of control is a safety stop.
    if tracing and not frozen then align=steering>68 end
    local side=w.gap
    local closing=run>.2 and ((aim.x-pos.x)*w.vx+(aim.z-pos.z)*w.vz)/run or w.speed
    -- Give normal turns time to settle, then brake on *measured* travel
    -- away from the path even if the camera alone looks aligned.
    local slipping=not vertical and w.speed>2 and (closing<0 or
        (side>1.5 and closing<w.speed*.55 and side>(w.side or 0)+.04))
    w.side=side
    if slipping then w.slip=w.slip or t else w.slip=nil end
    if w.slip and t-w.slip>.21 then w.brake=t+.22;w.slip=nil end
    if w.brake and t<w.brake then align=true end
    if steering>16 and not vertical then w.off=w.off or t else w.off=nil end
    if w.off and t-w.off>.28 and (closing<w.speed*.65 or steering>25 or side>2) then align=true end
    local forward=not vertical and not align
    if vertical and not w.column then D.brake() end
    w.column=vertical
    if not vertical and align and tracing then D.brake() end
    -- The initial grace period begins at the first forward command, not
    -- while loading the route, summoning the mount or turning the camera.
    if forward and not D.wGap and not D.cruiseTap then
        if not w.departed then
            -- A slow initial turn must not consume the no-progress timeout.
            w.departed,D.progress,D.improved=t,t,t
        end
    else
        w.watch=nil
    end
    w.tracking=forward
    w.yawError,w.pitch,w.wanted,w.closing=turn,pitch,wanted,closing
    if vertical then
        -- One continuous key-down on a column. The driver reuses the
        -- keyboard state until altitude() predicts it is time to coast.
        -- No pulse timeout and no automatic return to W on this leg.
        if cmd<0 and ride.characterMovement.isGrounded then cmd=0 end
        local key=cmd>0 and 'Space' or cmd<0 and 'LeftCtrl' or ''
        w.forward,w.xSince,w.ySince,w.adjust=nil,nil,nil,nil
        w.nextY=t+.34
        w.moving=key~='' and (w.moving or t) or nil
        D.boostCheck=nil
        local label=cmd>0 and '持续爬升' or cmd<0 and '持续下降' or '惯性滑行'
        D.state=string.format('%s %d/%d · 高差 %.1f m',label,i-1,#path-1,math.abs(b.y-pos.y))
        D.hold(key)
        return
    end
    local list=forward and 'W' or ''
    -- Keep W down through normal bends, dashes and short adjustments.
    if forward and not D.wGap and not D.cruiseTap then w.forward=w.forward or t
    else w.forward=nil end
    local adjust,seconds=correction(w,ride,pos,a,b,t,list=='W',steering,final)
    local after=list
    if adjust then
        list=list=='' and adjust or list..','..adjust
        w.adjust=adjust
        w.pulses=(w.pulses or 0)+1
    end
    local pushing=false
    if not joining and not w.tight and not w.slip and closing>0 and closing>=w.speed*.88
            and w.gap<=laneXZ and not w.recover and math.abs(w.height or 0)<.85 and list=='W' and w.forward and t-w.forward>.15
            and steering<10 and math.abs(tilt)<12 and aimed then
        pushing=boost(D,w,ride,pos,path,i,t)
        if pushing then list='W,LeftShift' end
    else D.boostCheck=nil end
    local label=frozen and '等镜头转向' or (align and not vertical) and '飞行对线' or joining and '飞行接回路线'
        or pushing and '飞行冲刺' or '飞行'
    D.state=string.format('%s %d/%d · %.1f m · 冲刺 %d',label,i-1,#path-1,(pos-(D.airTarget or target)).magnitude,w.total)
    w.moving=list~='' and (w.moving or t) or nil
    if adjust then D.hold(list,seconds,after)
    else D.hold(list) end
end
local function waitFor(reason,t)
    if drive.fly then drive.fly.forward=nil;drive.boostCheck=nil end
    if drive.walk then drive.walk.start,drive.walk.running,drive.walk.rearm=nil,false,nil end
    drive.hold('')
    drive.state=reason
    drive.waiting=drive.waiting or t
    if t-drive.waiting>(drive.search and 4.5 or 2.5) then drive.stop(reason..' · 已停止') end
end
-- A low hover after capturing can overlap the planning margin on every
-- candidate. Fly back to the current edge in short measured steps instead
-- of requiring a complete connector (or a new route to the destination).
local function approachLine(D,pos,p,i,ride,t)
    local r,w=D.pull,D.fly
    local q=stationOnEdge(p[i-1],p[i],pos)
    local gap=pos-q
    if nearGate(gap) then
        D.pull,D.scannedPath,D.best=nil,nil,nil
        D.progress,D.lastPos=t,pos
        w.watch,w.off,w.slip=nil,nil,nil
        return true
    end
    if (pos-r.last).magnitude>.35 then r.last,r.moved=pos,t end
    if t-r.start>8 or t-r.moved>3 then
        D.brake()
        D.hold('')
        D.stop(string.format('主动接线受阻 · 水平 %.1f 米 · 高差 %+.1f 米',flat(pos,q),gap.y))
        return
    end
    local function clear(b)
        if flightClear(D,ride,pos,b) then return true end
        -- Contact with the floor can invalidate the reverse cast. Only
        -- trim the contact skin for a vertical departure, never a wall.
        return b.y>pos.y+.1 and flat(b,pos)<.01 and not (D.guard and D.guard(pos,b))
            and flightClear(D,ride,pos+V(0,.08,0),b)
    end
    local function steer(b,lift)
        w.gap,w.heightFloor,w.offset,w.tight=0,nil,nil,true
        flyControl(D,ride,pos,{pos,b},2,b,true,t,lift)
    end
    local function climb(rise)
        local height=math.min(rise,math.max(2.5,w.vy*.35+1))
        local up=pos+V(0,height,0)
        if not clear(up) then return false end
        steer(up,true)
        return true
    end
    -- Gain the height lost during capture before accelerating horizontally.
    if gap.y < -laneHigh and climb(-gap.y) then return end
    if flat(pos,q)<=laneXZ and gap.y>laneHigh then
        local down=pos-V(0,math.min(gap.y,math.max(2.5,-w.vy*.35+1)),0)
        if clear(down) then steer(down,true);return end
    end
    local lead=p[i]-q
    local aim=q+lead.normalized*math.min(2.5,lead.magnitude)
    local delta=V(aim.x-pos.x,0,aim.z-pos.z)
    if delta.magnitude>.25 then
        local step=delta.normalized*math.min(delta.magnitude,math.max(2.5,w.speed*.35+1))
        if clear(pos+step) then steer(pos+step,false);return end
    end
    -- Rise past a low obstruction, but never climb indefinitely under a roof.
    if gap.y<6 and climb(2) then return end
    D.brake()
    D.hold('')
end
local function startApproach(D,pos,p,i,ride,t)
    D.search,D.join,D.link,D.initialJoin,D.waiting=nil,nil,nil,nil,nil
    D.best,D.boostCheck,D.fly.watch=nil,nil,nil
    D.pull={start=t,last=pos,moved=t}
    return approachLine(D,pos,p,i,ride,t)
end
local function rejoin(D,pos,p,i,ride,t)
    if D.pull then return approachLine(D,pos,p,i,ride,t) end
    if not D.search then
        if not D.repairs or t-D.repairs.since>10 or (pos-D.repairs.pos).magnitude>6 then
            D.repairs={since=t,n=0,pos=pos}
        end
        D.repairs.n=D.repairs.n+1
        if D.repairs.n>3 then D.stop('接入未完成 · 已停止');return end
        D.search=findLink(pos,p,i,ride,D)
        D.search.since=t
        D.link=nil
    end
    local job=D.search
    stepJob(job)
    if D.cachedFlight and not job.link and (job.result or t-job.since>=1) then
        return startApproach(D,pos,p,i,ride,t)
    end
    if not job.result then waitFor('正在查找飞行接入点',t);return end
    if not job.link then D.stop('附近无安全飞行接入点');return end
    D.link,D.search,D.join,D.best=job.link,nil,nil,nil
    D.initialJoin=nil
    D.progress,D.waiting=t,nil
    return true
end
local launchGrace,stallWindow=5,.85

-- Keep the original path and index. Recoveries are temporary, like a normal
-- forward rejoin. No movement command here can advance the station itself.
local function wallRecovery(D,ride,pos,p,i,t)
    local w=D.fly
    local r=w.wall
    local function clear(a,b)
        return flightClear(D,ride,a,b) and tubeClear(D,ride,a,b)
    end
    local function stage(name)
        r.phase,r.start,r.time=name,pos,t
        D.hold('')
    end
    if not r or r.phase=='check' then
        if r and dot3(pos-r.hit,r.axis)>3 then w.wall=nil;r=nil end
        if not w.departed or t-w.departed<launchGrace or not w.forward or w.column
                or D.search or D.join or D.cruiseTap or D.wGap then
            w.watch=nil
            return false
        end
        local path=D.link and D.link.path or p
        local k=D.link and D.link.index or i
        local delta=path[k]-pos
        local dir=V(delta.x,0,delta.z)
        if dir.magnitude<.65 then w.watch=nil;return false end
        if not w.watch or w.watch.path~=path or w.watch.k~=k then
            w.watch={path=path,k=k,start=pos,time=t,axis=dir.normalized}
            return false
        end
        local watch=w.watch
        if t-watch.time<stallWindow then return false end
        w.watch=nil
        if dot3(pos-watch.start,watch.axis)>.55 or flat(pos,watch.start)>1.3 then return false end
        if r and r.attempt==2 then
            D.hold('');D.stop('未能继续前进 · 两次脱困失败')
            return true
        end
        if not r then
            -- Use the next actual waypoint. On a flat edge look one bend
            -- ahead, defaulting to an upward exit when both are level.
            local dy=delta.y
            if math.abs(dy)<.25 and path[k+1] then dy=path[k+1].y-pos.y end
            r={hit=pos,axis=watch.axis,sign=dy<-.25 and -1 or 1,attempt=1}
            w.wall=r
        else
            r.attempt=2
        end
        D.brake()
        w.tracking,w.forward,w.moving=false,nil,nil
        D.boostCheck,D.link,D.best=nil,nil,nil
        stage(r.attempt==1 and 'lift' or 'back')
        return true
    end
    D.progress,D.lastPos=t,pos
    if D.cruiseTap or D.wGap then r.time=t;return true end
    local elapsed=t-r.time
    if r.phase=='back' then
        local f=U.Camera.main.transform.forward
        local back=V(-f.x,0,-f.z)
        local gap=-dot3(pos-r.start,r.axis)
        if gap>=1.6 or elapsed>=.75 or back.magnitude<.2
                or dot3(back.normalized,r.axis)>-.55 then
            if gap<.35 then
                D.hold('')
                D.stop('未能继续前进 · 后退空间不足')
                return true
            end
            stage('settle')
            return true
        end
        local dest=pos+back.normalized*math.max(.8,2.3-gap)
        -- A wall can already overlap the sole's margin. Permit an exit
        -- only through a previously travelled, physically clear direction.
        if not clear(pos,dest) then
            local exit=pos+back.normalized*.65
            if tubeClear(D,ride,pos,pos) or not flightClear(D,ride,pos,dest)
                    or not tubeClear(D,ride,exit,dest) then
                D.stop('未能继续前进 · 后退空间不足')
                return true
            end
        end
        D.hold('S')
        return true
    end
    if r.phase=='settle' then
        if elapsed>=.18 then stage('lift') else D.hold('') end
        return true
    end
    if r.phase=='lift' then
        local remaining=(r.attempt==1 and 1.9 or 3.2)-r.sign*(pos.y-r.start.y)
        local lead=math.max(0,r.sign*w.vy)*.22
        if elapsed<.85 and remaining>math.max(.22,lead)
                and clear(pos,pos+V(0,r.sign*math.max(.8,remaining+.45),0)) then
            D.hold(r.sign>0 and 'Space' or 'LeftCtrl')
        else
            r.liftY=r.start.y
            stage('coast')
        end
        return true
    end
    if elapsed<.22 then D.hold('');return true end
    -- Do not descend/climb back into the obstacle. Cross its front edge
    -- at the new altitude, then merge beyond the original impact point.
    local station=stationOnEdge(p[i-1],p[i],r.hit)
    local lead=p[i]-station
    if r.sign*(pos.y-r.liftY)>.35 and lead.magnitude>1 then
        local q=station+lead.normalized*math.min(9,lead.magnitude)
        local exit=station+lead.normalized*math.min(3,lead.magnitude*.55)
        exit=V(exit.x,pos.y,exit.z)
        if clear(pos,exit) and clear(exit,q) then
            D.link={path={pos,exit,q},index=2,resume=i}
            D.best,D.scannedPath=nil,nil
            r.phase='check'
            return false
        end
    end
    if r.attempt==1 then
        r.attempt=2
        stage('back')
    else
        w.wall=nil
        D.stop('未能继续前进 · 脱困后无法接入')
    end
    return true
end

local function guide(s,hero,ride,a,foot,air,walk,t)
    local D=drive
    if not D.active then return end
    local bm=CS.Lens.Gameplay.Modules.BigWorld.BattleManager
    local ctrl=hero.data.controlProperty
    if not D.sweep and (bm.IsInBattle(E.MainPlayer) or bm.IsInBattle(h)) then D.stop('进入战斗 · 已停止'); return end
    if D.ride~=ride then D.stop('骑乘状态改变');return end
    if not ctrl or not ctrl.logicActive or not ctrl.show or not ctrl.canMove then
        waitFor('等待角色可移动',t);return
    end
    if not ride and (not foot or not hero.characterMovement.isGrounded) then
        waitFor('等待地面支撑',t);return
    end
    local pos=ride and a or foot
    local dest=ride and arrival or target
    -- The requested radius is around the selected world point, not
    -- around the auxiliary hover waypoint above a ground destination.
    local endpoint=ride and D.airTarget or target
    if FlightLane.arrived(pos-endpoint,D.radius or 4,D.landingHeight) then
        D.stop('已到达终点')
        return
    end
    local n=ride and s.air or s.walk
    local p=air
    if not ride then p=walk end
    if not p or #p<2 or not n.path then waitFor('等待系统路线',t);return end
    if flat(p[#p],dest)>1.25 or math.abs(p[#p].y-dest.y)>1.25 then
        waitFor('系统路线未到终点',t);return
    end
    if not ride and flat(p[1],n.origin)>1.25 then waitFor('起点偏移',t);return end
    if D.path~=n.path then
        D.path=n.path
        D.index,D.join=acquire(n.path,pos,ride,D.pin~=nil)
        if D.initialJoin then
            local q=stationOnEdge(p[D.index-1],p[D.index],pos)
            if (pos-q).magnitude<.5 then D.initialJoin=nil end
        end
        D.search,D.link=nil,nil
        if D.pin then D.best=nil end
    end
    if D.join and flat(pos,D.join)<(ride and 1.45 or .85)
            and (not ride or math.abs(pos.y-D.join.y)<1.6) then
        D.join,D.best=nil,nil
    end
    local i=math.min(D.index,#p)
    local flightPath,flightIndex,lift
    if ride then
        local w=motion(D,pos,t,hero,ride)
        if not D.pull and wallRecovery(D,ride,pos,p,i,t) then return end
        if D.join and nearGate(pos-D.join) then D.join=nil end
        p=n.path
        if not D.initialJoin and not D.join and not D.link and not D.search and not D.pull then
            i=advanceFlight(p,i,pos,D.fly)
            if i~=D.index and D.pin then D.best=nil end
        end
    else
        local radius=D.walk and D.walk.running and 1.25 or .9
        while not D.join and i<#p and flat(pos,p[i])<radius do
            i=i+1
            if D.pin then D.best=nil end
        end
    end
    D.index=i
    local nextPoint=D.join or p[i]
    if not D.join and i==#p and not ride and flat(pos,nextPoint)<.9 then nextPoint=dest end
    local aim,runway
    if ride then
        local w=D.fly
        local guidePath=D.link and D.link.path or p
        local gate=D.link and D.link.index or i
        local deviation=pos-stationOnEdge(guidePath[gate-1],guidePath[gate],pos)
        local miss=math.max(math.sqrt(deviation.x^2+deviation.z^2),math.abs(deviation.y))
        -- Do not plan a return from a point we are already leaving. Wait
        -- for measured braking. A sustained high speed after W-up indicates
        -- the game's auto-cruise mode. A fresh W tap cancels that mode.
        local aboveEnd=i==#p and flat(pos,endpoint)<=laneXZ and not D.link
        if D.pin and miss>6 and w.speed>2 and not D.search and not D.pull and not aboveEnd then
            w.braking=w.braking or t
            if not w.cancelledCruise and D.wDown then D.brake();w.cancelledCruise=true end
            w.forward,w.tracking,w.moving=nil,false,nil
            D.state='偏离路线 · 正在减速'
            if t-w.braking>.65 and w.speed>5 and not w.cancelledCruise then
                w.cancelledCruise=true
                D.hold('W',.045,'')
            else D.hold('') end
            if t-w.braking>1.6 then D.stop('未能减速 · 请手动接管') end
            return
        end
        if w.braking then
            w.braking,w.cancelledCruise=nil,nil
            D.progress=t
        end
        if D.link and miss>6.5 then D.link=nil end
        if D.pin and not D.link and (D.pull or D.initialJoin or not aboveEnd and (D.join or D.search or miss>6.5)) then
            if not rejoin(D,pos,p,i,ride,t) then return end
            nextPoint=p[i]
        end
        local link=D.link
        if link then
            local index=advanceFlight(link.path,link.index,pos,D.fly)
            if index~=link.index then link.index=index;D.best=nil end
            local onLine=stationOnEdge(p[link.resume-1],p[link.resume],pos)
            local last=link.path[index]
            local incoming=last-link.path[index-1]
            local through=(pos.x-last.x)*incoming.x+(pos.z-last.z)*incoming.z>=0
                and flat(last,link.path[index-1])>.65
            if index==#link.path and (through or (pos-link.path[index]).magnitude<2.1 or
                    nearGate(pos-onLine) and (pos-last).magnitude<5) then
                i=math.max(i,link.resume)
                D.best,D.link=nil,nil
                i=advanceFlight(p,i,pos,D.fly)
                D.index=i
                nextPoint=p[i]
            else nextPoint=link.path[link.index] end
        end
        flightPath=D.link and D.link.path or p
        flightIndex=D.link and D.link.index or i
        local clear,updated=inspectLane(D,ride,pos,flightPath,flightIndex,t)
        if not clear then
            if D.cachedFlight and D.link then
                startApproach(D,pos,p,i,ride,t)
                return
            end
            D.brake()
            D.hold('')
            D.stop('collision')
            return
        end
        if updated then
            if D.link then D.link.index=updated
            else
                D.index,i=updated,updated
                n.path=flightPath
                D.path=flightPath
            end
            flightIndex=updated
            nextPoint=flightPath[updated]
        end
        aim=course(flightPath,flightIndex,pos,D.fly)
        local start=flightPath[flightIndex-1]
        local column=columnEdge(start,nextPoint)
        local dy=nextPoint.y-pos.y
        local wide=flat(pos,nextPoint)
        -- On a near-vertical edge, horizontal overshoot must not turn a
        -- climb into a U-turn. Sweep the lift itself, then face the exit.
        lift=column and math.abs(dy)>.75 and wide<=math.min(3.6,1.3+math.abs(dy)*.48)
        if lift then aim=pos+V(0,math.max(-6,math.min(6,dy)),0) end
        local direct
        if lift then
            w.offset,w.gap=nil,wide
            direct=flightClear(D,ride,pos,aim)
            if not direct then aim,lift=nextPoint,false end
        else
            aim,direct=lane(D,ride,pos,start,nextPoint,aim,D.link~=nil,(pos-dest).magnitude)
        end
        w.tight=not direct
        if w.tight then D.boostCheck=nil end
        if (pos-D.lastPos).magnitude>.42 then D.lastPos,D.progress=pos,t end
    else
        aim,runway=aimPoint(pos,p,i,nextPoint,D.join~=nil)
        -- The fixed-route worker observes actual walking displacement and
        -- performs the same double jump as a pickup approach. Don't suppress W.
        if not D.sweep and walkProbe(pos,aim) then
            waitFor('正在确认步行方向',t)
            return
        end
    end
    D.waiting=nil
    if (pos-D.lastPos).magnitude>.42 then D.lastPos=pos;D.progress=t end
    local timeout=(D.fly and not D.fly.forward or D.walk and not D.walk.start) and 3.5 or 2.2
    -- Keep a separate deadline for stalled turns and vertical segments.
    if ride then timeout=10 end
    if t-D.progress>timeout or t-D.since>600 then D.stop('未能继续前进 · 已停止');return end
    local remaining=(pos-(D.pin and nextPoint or dest)).magnitude
    if not D.best or remaining<D.best-.45 then D.best=remaining;D.improved=t end
    if t-D.improved>12 then D.stop('长时间未接近终点');return end
    if ride then
        flyControl(D,ride,pos,flightPath,flightIndex,aim,D.link~=nil,t,lift)
    else
        walkControl(hero,pos,aim,runway,D.join~=nil,t)
    end
end
