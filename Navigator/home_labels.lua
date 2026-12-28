-- Read-only coordinates for the input driver.
local U=CS.UnityEngine
local group=CS.System.Enum.GetValues(typeof(CS.Azur.Gameplay.EUIGroup))[0]
local icons, pending={},{}
local function atlas(img)
    if not img or not img.sprite then return end
    local r=img.sprite.rect
    return table.concat({img.mainTexture:GetInstanceID(),r.x,r.y,r.width,r.height},':')
end
local function foodIcons()
    local items=L_GameTpl:getCommonItemTpl()
    local result={}
    for id,row in pairs(L_GameTpl:getFoodTpl().data) do
        local count=C_BagMgr:getItemNumByItemId(id)
        if row.satietyScore>0 and count>0 then
            local tpl=items:getTplById(id)
            local path=tpl and items:getIcon(tpl)
            if path and not icons[path] and not pending[path] then
                local obj=U.GameObject('FoodReference',typeof(U.RectTransform),typeof(CS.Lens.Framework.UI.LImage))
                U.Object.Destroy(obj,3)
                local img=obj:GetComponent(typeof(CS.Lens.Framework.UI.LImage))
                img:LoadSprite(path)
                pending[path]=img
            end
            if path and pending[path] then
                local ok,key=pcall(atlas,pending[path])
                if ok and key then icons[path]=key pending[path]=nil end
            end
            if path and icons[path] then
                local key=icons[path]..':'..count
                result[key]=result[key] and -1 or id
            end
        end
    end
    return result
