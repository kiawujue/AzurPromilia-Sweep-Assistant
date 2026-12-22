local query,done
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
        query=first(g,assert(g.invoke(env,'DoString',{'System.String','System.String','XLua.LuaTable'},script,'@AzurLua/kibo.airpath',nil)))
    end
    return first(g,assert(g.invoke(query,'Call',{'System.Object[]'},nil)))
end
return {on_tick=function(ctx)
    if done or not ctx.world_ready() then return end
    local ok,s=pcall(poll,ctx)
    if ok and s=='WAIT' then return end
    done=true
    query=nil
    ctx.write_state(output,ok and s or ('ERR '..tostring(s)))
end}
