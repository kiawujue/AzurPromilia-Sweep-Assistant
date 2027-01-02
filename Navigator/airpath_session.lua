-- Installed with the existing reader. Input is a bounded list of numbers,
-- never executable route data. One outstanding query, at most one slice per tick.
do
    local key='KiboAirPath'
    local path=__PROFILE__..'airpath.request'
    local passage=__PROFILE__..'airpath.sweep'
    local pin=__PROFILE__..'airpath.pin'
    local running=__PROFILE__..'bg.active'
    -- Landing policy, not the engine's swim transition. Use half the
    -- current hero's scaled height, never the mount or a fixed metre value.
    local wadeRatio=.5
    local body,canDrop
    local function begin(world,tx,ty,tz,lift,radius,...)
        -- AIR_QUERY
    end
    -- FIXED_SWEEP
    -- NETWORK_MODULE
    local function start(data,live)
        local token,map,kind,coords=data:match('^(%x+) (%d+) (%u+) (.+)$')
        assert(token and #token==32 and tonumber(map)==world)
        if (kind=='NETWORK' or kind=='NETWORKZ') and not live then
            return nativeNetwork(world,coords,kind=='NETWORKZ')
        end
        local checking=kind=='SWEEP' or kind=='CROSS' or kind=='MEND' or kind=='STRIDE' or kind=='NOSE'
            or kind=='PADS' or kind=='PERCH' or kind=='BESIDE' or kind=='REJOIN' or kind=='ROUTES'
            or kind=='FINISH' or kind=='OPTIONS' or kind=='AHEAD' or kind=='GLIDE' or kind=='BOARD'
            or kind=='LAND' or kind=='HYBRID' or kind=='EXIT' or kind=='WALKTO' or kind=='SHORTCUT' or kind=='PREFIX'
        assert(live==checking)
        assert(checking or kind=='FLY' or kind=='WALK' or kind=='EDIT' or kind=='FIX' or kind=='GRAPH'
               or kind=='TRACE' or kind=='DOCK' or kind=='DROP' or kind=='DEPART' or kind=='HIKE'
               or kind=='PARK' or kind=='ESCAPE')
        local args={}
        for num in coords:gmatch('%S+') do
            local v=tonumber(num)
            assert(v and math.abs(v)<=10000)
            args[#args+1]=v
        end
        assert(#args>=7 and args[7]>=1 and args[7]<=6)
        local base=U.Vector3(args[1],args[2],args[3])
        local editing=kind=='EDIT' or kind=='FIX' or kind=='GRAPH' or checking
        if not editing and (player-base).magnitude>2 then return function() return 'ERR moved' end end
        local hike=kind=='HIKE' or kind=='ESCAPE'
        local options={walk=kind=='WALK' or hike,hike=hike,escape=kind=='ESCAPE',park=kind=='PARK',
                       rolling=kind=='FLY' or kind=='TRACE',graph=kind=='GRAPH',
                       dock=kind=='DOCK',drop=kind=='DROP',depart=kind=='DEPART'}
        if editing then options.base=base end
        local first=8
        if kind=='FIX' or kind=='TRACE' or checking then
            local flags,n=args[8],args[9]
            assert(flags%1==0 and flags>=0 and flags<=255 and n%1==0 and n>=0 and n<=511)
            options.systemPath=flags>=128 and kind=='FIX'
            flags=flags%128
            options.fromGround=flags%2==1
            options.toGround=flags%4>=2
            options.mountedOnly=flags%8>=4
            options.chestA=flags%32>=16
            options.chestB=flags%64>=32
            options.scanGround=flags>=64
            if checking then
                assert(args[8]==4 and n<=(kind=='ROUTES' and 126 or 96))
                options.sweep=kind
                if kind=='LAND' or kind=='HYBRID' then options.canDrop=canDrop end
                if kind=='HYBRID' or kind=='STRIDE' or kind=='WALKTO' or
                    ((kind=='GLIDE' or kind=='BOARD') and not h.entity.data.OnMount) then
                    local _,height=body()
                    if height then options.wadeDepth=height*wadeRatio end
                end
            end
            assert(flags<16 or options.mountedOnly)
            options.drawn={base}
            first=10+3*n
            assert(first<=#args+1)
            for i=10,first-1,3 do
                table.insert(options.drawn,U.Vector3(args[i],args[i+1],args[i+2]))
            end
            table.insert(options.drawn,U.Vector3(args[4],args[5],args[6]))
            if flags%16>=8 then
                assert(options.mountedOnly and first+5<=#args)
                options.pinA=U.Vector3(args[first],args[first+1],args[first+2])
                options.pinB=U.Vector3(args[first+3],args[first+4],args[first+5])
                first=first+6
            end
            if kind=='TRACE' then
                assert(flags==0)
                options.trace,options.drawn=options.drawn,nil
            end
        end
        assert((#args+1-first)%4==0)
        if #args>=first then
            options.zones={}
            for i=first,#args,4 do
                table.insert(options.zones,{x=args[i],z=args[i+1],top=args[i+2],r=args[i+3]})
            end
        end
        local lift=editing and options.fromGround~=false and 5.5 or 0
        return begin(world,args[4],args[5],args[6],lift,args[7],options)
    end
    local function advance(state)
        if state.result then return end
        local ok,result=pcall(state.job)
        if not ok or type(result)~='string' then result='ERR query' end
        if result=='WAIT' then return end
        if result:sub(1,4)=='ERR ' then
            result='ERR '..(result:match('^ERR ([%w_]+)') or 'query')
        end
        state.result=result:gsub('\n','|')
        state.job,state.advance=nil,nil
    end
    local function poll()
        local state=rawget(_G,key)
        -- Movement has a dedicated, bounded, read-only mailbox. It must
        -- never resume an editor request while the worker owns the inputs.
        local live=S.IO.File.Exists(passage)
        local file=live and passage or path
        if mode~='play' or not S.IO.File.Exists(file) or not live and S.IO.File.Exists(running) then
            if state then rawset(_G,key,nil) end
            return 'READY'
        end
        local data=S.IO.File.ReadAllText(file)
        if #data>32768 then return 'INVALID' end
        local token=data:match('^(%x+) ')
        if not token then return 'INVALID' end
        local map,kind,coords=data:match('^%x+ (%d+) (FIXED[ACWT]) (.+)$')
        if kind then
            if not live or #token~=32 or tonumber(map)~=world then return 'INVALID' end
            if not state or state.data~=data or state.world~=world or state.file~=file then
                state={data=data,world=world,file=file}
                rawset(_G,key,state)
            end
            if state.terminal then return token..' '..state.terminal end
            local ok,status=pcall(fixedPoll,state,kind,coords)
            if not ok then status='ERR fixed' end
            if state.fixed and state.fixed.mapLine and status:match('^MOVE ') then
                emit('MIXEDPATH',state.fixed.mapLine)
            end
            -- Between position samples advance only the pending graph /
            -- collision coroutine. Steering stays on fresh observations.
            local n=state.fixed
            if status=='WAIT' and n and n.job and not state.advance then
                local pending=n.job
                state.advance=function()
                    if rawget(_G,key)~=state or n.job~=pending or state.terminal
                            or not S.IO.File.Exists(passage) or S.IO.File.ReadAllText(passage)~=data then
                        state.advance=nil
                        return
                    end
                    local valid,reply=pcall(pending)
                    if valid and reply=='WAIT' then return end
                    state.advance,n.job=nil,nil
                    if not valid then state.terminal='ERR fixed'
                    elseif not n.path and n.join then state.terminal='ERR join'
                    elseif not n.path then state.terminal=(kind=='FIXEDA' or kind=='FIXEDC')
                            and 'ERR graph' or 'NO_WALK' end
                end
            elseif status~='WAIT' then state.advance=nil end
            if status~='WAIT' and status~='DISMOUNT' and not status:match('^MOVE ') then state.terminal=status end
            -- Piggyback the numeric polyline on the first few observations
            -- so a skipped frame cannot lose it. The worker commits on arrival.
            if n and n.sample and n.samples<5 and (status=='DISMOUNT' or status:match('^MOVE ')) then
                n.samples=n.samples+1
                status=status..' | '..n.sample
            end
            return token..' '..status
        end
        if not state or state.data~=data or state.world~=world or state.file~=file then
            state={data=data,world=world,file=file}
            rawset(_G,key,state)
            local ok,job=pcall(start,data,live)
            if ok then
                state.job=job
                -- Extra ticks run *only* the current collision coroutine.
                -- A cancelled or superseded token must never advance again.
                state.advance=function()
                    if rawget(_G,key)~=state or not S.IO.File.Exists(file)
                        or not live and (S.IO.File.Exists(running) or S.IO.File.Exists(passage))
                        or S.IO.File.ReadAllText(file)~=data then
                        state.advance=nil
                        return
                    end
                    advance(state)
                end
            else state.result='ERR request' end
        end
        advance(state)
        return token..' '..(state.result or 'WAIT')
    end
    -- Both water depth and dismount clearance use the hero, even while
    -- suspended under a large mount. Never use the riding envelope here.
    local shoreKey='KiboShoreSearch'
    local solidMask=1+512+1024+4096+16384+131072
    body=function()
        local c=h.entity.characterMovement.collider
        if not c or c.isTrigger or not c.enabled or c.bounds.size.y<.10 then return end
        local scale=c.transform.lossyScale
        local sx,sy,sz=math.abs(scale.x),math.abs(scale.y),math.abs(scale.z)
        local along,across=sy,math.max(sx,sz)
        if c.direction==0 then along,across=sx,math.max(sy,sz)
        elseif c.direction==2 then along,across=sz,math.max(sx,sy) end
        local r=c.radius*across
        local height=math.max(2*r,c.height*along)
        if r>=.05 and r<=3 and height<=6 then return r,height,c.bounds end
    end
    local function topHit(origin,length,mask,triggers)
        local hits=U.Physics.RaycastAll(origin,U.Vector3(0,-1,0),length,mask,triggers)
        local first
        for i=0,hits.Length-1 do
            local hit=hits[i]
            if not first or hit.point.y>first.point.y then first=hit end
        end
        return first
    end
    local function waterY(origin,bottom)
        -- Water may be a trigger. Restrict the ray to the solid surface:
        -- a pool under a bridge is not water on top of that bridge.
        local hit=topHit(origin,math.max(.01,origin.y-bottom+.025),16,U.QueryTriggerInteraction.Collide)
        return hit and hit.point.y
    end
    local function deep(y,floor,height)
        -- Unity reports single-precision Y, including on 200+ metre terrain.
        return y and (not floor or y-floor.y>height*wadeRatio+.00005)
    end
    local function footing(p,r,height)
        local V,ignore=U.Vector3,U.QueryTriggerInteraction.Ignore
        for i=0,7 do
            local a=i*math.pi*.25
            local dx,dz=math.cos(a)*r,math.sin(a)*r
            local probe=p+V(dx,.53,dz)
            local hit=topHit(probe,1.06,4097,ignore)
            if not hit or hit.normal.y<.60 or deep(waterY(p+V(dx,height,dz),hit.point.y),hit.point,height) then
                return false
            end
        end
        return true
    end
    local function dropColumn(floor,r,height,b,top)
        local V,P,ignore=U.Vector3,U.Physics,U.QueryTriggerInteraction.Ignore
        if not h.entity.data.OnMount then return end
        local x,z=top and top.x or b.center.x,top and top.z or b.center.z
        local sole=top and top.y or b.min.y
        local distance=math.sqrt((x-floor.x)^2+(z-floor.z)^2)
        if distance>4.5 or sole-floor.y>105 then return end
        local origin=V(x,sole+.22,z)
        local first=topHit(origin,math.max(.5,origin.y-floor.y+3.5),solidMask,ignore)
        if not first or first.normal.y<.60
            or math.abs(first.point.y-floor.y)>math.min(2.4,.3+distance*.85) then return end
        local foot=first.point
        local down=V(0,-1,0)
        if not P.Raycast(foot+V(0,.08,0),down,.16,4097,ignore) then return end
        -- A thin cave lid can be inside the slope tolerance. The release
        -- floor still has to lead continuously to the selected ground layer.
        if math.abs(foot.y-floor.y)>.24 then
            local n=math.max(1,math.ceil(distance/.38))
            local prev=foot.y
            for i=1,n do
                local t=i/n
                local p=V(x+(floor.x-x)*t,math.max(foot.y,floor.y)+.45,z+(floor.z-z)*t)
                local support=topHit(p,3.35,4097,ignore)
                if not support or support.normal.y<.60 or math.abs(support.point.y-prev)>.46 then return end
                prev=support.point.y
            end
            if math.abs(prev-floor.y)>.1 then return end
        end
        -- The radius can put the actual release over deeper water than
        -- the selected bank. Recheck here every frame, including T retries.
        local start=V(x,math.max(origin.y,foot.y+height),z)
        local surface=waterY(start,foot.y)
        if deep(surface,foot,height) then return end
        local low=foot+V(0,r+.10,0)
        local high=foot+V(0,height-r+.10,0)
        local rise=math.max(0,(top and top.y or math.max(player.y,b.min.y))-foot.y-.10)
        local up=V(0,1,0)
        if P.CheckCapsule(low,high+up*rise,r,solidMask,ignore) then return end
        if rise>.001 and (P.CapsuleCast(low,high,r,up,rise,solidMask,ignore)
            or P.CapsuleCast(low+up*rise,high+up*rise,r,down,rise,solidMask,ignore)) then return end
        return true
    end
    canDrop=function(floor,top)
        local r,height,b=body()
        return r and dropColumn(floor,r,height,b,top)
    end
    local function landing(x,z,surface,r,height)
        local V,ignore=U.Vector3,U.QueryTriggerInteraction.Ignore
        local start=V(x,surface+2.5,z)
        local hit=topHit(start,3.75,4097,ignore)
        if not hit or hit.normal.y<.65 then return end
        local p=hit.point
        if deep(waterY(start,p.y),p,height) then return end
        if U.Physics.CheckCapsule(p+V(0,r+.11,0),p+V(0,height-r+.11,0),r,solidMask,ignore) then return end
        -- Require supporting ground across the footprint, not a single
        -- pixel of a post, a vertical river bank or the edge of a cliff.
        if footing(p,r,height) then return p end
    end
    local function nearbyBank(row,x,z,surface,r,height)
        local state=rawget(_G,shoreKey)
        if not state or state.row~=row or math.abs(state.y-surface)>.10
            or math.abs(state.r-r)>.01 or math.abs(state.height-height)>.01 then
            state={row=row,y=surface,r=r,height=height,ring=1,index=0,bearing=math.atan(player.z-z,player.x-x)}
            rawset(_G,shoreKey,state)
        elseif state.bank then
            local p=landing(state.bank.x,state.bank.z,surface,r,height)
            if p then return p end
            state.bank,state.ring,state.index,state.best=nil,1,0,nil
        end
        -- Increasing distance, then the near side of the pool as a tie
        -- breaker. Bound each slice so a wide lake cannot stall the reader.
        local started=U.Time.realtimeSinceStartup
        for count=1,96 do
            if state.ring>32 then return end
            local d=state.ring<=16 and state.ring*.5 or state.ring-8
            local n=math.max(12,math.ceil(2*math.pi*d/.75))
            local k=state.index
            local a=state.bearing+math.ceil(k/2)*(k%2==0 and -1 or 1)*2*math.pi/n
            local dx,dz=math.cos(a),math.sin(a)
            local p=landing(x+dx*d,z+dz*d,surface,r,height)
            if p then
                -- Locate the first safe centre on this ray to within ~3 cm.
                local lo,hi=d-(d<=8 and .5 or 1),d
                for _=1,5 do
                    local mid=(lo+hi)/2
                    local q=landing(x+dx*mid,z+dz*mid,surface,r,height)
                    if q then hi,p=mid,q else lo=mid end
                end
                if not state.best or hi<state.best.distance then state.best={point=p,distance=hi} end
            end
            state.index=k+1
            if state.index==n then
                if state.best then
                    state.bank=state.best.point
                    return state.bank
                end
                state.ring,state.index=state.ring+1,0
            end
            if (p or count%8==0) and U.Time.realtimeSinceStartup-started>.0025 then return end
        end
    end
    -- Keep the pin independent of the flight coroutine. Only the support
    -- point moves to shore; the identity of the spawn never changes.
    local function support()
        if mode~='play' or not S.IO.File.Exists(pin) then
            if rawget(_G,shoreKey) then rawset(_G,shoreKey,nil) end
            return
        end
        local row=S.IO.File.ReadAllText(pin)
        if #row>150 then return end
        local token,map,x,y,z=row:match('^(%x+) (%d+) ([%d.%-]+) ([%d.%-]+) ([%d.%-]+)$')
        if not token or #token~=32 or tonumber(map)~=world then return end
        x,y,z=tonumber(x),tonumber(y),tonumber(z)
        if not x or not y or not z or math.abs(y)>10000
            or (x-player.x)^2+(z-player.z)^2>104^2 then return end
        local r,height,b=body()
        if not r then return end
        local V=U.Vector3
        local top=topHit(V(x,y+.45,z),96,4097,U.QueryTriggerInteraction.Ignore)
        local point=top and top.point
        -- Some spawn coordinates are below the surface. Start above it,
        -- but exclude an unrelated pool above a solid cave ceiling.
        local from=V(x,y+math.max(4,height),z)
        local surface=waterY(from,point and point.y or y-95.55)
        if surface and surface>y+.45 and topHit(V(x,surface+.025,z),surface-y-.425,
                4097,U.QueryTriggerInteraction.Ignore) then
            surface=waterY(V(x,y+.45,z),point and point.y or y-95.55)
        end
        if deep(surface,point,height) then
            emit('DEEP_WATER',token,surface,height*wadeRatio)
            point=nearbyBank(row,x,z,surface,r,height)
        elseif not top or top.normal.y<.60 then return end
        if not point or (point.x-player.x)^2+(point.z-player.z)^2>104^2 then return end
        emit('SUPPORT',token,point.x,point.y,point.z)
        if (player.x-point.x)^2+(player.z-point.z)^2<=6^2 and dropColumn(point,r,height,b) then
            emit('DROP_CLEAR',token)
        end
    end
    pcall(support)
    emit('SURFACE',1)
    local ok,s=pcall(poll)
    emit('AIRPATH',ok and s or 'UNAVAILABLE')
    emit('FOOT_SWEEP',1)
end
