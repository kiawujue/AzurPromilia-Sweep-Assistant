-- Only this fixed catalogue can run. The control file carries data, never code.
local scripts={
-- FEED_SOURCES
}
local control=[==[
local file,path=CS.System.IO.File,__CONTROL__
return function()
    if not file.Exists(path) then return '' end
    return file.ReadAllText(path)
end
]==]
local function first(g,values)
    local it=assert(g.invoke(values,'GetEnumerator',{}))
    assert(g.invoke(it,'MoveNext',{}))
    return assert(g.invoke(it,'get_Current',{}))
end
local function compile(g,environment,body,kind)
    return first(g,assert(g.invoke(environment(g),'DoString',
        {'System.String','System.String','XLua.LuaTable'},body,'@AzurLua/kibo.sweep.'..kind,nil)))
end
local function call(g,query)
    return first(g,assert(g.invoke(query,'Call',{'System.Object[]'},nil)))
end

local function source(kind,args)
    if kind=='flight' then
        local nums={}
        for arg in args:gmatch('%S+') do
            local n=tonumber(arg)
            if not n or not (math.abs(n)<=10000) then return end
            nums[#nums+1]=n
        end
        if #nums~=6 or (nums[1]~=100 and nums[1]~=101) or
           (nums[5]~=0 and nums[5]~=5.5) or nums[6]~=3.5 then return end
        return string.format('local world,tx,ty,tz,lift,radius=%d,%.6f,%.6f,%.6f,%.6f,%.6f\n',
            nums[1],nums[2],nums[3],nums[4],nums[5],nums[6])..scripts.flight,1
    end
    if args~='' then return end
    if kind=='stock' or kind=='workstock' then
        return 'local worker='..tostring(kind=='workstock')..'\n'..scripts.inventory,1
    end
    local capture=kind=='skills' or kind=='recordfeedback'
    local feedback=kind=='feedback' or kind=='recordfeedback'
    if capture or feedback or kind=='defense' then
        return 'local defenseFeedback='..tostring(feedback)..'\nlocal captureTracks='..
            tostring(capture)..'\n'..scripts.enemy,capture and 12 or 2
    end
    if kind~='enemy' and kind~='inventory' then return scripts[kind],1 end
end

local active,previous,reader={},nil,nil
local function refresh(g,environment)
    if not reader then reader=compile(g,environment,control,'requests') end
    local data=call(g,reader)
    if data==previous then return end
    local updated={}
    for row in data:gmatch('[^\r\n]+') do
        local kind,token,args=row:match('^([a-z]+) ([0-9a-f]+) *(.*)$')
        if token and #token==32 then
            -- A flight is a one-shot job. Other readers share one sample per kind.
            local key=kind=='flight' and row or kind
            local job=updated[key]
            if not job then
                job=active[key]
                if not job then
                    local body,keep=source(kind,args)
                    if body then job={kind=kind,body=body,keep=keep,rows={},flush=0} end
                end
                if job then job.outputs={}; updated[key]=job end
            end
            if job then job.outputs[kind=='tricks' and 'tricks.txt' or token..'.txt']=true end
        end
    end
    active,previous=updated,data
end

local function publish(ctx,job,text)
    for name in pairs(job.outputs) do
        pcall(ctx.write_state,name,text)
    end
    job.flush=0
end
local function poll(g,environment,job)
    if not job.query then job.query=compile(g,environment,job.body,job.kind) end
    return call(g,job.query)
end
local function sample(ctx,environment,job,dt)
    if job.done then return end
    job.flush=job.flush+dt
    local ok,line=pcall(poll,ctx.game,environment,job)
    if ok and line=='WAIT' then return end
    if job.kind=='flight' then
        job.done,job.query=true,nil
        publish(ctx,job,ok and line or ('ERR '..tostring(line)))
    elseif not ok then
        job.query=nil
        if job.flush>0.5 then publish(ctx,job,'ERROR '..tostring(line)) end
    else
        local rows=job.rows
        rows[#rows+1]=line
        if #rows>job.keep then table.remove(rows,1) end
        if job.keep<=2 or job.flush>=0.095 then publish(ctx,job,table.concat(rows,'\n')..'\n') end
    end
end

local elapsed,check=0,1
local function tick(ctx,dt,environment)
    elapsed,check=elapsed+dt,check+dt
    if check<0.05 and not next(active) then return end
    if not ctx.world_ready() then
        active,previous,reader={},nil,nil
        elapsed,check=0,0
        return
    end
    if check>=0.05 then
        check=0
        if not pcall(refresh,ctx.game,environment) then reader=nil end
    end
    for _,job in pairs(active) do
        if elapsed>=0.025 or job.kind=='flight' then
            local ok,err=pcall(sample,ctx,environment,job,elapsed)
            if not ok then publish(ctx,job,'ERROR '..tostring(err)) end
        end
    end
    if elapsed>=0.025 then elapsed=0 end
end
return {tick=tick}
