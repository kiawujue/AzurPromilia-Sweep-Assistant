-- Read-only dynamic pickups. An optional classifier selects a separate object family.
local source=...
local S=CS.System
local A=CS.Lens.Gameplay.Modules.Azur
local W=A.AzurWorld
local E=CS.Lens.Gameplay.Modules.BigWorld.EntityManager
local T=CS.Azur.Gameplay.Table
local flags=S.Enum.Parse(typeof(S.Reflection.BindingFlags),'Public, NonPublic, Instance, Static')
local function get(o,key)
    local p=o:GetType():GetProperty(key,flags)
    if p then return p:GetValue(o,nil) end
    local f=o:GetType():GetField(key,flags)
    if f then return f:GetValue(o) end
end
local sf=typeof(W):GetField('<service>k__BackingField',flags)
local names=source and source.names or {'ChestSilver','ChestEnemies'}
local kinds={}
local function kind(id)
    if kinds[id]==nil then
        local sp=T.TDWorldSpawnerTable.GetData(id)
        if not sp then return end
        local typ=sp:GetObjectType()
        kinds[id]=false
        for _,name in ipairs(names) do
            if S.Object.Equals(typ,A.EWorldObjectType[name]) then
                if source then
                    local ok,value=pcall(source.classify,sp)
                    kinds[id]=ok and value or false
                else
                    kinds[id]=name
                end
                break
            end
        end
    end
    return kinds[id]
end

local function chestId(mgr,data,item,boxes)
    local o=mgr:GetWorldInteract(get(data,'sId'))
    if not o or not o.IsEnabled or not o.CanTrigger or not o.IsPresentationVisible
      or not o.IsPresentationAvailable or o.Data.press or not get(item,'CanClick')
      or get(item,'bPress') or get(item,'isGray') or get(item,'bLock') then return 0 end
    local id=tonumber(o.Host:GetHostName():match('%]%s*(%d+)%-'))
    return boxes[id] and id or 0
end

local function interact(boxes)
    local mgr=W.InteractMgr
    local shown=mgr:GetShownInteractiveCount()
    if shown<=0 then return 0 end
    local page=C_UIMgr.GetPage('interactive')
    if not page or not get(page,'bOpen') or not get(page,'bShow') then return 0 end
    -- The page sorts its rows independently of the active world object set.
    local list=get(page,'m_InteractDataShowList')
    local items=get(page,'m_InteractItemDataList')
    local selected=get(page,'SelectedIndex')
    if list.Count~=shown or items.Count~=shown or selected<0 or selected>=shown then return 0 end
    local ids={}
    for i=0,shown-1 do
        local ok,id=pcall(chestId,mgr,list[i],items[i],boxes)
        ids[i+1]=ok and id or 0
    end
    return ids[selected+1],selected,ids
end

local function mimicRarity(state)
    local sync=get(state,'_syncData')
    if not sync then return -1 end
    if sync.HaveSpecial==false then return 0 end
    if sync.HaveSpecial and sync.SpecialIndex==0 then
        local code=S.Convert.ToInt32(sync.SpecialType)
        if code>=1 and code<=5 then return code end
    end
    return -1
end

local function objectRow(id,name,p,status,state)
    local row={id,name,p.x,p.y,p.z,status}
    if not source and name=='ChestEnemies' then
        local ok,v=pcall(mimicRarity,state)
        row[7]=ok and v or -1
    end
    return table.concat(row,',')
end

local function remote(m,world)
    local other=world==100 and 101 or 100
    if not m:HasRemoteDynamicData(other) then return '' end
    local rows={tostring(other)}
    for _,name in ipairs(names) do
        local ids=m:GetCachedRemoteDynamicObjectsIdByType(other,A.EWorldObjectType[name])
        if ids then
            for i=0,ids.Count-1 do
                local id=ids[i]
                local data=m:GetRemoteDynamicData(other,id)
                local state=m:GetRemoteServerData(other,id)
                if data and data.mapId==other and data.worldMapId==id and state and state.objectId==id then
                    local p=data.pos
                    local status=state.complete and 0 or (state.active and 1 or -1)
                    local category=name
                    if source then category=kind(data.spawnerId) end
                    if category then rows[#rows+1]=objectRow(id,category,p,status,state) end
                end
            end
        end
    end
    return table.concat(rows,';')
end

return function()
    local hero=E.ControllingHeroEntity
    if not hero or not hero:IsValid() then return 'WAIT' end
    local player=hero.entity.data
    local world=W.Instance.CurWorldId
    local scene=sf:GetValue(not sf.IsStatic and W.Instance or nil)
    local m=get(scene,'map') or get(scene,'<map>k__BackingField')
    local ids=m:GetDynamicObjects()
    if not ids then return 'WAIT' end
    local rows,boxes={},{}
    for i=0,ids.Count-1 do
        local id=ids[i]
        local data=m:GetDynamicData(id)
        if data and data.mapId==world and data.worldMapId==id and data.spawnerId>0 then
            local name=kind(data.spawnerId)
            if name then
                local state=m:GetServerData(id)
                if state and state.objectId==id then
                    local p=data.pos
                    local status=state.complete and 0 or (state.active and 1 or -1)
                    if status==1 then boxes[id]=p end
                    rows[#rows+1]=objectRow(id,name,p,status,state)
                end
            end
        end
    end
    local ok,ready,selected,ids=pcall(interact,boxes)
    local ms=math.floor(CS.UnityEngine.Time.realtimeSinceStartup*1000)
    -- Keep the optional floor field for older readers. Arrival uses the
    -- observed pose and the exact interaction prompt, no physics query.
    local header={world,player.entityId,ms,ok and ready or -999,-1}
    if ids then
        header[6]=selected
        for i,id in ipairs(ids) do header[6+i]=id end
    end
    table.insert(rows,1,table.concat(header,','))
    local cached,other=pcall(remote,m,world)
    local line=table.concat(rows,';')..'|'..(cached and other or '')
    if source then
        local seen,hint=pcall(source.result)
        return line..'#'..(seen and hint or '')
    end
    return line
end
