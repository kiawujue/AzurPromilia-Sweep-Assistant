-- Inserted into the persistent preview object. A pin owns its canvas and
-- heartbeat so hiding routes or opening the map cannot cancel the selection.
do
    local path=folder..'waypoint.status'
    local pin,render,stamp,seen,lastError
    local nextRead=0
    function v.clearPin()
        local old=pin
        pin=nil
        if not old then return end
        if old.bound then pcall(function() U.Canvas.preWillRenderCanvases('-',render) end) end
        if alive(old.hud) then U.Object.Destroy(old.hud) end
        if alive(old.font) then U.Object.Destroy(old.font) end
    end
    local function failPin(err)
        v.clearPin()
        lastError=tostring(err):gsub('[\t\r\n]',' '):sub(1,180)
        nextRead=U.Time.realtimeSinceStartup+2
    end
    local function setup(p)
        p.hud=U.GameObject('KiboWaypoint')
        local canvas=p.hud:AddComponent(typeof(U.Canvas))
        canvas.renderMode=U.RenderMode.ScreenSpaceOverlay
        canvas.sortingOrder=110
        p.rect=p.hud:GetComponent(typeof(U.RectTransform))
        p.font=U.Font.CreateDynamicFontFromOSFont('Microsoft YaHei',18)
        assert(alive(p.font),'Microsoft YaHei font unavailable')
        local function label(size,width)
            local obj=U.GameObject('WaypointLabel')
            local t=obj:AddComponent(typeof(U.UI.Text))
            t.transform:SetParent(p.hud.transform,false)
            t.raycastTarget=false
            t.supportRichText=false
            t.font=p.font
            t.fontSize=size
            t.alignment=U.TextAnchor.MiddleCenter
            t.color=U.Color(1,.88,.35,1)
            local outline=obj:AddComponent(typeof(U.UI.Outline))
            outline.effectColor=U.Color(.04,.09,.16,1)
            outline.effectDistance=U.Vector2(1.5,-1.5)
            local rect=t.rectTransform
            rect.anchorMin=U.Vector2(0,0)
            rect.anchorMax=U.Vector2(0,0)
            rect.sizeDelta=U.Vector2(width,42)
            return t
        end
        p.icon,p.caption=label(26,48),label(18,560)
        U.Canvas.preWillRenderCanvases('+',render)
        p.bound=true
    end
    local function layout()
        local p=pin
        if not p then return end
        local now=U.Time.realtimeSinceStartup
        if now-seen>5 or now-p.updated>2 or not alive(p.hud) then
            v.clearPin()
            return
        end
        if p.frame==U.Time.frameCount then return end
        p.frame=U.Time.frameCount
        local pos,behind
        if p.map then
            if not alive(p.image) then v.clearPin(); return end
            local point=p.map:WorldToLocal(p.pos)
            pos=U.RectTransformUtility.WorldToScreenPoint(p.cam,p.image:TransformPoint(point))
        else
            local cam=U.Camera.main
            if not alive(cam) then v.clearPin(); return end
            pos=cam:WorldToScreenPoint(p.pos)
            behind=pos.z<=0
        end
        local size=p.rect.rect.size
        local w,h=size.x,size.y
        if w<1 or h<1 or U.Screen.width<1 or U.Screen.height<1 then return end
        local x,y=pos.x*w/U.Screen.width,pos.y*h/U.Screen.height
        local symbol='◆'
        if behind or x<0 or x>w or y<0 or y>h then
            -- Intersect the bearing with an inset screen rectangle. Unity's
            -- projection mirrors both axes when the target is behind the eye.
            local dx,dy=x-w/2,y-h/2
            if behind then dx,dy=-dx,-dy end
            if math.abs(dx)+math.abs(dy)<.001 then dy=-1 end
            local scale=1/math.max(math.abs(dx)/math.max(1,w/2-32),math.abs(dy)/math.max(1,h/2-38))
            x,y=w/2+dx*scale,h/2+dy*scale
            if math.abs(dx)>math.abs(dy) then symbol=dx>0 and '→' or '←'
            else symbol=dy>0 and '↑' or '↓' end
        end
        if p.icon.text~=symbol then p.icon.text=symbol end
        p.icon.rectTransform.anchoredPosition=U.Vector2(x,y)
        local margin=math.min(w/2,p.half)
        local top=y+38
        if top>h-18 then top=y-34 end
        p.caption.rectTransform.anchoredPosition=U.Vector2(math.min(w-margin,math.max(margin,x)),top)
    end
    render=function()
        local ok,err=pcall(layout)
        if not ok then failPin(err) end
    end
    local function update(world,state,player,page)
        local now=U.Time.realtimeSinceStartup
        if now<nextRead then return end
        nextRead=now+.09
        lastError=nil
        if (state~='play' and state~='map') or not S.IO.File.Exists(path) then
            v.clearPin()
            return
        end
        local ok,text=pcall(function() return S.IO.File.ReadAllText(path) end)
        if not ok then return end
        local id,scene,x,y,z,name=text:match('^(%d+) (%d+) (%S+) (%S+) (%S+) (.+)$')
        scene,x,z=tonumber(scene),tonumber(x),tonumber(z)
        local flat=y=='-'
        y=flat and player.y or tonumber(y)
        if not (id and scene and x and y and z) then v.clearPin(); return end
        if stamp~=id then stamp,seen=id,now end
        if now-seen>5 then v.clearPin(); return end
        local map,image,cam
        if state=='map' then
            map=field(page,'mapData')
            image=field(page,'m_imgMap')
            if not map or map.sceneId~=scene or not alive(image) then v.clearPin(); return end
            cam=image:GetComponentInParent(typeof(U.Canvas)).rootCanvas.worldCamera
        elseif scene~=world then v.clearPin(); return end
        if not pin or not alive(pin.hud) then
            v.clearPin()
            pin={}
            setup(pin)
        end
        local p=pin
        p.updated,p.map,p.image,p.cam=now,map,image,cam
        p.pos=U.Vector3(x,y,z)
        local distance='跨地图'
        if scene==world then
            local d=math.sqrt((x-player.x)^2+(y-player.y)^2+(z-player.z)^2)
            distance=(flat and '水平 ' or '')..string.format('%.1f m',d)
        end
        local caption=name..'  ·  '..distance
        if p.caption.text~=caption then
            p.caption.text=caption
            p.half=p.caption.preferredWidth/2+10
        end
    end
    function v.updatePin(...)
        local ok,err=pcall(update,...)
        if not ok then failPin(err) end
        return lastError
    end
end
