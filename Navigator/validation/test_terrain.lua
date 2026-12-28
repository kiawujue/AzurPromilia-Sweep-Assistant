-- Run with a standalone Lua from the Navigator directory. No game access.
-- A plane and solid boxes. Sweep spheres or boxes against expanded boxes.
local V={}
local vec={}
setmetatable(V,{__call=function(_,x,y,z) return setmetatable({x=x,y=y,z=z},vec) end})
vec.__add=function(a,b) return V(a.x+b.x,a.y+b.y,a.z+b.z) end
vec.__sub=function(a,b) return V(a.x-b.x,a.y-b.y,a.z-b.z) end
vec.__mul=function(a,b) return V(a.x*b,a.y*b,a.z*b) end
vec.__index=function(a,k)
    if k=='magnitude' then return math.sqrt(V.Dot(a,a)) end
    if k=='normalized' then return a*(1/math.max(0.00001,a.magnitude)) end
end
function V.Dot(a,b) return a.x*b.x+a.y*b.y+a.z*b.z end
function V.Cross(a,b)
    return V(a.y*b.z-a.z*b.y,a.z*b.x-a.x*b.z,a.x*b.y-a.y*b.x)
end
local geometry={}
local function intersects(a,b,r)
    local dims=type(r)=='table' and r or {x=r,y=r,z=r}
    if math.min(a.y,b.y)<=dims.y then return true end
    for _,box in ipairs(geometry) do
        local lo,hi=0,1
        for i,k in ipairs({'x','y','z'}) do
            local d=b[k]-a[k]
            local x,y=box[i]-dims[k]-a[k],box[i+3]+dims[k]-a[k]
            if math.abs(d)<0.000001 then
                if x>0 or y<0 then lo=2 end
            else
                lo=math.max(lo,math.min(x/d,y/d))
                hi=math.min(hi,math.max(x/d,y/d))
            end
        end
        if lo<=hi then return true end
    end
    return false
end
local terrain=true
local physics={
    CheckCapsule=intersects,
    CheckBox=function(a,size) return intersects(a,a,size) end,
    BoxCast=function(a,size,d,rotation,length) return intersects(a,a+d*length,size) end,
    CheckSphere=function(a,r) return intersects(a,a,r) end,
    SphereCast=function(a,r,d,length) return intersects(a,a+d*length,r) end,
    Raycast=function(p,d,length)
        if d.y>0 and p.y>0 then return intersects(p,p+d*length,0) end
        return terrain and d.y<0 and p.y>=0 and p.y<=length
    end,
    RaycastAll=function(p,d,length)
        if not terrain or p.y<0 or p.y>length then return {Length=0} end
        return {Length=1,[0]={point=V(p.x,0,p.z),normal=V(0,1,0)}}
    end,
}
local player=V(0,10,0)
local tm={realtimeSinceStartup=0}
local U={Vector3=V,Time=tm,Physics=physics,QueryTriggerInteraction={Ignore=1},Quaternion={identity={}}}
local manager={}
function manager.CalculatePath(a,b,ok,fail)
    -- A graph that misses every obstacle exercises the independent sweeps.
    ok({[0]=a,[1]=b,Count=2})
