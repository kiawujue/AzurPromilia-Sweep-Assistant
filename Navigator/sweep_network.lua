-- Read-only station preview. One independent Air query for every leg.
-- Nearby anchors also get a World query, regardless of the current mount.
local function nativeNetwork(world,coords,zoned)
    local V=U.Vector3
    local params,modes=coords:match('^(.-) | ([AWB]+)$')
    coords=params or coords
    local args={}
    for word in coords:gmatch('%S+') do
        local x=tonumber(word)
        assert(x and math.abs(x)<=10000)
        args[#args+1]=x
    end
    assert(#args>=7 and #args<=2800 and args[1]>0 and args[1]<=100)
    local pairs,zones,i={},{},2
    if zoned then
        local count=args[i]
        assert(count%1==0 and count>=0 and count<=64)
        i=i+1
        for j=1,count do
            zones[j]={x=args[i],z=args[i+1],top=args[i+2],r=args[i+3]}
            i=i+4
        end
    end
    while i<=#args do
        assert(#pairs<24 and i+5<=#args)
        local pair={V(args[i],args[i+1],args[i+2]),V(args[i+3],args[i+4],args[i+5]),via={}}
        pairs[#pairs+1]=pair
        i=i+6
        if zoned then
            local n=args[i]
            assert(n and n%1==0 and n>=0 and n<=64 and i+3*n<=#args)
            i=i+1
            for j=1,n do
                pair.via[j]=V(args[i],args[i+1],args[i+2])
                i=i+3
            end
        end
    end
    assert(#pairs>0 and (not modes or #modes==#pairs))
    local function encode(p)
        if not p or #p<2 then return '-' end
        local out={}
        for i,q in ipairs(p) do out[i]=string.format('%.3f %.3f %.3f',q.x,q.y,q.z) end
        return table.concat(out,' ')
    end
    local function plan(test,graph,_,_,_,protected,editAir)
        local rows={'NETWORK'}
        local function safe(path)
            if not path or #path<2 then return false end
            for j=2,#path do
                if protected(path[j-1],path[j]) then return false end
            end
            return true
        end
        local function solve(i)
            local a,b=pairs[i][1],pairs[i][2]
            local air,walk,best
            local mode=modes and modes:sub(i,i)
            local base=V(0,3.2,0)
            for _,height in ipairs({3.2,5.5,10,18}) do
                if mode=='W' then break end
                local up=V(0,height,0)
                local path=editAir(a+up,b+up,pairs[i].via)
                if path and #path>=2 then
                    local cost,detour=FlightLane.cost(path,a+base,b+base)
                    if not best or cost<best then air,best=path,cost end
                    if not detour then break end
                end
            end
            if mode~='A' and (b-a).magnitude<=args[1] then
                local path=graph(a,b,true,true)
                -- Warp markers can float above their true floor. Preserve the
                -- game's ground vertex, never attach a straight fake connector.
                local offset=path and path[1]-a
                if offset and safe(path) and offset.x^2+offset.z^2<=1.25^2 and math.abs(offset.y)<=3.2
                        and (path[#path]-b).magnitude<=1.25 then
                    walk=path
                end
            end
            rows[i+1]=encode(air)..'/'..encode(walk)
        end
        -- Throttle both submissions and callbacks. Jobs never share a result slot.
        local nextPair,jobs=1,{}
        while nextPair<=#pairs or #jobs>0 do
            while nextPair<=#pairs and #jobs<4 do
                local i=nextPair
                nextPair=nextPair+1
                jobs[#jobs+1]=coroutine.create(function() solve(i) end)
            end
            for i=#jobs,1,-1 do
                local ok,err=coroutine.resume(jobs[i])
                if not ok then error(err) end
                if coroutine.status(jobs[i])=='dead' then table.remove(jobs,i) end
            end
            if #jobs>0 or nextPair<=#pairs then coroutine.yield('WAIT') end
        end
        return table.concat(rows,'|')
    end
    local a,b=pairs[1][1],pairs[1][2]
    return begin(world,b.x,b.y,b.z,0,3.5,{fromGround=false,toGround=false,
        base=a,drawn={a,b},preview=plan,sweep='SWEEP',zones=zones})
end
