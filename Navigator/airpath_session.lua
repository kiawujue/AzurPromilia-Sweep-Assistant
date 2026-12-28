-- Installed with the existing reader. Input is a bounded list of numbers,
-- never executable route data. One outstanding query, at most one slice per tick.
do
    local key='KiboAirPath'
    local path=__PROFILE__..'airpath.request'
    local running=__PROFILE__..'bg.active'
    local function begin(world,tx,ty,tz,lift,radius,...)
        -- AIR_QUERY
    end
    local function start(data)
        local token,map,kind,coords=data:match('^(%x+) (%d+) (%u+) (.+)$')
        assert(token and #token==32 and tonumber(map)==world)
        assert(kind=='FLY' or kind=='WALK' or kind=='EDIT' or kind=='FIX' or kind=='GRAPH'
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
        local editing=kind=='EDIT' or kind=='FIX' or kind=='GRAPH'
        if not editing and (player-base).magnitude>2 then return function() return 'ERR moved' end end
        local hike=kind=='HIKE' or kind=='ESCAPE'
        local options={walk=kind=='WALK' or hike,hike=hike,escape=kind=='ESCAPE',park=kind=='PARK',
                       rolling=kind=='FLY' or kind=='TRACE',graph=kind=='GRAPH',
                       dock=kind=='DOCK',drop=kind=='DROP',depart=kind=='DEPART'}
        if editing then options.base=base end
        local first=8
        if kind=='FIX' or kind=='TRACE' then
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
        if mode~='play' or not S.IO.File.Exists(path) or S.IO.File.Exists(running) then
            if state then rawset(_G,key,nil) end
            return 'READY'
        end
        local data=S.IO.File.ReadAllText(path)
        if #data>32768 then return 'INVALID' end
        local token=data:match('^(%x+) ')
        if not token then return 'INVALID' end
        if not state or state.data~=data or state.world~=world then
            state={data=data,world=world}
            rawset(_G,key,state)
            local ok,job=pcall(start,data)
            if ok then
                state.job=job
                -- Extra ticks run *only* the current collision coroutine.
                -- A cancelled or superseded token must never advance again.
                state.advance=function()
                    if rawget(_G,key)~=state or not S.IO.File.Exists(path) or S.IO.File.Exists(running)
                        or S.IO.File.ReadAllText(path)~=data then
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
    local ok,s=pcall(poll)
    emit('AIRPATH',ok and s or 'UNAVAILABLE')
end
