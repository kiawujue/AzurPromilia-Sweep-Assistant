-- Read the game's cumulative active-skill tasks and visible UI. No game actions.
local U=CS.UnityEngine
local group=CS.System.Enum.GetValues(typeof(CS.Azur.Gameplay.EUIGroup))[0]
local function field(o,key)
    return o:GetType():GetField(key,52):GetValue(o)
end
local function clean(s)
    return (s:gsub('[\t\r\n]',' '))
end

local function definitions()
    local pets=L_GameTpl:getPetTpl()
    local tasks=L_GameTpl:getIconographyTaskTpl().data
    local result={}
    for id,pet in pairs(pets.data) do
        if pet.iconographyshow==1 then
            -- Only follow chains actually linked from this species. The table
            -- also contains unused chains and unrelated level/rank conditions.
            for _,first in ipairs(pet.iconographyTaskId or {}) do
                local row=tasks[first]
                if row and row.taskcondition[1]==13081 then
                    local chain,goal={},0
                    while row do
                        local c=row.taskcondition
                        assert(c[1]==13081 and c[2]==id and c[3]>goal and not chain[row.id])
                        goal=c[3]
                        chain[row.id]=goal
                        if row.nextTaskId==0 then break end
                        row=assert(tasks[row.nextTaskId])
                    end
                    result[id]={name=clean(pets:getName(pet)),chain=chain,goal=goal}
                end
            end
        end
    end
    assert(next(result))
    return result
end

local defs,book,bookAt,petIds
local function catalogue(now)
    local store=L_CatalogStore
    if not store:getHasInitSync() or not store.data.setCatalogHasInitSync then return end
    if book and now-bookAt<0.5 then return book end
    defs=defs or definitions()
    local boxes=L_PetStore:getPetBoxList()
    local pets=field(L_PetStore:getCsPetStore(),'ownPetDic')
    local owned={}
    petIds={}
    local it=pets:GetEnumerator()
    while it:MoveNext() do
        local p=it.Current.Value
        local id,box,guid=p.configId,p.boxId,tostring(p.guid)
        -- An equipped instance need not be the first in its house, or even
        -- occupy a house slot. Resolve it by GUID separately from the picker.
        petIds[guid]=id
        local house=boxes[math.floor(box/100)]
        if house and tostring(house[box%100])==guid and (not owned[id] or box<owned[id].box) then
            owned[id]={box=box,guid=guid}
        end
    end
    local rows={}
    for id,def in pairs(defs) do
        local entry=store.data.petCatalog[id]
        local count,stage=-1,0
        for _,task in pairs(entry and entry.tasks or {}) do
            local goal=def.chain[task.task_id]
            if goal then
                stage=goal
                count=task.count
                if task.complete then count=math.max(count,goal) end
                break
            end
        end
        local p=owned[id]
        rows[#rows+1]=table.concat({'T',id,def.name,count,stage,def.goal,
            p and p.box or 0,p and p.guid or '0'},'\t')
    end
    bookAt=now
    book='C\t'..math.floor(now*1000)..'\t'..#rows..'\n'..table.concat(rows,'\n')
    return book
end

