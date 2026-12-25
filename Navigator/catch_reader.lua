-- Read only. Match the live raycast, never infer a hit from the camera alone.
local B=CS.Lens.Gameplay.Modules.BigWorld
local E=B.EntityManager
local W=CS.Lens.Gameplay.Modules.Azur.AzurWorld
local S,U=CS.System,CS.UnityEngine
local flags=S.Enum.Parse(typeof(S.Reflection.BindingFlags),'Public, NonPublic, Instance, Static')
local manager=W.PetCatchManagerMgr
local args0=S.Array.CreateInstance(typeof(S.Object),0)
local args1=S.Array.CreateInstance(typeof(S.Object),1)
local args2=S.Array.CreateInstance(typeof(S.Object),2)
local instance=manager:GetType():GetMethod('GetRealTimePetCatchInstance',flags):Invoke(manager,flags,nil,args0,nil)
local collider=instance:GetType():GetMethod('GetAdsorbAimCollider',flags)
local point=instance:GetType():GetMethod('GetAdsorbAimPoint',flags)
local performing=manager:GetType():GetMethod('IsTargetPerforming',flags)
local rejectField
pcall(function()
    rejectField=instance:GetType():GetField('m_prevCatchRejectReason',flags)
end)
local function rejection(a)
    if not rejectField then return -1 end
    local reason=rejectField:GetValue(a)
    if reason==nil then return -1 end
    return S.Convert.ToInt32(reason)
end
local function health(d)
    -- hpIndex is zero-based. Individual bars need not have equal capacity.
    local alive=d.aliveProperty
    local hp,limit=math.floor(alive.TotalHp),math.floor(alive.totalMaxHp)
    return hp,limit,alive.hpIndex,alive.hpCount,math.floor(alive.luaHp),math.floor(alive.luaMaxHp)
end
local function rage(d)
    local active=d.controlProperty.isRage
    if active==nil then return -1 end
    return active and 1 or 0
end
local function catchLimit(d)
    -- Per-encounter limit (basis points), distinct from the species catch modifier.
    local config=d.config
    return config:GetType():GetProperty('catchHp',flags):GetValue(config,nil)
end
local function colliderCenter(c)
    local bounds=c.bounds
    if bounds.size.sqrMagnitude>0 then return bounds.center end
end
local function aim(h)
    args1[0]=h.entity
    args2[0]=h.entity
    args2[1]=collider:Invoke(nil,flags,nil,args1,nil)
    -- Aim at the body even when the assist ray only clips its edge.
    if args2[1] then
        local ok,center=pcall(colliderCenter,args2[1])
        if ok and center then return center end
    end
    return point:Invoke(nil,flags,nil,args2,nil)
end
local function row(h,origin,camera,active)
    if not h:IsValid() then return end
    local d=h.entity.data
    local pet=d.config and d.config.petId
    local pos=d:GetPosition()
    if not pet or pet<=0 or E.IsEntityDead(d.entityId) or (pos-origin).magnitude>45 then return end
    local u,g=d.BelongUnit,d.BelongGroup
    local rarity=-1
    pcall(function()
        local data=u:GetMonsterCreateData()
        if data.specialTypeParam~=nil then rarity=S.Convert.ToInt32(data.specialTypeParam) end
    end)
    local ok,center=false,nil
    if active then ok,center=pcall(aim,h) end
    local anchor=ok and center or pos+U.Vector3(0,0.9,0)
    local delta=camera.transform:InverseTransformPoint(anchor)
    local side,up=delta.x,delta.y
    local offset=-1
    if active and delta.z>0 then
        local p=camera:WorldToScreenPoint(anchor)
        local height=U.Screen.height
        local x,y=p.x-U.Screen.width*0.5,p.y-height*0.5
        -- Use screen height for both axes so the tolerance is circular.
        offset=math.sqrt(x*x+y*y)/height
        local scale=2*delta.z*math.tan(math.rad(camera.fieldOfView)*0.5)/height
        side,up=x*scale,y*scale
    end
    args1[0]=h
    local busy=performing:Invoke(manager,flags,nil,args1,nil)
    local valid,hp,limit,idx,count,bar,cap=pcall(health,d)
    if not valid then hp,limit,idx,count,bar,cap=-1,-1,-1,-1,-1,-1 end
    local checked,enraged=pcall(rage,d)
    local known,threshold=pcall(catchLimit,d)
    return table.concat({d.entityId,pet,rarity,u and u.ObjID or 0,g and g.GroupID or 0,
        u and u.ObjIndex or -1,busy and 1 or 0,
        string.format('%.3f,%.3f,%.3f,%.3f,%.3f,%.3f',pos.x,pos.y,pos.z,side,up,delta.z),
        hp,limit,known and threshold or -1,idx or -1,count or -1,bar,cap,checked and enraged or -1,
        string.format('%.6f',offset)},',')
