-- The standalone preview supplies a numeric header. The session also passes
-- options for short ground checks, local planning and protected areas.
local options=... or {}
local U=CS.UnityEngine
local V=U.Vector3
local P=U.Physics
local ignore=U.QueryTriggerInteraction.Ignore
-- Static scenery, water, world objects, air walls, terrain, brush, height limits.
local mask=1+16+512+1024+4096+16384+131072
local W=CS.Lens.Gameplay.Modules.Azur.AzurWorld
local E=CS.Lens.Gameplay.Modules.BigWorld.EntityManager
local function here()
    return E.ControllingHeroEntity.entity.data:GetPosition()
end
local start=here()
local goal=V(tx,ty+(options.toGround==false and 0 or 5.5),tz)
local base=options.base or start
local origin=base+V(0,lift,0)
local dockA,dockB=base,V(tx,ty,tz)
local walkA,walkB
local lowA,lowB
if W.Instance.CurWorldId~=world then return function() return 'ERR world' end end
local calls,firstCall=0,0
local tick
-- Keep the game responsive. Movement is waiting for this answer, whereas
-- the editor can afford more slices while the user works elsewhere.
local interactive=options.rolling or options.depart or options.walk or options.dock or options.drop or options.park
local slice=interactive and 0.0026 or 0.0018
local function budget()
    calls=calls+1
    if calls-firstCall>=192 or (calls%8==0 and U.Time.realtimeSinceStartup-tick>slice) then
        coroutine.yield('WAIT')
        firstCall=calls
    end
