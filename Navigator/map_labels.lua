local S, U = CS.System, CS.UnityEngine
local stack = S.Enum.GetValues(typeof(CS.Azur.Gameplay.EUIGroup))[0]
return function()
    local page = C_UIMgr.GetTopPage(stack)
    local name = page and (page.pageName or page.name) or ''
    local rows = {math.floor(U.Time.realtimeSinceStartup*1000), name}
    if name=='pageBigMap' or name=='pageWorldAreaMap' then
        local texts=page.gameObject:GetComponentsInChildren(typeof(CS.TMPro.TMP_Text),false)
        for i=0,texts.Length-1 do
            local t=texts[i]
            local tr=t.transform
            local label=t.text
            local parent=tr.parent and tr.parent.parent
            if parent and ((name=='pageBigMap' and label=='世界地图' and parent.name=='btn_upper')
                or (name=='pageWorldAreaMap' and (label=='新芽山谷' or label=='弗利斯城邦')
                    and parent.name=='cellWorldDomainItem(Clone)')) then
                local cam=tr:GetComponentInParent(typeof(U.Canvas)).rootCanvas.worldCamera
                local p=U.RectTransformUtility.WorldToScreenPoint(cam,tr.position)
                rows[#rows+1]=table.concat({label,math.floor(p.x+0.5),math.floor(U.Screen.height-p.y+0.5)},',')
            end
        end
    end
    return table.concat(rows,'|')
end