end
local modules={
    BigWorld={
        EntityManager={ControllingHeroEntity={entity={data={GetPosition=function() return player end}}}},
        NavMeshManager=manager,
    },
    Azur={AzurWorld={Instance={CurWorldId=100}}}
}
CS={UnityEngine=U,Lens={Gameplay={Modules=modules}},PathFinder={GraphType={Air=1}}}
local file=assert(io.open('airpath.lua','rb'))
local body=file:read('*a'):gsub('^\239\187\191','')
file:close()
local compile=loadstring or load
local run=assert(compile('return function(world,tx,ty,tz,lift,radius,...)\n'..body..'\nend'))()
local function query(a,b,options)
    options=options or {base=a,drawn={a,b},fromGround=false,toGround=false}
    local advance=run(100,b.x,b.y,b.z,options.fromGround and 5.5 or 0,3.5,options)
    local s
    for i=1,300 do
        tm.realtimeSinceStartup=tm.realtimeSinceStartup+0.016
        s=advance()
        if s~='WAIT' then break end
    end
    assert(s~='WAIT','coroutine exceeded the budget')
    if s:sub(1,2)~='OK' then return s end
    local points={}
    for x,y,z,status in s:gmatch('\n([%d.%-]+) ([%d.%-]+) ([%d.%-]+) (%u+)') do
        local p=V(tonumber(x),tonumber(y),tonumber(z))
        if status=='CLEAR' and not options.fromGround and not options.toGround then
            assert(not intersects(points[#points],p,3.4999),'unsafe chord '..s)
        end
        points[#points+1]=p
        points.unknown=points.unknown or status=='UNKNOWN'
    end
    assert(#points>=2,s)
    return points
end
local a,b=V(0,12,0),V(48,12,0)
-- The suspended rider needs 4.5 m below the reference to turn. Use the
-- first clear half-metre step. A full four metre jump hits the canopy.
player=V(0,3.3,0)
geometry={{-8,9.5,-6,55,16,6}}
local crossing=V(48,4.8,0)
local departure=query(player,crossing,{rolling=true,trace={player,crossing},toGround=false})
assert(type(departure)=='table' and math.abs(departure[1].y-4.8)<0.01,'excessive takeoff')
geometry={{-8,6.5,-6,55,16,6}}
assert(query(player,crossing,{rolling=true,trace={player,crossing},toGround=false}):sub(1,3)=='ERR',
       'forced takeoff through ceiling')
player=V(0,10,0)
geometry={}
local function repaired()
    local path=query(a,b)
    assert(type(path)=='table',tostring(path))
    assert(#path>2 and not path.unknown,'missing checked bends')
    return path
end
assert(query(a,b)=='KEEP')
-- A 12 m doorway at cruise height clears the spread wings on a
-- straight line, with room to turn for four metres beyond both lips.
geometry={{14,0,6,34,24,12},{14,0,-12,34,24,-6},{14,18,-12,34,24,12}}
assert(query(a,b)=='KEEP' and query(b,a)=='KEEP','straight cave throat')
geometry[1][3]=5.4
assert(query(a,b)~='KEEP','squeezed the wing margin through a narrow doorway')
geometry[1][3]=6
geometry[1][4]=38
assert(query(a,b)~='KEEP','approach margin used where the rider must turn')
geometry[1][4]=34
geometry[3]=nil
assert(query(a,b)~='KEEP','turn margin dropped outside a cave')
-- All three pass the old centre-line test. Separate cases for an upper
-- wing, a ledge below the passenger, and the top during a turn.
for _,obstacle in ipairs({{19,12,4.1,26,14,6},{19,0,-4,26,8.2,4},{19,15.9,-4,26,19,4}}) do
    geometry={obstacle}
    assert(not intersects(a,b,3.5),'fixture must clear the old sphere')
    repaired()
end
geometry={{19,0,5,26,8.7,7}}
assert(query(a,b)=='KEEP','empty space beneath the wings was filled in')
geometry={{19,0,-2,26,70,2}}
local around=repaired()
local lateral=0
for _,p in ipairs(around) do lateral=math.max(lateral,math.abs(p.z)) end
assert(lateral>=5.5,'must turn around trunk')
geometry={{19,0,-50,26,14,50}}
local above=repaired()
local high=0
for _,p in ipairs(above) do high=math.max(high,p.y) end
assert(high>=17.5,'must climb over ridge')
geometry={{19,10,-50,26,60,50}}
local below=repaired()
local low=100
for _,p in ipairs(below) do low=math.min(low,p.y) end
assert(low<=6.5,'must descend under ceiling')
-- A dragged endpoint under a thin shelf must stay in the same chamber.
-- The old upwards-first search could put it above the roof.
geometry={{33,12.2,-40,65,12.5,40}}
local lower=query(a,b)
assert(type(lower)=='table' and lower[#lower].y<=7.6 and lower[#lower].y>4.5,
       'dropped an edited point through the wrong level')
-- Both ways are possible. The narrow post favours a level turn and the
-- wider, lower obstacle favours a climb without lateral movement.
local function extent(path)
    local length,rise,side=0,0,0
    for i,p in ipairs(path) do
        if i>1 then length=length+(p-path[i-1]).magnitude end
        side=math.max(side,math.abs(p.z))
        rise=math.max(rise,math.abs(p.y-12))
    end
    return length,rise,side
end
geometry={{19,0,-0.5,26,16,0.5}}
local turnLength,rise,sideways=extent(repaired())
assert(turnLength<52 and rise<0.05 and sideways>7.2,'shorter level turn')
geometry={{19,0,-6,26,12.5,6}}
local climbLength,up,across=extent(repaired())
assert(climbLength<50 and up>5 and across<0.05,'shorter climb')
geometry={}
-- Missing local evidence is not the same as a wall. If there is a fully
-- verified route around the missing tile it wins over the direct chord.
local raycast=physics.Raycast
physics.Raycast=function(p,d,length)
    if p.x>=18 and p.x<=28 and math.abs(p.z)<5 then return false end
    return raycast(p,d,length)
end
local _,_,gap=extent(repaired())
assert(gap>=5,'accepted a shortcut across a missing tile')
physics.Raycast=raycast
local calculatePath=manager.CalculatePath
local calls=0
manager.CalculatePath=function(p,q,ok,fail,radius)
    calls=calls+1
    assert(p.y>=17.5 and radius>=6.7,'remote planner ignored the suspended rider')
    if p.y<20.5 then ok({[0]=p,[1]=p+V(24,0,35),[2]=q,Count=3})
    else calculatePath(p,q,ok,fail) end
end
local candidate=query(a,b,{base=a,graph=true,fromGround=true})
assert(candidate.unknown and #candidate==2 and candidate[1].y==20.5 and candidate[2].y==17.5 and calls==3,
       'compare the full length and skip dominated candidates')
manager.CalculatePath=function(p,q,ok,fail)
    if p.y<25 or q.y>17.5 then fail() else calculatePath(p,q,ok,fail) end
end
local different=query(a,b,{base=a,graph=true,fromGround=true})
assert(different.unknown and different[1].y==25 and different[2].y==17.5,
       'takeoff and landing need independent heights')
manager.CalculatePath=function(p,q,ok,fail)
    if (q-p).magnitude>160 then fail() else calculatePath(p,q,ok,fail) end
end
local joined=query(a,V(300,12,0),{base=a,graph=true,fromGround=true})
assert(type(joined)=='table' and joined.unknown and #joined==3 and joined[2].x==150,
       'a long climb must join at the queried 3D midpoint')
manager.CalculatePath=function(p,q,ok,fail)
    if q.x>150 then fail() else calculatePath(p,q,ok,fail) end
end
assert(query(a,V(300,12,0),{base=a,graph=true,fromGround=true})=='ERR no_path',
       'never fill a missing second leg with a straight chord')
manager.CalculatePath=calculatePath
local buried=query(a,V(48,-12,0))
assert(type(buried)=='table' and buried[#buried].y>3.5,'must restore buried endpoint')
local curve=query(a,b,{base=a,drawn={a,V(25,-5,0),b},fromGround=false,toGround=false})
assert(type(curve)=='table' and not curve.unknown,'must detect a curved crossing')
local ground=query(V(0,0,0),V(45,0,0),{base=V(0,0,0),drawn={V(0,0,0),V(45,0,0)},fromGround=true,toGround=true})
assert(#ground==4 and ground[1].y==0 and ground[2].y>3.5 and ground[4].y==0)
assert(ground[2].x>0 and ground[3].x<45,'unnecessary vertical travel')
-- There is only one exit from the initial chamber, BEHIND the start.
-- The roof forbids overflight. After turning around the end of the wall,
-- the route must descend under a beam, then rise over a ridge.
geometry={
    {-110,18,-110,110,32,110},
    {7,0,-14,9,18,14},
    {-8,0,7,9,18,9},
    {-8,0,-9,9,18,-7},
    {19,11,-110,22,18,110},
    {34,0,-110,37,6,110},
}
-- There are only 12 metres between the beam and ridge. The wings
-- plus turning allowance span 13.5 m, so there is no valid level here.
assert(query(a,b)=='ERR blocked','forced a turn between beam and ridge')
geometry[6]={37,0,-110,39,6,110}
local tunnel=repaired()
local rear,side,depth=0,0,100
for _,p in ipairs(tunnel) do
    rear=math.min(rear,p.x)
    side=math.max(side,math.abs(p.z))
    depth=math.min(depth,p.y)
end
assert(rear<-11.49 and side>17.49 and depth<7.51,'cave did not follow the passage')
geometry={}
terrain=false
assert(query(a,b)=='PENDING','an unloaded tile cannot be certified')
terrain=true
geometry={{10,-100,-100,36,120,100}}
local blocked=query(a,b)
assert(type(blocked)=='string' and blocked:match('^ERR '),'reject impossible route')
-- The landing, the horizontal approach and the final nudge all need space.
local chest=V(0,0,0)
local function dock() return query(player,chest,{dock=true}) end
player=V(4,9,0)
local hero=modules.BigWorld.EntityManager.ControllingHeroEntity.entity
local function mount(active)
    hero.data.OnMount=active
    hero.data.mountPetEntity={entity={},IsValid=function() return active end}
end
mount(true)
geometry={}
assert(dock()=='OPEN','clear descent')
geometry={{3.4,4,-1,4.8,6,1}}
assert(dock()=='ERR blocked','overhang above the pad is too close to the wings')
geometry={{-7,3,1,-3,5,3}}
assert(dock()=='FOOT','dismount on a clear column when wings obstruct the last step')
assert(query(player,V(4,0,0),{drop=true})=='LAND')
geometry={{2.85,0,-20,3.1,30,20}}
assert(dock()=='ERR blocked','wall between player and every landing')
geometry={{-20,4,-20,20,6,20}}
assert(dock()=='ERR blocked','never drop through a roof')
geometry={}
terrain=false
assert(dock()=='ERR blocked','unloaded chest')
terrain=true
-- Even the last steering chord to a hover point has to leave room for
-- the rider's downward glide, not just its stationary bounding box.
player=V(0,12,0)
geometry={}
local landing=run(100,30,0,0,0,3.5,{rolling=true})
local answer
repeat answer=landing() until answer~='WAIT'
assert(tonumber(answer:match('\n[%d.%-]+ ([%d.%-]+) [%d.%-]+ HOVER'))>4.5,answer)
player=V(-3,0,0)
mount(false)
geometry={{-2,0,-10,-1,5,10}}
assert(query(player,chest,{walk=true})=='RIDE','wall across the ground approach')
assert(dock()=='ERR blocked','last step must not cross a wall')
-- A short route can go around a trunk without trying to unfold a mount.
player=V(-7,0,0)
geometry={{-2,0,-2,2,3,2}}
local far=V(7,0,0)
local hike=query(player,far,{walk=true,hike=true})
assert(hike:match('^EXIT;'),hike)
local previous=player
for x,y,z in hike:gmatch(';([%d.%-]+),([%d.%-]+),([%d.%-]+)') do
    local p=V(tonumber(x),tonumber(y),tonumber(z))
    assert(query(previous,p,{base=previous,walk=true})=='WALK','blocked walk connector')
    previous=p
end
assert((previous-far).magnitude<0.01,'short route did not reach destination')
geometry={{-2,0,-100,2,6,100}}
assert(query(player,far,{walk=true,hike=true})=='RIDE','no walk through a wall')
geometry={{-10,3,-2,-4,4,2}}
assert(query(player,far,{depart=true}):match('^EXIT;'),'leave the canopy on foot')
geometry={}
assert(query(player,far,{depart=true})=='BOARD','summon in a clear area')
do
    -- A low object next to a beacon can overlap the turning allowance
    -- up to 6.5 m without touching either the rider or the launch column.
    player=V(0,0,0)
    geometry={{3.2,0,-0.35,3.8,2.4,0.35}}
    assert(query(player,far,{depart=true})=='BOARD','unnecessary walk around a beacon')
    assert(query(player,far,{park=true})=='ERR moved','not mounted')
    player=V(0,3.7,0)
    mount(true)
    local ascent=query(player,V(26,0,0),{rolling=true})
    assert(type(ascent)=='table' and ascent[1].x==0 and ascent[1].z==0 and ascent[1].y>=7,
           'turned before clearing the beacon')
    geometry={}
    assert(query(player,player,{park=true})=='PARK 0.00000','safe foot access')
    local all=physics.RaycastAll
    physics.RaycastAll=function(p,d,n)
        if n==12 then
            return {Length=2,[0]={point=V(0,0,0),normal=V(0,1,0)},
                    [1]={point=V(0,2,0),normal=V(1,0,0)}}
        end
        return all(p,d,n)
    end
    assert(query(player,player,{park=true})=='ERR blocked','parked through a ledge')
    physics.RaycastAll=all
    mount(false)
    player=V(0,0,0)
    geometry={{-60,4,-60,60,4.3,60}}
    assert(query(player,far,{depart=true})=='ERR no_exit','skipped the ceiling on takeoff')
    -- The least-cost forward frontier alone can miss a pad a few steps
    -- behind us. Search behind the roof, but never walk through its wall.
    geometry={{-4,3,-50,60,4,50}}
    local back=query(player,V(70,0,0),{depart=true})
    local x=tonumber(back:match('^EXIT;([%d.%-]+),'))
    assert(x and x< -4 and x>= -15 and select(2,back:gsub(';',''))==1,back)
    geometry[2]={-2,0,-50,-1,6,50}
    assert(query(player,V(70,0,0),{depart=true})=='ERR no_exit','walked through wall to exit')
    geometry={{-60,4,-60,60,4.3,60}}
    CS.PathFinder.GraphType.World=2
    manager.CalculatePath=function(p,q,ok,fail,radius,_,kind)
        if kind~=2 then return fail() end
        assert(radius>=0.6)
        ok({[0]=p,[1]=V(8,0,6),[2]=V(20,0,6),[3]=q,Count=4})
    end
    geometry[2]={10,0,-3,18,4,3}
    local target=V(28,0.2,0)
    local detour=query(player,target,{walk=true,hike=true,escape=true})
    assert(detour:match('^EXIT;') and detour:find('6.00000',1,true),detour)
    local preview=query(player,target,{base=player,drawn={player,target},fromGround=true,toGround=true})
    assert(type(preview)=='table' and #preview>3 and (preview[#preview]-target).magnitude<0.01,
           'no low cave preview, or endpoint moved')
    geometry[2]={10,0,-100,18,4,100}
    assert(query(player,target,{walk=true,hike=true,escape=true})=='RIDE','followed a stale ground graph')
    manager.CalculatePath=calculatePath
    CS.PathFinder.GraphType.World=nil
end
-- A new query must actually use a different collider, including its offset.
player=a
geometry={{18,11,7.2,25,15,8.3}}
assert(query(a,b)=='KEEP','room outside regular turning envelope')
mount(true)
hero.data.mountPetEntity.entity.characterMovement={collider={
    enabled=true,isTrigger=false,bounds={center=player+V(1,0,0),extents=V(4,1.5,4)}}}
assert(query(a,b)~='KEEP','a wider live collider must change the result')
mount(false)
assert(query(a,b)=='KEEP','the previous mount must not contaminate later checks')
do
    -- A physical mount touching the platform exactly 2.55 m below its
    -- origin. Unlike the general flight test this exercises the live rig.
    local extra
    local function contacts(c,bottom)
        local hits={Length=1,[0]={point=V(c.x,0,c.z),normal=V(0,1,0),distance=bottom}}
        if extra then hits[1]=extra;hits.Length=2 end
        return hits
    end
    physics.CapsuleCast=function(p,q,r,d,h)
        return intersects(p,q+d*h,r) or intersects(q,p+d*h,r)
    end
    physics.CapsuleCastAll=function(p,q,r,d)
        assert(d.y<0)
        return contacts(p,p.y-r)
    end
    physics.BoxCastAll=function(p,r,d)
        assert(d.y<0)
        return contacts(p,p.y-r.y)
    end
    typeof=function(t) return t end
    local function rig(y,extent,wings)
        local parts={Length=0}
        if wings then
            local box={center=V(0,1,0),extents=V(4,0.85,1)}
            local matrix={rotation={},lossyScale=V(1,1,1),
                MultiplyPoint3x4=function(_,point) return player+point end}
            parts={Length=1,[0]={enabled=true,name='wing',localBounds=box,localToWorldMatrix=matrix,
                                bounds={center=player+box.center,extents=box.extents}}}
        end
        return {collider={enabled=true,isTrigger=false,bounds={center=player+V(0,y,0),extents=extent}},
                gameObject={GetComponentsInChildren=function() return parts end}}
    end
    local function spawn(height)
        player=V(0,height,0)
        mount(true)
        hero.characterMovement=rig(-1.5,V(0.45,0.85,0.45))
        hero.data.mountPetEntity.entity.characterMovement=rig(-0.68,V(0.8,1.87,0.8),true)
        return query(player,V(60,0,0),{rolling=true})
    end
    geometry={}
    assert(type(spawn(2.55))=='table','support contact mistaken for a wall')
    assert(type(spawn(2.54))=='table','one centimetre of floor contact')
    assert(spawn(2.40)=='ERR start','deep penetration is not ground contact')
    extra={point=V(0,0,0),normal=V(1,0,0),distance=2.5}
    assert(spawn(2.55)=='ERR start','wall touching the feet')
    extra={point=V(0,1,0),normal=V(0,1,0),distance=1.5}
    assert(spawn(2.55)=='ERR start','shelf above the floor')
    extra=nil
    local all=physics.CapsuleCastAll
    physics.CapsuleCastAll=nil
    assert(spawn(2.55)=='ERR start','missing contact data must not authorize flight')
    physics.CapsuleCastAll=all
    geometry={{3.2,4,-1,4.4,4.8,1}}
    assert(spawn(2.55)=='ERR start','upper wing hits a low beam during ascent')
end
return string.format('ok: lateral %.2f, above %.2f, below %.2f, cave %d, shortest, terrain, curve, unloaded, blocked, chest',
                     lateral,high,low,#tunnel)
