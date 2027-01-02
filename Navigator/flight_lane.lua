-- Signed foot-minus-route limits drive steering and the HUD. Tightening
-- tracking must preserve obstacle clearance above the mounted rider.
local FlightLane={radius=1,low=-1,high=1}
local clearanceBelow,clearanceAbove=1,3.5
-- A low Air graph may leave a plateau on the entrance side. Compare a
-- higher, fully checked route only for pronounced detours. Charge both
-- the ascent and descent even when evaluating a preview above the pins.
function FlightLane.cost(path,a,b)
    local function seconds(u,v)
        return math.sqrt(((v.x-u.x)^2+(v.z-u.z)^2)/121+(v.y-u.y)^2/36)
    end
    local cost=seconds(a,path[1])+seconds(path[#path],b)
    for i=2,#path do cost=cost+seconds(path[i-1],path[i]) end
    return cost,cost>seconds(a,b)*1.22+1
end
function FlightLane.bottom(radius,height)
    return radius==7 and height==10 and -2 or 0
end
function FlightLane.arrived(delta,radius,height)
    if not height then return delta.magnitude<=radius end
    return delta.y>=FlightLane.bottom(radius,height) and delta.y<=height and delta.x^2+delta.z^2<=radius^2
end
function FlightLane.clear(U,a,b,guard,finish,reach)
    if guard and guard(a,b) then return false end
    if finish and (b-finish).magnitude<.05 then
        if (b-a).magnitude<=reach then return true end
        b=b+(a-b).normalized*reach
    end
    local P,V=U.Physics,U.Vector3
    local r=FlightLane.radius
    local lo,hi=V(0,r-clearanceBelow,0),V(0,clearanceAbove-r,0)
    local ignore=U.QueryTriggerInteraction.Ignore
    local d=b-a
    -- Cast ignores existing overlaps. Test both caps at rest as well.
    if P.CheckCapsule(a+lo,a+hi,r,153105,ignore) then return false end
    if d.magnitude<.001 then return true end
    if P.CheckCapsule(b+lo,b+hi,r,153105,ignore) then return false end
    return not P.CapsuleCast(a+lo,a+hi,r,d.normalized,d.magnitude,153105,ignore)
        and not P.CapsuleCast(b+lo,b+hi,r,(a-b).normalized,d.magnitude,153105,ignore)
end

function FlightLane.repair(U,p,i,origin,pos,clear,exit,inReach,limit)
    local V=U.Vector3
    local a,total,hit,edge=origin,0
    for j=i,#p do
        local d=p[j]-a
        local len=d.magnitude
        local b=len>limit-total and a+d*((limit-total)/len) or p[j]
        if len>.01 and not clear(a,b) then
            hit,edge=total,j
            break
        end
        total=total+len
        if total>=limit then break end
        a=b
    end
    if not hit then return true end
    if edge==i and hit==0 and (a.x-p[i].x)^2+(a.z-p[i].z)^2<.0025 and p[i].y>a.y
            and not clear(a,a) and exit(a,p[i]) then
        local step=a+V(0,math.min(1.1,p[i].y-a.y),0)
        if clear(step,p[i]) then
            -- In flight keep the verified vertical exit until the feet clear
            -- the surface. Offline planning still checks all following legs.
            if i==#p or limit~=math.huge then return true end
            return FlightLane.repair(U,p,i+1,p[i],p[i],clear,exit,nil,limit)
        end
    end
    local function sample(distance)
        local requested=distance
        local prev=origin
        for j=i,#p do
            local delta=p[j]-prev
            local length=delta.magnitude
            if distance<=length then
                return prev+delta*(distance/math.max(.0001,length)),j,requested
            end
            distance=distance-length
            prev=p[j]
        end
        return p[#p],#p,requested-distance
    end
    local lo,hi=0,math.min(limit-hit,(p[edge]-a).magnitude)
    for _=1,12 do
        if hi-lo<.15 then break end
        local m=(lo+hi)*.5
        if clear(a,sample(hit+m)) then lo=m else hi=m end
    end
    hit=hit+lo
    local offset=pos-origin
    -- A low roof can pass under a rider already inside the allowed band.
    -- Only retain that offset when the entire translated approach is clear.
    if inReach and offset.y>.1 and inReach(offset) then
        local prev,length=pos,0
        local safe=true
        for j=i,#p do
            local d=p[j]+offset-prev
            local b=d.magnitude>48-length and prev+d.normalized*(48-length) or p[j]+offset
            if not clear(prev,b) then safe=false;break end
            length=length+d.magnitude
            if length>=48 then break end
            prev=b
        end
        if safe then return true end
    end
    -- Find a clear return strip beyond the first collision. Validate both
    -- ramps and the bypass itself for every proposed height and side.
    local outAt=math.max(0,hit-14)
    local depart,first=sample(outAt)
    if outAt<.5 then depart,first=pos,i end
    local before=sample(math.max(0,hit-3))
    local delta=p[edge]-a
    local side=V(delta.z,0,-delta.x)
    if side.magnitude<.01 then side=V(1,0,0) else side=side.normalized end
    -- The initial sphere may already be touching a roof or landing pad.
    -- Escape vertically only if the two actual bodies can rise in place.
    -- Check the full sphere again as soon as it clears the contact.
    local release
    if outAt<.5 and not clear(pos,pos) then
        local up=pos+V(0,1.1,0)
        if not clear(up,up) or not exit(pos,up) then return false end
        release,depart=up,up
        before=V(depart.x,math.max(depart.y,before.y),depart.z)
    end
    local best,cost
    for length=4,40,4 do
        local after,j=sample(hit+length)
        local back,k,rejoin=sample(hit+length+13)
        if clear(back,back) then
            local function offer(shift)
                local u,v=before+shift,after+shift
                -- Already above the roof: keep moving across its leading edge.
                if outAt<.5 and shift.y>0 and depart.y>u.y then
                    u=depart
                    v=V(v.x,math.max(v.y,depart.y),v.z)
                end
                -- Compare the complete flight, including the different lengths
                -- of original polyline remaining after each possible return.
                local distance=(depart-u).magnitude+(u-v).magnitude+(v-back).magnitude-rejoin
                if cost and distance>=cost then return end
                if clear(depart,u) and clear(u,v)
                        and clear(v,back) then
                    best,cost={u,v,back,k},distance
                end
            end
            for _,r in ipairs({1.3,2.5,4,6,8,10,13,17,22}) do
                offer(V(0,r,0))
                offer(V(0,-r,0))
                offer(side*r)
                offer(side*(-r))
            end
        end
        if j==#p and (after-p[j]).magnitude<.03 then break end
    end
    if not best then return false end
    local replacement={}
    for j=1,first-1 do replacement[j]=p[j] end
    local function append(q)
        if (q-replacement[#replacement]).magnitude>.03 then replacement[#replacement+1]=q end
    end
    if outAt<.5 then append(pos) end
    local nextIndex=outAt<.5 and #replacement+1 or i
    if release or outAt>=.5 then append(depart) end
    for j=1,3 do append(best[j]) end
    for j=best[4],#p do append(p[j]) end
    for j=1,math.max(#replacement,#p) do p[j]=replacement[j] end
    return true,math.min(nextIndex,#p)
end

function FlightLane.plan(U,path,guard,finish,reach,exit,budget)
    local function clear(a,b)
        budget()
        return FlightLane.clear(U,a,b,guard,finish,reach)
    end
    local index=2
    -- Recheck every join after a splice. The cap bounds pathological
    -- geometry and never returns a route with a known obstruction.
    for pass=1,13 do
        local p=path[index-1]
        local ok,changed=FlightLane.repair(U,path,index,p,p,clear,exit,nil,math.huge)
        if not ok then return end
        if not changed then return path,pass>1 end
        if #path>480 then return end
        if index==2 and not clear(p,p) then index=3 end
        if index>#path then return end
    end
end
