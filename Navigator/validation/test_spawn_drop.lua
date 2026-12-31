-- Run from Navigator with Lua 5.3+. No desktop, reader session or game input.
local function source(name)
    local f=assert(io.open(name..'.lua','rb'))
    local s=f:read('*a'):gsub('^\239\187\191','')
    f:close()
    return s
end
local vec={}
local function V(x,y,z) return setmetatable({x=x,y=y,z=z},vec) end
function vec.__add(a,b) return V(a.x+b.x,a.y+b.y,a.z+b.z) end
function vec.__mul(a,n) return V(a.x*n,a.y*n,a.z*n) end
local clock=0
local U={Vector3=V,Physics={},QueryTriggerInteraction={Ignore=1,Collide=2},Time={realtimeSinceStartup=clock}}
local P=U.Physics
local pin,water,roof,normal,pole,missing,blockBank
local radius=.4
local c={enabled=true,direction=1,height=1.8,radius=radius,transform={lossyScale=V(1,1,1)},
         bounds={size=V(.8,1.8,.8),min=V(0,7,0),center=V(0,7.9,0)}}
local h={entity={data={OnMount=true},characterMovement={collider=c}}}
local S={IO={File={Exists=function(name) return name=='airpath.pin' and pin~=nil end,
                   ReadAllText=function() return pin end}}}
local floor=function() return 0 end
local function inRange(p,dy,y)
    return y and p.y>=y and p.y-dy<=y
end
local casts=0
function P.RaycastAll(p,dir,len,mask,query)
    assert(dir.y==-1)
    local hits={Length=0}
    local function hit(y,ny)
        if inRange(p,len,y) then
            hits[hits.Length]={point=V(p.x,y,p.z),normal=V(0,ny or 1,0)}
            hits.Length=hits.Length+1
        end
    end
    if mask==16 then
        assert(query==2,'water triggers must be included')
        if water then hit(water(p.x,p.z)) end
    else
        assert(query==1 and mask%32<16,'solid test must not treat shallow water as a wall')
        if not missing then hit(floor(p.x,p.z),normal) end
        if roof then hit(roof) end
    end
    return hits
end
function P.Raycast(p,dir,len,mask,query) return P.RaycastAll(p,dir,len,mask,query).Length>0 end
function P.CheckCapsule(lo,hi,r,mask)
    assert(math.abs(r-radius)<.00001 and hi.y>=lo.y and mask%32<16,'unexpected rider volume')
    return pole or blockBank and lo.x>0
end
function P.CapsuleCast(lo,hi,r,dir,dist,mask)
    assert(r==radius and dist>0 and mask%32<16)
    casts=casts+1
    return false
end
local text=source('airpath_session'):gsub('__PROFILE__',"''"):gsub('%-%- AIR_QUERY','return function() return "DONE" end')
text=text:gsub('pcall%(support%)','support()')
local read=assert(load('return function(S,U,h,player,emit) local world,mode=100,"play"\n'..text..'\nend'))()
local id=0
local function sample(x,y,z,repeatToken)
    if not repeatToken then id=id+1 end
    local tk=string.format('%032x',id)
    pin=tk..' 100 '..x..' '..y..' '..z
    local rows={}
    read(S,U,h,c.bounds.min,function(k,...) rows[k]={...} end)
    if rows.SUPPORT then assert(rows.SUPPORT[1]==tk) end
    return rows
end
local open=sample(0,0,0)
assert(open.SUPPORT and open.DROP_CLEAR and casts==2)
pole=true
assert(not sample(0,0,0).DROP_CLEAR,'pole clipping one side')
pole=nil
roof=4
assert(not sample(0,0,0).DROP_CLEAR,'dropped through a cave ceiling')
roof=1
assert(not sample(2,0,0).DROP_CLEAR,'thin roof treated as natural slope')
roof=nil
normal=.4
assert(not sample(0,0,0).SUPPORT,'cliff is not a floor')
normal,missing=nil,true
assert(not sample(0,0,0).DROP_CLEAR,'missing geometry is not clear')
missing=nil
water=function() return -.35 end
assert(sample(0,0,0).DROP_CLEAR,'water below a bridge')
water=function() return .9 end
local boundary=sample(0,0,0)
assert(boundary.DROP_CLEAR and not boundary.DEEP_WATER,'half body height is allowed')
c.height=1.5
local wet=sample(0,0,0)
assert(wet.DEEP_WATER[3]==.75 and not wet.SUPPORT and not wet.DROP_CLEAR,'short hero')
c.transform.lossyScale.y=1.4
assert(sample(0,0,0).DROP_CLEAR,'scaled hero')
c.height,c.transform.lossyScale.y=1.8,1
water=function(x) return x<1.2 and 1.05 or .5 end
local bank=sample(0,0,0)
assert(bank.DEEP_WATER and bank.SUPPORT and not bank.DROP_CLEAR,'release still above deep water')
local bx,bz=bank.SUPPORT[2],bank.SUPPORT[4]
assert(bx>=1.59 and bx<=1.64 and math.abs(bz)<.06,'bank must support the whole footprint')
c.bounds.center=V(bx,8,bz)
assert(sample(0,0,0,true).DROP_CLEAR,'verified bank')
blockBank=true
assert(not sample(0,0,0,true).DROP_CLEAR,'new obstacle at cached position')
blockBank=nil
water=function() return 2 end
local lake=sample(0,0,0)
for _=1,48 do
    assert(lake.DEEP_WATER and not lake.SUPPORT and not lake.DROP_CLEAR,'no bank nearby')
    lake=sample(0,0,0,true)
end
water=function(x) return x<3 and 1.2 or nil end
for _=1,10 do
    lake=sample(0,0,0,_>1)
    if lake.SUPPORT then break end
end
assert(lake.SUPPORT and lake.SUPPORT[2]>=3.39,'new token must invalidate old shore')
h.entity.data.OnMount=false
assert(not sample(4,0,0).DROP_CLEAR)
pin=nil
read(S,U,h,c.bounds.min,function() end)
assert(not KiboShoreSearch)
return 'ok: body height, scaling, footprint, cave roof, water, bank, token and cleanup'