end
local stack=S.Enum.GetValues(typeof(CS.Azur.Gameplay.EUIGroup))[0]
local function resultHint()
    local page=C_UIMgr.GetTopPage(stack)
    if not page or (page.pageName or page.name)~='pageGetPet' then return end
    local texts=page.gameObject:GetComponentsInChildren(typeof(CS.TMPro.TMP_Text),false)
    for i=0,texts.Length-1 do
        local t=texts[i]
        local tr=t.transform
        if t.enabled and tr.name=='txt_hint' and tr.parent.name=='tips' and t.text=='点击空白区域关闭' then
            local cam=tr:GetComponentInParent(typeof(U.Canvas)).rootCanvas.worldCamera
            local p=U.RectTransformUtility.WorldToScreenPoint(cam,tr.position)
            return math.floor(p.x+0.5),math.floor(U.Screen.height-p.y+0.5)
        end
    end
    return 0,0
end
return function()
    local player=E.ControllingHeroEntity
    if not player or not player:IsValid() or not U.Camera.main then return 'WAIT' end
    local d=player.entity.data
    local origin=d:GetPosition()
    local camera=U.Camera.main
    local a=instance
    local active=a.IsActive
    local h=a.HasAimedTarget and a.AimedMonster
    local target=h and h:IsValid() and h.entity.data.entityId or 0
    local available={}
    local balls=a.BallList
    if active then
        for i=0,balls.Count-1 do
            local b=balls[i]
            if b.num>0 then available[#available+1]=b.id end
        end
    end
    local rates=a.CurrentCatchRateInfos
    local rate={}
    if rates then for i=0,rates.Length-1 do rate[#rate+1]=string.format('%.4f',rates[i]) end end
    local stock={}
    for _,id in ipairs({1000001,1000002,1000007,1000003,1000008,1000004,1000006,1000005,1000009,1000091}) do
        stock[#stock+1]=id..'='..C_BagMgr:getItemNumByItemId(id)
    end
    local ok,reject=pcall(rejection,a)
    local cooldown=a.FireCooldown
    local first={math.floor(U.Time.realtimeSinceStartup*1000),W.Instance.CurWorldId,d.entityId,
        active and 1 or 0,a.CurrentBallId,target,cooldown<=0 and 1 or 0,
        a.IsFireButtonHeld and 1 or 0,ok and reject or -1,
        table.concat(available,':'),table.concat(rate,':'),table.concat(stock,':')}
    local rows={}
    if active and cooldown>0 then
        rows[#rows+1]=string.format('COOLDOWN,%.4f',cooldown)
    end
    local valid,x,y=pcall(resultHint)
    if not valid then return 'WAIT' end
    if x then rows[#rows+1]=table.concat({'RESULT',x,y},',') end
    -- The navigation reader only scans monsters every third poll. Sample
    -- combat membership alongside each catchable actor, including idle turns.
    local team={}
    local ok,fighting=pcall(function()
        return B.BattleManager.IsInBattle(E.MainPlayer) or B.BattleManager.IsInBattle(player)
    end)
    if ok and fighting then
        team[d.entityId]=true
        pcall(function()
            local heroes=E.GetAllLocalHeroes()
            for i=0,heroes.Count-1 do team[heroes[i].entity.data.entityId]=true end
        end)
    end
    local function engaged(h)
        local lock=h.entity.data.lockTarget
        if lock and lock:IsValid() then return team[lock.entity.data.entityId] end
        return B.BattleManager.IsInBattle(h)
    end
    local all=E.GetAllMonsters()
    for i=0,all.Count-1 do
        local h=all[i]
        local value=row(h,origin,camera,active)
        if value then
            rows[#rows+1]=value
            if ok and fighting then
                local known,member=pcall(engaged,h)
                if known and member then rows[#rows+1]='ENGAGED,'..h.entity.data.entityId end
            end
        end
    end
    table.insert(rows,1,table.concat(first,','))
    return table.concat(rows,'|')
end
