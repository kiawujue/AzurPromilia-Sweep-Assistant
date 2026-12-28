-- Executed as a local read-only query. No game callbacks or input hooks.
local B=CS.Lens.Gameplay.Modules.BigWorld
local E=B.EntityManager
local S=CS.System
-- DAMAGE_DATA
local stamp=CS.UnityEngine.Time
local function id(h)
    if h and h:IsValid() then return h.entity.data.entityId end
    return 0
end
local fps={}
local function rate(m,skill)
    for i=0,m.skillProperty.skills.Count-1 do
        local k=m.skillProperty.skills[i]
        if k.id==skill and k.skillPlayer then
            local sp=k.skillPlayer
            local flags=S.Enum.Parse(typeof(S.Reflection.BindingFlags),'NonPublic, Public, Instance')
            local control=sp:GetType():GetField('m_skillControlData',flags):GetValue(sp)
            if control and control.isValidConfig then return control.framePerSecond end
        end
    end
    return 0
end
local function targets(si)
    local list=si.curSkillLockTargets
    local ids={}
    for i=0,list.Count-1 do ids[#ids+1]=tostring(list[i].data.entityId) end
    return table.concat(ids,':')
end
local function damage(hero)
    local d=hero.damageRecordProperty
    local r=d.latestRecord
    local ok,att=pcall(id,d.latestAttacker)
    return table.concat({d.latestDamagedFrame,ok and att or 0,r and r.dmgSkillId or 0,d.recordsTail},',')
end
local function defenseSkills(hero)
    local slots=B.ESkillSlotType
    local function skill(name)
        local k=hero.skillProperty:GetSkillBySlot(S.Convert.ToInt32(slots[name]))
        return k and k.id or 0
    end
    local function read(name)
        local ok,value=pcall(skill,name)
        return ok and value or 0
    end
    return table.concat({read('Countermeasures'),read('Evade'),read('EvadeBack')},',')
end
local seen,resources,projectiles={},{},{}
local function details(skill,shot)
    local cache=shot and projectiles or resources
    if cache[skill]==nil then
        local ok,result=pcall(resource,skill,shot)
        cache[skill]=ok and result or ''
    end
    return cache[skill]
end
local function timeline(m,skill)
    local key=m.config.petId..'/'..skill
    if seen[key] then return end
    local k=m.skillProperty:GetSkill(skill,false)
    if not k or not k.skillPlayer or not k.skillPlayer.subSkillPlayer then return end
    local items=k.skillPlayer:GetSkillPlayer()
    if not items or items.Count==0 then return end
    local out={key}
    local windows={}
    local flags=S.Enum.Parse(typeof(S.Reflection.BindingFlags),'NonPublic, Public, Instance')
    for _,b in pairs(items) do
        local t=b:GetType()
        local name=t.Name
        local info=''
        pcall(function()
            local field=t:GetField('m_data',flags)
            if not field then return end
            local v=field:GetValue(b)
            if name=='InjectToTargetBehaviorV2' or name=='InjectToTargetKeyFrameBehavior' then
                local list
                if name=='InjectToTargetKeyFrameBehavior' then
                    list=v.elementBaseDatas
                else
                    list=v.elementIdDatas.Count>0 and v.elementIdDatas or v.elementIds
                end
                local flag=classify(list)
                if flag=='P' or flag=='D' then
                    windows[#windows+1]=table.concat({b.startFrame,b.endFrame,flag},':')
                end
                info=flag
            elseif name=='SkillEarlyWaringBehavior' then
                info=tostring(v.earlyWaringBehaviorData._effectPath)
            elseif name=='EffectBehavior' then info=tostring(v.effect.path)
            elseif name=='AudioBehavior' then info=tostring(v.audioEventName)..' '..tostring(v.audioName)
            elseif name=='CreateBulletBehavior' then
                info=tostring(v.damageEffectId)
                for j=0,v.shootNames.Count-1 do info=info..' '..tostring(v.shootNames[j]) end
            elseif name=='SpecialStateBehavior' then info=tostring(v.specialStateType)..' '..tostring(v.specialState)
            end
        end)
        info=string.sub(string.gsub(info,'[^%w_%.%-/ :]', '?'),1,140)
        out[#out+1]=table.concat({name,b.startFrame,b.endFrame,info},',')
    end
    seen[key]=table.concat(windows,'+')
    return table.concat(out,';')
end
local hasBulletAPI,bulletMethod=pcall(function() return typeof(E):GetMethod('GetALLBullets',flags) end)
-- Keep attribution while a defeated caster's last shots are still in flight.
local recentOwners,lastWorld={},nil
local function bullets(owners,p)
    local out={}
    if not hasBulletAPI or not bulletMethod then return '' end
    local list=bulletMethod:Invoke(nil,flags,nil,emptyArgs,nil)
    for j=0,list.Count-1 do
        local h=list[j]
        if h:IsValid() then
            local u=h.entity.data
            local owner=u.ownerEntityId
            if not owners[owner] then owner=id(u.shotOwner) end
            local pet=owners[owner]
            if pet then
                local v=u:GetPosition()-p
                if v.magnitude<30 then
                    local skill=u.ownSkillId
                    local ok,target=pcall(id,u.lockTarget)
                    out[#out+1]=table.concat({u.entityId,owner,pet,skill,ok and target or 0,
                        string.format('%.3f,%.3f,%.3f',v.x,v.y,v.z),skill>0 and details(skill,true) or ''},',')
                end
            end
        end
    end
    return #out>0 and '!'..table.concat(out,'!') or ''
end
local function mobrow(h,p,tracks,owners)
    if not h:IsValid() then return end
    local m=h.entity.data
    if not m.config or not m.config.petId or m.config.petId<=0 or E.IsEntityDead(m.entityId) then return end
    local v=m:GetPosition()
    local dist=(v-p).magnitude
    if dist>55 then return end
    owners[m.entityId]=m.config.petId
    local si=m.skillSyncInfo
    local skill=si.curSkillId
    if skill>0 then
        local found,data=pcall(timeline,m,skill)
        if found and data and captureTracks then tracks[#tracks+1]=data end
    end
    local ok,ids=pcall(targets,si)
    if skill>0 and not fps[skill] then
        local good,r=pcall(rate,m,skill)
        fps[skill]=good and r or 0
    end
    local lockOk,lock=pcall(id,m.lockTarget)
    return table.concat({m.entityId,m.config.petId,skill,si.curFrame,si.frameCount,
        S.Convert.ToInt32(si.curIndicatorState),ok and ids or '?',lockOk and lock or 0,
        string.format('%.2f',dist),fps[skill] or 0,si.isReboundTime and 1 or 0,
        skill>0 and details(skill) or '',seen[m.config.petId..'/'..skill] or ''},',')
end
return function()
    local h=E.ControllingHeroEntity
    if not h or not h:IsValid() then return 'WAIT' end
    local player=h.entity.data
    local p=player:GetPosition()
    local world=CS.Lens.Gameplay.Modules.Azur.AzurWorld.Instance.CurWorldId
    local battle=B.BattleManager.IsInBattle(E.MainPlayer) or B.BattleManager.IsInBattle(h)
    local ok,d=pcall(damage,player)
    local rows={table.concat({math.floor(stamp.realtimeSinceStartup*1000),world,player.entityId,
        player.aliveProperty.luaHp,battle and 1 or 0,ok and d or '-1,0,0,-1',
        player.skillSyncInfo.curSkillId,player.skillSyncInfo.curFrame,player.configId},',')}
    local all=E.GetAllMonsters()
    local failures=0
    local tracks,owners={},{}
    for i=0,all.Count-1 do
        local good,row=pcall(mobrow,all[i],p,tracks,owners)
        if good and row then rows[#rows+1]=row elseif not good then failures=failures+1 end
    end
    if world~=lastWorld then recentOwners={} lastWorld=world end
    local now=stamp.realtimeSinceStartup
    for owner,pet in pairs(owners) do recentOwners[owner]={pet,now} end
    for owner,entry in pairs(recentOwners) do
        if now-entry[2]>5 then recentOwners[owner]=nil else owners[owner]=entry[1] end
    end
    local got,shots=pcall(bullets,owners,p)
    if not got then failures=failures+1 end
    rows[1]=rows[1]..','..failures
    if defenseFeedback then
        local valid,ids=pcall(defenseSkills,player)
        rows[1]=rows[1]..','..(valid and ids or '0,0,0')
    end
    return table.concat(rows,'|')..(got and shots or '')..(#tracks>0 and '@'..table.concat(tracks,'@') or '')
end
