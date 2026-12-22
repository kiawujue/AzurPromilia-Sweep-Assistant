local query
local function first(g,values)
    local it=assert(g.invoke(values,'GetEnumerator',{}))
    assert(g.invoke(it,'MoveNext',{}))
    return assert(g.invoke(it,'get_Current',{}))
end
local function poll(ctx)
    local g=ctx.game
    if not query then
        local manager=assert(g.find('Lens.Gameplay.Managers','LuaShitManager'))
        local player=assert(g.invoke(manager,'get_PlayerManager',{}))
        local env=assert(g.get(player,'luaEnv'))
        query=first(g,assert(g.invoke(env,'DoString',{'System.String','System.String','XLua.LuaTable'},script,'@AzurLua/kibo.skillscan',nil)))
    end
    return first(g,assert(g.invoke(query,'Call',{'System.Object[]'},nil)))
end
local rows,elapsed,flush={},0,0
return {on_tick=function(ctx,dt)
    elapsed=elapsed+dt
    flush=flush+dt
    if elapsed<0.025 then return end
    elapsed=0
    if not ctx.world_ready() then query=nil;rows={};return end
    local ok,line=pcall(poll,ctx)
    if not ok then
        query=nil
        if flush>0.5 then ctx.write_state(output,'ERROR '..tostring(line));flush=0 end
        return
    end
    if line=='WAIT' then return end
    rows[#rows+1]=line
    if #rows>keep then table.remove(rows,1) end
    if keep<=2 or flush>=0.095 then
        ctx.write_state(output,table.concat(rows,'\n')..'\n')
        flush=0
    end
end}
