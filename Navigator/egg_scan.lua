-- Classify only named KiboEgg spawners, using kibo.eggprobe's colour groups.
local U=CS.UnityEngine
local tableEgg=CS.Azur.Gameplay.Table.TDPetEggTable
local elements={}
for _,el in ipairs({'火','水','冰','风','木','地','雷','光','暗'}) do
    elements[el]=true
end
local function classify(sp)
    local item=sp.resourceId
    if item==550001 or item==550018 then return 'EggPlain' end
    if item==550002 or item==550019 then return 'EggRare' end
    local pet=tableEgg.GetDataByWorldItemId(item)
    if not pet or pet.id<=0 or pet.worldItemId~=item or pet.name==nil then return end
    local name=tostring(pet.name):gsub(':%s*%-?%d+%s*$',''):gsub('%s+$','')
    if name=='普通的恩赞奇波蛋' or name=='普通奇波蛋' then return 'EggPlain' end
    local el=name:match('^普通奇波蛋·%s*(.+)$') or name:match('^(.+)蛋$')
    if elements[el] then return 'EggElement' end
    if name~='' and name~='未识别蛋种' then return 'EggSpecial' end
end

local layer=CS.System.Enum.GetValues(typeof(CS.Azur.Gameplay.EUIGroup))[0]
local function result()
    local page=C_UIMgr.GetTopPage(layer)
    if not page then return end
    local name=page.pageName or page.name
    if not name or name=='pageMainCity' or name=='pageMainMenu' or name=='pageBigMap'
        or name=='pageCommonTip' or not page.gameObject then return end
    local texts=page.gameObject:GetComponentsInChildren(typeof(CS.TMPro.TMP_Text),false)
    for i=0,texts.Length-1 do
        local t=texts[i]
        local label=t.text:gsub('<[^>]+>',''):gsub('%s','')
        if t.enabled and (label:find('点击空白',1,true) or label:find('点击任意',1,true)
            or label:find('轻触空白',1,true) or label:find('轻触任意',1,true)) then
            local tr=t.transform
            local cam=tr:GetComponentInParent(typeof(U.Canvas)).rootCanvas.worldCamera
            local p=U.RectTransformUtility.WorldToScreenPoint(cam,tr.position)
            return table.concat({name,math.floor(p.x+.5),math.floor(U.Screen.height-p.y+.5)},',')
        end
    end
end
return {names={'KiboEgg'},classify=classify,result=result}
