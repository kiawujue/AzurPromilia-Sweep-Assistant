local M = {}
local elapsed, seq = 1, 0
local GROUP_PARTS, SLOT_PARTS = 4, 8
local playWorld, cachedNodes, cachedGroups, groups, slots
local playTime, nextNodes, nextSlots, lastWarning = 0, 0, {}, -100
local source = require('reader')
local feeds = azml and require('feeds')
local pendingPath=false
local netState
local function environment(g)
    local manager = assert(g.find('Lens.Gameplay.Managers','LuaShitManager'))
    local player = assert(g.invoke(manager,'get_PlayerManager',{}))
    return assert(g.get(player,'luaEnv'))
end
local function pathSlice(g)
    local code="local s=rawget(_G,'KiboAirPath'); if s and s.advance then s.advance() end"
    g.invoke(environment(g),'DoString',{'System.String','System.String','XLua.LuaTable'},
             code,'@AzurLua/kibo.navigator.path',nil)
end
local function read(ctx, refresh, scan, groupPart, slotPart)
    local g = ctx.game
    local env = environment(g)
    local args = 'local refresh,scan,groupPart,groupParts,slotPart,slotParts='..
        tostring(refresh)..','..tostring(scan)..','..groupPart..','..GROUP_PARTS..','..
        slotPart..','..SLOT_PARTS..'\n'
    local result = assert(g.invoke(env, 'DoString', {'System.String','System.String','XLua.LuaTable'}, args..source, '@AzurLua/kibo.navigator', nil))
    local it = assert(g.invoke(result,'GetEnumerator',{}))
    assert(g.invoke(it,'MoveNext',{}))
    return assert(g.invoke(it,'get_Current',{}))
end
local function reset(world)
    playWorld,playTime=world,0
    cachedNodes,cachedGroups,groups,slots=nil,nil,nil,nil
    nextNodes=0
end

-- Only a complete, consecutive set of slices from one world may be published.
local function groupRows(s,world,part)
    local first,start,w,n=s:find('\nPART\t(%d+)\t(%d+)\n')
    if not first then groups=nil; return s end
    local stop,last,tail,count=s:find('GROUPS\t(%d+)\t(%d+)\n',start+1)
    if not stop then groups=nil; return nil end
    if part==1 then groups={total=0,started=seq} end
    if groups and part==#groups+1 and tonumber(n)==part and w==world and tail==world then
        groups[part]=s:sub(start+1,stop-1)
        groups.total=groups.total+tonumber(count)
        if part==GROUP_PARTS then
            if groups.total>0 then
                cachedGroups=table.concat(groups)..'GROUPS\t'..world..'\t'..
                    groups.total..'\t'..groups.started..'\n'
            end
            groups=nil
        end
    else
        groups=nil
    end
    return s:sub(1,first)..s:sub(last+1)
end

