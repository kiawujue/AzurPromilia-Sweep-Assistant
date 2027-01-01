-- Run from Navigator with Lua 5.3. No player input or game connection.
local function source(file)
    local f=assert(io.open(file..'.lua','rb'))
    local body=f:read('*a')
    f:close()
    return body
end
-- Reuse the existing vector and solid-box fixtures.
local setup=assert(source('validation/test_terrain'):match('^(.-)local scenario,planner'))
local V,U,E,geometry=assert(load(setup..'return V,U,modules.BigWorld.EntityManager,geometry'))()
local hero=E.ControllingHeroEntity.entity
local ride={data={mountStatus=6}}
hero.data.controlProperty={show=true,logicActive=true,canMove=true}
hero.data.OnMount=true
hero.data.mountPetEntity={entity=ride,IsValid=function()return true end}
local camera={forward=V(1,0,0)}
U.Camera={main={transform=camera}}
local function body(foot,r,height)
    local centre=foot+V(0,height/2,0)
    return {collider={enabled=true,center=centre,height=height,radius=r,direction=1,
        bounds={center=centre,min=foot,size=V(2*r,height,2*r)},
        transform={up=V(0,1,0),lossyScale=V(1,1,1),TransformPoint=function(_,p)return p end}}}
end
local casts=0
U.Physics.CapsuleCast=function(a,b,r,d,n)
    casts=casts+1
    return U.Physics.CheckCapsule(a,a+d*n,r) or U.Physics.CheckCapsule(b,b+d*n,r)
end
local S={Convert={ToInt32=function(x)return x end}}
local code=source('flight_lane')..'\n'..source('fixed_sweep'):gsub('%-%- FOLLOW_MODULE',function()return source('route_follow')end)
local poll=assert(load('local U,E,h,S=...\n'..code..'\nreturn fixedPoll'))(U,E,{entity=hero},S)
local function route(a,b,c)
    local goal=c or b
    local path=c and {a,b,c} or {a,b}
    camera.forward=V(b.x-a.x,0,b.z-a.z).normalized
    return {fixed={path=path,hero=hero,ride=ride,origin=a,target=goal-V(0,3.2,0),radius=4}}
end
local function tick(s,p,mode)
    hero.characterMovement=body(p,.35,1.8)
    ride.characterMovement=body(p+V(0,1.6,0),.7,2)
    U.Time.realtimeSinceStartup=U.Time.realtimeSinceStartup+.05
    return poll(s,mode or 'FIXEDA','')
end
local function steady(result)
    local x,y=result:match('^MOVE (%S+) (%S+) W 0 %- 0$')
    assert(tonumber(x)==0 and tonumber(y)==0,result)
end
local a,b=V(574,238,66),V(570,234,-54)
for _,pos in ipairs({V(570.66785,238.26987,-25.70186),V(571.03870,236.19943,-21.70646)}) do
    local s=route(a,b,V(558.09,229.17,-64.56))
    s.fixed.edited=true
    -- A roof intersects the nominal line. Both capsules fit above it.
    geometry[1]={565,226,-28,576,235.35,-18}
    for i=1,8 do
        local command=tick(s,pos)
        if pos.y-1 < geometry[1][5] then
            assert(command:find(' Space ',1,true),command)
        else
            assert(command:find(' W',1,true) and not command:find('225.00'),command)
        end
    end
    assert(not s.fixed.retry and not s.fixed.drive.link)
    assert(s.fixed.drive.fly.gap<.35)
