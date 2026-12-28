-- Automatic field harvest can change this grid independently of factory claims.
local referenceRoot, references, names
local function seedIcons(root, icon)
    if referenceRoot ~= root then
        referenceRoot, references, names = root, {}, {}
        local items=L_GameTpl:getCommonItemTpl()
        local U=CS.UnityEngine
        -- Compare atlas regions, even when two stacks have the same count or
        -- the last seed of a crop has already been placed in the box.
        local function register(id,grade)
            local row=items:getTplById(id)
            if not row then return end
            local path=items:getIcon(row)
            if not path or path=="" then return end
            if not references[path] then
                local obj=U.GameObject("kiboSeedReference",typeof(U.RectTransform),typeof(CS.Lens.Framework.UI.LImage))
                U.Object.Destroy(obj,3)
                local image=obj:GetComponent(typeof(CS.Lens.Framework.UI.LImage))
                image:LoadSprite(path)
                references[path]={image=image, labels={}}
            end
            references[path].labels[grade]=items:getName(row)
        end
        for id=310001,310050 do register(id,(id-310001)%5+1) end
        for grade=1,5 do register(311908+grade,grade) end
        register(310901,1)
        register(310902,1)
    end
    for path,ref in pairs(references) do
        local ok,key=pcall(icon,ref.image)
        if ok and key then names[key]=ref.labels end
        if key or not ok then references[path]=nil end
    end
    return names
end

