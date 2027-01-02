return [==[
local W = CS.Lens.Gameplay.Modules.Azur.AzurWorld
local S,U = CS.System,CS.UnityEngine
local readStart=U.Time.realtimeSinceStartup
local flags=S.Enum.Parse(typeof(S.Reflection.BindingFlags),'Public, NonPublic, Instance')
local function field(obj,name)
    local f=obj:GetType():GetField(name,flags)
    if f then return f:GetValue(obj) end
end
local lines={}
local function emit(...)
    lines[#lines+1]=table.concat({...},'\t')
end
local function visible(obj)
    return obj and L_CommonUtil.isValid(obj) and obj.activeInHierarchy
end
local function opened(page)
    return page and page.bOpen and visible(page.gameObject)
end
local world=W.Instance.CurWorldId
local E=CS.Lens.Gameplay.Modules.BigWorld.EntityManager
local A=CS.Lens.Gameplay.Modules.Azur
local T=CS.Azur.Gameplay.Table
local function get(o,n)
    local prop=o:GetType():GetProperty(n,flags)
    if prop then return prop:GetValue(o,nil) end
    return field(o,n)
end
-- Partition each of the two game lists before doing any per-object lookups.
local function bounds(count,part,parts)
 return math.floor(count*(part-1)/parts),math.floor(count*part/parts)-1
end
local function sceneMap()
 local sf=typeof(W):GetField('<service>k__BackingField',S.Enum.Parse(typeof(S.Reflection.BindingFlags),'Public, NonPublic, Instance, Static'))
 local scene=sf:GetValue(not sf.IsStatic and W.Instance or nil)
 return get(scene,'map') or get(scene,'<map>k__BackingField')
end
-- Same fixed objects as maps/region_bosses.json. Only sample the loaded map.
local fixedBossIds={
 [100]={200965,201080,201083,200508,201084,201079,200507,201087,200585,201082,200509,201086,201088,201081,201085},
 [101]={4800023,200461,200462,200456,200459,200408,200457,200397,200458,200460,200293,200409}
}
local function bossCounts(w)
 local now=U.Time.realtimeSinceStartup
 local old=rawget(_G,'KiboBossCounts')
 if old and old.world==w and now>=old.at and now-old.at<0.8 then return old end
 local m=sceneMap()
 local rows={}
 local function sample(id)
  local state=m:GetServerData(id)
  if not state or state.mapId~=w or state.objectId~=id then return end
  local cfg=T.TDWorldmapTable.GetData(id,w)
  local packs=T.TDWorldEnemyGroupTable.GetData(cfg.expandId):GetEnemyList()
  if packs.Count~=1 then return end
  local enemy=T.TDEnemyPackTable.GetData(packs[0]).enemyId
  if enemy<=0 then return end
  -- GetBossRefreshCount already filters yesterday's records. The game's
  -- FormatLimitText(1) is 4/5. AffixBoss shares enemy IDs, never this quota.
  local used=m:GetBossRefreshCount(w,enemy)
  if not used or used<0 then return end
  local active=state.active and not state.complete and m:IsObjectMemberActive(id,0)
  rows[#rows+1]=table.concat({id,math.max(0,5-used),active and 1 or 0},',')
 end
 for _,id in ipairs(fixedBossIds[w]) do pcall(sample,id) end
 local result={world=w,at=now,rows=table.concat(rows,';')}
 rawset(_G,'KiboBossCounts',result)
 return result
end
-- The three daily heads share map icon 9800. Dynamic world object IDs and
-- enemy groups, unlike the icon, distinguish individual spawns after a reset.
local function dailyHeads(w)
 local now=U.Time.realtimeSinceStartup
 local cached=rawget(_G,'KiboDailyHeads')
 if cached and cached.world==w and now>=cached.at and now-cached.at<2 then return cached.rows end
 local m=sceneMap()
 local ids=m:GetDynamicObjects()
 if not ids or ids.Count==0 then return end
 local rows={}
 local function identify(gid)
  local g=T.TDWorldEnemyGroupTable.GetData(gid)
  local packs=g:GetEnemyList()
  if packs.Count~=1 then return 0 end
  local pack=T.TDEnemyPackTable.GetData(packs[0])
  local enemy=T.TDEnemyTable.GetData(pack.enemyId)
  local base=typeof(T.TDEnemy):GetMethod('GetBasePetId',flags)
  return base:Invoke(enemy,S.Reflection.BindingFlags.Default,nil,nil,nil)
 end
 for i=0,ids.Count-1 do
  local id=ids[i]
  local data=m:GetDynamicData(id)
  if data and data.mapId==w and data.worldMapId==id and data.spawnerId>0 then
   local sp=T.TDWorldSpawnerTable.GetData(data.spawnerId)
   if sp and S.Object.Equals(sp:GetObjectType(),A.EWorldObjectType.AffixBoss) then
    local state=m:GetServerData(id)
    if not state or state.objectId~=id then return end
    if state.active and not state.complete and m:IsObjectMemberActive(id,0) then
     local ok,pet=pcall(identify,data.expandId)
     local p=data.pos
     rows[#rows+1]=table.concat({id,data.expandId,ok and tonumber(pet) or 0,p.x,p.y,p.z},',')
    end
   end
  end
 end
 local text=#rows>0 and table.concat(rows,';') or '-'
 rawset(_G,'KiboDailyHeads',{world=w,at=now,rows=text})
 return text
end
local function positions(m,w)
 local slots=get(get(W.EnemyGroupMgr,'m_GroupDataMgr'),'m_EnemyGroupSlots')
 local rows={}
 for _,typ in ipairs({A.EWorldObjectType.FixedEnemies,A.EWorldObjectType.RandomEnemies}) do
  local ids=m:GetObjectsIdByType(w,typ)
  local first,last=bounds(ids.Count,slotPart,slotParts)
  for i=first,last do
   local id=ids[i]
   if slots:ContainsKey(id) then
    local c=T.TDWorldmapTable.GetData(id,w)
    local p,r,list=c.Position,c.Rotation,slots[id]
    if c.id==id and c.cityId==w and list.Count>0 and math.abs(r.x)+math.abs(r.z)<0.0001 then
     local a,b=1-2*r.y*r.y,2*r.w*r.y
     local row={id}
     for k=0,list.Count-1 do
      local v=list[k].pos
      row[#row+1]=string.format('%.3f,%.3f,%.3f',p.x+a*v.x+b*v.z,p.y+v.y,p.z+a*v.z-b*v.x)
     end
     rows[#rows+1]=table.concat(row,'\t')
    end
   end
  end
 end
 emit('SLOTS',w,slotPart,#rows,table.concat(rows,'\n'),'ENDPOS')
end
local function randomGroup(sync)
 local results=sync and sync.RandomResults
 if not results or results.Count==0 then return end
 if results.Count==1 then
  local it=results:GetEnumerator()
  if it:MoveNext() and it.Current.Value>0 then return it.Current.Value end
 else
  -- Day/night spawns supply both possible groups. Ask the game which one
  -- applies now and never assume that dictionary iteration order is time order.
  local selected=sync:RandomEnemyGroupId()
  if selected and selected>0 then
   local it=results:GetEnumerator()
   while it:MoveNext() do
    if it.Current.Value==selected then return selected end
   end
  end
 end
end
-- EMonsterSpecialType: Normal, Color, Flash, FlashAndColor, Colorful, FlashAndColorful.
local function rarityCode(value)
 local n=S.Convert.ToInt32(value)
 if value~=nil and n>=0 and n<=5 then return tostring(n) end
 return '?'
end
local function rarities(sync,units,bits)
 local values={}
 local special=sync and sync.HaveSpecial
 local index=special and sync.SpecialIndex
 for i=1,#bits do
  local code='?'
  if bits[i]=='1' and sync then
   if special==false then code='0'
   elseif special and index>=0 and index<#bits then
    code=index==i-1 and rarityCode(sync.SpecialType) or '0'
   end
  end
  values[i]=code
 end
 if units then
  for j=0,units.Count-1 do
   local u=units[j]
   local i=u.ObjIndex+1
   if bits[i]=='1' then
    local data=u:GetMonsterCreateData()
    if data and data.specialTypeParam~=nil then values[i]=rarityCode(data.specialTypeParam) end
   end
  end
 end
 return table.concat(values)
end
-- The native marker list can outlive the loaded enemy units and a map slice.
-- These hints belong to the catalogue only. Never invent a member or a live mask.
local function nativeMarkers(w)
 local hud=W.SpecialMonsterHudManager
 local targets=field(hud,'m_MainScreenTipsTargets')
 if not targets or targets.Count==0 then return end
 local m=sceneMap()
 local function detail(id)
  local sr=m:GetServerData(id)
  if not sr or sr.mapId~=w or sr.objectId~=id or sr.complete then return end
  local sync=field(sr,'_syncData')
  if not sync or not sync.HaveSpecial then return end
  local cfg=T.TDWorldmapTable.GetData(id,w)
  if not cfg or cfg.cityId~=w or cfg.id~=id then return end
  local gid=cfg.expandId
  if sync.RandomResults and sync.RandomResults.Count>0 then gid=randomGroup(sync) end
  if gid and gid>0 then return gid,sync.SpecialIndex,rarityCode(sync.SpecialType) end
 end
 local it=targets:GetEnumerator()
 while it:MoveNext() do
  local id=it.Current.Key
  if id>0 and it.Current.Value.WorldMapId==id then
   local ok,gid,slot,code=pcall(detail,id)
   if ok and gid and slot and slot>=0 and code and code:match('^[1-5]$') then
    emit('MARKER',w,id,gid,slot,code)
   else
    emit('MARKER',w,id)
   end
  end
 end
end
-- EDayNightType keys in the random table are NOT ETimePeriod flags.
-- A single RandomResults entry can still be returned outside its time window.
local function spawnPeriod()
 local period=A.GameTime.GetCurPeriod()
 local p=A.ETimePeriod
 if period==p.Night then return 2 end
 if period==p.Morning or period==p.Noon or period==p.Afternoon then return 1 end
 -- At twilight prefer the game's selection on a dual-period object.
end
local function spawnRules(id,w)
 local cfg=T.TDWorldmapTable.GetData(id,w)
 if cfg.id~=id or cfg.cityId~=w then return end
 local r=T.TDWorldEnemyGroupRandomTable.GetData(cfg.expandId)
 local rules={}
 for _,source in ipairs({r.enemyGroupRandom or '',r.conditionCompleteEnemyGroup or ''}) do
  for part in source:gmatch('[^|]+') do
   local key,pairsText=part:match('^([012])#(.+)$')
   if not key then return end
   local pos=1
   while pos<=#pairsText do
    local gid,weight,tail=pairsText:match('^(%d+),(%d+)()',pos)
    if not gid or (tail<=#pairsText and pairsText:sub(tail,tail)~=',') then return end
    gid=tonumber(gid)
    local period=tonumber(key)
    if rules[gid] and rules[gid]~=period then period=0 end
    rules[gid]=period
    pos=tail+1
   end
  end
 end
 for gid,period in pairs(rules) do
  if period>0 then emit('SPAWN',id,gid,period) end
 end
 return rules
end
local function snapshot(m,w)
 emit('PART',w,groupPart)
 if groupPart==1 then
  pcall(nativeMarkers,w)
  local ok,period=pcall(spawnPeriod)
  if ok and period then emit('PERIOD',period) end
 end
 local loaded={}
 local it=W.EnemyGroupMgr:GetAllCreateEnemyGroupUnits():GetEnumerator()
 while it:MoveNext() do
  local group=it.Current
  if group.WorldID==w and group.ObjID>0 then loaded[group.ObjID]=group end
 end
 local total=0
 for _,random in ipairs({false,true}) do
  local ids=m:GetObjectsIdByType(w,random and A.EWorldObjectType.RandomEnemies or A.EWorldObjectType.FixedEnemies)
  local function readGroup(id)
   local rules
   if random then
    local ok,v=pcall(spawnRules,id,w)
    if ok then rules=v end
   end
   local live=loaded[id]
   local sr=m:GetServerData(id)
   if sr and (sr.mapId~=w or sr.objectId~=id) then sr=nil end
   local complete=sr and sr.complete
   local active=sr and sr.active
   if complete and not live then emit('COMPLETE',w,id) end
   -- Missing server data and completed groups are not inactive spawns.
   if not random and not live and active==false and complete==false then
    emit('INACTIVE',w,id)
   end
   if not live and not (complete or active) then return end
   local sync
   if sr and (not complete or (random and not live)) then
    local ok,data=pcall(field,sr,'_syncData')
    if ok then sync=data end
   end
   local choice,closed
   if random and not live and sync then
    local ok,v=pcall(randomGroup,sync)
    if ok then choice=v end
    if choice and rules and rules[choice] and rules[choice]>0 then
     -- The sole entry identifies the configured group. A successful
     -- selection of zero means it is unavailable despite cached live bits.
     local current=choice
     if sync.RandomResults.Count==1 then
      local valid,selected=pcall(function() return sync:RandomEnemyGroupId() end)
      closed=valid and selected==0
      current=valid and selected or nil
     end
     if current==choice then emit('SELECTED_PERIOD',rules[choice]) end
    end
   end
   if not random or live or choice then
    local cfg=T.TDWorldmapTable.GetData(id,w)
    local gid=live and live.GroupID or choice or cfg.expandId
    local list=T.TDWorldEnemyGroupTable.GetData(gid):GetEnemyList()
    if cfg.id==id and cfg.cityId==w and list and list.Count>0 then
     local bits={}
     local size=list.Count
     for j=0,size-1 do
      if complete or closed then bits[j+1]='0'
      elseif active then bits[j+1]=m:IsObjectMemberActive(id,j) and '1' or '0'
      else bits[j+1]='?' end
     end
     local observed=false
     local units
     if live and not complete then
      units=live:GetEnemyUnitList()
      for j=0,units.Count-1 do
       local u=units[j]
       local k=u.ObjIndex
       if u.ObjID==id and k>=0 and k<size and u.EnemyPackId==list[k] then
        local alive=u:IsAlive() and not u:IsDeadBySyncData()
        if u.EntityID>0 and E.IsEntityDead(u.EntityID) then alive=false end
        bits[k+1]=(alive and bits[k+1]~='0') and '1' or '0'
        observed=true
       end
      end
     end
     emit('G',id,gid,table.concat(bits),observed and 'L' or 'C')
     local ok,values=pcall(rarities,sync,units,bits)
     if ok then emit('RARITY',id,gid,values) end
     if sr and sr.hasBornPositionSet then
      local p=sr.bornPosition
      emit('BORN',id,p.x,p.y,p.z)
     end
     total=total+1
    end
   end
  end
  local first,last=bounds(ids.Count,groupPart,groupParts)
  for i=first,last do
   local mark=#lines
   if not pcall(readGroup,ids[i]) then
    while #lines>mark do lines[#lines]=nil end
   end
  end
 end
 emit('GROUPS',w,total)
end
local h=E.ControllingHeroEntity
if not h or not h:IsValid() then return 'WAIT' end
-- Only the pet joint-strike prompt. Other world interactions also use F.
-- Return 0 only when hidden. A disabled/missing button must not rearm it.
local function breakPrompt()
    local hud=C_UIMgr.GetPage('pageMainCity')
    local controls=field(hud,'m_transSkillControl')
    local link=controls:Find('moduleBattleControl(Clone)/moduleSkillControlPc(Clone)/Node/btnLayout/petSkill/PetLinkRoot')
    if not link then return end
    if not link.gameObject.activeSelf then return 0 end
    if link.childCount==0 then return end
    local icon=link:GetChild(0)
    if not visible(icon.gameObject) then return end
    local button=icon:GetComponent(typeof(CS.Lens.Framework.UI.LButton))
    if not button or not button.enabled or not button:IsInteractable() then return end
    local label=icon:Find('BgKey/partShortKey(Clone)/Keyboard/txtDes')
    if not label or not visible(label.gameObject) then return end
    local text=label:GetComponent(typeof(CS.TMPro.TMP_Text))
    if text and text.text=='F' then return 1 end
end
local fighting=false
local function combat()
    local slots=CS.Lens.Gameplay.Modules.BigWorld.ESkillSlotType
    local function skill(d,slot)
        return d.skillProperty:GetSkillBySlot(S.Convert.ToInt32(slot))
    end
    local function ready(d,slot,interrupt)
        if not d then return 0 end
        local k=skill(d,slot)
        -- Defensive inputs can interrupt an attack even when the ordinary
        -- action queue is closed. Still respect actual cooldown and SP.
        if not k or (not interrupt and not k:Ready()) or k.coolDown:InCD() then return 0 end
        if k.config.spCost>0 and d.aliveProperty.luaSp<k.config.spCost then return 0 end
        return 1
    end
    local function entryReady(a)
        local k=skill(a,slots.EnterSkill)
        if not k then return -1 end
        return k.coolDown:InCD() and 0 or 1
    end
    -- Ready() also depends on energy and actor state. Only report actual cooldowns.
    local function cooling(k)
        if not k or not k.coolDown then return -1 end
        return k.coolDown:InCD() and 1 or 0
    end
    local function reportCooldowns(a,command,ultimate)
        local q,pet=cooling(command),cooling(ultimate)
        if q~=1 then q=pet==1 and 1 or math.min(q,pet) end
        emit('SKILLCD',a.entityId,q,cooling(skill(a,slots.Skill2)),cooling(skill(a,slots.UltraSkill)))
    end
    local active=h.entity.data
    local members=E.GetAllLocalHeroes()
    local function combatState()
        local bm=CS.Lens.Gameplay.Modules.BigWorld.BattleManager
        return (bm.IsInBattle(E.MainPlayer) or bm.IsInBattle(h)) and 1 or 0
    end
    local function readRings()
        local hud=C_UIMgr.GetPage('pageMainCity')
        local holder=field(hud,'m_transHero')
        local content=holder:GetChild(0):Find('nodeNormal/content')
        local values,seen={},{}
        for i=0,content.childCount-1 do
            local ring=content:GetChild(i):Find('AnimRoot/formationNode/JoinSkillCD')
            local index=ring and ring:Find('formationIndex')
            local label=index and index:GetComponent(typeof(CS.TMPro.TMP_Text))
            local slot=label and tonumber(label.text)
            local fill=ring and ring:Find('fillBg/fill')
            if fill and fill.gameObject.activeInHierarchy then
                if not slot or slot<1 or slot>members.Count or seen[slot] then return end
                seen[slot]=true
                local image=fill:GetComponent(typeof(U.UI.Image))
                if image and image.enabled then
                    values[slot]=image.fillAmount>=0.99999 and 1 or 0
                end
            end
        end
        return values
    end
    local hasState,battle=pcall(combatState)
    fighting=hasState and battle==1
    local hasRings,rings=pcall(readRings)
    local lock=E.MainPlayer.entity.data.lookAtLockTarget
    local target=0
    if lock and lock:IsValid() and not E.IsEntityDead(lock.entity.data.entityId) then
        local enemy=lock.entity.data
        local unit,group=enemy.BelongUnit,enemy.BelongGroup
        if unit and group and group.WorldID==world then
            target=enemy.entityId
            emit('FOE',target,unit.ObjID,group.GroupID,unit.ObjIndex)
            pcall(function()
                local hp=math.floor(enemy.aliveProperty.TotalHp)
                if hp>=0 and hp<math.huge then emit('TARGETHP',target,hp) end
            end)
            -- Between full scans, keep just the current lock's position fresh.
            -- Don't emit SCAN: this is not a complete nearby-monster snapshot.
            if not scan then
                pcall(function()
                    local pos=enemy:GetPosition()
                    emit('E',target,enemy.config and enemy.config.petId or 0,pos.x,pos.y,pos.z)
                end)
            end
        end
    end
    for i=0,members.Count-1 do
        local a=members[i].entity.data
        local pet=a.petEntity
        local pd=pet and pet:IsValid() and pet.entity.data or nil
        local si=a.skillSyncInfo
        -- Enter/exit cooldowns are independent of the HUD synergy gauge.
        -- Never treat a hidden, duplicated or unreadable gauge as full.
        local charged=(hasRings and rings and rings[i+1]) or -1
        local command=skill(a,slots.CommandPetUltra)
        local ultimate=pd and skill(pd,slots.PetUltra)
        local qActive=(command and si.curSkillId==command.id) or
            (ultimate and pd.skillSyncInfo and pd.skillSyncInfo.curSkillId==ultimate.id)
        local ok,entry=pcall(entryReady,a)
        emit('ENTRY',a.entityId,ok and entry or -1)
        pcall(reportCooldowns,a,command,ultimate)
        emit('HERO',i+1,a.configId,a.entityId,a.aliveProperty.luaHp,
             ready(a,slots.CommandPetUltra)*ready(pd,slots.PetUltra),
             ready(a,slots.Skill2),ready(a,slots.UltraSkill),charged,
             si.curSkillId,si.curFrame,a.IsInSwitch and 1 or 0,
             ready(a,slots.Countermeasures,true),ready(a,slots.Evade,true),qActive and 1 or 0)
    end
    emit('TEAM',members.Count,active.entityId,target,hasState and battle or -1)
    if hasState and battle==1 then
        local ok,ready=pcall(breakPrompt)
        if ok and ready~=nil then emit('BREAK',ready) end
    end
end
local player=h.entity.data:GetPosition()
local page=C_UIMgr.GetPage('pageBigMap')
local worldMap=opened(C_UIMgr.GetPage('pageWorldAreaMap'))
local mode=worldMap and 'busy' or (opened(page) and 'map' or (opened(C_UIMgr.GetPage('pageMainCity')) and 'play' or 'busy'))
emit('P',world,player.x,player.y,player.z,U.Screen.width,U.Screen.height,mode)
lines[2]=''
-- The movement capsule follows the suspended rider's attachment. Use
-- only the hero rig's toes, never the mount's similarly named bones.
local function heroSole(hero,fallback)
    if not hero or not hero.data.OnMount then return fallback end
    local ok,foot=pcall(function()
        local root=hero.characterMovement.gameObject
        local key='KiboRiderFeet'
        local cache=rawget(_G,key)
        local now=U.Time.realtimeSinceStartup
        if not cache or cache.root~=root or
                (not cache.left and now>=cache.retry) or
                (cache.left and (not L_CommonUtil.isValid(cache.left) or not L_CommonUtil.isValid(cache.right))) then
            cache={root=root,retry=now+1}
            rawset(_G,key,cache)
            local list=root:GetComponentsInChildren(typeof(U.Transform),true)
            local left,right
            for i=0,list.Length-1 do
                local tr=list[i]
                local name=tr.name
                if name=='LeftToeBase' then left=tr
                elseif name=='RightToeBase' then right=tr end
                if left and right then
                    cache.left,cache.right=left,right
                    break
                end
            end
        end
        if not cache.left then return end
        local l,r=cache.left.position,cache.right.position
        local sole=U.Vector3((l.x+r.x)*.5,math.min(l.y,r.y),(l.z+r.z)*.5)
        if (sole-fallback).sqrMagnitude<36 then return sole end
    end)
    return ok and foot or fallback
end
-- ROUTE_PREVIEW
-- Network overlays can cover a map, combat, the HUD or a reward screen.
-- Read the dialog itself. Never use the coordinates of an underlying control.
local rewardOverlay
pcall(function()
    local groups=S.Enum.GetValues(typeof(CS.Azur.Gameplay.EUIGroup))
    for layer=1,0,-1 do
        local dialog=C_UIMgr.GetTopPage(groups[layer])
        local kind=dialog and (dialog.pageName or dialog.name)
        if layer==1 and (kind=='pageMonthCardDailyReward' or kind=='pageReward') and opened(dialog) then
            rewardOverlay=kind
        end
        if (kind=='pageNetCommonTip' or kind=='pageCommonTip') and opened(dialog) then
            local network=kind=='pageNetCommonTip'
            local rows=dialog.gameObject:GetComponentsInChildren(typeof(CS.TMPro.TMP_Text))
            local retryQuestion=false
            local waiting,reconnect,confirm,buttons,confirms=false,nil,nil,0,0
            for i=0,rows.Length-1 do
                local r=rows[i]
                if r.gameObject.activeInHierarchy then
                    local text=(r.text or ''):gsub('<.->',''):gsub('%s','')
                    if text:find('是否重试',1,true) or text:find('是否重新连接',1,true)
                        or text:find('是否重连',1,true) then retryQuestion=true end
                    if text:find('网络连接超时',1,true) or text:find('网络超时',1,true)
                        or text:find('网络请求超时',1,true) or text:find('正在重新连接',1,true)
                        or text:find('正在重连',1,true) or text:find('服务器连接超时',1,true)
                        or text:find('当前连接失效，是否重试',1,true)
                        or (network and text:find('连接超时',1,true)) then waiting=true end
                    if text=='重连' or text=='重新连接' or text=='重试' or text=='点击重试'
                        or text=='尝试重连' or text=='点击重连' or text=='确认' or text=='确定' then
                        local button=r.transform:GetComponentInParent(typeof(CS.Lens.Framework.UI.LButton))
                        if not button then button=r.transform:GetComponentInParent(typeof(U.UI.Button)) end
                        if button and button.enabled and button:IsInteractable() then
                            if text=='确认' or text=='确定' then
                                confirm=r; confirms=confirms+1
                            else
                                reconnect=r; buttons=buttons+1
                            end
                        end
                    end
                end
            end
            if network or waiting then
                emit('NETTIP')
                emit('NETWAIT')
                local ok
                if buttons==1 then ok=reconnect
                elseif buttons==0 and retryQuestion and confirms==1 then ok=confirm end
                if ok then
                    local canvas=ok:GetComponentInParent(typeof(U.Canvas)).rootCanvas
                    local p=U.RectTransformUtility.WorldToScreenPoint(canvas.worldCamera,ok.transform.position)
                    emit('NETCONNECT',math.floor(p.x+.5),math.floor(U.Screen.height-p.y+.5))
                end
                break
            end
        end
    end
    emit('NETCHECK')
end)
pcall(function()
    if rewardOverlay then emit('PAGE',rewardOverlay); return end
    local stack=S.Enum.GetValues(typeof(CS.Azur.Gameplay.EUIGroup))[0]
    local top=C_UIMgr.GetTopPage(stack)
    if top then emit('PAGE',top.pageName or top.name or '') end
end)
if scan and mode=='play' then
    pcall(function()
        local mgr=W.PetCatchManagerMgr
        local method=mgr:GetType():GetMethod('GetRealTimePetCatchInstance',flags)
        local instance=method:Invoke(mgr,flags,nil,S.Array.CreateInstance(typeof(S.Object),0),nil)
        if instance.IsActive then emit('CATCHACTIVE',1) end
    end)
end
-- One complete inventory snapshot. Never treat an unreadable bag as empty.
if mode=='play' or mode=='map' then
    pcall(function()
        local cards={}
        for _,id in ipairs({1000001,1000002,1000007,1000003,1000008,1000004,1000006,1000005,1000009,1000091}) do
            cards[#cards+1]=id..':'..C_BagMgr:getItemNumByItemId(id)
        end
        emit('CARDS',table.concat(cards,','))
    end)
end
-- Match maps/bosses.json: conditional bosses plus both generic Region Boss pins in FLS.
local bosses={[1001001]=true,[1001002]=true,[1001004]=true,[1001005]=true,[1011001]=true,[1011002]=true,[1011003]=true}
local function node(n,x,y,px,py)
    -- During scene changes the previous map's transfer list may outlive its view.
    -- Remote previews intentionally show another world's pins when mode=='map'.
    if mode=='play' and math.floor(n.filterMarkId/10000)~=world then return end
    local v=n.configPos
    if px then
        emit('N',n.filterMarkId,n.birthPosId,1,v.x,v.y,v.z,x or '-',y or '-',n.name or '',px,py)
    else
        emit('N',n.filterMarkId,n.birthPosId,1,v.x,v.y,v.z,x or '-',y or '-',n.name or '')
    end
end
if (mode=='play' or mode=='map') and (world==100 or world==101) then
    if mode=='play' then
        local valid,data=pcall(bossCounts,world)
        if valid and data.rows~='' then emit('BOSS_COUNTS',data.at,data.rows) end
    end
    local ok,heads=pcall(dailyHeads,world)
    if ok and heads then emit('DAILY_HEADS',heads) end
    local mark=#lines
    if not pcall(combat) then
        while #lines>mark do lines[#lines]=nil end
    end
end
if mode=='play' and (world==100 or world==101) and (groupPart>0 or slotPart>0) then
    local mark=#lines
    if not pcall(function()
        local m=sceneMap()
        if groupPart>0 then snapshot(m,world) else positions(m,world) end
    end) then
        while #lines>mark do lines[#lines]=nil end
    end
end
-- This is the player's ride cooldown, independent of the mount's sprint.
-- OnMount may clear well before the leave animation or cooldown ends.
local function mountPermission(airborne)
    local player,manager=W.playerMgr,W.mountMgr
    local data=player.myPlayerData
    local cd=data:CheckMyPlayerIsMountCD()
    if cd==true then return 'cooldown' end
    if cd~=false then return end
    local state=get(manager,'curRideState')
    if not state then return end
    if state~=CS.Azur.Gameplay.PlayerModule.EMountRideState.Idle
      or data:GetPlayerIsRidingMount()~=false then return 'transition' end
    -- CheckCanRideMount can display a game notification. Never run the
    -- interactive validator as part of ordinary on-foot telemetry.
    local file=__PROFILE__..'mount.request'
    if not S.IO.File.Exists(file) then return 'idle' end
    local req=S.IO.File.ReadAllText(file)
    local token,map,hero,ms=req:match('^(%x+) (%d+) (%d+) (%d+)$')
    if not token or #token~=32 or tonumber(map)~=world
      or tonumber(hero)~=h.entity.data.entityId then return 'idle' end
    local age=math.floor(readStart*1000)-tonumber(ms)
    if age<0 or age>3000 then return 'idle' end
    local last=rawget(_G,'KiboMountCheck')
    if last and last.token==token then
        if last.reason=='ready' and airborne and
          C_MountUtil.CheckSpaceAreaCanMount(last.id,E.ControllingHeroEntity,true)==false then
            return 'space',token
        end
        return last.reason,token
    end
    if airborne or h.entity.data.IsInSwitch then return 'idle' end
    -- Claim before calling any game validators, even if one raises.
    last={token=token,reason='denied'}
    rawset(_G,'KiboMountCheck',last)
    local function answer(reason)
        last.reason=reason
        return reason,token
    end
    if C_MountUtil.CheckMountSystemOpen()~=true or C_MountUtil.CheckSceneCanMount()~=true then
        return answer('scene')
    end
    local id=manager:GetEquipMountId()
    if not id or not C_MountUtil.CheckMountCanFly(id) then
        id=manager:GetRouletteFlyableMountID()
        if not id or not C_MountUtil.CheckMountCanFly(id) then return answer('unavailable') end
    end
    last.id=id
    if C_MountUtil.CheckSpaceAreaCanMount(id,E.ControllingHeroEntity,airborne)==false then
        return answer('space')
    end
    if manager:CheckCanRideMount(player.myPlayerId,id,airborne)==true then return answer('ready') end
    return answer('denied')
end
if mode=='play' then
    pcall(function()
        local p=U.Camera.main.transform.position
        emit('CAMERA',p.x,p.y,p.z)
    end)
    pcall(function()
        local v=U.Camera.main.transform.forward
        local status,ready=0,0
        local d=h.entity.data
        if d.OnMount then
            status=-1
            if d.mountPetEntity:IsValid() then
                local m=d.mountPetEntity.entity.data
                status=S.Convert.ToInt32(m.mountStatus)
                -- Default while OnMount is true is a transition, not confirmed ground.
                if status==0 then status=-1 end
                local cd=m.dodgeCoolDown
                if cd and cd:Ready() and not cd:InCD() then ready=1 end
                -- Use the mount controller's existing state. The navigation
                -- reader must never cast a terrain ray during route playback.
                pcall(function()
                    -- On hanging mounts GetPosition() follows the attachment
                    -- several metres above and slightly behind the foot plane.
                    local function sole(entity)
                        local c=entity.characterMovement.collider
                        if not c or c.isTrigger or not c.enabled then return end
                        local bounds=c.bounds
                        if bounds.size.y<0.1 then return end
                        local mid=bounds.center
                        return U.Vector3(mid.x,bounds.min.y,mid.z)
                    end
                    local foot,ride=sole(h.entity),sole(d.mountPetEntity.entity)
                    if foot and ride then
                        foot=heroSole(h.entity,foot)
                        -- The route passes through the player's feet on
                        -- seated and hanging mounts alike. Report the
                        -- lower extent independently for floor clearance.
                        emit('MOUNT_FEET',foot.x,foot.y,foot.z)
                        emit('MOUNT_BELOW',math.max(0,foot.y-ride.y))
                    end
                end)
                pcall(function()
                    local move=d.mountPetEntity.entity.characterMovement
                    if move.isGrounded~=nil then
                        emit('MOUNT_FLOOR',move.isGrounded and 1 or 0)
                    end
                end)
                -- Horizontal movement only. A vertical climb is not forward progress.
                pcall(function()
                    local v=d.mountPetEntity.entity.characterMovement.velocity
                    local speed=math.sqrt(v.x*v.x+v.z*v.z)
                    local duration=0
                    pcall(function()
                        local keys=m.mountControlConfig.airMoveParam.sprintVelocityCurve.keys
                        if keys.Length>0 then duration=keys[keys.Length-1].time end
                    end)
                    emit('RIDE',speed,duration,m.entityId)
                end)
            end
        end
        pcall(function()
            local c=d.controlProperty
            if c and c.canMove~=nil then
                emit('WALK',c.logicActive and c.show and c.canMove and 1 or 0)
            end
            if c and c.canMove~=nil and c.canJump~=nil then
                emit('CONTROL',c.logicActive and c.show and c.canMove and c.canJump and 1 or 0)
            end
        end)
        if status==0 then
            pcall(function()
                local move=h.entity.characterMovement
                if move.isGrounded~=nil and move.isOnWalkableGround~=nil then
                    emit('GROUND',move.isGrounded and move.isOnWalkableGround and 1 or 0)
                    local reason,token=mountPermission(not move.isGrounded)
                    if token then emit('MOUNT_PERMISSION',reason,token)
                    elseif reason then emit('MOUNT_PERMISSION',reason) end
                end
            end)
        end
        emit('V',v.x,v.y,v.z,status,ready)
        -- Timestamp position and gate manual checkpoints to the foreground game.
        emit('MOTION',math.floor(U.Time.realtimeSinceStartup*1000))
    end)
    -- Optional API. Never infer swimming from loss of ground or movement control.
    pcall(function()
        local hero=h.entity
        -- A standing hero can be in DeepWater. Only the movement state
        -- distinguishes wading from a swim. Read the local actor, not the mount.
        if not hero.data.OnMount then
            local ok,active=pcall(function()
                local state=hero.state.currentFsmStateType
                if not state then return end
                local types=CS.Lens.Gameplay.Modules.BigWorld.EFsmStateType
                return state==types.Swim or state==types.StartSwim or state==types.SprintSwim
                    or state==types.SwimTurnBack or state==types.ForceSwim
            end)
            if ok and active~=nil then emit('SWIM',active and 1 or 0); return end
        end
        local function swimming(obj)
            if not obj then return end
            for _,name in ipairs({'isSwimming','IsSwimming','isSwim','IsSwim'}) do
                local ok,value=pcall(function()
                    local v=obj[name]
                    if type(v)=='function' then return v(obj) end
                    return v
                end)
                if ok and type(value)=='boolean' then return value end
            end
        end
        local data,move=hero.data,nil
        local value=swimming(data)
        if value==nil then pcall(function() move=hero.characterMovement end) end
        if value==nil then value=swimming(move) end
        if value==nil then value=swimming(hero) end
        if value==nil then
            -- Some builds expose only a named movement mode. Do not guess numeric IDs.
            local function modeIsSwim(obj)
                if not obj then return end
                for _,key in ipairs({'movementMode','moveState','movementState'}) do
                    local ok,v=pcall(function() return tostring(obj[key]):lower() end)
                    if ok and (v=='swimming' or v=='swim') then return true end
                end
            end
            value=modeIsSwim(move) or modeIsSwim(data)
        end
        if value~=nil then emit('SWIM',value and 1 or 0) end
    end)
    if scan then
        pcall(function()
            local heroes={}
            local lastHit=0
            if fighting then
                heroes[h.entity.data.entityId]=true
                pcall(function()
                    local team=E.GetAllLocalHeroes()
                    for j=0,team.Count-1 do heroes[team[j].entity.data.entityId]=true end
                end)
                pcall(function()
                    local source=h.entity.data.damageRecordProperty.latestAttacker
                    if source and source:IsValid() then lastHit=source.entity.data.entityId end
                end)
            end
            local function attacksTeam(u,d)
                local lock=d.lockTarget
                if lock and lock:IsValid() and heroes[lock.entity.data.entityId] then return true end
                local si=d.skillSyncInfo
                if si and si.curSkillId>0 then
                    local targets=si.curSkillLockTargets
                    for j=0,targets.Count-1 do
                        if heroes[targets[j].data.entityId] then return true end
                    end
                end
                -- A combatant can be between attacks with no skill targets.
                -- Do not take over fights aimed at another party.
                if lock and lock:IsValid() and d.entityId~=lastHit then return false end
                return CS.Lens.Gameplay.Modules.BigWorld.BattleManager.IsInBattle(u)
            end
            local all=E.GetAllMonsters()
            for i=0,all.Count-1 do
                pcall(function()
                    local u=all[i]
                    if not u:IsValid() then return end
                    local d=u.entity.data
                    local id=d.entityId
                    if E.IsEntityDead(id) then return end
                    local pet=d.config and d.config.petId or 0
                    local hostile=false
                    if fighting then
                        local ok,active=pcall(attacksTeam,u,d)
                        hostile=ok and active
                    end
                    if pet<=0 and not hostile and not (world==100 and d.BelongUnit and d.BelongUnit.ObjID==200509) then return end
                    local v=d:GetPosition()
                    emit('E',id,pet,v.x,v.y,v.z)
                    -- A spawned chest enemy may not belong to any map group.
                    if hostile then emit('ATTACKER',id) end
                    local unit,group=d.BelongUnit,d.BelongGroup
                    if unit and group and group.WorldID==world then
                        emit('FOE',id,unit.ObjID,group.GroupID,unit.ObjIndex)
                        if fighting then
                            -- The current lock can disappear while a skill still hits.
                            pcall(function()
                                local hp=math.floor(d.aliveProperty.TotalHp)
                                if hp>=0 and hp<math.huge then emit('FOEHP',id,hp) end
                            end)
                            pcall(function()
                                local rage=d.controlProperty.isRage
                                if rage~=nil then emit('RAGE',id,rage and 1 or 0) end
                            end)
                        end
                        -- Same-frame rarity for nearby actors while flying. The
                        -- map group cache is updated much less frequently.
                        local data=unit:GetMonsterCreateData()
                        if data and data.specialTypeParam~=nil then
                            emit('LOCALRARITY',id,rarityCode(data.specialTypeParam))
                        end
                    end
                end)
            end
            emit('SCAN',all.Count)
        end)
    end
end
if mode=='map' then
    local data=field(page,'mapData')
    local image=field(page,'m_imgMap')
    local canvas=image:GetComponentInParent(typeof(U.Canvas)).rootCanvas
    local cam=canvas.worldCamera
    local function project(position)
        local v=U.RectTransformUtility.WorldToScreenPoint(cam,position)
        return math.floor(v.x+0.5),math.floor(U.Screen.height-v.y+0.5)
    end
    local function estimate(n)
        local point=data:WorldToLocal(n.configPos)
        return project(image:TransformPoint(point))
    end
    local sel=field(page,'currentChooseNode')
    local panel=page.gameObject.transform:Find('Board/Layer3/nodeDetailPanel')
    local detail=panel and visible(panel.gameObject)
    local selected=sel and sel.filterMarkId or 0
    local bossPanel=detail and panel:Find('ModuleMapBossInfoNew/markPanel')
    if detail and not (bossPanel and visible(bossPanel.gameObject)) then
        bossPanel=panel:Find('ModuleMapMonsterBossInfo/markPanel')
    end
    local bossTitle
    if bossPanel and visible(bossPanel.gameObject) then
        local title=bossPanel:Find('Canvas/name')
        local txt=title and title:GetComponent(typeof(CS.TMPro.TMP_Text))
        bossTitle=txt and txt.text
        selected=0
    else
        bossPanel=nil
    end
    local seen,icons={},{}
    local width,height=U.Screen.width,U.Screen.height
    local function icon(x,y)
        if x<0 or y<0 or x>=width or y>=height then return end
        local id=y*width+x
        if not icons[id] then icons[id]=true;emit('ICON',x,y) end
    end
    local function rendered(n)
        if n.isShow==false or n.overlapIconSuppressed or not visible(n.go) then return end
        local trans=n.trans
        if trans then
            local x,y=project(trans.position)
            icon(x,y)
            return x,y
        end
    end
    if data.sceneId==world then
        pcall(function() icon(project(image:TransformPoint(data:WorldToLocal(player)))) end)
    end
    local function writeNode(n,real)
        seen[n.filterMarkId]=true
        local ok,px,py=pcall(estimate,n)
        local x,y
        if real and n.isShow then x,y=rendered(n) end
        node(n,x,y,ok and px or nil,py)
    end
    local it=field(page,'nodeDic'):GetEnumerator()
    while it:MoveNext() do
        local kv=it.Current
        local group=S.Convert.ToInt32(kv.Key)
        local list=kv.Value
        for i=0,list.Count-1 do
            local n=list[i]
            if group==3 and bosses[n.filterMarkId] then
                if bossTitle and bossTitle==n.name then selected=n.filterMarkId end
                pcall(writeNode,n,true)
            elseif group==2 or group==44 then
                writeNode(n,true)
            else
                -- Other groups are obstacles only. Avoid projecting hidden pins.
                pcall(rendered,n)
            end
        end
    end
    emit('M',data.sceneId,selected,detail and 1 or 0)
    local expected=({[100]=14,[101]=13})[data.sceneId]
    local count=0
    for id in pairs(seen) do if not bosses[id] then count=count+1 end end
    if expected and count<expected then
        local mgr=W.MapMgr
        for _,lst in ipairs({mgr:GetAllTransferNode(data.sceneId,false),mgr:GetAllSubTransferNode(data.sceneId,false)}) do
            for i=0,lst.Count-1 do
                local n=lst[i]
                if not seen[n.filterMarkId] then writeNode(n,false) end
            end
        end
    end
    if selected~=0 and detail then
        local b=panel:Find('ModuleMapCommonInfo/markPanel/cellMapCommonFrameBottom/moduleSolidBtnLarge')
        if bossPanel then b=bossPanel:Find('moduleMapCommonFrameBottom/moduleSolidBtnLarge') end
        local label=b and b:Find('animroot/text')
        local txt=label and visible(label.gameObject) and label:GetComponent(typeof(CS.TMPro.TMP_Text))
        if txt and txt.text:gsub('%s','')=='传送' then emit('B',project(b.position)) end
    end
elseif refresh and mode=='play' and (world==100 or world==101) then
    local mgr=W.MapMgr
    for _,list in ipairs({mgr:GetAllTransferNode(world,false),mgr:GetAllSubTransferNode(world,false)}) do
        for i=0,list.Count-1 do node(list[i]) end
    end
    pcall(function()
        local it=mgr:GetMapNodeDic(world,false):GetEnumerator()
        while it:MoveNext() do
            local kv=it.Current
            if S.Convert.ToInt32(kv.Key)==3 then
                for i=0,kv.Value.Count-1 do
                    local n=kv.Value[i]
                    if bosses[n.filterMarkId] then node(n) end
                end
            end
        end
    end)
end
emit('END',world)
lines[2]='READMS\t'..math.floor((U.Time.realtimeSinceStartup-readStart)*1000)
return table.concat(lines,'\n')
]==]