end
geometry[1]=nil
local A,B=V(0,10,0),V(90,10,0)
do
    local s={}
    hero.characterMovement=body(V(6,20,0),.35,1.8)
    assert(poll(s,'FIXEDA','0 10 0 6 0 55 50 18 4 10')=='DONE')
    assert(s.fixed.height==10 and #s.fixed.zones==1)
    assert(not s.fixed.drive)
end
do
    local s=route(A,B)
    for j=1,116 do
        local cmd=tick(s,A+V(math.floor(j/12)*.08,0,0))
        assert(cmd:find(' W ',1,true) and not cmd:find('Space'),cmd)
        assert(not s.fixed.drive.fly.wall and not s.fixed.drive.search)
    end
    for j=1,32 do
        tick(s,A+V(.72+j*.4,0,0))
        assert(not s.fixed.drive.fly.wall,'forward motion mistaken for a wall')
    end
end
-- Initial camera alignment must not consume the W grace or trip the
-- separate no-progress deadline before the first observation completes.
do
    local s=route(A,B)
    camera.forward=V(0,0,1)
    for j=1,110 do
        local cmd=tick(s,A)
        assert(not s.fixed.drive.fly.departed and not cmd:find('ERR'),cmd)
    end
    camera.forward=V(1,0,0)
    for j=1,116 do
        local cmd=tick(s,A)
        assert(cmd:find(' W ',1,true) and not s.fixed.drive.fly.wall,cmd)
    end
    for j=1,9 do tick(s,A) end
    assert(s.fixed.drive.fly.wall)
end
-- No second startup grace for a mid-flight obstruction.
do
    local s=route(A,B)
    for j=1,125 do tick(s,A+V(.25*j,0,0)) end
    local hit=A+V(31.25,0,0)
    for j=1,40 do
        tick(s,hit)
        if s.fixed.drive.fly.wall then break end
    end
    assert(s.fixed.drive.fly.wall,'wall detection did not arm in flight')
    assert(tick(s,hit):find(' Space ',1,true))
end
-- Never gaining cruising speed must still trigger the two-stage response.
for _,sign in ipairs({1,-1}) do
    local function approach()
        local s=route(A,B+V(0,sign*4,0))
        for j=1,116 do
            local cmd=tick(s,A)
            assert(not s.fixed.drive.fly.wall and cmd:find(' W',1,true),cmd)
        end
        local cmd
        for j=1,9 do
            cmd=tick(s,A)
            assert(not cmd:find(' S ',1,true))
            if s.fixed.drive.fly.wall then break end
        end
        assert(s.fixed.drive.fly.wall and cmd:find(' - 0 - 1',1,true),cmd)
        local key=sign>0 and ' Space ' or ' LeftCtrl '
        assert(tick(s,A):find(key,1,true),key)
        return s,key
    end
    local s,key=approach()
    local high=A+V(0,2*sign,0)
    for j=1,9 do
        local cmd=tick(s,high)
        assert(not cmd:find(' S ',1,true),cmd)
    end
    local D=s.fixed.drive
    assert(D.link and D.link.path[2].x>A.x and D.link.resume==2)
    for j=1,15 do tick(s,high+V(j*.3,0,0)) end
    assert(not D.fly.wall and D.index==2)
    local stuck=approach()
    local cmd
    for j=1,30 do
        cmd=tick(stuck,A)
        if cmd:find(' S ',1,true) then break end
    end
    assert(cmd:find(' S ',1,true),'second attempt must back away first: '..cmd)
    local back=A-V(1.8,0,0)
    for j=1,9 do
        cmd=tick(stuck,back)
        if cmd:find(key,1,true) then break end
    end
    assert(cmd:find(key,1,true),cmd)
    for j=1,9 do tick(stuck,back+V(0,sign*3.3,0)) end
    local link=stuck.fixed.drive.link
    assert(link and link.path[2].x>A.x and link.resume==2,'rejoin beyond the impact')
end
for _,dy in ipairs({-1,-.4,0,.65,.9,1}) do
    for _,z in ipairs({-1,0,1}) do
        local s=route(A,B)
        camera.forward=V(1,math.tan(math.rad(2.8)),0).normalized
        local cmd=tick(s,V(8,10+dy,z))
        local fly=s.fixed.drive.fly
        assert(fly.gap<=1 and fly.height>=-1.00001 and fly.height<=1.00001,cmd)
        if z==0 and dy==0 then steady(cmd) end
        if z~=0 then assert(fly.yawError*z>0 and math.abs(fly.yawError)<20,cmd) end
    end
end
for _,dy in ipairs({1,1.01,1.5,2.31,3.50}) do
    local s=route(A,B)
    local cmd=tick(s,V(8,10+dy,0))
    assert(s.fixed.drive.fly.wasOutside==(dy>1),cmd)
    if dy>1 then assert(cmd:find('LeftCtrl',1,true),cmd) end
end
for _,test in ipairs({{-.65,'Space'},{.65,'LeftCtrl'}}) do
    local s=route(A,B)
    local hits=0
    for i=0,10 do
        local cmd=tick(s,V(10+i*.4,10+test[1],0))
        if cmd:find(test[2],1,true) then
            assert(cmd:match('^MOVE %S+ 0%.00 W,'..test[2]..' %d+ W 0$'),cmd)
            hits=hits+1
        else steady(cmd) end
    end
    assert(hits==2,'bad pulse count '..hits)
end
-- Firis City: the rider fell farther behind at a 23.5 degree pitch.
local climb=route(V(242,266,774),V(254,286,678),V(258,290,670))
camera.forward=V(.125,math.tan(math.rad(23.5)),-1).normalized
tick(climb,V(248.03,271.82,726.9))
climb.fixed.drive.fly.tracking=true -- already holding W before this section
local lifts=0
for j=0,10 do
    local cmd=tick(climb,V(248.1+.073*j,271.9+.073*j,726.4-.5*j))
    local ms=tonumber(cmd:match("W,Space (%d+)"))
    if ms then
        assert(ms>=90 and ms<=140,cmd)
        lifts=lifts+1
    end
end
assert(lifts>=3 and climb.fixed.drive.fly.wanted>35,lifts)
local glide=tick(climb,V(248.91,276.94,720.91))
assert(not glide:find('Space'),glide)
-- Persistent errors must gain authority without waiting for the next
-- waypoint. The first red sample must override an existing cooldown.
for _,case in ipairs({{3.8,0,'LeftCtrl'},{-1.2,0,'Space'},{0,1.15,'D'}}) do
    local s=route(A,B)
    tick(s,V(2,10,0))
    local pulses={}
    for j=0,18 do
        if j>0 and case[2]>0 then camera.forward=V(6,0,-case[2]).normalized end
        local cmd=tick(s,V(2.4+j*.4,10+case[1],case[2]))
        local ms=tonumber(cmd:match('W,'..case[3]..' (%d+)'))
        if ms then pulses[#pulses+1]=ms end
        if j==0 then assert(ms,'late '..cmd) end
    end
    assert(#pulses>=4 and pulses[#pulses]>pulses[2],case[3]..table.concat(pulses,','))
    local centred=tick(s,V(10,10,0))
    assert(not centred:find('W,'),centred)
end
local outside=route(A,B)
local side=tick(outside,V(5,10,1.02))
assert(outside.fixed.drive.fly.gap>1 and not outside.fixed.drive.link,side)
assert(not side:find('LeftCtrl') and not side:find('Space'),side)
-- A real overhead obstruction on the mounted body still rejects the pass.
local blocked=route(A,B)
blocked.fixed.edited=true
geometry[1]={8,5,-2,18,10.4,2}
geometry[2]={8,15.4,-2,18,19,2}
local detour=tick(blocked,V(5,12.3,0))
assert(not blocked.fixed.retry and #blocked.fixed.path>2,detour)
assert(math.abs(blocked.fixed.path[3].z)>3,detour)
assert(blocked.fixed.rows:find('P 5.000 10.000 -4.000',1,true))
for j=3,#blocked.fixed.path do
    assert(not U.Physics.CheckCapsule(blocked.fixed.path[j-1],blocked.fixed.path[j],1))
end
geometry[2]=nil
local guarded=route(A,B)
guarded.fixed.edited=true
guarded.fixed.guard=function(x,y)return y.y>11 end
assert(tick(guarded,V(5,12.3,0))=='MOVE 0 0 - 0 - 1')
geometry[1]=nil
for _,sign in ipairs({1,-1}) do
    local s=route(V(0,35,0),V(0,35+sign*20,0))
    camera.forward=V(1,0,0)
    for i=0,4 do
        local cmd=tick(s,V(0,35+i*sign,0))
        assert(cmd:find(sign>0 and ' Space 0 - 0' or ' LeftCtrl 0 - 0',1,true),cmd)
    end
end
-- A dash straddles the turn while the hero is above the line.
local turn=route(A,V(10,10,0),V(10,10,35))
tick(turn,V(5,13.45,0))
local cmd=tick(turn,V(14,13.45,0))
assert(turn.fixed.drive.index==3,cmd)
assert(math.abs(turn.fixed.drive.fly.yawError)<145,cmd)
assert(not cmd:find(' W '),cmd)
-- A descent must not reverse when the feet remain above the exit.
local down=route(V(0,17,0),V(12,10,0),V(60,10,0))
tick(down,V(7,15.9,0))
assert(tick(down,V(15,13.4,0)):find(' W'))
assert(down.fixed.drive.index==3)
-- A neighbouring return edge alone is not evidence that we flew a U-turn.
local hairpin=route(A,V(30,10,0),V(0,10,1))
tick(hairpin,V(5,12.3,0))
tick(hairpin,V(7,12.3,.35))
assert(hairpin.fixed.drive.index==2)
-- Stay on a column until the height gate, then exit forwards.
local column=route(A,V(0,35,0),V(50,35,0))
camera.forward=V(1,0,0)
tick(column,V(0,25,0))
assert(column.fixed.drive.index==2)
tick(column,V(0,35.8,0))
assert(column.fixed.drive.index==3)
-- Reproduce a pass 4.7m above the world point and 0.55m beyond it.
local finish=route(V(0,13.2,0),V(30,13.2,0))
tick(finish,V(24,14.7,0))
local settle=tick(finish,V(30.55,14.7,0))
assert(settle:find('MOVE 0.00 0.00 LeftCtrl 0',1,true),settle)
assert(tick(finish,V(30.7,13.8,0))=='DONE')
-- Actual incoming segment and measured feet at the turn near Z=1282.
-- The lateral miss and the height are both outside the steering band.
local pass=route(V(642,282,1274),V(642,282,1282),V(638,282,1294))
pass.fixed.path[4]=V(575.48,244.59,1336.12)
pass.fixed.target=pass.fixed.path[4]-V(0,3.2,0)
for _,q in ipairs({{640.8,286.2,1279.5},{640.7,286.1,1280.5},{640.55878,286.05832,1281.62622},
                   {640.35468,285.99997,1282.75269},{640.1,286,1285},{640,285.8,1288.4},{639.9,285.6,1292.7}}) do
    local result=tick(pass,V(table.unpack(q)))
    if q[3]>1282 then
        assert(pass.fixed.drive.index>=3,'returned to Z=1282 at '..q[3]..' '..result)
        assert(not pass.fixed.drive.link and not pass.fixed.drive.search,result)
        assert(math.abs(pass.fixed.drive.fly.yawError)<90,result)
    end
end
-- An unedited long edge becomes obstructed after its first scan. The
-- thin wall is outside both physical bodies, but within the foot radius.
local native=route(A,B)
tick(native,V(1,10,0))
geometry[1]={34,9.8,.85,34.01,10.6,12}
for j=2,8 do tick(native,V(j,10,0)) end
assert(#native.fixed.path>2 and not native.fixed.retry)
for j=2,#native.fixed.path do
    assert(not U.Physics.CheckCapsule(native.fixed.path[j-1],native.fixed.path[j],1))
end
-- An actual low wall across both sides requires a climb.
geometry[1]={27,0,-30,32,15,30}
local wall=route(A,B)
tick(wall,V(4,10,0))
assert(wall.fixed.path[3].y>16)
for j=2,#wall.fixed.path do
    assert(not U.Physics.CheckCapsule(wall.fixed.path[j-1],wall.fixed.path[j],1))
end
-- A fully closed wall must request a fresh graph instead of holding W.
geometry[1]={27,0,-35,32,55,35}
local closed=route(A,B)
assert(tick(closed,V(4,10,0))=='MOVE 0 0 - 0 - 1')
assert(closed.fixed.retry and not closed.fixed.path)
geometry[1]=nil
-- Only the final pickup portion is exempt. A wall on the same chord
-- must still force a change well before the chest.
local endpoint=route(A,V(40,10,0))
geometry[1]={38,0,-2,42,15,2}
tick(endpoint,V(4,10,0),'FIXEDC')
assert(#endpoint.fixed.path==2 and not endpoint.fixed.retry)
geometry[1]={19,0,-18,22,13,18}
local earlier=route(A,V(40,10,0))
tick(earlier,V(4,10,0),'FIXEDC')
assert(#earlier.fixed.path>2)
geometry[1]=nil
-- A suspended ceiling intersects only the upper half of the foot capsule.
-- A short dip is better than going around either side or over its top.
geometry[1]={26,12.7,-30,31,28,30}
local ceiling=route(A,B)
tick(ceiling,V(4,10,0))
assert(not ceiling.fixed.retry and #ceiling.fixed.path>2)
assert(ceiling.fixed.path[3].y<10,'expected downward bypass')
local lane=assert(load(source('flight_lane')..'\nreturn FlightLane'))()
do
    local boss,box=V(260.25,272.83,558.72),V(313.01,273.56,662.15)
    local back,detour=lane.cost({boss,V(282,273,527),box},boss,box)
    local up=V(0,7,0)
    local high=lane.cost({boss,boss+up,box+up,box},boss,box)
    local direct,turn=lane.cost({boss,box},boss,box)
    assert(detour and not turn and direct<high and high<back)
    -- The first Air result doubles back. An unconfirmed upper route
    -- must leave it intact, a checked shorter alternative may replace it.
    local function run(allow)
        local function begin(_,_,_,_,_,_,options)
            local function edit(a,b)
                if a.y<274 then return {a,V(282,273,527),b} end
                if allow then return {a,b} end
            end
            return options.preview(nil,nil,nil,nil,nil,function()return false end,edit)
        end
        local network=assert(load('local U,FlightLane,begin=...\n'..source('sweep_network')..'\nreturn nativeNetwork'))(U,lane,begin)
        return network(101,'35 260.25 269.63 558.72 313.01 270.36 662.15',false)
    end
    assert(run(false):find('527.000',1,true))
    assert(not run(true):find('527.000',1,true))
end
assert(not lane.clear(U,A,B))
assert(lane.clear(U,A-V(0,1,0),B-V(0,1,0)))
local function plan(path)
    return lane.plan(U,path,nil,path[#path],4,function()return false end,function()end)
end
local above=assert(plan({A,B}))
assert(above[3].y<10)
for j=2,#above do assert(lane.clear(U,above[j-1],above[j])) end
geometry[1]={26,13.51,-30,31,28,30}
assert(lane.clear(U,A,B))
geometry[1]={26,2,-30,31,8.99,30}
assert(lane.clear(U,A,B))
geometry[1][5]=9.1
assert(not lane.clear(U,A,B))
geometry[1]=nil
-- Rechecking a vertical takeoff while the foot volume touches the pad
-- must not invent a second lift-off or lose the check of the following leg.
local pad=V(0,0,0)
local launch={pad,V(0,5,0),V(30,5,0)}
geometry[1]={-3,-1,-3,3,0,3}
local function cast(a,b) return lane.clear(U,a,b) end
local function rising() return true end
local ok,changed=lane.repair(U,launch,2,pad,pad,cast,rising,nil,48)
assert(ok and not changed and #launch==3)
geometry[2]={12,-4,-30,14,40,30}
assert(not lane.plan(U,launch,nil,launch[3],4,rising,function()end))
geometry[1],geometry[2]=nil,nil
assert(casts>0)
-- Execute the live overlay's mesh builder and renderer against lightweight
-- Unity stand-ins. A landing zone must work even after the air line closes.
do
    local src=source('route_preview')
    local function section(first,last)
        local i=assert(src:find(first,1,true))
        return src:sub(i,assert(src:find(last,i,true))-1)
    end
    local draw=section("local function intersects(","local function layout(")
        ..section("local function line(","local function marker(")
        ..section("local function buildLeg(","-- An edit normally")
    local noop=function() end
    local stub={Vector3=V,Time=U.Time,Matrix4x4={Translate=function(p)return p end},Color=function(...)return {...}end,
        Mesh=function()return {RecalculateBounds=noop}end,
        Graphics={ExecuteCommandBuffer=noop},GL={GetGPUProjectionMatrix=noop}}
    local engine={Array={CreateInstance=function()return {}end}}
    local compile=assert(load('local U,S,E,typeof,scene,FlightLane=...\n'..draw..'\nreturn buildLeg,renderWorld'))
    -- Check the actual meshes submitted by the HUD. FlightLane.high is
    -- the maximum foot height above the line, so the lower ring is at -1.
    local function corridor(rows,other)
        local leg={meshes={}}
        local drawn,centre
        local commands=setmetatable({DrawMesh=function(_,m,at) drawn,centre=m,at end},
            {__index=function()return noop end})
        local s={leg=leg,legs={fixed=leg},surface={width=1,height=1},commands=commands,colors={B={}}}
        local build,render=compile(stub,engine,E,noop,s,lane)
        build('L 5\n'..rows)
        leg.complete=true
        for _,mesh in ipairs(s.indicators) do
            local points=mesh.vertices
            assert(points[8*(48*3+4)-1] and not points[8*(48*3+4)])
            for j,h in ipairs({-1,1,0}) do
                for i=0,47 do
                    local n=((j-1)*48+i)*8
                    local point=(points[n]+points[n+1])*.5
                    assert(math.abs(point.y-h)<.0001 and math.abs(point.x^2+point.z^2-1)<.0001)
                end
            end
        end
        if other then
            s.leg={meshes={},complete=true}
            s.legs.compare=s.leg
            build('L 5\n'..other)
        end
        return function(foot,inside)
            hero.characterMovement=body(foot,.35,1.8)
            render(s,{},1,1)
            assert(drawn==s.indicators[inside and 1 or 2],
                ('incorrect foot cylinder colour at %.2f %.2f %.2f'):format(foot.x,foot.y,foot.z))
            assert((centre-foot).magnitude<.001)
        end
    end
    local horizontal=corridor('P 0 10 0\nP 10 10 0')
    horizontal(V(5,12,0),false)
    horizontal(V(5,11.0,1),true)
    horizontal(V(5,11.01,0),false)
    horizontal(V(5,9,-1),true)
    horizontal(V(5,8.99,0),false)
    horizontal(V(5,10,1.01),false)
    horizontal(V(11,10,0),true)
    horizontal(V(11.01,10,0),false)
    for _,rows in ipairs({'P 0 10 0\nP 10 20 0','P 10 20 0\nP 0 10 0'}) do
        local slope=corridor(rows)
        slope(V(4,16.0,0),true)
        slope(V(4,16.01,0),false)
        slope(V(4,12,0),true)
        slope(V(4,11.99,0),false)
        slope(V(4,15.9,.8),false)
    end
    local vertical=corridor('P 0 10 0\nP 0 20 0')
    vertical(V(.6,15,.8),true)
    vertical(V(.7,15,.8),false)
    vertical(V(0,21.0,0),true)
    vertical(V(0,21.01,0),false)
    local overlap=corridor('P 0 10 0\nP 10 10 0','P 0 16 0\nP 10 16 0')
    overlap(V(5,16,0),false)
    local function check(row,n,core)
        local leg={meshes={}}
        local drawn={}
        local commands=setmetatable({DrawMesh=function(_,m) drawn[#drawn+1]=m end},{__index=function()return noop end})
        local s={leg=leg,legs={fixed=leg},surface={width=1,height=1},commands=commands,colors={B={}}}
        local build,render=compile(stub,engine,E,noop,s,lane)
        build(row)
        assert(#leg.meshes==(core and 3 or 2))
        assert(leg.zone.outside.vertices[8*n-1] and not leg.zone.outside.vertices[8*n])
        return function(offset,expected)
            drawn={}
            hero.characterMovement=body(leg.zone.pos+offset,.35,1.8)
            render(s,{},1,1)
            if not expected then assert(#drawn==0)
            elseif core then
                assert(#drawn==2 and drawn[1]==leg.zone.core and drawn[2]==leg.zone[expected])
            else assert(#drawn==1 and drawn[1]==leg.zone[expected]) end
        end
    end
    -- Mixed flight retains its air corridor even though both travel modes
    -- use the same purple dashes. A 10m line has three dash meshes in one batch.
    for _,style in ipairs({'L 2','L 3','Q mixed\nL 5','Q mixed\nL 8','L 5','L 8'}) do
        local leg={meshes={}}
        local purple={}
        local s={leg=leg,legs={},colors={B={},P=purple},green={}}
        local build=compile(stub,engine,E,noop,s,lane)
        build(style..'\nP 0 0 0\nP 10 0 0')
        local m=leg.meshes[1]
        local expected=style=='L 5' and s.colors.B or style=='L 8' and s.green or purple
        assert(m.colors[0]==expected and m.vertices[23] and not m.vertices[24])
        assert((leg.edges~=nil)==(style:sub(-3)=='L 5'))
    end
    -- Idle preview uses foot distance on either side of the mount toggle,
    -- sharing meshes between identical shapes while keeping separate centres.
    do
        local leg={meshes={},complete=true}
        local drawn
        local commands=setmetatable({DrawMesh=function(_,m,at) drawn[#drawn+1]={m,at} end},
            {__index=function()return noop end})
        local s={leg=leg,legs={nearby=leg},surface={width=1,height=1},commands=commands,colors={B={}}}
        local build,render=compile(stub,engine,E,noop,s,lane)
        build('Z C 0 10 0 1.8 5\nZ C 50 10 0 6 10\nZ C 100 10 0 6 10')
        assert(#leg.meshes==4 and #leg.nearby==3)
        local function probe(p,index,side)
            drawn={}
            hero.characterMovement=body(p,.35,1.8)
            render(s,{},1,1)
            if not index then assert(#drawn==0);return end
            local z=leg.nearby[index]
            assert(#drawn==1 and drawn[1][1]==z[side] and (drawn[1][2]-z.pos).magnitude==0)
        end
        for _,mounted in ipairs({false,true}) do
            hero.data.OnMount=mounted
            probe(V(15,10,0),1,'outside')
            probe(V(15.01,10,0))
            probe(V(12,19.01,0))
            probe(V(1.8,15,0),1,'inside')
            probe(V(1.81,15,0),1,'outside')
            probe(V(56,20,0),2,'inside')
            probe(V(56.01,20,0),2,'outside')
            probe(V(50,9.99,0),2,'outside')
            probe(V(100,20.01,0),3,'outside')
        end
        s.legs.fixed={meshes={}}
        probe(V(0,11,0))
    end
    local annulus=check('Z C 405 225 -127 2 5 0.8',48*2+4,true)
    annulus(V(0,2,0),'outside')
    annulus(V(.8,2,0),'outside')
    annulus(V(.81,2,0),'inside')
    annulus(V(2,5,0),'inside')
    annulus(V(2.01,2,0),'outside')
    annulus(V(1.4,5.01,0),'outside')
    local cylinder=check('Z C 405 225 -127 2 5',48*2+4)
    cylinder(V(1.59,2.33,0),'inside')
    cylinder(V(2,5,0),'inside')
    cylinder(V(2.01,2,0),'outside')
    cylinder(V(0,5.01,0),'outside')
    cylinder(V(0,-.01,0),'outside')
    local sphere=check('Z S 5 42 100 6 0',48*3)
    sphere(V(0,0,6),'inside')
    sphere(V(4,4,4),'outside')
    hero.data.OnMount=false
    sphere(V(0,0,0),nil)
end
print('Flight lane, roof and landing wireframe checks passed')