local function cropBox()
    local page=L_UI:getPage('pageHomeCropBox')
    if not page then return end
    local root=page.graphicRaycaster.transform
    if not root.gameObject.activeInHierarchy then return end
    local grid=root:Find('board/content/box/grid_box/Viewport/Content')
    if not grid or grid.childCount~=12 then return end
    local function qty(t)
        return tonumber(t:GetComponent(typeof(CS.TMPro.TMP_Text)).text)
    end
    local function icon(image)
        local sprite=image and image.sprite
        if not sprite then return end
        local r=sprite.rect
        return table.concat({image.mainTexture:GetInstanceID(),r.x,r.y,r.width,r.height},":")
    end
    local icons=seedIcons(root,icon)
    local cells={}
    for i=0,11 do
        local cell=grid:GetChild(i)
        local h=cell:Find('hasItem')
        local empty=cell:Find('empty')
        if h.gameObject.activeInHierarchy == empty.gameObject.activeInHierarchy then return end
        if h.gameObject.activeInHierarchy then
            local n=qty(h:Find('img_num/txt_num'))
            local stars=h:Find('starList').childCount
            if not n or n<=0 or stars<1 or stars>5 then return end
            local labels=icons[icon(h:Find('item_icon'):GetComponent(typeof(CS.UnityEngine.UI.Image)))]
            local name=labels and labels[stars] or '?'
            cells[#cells+1]=table.concat({'S',i+1,stars,n,name},'~')
        end
    end
    return 'H~12'..(#cells>0 and '|'..table.concat(cells,'|') or '')
end

local function eggStock()
    local tpl=L_GameTpl:getPetEggTpl()
    local list=L_PetStore:getCsPetStore():GetAllEgg()
    local iter=list:GetEnumerator()
    local eggs={}
    while iter:MoveNext() do
        local egg=iter.Current.Value
        -- The building picker reports true even for unassigned, selectable eggs.
        -- The hatch state separates bag eggs from queued and finished eggs.
        if egg.hatchState:ToString()=="PehsNormal" then
            local row=tpl:getTplById(egg.configId)
            local name=tpl:getName(row):gsub("[|~]"," ")
            local traits={}
            if egg.affixList then
                for i=0,egg.affixList.Count-1 do traits[#traits+1]=egg.affixList[i] end
            end
            eggs[#eggs+1]=table.concat({"E",egg.guid,row.rarity,name,egg.lockState and 1 or 0,
                egg.affixList and table.concat(traits,",") or "?"},"~")
        end
    end
    table.sort(eggs)
    table.insert(eggs,1,"EGGS~"..#eggs)
    return table.concat(eggs,"|")
end

-- Read the synchronized buildings even while their panels are closed.
local grades={["普通"]=1,["优质"]=2,["卓越"]=3,["完美"]=4,["臻品"]=5}
local function storedSeeds()
    local ids=L_HomeStore.csHomeStore:GetAllBuildGuidByGroupId(2017)
    if ids.Count~=1 then return end
    local house=L_HomeStore:getCsHomeBuildDataByGuid(ids[0])
    if not house:IsFieldHouseBuild() or not house.auto then return end
    local seeds=house.auto.seeds
    if not seeds or seeds.Count>12 then return end
    local items=L_GameTpl:getCommonItemTpl()
    local cells={"H~12"}
    for i=0,seeds.Count-1 do
        local seed=seeds[i]
        local name=items:getName(items:getTplById(seed.itemId))
        if not name or not name:find("种子$") or seed.itemNum<=0 then return end
        local stars=grades[name:sub(1,6)] or 1
        cells[#cells+1]=table.concat({"S",i+1,stars,seed.itemNum,name},"~")
    end
    return table.concat(cells,"|")
end

-- Template rows are constant for this connection. The field population and
-- technology effects below are observed again on every inventory sample.
local cropTypes,cropRows
local function farmData()
    local seeds=L_GameTpl:getHomeSeedsTpl()
    if not cropTypes then
        local drops=L_GameTpl:getHomeDropTpl()
        local types,rows={},{}
        for id,t in pairs(seeds.data) do
            local drop=t.homeDropId and t.homeDropId[1]
            if drop and (math.floor(drop/10000)==121 or drop==1230001 or drop==1230002) then
                local reward=drops:getTplById(drop)
                local name=seeds:getCropName(t)
                local seconds=seeds:getTotalTime(t)
                if name and seconds>0 and reward and reward.minValue==reward.maxValue then
                    local grade=math.max(1,t.cropStar)
                    local upgrade=t.harvestUpgrade and t.harvestUpgrade[1] and t.corpUpgrade[1] or 0
                    types[id]=true
                    local same=t.homeDropSeedId and t.homeDropSeedId[1] and t.corpUpgrade and t.corpUpgrade[2] or 0
                    local higher=t.homeDropNextSeedId and t.homeDropNextSeedId[1] and upgrade or 0
                    rows[#rows+1]=table.concat({'Y',id,name,grade,seconds,reward.minValue,upgrade,same,higher},'~')
                end
            end
        end
        if #rows==0 then return end
        table.sort(rows)
        cropTypes,cropRows=types,table.concat(rows,'|')
    end
    local home=L_HomeStore
    local fields,counts=0,{}
    for _,group in ipairs({2016,2033}) do
        local ids=home.csHomeStore:GetAllBuildGuidByGroupId(group)
        for i=0,ids.Count-1 do
            local data=home:getCsHomeBuildDataByGuid(ids[i])
            local id=data and data.crop and tonumber(data.crop.seedId)
            if id==0 or cropTypes[id] then fields=fields+1 end
            if cropTypes[id] then counts[id]=(counts[id] or 0)+1 end
        end
    end
    local speed=L_HomeBuffManager:getBuff(1048)
    local bonus=L_HomeBuffManager:getBuff(1049)
    local reduction=speed and speed.buffValue or 0
    local extra=bonus and bonus.buffValue or 0
    for _,source in pairs(bonus and bonus.buffSource or {}) do
        if source.techId==2007501 then extra=extra*2;break end
    end
    local out={}
    for id,count in pairs(counts) do
        out[#out+1]=table.concat({'G',id,count},'~')
    end
    table.sort(out)
    out[#out+1]=table.concat({'F',fields,math.floor(reduction*10000+0.5),math.floor(extra*10000+0.5)},'~')
    out[#out+1]=cropRows
    return table.concat(out,'|')
end

local function satiety()
    local store=L_HomeStore.csHomeStore
    local ids=store:GetAllBuildGuidByGroupId(1001)
    if ids.Count~=1 then return end
    local level,cap=store.satietyModule:GetBuildingSatietyScoreInfo(ids[0])
    return "T~"..tostring(level).."~"..tostring(cap)
end

local function orders(items)
    local board=L_HomeStore.csHomeStore.OrderModule.OrderBoardData
    if not board or not board.IsValid or not board.orderList then return end
    local rows={table.concat({"ORDERS",board.endTime,board.refreshTimes,board.orderList.Count},"~")}
    for i=0,board.orderList.Count-1 do
        local order=board.orderList[i]
        local key=order.guid.."_"..order.orderId
        for entry in order.config.orderNeedMaterials:gmatch("[^|]+") do
            local kind,id,qty=entry:match("^(%d+)#(%d+)#(%d+)$")
            if not id then return end
            local tpl=kind=="3" and items:getTplById(tonumber(id))
            local name=tpl and items:getName(tpl) or ("物品"..id)
            if name:find("[|~]") then return end
            rows[#rows+1]=table.concat({"ORDER",key,id,qty,name},"~")
        end
    end
    return table.concat(rows,"|")
end

local function snapshot()
    local home=L_HomeStore
    local production=L_GameTpl:getHomeBuildingProductionTpl()
    local buildings=home:getHomeHubWorkingBuildingInfoListByTabType(1)
    local items=L_GameTpl:getCommonItemTpl()
    local bag=C_BagMgr:getAllItem()
    if not bag or bag.Count==0 or #buildings==0 then return "WAIT" end
    local rows={"HOME"}
    local iter=bag:GetEnumerator()
    while iter:MoveNext() do
        local id=iter.Current.Key
        local tpl=items:getTplById(id)
        if tpl then
            local name=items:getName(tpl)
            if name and not name:find("[|~]") then
                local count=C_BagMgr:getItemNumByItemId(id)
                rows[#rows+1]=name.."~"..count
            end
        end
    end
    for id=700,708 do
        local item=L_ItemManager:parseItem(10,id)
        rows[#rows+1]=item.name.."~"..item.num
        local limit=L_PlayerStore:getElementCurrencyMaxNum(id)
        rows[#rows+1]="L~"..item.name.."~"..(limit or 0)
    end
    for i,entry in ipairs(buildings) do
        local data=home:getCsHomeBuildDataByGuid(entry.guid)
        if not data then return "WAIT" end
        local name=home:getHomeBuildingName(entry.guid)
        local tpl=production:getTplById(home:getHomeBuildingConfigId(data))
        local queues=home:getHomeBuildProductDataList(data)
        local capacity=tpl and queues and tpl.productionQueueNum or 0
        rows[#rows+1]=table.concat({"B",i,name,capacity,entry.guid},"~")
        for _,q in ipairs(queues or {}) do
            local state=L_ProductManager:getProductState(entry.guid,q.guid)
            rows[#rows+1]=table.concat({"Q",i,q.guid,q.productId,q.finishCount,q.totalCount,state or 0},"~")
            if name=="磨坊" and q.specialItems and q.specialItems.Count==1 then
                local raw=items:getTplById(q.specialItems[0].itemId)
                if raw then rows[#rows+1]=table.concat({"M",i,q.guid,items:getName(raw)},"~") end
            end
            if (name=="料理铺" or name=="烹饪锅") and q.specialItems then
                for j=0,q.specialItems.Count-1 do
                    local mat=q.specialItems[j]
                    local raw=items:getTplById(mat.itemId)
                    if raw then rows[#rows+1]=table.concat({"C",i,q.guid,items:getName(raw),mat.itemNum},"~") end
                end
            end
        end
    end
    local ok,box=pcall(storedSeeds)
    if not ok or not box then ok,box=pcall(cropBox) end
    if ok and box then rows[#rows+1]=box end
    local farmOk,farm=pcall(farmData)
    if farmOk and farm then rows[#rows+1]=farm end
    local got,score=pcall(satiety)
    if got and score then rows[#rows+1]=score end
    local eggOk,eggs=pcall(eggStock)
    if eggOk then rows[#rows+1]=eggs end
    local orderOk,ordersData=pcall(orders,items)
    if orderOk and ordersData then rows[#rows+1]=ordersData end
    rows[#rows+1]="END"
    return table.concat(rows,"|")
end
-- Require three matching samples across separate frames. Never infer a
-- successful claim from a completed queue or a change in bag count alone.
local previous, matches, nextRead = nil, 0, 0
return function()
    local now = CS.UnityEngine.Time.realtimeSinceStartup
    if now < nextRead then return "WAIT" end
    nextRead = now + (worker and 0.09 or 0.3)
    local result = snapshot()
    if result == "WAIT" then
        previous, matches = nil, 0
        return "WAIT"
    end
    matches = result == previous and matches + 1 or 1
    previous = result
    if matches < 3 then return "WAIT" end
    matches = 0
    nextRead = now + (worker and 0.14 or 1.5)
    return tostring(now) .. "#" .. result
end
