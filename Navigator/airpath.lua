-- Numeric query header supplied by the navigator. No movement, transform or scene writes.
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
local goal=V(tx,ty+5.5,tz)
local origin=start+V(0,lift,0)
local raw,failed
local function found(list)
    if not list or list.Count<2 or list.Count>1200 then failed='no_path';return end
    raw={}
    for i=0,list.Count-1 do raw[i+1]=list[i] end
end
local manager=CS.Lens.Gameplay.Modules.BigWorld.NavMeshManager
if W.Instance.CurWorldId~=world then return function() return 'ERR world' end end
manager.CalculatePath(origin,goal,found,function() failed='no_path' end,radius,1,CS.PathFinder.GraphType.Air)
local calls=0
local function budget()
    calls=calls+1
    if calls%100==0 then coroutine.yield('WAIT') end
end
local function clear(a,b,r)
    budget()
    return not P.CheckCapsule(a,b,r,mask,ignore)
end
local function loaded(a)
    budget()
    -- No solid terrain evidence, or near the streaming frontier: never mark clear.
    return (a.x-start.x)^2+(a.z-start.z)^2<=110^2
        and P.Raycast(a,V(0,-1,0),200,4097,ignore)
end
local function solve()
    if (raw[#raw]-goal).magnitude>2 then return 'ERR partial' end
    if (raw[1]-origin).magnitude>4 then return 'ERR start' end
    raw[1],raw[#raw]=origin,goal
    if not clear(origin,origin,radius) then return 'ERR start' end
    if not clear(goal,goal,radius) then return 'ERR goal' end
    local samples={origin}
    local narrow=0
    for i=2,#raw do
        local a,b=raw[i-1],raw[i]
        if not clear(a,b,radius) then narrow=narrow+1 end
        local n=math.ceil((b-a).magnitude/6)
        for j=1,n do samples[#samples+1]=a+(b-a)*(j/n) end
        if #samples>480 then return 'ERR long' end
    end
    if #samples<2 then return 'ERR no_path' end
    local beam={{p=origin,cost=0}}
    -- Search a sequence of cross sections, including above and below the proposed path.
    for i=2,#samples do
        local p=samples[i]
        local axis=(samples[math.min(#samples,i+1)]-samples[i-1]).normalized
        local side=V.Cross(axis,math.abs(axis.y)>0.9 and V(1,0,0) or V(0,1,0)).normalized
        local up=V.Cross(side,axis).normalized
        local nexts={}
        local function consider(q,offset)
            budget()
            if P.CheckSphere(q,radius,mask,ignore) then return end
            local best,prev=math.huge,nil
            for _,node in ipairs(beam) do
                local delta=q-node.p
                local cost=node.cost+delta.magnitude+0.12*offset
                if node.prev then
                    cost=cost+2*(1-V.Dot(delta.normalized,(node.p-node.prev.p).normalized))
                end
                if cost<best and clear(node.p,q,radius) then
                    if not clear(node.p,q,radius+1) then cost=cost+1.5 end
                    if cost<best then best,prev=cost,node end
                end
            end
            if prev then nexts[#nexts+1]={p=q,cost=best,prev=prev} end
        end
        consider(p,0)
        if i<#samples then
            for _,r in ipairs({2,4,6,9,12}) do
                if #nexts>=9 then break end
                for k=0,11 do
                    local theta=k*math.pi/6
                    consider(p+side*(r*math.cos(theta))+up*(r*math.sin(theta)),r)
                end
            end
        end
        if #nexts==0 then return 'ERR blocked '..i end
        table.sort(nexts,function(a,b) return a.cost<b.cost end)
        for j=#nexts,9,-1 do nexts[j]=nil end
        beam=nexts
    end
    local chain={}
    local node=beam[1]
    while node do table.insert(chain,1,node.p);node=node.prev end
    local out={'OK '..#raw..' '..narrow}
    local function add(a,status)
        out[#out+1]=string.format('%.5f %.5f %.5f %s',a.x,a.y,a.z,status)
    end
    add(origin,'START')
    local i=1
    while i<#chain do
        local k=i+1
        -- Shortcuts may not cross the edge of streamed terrain.
        if loaded(chain[i]) then
            for j=i+2,math.min(i+5,#chain) do
                if not loaded(chain[j]) or not clear(chain[i],chain[j],radius+0.5) then break end
                k=j
            end
        end
        local a,b=chain[i],chain[k]
        local n=math.max(1,math.ceil((b-a).magnitude/4))
        local ok=true
        for j=0,n do
            if not loaded(a+(b-a)*(j/n)) then ok=false end
        end
        if not clear(a,b,radius) then return 'ERR changed' end
        if ok and (b-a).magnitude>0.01 then
            -- Recheck both directions for one-sided mesh faces.
            local delta=b-a
            budget()
            if P.SphereCast(a,radius,delta.normalized,delta.magnitude,mask,ignore)
                or P.SphereCast(b,radius,(a-b).normalized,delta.magnitude,mask,ignore)
            then return 'ERR changed' end
        end
        add(b,ok and 'CLEAR' or 'UNKNOWN')
        i=k
    end
    return table.concat(out,'\n')
end
local job=coroutine.create(solve)
return function()
    if W.Instance.CurWorldId~=world or (start-here()).magnitude>2 then return 'ERR moved' end
    if failed then return 'ERR '..failed end
    if not raw then return 'WAIT' end
    local ok,s=coroutine.resume(job)
    if not ok then return 'ERR '..tostring(s) end
    return s
end
