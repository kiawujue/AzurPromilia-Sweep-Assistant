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
    if k=='sqrMagnitude' then return V.Dot(a,a) end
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
local scenario,planner=...
local body=planner
if scenario~='benchmark' then
    local file=assert(io.open('airpath.lua','rb'))
    body=file:read('*a'):gsub('^\239\187\191','')
    file:close()
end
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
do
    -- A hanging rider whose tracking origin is 2.6 m above the sole.
    -- Cast upright capsules against expanded planes/boxes for the entire
    -- displacement, including a thin slab nowhere near a waypoint.
    player=V(0,2.6,0)
    mount(true)
    local function physical(y,r,h,z)
        local center=V(0,y,z or 0)
        local scale=V(1,1,1)
        return {collider={gameObject={activeInHierarchy=true},enabled=true,isTrigger=false,
            radius=r,height=h,direction=1,center=center,
            bounds={center=center,min=V(-r,y-h/2,-r),size=V(2*r,h,2*r),extents=V(r,h/2,r)},
            transform={lossyScale=scale,up=V(0,1,0),TransformPoint=function(_,p) return p end}}}
    end
    hero.characterMovement=physical(.9,.4,1.8)
    local pet=hero.data.mountPetEntity.entity
    pet.characterMovement=physical(2.9,.8,2.4,.6)
    local water,oneWay=false,false
    local ray=physics.Raycast
    physics.Raycast=function(p,d,n,mask)
        if mask==16 then return water end
        return ray(p,d,n)
    end
    physics.Linecast=function(a,b) return intersects(a,b,0) end
    physics.CapsuleCast=function(p,q,r,d,n)
        if oneWay and d.x<0 then return true end
        local center=(p+q)*.5
        return intersects(center,center+d*n,V(r,r+math.abs(p.y-q.y)*.5,r))
    end
    local function probe(mode,...)
        local pts={...}
        local src,dst=pts[1],pts[#pts]
        local job=run(100,dst.x,dst.y,dst.z,0,3.5,{base=src,drawn=pts,mountedOnly=true,
            fromGround=false,toGround=false,sweep=mode,wadeDepth=mode=='WALKTO' and .8 or nil})
        for i=1,1000 do
            local answer=job()
            if answer~='WAIT' then return answer end
        end
        error('inspection did not finish')
    end
    local l,r=V(0,0,0),V(24,0,0)
    geometry={}
    if scenario=='benchmark' then
        -- The first box can block just the chord from the displaced player.
        return function(mode,blocked,coords)
            geometry={{21,0,-22,23,28,1},{30,0,5,38,14,18},
                      {50,0,-3,56,28,18},{73,0,-15,82,15,30}}
            if blocked then geometry[#geometry+1]={13,0,-9,15,30,-2.3} end
            local pts={}
            for i=1,#coords,3 do pts[#pts+1]=V(coords[i],coords[i+1],coords[i+2]) end
            local src,dst=pts[1],pts[#pts]
            player=src
            hero.characterMovement=physical(src.y+.9,.4,1.8)
            pet.characterMovement=physical(src.y-1.3,.8,2.4,.4)
            for _,e in ipairs({hero,pet}) do
                local c=e.characterMovement.collider
                c.center=c.center+V(src.x,0,src.z)
                c.bounds.center=c.center
            end
            local job=run(100,dst.x,dst.y,dst.z,0,3.5,{base=src,drawn=pts,mountedOnly=true,
                fromGround=false,toGround=false,sweep=mode})
            for i=1,2500 do
                local answer=job()
                if answer~='WAIT' then return answer,i end
            end
            error('planning did not finish')
        end
    end
    do
        geometry={{9,0,-1,11,5,1}}
        assert(probe('PADS',l,V(4,0,0),V(10,0,0),V(17,0,0))=='PADS 101')
        local pin=V(6,0,0)
        local function landing()
            return probe('PERCH',l,V(4.55,2.6,0),V(7.45,2.6,0),pin)
        end
        geometry={}
        assert(landing()=='PERCH 11',landing())
        water=true
        assert(landing()=='PERCH 00','water is not a supported landing')
        water=false
        geometry={{6.65,0,-3,6.75,2,3}}
        assert(landing()=='PERCH 10','low wall below the hovering rider')
        geometry={{6.65,0,-3,6.75,13,3}}
        assert(landing()=='PERCH 10','one side of the platform is behind a wall')
        geometry={}
        local ground=physics.RaycastAll
        physics.RaycastAll=function(p,d,n,...)
            if p.x<5 then return {Length=0} end
            return ground(p,d,n,...)
        end
        assert(landing()=='PERCH 01','open air outside the platform is not a landing')
        physics.RaycastAll=ground
        geometry={}
    end
    do
        local rider=hero.characterMovement
        hero.characterMovement=physical(1.9,.4,1.8)
        pet.characterMovement.collider.transform.forward=V(1,0,0)
        local a,b=V(0,1,0),V(4,1,0)
        assert(probe('NOSE',a,b):match('^NOSE '),'no straight approach in free space')
        local high=V(0,10,0)
        local far=V(18,10,0)
        assert(probe('ROUTES',high,far,far,high)=='ROUTES|D|D')
        assert(probe('REJOIN',high,far)=='BUFFERED 1 2.7')
        geometry={{9,8,2.3,10,14,3}}
        assert(probe('REJOIN',high,far)=='CLEAR 1','did not reduce the allowed drift near a wall')
        geometry={{9,8,-1,10,14,1}}
        assert(probe('REJOIN',high,far):match('^HIT'),'rejoin through a wall')
        geometry={}
        assert(probe('NOSE',a,V(-4,1,0))=='ERR blocked','allowed reversing into a chest')
        assert(probe('NOSE',V(.5,1,0),b)=='ERR moved','used a stale contact pose')
        geometry={{.99,2.6,.4,1.1,3.2,.8}}
        assert(probe('NOSE',a,b)=='ERR blocked','the mount alone hit the wall')
        geometry={}
        oneWay=true
        assert(probe('NOSE',a,b)=='ERR blocked','one-sided collision on final approach')
        oneWay=false
        hero.characterMovement=rider
    end
    assert(probe('SWEEP',l,l,r)=='CLEAR 2','coplanar floor and duplicate vertex')
    assert(probe('AHEAD',l,r):match('^AHEAD 1 '),'open connector rejected')
    geometry={{12.13,0,-.1,12.14,.09,.1}}
    assert(probe('AHEAD',l,r,V(6,0,3)):match('^AHEAD 2 '),'intercepts were not cast from the sole')
    assert(probe('AHEAD',l,r)=='AHEAD 0','shortcut through obstacle')
    local diverted=probe('AHEAD',l,r,V(18,0,0))
    local x,y,z=diverted:match('^AHEAD 1 %S+ %S+ %S+ (%S+) (%S+) (%S+)$')
    assert(x and tonumber(y)==0 and math.abs(tonumber(z))>=2.399,'missing lateral detour: '..diverted)
    local via=V(tonumber(x),tonumber(y),tonumber(z))
    assert(probe('SWEEP',l,via,r)=='CLEAR 2','detour skipped full sweep')
    assert(probe('SWEEP',l,r)=='HIT 1 LINE','missed a thin obstacle at the sole')
    -- A seated rider's feet are 2.5 metres above the mount's bottom.
    -- The displayed line is at the hero, with occupied space on both sides.
    hero.characterMovement=physical(3.4,.4,1.8)
    pet.characterMovement=physical(1.87,1.02,3.74)
    local seat,exit=V(0,2.5,0),V(24,2.5,0)
    geometry={}
    assert(probe('AHEAD',seat,exit):match('^AHEAD 1 0.00000 2.50000'),'course not at hero feet')
    -- City #14, relative to the chest floor at 216.99. The old final
    -- approach buried the mount even though the upper shaft was clear.
    local gate,stop=V(0,4,0),V(0,2.82,0)
    assert(probe('SWEEP',gate,V(0,.5,0))=='HIT 1 END','old chest descent should hit ground')
    assert(probe('SWEEP',gate,stop)=='CLEAR 1','full seated hover should clear ground')
    geometry={{-.04,.7,-.04,.04,.8,.04}}
    assert(probe('SWEEP',gate,stop)=='HIT 1 END','chest hover must still check mount clearance')
    -- Valley #42 with a solid unopened box. The marker is at its base.
    do
        geometry={{-.75,0,-.6,.75,1.05,.6}}
        local entrance=V(0,5.5,0)
        assert(probe('SWEEP',entrance,stop)=='HIT 1 END','missed solid chest')
        local column={entrance}
        for i=0,17 do column[#column+1]=V(0,4.5-i*.1,0) end
        local hit=probe('SWEEP',table.unpack(column))
        local edge=tonumber(hit:match('^HIT (%d+) END$'))
        assert(edge and edge>=3,hit)
        local top=column[edge-3]
        assert(top.y>3.8 and top.y<=4.05,top.y)
        assert(probe('SWEEP',entrance,top)=='CLEAR 1','box-top contact is blocked')
        geometry[2]={.15,4,-.4,.5,6,.4}
        assert(probe('SWEEP',entrance,top)~='CLEAR 1','ignored obstacle above chest')
    end
    geometry={{11.98,.05,-.1,12.02,.25,.1}}
    assert(probe('SWEEP',seat,exit)=='HIT 1 LINE','lost the mount below the rider')
    assert(probe('SWEEP',seat,V(12,2.5,0),exit)=='HIT 1 END','missed seated mount at vertex')
    geometry={{12,4.15,-.1,12.04,4.22,.1}}
    assert(probe('SWEEP',seat,exit)=='HIT 1 LINE','missed seated hero head')
    hero.characterMovement=physical(.9,.4,1.8)
    pet.characterMovement=physical(2.9,.8,2.4,.6)
    geometry={{12,3.7,1.03,12.02,4.2,1.3}}
    assert(probe('SWEEP',l,r)=='HIT 1 LINE','missed the rotated upper mount')
    assert(probe('SWEEP',l,V(12,0,0),r)=='HIT 1 END','missed overlap at a turn')
    assert(probe('SWEEP',V(12,0,0),r)=='HIT 1 START','missed initial overlap')
    geometry={}
    oneWay=true
    assert(probe('SWEEP',l,r)=='HIT 1 LINE','one-sided face')
    oneWay=false
    local summitA,summitB=V(0,225,0),V(24,225,0)
    assert(probe('SWEEP',summitA,summitB)=='CLEAR 1','loaded deep valley rejected')
    geometry={{12,225,-.1,12.1,229,.1}}
    assert(probe('SWEEP',summitA,summitB)=='HIT 1 LINE','high crossing ignored a solid obstacle')
    geometry={}
    terrain=false
    assert(probe('SWEEP',summitA,summitB)=='UNKNOWN 1','missing deep terrain counted as loaded')
    assert(probe('SWEEP',l,r)=='UNKNOWN 1','unloaded tile counted as checked')
    assert(probe('SHORTCUT',l,via,r)=='ERR unloaded','missing terrain allowed a shortcut')
    assert(probe('AHEAD',l,r)=='AHEAD 0','shortcut into unloaded tile')
    terrain=true
    local highA,highB=V(0,10,0),V(24,10,0)
    geometry={}
    -- Include the numeric session envelope used by the worker (not just
    -- the geometry solver). Valley #6 relative to its transfer origin.
    do
        local sessionFile=assert(io.open('airpath_session.lua','rb'))
        local session=sessionFile:read('*a'):gsub('__PROFILE__',"''"):gsub('%-%- AIR_QUERY',function() return body end)
        sessionFile:close()
        local packet=string.rep('e',32)..' 100 SHORTCUT 0 25 0 -33.996 7.366 18.284 3.5 4 0'
        local S={IO={File={Exists=function(n) return n=='airpath.sweep' end,ReadAllText=function() return packet end}}}
        local poll=assert(compile('return function(S,U,emit,player) local world,mode=100,"play"\n'..session..'\nend'))()
        local reply
        for i=1,40 do
            poll(S,U,function(tag,v) if tag=='AIRPATH' then reply=v end end,player)
            if not reply:find('WAIT',1,true) then break end
        end
        assert(reply:find(' OK 2 0|',1,true),reply)
        KiboAirPath=nil
        packet=string.rep('c',32)..' 100 PERCH 0 2.6 0 6 0 0 3.5 4 2 4.55 2.6 0 7.45 2.6 0'
        geometry={{6.65,0,-3,6.75,2,3}}
        for i=1,40 do
            poll(S,U,function(tag,v) if tag=='AIRPATH' then reply=v end end,player)
            if not reply:find('WAIT',1,true) then break end
        end
        assert(reply==string.rep('c',32)..' PERCH 10',reply)
        geometry={}
        KiboAirPath=nil
        packet=string.rep('d',32)..' 100 PREFIX 0 10 0 96 2 0 3.5 4 0'
        for i=1,40 do
            poll(S,U,function(tag,v) if tag=='AIRPATH' then reply=v end end,player)
            if not reply:find('WAIT',1,true) then break end
        end
        assert(reply:find(string.rep('d',32),1,true) and reply:find(' OK 2 0|',1,true),reply)
        KiboAirPath=nil
    end
    geometry={{-19,0,-5,-16,18,24}}
    local ramp=probe('SHORTCUT',V(0,25,0),V(-33.996,7.366,18.284))
    assert(ramp:match('^OK 3 '),ramp)
    geometry={}
    do
        local goal=V(96,2,0)
        local function section()
            local reply=probe('PREFIX',highA,goal)
            local pts={}
            for x,y,z in reply:gmatch('\n([%d.%-]+) ([%d.%-]+) ([%d.%-]+) %u+') do
                pts[#pts+1]=V(tonumber(x),tonumber(y),tonumber(z))
            end
            assert(#pts>=2 and (pts[1]-highA).magnitude<.01,reply)
            assert(probe('SWEEP',table.unpack(pts))=='CLEAR '..(#pts-1),reply)
            local last=pts[#pts]
            assert(probe('SWEEP',last,last+V(6,0,0))=='CLEAR 1',reply)
            return last,#pts
        end
        local last,n=section()
        assert((last-goal).magnitude<.01 and n==2,'open section added unnecessary bends')
        geometry={{31,0,-3,100,65,3}}
        last=section()
        assert(math.abs(last.z)>3,'failed to leave the direct line')
        geometry={{97,0,-40,105,80,40}}
        assert(section().x<96,'stopped against the next wall')
        geometry={{5,0,-5,12,100,5}}
        last,n=section()
        assert(n>=3 and (last-goal).magnitude<.01,'missing initial turn')
        geometry={{12,0,-120,16,100,120}}
        assert(probe('PREFIX',highA,goal)=='ERR blocked','unverified wall crossing')
        geometry={}
    end
    do
        -- Valley #9. Translate the logged join and chest to a local frame,
        -- using a synthetic ridge along the chord. Move the world between
        -- sections so the mocked rider and mount stay at the measured sole.
        local pos=V(-446.383,158.983,-43.952)
        local target=V(-729.770,116.760+3.25,33.100)
        local floor=116.760
        local a=V(0,pos.y-floor,0)
        local last=pos
        local diverted=false
        for step=1,8 do
            geometry={{-590-pos.x,0,-50-pos.z,-470-pos.x,100,6-pos.z}}
            local d=target-pos
            local run=math.sqrt(d.x^2+d.z^2)
            local goal=a+d
            if run>215 then
                local q=d*(96/run)
                goal=a+V(q.x,math.max(q.y,-8),q.z)
            end
            local reply=probe(run>215 and 'PREFIX' or 'SHORTCUT',a,goal)
            local pts={}
            for x,y,z in reply:gmatch('\n([%d.%-]+) ([%d.%-]+) ([%d.%-]+) %u+') do
                pts[#pts+1]=V(tonumber(x),tonumber(y),tonumber(z))
            end
            assert(#pts>=2 and (pts[1]-a).magnitude<.01,reply)
            -- SWEEP only covers 110 m around the player. Independently
            -- recheck each edge in local windows, including both ends.
            for i=2,#pts do
                local p,q=pts[i-1],pts[i]
                local n=math.ceil((q-p).magnitude/80)
                for j=1,n do
                    local u=p+(q-p)*((j-1)/n)
                    local shift=V(u.x,0,u.z)
                    local here=pos+shift
                    geometry={{-590-here.x,0,-50-here.z,-470-here.x,100,6-here.z}}
                    assert(probe('SWEEP',u-shift,u-shift+(q-p)*(1/n))=='CLEAR 1',reply)
                end
            end
            for _,v in ipairs(pts) do
                if math.abs((v.x*d.z-v.z*d.x)/run)>2 then diverted=true end
            end
            pos=pos+(pts[#pts]-a)
            assert((target-pos).magnitude<(target-last).magnitude-5,'no progress')
            if (target-pos).magnitude<.01 then break end
            a,last=V(0,pos.y-floor,0),pos
        end
        assert(diverted and (target-pos).magnitude<.01,'no connected route around ridge')
        geometry={}
    end
    local far=V(66.651,47.2,-149.238)
    assert(probe('SHORTCUT',highA,far):match('^OK 2 '),'unobstructed valley route kept a relay')
    do
        local detour=V(12,16,18)
        assert(probe('SHORTCUT',highA,detour,highB):match('^OK 2 '),'unnecessary graph bend')
        -- Two offset walls require opposite sides. A single plane of
        -- lateral/vertical bypasses cannot connect the ends here.
        geometry={{6,0,-100,7,100,1},{17,0,-1,18,100,100}}
        local left,right=V(7,10,5),V(17,10,-5)
        local reply=probe('SHORTCUT',highA,V(2,10,4),left,V(12,10,0),right,V(22,10,-3),highB)
        local pts={}
        for x,y,z in reply:gmatch('\n([%d.%-]+) ([%d.%-]+) ([%d.%-]+) %u+') do
            pts[#pts+1]=V(tonumber(x),tonumber(y),tonumber(z))
        end
        assert(#pts==4 and (pts[1]-highA).magnitude<.01 and (pts[4]-highB).magnitude<.01,reply)
        assert(probe('SWEEP',table.unpack(pts))=='CLEAR 3',reply)
        assert(probe('SWEEP',pts[1],pts[3])~='CLEAR 1' and
               probe('SWEEP',pts[2],pts[4])~='CLEAR 1', 'redundant bend')
        geometry={{11,0,-220,12,260,220}}
        assert(probe('SHORTCUT',highA,left,right,highB)=='ERR blocked','hints skipped wall')
        geometry={}
    end
    -- A four-sample mixed sweep stalled about 20 m into its first chord.
    -- Use synthetic thin terrain at that distance, then independently sweep
    -- the full output, including the recomputed connector to the live sole.
    do
        local goal=V(91,18.79,0)
        geometry={{19.91,0,-6,19.94,16,6}}
        assert(probe('SWEEP',highA,goal)=='HIT 1 LINE')
        local reply=probe('SHORTCUT',highA,goal)
        local pts={}
        for x,y,z in reply:gmatch('\n([%d.%-]+) ([%d.%-]+) ([%d.%-]+) %u+') do
            pts[#pts+1]=V(tonumber(x),tonumber(y),tonumber(z))
        end
        assert(#pts>=3 and (pts[1]-highA).magnitude<.01 and (pts[#pts]-goal).magnitude<.01,reply)
        assert(probe('SWEEP',table.unpack(pts))=='CLEAR '..(#pts-1),reply)
        geometry={{19,0,-220,22,260,220}}
        assert(probe('SHORTCUT',highA,goal)=='ERR blocked','an impassable wall became a baseline')
    end
    geometry={{11,0,-50,13,13,50}}
    local over=probe('SHORTCUT',highA,highB)
    assert(over:match('^OK [34] '),over)
    assert(over:match('^OK 3 '),'single obstacle needs just one apex')
    geometry={{11,10,-.4,13,13,.4}}
    local side=probe('SHORTCUT',highA,highB)
    assert(side:match('\n[%d.]+ 10.000 %-?[1-9][%d.]* CLEAR'),side)
    local routes=probe('OPTIONS',highA,highB)
    for _,name in ipairs({'LEFT','RIGHT','OVER','UNDER'}) do assert(routes:find(name),name..' '..routes) end
    geometry={{11,13,-32,13,25,32}}
    assert(probe('OPTIONS',highA,highB):match('^OPTIONS\nUNDER '),'short underpass not selected')
    geometry={{11,2.5,-25,13,25,25}}
    local walk=probe('CROSS',l,r)
    assert(walk:match('^CROSS 2 2 2'),walk)
    assert(probe('STRIDE',l,r)=='CLEAR 1','pedestrian could not fit')
    water=true
    assert(probe('CROSS',l,r):match('^ERR '),'dismounted into water')
    water=false
    geometry[2]={11,0,-25,13,1.8,25}
    assert(probe('CROSS',l,r):match('^ERR '),'walked through solid wall')
    assert(probe('CROSS',highA,highB)=='ERR floor','dismounted in mid-air')
    mount(false)
    assert(probe('SWEEP',l,r)=='ERR rig','estimated boxes certified a mounted line')
    player=l
    geometry={}
    local tiny=probe('WALKTO',l,V(3.08,0,0))
    assert(tiny:match('^GLIDE DIRECT 2'),tiny)
    local side=V(0,0,2.2)
    local leg=probe('WALKTO',l,side,V(8,0,0))
    assert(leg:match('^GLIDE DIRECT 3'),leg)
    geometry={{-1,0,1,1,4,1.1}}
    assert(probe('WALKTO',l,side,V(8,0,0))=='ERR blocked','walked through a wall during a side step')
end
return string.format('ok: lateral %.2f, above %.2f, below %.2f, cave %d, shortest, terrain, curve, unloaded, blocked, chest',
                     lateral,high,low,#tunnel)