end
-- The tracking position is neither the rider's feet nor the centre of the
-- mount. Keep the actual occupant separate from the room needed to steer.
-- Refresh once per query so changing mounts never reuses the previous rig.
local flight,straight,approach,launch,walker,hover,graphRadius,mounted,minimumLift
-- The movement capsules already include world scale. A hanging rider and
-- mount have different axes and offsets. Keep their rounded ends separate.
local function ridingProfile(hero,ride,ref)
    local shapes={}
    local reach,foot=0,0
    local bodies={}
    local sole
    for _,entity in ipairs({hero,ride}) do
        local c=entity.characterMovement.collider
        -- Opening the map can disable both movement colliders. Their bounds
        -- then vanish, but the local capsule dimensions and pose stay valid.
        if not c or c.isTrigger or not c.gameObject.activeInHierarchy then return end
        local t=c.transform
        local s=t.lossyScale
        local x,y,z=math.abs(s.x),math.abs(s.y),math.abs(s.z)
        local axis,along,across=t.up,y,math.max(x,z)
        if c.direction==0 then axis,along,across=t.right,x,math.max(y,z)
        elseif c.direction==2 then axis,along,across=t.forward,z,math.max(x,y) end
        local r=c.radius*across
        local h=math.max(0,c.height*along*0.5-r)
        if r<0.05 or r>5 or h+r>6 then return end
        local center=t:TransformPoint(c.center)
        local y=center.y-math.abs(axis.y)*h-r
        if not sole or y<sole.y then sole=V(center.x,y,center.z) end
        bodies[#bodies+1]={center=center,axis=axis,h=h,r=r}
    end
    -- Chest waypoints describe the bottom of the combined physical rig.
    -- Rebase both capsules together before adding any clearance padding.
    if options.mountedOnly then ref=sole end
    for _,part in ipairs(bodies) do
        local axis,h,r=part.axis,part.h,part.r
        local d=part.center-ref
        local lo,hi=d-axis*h,d+axis*h
        if lo.y>hi.y then lo,hi=hi,lo end
        local offset=math.sqrt(math.max(lo.x^2+lo.z^2,hi.x^2+hi.z^2))
        local padding=0.12
        -- Idle animation moves the collider slightly relative to the tracked
        -- point. Round upright capsules outwards in height and use the same
        -- yaw samples regardless of which way the player faces this frame.
        local upright=(hi.x-lo.x)^2+(hi.z-lo.z)^2<=0.04^2
        if upright then
            offset=math.floor(offset*10+0.5)/10
            lo=V(offset,math.floor((lo.y-0.06)*4)/4,0)
            hi=V(offset,math.ceil((hi.y+0.06)*4)/4,0)
            -- At most 5 cm rounding plus 4 cm lean, including the centre.
            padding=0.18
        end
        -- Bound yaw without extending the bottom into the platform. First
        -- try a single conservative capsule, then resolve tight spots using
        -- overlapping positions around the axis of rotation.
        local body={lo=V(0,lo.y,0),hi=V(0,hi.y,0),r=r+padding+offset}
        if offset>0.08 then
            local n=math.min(32,math.max(8,math.ceil(math.pi*offset/0.09)))
            -- Cover the arc between adjacent orientations, including a
            -- horizontal or tilted capsule with off-axis endpoints.
            local margin=math.max(padding,2*offset*math.sin(math.pi/(2*n))+(upright and 0.09 or 0))
            body.r=r+margin+offset
            for i=1,n do
                local angle=2*math.pi*i/n
                local cs,sn=math.cos(angle),math.sin(angle)
                local function rotate(p)
                    return V(p.x*cs-p.z*sn,p.y,p.z*cs+p.x*sn)
                end
                body[i]={lo=rotate(lo),hi=rotate(hi),r=r+margin}
            end
        end
        reach=math.max(reach,body.r)
        foot=math.max(foot,(body[1] or body).r-lo.y)
        shapes[#shapes+1]=body
    end
    return {capsules=shapes,foot=foot},reach,foot
end

local function profile()
    local hero=E.ControllingHeroEntity.entity
    local ref=here()
    local function collider(entity)
        local c=entity.characterMovement.collider
        if not c.enabled or c.isTrigger then return end
        local b=c.bounds
        local d,e=b.center-ref,b.extents
        local r=math.max(e.x,e.z)+math.sqrt(d.x*d.x+d.z*d.z)
        if r>0.05 and e.y>0.05 then return {r,d.y-e.y,d.y+e.y} end
    end
    local function include(b,r,lo,hi)
        b[1]=math.max(b[1],r)
        b[2]=math.min(b[2],lo)
        b[3]=math.max(b[3],hi)
    end
    local function layer(r,lo,hi,round)
        -- A padded square at ankle height intersects ordinary slopes at
        -- its uphill corner. Sweep a round lower cap and keep a full box
        -- above it so poles, walls and low ceilings are still detected.
        local bottom=round and math.min(hi-0.1,lo+round) or lo
        local shape={offset=V(0,(hi+bottom)*0.5,0),half=V(r,(hi-bottom)*0.5,r)}
        if round then
            shape.cap=V(0,lo+r,0)
            shape.r=r
        end
        return shape
    end
    local ok,h=pcall(collider,hero)
    if not ok or not h then h={0.5,0,1.75} end
    walker={layer(h[1]+0.5,0.17,math.max(h[3],1.75)+0.15,0.75)}
    local ride
    if hero.data.OnMount and hero.data.mountPetEntity and hero.data.mountPetEntity:IsValid() then
        ride=hero.data.mountPetEntity.entity
    end
    mounted=ride~=nil
    local suspended=ride and ride.data and CS.System and CS.System.Convert.ToInt32(ride.data.mountStatus)==6
    if ride and (options.mountedOnly or options.drawn) then
        local ok,shape,reach,foot=pcall(ridingProfile,hero,ride,ref)
        if ok and shape then
            flight,straight,approach,launch=shape,shape,shape,shape
            hover,graphRadius,minimumLift=math.max(1.35,foot+0.15),reach,foot+0.35
            return
        end
    end
    local core={0,0,0}
    include(core,h[1],h[2],h[3])
    local hull,wing={0,math.huge,-math.huge},{0,math.huge,-math.huge}
    local physical,m=pcall(collider,ride)
    if physical and m then include(core,m[1],m[2],m[3]) end
    -- A hanging rider's rendered feet can lie below the hero collider.
    -- Rotating the eight local corners about the navigation axis gives a
    -- heading-independent reach even on a sharp turn or while braking.
    local function meshes(entity)
        local rig=entity.characterMovement.gameObject
        local parts=rig:GetComponentsInChildren(typeof(U.SkinnedMeshRenderer),false)
        for i=0,parts.Length-1 do
            local part=parts[i]
            if part.enabled and not string.find(string.lower(part.name),'shadow',1,true) then
                local b=part.bounds
                local d,e=b.center-ref,b.extents
                local r=math.sqrt((math.abs(d.x)+e.x)^2+(math.abs(d.z)+e.z)^2)
                local lo,hi=d.y-e.y,d.y+e.y
                if r>1.8 then
                    local q,M=part.localBounds,part.localToWorldMatrix
                    local c,t=q.center,q.extents
                    r=0
                    for x=-1,1,2 do for y=-1,1,2 do for z=-1,1,2 do
                        local p=M:MultiplyPoint3x4(c+V(x*t.x,y*t.y,z*t.z))-ref
                        r=math.max(r,math.sqrt(p.x*p.x+p.z*p.z))
                        lo,hi=math.min(lo,p.y),math.max(hi,p.y)
                    end end end
                end
                local band=r<=1.8 and core or (lo>=-0.1 and wing or hull)
                include(band,r,lo,hi)
            end
        end
    end
    local measured=false
    if ride then
        measured=pcall(meshes,ride)
        if not pcall(meshes,hero) then measured=false end
    end
    -- On foot, while streaming the rig, or on an older reader, estimate
    -- the flying pose from the measured suspended rider and spread wings.
    if suspended or not measured or not physical or not m or math.max(hull[1],wing[1])<1.8 then
        include(core,1.75,-2.55,1.75)
        include(hull,3.5,-1.0,2.65)
        include(wing,4.2,0.25,2.25)
    end
    flight,straight,approach,launch={},{},{},{}
    hover,graphRadius,minimumLift=1.35,radius,0
    for _,b in ipairs({core,hull,wing}) do
        if b[1]>0 then
            -- Round outwards and reserve a small amount for pose changes.
            local r=math.ceil(b[1]*4)*0.25+0.1
            local lo=math.floor(b[2]*4)*0.25-0.1
            local hi=math.ceil(b[3]*4)*0.25+0.1
            hover=math.max(hover,0.35-lo)
            -- The air graph accepts a single clearance value. Include the
            -- same steering drift and vertical reach as the mounted sweeps.
            -- Its output still needs local checks before it is marked clear.
            graphRadius=math.max(graphRadius,r+2.4,1.65-lo,hi+1.65)
            minimumLift=math.max(minimumLift,2.65-lo)
            -- Stationary unfolding and straight ascent have no horizontal
            -- steering drift. Still include the rider, hull and spread wings.
            -- Only round the estimated lower body before summoning.
            -- On a live mount retain the actual rig and its vertical sweep.
            local round=not mounted and b==core and 1.2 or nil
            launch[#launch+1]=layer(r+0.25,lo-0.15,hi+0.35,round)
            approach[#approach+1]=layer(r+0.9,lo-0.15,hi+0.9)
            -- A level throat between two open turns still needs every
            -- occupied layer, including a low passenger and wide wing tips.
            straight[#straight+1]=layer(r+1.2,lo-0.90,hi+1.65)
            flight[#flight+1]=layer(r+2.4,lo-1.65,hi+1.65)
            -- Without a live pair keep the conservative rider/mount boxes.
            -- Ground contacts still need the full lowest occupied layer.
            if options.mountedOnly then
                flight.foot=math.max(flight.foot or 0,1.65-lo)
            end
        end
    end
end
-- BoxCast alone misses initial overlaps. Cache only within this query and
-- only for a single shape. Never reuse a remote graph's clearance locally.
local function capsuleSweep(shape,a,b)
    local delta=b-a
    local length=delta.magnitude
    local function clearPart(part)
        budget()
        if P.CheckCapsule(a+part.lo,a+part.hi,part.r,mask,ignore) then return false end
        if length<0.0001 then return true end
        budget()
        return not P.CapsuleCast(a+part.lo,a+part.hi,part.r,delta.normalized,length,mask,ignore)
    end
    for _,body in ipairs(shape.capsules) do
        -- Unity casts can miss a shape already overlapping at the start.
        -- The broad capsule can overlap while the actual offset ones fit.
        if not clearPart(body) then
            if #body==0 then return false end
            for _,part in ipairs(body) do
                if not clearPart(part) then return false end
            end
        end
    end
    return true
end

local function fits(shape,p)
    if shape[p]~=nil then return shape[p] end
    if shape.capsules then
        shape[p]=capsuleSweep(shape,p,p)
        return shape[p]
    end
    for _,b in ipairs(shape) do
        budget()
        if P.CheckBox(p+b.offset,b.half,U.Quaternion.identity,mask,ignore) then
            shape[p]=false
            return false
        end
        if b.cap then
            budget()
            local c=p+b.cap
            if P.CheckCapsule(c,c,b.r,mask,ignore) then
                shape[p]=false
                return false
            end
        end
    end
    shape[p]=true
    return true
end
local function sweep(shape,a,b)
    if not fits(shape,a) or not fits(shape,b) then return false end
    if shape.capsules then return capsuleSweep(shape,a,b) end
    local d=b-a
    local length=d.magnitude
    if length<0.0001 then return true end
    local dir=d.normalized
    for _,box in ipairs(shape) do
        budget()
        if P.BoxCast(a+box.offset,box.half,dir,U.Quaternion.identity,length,mask,ignore) then return false end
        if box.cap then
            budget()
            if P.SphereCast(a+box.cap,box.r,dir,length,mask,ignore) then return false end
        end
    end
    return true
end
local function transit(shape,a,b)
    return sweep(shape,a,b) and sweep(shape,b,a)
end
-- A mount can be parked safely with a wall inside its *turning* circle.
-- No steering is allowed until the entire circle fits. For this one
-- vertical exit check the live capsules and oriented meshes in place.
local function verticalExit(a,b)
    if transit(launch,a,b) then return true end
    if not mounted or (a-here()).magnitude>0.25 or b.y<=a.y then return false end
    local hero=E.ControllingHeroEntity.entity
    local mount=hero.data.mountPetEntity.entity
    local up,down=V(0,1,0),V(0,-1,0)
    local height=b.y-a.y
    local offset=up*height
    -- A parked collider can be exactly tangent to the pad. Classify
    -- contacts by sweeping back from the checked top, never by ignoring
    -- the floor layer (which also contains cave ceilings and walls).
    local function supportOnly(cast,bottom,skin)
        budget()
        local ok,hits=pcall(cast)
        if not ok or not hits or hits.Length==0 then return false end
        for j=0,hits.Length-1 do
            local hit=hits[j]
            if hit.normal.y<0.75 or hit.distance<height-skin
                    or math.abs(hit.point.y-bottom)>0.06 then return false end
            budget()
            if not P.Raycast(hit.point+up*0.10,down,0.16,4097,ignore) then return false end
        end
        return true
    end
    local count=0
    for _,entity in ipairs({hero,mount}) do
        local movement=entity.characterMovement
        if not movement or not movement.collider or not movement.gameObject then return false end
        local bounds=movement.collider.bounds
        local e=bounds.extents
        local r=math.max(e.x,e.z)
        local h=up*math.max(0,e.y-r)
        local p,q=bounds.center-h,bounds.center+h
        budget()
        local contact=P.CheckCapsule(p,q,r,mask,ignore)
        budget()
        if contact or P.CapsuleCast(p+offset,q+offset,r,down,height,mask,ignore) then
            if not supportOnly(function()
                return P.CapsuleCastAll(p+offset,q+offset,r,down,height+0.02,mask,ignore)
            end,p.y-r,0.06) then return false end
            local shift=up*0.08
            budget()
            if P.CheckCapsule(p+shift,q+shift,r,mask,ignore) then return false end
            budget()
            if P.CapsuleCast(p+shift,q+shift,r,up,height-0.08,mask,ignore) then return false end
        else
            budget()
            if P.CapsuleCast(p,q,r,up,height,mask,ignore) then return false end
        end
        local parts=movement.gameObject:GetComponentsInChildren(typeof(U.SkinnedMeshRenderer),false)
        for i=0,parts.Length-1 do
            local part=parts[i]
            if part.enabled and not string.find(string.lower(part.name),'shadow',1,true) then
                local box,M=part.localBounds,part.localToWorldMatrix
                local c=M:MultiplyPoint3x4(box.center)
                local s,t=M.lossyScale,box.extents
                local half=V(t.x*math.abs(s.x)+0.2,t.y*math.abs(s.y)+0.12,t.z*math.abs(s.z)+0.2)
                local rot=M.rotation
                budget()
                local touching=P.CheckBox(c,half,rot,mask,ignore)
                budget()
                if touching or P.BoxCast(c+offset,half,down,rot,height,mask,ignore) then
                    local bounds=part.bounds
                    if not supportOnly(function()
                        return P.BoxCastAll(c+offset,half,down,rot,height+0.02,mask,ignore)
                    end,bounds.center.y-bounds.extents.y,0.18) then return false end
                    -- Includes the existing 12 cm mesh padding.
                    local shift=up*0.20
                    budget()
                    if P.CheckBox(c+shift,half,rot,mask,ignore) then return false end
                    budget()
                    if P.BoxCast(c+shift,half,up,rot,height-0.20,mask,ignore) then return false end
                else
                    budget()
                    if P.BoxCast(c,half,up,rot,height,mask,ignore) then return false end
                end
                if entity==mount and math.max(half.x,half.z)>1 then count=count+1 end
            end
        end
    end
    return count>0
end
-- Clip the segment below each protected cylinder's ceiling. Endpoints
-- alone cannot rule out crossing a boss arena on a sloped shortcut.
local function protected(a,b)
    if not options.zones then return false end
    local ax,ay,az,bx,by,bz=a.x,a.y,a.z,b.x,b.y,b.z
    local dx,dz=bx-ax,bz-az
    for _,z in ipairs(options.zones) do
        if math.min(ay,by)<z.top then
            local x,y=ax-z.x,az-z.z
            local t=math.min(1,math.max(0,-(x*dx+y*dz)/math.max(0.0001,dx*dx+dz*dz)))
            if ay>=z.top then t=math.max(t,(z.top-ay)/(by-ay))
            elseif by>=z.top then t=math.min(t,(z.top-ay)/(by-ay)) end
            if (x+t*dx)^2+(y+t*dz)^2<z.r^2 then return true end
        end
    end
    return false
end
local function clear(a,b,r,shape)
    budget()
    if r>=radius and flight.capsules then
        return not protected(a,b) and sweep(shape or flight,a,b)
    end
    return not protected(a,b) and not P.CheckCapsule(a,b,r,mask,ignore)
        and (r<radius or sweep(shape or flight,a,b))
end
local function near(a)
    return (a.x-start.x)^2+(a.z-start.z)^2<=110^2
end
local function loaded(a)
    budget()
    -- No solid terrain evidence, or near the streaming frontier: never mark clear.
    return near(a) and P.Raycast(flight.foot and a+V(0,0.16,0) or a,V(0,-1,0),200,4097,ignore)
end
local function streamed(p)
    budget()
    -- Some tiles stream out even inside the nominal radius. Probe from
    -- above the local terrain so a point dragged underground is still fixable.
    return near(p) and P.Raycast(V(p.x,math.max(p.y,start.y)+120,p.z),V(0,-1,0),480,4097,ignore)
end
local function verified(a,b,r,shape)
    if not clear(a,b,r,shape) then return false end
    if r>=radius and flight.capsules then return sweep(shape or flight,b,a) end
    local d=b-a
    if d.magnitude<=0.01 then return true end
    -- Check both directions for mesh faces that are solid on just one side.
    budget()
    if P.SphereCast(a,r,d.normalized,d.magnitude,mask,ignore) then return false end
    budget()
    return not P.SphereCast(b,r,(a-b).normalized,d.magnitude,mask,ignore)
        and (r<radius or sweep(shape or flight,b,a))
end
local function stableTurn(p)
    -- The tracking origin bobs even while parked. Use the same short
    -- vertical sweep when ranking a landing and when choosing the lift.
    return verified(p-V(0,0.18,0),p+V(0,0.10,0),radius)
end
local function coverage(a,b)
    local n=math.max(1,math.ceil((b-a).magnitude/4))
    for j=0,n do
        if not loaded(a+(b-a)*(j/n)) then return false end
    end
    return true
end
-- Probe the actual floor, not the Y of a map pin. A box on a slope or a
-- bridge can have another walkable layer directly underneath it.
local floorSamples={}
local function groundAt(p)
    if not near(p) then return end
    -- Adjacent ground edges share their endpoints and often their midpoint.
    -- Keep a separate height in the key for stacked caves and bridges.
    local key=string.format('%.4f/%.4f/%.4f',p.x,p.y,p.z)
    if floorSamples[key]~=nil then return floorSamples[key] end
    budget()
    local hits=P.RaycastAll(p+V(0,1.35,0),V(0,-1,0),2.7,4097,ignore)
    local best
    for i=0,hits.Length-1 do
        local hit=hits[i]
        -- Near a transfer platform, the top of a neighbouring step is
        -- sometimes in this ray too. Anchor to the character's actual level.
        if hit.normal.y>=0.65 and (not best or math.abs(hit.point.y-p.y)<math.abs(best.y-p.y)) then
            best=hit.point
        end
    end
    floorSamples[key]=best or false
    return best
end

-- Air coordinates refer to the tracking origin. A marker on a walkable
-- surface refers to the contact under the rig. Only convert a genuine
-- support point, never an arbitrary collision beside a wall or below ground.
local supports={}
local function ridingOrigin(p)
    if supports[p]~=nil then return supports[p] end
    if fits(flight,p) then return p end
    local floor=groundAt(p)
    if floor and p.y>=floor.y-0.015 and p.y<=floor.y+0.20 then
        local q=p+V(0,flight.foot+0.05,0)
        if fits(flight,q) and verified(p+V(0,0.08,0),q,0.055) then
            supports[p]=q
            return q
        end
    end
    supports[p]=false
    return false
end

local function markerClear(a,b,u,v)
    -- Sweep the displayed chord independently of the raised rider. Cast
    -- from both ends: a one-sided mesh may only be visible on the way out.
    if (b-a).magnitude<0.0001 then return true end
    local from=u~=a and a+V(0,0.016,0) or a
    local to=v~=b and b+V(0,0.016,0) or b
    budget()
    if P.Linecast(from,to,mask,ignore) then return false end
    budget()
    if P.Linecast(to,from,mask,ignore) then return false end
    local left=u~=a and a+V(0,0.08,0) or a
    local right=v~=b and b+V(0,0.08,0) or b
    return verified(left,right,0.055)
end

local function ridingChord(a,b)
    local u,v=ridingOrigin(a),ridingOrigin(b)
    return u and v and markerClear(a,b,u,v) and not protected(u,v) and transit(flight,u,v)
end

-- A ground coordinate is not a flying coordinate. Sample the floor layer
-- closest to the chest, then put the lowest capsule just above that layer.
-- Never use the top of a canopy as a shortcut to the lower level.
local function floorLayer(p)
    if not near(p) then return end
    budget()
    local hits=P.RaycastAll(p+V(0,5,0),V(0,-1,0),10,4097,ignore)
    local floor
    for i=0,hits.Length-1 do
        local h=hits[i]
        if h.normal.y>=0.65 and (not floor or math.abs(h.point.y-p.y)<math.abs(floor.y-p.y)) then
            floor=h.point
        end
    end
    return floor
end

local function floorLine(a,b)
    if not ridingChord(a,b) or not coverage(a,b) then return false end
    local steps=math.ceil((b-a).magnitude/0.75)
    for i=1,steps-1 do
        local p=a+(b-a)*(i/steps)
        local bottom=p-V(0,flight.foot,0)
        local floor=groundAt(bottom)
        if not floor or bottom.y-floor.y < -0.02 then return false end
    end
    return true
end

-- Clip only if the replacement chord is swept in both directions. Keep
-- the two ends of each section (including vertical shafts and shared gates).
local function compactLine(path,low)
    if #path<3 then return path end
    local result={path[1]}
    local i=1
    while i<#path do
        local j=math.min(i+24,#path)
        while j>i+1 do
            local a,b=path[i],path[j]
            if low then
                if floorLine(a,b) then break end
            elseif ridingChord(a,b) and coverage(a,b) then break end
            j=j-1
        end
        result[#result+1]=path[j]
        i=j
    end
    return result
end

-- Leave the usual clearance first. A low ceiling may only admit a
-- smaller gap above the floor. Keep both padded capsules unchanged.
local hoverGaps={0.32,0.62,0.94,1.20,0.06}
local function floorApproach(pin,previous)
    if not flight.capsules or not streamed(pin) then return end
    local step=options.scanGround and 1.25 or 1.75
    local n=math.ceil(10/step)
    local grid,stops={},{}
    local function sample(p,contact)
        local ground=floorLayer(p)
        if not ground then return end
        for _,gap in ipairs(hoverGaps) do
            local q=V(p.x,ground.y+flight.foot+gap,p.z)
            if (not contact or q.y>=pin.y and q.y-pin.y<=4.9)
                and fits(flight,q) and loaded(q) then return q end
        end
    end
    -- Reuse the exact last stop when scanning the opposite direction.
    local oldFloor=groundAt(previous-V(0,flight.foot,0))
    local layer=floorLayer(pin)
    if oldFloor and previous.y-oldFloor.y>=flight.foot and previous.y>=pin.y
        and (not layer or math.abs(oldFloor.y-layer.y)<=1.25)
        and previous.y-oldFloor.y<=flight.foot+1.21
        and previous.y-pin.y<=4.9 and fits(flight,previous)
        and (previous-pin).sqrMagnitude-(previous.y-pin.y)^2<=9.02 then
        stops[1]=previous
    end
    for _,r in ipairs({0,1.5,3}) do
        local count=r==0 and 1 or r==3 and 32 or 16
        for i=0,count-1 do
            local theta=i*2*math.pi/count
            local p=pin+V(r*math.cos(theta),0,r*math.sin(theta))
            local q=sample(p,true)
            if q then stops[#stops+1]=q end
        end
    end
    if #stops==0 then return end
    -- A clear vertical shaft in open country needs no sideways detour.
    -- Probe down as well as up for one-sided scenery over the interaction.
    local p=stops[1]
    local sky=p+V(0,16,0)
    local open=ridingChord(p,sky) and coverage(p,sky)
    for i=0,7 do
        if not open then break end
        local at=p+V(3*math.cos(i*math.pi/4),0,3*math.sin(i*math.pi/4))
        budget()
        if P.Linecast(at+V(0,16,0),at,mask,ignore) or P.Linecast(at,at+V(0,16,0),mask,ignore) then open=false end
    end
    if open and ridingChord(p,p+V(0,5.5,0)) then return {p} end
    -- Scan before searching. Use a deterministic grid at the pin so all
    -- incoming and outgoing legs can reuse the same low corridor.
    local cells={}
    for x=-n,n do
        grid[x]={}
        for z=-n,n do
            local d=step*math.sqrt(x*x+z*z)
            if d<=10.6 then
                local q=sample(pin+V(x*step,0,z*step))
                if q then
                    local cell={x=x,z=z,p=q,d=d}
                    grid[x][z]=cell
                    cells[#cells+1]=cell
                end
            end
        end
    end
    local queue={}
    for _,p in ipairs(stops) do
        for _,c in ipairs(cells) do
            if not c.prev and (c.p-p).magnitude<=step*2 and floorLine(p,c.p) then
                c.prev={p=p}
                queue[#queue+1]=c
            end
        end
        if #queue>0 then break end
    end
    local k=1
    while k<=#queue do
        local c=queue[k]
        k=k+1
        if c.d>=7.5 then
            local top=c.p+V(0,5.5,0)
            if ridingChord(c.p,top) and coverage(c.p,top) then
                local path={}
                while c do
                    if not path[1] or (c.p-path[1]).magnitude>0.02 then table.insert(path,1,c.p) end
                    c=c.prev
                end
                return compactLine(path,true)
            end
        end
        for x=c.x-1,c.x+1 do for z=c.z-1,c.z+1 do
            local q=grid[x] and grid[x][z]
            if q and not q.prev and floorLine(c.p,q.p) then
                q.prev=c
                queue[#queue+1]=q
            end
        end end
    end
end

-- Only a positive collision on the supplied geometry can disqualify a
-- saved route. An unloaded tile or an exhausted search proves nothing.
local function failedRepair(reason)
    if options.mountedOnly and options.drawn and flight.capsules then
        for i=2,#options.drawn do
            local a,b=options.drawn[i-1],options.drawn[i]
            if coverage(a,b) and not ridingChord(a,b) then return 'ERR collision' end
        end
    end
    return 'ERR '..reason
end
local function walkLine(a,b)
    local previous,first
    local up=V(0,0.85,0)
    local n=math.max(1,math.ceil((b-a).magnitude/1.15))
    for i=0,n do
        local point=groundAt(a+(b-a)*(i/n))
        if not point or not fits(walker,point) then return end
        if previous and (math.abs(previous.y-point.y)>0.62
               or not transit(walker,previous,point)
               or not verified(previous+up,point+up,0.55)) then return end
        first,previous=first or point,point
    end
    return first,previous
end
local function onFootDrop(top,floor)
    return top.y>=floor.y and top.y-floor.y<=12 and transit(walker,top,floor)
        and verified(floor+V(0,0.85,0),top+V(0,0.85,0),0.55)
end
local function park()
    if not mounted or not streamed(start) then return 'ERR moved' end
    -- Only the first solid surface below the live mount is eligible.
    -- A marker on another level must not choose the floor below a bridge.
    budget()
    local hits=P.RaycastAll(start,V(0,-1,0),12,mask,ignore)
    local high
    for i=0,hits.Length-1 do
        local hit=hits[i]
        if not high or hit.point.y>high.point.y then high=hit end
    end
    if not high or high.normal.y<0.65 then return 'ERR blocked' end
    local foot=high.point
    local floor=groundAt(foot)
    if not floor or (floor-foot).magnitude>0.2 or not onFootDrop(start,floor) then
        return 'ERR blocked'
    end
    return string.format('PARK %.5f',floor.y)
end
-- A chest or a group can be under solid foliage with no entry for a mount.
-- Search out from the pin along connected, walkable ground. Only a node
-- with room to turn above it and a clear vertical dismount is a candidate.
local function boardingRoom(floor,top)
    return top.y>=floor.y+hover+0.5 and onFootDrop(top,floor)
        and transit(launch,floor+V(0,hover+0.5,0),top)
end
local boardingHeights={5,5.5,6,6.5,7,7.5,8,8.5,9,9.5,10,10.5,11,11.5}
local function boardingHeight(floor)
    -- Do not require turning room while still parked beside the beacon.
    -- First sweep the actual vertical column, then certify the turn at
    -- the lowest clear height. Never skip a roof between test heights.
    for _,h in ipairs(boardingHeights) do
        local top=floor+V(0,h,0)
        if stableTurn(top) then
            if boardingRoom(floor,top) then return top end
            if h>=hover+0.5 then break end
        end
    end
end
local function straightExit(p,other,untilTime)
    -- A long overhang can make every step towards the destination look
    -- cheap, starving the only opening behind the pad. Give each heading
    -- a chance. A ray can discard a candidate but cannot approve a route.
    local began=calls
    local best,cost=nil,math.huge
    local up=V(0,1,0)
    local function consider(q)
        local d=(q-p).magnitude
        if d>35 or d+5+(q+up*5-other).magnitude>=cost then return end
        budget()
        if P.Raycast(q+up*0.85,up,4.15,mask,ignore) then return end
        local top=boardingHeight(q)
        if not top then return end
        local score=d+(top-q).magnitude+(top-other).magnitude
        if score>=cost then return end
        local first,last=walkLine(p,q)
        if first and (first-p).magnitude<0.2 and (last-q).magnitude<0.2 then
            best,cost=q,score
            return true
        end
    end
    local dirs={}
    for _,i in ipairs({0,4,2,6,1,5,3,7}) do
        local angle=i*math.pi/4
        dirs[#dirs+1]={v=V(math.cos(angle),0,math.sin(angle)),last=p}
    end
    for _,distance in ipairs({2,4,8,12,16,20,24,28,32,34}) do
        for _,dir in ipairs(dirs) do
            if calls-began>=2100 or U.Time.realtimeSinceStartup>=untilTime then return best end
            if dir.last then
                local q=groundAt(V(p.x,dir.last.y,p.z)+dir.v*distance)
                if q and consider(q) then
                    -- Move the boarding point back towards the pad only
                    -- when both the shorter walk and the ascent still fit.
                    local low,high=dir.last,q
                    for _=1,3 do
                        local m=groundAt((low+high)*0.5)
                        if not m then break end
                        if consider(m) then high=m else low=m end
                    end
                    dir.last=nil
                else
                    dir.last=q
                end
            end
        end
    end
    return best
end
-- A blocked step on the last few metres may still have a safe short
-- double jump. Check the rider alone after dismounting, including the
-- headroom between a low and high arc, in both directions. Require a
-- supporting floor throughout so a missing tile cannot become a jump.
local function stepAcross(a,b)
    if math.abs(a.y-b.y)>2.15 or not fits(walker,a) or not fits(walker,b) then return end
    local lo,hi=a,a
    for j=1,12 do
        local t=j/12
        local ground=a+(b-a)*t
        local h=4*t*(1-t)
        local left=ground+V(0,2.3*h,0)
        local right=ground+V(0,3.65*h,0)
        if not loaded(left) or not groundAt(ground) or protected(lo,left)
                or not transit(walker,lo,left) or not transit(walker,hi,right)
                or not transit(walker,left,right) then return end
        lo,hi=left,right
    end
    return (a+b)*0.5+V(0,3,0)
end

local function stepLanding(p,other,seen)
    local ordered={}
    for _,node in pairs(seen) do
        if node.g<=12 then ordered[#ordered+1]=node end
    end
    table.sort(ordered,function(a,b)
        if a.f~=b.f then return a.f<b.f end
        return a.key<b.key
    end)
    local best,cost=nil,math.huge
    local began=calls
    for _,node in ipairs(ordered) do
        for j=0,3 do
            for _,shift in ipairs({0,2,-2}) do
                if calls-began>9500 then return best,cost end
                local x,z=6,shift
                if j%2==1 then x,z=z,x end
                if j>=2 then x,z=-x,-z end
                local q=node.p+V(x,0,z)
                -- Sample either side of a shallow step where adjacent
                -- collision meshes can have two overlapping floor faces.
                local a=groundAt(q)
                if not a or not fits(walker,a) then a=groundAt(q+V(0,0.65,0)) end
                if a and fits(walker,a) and math.abs(a.y-node.p.y)<=0.85 then
                    for _,h in ipairs({5,6.5,7,8,10,11.5}) do
                        local top=a+V(0,h,0)
                        local total=node.g+math.sqrt(x*x+z*z+36)+h+(top-other).magnitude
                        if total>=cost then break end
                        if clear(top,top,radius) and loaded(top) and onFootDrop(top,a) then
                            local apex=stepAcross(a,node.p)
                            if apex then
                                best={point=top,tail={p=a,prev=node},apex=apex}
                                cost=total
                            end
                            break
                        end
                    end
                end
            end
        end
    end
    return best,cost
end
local function walkOut(p,other,alternative,departing,onFoot,fine)
    if not streamed(p) then return end
    local untilTime=U.Time.realtimeSinceStartup+4.5
    if onFoot then
        local finish=groundAt(other)
        if not finish or math.abs(finish.y-other.y)>=1.2 or not fits(walker,finish) then return end
    end
    local queue,seen={},{}
    local best,cost=nil,alternative and alternative+12 or math.huge
    local fallback,estimate=nil,math.huge
    local step=fine and 1 or 2
    local walkLimit=onFoot and math.min(60,(p-other).magnitude*1.3+4) or 35
    -- Every route via a boarding point must pay for at least five metres
    -- of vertical travel. Translate the target by the same amount to get
    -- a lower bound even on slopes. Otherwise a two-step exit can expand
    -- hundreds of nodes beyond the exit after a solution is already known.
    local extra=onFoot and 0 or 5
    local lower=other-V(0,extra,0)
    if onFoot then cost=walkLimit+0.001 end
    local function estimateCost(point,d)
        return d+extra+(point-lower).magnitude
    end
    local function push(x,z,point,d,prev)
        local key=x..','..z..','..math.floor(point.y+0.5)
        if seen[key] and seen[key].g<=d+0.01 then return end
        local f=estimateCost(point,d)
        if f>=cost then return end
        local node={key=key,x=x,z=z,p=point,g=d,f=f,prev=prev}
        local i=#queue+1
        while i>1 and queue[i-1].f<f do queue[i]=queue[i-1];i=i-1 end
        queue[i],seen[key]=node,node
    end
    local dirs={{1,0},{0,1},{-1,0},{0,-1},{1,1},{1,-1},{-1,1},{-1,-1},{0,0}}
    for _,dir in ipairs(dirs) do
        local x,z=dir[1],dir[2]
        local q=groundAt(p+V(x*step,0,z*step))
        if q and fits(walker,q) and math.abs(q.y-p.y)<1.2 and (not departing or walkLine(p,q)) then
            push(x,z,q,(q-p).magnitude)
        end
    end
    local expanded=0
    local began=calls
    -- A shaft can fit the entire mount straight down but leave no room
    -- to turn near the ground. Keep a full steering box at its mouth and
    -- check both directions of the vertical, stationary approach below.
    local function column(node)
        if not options.drawn or onFoot or departing or not node.prev then return end
        local p=node.p
        local low=p+V(0,math.max(7,hover+1),0)
        if not fits(approach,low) or not onFootDrop(low,p) then return end
        for _,h in ipairs({14,17,20,22,25,28}) do
            local top=p+V(0,h,0)
            local total=node.g+h+(top-other).magnitude
            if total>=cost then break end
            if clear(top,top,radius) and loaded(top) and stableTurn(top)
                and transit(approach,low,top) and coverage(low,top) and verified(low,top,0.75) then
                local entry={point=top,tail=node,lower=low}
                if verified(other,top,radius) and coverage(other,top) then
                    best,cost=entry,total
                elseif total<estimate then
                    fallback,estimate=entry,total
                end
                break
            end
        end
    end
    while #queue>0 and expanded<((alternative or onFoot) and 112 or 360) do
        -- A short walk is an optional fast path. Reserve time for the
        -- departure and the actual flight instead of exhausting it here.
        if onFoot and calls-began>1750 then break end
        if departing and (calls-began>2900 or U.Time.realtimeSinceStartup>=untilTime-1.4) then break end
        if (best or fallback) and calls-began>2200 then break end
        local node=table.remove(queue)
        if node.f>=cost then break end
        if seen[node.key]==node then
            expanded=expanded+1
            -- A single clear corner often opens a direct line to the other
            -- side of a trunk. Try the first few exits before gridding it all.
            if onFoot and ((node.p-other).magnitude<3.1 or
                    (expanded<=8 and node.g>0.2 and (node.p-other).magnitude<=18)) then
                local _,to=walkLine(node.p,other)
                if to and math.abs(to.y-other.y)<1.2 and node.g+(to-node.p).magnitude<=walkLimit then
                    best={point=to,tail={p=to,prev=node}}
                    break
                end
            end
            for _,h in ipairs(onFoot and {} or departing and {5,6.5,8,9.5,11.5} or {5,6.5,8,10,11.5}) do
                local top=node.p+V(0,h,0)
                local total=node.g+h+(top-other).magnitude
                if total>=cost then break end
                if clear(top,top,radius) and loaded(top) and onFootDrop(top,node.p)
                        and (not fine or (node.prev and boardingRoom(node.p,top) and stableTurn(top))) then
                    if departing then
                        if h>=hover+0.5 and transit(launch,node.p+V(0,hover+0.5,0),top) and stableTurn(top) then
                            best,cost={point=top,tail=node},total
                            break
                        end
                    elseif verified(other,top,radius) and coverage(other,top) then
                        best,cost={point=top,tail=node},total
                        break
                    end
                    if not departing and total<estimate then fallback,estimate={point=top,tail=node},total end
                end
            end
            if not onFoot and not departing and not fine and (not best or best.lower) then column(node) end
            for i=1,8 do
                local x,z=node.x+dirs[i][1],node.z+dirs[i][2]
                local q=V(p.x+x*step,node.p.y,p.z+z*step)
                local d=node.g+(q-node.p).magnitude
                local old=seen[x..','..z..','..math.floor(q.y+0.5)]
                -- The neighbour's actual floor can lie above or below q.
                -- Its projected horizontal distance is a safe lower bound.
                local minCost=d+extra+math.sqrt((q.x-lower.x)^2+(q.z-lower.z)^2)
                if minCost<cost and d<walkLimit and (not old or old.g>d+0.01) then
                    local _,to=walkLine(node.p,q)
                    if to and math.abs(to.y-node.p.y)<1.35 then
                        push(x,z,to,node.g+(to-node.p).magnitude,node)
                    end
                end
            end
        end
    end
    if not best and departing and not onFoot then
        local exit=straightExit(p,other,untilTime)
        if exit then return nil,nil,{exit} end
    end
    if not best then best,cost=fallback,math.huge end
    if not best and options.drawn and not onFoot and not departing and not alternative and not fine then
        best,cost=stepLanding(p,other,seen)
    end
    if not best then return end
    local walk,node={},best.tail
    if best.apex then
        walk[1],walk[2]=node.p,best.apex
        node=node.prev
    end
    while node do
        local nextNode=node.prev
        -- A walk out starts at p even when the first queued cell is 2 m
        -- away. Avoid a redundant brake there on a clear straight exit.
        if departing and nextNode and walkLine(p,node.p) then nextNode=nil end
        while nextNode and nextNode.prev and walkLine(node.p,nextNode.prev.p) do
            nextNode=nextNode.prev
        end
        walk[#walk+1]=node.p
        node=nextNode
    end
    walk.lower=best.lower
    local endPoint=walk[#walk]
    return best.point,V(endPoint.x,math.max(endPoint.y,p.y),endPoint.z),walk,cost
end
local function footPath(walk)
    local rows={'EXIT'}
    for i=#walk,1,-1 do
        local p=walk[i]
        rows[#rows+1]=string.format('%.5f,%.5f,%.5f',p.x,p.y,p.z)
    end
    return table.concat(rows,';')
end
-- Once a gap is encountered, shortcuts through that gap must not replace
-- known terrain. Keep the common (fully streamed) case inexpensive.
local avoidGaps=false
local function visible(a,b,r)
    if flight.foot and r>=radius then
        return ridingChord(a,b) and (not avoidGaps or coverage(a,b))
    end
    return clear(a,b,r) and (not avoidGaps or coverage(a,b))
end
local function graph(a,b,walking)
    -- Keep callbacks local. A late answer must not complete a later chord.
    local result,done
    local function found(list)
        if done then return end
        done=true
        if not list or list.Count<2 or list.Count>480 then return end
        if (list[0]-a).magnitude>4 or (list[list.Count-1]-b).magnitude>2 then return end
        result={a}
        for i=1,list.Count-2 do result[#result+1]=list[i] end
        result[#result+1]=b
    end
    local ok=pcall(function()
        local manager=CS.Lens.Gameplay.Modules.BigWorld.NavMeshManager
        local kind=walking and CS.PathFinder.GraphType.World or CS.PathFinder.GraphType.Air
        if walking and not CS.PathFinder.GraphType.World then done=true;return end
        manager.CalculatePath(a,b,found,function() done=true end,walking and 0.65 or graphRadius,1,kind)
    end)
    if not ok then return end
    local untilTime=U.Time.realtimeSinceStartup+(walking and 0.45 or 1.2)
    while not done and U.Time.realtimeSinceStartup<untilTime do coroutine.yield('WAIT') end
    done=true
    return result
end
-- The ground graph knows entrances that require moving away from the
-- destination. It can also return stale or partial routes. Use its corners
-- only after independently sweeping the full pedestrian path on this floor.
local function groundRoute(a,b,limit)
    if not streamed(a) or not streamed(b) then return end
    local left,right=groundAt(a),groundAt(b)
    if not left or not right or math.abs(left.y-a.y)>0.6 or math.abs(right.y-b.y)>1.2 then return end
    local raw=graph(left,right,true)
    if not raw or #raw>128 then return end
    local total=0
    for i=2,#raw do
        total=total+(raw[i]-raw[i-1]).magnitude
        if total>limit or not near(raw[i]) then return end
    end
    local route,point,i={},left,1
    total=0
    while i<#raw do
        local found
        for j=math.min(i+8,#raw),i+1,-1 do
            if (raw[j]-point).magnitude<=12 or j==i+1 then
                local _,q=walkLine(point,raw[j])
                if q and math.abs(q.y-raw[j].y)<0.65 then
                    total=total+(q-point).magnitude
                    if total>limit or #route>=32 then return end
                    route[#route+1]=q
                    point,i,found=q,j,true
                    break
                end
            end
        end
        if not found then return end
    end
    if #route==0 or (point-right).magnitude>0.2 then return end
    return route
end
local function footPreview()
    if options.mountedOnly then return end
    -- Never replace an edited bend with an unsolicited walk.
    local target=V(tx,ty,tz)
    if not options.drawn or #options.drawn~=2 or not options.fromGround or not options.toGround
            or (base-target).magnitude>105 then return end
    local route=groundRoute(base,target,125)
    if not route then return end
    local rows={'OK '..#route..' 0',string.format('%.5f %.5f %.5f START',base.x,base.y,base.z)}
    local prev=base
    for j,point in ipairs(route) do
        local n=math.max(1,math.ceil((point-prev).magnitude/2))
        for i=1,n do
            local p=groundAt(prev+(point-prev)*(i/n))
            if not p then return end
            -- Keep the actual map pin fixed even if the sampled floor is
            -- slightly below it. Movement uses the checked floor separately.
            if j==#route and i==n then p=target end
            rows[#rows+1]=string.format('%.5f %.5f %.5f CLEAR',p.x,p.y,p.z)
        end
        prev=point
    end
    return table.concat(rows,'\n')
end
local function provisional(path)
    if not path or #path>480 then return 'ERR no_path' end
    if options.drawn then
        if options.fromGround then table.insert(path,1,dockA) end
        if options.toGround then path[#path+1]=dockB end
    end
    if #path>480 then return 'ERR long' end
    local out={'OK '..#path..' 0'}
    for i,p in ipairs(path) do
        out[#out+1]=string.format('%.5f %.5f %.5f %s',p.x,p.y,p.z,i==1 and 'START' or 'UNKNOWN')
    end
    return table.concat(out,'\n')
end

-- Some catalogue pins are below the local surface or beside a trunk.
-- Find a supported contact first, then a clear vertical or slanted exit.
local anchors,stops={},{}
local function hoverAt(p)
    if anchors[p]~=nil then return anchors[p] end
    local foot=p+V(0,1.35,0)
    for step=0,6 do
        local q=p+V(0,hover+step*0.5,0)
        if not verified(foot,q,0.75) then break end
        if fits(approach,q) and loaded(q) then
            anchors[p]=q
            return q
        end
    end
    anchors[p]=false
end
local function transition(contact,q)
    if flight.foot then
        return ridingChord(contact,q) and coverage(contact,q)
    end
    local stable=hoverAt(contact)
    if not stable or (stable.y-contact.y>hover+0.51 and groundAt(contact))
       or q.y<stable.y or not verified(stable,q,0.75)
       or not verified(contact+V(0,1.35,0),q,0.75)
       or not transit(approach,stable,q) or not coverage(stable,q) then return false end
    if not options.rolling or options.trace then return true end
    -- The final steering command has the same inertia as flight. Keep the
    -- full swept envelope until input stops, even at a slanted landing.
    if stops[q] then return true end
    local limit=math.min(q.y,contact.y+12)
    local y=math.min(limit,math.max(stable.y,contact.y+minimumLift))
    while y>=stable.y do
        local brake=V(contact.x,y,contact.z)
        if not transit(approach,stable,brake) then break end
        if verified(brake,q,radius) and coverage(brake,q) then
            stops[q]=brake
            return true
        end
        if y>=limit then break end
        y=math.min(limit,y+0.5)
    end
    return false
end
local function verticalGate(p,supported)
    if not streamed(p) then return p+V(0,5.5,0),p end
    for _,dy in ipairs({0,0.5,1,1.5,2,3,4,5,6,7,8}) do
        -- Once the marker has a ground layer, an obstruction beside
        -- it cannot turn empty air over the next ledge into a landing.
        if supported and dy>0.5 then break end
        local contact=p+V(0,dy,0)
        local foot=contact+V(0,1.35,0)
        if loaded(foot) and clear(foot,foot,0.75) then
            if flight.foot then
                if not ridingOrigin(contact) then return end
            elseif not hoverAt(contact) then return end
            for _,h in ipairs({3.75,4,4.5,5,5.5,6,6.5,7,8,9,12,16,20,24,28}) do
                local q=contact+V(0,h,0)
                if clear(q,q,radius) and transition(contact,q) then return q,contact end
            end
            for _,r in ipairs({3,5,8}) do
                for _,h in ipairs({5,6.5,8,10}) do
                    for i=0,7 do
                        local q=contact+V(r*math.cos(i*math.pi/4),h,r*math.sin(i*math.pi/4))
                        if clear(q,q,radius) and loaded(q) and transition(contact,q) then return q,contact end
                    end
                end
            end
            -- Never move the contact through a roof just to reach open sky.
            return
        end
    end
end
-- A tight alcove may have no launch column on the level of the
-- interaction. Check a neighbouring ledge from a supported point near
-- the pin. Use only two-way columns and full arcs, also for the return.
local function ledgeGate(p,other)
    if not options.drawn or not other or not near(p) then return end
    local startCalls=calls
    local best,score=nil,math.huge
    for _,z in ipairs({0,1,-1,1.5,-1.5}) do
        for _,x in ipairs({0,-1.25,1.25,-1.5,1.5}) do
            local low=groundAt(p+V(x,0,z))
            if low and math.abs(low.y-p.y)<0.8 and fits(walker,low) then
                for j=0,7 do
                    if calls-startCalls>5200 then break end
                    local v=V(math.cos(j*math.pi/4),0,math.sin(j*math.pi/4))
                    local raised=groundAt(low+v*6.15+V(0,1.65,0))
                    if raised and raised.y>low.y+0.85 and raised.y<=low.y+2.15
                       and fits(walker,raised) then
                        local top=boardingHeight(raised)
                        if top then
                            local cost=(top-other).magnitude+(top-raised).magnitude+(p-low).magnitude
                            if cost<score then
                                local apex=stepAcross(raised,low)
                                if apex then
                                    best,score={top,low,{raised,apex,low}},cost
                                end
                            end
                        end
                    end
                end
            end
        end
    end
    if best then
        local low=best[2]
        local pin=V(low.x,math.max(low.y,p.y),low.z)
        anchors[pin]=best[1]
        return best[1],pin,best[3]
    end
end

-- A covered pin may not have a vertical column at all. Look for a short
-- mounted approach within interaction range. Both the stop and its incoming
-- line have to fit; the main search still checks the route to this gate.
local function sideGate(pin,other)
    local best,stop,cost=nil,nil,math.huge
    for _,r in ipairs({1.5,2.5,3}) do
        for i=0,15 do
            local angle=i*math.pi/8
            local side=V(math.cos(angle),0,math.sin(angle))
            for _,h in ipairs({3.5,4,4.5,3,2.5}) do
                local p=pin+side*r+V(0,h,0)
                if fits(flight,p) and loaded(p) then
                    for _,dir in ipairs({side,(other-p).normalized,V(0,1,0)}) do
                        local q=p+dir*1.5
                        local score=(other-q).magnitude+r
                        if score<cost and fits(flight,q) and ridingChord(p,q) and coverage(p,q) then
                            best,stop,cost=q,p,score
                        end
                    end
                end
            end
        end
    end
    return best,stop
end
local function gate(p,other,pin)
    if pin and (pin-p).magnitude>0.01 then
        -- Prefer the exact stop already used by the incoming route. Search
        -- around the original pin only when no safe line leaves that stop.
        if fits(flight,p) and loaded(p) then
            local best,cost=nil,math.huge
            for i=0,15 do
                local angle=i*math.pi/8
                local q=p+V(math.cos(angle)*1.5,0,math.sin(angle)*1.5)
                local d=(q-other).magnitude
                if d<cost and fits(flight,q) and ridingChord(p,q) and coverage(p,q) then
                    best,cost=q,d
                end
            end
            if best then return best,p end
        end
        if ridingOrigin(p) then
            local q,contact=verticalGate(p,groundAt(p))
            if q and (contact-p).magnitude<0.01 then return q,contact end
        end
        p=pin
    end
    local supported=options.drawn and groundAt(p)
    local q,contact=verticalGate(p,supported)
    if q then return q,contact end
    for _,r in ipairs({1.5,3}) do
        for i=0,7 do
            local candidate=p+V(r*math.cos(i*math.pi/4),0,r*math.sin(i*math.pi/4))
            q,contact=nil,nil
            if not supported or groundAt(candidate) then q,contact=verticalGate(candidate,supported) end
            if q and (q-p).magnitude<=16 then return q,contact end
        end
    end
    if options.mountedOnly then return sideGate(pin or p,other) end
    -- The pin may be tucked against a column. Land beside it only when
    -- there is also a clear, supported way in on foot, on the same floor.
    local best,landing,walk,score=nil,nil,nil,math.huge
    local fallback,estimate=nil,math.huge
    -- The live start may be below turning height. Estimate the first
    -- open level for comparing landings. solve() still checks the lift.
    if other and not fits(flight,other) then
        for step=1,22 do
            local trial=other+V(0,0.5*step,0)
            if stableTurn(trial) then other=trial;break end
        end
    end
    for i=0,15 do
        local dir=V(math.cos(i*math.pi/8),0,math.sin(i*math.pi/8))
        for _,r in ipairs({4.5,6,7.9,9.5,10.9}) do
            if r+5>=score then break end
            local foot=p+dir*math.max(1.5,r-7.9)
            local first,side=walkLine(foot,p+dir*r)
            if side then
                for _,h in ipairs({5,5.5,6.5,8,10,12}) do
                    local point=p+dir*r+V(0,h,0)
                    local cost=r+h+(other and (point-other).magnitude or 0)
                    if cost>=score then break end
                    if clear(point,point,radius) and loaded(point)
                       and verified(foot+V(0,1.35,0),point,0.75) then
                        if onFootDrop(point,side) then
                            anchors[foot]=point
                            if not other or verified(other,point,radius) and coverage(other,point) then
                                best,landing,walk,score=point,foot,{side,first},cost
                                break
                            end
                            if cost<estimate then fallback,estimate={point,foot,{side,first}},cost end
                        end
                    end
                end
            end
        end
    end
    if best then return best,landing,walk end
    if other then
        local point,anchor,path,cost=walkOut(p,other,fallback and estimate)
        if point and (not fallback or cost<math.huge) then
            anchors[anchor]=point
            return point,anchor,path
        end
    end
    if fallback then return fallback[1],fallback[2],fallback[3] end
    local top,pin,steps=ledgeGate(p,other)
    if top then return top,pin,steps end
    -- A two-metre grid can skip the only opening under a shelf. Require
    -- a reusable boarding column on this last, finer ground search.
    if options.drawn and other then
        local point,anchor,path=walkOut(p,other,nil,false,false,true)
        if point then
            anchors[anchor]=point
            return point,anchor,path
        end
    end
end

local function underRoof(p)
    -- A point dragged into a solid trunk has no valid starting side.
    -- Allow lateral relocation there and validate the two new edges.
    if not loaded(p) or not clear(p,p,0.1) then return false end
    budget()
    return P.Raycast(p,V(0,1,0),12,mask,ignore)
end
local function airChord(a,b)
    if flight.foot then return ridingChord(a,b) end
    if verified(a,b,radius) then return true end
    -- A turn-sized box can reject an otherwise traversable tunnel. Require
    -- open entry and exit runways and a single shallow chord between them.
    -- Do not relax the turning volume for a bend, a shaft or a takeoff.
    local d=b-a
    local n=d.magnitude
    if n<16 or n>64 or math.abs(d.y)>n*0.10 or not near(a) or not near(b)
        or not underRoof(a+d*0.5) then return false end
    local runway=d*(4/n)
    return stableTurn(a) and stableTurn(b)
        and verified(a,a+runway,radius) and verified(b-runway,b,radius)
        and verified(a,b,radius,straight) and coverage(a,b)
end
-- Check the actual editor samples before touching tangents. A swept capsule
-- catches thin fences between samples; a point-only height map cannot.
local function drawnClear(path)
    local last=path[1]
    for i=2,#path do
        local p=path[i]
        local from=options.fromGround and i==2
        local to=options.toGround and i==#path
        local a=from and not flight.foot and last+V(0,1.35,0) or last
        local b=to and not flight.foot and p+V(0,1.35,0) or p
        if not coverage(a,b) then return false end
        -- An air corridor needs two genuine gates. A single ground chord
        -- must not be approved by checking a lifted copy of the line.
        if flight.foot then
            if not ridingChord(a,b) then return false end
        elseif from and to then return false
        elseif from then
            if (p-last).magnitude>12 or not fits(flight,p) or not transition(last,p) then return false end
        elseif to then
            if (p-last).magnitude>12 or not fits(flight,last) or not transition(p,last) then return false end
        elseif not airChord(a,b) then return false end
        last=p
    end
    return true
end
local function lowerCorner(p)
    -- Never jump through a floor to reach the level below the passage.
    -- The whole flight volume, not just this ray, must fit at the new Y.
    for step=1,24 do
        local dy=step*0.5
        budget()
        if P.Raycast(p,V(0,-1,0),dy,mask,ignore) then break end
        local q=p-V(0,dy,0)
        if clear(q,q,radius+0.1) and loaded(q) then return q end
    end
end
local function relocate(p)
    if not streamed(p) then return p end
    local function vacant(q)
        return clear(q,q,radius+0.1) and loaded(q)
    end
    if vacant(p) or (flight.foot and ridingOrigin(p)) then return p end
    local roof=underRoof(p)
    if roof then
        local q=lowerCorner(p)
        if q then return q end
    end
    -- An edited free vertex may be inside a tree or under terrain. Prefer
    -- retaining XZ, then make the smallest feasible sideways correction.
    for _,d in ipairs({1,2,3,4,5,6,8,10,12,16}) do
        if not roof then
            for _,dy in ipairs({d,-d}) do
                local q=p+V(0,dy,0)
                if vacant(q) then return q end
            end
        end
        if d>=3 then
            for i=0,7 do
                local q=p+V(d*math.cos(i*math.pi/4),0,d*math.sin(i*math.pi/4))
                if vacant(q) and (not roof or verified(p,q,0.1)) then return q end
            end
        end
    end
    if roof then return end
    for d=20,160,4 do
        local q=p+V(0,d,0)
        if vacant(q) then return q end
    end
end

local function length(path)
    local total=0
    for i=2,#path do total=total+(path[i]-path[i-1]).magnitude end
    return total
end

-- A distant route has no local collision evidence yet. Compare actual 3D
-- distances including both vertical legs. The straight-line lower bound
-- lets us skip higher starts that cannot improve the best graph route.
local function bestGraph()
    local best,cost=nil,math.huge
    local direct=(dockB-dockA).magnitude
    local low,takeoff,landing
    local untilTime=U.Time.realtimeSinceStartup+13
    local function consider(h,k,offset)
        if U.Time.realtimeSinceStartup>=untilTime then return end
        local a,b=dockA+V(0,h,0),dockB+V(0,k,0)
        local mid=offset and (dockA+dockB)*0.5+V(0,offset,0)
        local bound=mid and (mid-a).magnitude+(b-mid).magnitude or (b-a).magnitude
        if bound+h+k>=cost-0.001 then return end
        local path=graph(a,mid or b)
        coroutine.yield('WAIT')
        if not path then return end
        if mid then
            if length(path)+(b-mid).magnitude+h+k>=cost-0.001 then return end
            local right=graph(mid,b)
            coroutine.yield('WAIT')
            if not right or #path+#right-1>478 then return end
            for i=2,#right do path[#path+1]=right[i] end
        end
        local score=length(path)+h+k
        if score<cost then best,cost,takeoff,landing=path,score,h,k end
    end
    for _,h in ipairs({4,5,5.5,8.5,13,18,25}) do
        if direct+2*h>=cost-0.001 then break end
        -- A distant tile has no floor probes. A start below the bottom of
        -- the swept rider would look cheaper but cannot take off on a flat tile.
        if h>=minimumLift then
            low=low or h
            consider(h,h)
        end
    end
    if not low then return end
    -- A high takeoff beside a cliff may require a low gate at the other
    -- end. Test both directions, charging each vertical leg separately.
    for _,h in ipairs({8.5,13,18,25}) do
        if h>low then
            consider(h,low)
            consider(low,h)
        end
    end
    -- Long climbs can exceed the graph's reach or produce a wide detour.
    -- Only join routes at the exact same 3D point. All chords are still
    -- provisional until the local collision geometry is streamed in.
    if direct>200 and cost>direct*1.08+2*low then
        local h,k=takeoff or low,landing or low
        local shift=math.min(36,direct*0.05)
        consider(h,k,0)
        consider(h,k,-shift)
        consider(h,k,shift)
    end
    return best
end

local function distantCurve(path)
    -- Remote scenery is not streamed. Ask the whole-world air graph about
    -- the curve in pieces and keep the exact handles if no detour is needed.
    if options.fromGround and options.toGround and not near(base) and not near(dockB)
        and length(path)<=(dockB-dockA).magnitude+0.001 then
        return provisional(bestGraph())
    end
    local result={origin}
    local step=math.max(1,math.ceil((#path-1)/10))
    local i,changed=1,false
    while i<#path do
        i=math.min(#path,i+step)
        local p=i==#path and goal or path[i]
        local part=(p-result[#result]).magnitude<0.02 and {p,p} or graph(result[#result],p)
        if not part then
            local whole=graph(origin,goal)
            if not whole then return 'ERR no_path' end
            return provisional(whole)
        end
        if #part>2 then changed=true end
        for j=2,#part do result[#result+1]=part[j] end
        if i<#path then coroutine.yield('WAIT') end
    end
    if not changed and lift==0 and options.toGround==false
        and (origin-base).magnitude<0.01 and (goal-path[#path]).magnitude<0.01 then
        return 'PENDING'
    end
    return provisional(result)
end

-- A section search cannot leave a dead end: its next plane is always ahead.
-- Search a true 3D grid here, with negative progress permitted on every axis.
-- The queue key is flown metres plus the Euclidean lower bound to the goal.
local directions={{1,0,0},{-1,0,0},{0,1,0},{0,-1,0},{0,0,1},{0,0,-1}}
local function cave(startPoint,endPoint,step,limit,bound)
    local heap,seen,cells={},{},{}
    local function push(node)
        local i=#heap+1
        while i>1 do
            local j=math.floor(i/2)
            if heap[j].f<=node.f then break end
            heap[i]=heap[j]
            i=j
        end
        heap[i]=node
        seen[node.key]=node
    end
    local function pop()
        local first,last=heap[1],table.remove(heap)
        if #heap>0 then
            local i=1
            while i*2<=#heap do
                local j=i*2
                if heap[j+1] and heap[j+1].f<heap[j].f then j=j+1 end
                if heap[j].f>=last.f then break end
                heap[i]=heap[j]
                i=j
            end
            heap[i]=last
        end
        return first
    end
    local function visit(node,dir)
        local x,y,z=node.x+dir[1],node.y+dir[2],node.z+dir[3]
        local key=x..','..y..','..z
        local old=seen[key]
        if old and old.closed then return end
        local q=cells[key]
        if q==false then return end
        if not q then
            -- A gap between a beam and a ledge can be narrower vertically
            -- than the horizontal grid. Sweep every connecting edge too.
            q=startPoint+V(x*step,y*2,z*step)
            if not near(q) or not clear(q,q,radius) then cells[key]=false;return end
            cells[key]=q
        end
        local h=(q-endPoint).magnitude
        local via=node
        local cost=node.g+(dir[2]==0 and step or 2)
        if node.prev then
            -- Theta*: skip a grid turn only after sweeping the whole chord.
            local shorter=node.prev.g+(q-node.prev.p).magnitude
            if shorter+0.001<cost and shorter+h<bound and (not old or shorter<old.g)
                and visible(node.prev.p,q,radius) then
                via,cost=node.prev,shorter
            end
        end
        if cost+h>=bound or (old and cost>=old.g-0.001) then return end
        if via==node and not visible(node.p,q,radius) then return end
        if not old and not loaded(q) then return end
        push({x=x,y=y,z=z,key=key,p=q,g=cost,f=cost+h,prev=via})
    end
    push({x=0,y=0,z=0,key='0,0,0',p=startPoint,g=0,f=(startPoint-endPoint).magnitude})
    local expanded=0
    while #heap>0 and expanded<limit do
        local node=pop()
        if node.f>=bound then break end
        if seen[node.key]==node then
            node.closed=true
            expanded=expanded+1
            if verified(node.p,endPoint,radius) and coverage(node.p,endPoint) then
                local route={endPoint}
                while node do
                    table.insert(route,1,node.p)
                    node=node.prev
                end
                return route
            end
            for _,dir in ipairs(directions) do visit(node,dir) end
        end
    end
end

-- Shortest ordered subsequence of visible knots. Unlike choosing the
-- farthest visible point this can retain a near turn to shorten a later one.
local function shortcuts(path)
    if #path<=2 then return path end
    local cost,prev={[1]=0},{}
    for j=2,#path do
        for i=math.max(1,j-24),j-1 do
            if cost[i] then
                local d=cost[i]+(path[j]-path[i]).magnitude
                if (not cost[j] or d<cost[j]) and airChord(path[i],path[j])
                    and (not avoidGaps or coverage(path[i],path[j])) then
                    cost[j],prev[j]=d,i
                end
            end
        end
    end
    if not cost[#path] then return end
    local i,out=#path,{}
    while i do table.insert(out,1,path[i]);i=prev[i] end
    return out
end

-- Move a bend toward its neighbours' chord. A bisection preserves the
-- collision-free side even at a concave corner. No smooth curve is assumed.
local function tighten(path)
    local result=shortcuts(path)
    if not result then return end
    for pass=1,2 do
        for k=2,#result-1 do
            local i=pass==1 and k or #result+1-k
            local a,p,b=result[i-1],result[i],result[i+1]
            local d=b-a
            local t=math.max(0,math.min(1,V.Dot(p-a,d)/math.max(0.0001,V.Dot(d,d))))
            local diff=a+d*t-p
            local lo,hi=0,1
            for j=1,6 do
                local u=(lo+hi)/2
                local q=p+diff*u
                if visible(a,q,radius+0.05) and visible(q,b,radius+0.05) then lo=u else hi=u end
            end
            local q=p+diff*lo
            if lo>0 and verified(a,q,radius) and verified(q,b,radius) then result[i]=q end
        end
    end
    return shortcuts(result)
end

-- Slide a takeoff/landing gate toward the next bend when its diagonal
-- clears terrain. The contact itself remains fixed. Include both lengths.
local function trimGate(contact,gatePoint,other)
    local stable=hoverAt(contact)
    if not stable or math.abs(stable.x-contact.x)+math.abs(stable.z-contact.z)>0.01 then return gatePoint end
    local best=gatePoint
    local score=(best-contact).magnitude+(other-best).magnitude
    local dir=V(other.x-contact.x,0,other.z-contact.z)
    local reach=math.min(6,dir.magnitude)
    if reach<0.1 then return best end
    dir=dir.normalized
    for _,h in ipairs({4.5,5,5.5,6.5,7,gatePoint.y-contact.y}) do
        for _,ratio in ipairs({1,0.75,0.5,0.25,0}) do
            local q=contact+dir*(ratio*reach)+V(0,h,0)
            local d=(q-contact).magnitude+(other-q).magnitude
            if d<score-0.005 and verified(q,other,radius) and transition(contact,q)
                and loaded(q) and (not avoidGaps or coverage(q,other)) then
                best,score=q,d
            end
        end
    end
    return best
end

local function shortest(raw,partial,origin,goal,repair)
    local best,bestCost=nil,math.huge
    local fallback,fallbackCost=nil,math.huge
    local bestAir=math.huge
    local fixedA=not repair and not lowA and options.drawn and options.fromGround
    local fixedB=not repair and not lowB and not partial and ((options.rolling and not options.trace) or (options.drawn and options.toGround))
    local function offer(path,refine)
        if not path or #path<2 or #path>160 then return false end
        if refine and #path>2 then path=tighten(path) end
        if not path then return false end
        local airLength=length(path)
        if not fixedA and not fixedB and airLength>=bestCost then return false end
        for i=2,#path do
            if not airChord(path[i-1],path[i]) then return false end
        end
        if fixedA and not walkA then path[1]=trimGate(dockA,path[1],path[2]) end
        if fixedB and not walkB then path[#path]=trimGate(dockB,path[#path],path[#path-1]) end
        local cost=length(path)
        if fixedA then cost=cost+(path[1]-dockA).magnitude end
        if fixedB then cost=cost+(path[#path]-dockB).magnitude end
        if cost<bestCost-0.001 then
            -- A straight chord can cross a hole in the streamed terrain.
            -- Do not discard a verified detour for a shorter unknown chord.
            for i=2,#path do
                if not coverage(path[i-1],path[i]) then
                    avoidGaps=true
                    if cost<fallbackCost then fallback,fallbackCost=path,cost end
                    return false
                end
            end
            best,bestCost,bestAir=path,cost,airLength
        end
        return true
    end
    local d=goal-origin
    local direct=d.magnitude
    if airChord(origin,goal) then
        if offer({origin,goal}) then return best end
        if not loaded(goal) then return fallback end
    end

    -- A known exit can lead away from the destination before turning back.
    -- Try its actual bends as well as the graph and the local grid.
    local function corners(path)
        offer(path,true)
        -- A single high point can catch the mount on the lip of a cave.
        -- Lower just the affected corners before trying whole-path shifts.
        -- offer rechecks both connecting sweeps and ranks by full length.
        local lowered={origin}
        local changed=false
        for i=2,#path-1 do
            local p=path[i]
            if not clear(p,p,radius) and underRoof(p) then
                local q=lowerCorner(p)
                if q then p,changed=q,true end
            end
            lowered[#lowered+1]=p
        end
        if changed then
            lowered[#lowered+1]=goal
            offer(lowered,true)
        end
    end
    local hint=not repair and not lowA and not lowB and (options.drawn or options.trace)
    if hint and not partial and #hint>2 and #hint<=48 then
        local path={origin}
        for i=2,#hint-1 do
            if (path[#path]-hint[i]).magnitude>0.05 and (goal-hint[i]).magnitude>0.05 then
                path[#path+1]=hint[i]
            end
        end
        path[#path+1]=goal
        corners(path)
        -- A wider pose may invalidate multiple turns in the same passage.
        -- Preserve its direction changes and compare nearby levels before
        -- asking a finite grid to rediscover a long underground detour.
        if not best and #path<=14 then
            for _,dy in ipairs({-2,2,-4,4,-6,6,8}) do
                local attempt={origin}
                for i=2,#path-1 do
                    local q=path[i]+V(0,dy,0)
                    if clear(q,q,radius) then attempt[#attempt+1]=q end
                end
                attempt[#attempt+1]=goal
                if #attempt>2 then offer(attempt,true) end
            end
        end
    end

    -- Compare the graph, raised/lowered graph and horizontal translations.
    -- A graph corner may skim a trunk, so each proposal is checked locally.
    local side=V.Cross(d,math.abs(d.normalized.y)>0.95 and V(1,0,0) or V(0,1,0)).normalized
    local up=math.abs(d.normalized.y)>0.95 and V.Cross(side,d).normalized or V(0,1,0)
    if raw and #raw>2 and #raw<=48 then
        corners(raw)
        for _,offset in ipairs({{0,2},{0,-2},{2,0},{-2,0},{0,4},{0,-4},{4,3},{-4,3},{0,7},{0,10}}) do
            local shift=up*offset[2]+side*offset[1]
            local path={origin}
            local ok=true
            for i=2,#raw do
                local p=i==#raw and goal or raw[i]+shift
                if not clear(path[#path],p,radius) then ok=false;break end
                path[#path+1]=p
            end
            if ok and length(path)<bestAir+4 then offer(path,true) end
        end
    end

    -- Locate the first and last obstruction along the original chord.
    -- Compare a single apex, two shoulders and a vertical climb in place.
    local function reach(startPoint,dir)
        local lo,hi=0,1
        for _=1,8 do
            local t=(lo+hi)/2
            if visible(startPoint,startPoint+dir*t,radius+0.03) then lo=t else hi=t end
        end
        return math.max(0,lo-0.002)
    end
    local u,v=reach(origin,d),1-reach(goal,d*(-1))
    local mid=(u+v)/2
    -- A long slope often meets a ledge near one end only. A short
    -- horizontal shelf above or below it is cheaper to find than gridding
    -- a whole hillside. The latter remains available for non-monotone caves.
    if direct>18 and math.abs(d.y)>3 then
        local function shelf(y)
            local first=math.min(u,0.18)
            local last=math.max(v,0.72)
            local p=origin+d*first
            local q=origin+d*last
            p,q=V(p.x,y,p.z),V(q.x,y,q.z)
            if (p-origin).magnitude+(q-p).magnitude+(goal-q).magnitude>=bestAir then return end
            if visible(origin,p,radius) and visible(q,goal,radius) and visible(p,q,radius) then
                offer({origin,p,q,goal},true)
            end
        end
        for _,offset in ipairs({0,2,4,6,9,13}) do
            shelf(math.min(origin.y,goal.y)-offset)
            shelf(math.max(origin.y,goal.y)+offset)
        end
    end
    local function detour(axis,first,last)
        local function attempt(r)
            local p=origin+d*first+axis*r
            local q=origin+d*last+axis*r
            local score=(p-origin).magnitude+(q-p).magnitude+(goal-q).magnitude
            if score>=bestAir+0.5 then return nil end
            if not visible(origin,p,radius) or not visible(q,goal,radius) then return false end
            if first==last then return {origin,p,goal} end
            if not visible(p,q,radius) then return false end
            return {origin,p,q,goal}
        end
        local lo=0
        for _,r in ipairs({1,2,3,4,5,6,7,8,9,10,11,12,14,16,19,22,26,32,40,50,64}) do
            local path=attempt(r)
            if path==nil then break end
            if path then
                local hi=r
                for _=1,5 do
                    local m=(lo+hi)/2
                    local shorter=attempt(m)
                    if shorter then path=shorter;hi=m else lo=m end
                end
                offer(path,true)
                break
            end
            lo=r
        end
    end
    for _,dir in ipairs({side,side*(-1),up,up*(-1),(side+up).normalized,(up-side).normalized,
                         (side-up).normalized,(side+up).normalized*(-1)}) do
        detour(dir,u,v)
        detour(dir,mid,mid)
        if dir==up then detour(dir,0,1) end
    end

    -- An indirect cave passage can start by flying away from the target.
    -- Try a finer grid from the far end if the first grid missed the opening.
    if near(goal) and loaded(goal) and (not best or not options.rolling and bestAir>direct*1.06) then
        local route=cave(origin,goal,best and 4 or 3,best and 120 or 960,bestAir)
        if route then offer(route,true) end
        if not best then
            route=cave(goal,origin,2.5,360,bestAir)
            if route then
                local reverse={}
                for i=#route,1,-1 do reverse[#reverse+1]=route[i] end
                offer(reverse,true)
            end
        end
    end
    return best or fallback
end

-- Keep usable turns on a long approach. A small obstruction near the end
-- should not consume the search budget on the entire loaded corridor.
local function repairChords(path)
    if not path or #path<3 or #path>160 then return end
    local anchors={origin}
    for i=2,#path-1 do
        local p=path[i]
        if (p-anchors[#anchors]).magnitude>0.02 and (p-goal).magnitude>0.02
            and fits(flight,p) and loaded(p) then anchors[#anchors+1]=p end
    end
    if #anchors==1 then return end
    anchors[#anchors+1]=goal
    local result,repairs={origin},0
    for i=2,#anchors do
        local a,b=anchors[i-1],anchors[i]
        if ridingChord(a,b) and coverage(a,b) then
            result[#result+1]=b
        else
            repairs=repairs+1
            if repairs>3 then return end
            local part=shortest(graph(a,b) or {a,b},false,a,b,true)
            if not part then return end
            for j=2,#part do
                if not coverage(part[j-1],part[j]) then return end
                result[#result+1]=part[j]
            end
        end
        if #result>160 then return end
    end
    return result
end

-- A chest can sit under a roof or on a narrow ledge. A clear descent
-- column alone does not prove that either horizontal approach is usable.
local function chestDock()
    local box=V(tx,ty,tz)
    local r=math.sqrt((start.x-tx)^2+(start.z-tz)^2)
    if r>15 or start.y<ty-1.2 then return 'ERR goal' end
    local up=V(0,1.15,0)
    local from=V(start.x,math.max(start.y,ty+1.15),start.z)
    local down=V(0,-1,0)
    local function floor(p)
        budget()
        return P.Raycast(p+V(0,0.85,0),down,1.7,4097,ignore)
    end
    local dx,dz=V(0.5,0,0),V(0,0,0.5)
    local function examine(p)
        if not (floor(p) and floor(p+dx) and floor(p-dx) and floor(p+dz) and floor(p-dz)) then return end
        local above=V(p.x,from.y,p.z)
        local foot=p+up
        -- The actual interaction is at the near face of the box.
        local step=box-p
        local target=foot+step*math.max(0,1-0.75/math.max(0.01,step.magnitude))
        if not verified(from,above,0.7) or not coverage(from,above)
           or not verified(above,foot,0.65) or not verified(foot,target,0.48) then return end
        if not floor((foot+target)*0.5-up) then return end
        if mounted then
            -- Reserve the full spread while moving to the pad, descending
            -- and turning toward the prompt. The floor is not the rider's
            -- tracking origin, even during the last forward press.
            local stable=p+V(0,hover,0)
            local entry=V(p.x,start.y,p.z)
            if not transit(approach,start,entry) or not transit(approach,entry,stable)
               or not transit(approach,stable,stable+(target-foot)) then return end
        elseif not transit(walker,start,p) or not transit(walker,p,target-up) then return end
        return verified(from,above,1) and verified(above,foot,1) and 1 or 0
    end
    local hereFloor=V(start.x,ty,start.z)
    local function walkIn()
        local nearFace=box+(hereFloor-box)*math.min(1,0.75/math.max(0.01,r))
        local floor=walkLine(hereFloor,nearFace)
        if not floor or math.abs(floor.y-ty)>1.2 then return end
        if not mounted and math.abs(start.y-floor.y)<0.6 then return 'OPEN' end
        if mounted and onFootDrop(start,floor) then return 'FOOT' end
    end
    if not mounted then return walkIn() or 'ERR blocked' end
    if (r<=3 and start.y-ty<=3.5 or r>=1.5 and r<=6.5 and start.y-ty>3.5)
       and examine(hereFloor) then return 'OPEN' end
    local rows={'EDGE'}
    for i=0,15 do
        local angle=i*math.pi/8
        for _,radius in ipairs({2.1,2.7}) do
            local x,z=radius*math.cos(angle),radius*math.sin(angle)
            local margin=examine(box+V(x,0,z))
            if margin then rows[#rows+1]=string.format('%.5f,%.5f,%d',x,z,margin) end
        end
    end
    return #rows>1 and table.concat(rows,';') or walkIn() or 'ERR blocked'
end

local function chestApproach(pin,previous)
    if not options.systemPath and not options.scanGround and not underRoof(pin+V(0,1,0))
        and fits(flight,previous) then return end
    return floorApproach(pin,previous)
end

local function checkedPath(path)
    local out={'OK '..#path..' 0'}
    local saved,shown
    for i,p in ipairs(path) do
        local function rounded(fmt)
            return V(tonumber(string.format(fmt,p.x)),tonumber(string.format(fmt,p.y)),
                     tonumber(string.format(fmt,p.z)))
        end
        -- The next FIX request and the preview both use millimetres.
        -- Store that checked coordinate so a reverse flight reuses it exactly.
        local v=rounded('%.3f')
        local q=options.mountedOnly and v or rounded('%.5f')
        if saved and not coverage(saved,q) then return nil,'unloaded' end
        if saved and (not ridingChord(saved,q) or
            (not options.mountedOnly and not ridingChord(shown,v))) then return nil,'changed' end
        saved,shown=q,v
        local fmt=options.mountedOnly and '%.3f %.3f %.3f %s' or '%.5f %.5f %.5f %s'
        out[#out+1]=string.format(fmt,q.x,q.y,q.z,i==1 and 'START' or 'CLEAR')
    end
    return table.concat(out,'\n')
end

-- Generated routes have no mandatory takeoff height. Search a visibility
-- graph in the loaded scene, with the actual contacts as the two endpoints.
-- Manually placed knots and TRACE requests never enter this search.
local function systemFlight()
    local function contact(p,fixed,low,chest,pin)
        if low then return low[1] end
        if not fixed then return p end
        if chest then
            -- A stale rider-centre coordinate can be several metres above
            -- the chest. Refuse a roof or an unsupported hover as a dock.
            local floor=floorLayer(pin or p)
            if not floor or math.abs(floor.y-(pin or p).y)>1.5 then return end
            for _,gap in ipairs(hoverGaps) do
                local q=floor+V(0,flight.foot+gap,0)
                if q.y>=(pin or p).y and fits(flight,q) and loaded(q) then return q end
            end
            return
        end
        if ridingOrigin(p) then return p end
        local _,q=gate(p,p==base and dockB or base,pin)
        return q
    end
    local a=contact(base,options.fromGround,lowA,options.chestA,options.pinA)
    local b=contact(dockB,options.toGround,lowB,options.chestB,options.pinB)
    if not a or not b or (b-a).magnitude<0.01 then return end
    local function snap(p)
        return V(tonumber(string.format('%.3f',p.x)),tonumber(string.format('%.3f',p.y)),
                 tonumber(string.format('%.3f',p.z)))
    end
    a,b=snap(a),snap(b)
    if not ridingOrigin(a) or not ridingOrigin(b) then return end
    local fixedA=options.chestA and not options.fromGround
    local fixedB=options.chestB and not options.toGround
    local function approachFits(i,j,p,q)
        if i==1 and fixedA or j==2 and fixedB then
            return (p.x-q.x)^2+(p.z-q.z)^2<=36 and math.abs(p.y-q.y)<=1.5
        end
        return true
    end
    if approachFits(1,2,a,b) and ridingChord(a,b) then return checkedPath({a,b}) end
    local nodes,seen={},{}
    local function add(p)
        p=snap(p)
        local key=string.format('%.3f %.3f %.3f',p.x,p.y,p.z)
        if seen[key] then return end
        seen[key]=true
        nodes[#nodes+1]=p
    end
    add(a)
    add(b)
    for _,line in ipairs({lowA or {},lowB or {}}) do
        for _,p in ipairs(line) do add(p) end
        if #line>0 then add(line[#line]+V(0,5.5,0)) end
    end
    local drawn=options.drawn
    for i=2,#drawn-1,math.max(1,math.ceil(#drawn/40)) do add(drawn[i]) end
    local delta=b-a
    local run=math.sqrt(delta.x^2+delta.z^2)
    local ahead=run>0.01 and V(delta.x/run,0,delta.z/run) or V(1,0,0)
    local side=V(-ahead.z,0,ahead.x)
    -- Sloped entrances, both shoulders, and a low lane following the
    -- nearest terrain layer. Shafts are candidates only where they fit.
    for _,sign in ipairs({1,-1}) do
        local p=sign==1 and a or b
        if sign==1 and fixedA or sign==-1 and fixedB then
            for i=0,7 do add(p+V(3*math.cos(i*math.pi/4),0,3*math.sin(i*math.pi/4))) end
        end
        for _,h in ipairs({2,5.5,10}) do
            add(p+V(0,h,0))
            add(p+ahead*(sign*math.min(h*1.8,run*.45))+V(0,h,0))
            -- The old 1.8:1 ramps are just below the camera's pitch
            -- threshold. Also try sustained 45 and 59 degree approaches.
            if h>=5.5 then
                for _,ratio in ipairs({1,0.60}) do
                    if h*ratio<run*.5 then
                        add(p+ahead*(sign*h*ratio)+V(0,h,0))
                    end
                end
            end
        end
    end
    local slices=math.max(2,math.min(8,math.ceil(delta.magnitude/12)))
    for i=1,slices-1 do
        local p=a+delta*(i/slices)
        for _,w in ipairs({0,-4,4,-10,10}) do
            local q=p+side*w
            add(q)
            add(q+V(0,6,0))
            local floor=floorLayer(q)
            if floor then add(floor+V(0,flight.foot+0.55,0)) end
        end
        add(p+V(0,14,0))
    end
    -- Lazy A* in seconds. At 32..62 degrees forward flight supplies both
    -- components at about 10 m/s. Allow for releasing W and settling into
    -- a shaft, or for trimming the part outside the camera's range.
    local cruise=10.1
    local function cost(p,q)
        local d=q-p
        local flat=math.sqrt(d.x*d.x+d.z*d.z)
        local rise=math.abs(d.y)
        local seconds=d.magnitude/cruise
        if flat<1 and rise>flat then return seconds+0.45 end
        local pitch=math.deg(math.atan(rise/math.max(0.01,flat)))
        if pitch>62 then
            local vertical=rise-flat*math.tan(math.rad(62))
            return seconds+0.45*math.min(1,vertical/4)
        end
        if pitch>=29 and d.magnitude>=8 then return seconds end
        return seconds+0.20*math.min(1,rise/3)
    end
    local dist,parent,closed,edges={[1]=0},{},{},{}
    local function expand(i)
        for j,q in ipairs(nodes) do
            if not closed[j] and approachFits(i,j,nodes[i],q) then
                local g=dist[i]+cost(nodes[i],q)+0.16
                -- The trim and shaft overheads are not lower bounds.
                edges[#edges+1]={i,j,g,g+(b-q).magnitude/cruise}
            end
        end
    end
    closed[1]=true
    expand(1)
    for attempt=1,480 do
        local best
        for k=#edges,1,-1 do
            if not closed[edges[k][2]] and (not best or edges[k][4]<edges[best][4]) then best=k end
        end
        if not best then return end
        local e=edges[best]
        edges[best]=edges[#edges]
        edges[#edges]=nil
        local i,j=e[1],e[2]
        local p,q=nodes[i],nodes[j]
        if ridingChord(p,q) and coverage(p,q) then
            parent[j],dist[j],closed[j]=i,e[3],true
            if j==2 then
                local path={}
                while j do
                    table.insert(path,1,nodes[j])
                    j=parent[j]
                end
                return checkedPath(path)
            end
            expand(j)
        end
    end
end

local function reduceDrawn()
    local path=options.drawn
    if not options.mountedOnly or not flight.capsules or #path<3 then return 'KEEP' end
    local first,last=options.fromGround and 2 or 1,options.toGround and #path-1 or #path
    if last-first<2 then return 'KEEP' end
    local mid={}
    for i=first,last do mid[#mid+1]=path[i] end
    local short=compactLine(mid,false)
    if #short==#mid then return 'KEEP' end
    if options.fromGround then table.insert(short,1,path[1]) end
    if options.toGround then short[#short+1]=path[#path] end
    return checkedPath(short) or 'KEEP'
end

local function solve()
    profile()
    if options.park then return park() end
    if options.depart then
        if mounted then return 'ERR moved' end
        local floor=groundAt(base)
        if not floor or math.abs(floor.y-base.y)>0.6 then return 'ERR floor' end
        if boardingHeight(floor) then return 'BOARD' end
        local _,_,walk=walkOut(floor,goal,nil,true)
        if not walk then return 'ERR no_exit' end
        return footPath(walk)
    end
    if options.drop then
        if not mounted or (start-dockB).magnitude>13 then return 'ERR moved' end
        local first=walkLine(V(start.x,ty,start.z),dockB)
        if not first or not onFootDrop(start,first) then return 'ERR blocked' end
        return 'LAND'
    end
    if options.dock then return chestDock() end
    if options.graph then return provisional(bestGraph()) end
    if options.walk then
        local a,b=walkLine(base,dockB)
        if a and math.abs(a.y-base.y)<0.6 and math.abs(b.y-ty)<1.2 then return 'WALK' end
        if options.hike and (base-dockB).magnitude<=105 then
            local length=(base-dockB).magnitude
            local route=groundRoute(base,dockB,options.escape and 125 or math.min(60,length*1.3+4))
            if route then
                local reversed={}
                for j=#route,1,-1 do reversed[#reversed+1]=route[j] end
                return footPath(reversed)
            end
            if length>44 then return 'RIDE' end
            local _,_,walk=walkOut(base,dockB,nil,true,true)
            if walk then return footPath(walk) end
        end
        return 'RIDE'
    end
    if options.trace then
        -- A saved edit is followed up to the next explicit knot. Keep all
        -- Bézier samples if that curve still clears the live scene.
        if drawnClear(options.trace) then return 'KEEP' end
        goal=relocate(goal)
        if not goal then return 'ERR goal' end
    elseif options.drawn then
        local distant=false
        for _,p in ipairs(options.drawn) do
            if not streamed(p) then distant=true;break end
        end
        if distant and options.mountedOnly then return 'ERR unloaded' end
        if options.mountedOnly and flight.capsules then
            if options.chestA and options.fromGround then lowA=chestApproach(options.pinA or base,base) end
            if options.chestB and options.toGround then lowB=chestApproach(options.pinB or dockB,dockB) end
        end
        if options.systemPath and flight.capsules and not distant then
            local result=systemFlight()
            if result then return result end
        end
        if options.mountedOnly and flight.capsules then
            if lowA and lowB and (lowA[1]-lowB[1]).magnitude<=22 and floorLine(lowA[1],lowB[1]) then
                local link=checkedPath({lowA[1],lowB[1]})
                if link then return link end
            end
        end
        if not lowA and not lowB and not distant and drawnClear(options.drawn) then return reduceDrawn() end
        if lowA then origin,dockA=lowA[#lowA]+V(0,5.5,0),lowA[1]
        elseif options.fromGround then origin,dockA,walkA=gate(base,goal,options.pinA) else origin=relocate(origin) end
        if not origin then return footPreview() or failedRepair('start') end
        if lowB then goal,dockB=lowB[#lowB]+V(0,5.5,0),lowB[1]
        elseif options.toGround then goal,dockB,walkB=gate(dockB,origin,options.pinB) else goal=relocate(goal) end
        if not goal then return footPreview() or failedRepair('goal') end
        if distant then return distantCurve(options.drawn) end
    elseif options.rolling and near(goal) then
        goal,dockB,walkB=gate(dockB,origin)
        if not goal then return 'ERR goal' end
    end
    -- A rider hovering over the floor often starts lower than the cruise
    -- radius. Verify the vertical exit separately before asking the graph.
    local foot=lift>0 and base+V(0,1.5,0) or base
    if (not clear(origin,origin,radius) and not (flight.foot and ridingOrigin(origin)))
        or (options.rolling and not stableTurn(origin)) then
        -- A small loss of altitude between two legs used to force the same
        -- four metre climb as taking off from the ground. Use the lowest
        -- clear departure, including when a low ceiling rules out that climb.
        if options.drawn or lift>0 then return 'ERR start' end
        local exit
        for step=1,options.rolling and 22 or 12 do
            local p=base+V(0,step*0.5,0)
            if not verified(foot,p,1.1) then break end
            -- Physics can report a clear stationary shape a few millimetres
            -- from a ledge even though *every* cast out of it hits the lip.
            if clear(p,p,radius) and loaded(p) and stableTurn(p) then
                if not exit then
                    -- Re-read an animated pose while parked. No movement or
                    -- reduced clearance on a negative result.
                    for attempt=1,6 do
                        if verticalExit(base,p) then exit=p;break end
                        if not mounted or (here()-base).magnitude>0.25 then break end
                        coroutine.yield('WAIT')
                    end
                    if not exit then break end
                end
                -- Stopping the ascent exactly when the wings can turn may
                -- still force a long detour past the lip of a nearby ledge.
                if not near(goal) or verified(p,goal,radius) then
                    if exit==p or verified(exit,p,radius) or verticalExit(base,p) then exit=p end
                    break
                end
            end
        end
        if not exit then return 'ERR start' end
        origin=exit
    end
    if not options.drawn and (not verified(foot,origin,1.1)
            or lift>0 and not transition(base,origin)) then return 'ERR start' end
    if not loaded(origin) then return 'ERR unloaded' end
    local remote=not near(goal)
    if not (remote and options.rolling) and
        ((not clear(goal,goal,radius) and not (flight.foot and ridingOrigin(goal)))
            or (not options.drawn and not options.rolling
            and not transition(dockB,goal))) then
        return 'ERR goal'
    end
    local target=goal
    local direct=airChord(origin,goal)
    local raw
    if not direct or remote then raw=graph(origin,goal) end
    if not raw then raw={origin,goal} end
    local count=#raw
    local partial=false
    if options.rolling and (remote or not loaded(goal)) then
        -- Only optimize as far as we can see. Keep the graph's first turns
        -- when the exit to a distant goal is in the opposite direction.
        local prefix={origin}
        local last=origin
        for i=2,#raw do
            local a,b=raw[i-1],raw[i]
            local n=math.max(1,math.ceil((b-a).magnitude/4))
            for j=1,n do
                local p=a+(b-a)*(j/n)
                if (p.x-start.x)^2+(p.z-start.z)^2>100^2 or not streamed(p) then
                    partial=true
                    break
                end
                if clear(p,p,radius) and loaded(p) then last=p end
            end
            if partial then break end
            prefix[#prefix+1]=b
        end
        if partial then
            if (last-origin).magnitude<1 then return 'ERR unloaded' end
            if (prefix[#prefix]-last).magnitude>0.01 then prefix[#prefix+1]=last end
            raw,goal=prefix,last
        end
    end
    local chain
    if options.mountedOnly and not direct and not lowA and not lowB then chain=repairChords(options.drawn) end
    if not chain then chain=shortest(raw,partial,origin,goal) end
    if not chain then return footPreview() or failedRepair('blocked') end
    if options.mountedOnly and flight.capsules then
        chain=compactLine(chain,false)
        if lowA then
            for i=#lowA,2,-1 do table.insert(chain,1,lowA[i]) end
        end
        if lowB then
            for i=#lowB,2,-1 do chain[#chain+1]=lowB[i] end
        end
    end
    -- Validate the same precision used by the saved route and its overlay.
    -- Rounding a tangent bend can move the adjoining line into a mesh.
    if options.drawn and flight.foot then
        if options.fromGround then table.insert(chain,1,dockA) end
        if options.toGround then chain[#chain+1]=dockB end
        if options.systemPath and not (options.chestA and not options.fromGround)
            and not (options.chestB and not options.toGround) then
            chain=compactLine(chain,false)
        end
        local result,reason=checkedPath(chain)
        if reason=='unloaded' then return 'ERR unloaded' end
        return result or failedRepair(reason)
    end
    local out={'OK '..count..' '..(direct and 0 or 1)}
    local function add(a,status)
        out[#out+1]=string.format('%.5f %.5f %.5f %s',a.x,a.y,a.z,status)
    end
    local function drawWalk(a,b,last)
        local steps=math.max(1,math.ceil((b-a).magnitude/6))
        for k=1,steps-1 do
            local q=a+(b-a)*(k/steps)
            add(groundAt(q) or q,'CLEAR')
        end
        add(b,last or 'CLEAR')
    end
    if options.drawn and options.fromGround then
        add(dockA,'START')
        if walkA then
            for j=#walkA-1,1,-1 do drawWalk(walkA[j+1],walkA[j],j==1 and 'BOARD') end
            if walkA.lower then add(walkA.lower,'CLEAR') end
        end
        add(chain[1],'CLEAR')
    else
        add(chain[1],'START')
    end
    for i=2,#chain do
        local a,b=chain[i-1],chain[i]
        if not airChord(a,b) then return 'ERR changed' end
        local ok=coverage(a,b)
        if not ok and options.mountedOnly then return 'ERR unloaded' end
        if not ok and options.rolling then
            local n=math.max(1,math.ceil((b-a).magnitude/4))
            local last=a
            for j=1,n do
                local q=a+(b-a)*(j/n)
                if not loaded(q) then break end
                last=q
            end
            if (last-a).magnitude>1 and verified(a,last,radius) then add(last,'CLEAR') end
            partial=true
            break
        end
        add(b,ok and 'CLEAR' or 'UNKNOWN')
    end
    if partial then add(target,'UNKNOWN') end
    if options.drawn and options.toGround then
        if walkB and #walkB>1 then
            -- Keep the transition to the validated ground corridor in the saved route.
            if walkB.lower then add(walkB.lower,'CLEAR') end
            add(walkB[1],'LAND')
            for j=2,#walkB do drawWalk(walkB[j-1],j==#walkB and dockB or walkB[j]) end
        else
            add(dockB,'CLEAR')
        end
    end
    if options.rolling and not options.trace and not partial and not remote then
        if walkB then
            for _,p in ipairs(walkB) do add(p,'GROUND') end
        else
            if not transition(dockB,chain[#chain]) then return 'ERR changed' end
            add(stops[chain[#chain]],'HOVER')
            add(dockB,'CONTACT')
        end
    end
    return table.concat(out,'\n')
end
local job=coroutine.create(solve)
return function()
    if W.Instance.CurWorldId~=world then return 'ERR world' end
    -- A stationary edit is independent of the rider. Track the streaming
    -- centre without ever changing its requested start, end or curve.
    if options.drawn then start=here()
    elseif not options.graph and (start-here()).magnitude>2 then return 'ERR moved' end
    tick=U.Time.realtimeSinceStartup
    local ok,s=coroutine.resume(job)
    if not ok then return 'ERR '..tostring(s) end
    return s
end