local function slotRows(ctx,s,world,part)
    local first,start,w,n,count=s:find('\nSLOTS\t(%d+)\t(%d+)\t(%d+)\t')
    if not first then slots=nil; nextSlots[world]=seq+40; return s end
    local stop,last=s:find('\tENDPOS\n',start+1,true)
    if not stop then slots=nil; return nil end
    if part==1 then slots={total=0} end
    if slots and part==#slots+1 and tonumber(n)==part and w==world then
        slots[part]=s:sub(start+1,stop-1)
        slots.total=slots.total+tonumber(count)
        if part==SLOT_PARTS then
            local rows={}
            for _,chunk in ipairs(slots) do
                if chunk~='' then rows[#rows+1]=chunk end
            end
            local ok=slots.total>0 and pcall(ctx.write_state,'slots'..world..'.txt',
                world..'\t'..slots.total..'\n'..table.concat(rows,'\n'))
            nextSlots[world]=seq+(ok and 1200 or 40)
            slots=nil
        end
    else
        slots=nil
    end
    return s:sub(1,first)..s:sub(last+1)
end
function M.on_tick(ctx, dt)
    if feeds then
        local ok,err=pcall(feeds.tick,ctx,dt,environment)
        if not ok and ctx.log then ctx.log('会话采样失败 '..tostring(err)) end
    end
    elapsed = elapsed + dt
    if playWorld then playTime=playTime+dt end
    if elapsed < 0.1 then
        -- The reader runs at most ten times a second. Collision work has
        -- its own per-frame budget and needs no additional entity scans.
        if pendingPath and ctx.world_ready() then pcall(pathSlice,ctx.game) end
        return
    end
    pendingPath=false
    elapsed = 0
    seq = seq + 1
    if not ctx.world_ready() then
        reset(nil)
        pcall(ctx.write_state,'nav.txt','WAIT')
        return
    end
    -- Steady state: groups on phases 9,10,0,1, monsters on 2,5,8,11.
    -- Use idle polls for transfer pins and static positions. At entry start a
    -- group scan immediately and sample again while initial data is loading.
    local phase=seq%12
    local scan=seq%3==2
    if phase==9 then groups=nil end -- Always start a fresh regular cycle.
    local groupPart=0
    local entering=not cachedGroups and playTime<0.5
    local extra=phase==3 and (not cachedGroups or (cachedNodes and playTime<4))
    if not scan and (groups or entering or phase==9 or extra) then
        groupPart=groups and #groups+1 or 1
    end
    local idle=groupPart==0 and not scan and playWorld~=nil
    local refresh=idle and seq>=nextNodes
    local slotPart=idle and not refresh and seq>=(nextSlots[playWorld] or 0)
        and (slots and #slots+1 or 1) or 0
    local ok,s = pcall(read,ctx,refresh,scan,groupPart,slotPart)
    if ok and type(s)=='string' then
        if s:find('\nNETCHECK\n',1,true) then
            local nextState=s:find('\nNETWAIT\n',1,true) and 'WAIT' or 'CLEAR'
            if netState~=nextState and pcall(ctx.write_state,'network.txt',nextState) then
                netState=nextState
            end
        end
        pendingPath=s:find('\nAIRPATH\t%x+ WAIT\n')~=nil
        local world=s:match('^P\t(%d+)\t')
        if (world=='100' or world=='101') and s:match('^P\t[^\n]*\tplay\n') then
            if world~=playWorld then reset(world) end
            if phase==1 then cachedGroups=nil end
            if groupPart>0 then s=groupRows(s,world,groupPart) end
            if slotPart>0 then s=slotRows(ctx,s,world,slotPart) end
            if not s then return end
            local finish=s:find('\nEND\t',1,true)
            if not finish then return end
            if refresh then
                local start=s:find('\nN\t',1,true)
                if start then cachedNodes=s:sub(start+1,finish) end
                nextNodes=seq+(start and 40 or 4)
            end
            s=s:sub(1,finish)..(not refresh and cachedNodes or '')..
                (cachedGroups or '')..s:sub(finish+1)
        else
            reset(nil)
        end
        local ms=tonumber(s:match('\nREADMS\t(%d+)'))
        if ms and ms>=40 and seq-lastWarning>=20 and ctx.log then
            lastWarning=seq
            ctx.log('读取耗时 '..ms..' ms · 组 '..groupPart..' · 坐标 '..slotPart..
                ' · 附近 '..tostring(scan)..' · 节点 '..tostring(refresh))
        end
    else
        reset(nil)
    end
    pcall(ctx.write_state,'nav.txt',ok and (seq..'\n'..s) or ('ERROR '..tostring(s)))
end
function M.on_stop(ctx)
    pendingPath=false
    pcall(function()
        local g=ctx.game
        local manager=g.find('Lens.Gameplay.Managers','LuaShitManager')
        local env=g.get(g.invoke(manager,'get_PlayerManager',{}),'luaEnv')
        g.invoke(env,'DoString',{'System.String','System.String','XLua.LuaTable'},
            "rawset(_G,'KiboAirPath',nil); rawset(_G,'KiboShoreSearch',nil); local v=rawget(_G,'KiboRoutePreview'); if v then v.dispose() end",
            '@AzurLua/kibo.navigator.stop',nil)
    end)
    pcall(ctx.write_state,'nav.txt','STOP')
    return true
end
return M