local function point(rows,key,tr,viewport)
    if not tr or not tr.gameObject.activeInHierarchy then return end
    local canvas=tr:GetComponentInParent(typeof(U.Canvas))
    if not canvas then return end
    local cam=canvas.rootCanvas.worldCamera
    local c=tr.rect.center
    local p=U.RectTransformUtility.WorldToScreenPoint(cam,tr:TransformPoint(U.Vector3(c.x,c.y,0)))
    local x,y=math.floor(p.x+0.5),math.floor(U.Screen.height-p.y+0.5)
    if x<=0 or x>=U.Screen.width or y<=0 or y>=U.Screen.height then return end
    -- Row five can sit exactly on the viewport edge. Check both sides of
    -- the rounded click, so Python scrolls before targeting a clipped row.
    if viewport then
        local y0=U.Screen.height-y
        if not U.RectTransformUtility.RectangleContainsScreenPoint(viewport,U.Vector2(x,y0-5),cam)
            or not U.RectTransformUtility.RectangleContainsScreenPoint(viewport,U.Vector2(x,y0+5),cam) then return end
    end
    rows[#rows+1]=table.concat({'P',key,x,y},'\t')
end

local function boxItems(rows,edit,box)
    local root=edit.gameObject.transform:Find('board/content/leftRoot/go_petBox/content')
    if not root then return end
    point(rows,'next',root:Find('btn_next'))
    point(rows,'prev',root:Find('btn_last'))
    local cells=field(field(edit,'m_tableCellPetBox'),'m_table'):GetEnumerator()
    while cells:MoveNext() do
        local cell=cells.Current.Value
        if cell.gameObject.activeInHierarchy and field(cell,'index')==box and field(cell,'m_finishLoaded') then
            local grid=field(cell,'m_boxList')
            local view=grid.transform:Find('viewport')
            if not view then return end
            point(rows,'scroll',view)
            for i=0,29 do
                local item=grid:GetCSharpItemById(i)
                if item and item.gameObject.activeInHierarchy then
                    local guid=tostring(field(item,'m_guid'))
                    if guid~='0' then point(rows,'pet'..guid,item.gameObject.transform,view) end
                end
            end
        end
    end
end

local function preparation(rows,page)
    local cfg=field(page,'m_levelCfg')
    local teams=field(page,'m_moduleAbbysLevelTeam')
    local list=field(teams,'m_list')
    local edit=field(page,'m_crtModule')
    local slot,box=0,0
    if edit and edit.gameObject.activeInHierarchy then
        slot=-1
        if field(page,'m_editLastMode')==2 and field(page,'m_editLastTeamIndex')==0 then
            slot=field(page,'m_editLastSlotIndex')+1
            box=field(edit,'m_isOnFilter') and -1 or field(edit,'boxIndex')
        end
    end
    rows[#rows+1]=table.concat({'L',cfg.id,cfg.team,list.Count,slot,box},'\t')
    if cfg.team~=1 or list.Count~=1 or not field(page,'m_isCanEdit')
        or field(page,'m_isEnteringAbyss') then return end
    local cells=field(teams,'m_cellList')
    if cells.Count~=1 then return end
    local roles=field(cells[0],'m_roleList')
    if roles.Count~=3 then return end
    for i=0,2 do
        local role=roles[i]
        local n=field(role,'m_slotIndex')+1
        local guid=tostring(field(role,'petGuid'))
        rows[#rows+1]=table.concat({'H',n,tostring(field(role,'heroGuid')),guid,petIds[guid] or 0},'\t')
        point(rows,'slot'..n,field(role,'m_goPet'))
    end
    -- Two layouts share the same child name. Find() may return the inactive one.
    local buttons=page.gameObject.transform:Find('board/content/bottomRight/btns')
    if buttons then
        for i=0,buttons.childCount-1 do
            local btn=buttons:GetChild(i)
            if btn.name=='btn_enterGame' then point(rows,'start',btn) end
        end
    end
    if box>0 then boxItems(rows,edit,box) end
end

-- The regular navigation feed only samples combat in the two overworld maps.
-- In the Abyss the character command and the pet's own skill are distinct.
local E=CS.Lens.Gameplay.Modules.BigWorld.EntityManager
local skills=CS.Lens.Gameplay.Modules.BigWorld.ESkillSlotType
local function skill(data,slot)
    return data.skillProperty:GetSkillBySlot(CS.System.Convert.ToInt32(slot))
end
local function ready(data,k)
    return k and k:Ready() and not k.coolDown:InCD()
        and (k.config.spCost<=0 or data.aliveProperty.luaSp>=k.config.spCost)
end
local function combat(rows)
    local hud=C_UIMgr.GetPage('pageMainCity')
    if not hud or not hud.gameObject then return end
    local root=hud.gameObject.transform
    local abyss=root:Find('board/module_abbys/moduleAbbys(Clone)')
    if not abyss or not abyss.gameObject.activeInHierarchy then return end
    local current=E.ControllingHeroEntity
    if not current or not current:IsValid() then return end
    local standby=root:Find('board/moduleStandby/moduleStandby(Clone)/txt')
    local marker=root:Find('board/module_screenGuide/moduleScreenGuide(Clone)/guidePointList_dungeonTarget/dungeonPointItem(Clone)/distance')
    local distance=marker and marker.gameObject.activeInHierarchy and marker:GetComponent(typeof(CS.TMPro.TMP_Text))
    local members=E.GetAllLocalHeroes()
    local active=current.entity.data.entityId
    rows[#rows+1]=table.concat({'A',active,standby and standby.gameObject.activeInHierarchy and 1 or 0,
        distance and tonumber(distance.text) or -1},'\t')
    for i=0,members.Count-1 do
        local hero=members[i].entity.data
        local p=hero.petEntity
        if p and p:IsValid() then
            local pet=p.entity.data
            local command=skill(hero,skills.CommandPetUltra)
            local ultra=skill(pet,skills.PetUltra)
            local casting=ultra and pet.skillSyncInfo.curSkillId==ultra.id
            local ordering=command and hero.skillSyncInfo.curSkillId==command.id
            local available=not hero.IsInSwitch and not ordering and not casting
                and ready(hero,command) and ready(pet,ultra)
            rows[#rows+1]=table.concat({'Q',i+1,hero.entityId,pet.configId,
                hero.aliveProperty.luaHp>0 and 1 or 0,hero.IsInSwitch and 1 or 0,
                available and 1 or 0,ordering and 1 or 0,casting and 1 or 0,
                ultra and ultra.coolDown:InCD() and 1 or 0},'\t')
        end
    end
end

local function buttons(rows,page)
    local texts=page.gameObject:GetComponentsInChildren(typeof(CS.TMPro.TMP_Text),false)
    for i=0,texts.Length-1 do
        local text=texts[i]
        local s=text.text:gsub('<[^>]+>',''):gsub('%s','')
        if text.enabled and #s>0 and #s<240 then
            if s=='重新挑战本间' then point(rows,'retry',text.transform)
            elseif s=='编队调整' and text.name=='text' then point(rows,'adjust',text.transform)
            elseif s=='确认' and text.name=='text' then point(rows,'confirm',text.transform)
            elseif text.name=='txt_title' or text.name=='txt_content' then
                rows[#rows+1]='D\t'..clean(s)
            end
        end
    end
end

local nextRead=0
return function()
    local now=U.Time.realtimeSinceStartup
    if now<nextRead then return 'WAIT' end
    local page=C_UIMgr.GetTopPage(group)
    local name=page and (page.pageName or page.name) or ''
    nextRead=now+(name=='pageMainCity' and 0.055 or 0.10)
    local data=catalogue(now)
    if not data then return 'WAIT' end
    local rows={table.concat({'S',math.floor(now*1000),U.Screen.width,U.Screen.height,
        name,CS.Lens.Gameplay.Modules.Azur.AzurWorld.Instance.CurWorldId},'\t'),data}
    if page and page.gameObject and page.gameObject.activeInHierarchy then
        if name=='pageAbbysLevelPreparation' then preparation(rows,page)
        elseif name=='pageAbbysBuffInfo' then
            point(rows,'dismiss',page.gameObject.transform:Find('board/txt_clickClose'))
            combat(rows)
        elseif name=='pageMainCity' then combat(rows)
        elseif name=='pageAbbysInsideSinglePause' or name=='pageCommonTip' then buttons(rows,page) end
    end
    rows[#rows+1]='END'
    return table.concat(rows,'\n')
end