end
local function field(o,n) return o:GetType():GetField(n,52):GetValue(o) end
-- Horizontal lists have different viewport widths. Offset hints are never click targets.
local function strip(rows,view)
    local content=view:Find('Content') or view:Find('content')
    if not content then return end
    local cam=view:GetComponentInParent(typeof(U.Canvas)).rootCanvas.worldCamera
    local function edge(tr,x)
        local p=U.RectTransformUtility.WorldToScreenPoint(cam,tr:TransformPoint(U.Vector3(x,0,0)))
        return math.floor(p.x+.5)
    end
    local left,right=edge(view,view.rect.xMin),edge(view,view.rect.xMax)
    local a,b=edge(content,content.rect.xMin),edge(content,content.rect.xMax)
    if left>=0 and right<=U.Screen.width and right>left and b>a then
        rows[#rows+1]=table.concat({'@rail',left,right},',')
        rows[#rows+1]=table.concat({'@travel',math.max(0,left-a),math.max(0,b-right)},',')
    end
end
-- Bind the minus button to the synchronized stack, not a stale screen position.
local function seedWithdraw(root,add)
    local grid=root.transform:Find('board/content/box/grid_box/Viewport/Content')
    local ids=L_HomeStore.csHomeStore:GetAllBuildGuidByGroupId(2017)
    if not grid or grid.childCount~=12 or ids.Count~=1 then return end
    local house=L_HomeStore:getCsHomeBuildDataByGuid(ids[0])
    local stacks=house.auto.seeds
    local items=L_GameTpl:getCommonItemTpl()
    for i=0,stacks.Count-1 do
        local h=grid:GetChild(i):Find('hasItem')
        local seed=stacks[i]
        if h and h.gameObject.activeInHierarchy then
            local q=h:Find('img_num/txt_num'):GetComponent(typeof(CS.TMPro.TMP_Text))
            local name=items:getName(items:getTplById(seed.itemId))
            -- Recycled star icons can still include disabled children.
            local stars=0
            local list=h:Find('starList')
            for j=0,list.childCount-1 do
                if list:GetChild(j).gameObject.activeInHierarchy then stars=stars+1 end
            end
            if name and tonumber(q.text)==seed.itemNum then
                add('@take'..(i+1)..':'..stars..':'..seed.itemNum..'='..name,h:Find('itemMinusBtn'))
            end
        end
    end
end
local function seedCells(bag,add)
    local page=L_UI:getPage('pageHomeCropBox').cls
    local cells=field(page,'m_grid_bagCellIconHomeBagTable')
    local items=L_GameTpl:getCommonItemTpl()
    for i=0,bag.childCount-1 do
        local c=bag:GetChild(i)
        local btn=c:Find('button')
        local cell=cells:GetCellByObject(c.gameObject)
        local data=cell and field(cell,'m_itemData')
        if data and data.itemNum>0 then
            local row=items:getTplById(data.itemId)
            if row then add('@seed'..data.itemNum..'='..items:getName(row),btn,true) end
        end
    end
end
local function productState(root,add)
    local page=L_UI:getPage('pageProduct').cls
    local info=field(page,'m_moduleProductInfo')
    local fm=field(info,'m_formulaModule')
    local items=L_GameTpl:getCommonItemTpl()
    local anchor=root.transform
    add('@building'..page.GuideBuildingGuid,anchor)
    local data=field(fm,'m_materialDataList')
    if data then
        for i=0,data.Count-1 do
            local id=data[i].ItemId
            if id>0 then
                local row=items:getTplById(id)
                if row then add('@mat'..(i+1)..'='..items:getName(row),anchor) end
            end
        end
    end
    local m=field(page,'m_moduleProduct')
    local selected=field(m,'m_selectedEggGuid')
    add('@eggSelected'..tostring(selected),anchor)
    add('@card'..tostring(field(info,'m_cardItemId')),anchor)
    local list=field(m,'m_petEggList')
    if list and list.Count>0 then
        local grid=field(m,'m_produceTargetListEgg')
        for i=0,list.Count-1 do
            local cell=grid:GetCSharpItemById(i)
            if cell and cell:GetGuid()>0 then
                add(':egg'..tostring(cell:GetGuid()),cell.gameObject.transform:Find('AnimRoot/content'))
            end
        end
    end
end
return function()
    local page=C_UIMgr.GetTopPage(group)
    if not page then return 'WAIT' end
    local name=page.pageName or page.name or ''
    local rows={math.floor(U.Time.realtimeSinceStartup*1000),name}
    local seen={}
    local viewport
    local rail
    local function add(label,tr,horizontal)
        if not tr or not tr.gameObject.activeInHierarchy or not label or label=='' or label:find('[,|\r\n]') then return end
        local canvas=tr:GetComponentInParent(typeof(U.Canvas))
        if not canvas then return end
        local cam=canvas.rootCanvas.worldCamera
        local c=tr.rect.center
        local p=U.RectTransformUtility.WorldToScreenPoint(cam,tr:TransformPoint(U.Vector3(c.x,c.y,0)))
        local parent=tr.parent
        while parent do
            if parent.name:lower()=='viewport' then
                if horizontal then rail=parent end
                if not U.RectTransformUtility.RectangleContainsScreenPoint(parent,p,cam) then
                    if horizontal then
                        rows[#rows+1]=table.concat({'~'..label,math.floor(p.x+.5),math.floor(U.Screen.height-p.y+.5)},',')
                    end
                    return
                end
            end
            parent=parent.parent
        end
        local x,y=math.floor(p.x+0.5),math.floor(U.Screen.height-p.y+0.5)
        if x<=0 or y<=0 or x>=U.Screen.width or y>=U.Screen.height then return end
        local value=table.concat({label,x,y},',')
        if not seen[value] then rows[#rows+1]=value seen[value]=true end
    end
    local root=page.gameObject
    if not root then return 'WAIT' end
    -- Working cells hide NO.xx while their clickable parent stays visible.
    local texts=root:GetComponentsInChildren(typeof(CS.TMPro.TMP_Text),name=='PageHomeBuildingManager')
    local foods=name=='pageSatiety' and foodIcons()
    local detail=false
    for i=0,texts.Length-1 do
        local text=texts[i]
        local label=text.text:gsub('<[^>]+>',''):gsub('%s','')
        if name=='PageHomeLevelUp' then
            if text.enabled and (label:find('点击空白',1,true) or label:find('点击任意',1,true)
                or label=='点击继续' or label=='继续' or label=='确定' or label=='确认' or label=='关闭') then
                add('@levelHint',text.transform)
            end
        elseif name=='pageCommonTip' then
            if text.name=='txt_content' then add('@tip='..label,text.transform) end
            if text.name=='txt_content' and label=='本次孵化将消耗普通的星结卡*1，是否确认孵化？' then add('@whiteOnly',text.transform) end
            if label=='确认' then add('@confirm',text.transform) end
            if label=='取消' then add('@cancel',text.transform) end
        elseif name=='pageSelectCard' then
            if text.name=='txt' and text.transform.parent.name=='cardName' then add('='..label,text.transform)
            elseif text.name=='txt_num' then add('?'..label,text.transform.parent)
            elseif label=='使用' then add('@use',text.transform) end
        elseif name=='pageSatiety' then
            local tr=text.transform
            if tr.name=='currentSatiety' then add('@level'..label,tr)
            elseif tr.name=='totalSatiety' then add('@cap'..label:gsub('/',''),tr)
            elseif tr.name=='txt_num' and tonumber(label) then
                local box=tr.parent
                local score=box:Find('satietyBg/satietyScore')
                if score then
                    local images=box:GetComponentsInChildren(typeof(U.UI.Image),false)
                    for j=0,images.Length-1 do
                        if images[j].name=='img_icon' then
                            local id=foods[(atlas(images[j]) or '')..':'..label]
                            if id and id>0 then add('@food'..id,box,true) end
                        end
                    end
                    add('@foodList',box.parent.parent.parent.parent.parent)
                end
            end
        elseif name=='pageHomeCropBox' then
            if label:find('种子$') then add('='..label,text.transform) end
        elseif name=='pageCookSelectMaterial' then
            local tr=text.transform
            if tr.name=='txt_name' and tr.parent.name=='name' then add('='..label,tr)
            elseif tr.name=='txt_num' and tr.parent.name=='content' then
                add('?'..label,tr.parent,true)
                add('@choices',tr.parent.parent.parent.parent.parent.parent)
            elseif label=='使用' then add('@use',tr) end
        elseif name=='PageHomeBuildingManager' then
            local number=label:match('^NO%.(%d+)$')
            if number then add('#'..number,text.transform.parent.parent.parent.parent) end
        elseif name=='pageProduct' then
            local tr=text.transform
            if detail and label~='' then
                add('='..label,tr)
                detail=false
            elseif label:match('^~.+~$') then
                detail=true
            elseif label=='开始孵化' or label=='完成孵化' then
                add('@'..label,tr)
            elseif label=='开始生产' then
                add('@start',tr)
            elseif label:match('^[%d.万]+/%d+$') then
                add('!'..label,tr)
            elseif label=='商品' or label=='全部' then
                local tab=tr.parent.parent
                local icon=tab:Find('img_icon')
                if icon then
                    add('@'..label,icon)
                    if text.text:find('#E0923E') then add('@selected'..label,icon) end
                end
            elseif label~='' and label~='STARLIGHT' then
                local cell=tr
                for j=1,6 do
                    if not cell or cell.name:find('cellProduceTarget') then break end
                    cell=cell.parent
                end
                if cell and cell.name:find('cellProduceTarget') then
                    add(':'..label,cell:Find('AnimRoot/content/btn') or cell:Find('AnimRoot/content') or tr)
                    viewport=cell.parent.parent
                    add('@recipes',viewport)
                end
            end
        elseif label=='家园中枢' and name=='pageMainMenu' then
            local tr=text.transform
            for j=1,6 do
                if not tr or tr.name=='cellButton(Clone)' then break end
                tr=tr.parent
            end
            add(label,tr or text.transform)
        elseif label=='建筑管理' or label=='货品出售' or label=='收获物品' or label=='生产建筑' or label=='牧场' or label=='耕作小屋' or label=='家园采集' then
            add(label,text.transform)
        end
    end
    local function button(key,path)
        local tr=root.transform:Find(path)
        if not tr or not tr.gameObject.activeInHierarchy then return end
        local b=tr:GetComponent(typeof(CS.Lens.Framework.UI.LButton))
        if b and b.enabled then add(key,tr) end
    end
    if name=='PageHomeExchangeOrder' then
        local board=L_HomeStore.csHomeStore.OrderModule.OrderBoardData
        local pageClass=L_UI:getPage(name).cls
        local cells=field(field(pageClass,'m_orderScrollBindCellHomeOrderItemTable'),'m_queryTable')
        add('@refreshes'..board.refreshTimes,root.transform)
        add('@orders'..board.orderList.Count,root.transform)
        -- Submitted cards can leave holes in the visible cell indices.
        local iter=cells:GetEnumerator()
        while iter:MoveNext() do
            local cell=iter.Current.Value
            if cell and field(cell,'m_data') then
                local data=field(cell,'m_data')
                local key=data.guid..'_'..data.orderId
                add('@order'..key,field(cell,'m_btnGamepad').transform)
                add('@refresh'..key,field(cell,'m_btnRefresh').transform)
                add('@submit'..key,field(cell,'m_btnSubmit').transform)
            end
        end
        button('@back','commonTopBar/Board/top/rightLayout/btn_close')
    elseif name=='pageSelectCard' then
        button('@cancel','board/moduleCommonTipMedium/contentRoot/AnimRoot/btn_close')
    elseif name=='pageCookSelectMaterial' then
        button('@cancel','moduleCommonTipMedium/contentRoot/AnimRoot/btn_close')
    elseif name=='pageHomeCenterNew' then
        button('@orders','board/RightBottom/Fx_BtnsRoot/orderBtn/btn_root')
        button('@table','board/RightBottom/Fx_BtnsRoot/satietyBtn/satietyBtn/btn_root')
        button('@farm','board/RightBottom/Fx_BtnsRoot/plantBtn/btn_root')
        button('@manage','board/LeftBottom/AnimRoot/pageHomeBuildingMgrBtn/btnpos/btn')
        button('@building','board/LeftBottom/AnimRoot/pageHomeBuildingMgrBtn/cellHomeCenterRewardTip')
        button('@ranch','board/RightBottom/Fx_BtnsRoot/ranchBtn/ranchIconTipBtn')
        button('@leave','commonTopBar/Board/top/rightLayout/btn_close')
    elseif name=='pageSatiety' then
        button('@back','commonTopBar/Board/top/rightLayout/btn_close')
    elseif name=='pageHomeCropPet' or name=='pageHomeCropBox' then
        local bag=root.transform:Find('board/bottomContent/bag/bagList/Viewport/Content')
        if bag then
            add('@seedList',bag.parent)
            pcall(seedCells,bag,add)
            pcall(seedWithdraw,root,add)
            local priority=root.transform:Find('board/content/cropSeedPriorityChooseModule/btn_Selected')
            local tick=priority and priority:Find('img_Selecteds')
            if tick then
                add(tick.gameObject.activeInHierarchy and '@highOn' or '@highOff',priority)
            end
            button('@dismiss','board/nodeNumberTip/nodeMask')
            button('@deposit','board/nodeNumberTip/offset/moduleSolidBtnMiddle')
            button('@max','board/nodeNumberTip/offset/moduleSelectNumGreyNew/BtnMax')
            local input=root:GetComponentInChildren(typeof(CS.TMPro.TMP_InputField))
            if input then
                add('x'..input.text,input.transform)
                if input.isFocused then add('@focused',input.transform) end
            end
        end
        button('@seeds','board/ani_moduleHomeRewardPanel/moduleHomeRewardPanel/btn_box/btn')
        button('@back','commonTopBar/Board/top/rightLayout/btn_close')
    elseif name=='PageHomeLevelUp' then
        local buttons=root:GetComponentsInChildren(typeof(CS.Lens.Framework.UI.LButton),false)
        for i=0,buttons.Length-1 do
            local b=buttons[i]
            local key=b.name:lower():gsub('_','')
            if b.enabled and (key=='btnclose' or key=='btnclosecommon' or key=='btncontinue'
                or key=='btnconfirm' or key=='btnok') then
                add('@levelClose',b.transform)
            elseif b.enabled and (key=='btnmask' or key=='btnbg' or key=='btnbackground') then
                add('@levelBackdrop',b.transform)
            end
        end
    elseif name=='PageHomeReapRewards' then
        button('@close','board/AimRoot/btn_close_common')
    elseif name=='PageHomeBuildingManager' then
        button('@claim','board/cellHomeCenterHarvestBoxAnimator/Content/Button')
        button('@back','topBarRoot/commonTopBar/Board/top/rightLayout/btn_return')
        local grid=root:GetComponentInChildren(typeof(CS.Lens.Framework.UI.LGridView))
        if grid then
            viewport=grid.transform:Find('Viewport')
            add('@grid',viewport)
        end
    elseif name=='pageProduct' then
        pcall(productState,root,add)
        local materials=root:GetComponentsInChildren(typeof(CS.Lens.Framework.UI.LButton),false)
        local slot=0
        for i=0,materials.Length-1 do
            local cell=materials[i].transform
            if cell.name=='egg_card' then add('@cardPicker',cell)
            elseif cell.name=='img_done_icon' then
                local q=cell.parent
                while q and not q.name:find('^cellProductQueue') do q=q.parent end
                if q and q.parent.name=='queueList' and q:GetSiblingIndex()==0 then
                    add('@firstBasket',cell)
                end
            elseif cell.name=='content' and cell.parent.parent.name:find('^cellProductPetEggItem') then
                viewport=cell.parent.parent.parent.parent
                add('@eggGrid',viewport)
            end
            if cell.name:find('^cellProduceMaterialNew') then
                slot=slot+1
                local num=cell:GetComponentInChildren(typeof(CS.TMPro.TMP_Text))
                if num then add('@swap'..slot,num.transform.parent:Find('btnTransform')) end
            end
        end
        button('@back','commonTopBar/Board/top/rightLayout/btn_close')
        local input=root:GetComponentInChildren(typeof(CS.TMPro.TMP_InputField))
        if input then
            local num=tonumber(input.text)
            if num then add('x'..num,input.transform) end
            if input.isFocused then add('@focused',input.transform) end
            local nodes=root:GetComponentsInChildren(typeof(U.RectTransform),false)
            for i=0,nodes.Length-1 do
                local n=nodes[i].name:lower():gsub('_','')
                if n=='max' or n=='btnmax' or n=='maxbtn' or n=='buttonmax' then
                    add('@max',nodes[i])
                end
            end
        end
    end
    -- Only a vertical gutter stays clear as rows glide past. Never brake
    -- on a horizontal gap that may already contain a tile on the next frame.
    if viewport then
        local content=viewport:Find('Content')
        if content and content.childCount>0 then
            local rect=viewport.rect
            local blocked={}
            for i=0,content.childCount-1 do
                local cell=content:GetChild(i)
                if cell.gameObject.activeInHierarchy then
                    local r=cell.rect
                    local left=viewport:InverseTransformPoint(cell:TransformPoint(U.Vector3(r.xMin,0,0))).x
                    local right=viewport:InverseTransformPoint(cell:TransformPoint(U.Vector3(r.xMax,0,0))).x
                    blocked[#blocked+1]={left-5,right+5}
                end
            end
            local cam=viewport:GetComponentInParent(typeof(U.Canvas)).rootCanvas.worldCamera
            for j=0,96 do
                local x=rect.center.x+math.ceil(j/2)*(j%2==0 and 1 or -1)*rect.width/100
                local free=#blocked>0
                for _,range in ipairs(blocked) do
                    if x>=range[1] and x<=range[2] then free=false break end
                end
                if free then
                    local p=U.RectTransformUtility.WorldToScreenPoint(cam,viewport:TransformPoint(U.Vector3(x,rect.center.y,0)))
                    rows[#rows+1]=table.concat({'@blank',math.floor(p.x+.5),math.floor(U.Screen.height-p.y+.5)},',')
                    break
                end
            end
        end
    end
    if rail then pcall(strip,rows,rail) end
    return table.concat(rows,'|')
end
