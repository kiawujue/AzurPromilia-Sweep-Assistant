-- Read-only local landing survey. Coordinates are relative to the chest.
local U=CS.UnityEngine
local V,P=U.Vector3,U.Physics
local ignore=U.QueryTriggerInteraction.Ignore
local mask=4097
local down=V(0,-1,0)
local function floor(p)
    return P.Raycast(p+V(0,0.75,0),down,1.5,mask,ignore)
end
return function()
    local W=CS.Lens.Gameplay.Modules.Azur.AzurWorld
    local h=CS.Lens.Gameplay.Modules.BigWorld.EntityManager.ControllingHeroEntity
    local here=h.entity.data:GetPosition()
    if W.Instance.CurWorldId~=world or (here.x-tx)^2+(here.z-tz)^2>15^2 then return 'ERR moved' end
    local box=V(tx,ty,tz)
    local top=V(0,math.max(18,here.y-ty+2),0)
    local base=V(0,1.15,0)
    local function clear(p,r)
        return not P.CheckCapsule(p+base,p+top,r,mask,ignore)
    end
    -- Only the actual descent column matters. An adjacent roof is irrelevant.
    local p=V(here.x,ty,here.z)
    local dx,dz=V(0.6,0,0),V(0,0,0.6)
    if floor(p) and floor(p+dx) and floor(p-dx) and floor(p+dz) and floor(p-dz)
      and clear(p,0.8) then return 'OPEN' end
    local rows={'EDGE'}
    for i=0,15 do
        local a=i*math.pi/8
        for _,r in ipairs({2.1,2.7}) do
            local x,z=r*math.cos(a),r*math.sin(a)
            local p=box+V(x,0,z)
            if floor(p) and clear(p,0.55) and floor(p+dx) and floor(p-dx)
              and floor(p+dz) and floor(p-dz)
              and not P.CheckCapsule(p+base,box+base,0.25,mask,ignore) then
                local margin=clear(p,1) and 1 or 0
                rows[#rows+1]=table.concat({x,z,margin},',')
            end
        end
    end
    return table.concat(rows,';')
end
