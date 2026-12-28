-- Inserted in the game-side reader. Route data is plain text, never Lua.
do
    local folder=__PROFILE__
    local key='KiboRoutePreview'
    local function create()
        local v={folder=folder,nextCheck=0,version=6}
        local scene,render
        local function alive(obj)
            return obj and L_CommonUtil.isValid(obj)
        end
        local function clear()
            local old=scene
            scene=nil
            if not old then return end
            if old.bound then pcall(function() U.Canvas.preWillRenderCanvases('-',render) end) end
            for _,leg in pairs(old.legs) do
                for _,mesh in ipairs(leg.meshes) do
                    pcall(function() U.Object.Destroy(mesh) end)
                end
            end
            if old.commands then pcall(function() old.commands:Release() end) end
            if old.surface then pcall(function() old.surface:Release() end) end
            for _,name in ipairs({'hud','surface','solid','font'}) do
                pcall(function()
                    local obj=old[name]
                    if alive(obj) then U.Object.Destroy(obj) end
                end)
            end
        end
        function v.dispose()
            clear()
            if rawget(_G,key)==v then rawset(_G,key,nil) end
        end
        local function fail(err)
            clear()
            v.error=tostring(err):gsub('[\t\r\n]',' '):sub(1,180)
            v.nextCheck=U.Time.realtimeSinceStartup+3
        end
        local function caption(m,active)
            if m.active==active then return end
            m.text.text=m.name..(active and '(导航中)' or '')
            m.width=m.text.preferredWidth+6
            m.text.color=active and scene.green or m.color
            m.active=active
        end
        local function target(id)
            local s=scene
            if s.active then caption(s.active,false) end
            s.target=id
            s.active=s.byId[s.aliases[id] or id]
            if s.active then caption(s.active,true) end
        end
        -- This game's world pass can omit built-in transparent renderers.
        -- Use the live camera's exact 3D projection for a dedicated mesh pass.
        -- The canvas composites the finished texture, never screen-space lines.
        local function renderWorld(s,cam,w,h)
            if w<1 or h<1 then return end
            if not s.surface or s.surface.width~=w or s.surface.height~=h then
                if s.surface then
                    s.surface:Release()
                    U.Object.Destroy(s.surface)
                end
                s.surface=U.RenderTexture(w,h,0,U.RenderTextureFormat.ARGB32)
                s.surface:Create()
                s.image.texture=s.surface
                s.targetTexture=U.Rendering.RenderTargetIdentifier(s.surface)
            end
            local cb=s.commands
            cb:Clear()
            cb:SetRenderTarget(s.targetTexture)
            cb:ClearRenderTarget(true,true,s.transparent)
            -- RawImage samples this texture with bottom-left UVs. Applying
            -- Unity's camera-to-texture flip here would mirror the path in Y.
            cb:SetViewProjectionMatrices(cam.worldToCameraMatrix,U.GL.GetGPUProjectionMatrix(cam.projectionMatrix,false))
            for _,leg in pairs(s.legs) do
                for _,mesh in ipairs(leg.meshes) do
                    cb:DrawMesh(mesh,s.identity,s.solid,0,0)
                end
            end
            U.Graphics.ExecuteCommandBuffer(cb)
        end
        local function layout()
            local s=scene
            if not s then return end
            if U.Time.realtimeSinceStartup-v.seen>5 or not alive(s.hud) then
                clear()
                return
            end
            local frame=U.Time.frameCount
            if s.frame==frame then return end
            s.frame=frame
            local cam=U.Camera.main
            if not alive(cam) then return end
            local size=s.canvasRect.rect.size
            local w,h=U.Screen.width,U.Screen.height
            renderWorld(s,cam,w,h)
            local taken={}
            local function place(m)
                local p=cam:WorldToScreenPoint(m.pos)
                local show=p.z>0 and p.x>=0 and p.x<w and p.y>=0 and p.y<h
                if show then
                    local x,y=p.x*size.x/w,p.y*size.y/h+14
                    local half=m.width/2
                    local left,right=math.floor((x-half)/16),math.floor((x+half)/16)
                    local row=math.floor(y/19)
                    while taken[row] do
                        local occupied=false
                        for col=left,right do
                            if taken[row][col] then occupied=true; break end
                        end
                        if not occupied then break end
                        row=row+1
                        y=y+19
                    end
                    taken[row]=taken[row] or {}
                    for col=left,right do taken[row][col]=true end
                    m.rect.anchoredPosition=U.Vector2(x,y)
                end
                if show~=m.show then
                    m.go:SetActive(show)
                    m.show=show
                end
            end
            if s.active then place(s.active) end
            for _,m in pairs(s.byId) do
                if m~=s.active then place(m) end
            end
        end
        render=function()
            local ok,err=pcall(layout)
            if not ok then fail(err) end
        end
        -- Two perpendicular ribbons keep a dash visible from overhead and from
        -- ground level. Batch them by leg rather than creating a renderer per dash.
        local function line(points,color,width,dashed)
            if #points<2 then return end
            local vertices,indices={},{}
            local function upload()
                if #vertices==0 then return end
                local mesh=U.Mesh()
                table.insert(scene.leg.meshes,mesh)
                local positions=S.Array.CreateInstance(typeof(U.Vector3),#vertices)
                local colors=S.Array.CreateInstance(typeof(U.Color),#vertices)
                local triangles=S.Array.CreateInstance(typeof(S.Int32),#indices)
                local tint=scene.linear and color.linear or color
                for i,p in ipairs(vertices) do
                    positions[i-1]=p
                    colors[i-1]=tint
                end
                for i,n in ipairs(indices) do triangles[i-1]=n end
                mesh.vertices=positions
                mesh.colors=colors
                mesh.triangles=triangles
                mesh:RecalculateBounds()
                vertices,indices={},{}
            end
            local function ribbon(a,b,side)
                local n=#vertices
                vertices[n+1],vertices[n+2]=a-side,a+side
                vertices[n+3],vertices[n+4]=b-side,b+side
                for _,j in ipairs({0,1,2,2,1,3}) do indices[#indices+1]=n+j end
            end
            local length=0
            for i=2,#points do
                local a,b=points[i-1],points[i]
                local delta=b-a
                local distance=delta.magnitude
                if distance>0.0001 then
                    local dir=delta.normalized
                    local axis=math.abs(dir.y)>0.98 and U.Vector3(1,0,0) or U.Vector3(0,1,0)
                    local side=U.Vector3.Cross(dir,axis).normalized*(width/2)
                    local up=U.Vector3.Cross(dir,side)
                    -- Preserve dash phase across curve samples and short turns.
                    local start=dashed and -(length%4.5) or 0
                    while start<distance do
                        local lo,hi=math.max(0,start),dashed and math.min(distance,start+3) or distance
                        if hi>lo then
                            local p,q=a+dir*lo,a+dir*hi
                            ribbon(p,q,side)
                            ribbon(p,q,up)
                            if #vertices>=4096 then upload() end
                        end
                        if not dashed then break end
                        start=start+4.5
                    end
                    length=length+distance
                end
            end
            upload()
        end
        local function marker(id,kind,pos,name)
            local s=scene
            local color=assert(s.colors[kind])
            local top=U.Vector3(pos.x,pos.y+0.85,pos.z)
            line({pos,top},color,0.38)
            local obj=U.GameObject('RouteLabel')
            local label=obj:AddComponent(typeof(U.UI.Text))
            label.transform:SetParent(s.hud.transform,false)
            table.insert(s.leg.objects,obj)
            label.font=s.font
            label.fontSize=14
            label.alignment=U.TextAnchor.MiddleCenter
            label.raycastTarget=false
            label.supportRichText=false
            local outline=obj:AddComponent(typeof(U.UI.Outline))
            outline.effectColor=U.Color(0,0,0,0.9)
            outline.effectDistance=U.Vector2(1,-1)
            local rect=label.rectTransform
            rect.anchorMin=U.Vector2(0,0)
            rect.anchorMax=U.Vector2(0,0)
            rect.sizeDelta=U.Vector2(math.max(210,#name*7+84),26)
            local m={go=obj,text=label,pos=top,name=name,color=color,rect=rect,show=false}
            obj:SetActive(false)
            s.byId[id]=m
            table.insert(s.leg.ids,id)
            local selected=id==(s.aliases[s.target] or s.target)
            if selected then s.active=m end
            caption(m,selected)
        end
        local function setup()
            local s=scene
            -- Route anchors are often on or below the grass. Render at the
            -- authored height, after terrain, without writing to scene depth.
            local shader=U.Shader.Find('Hidden/Internal-Colored')
            assert(alive(shader),'3D route shader unavailable')
            s.solid=U.Material(shader)
            s.linear=U.QualitySettings.activeColorSpace==U.ColorSpace.Linear
            s.solid:SetInt('_ZTest',8) -- Always
            s.solid:SetInt('_ZWrite',0)
            s.solid:SetInt('_Cull',0)
            s.solid.renderQueue=3990
            s.solid.color=U.Color(1,1,1,1)
            s.colors={B=U.Color(0.16,0.57,1,1),R=U.Color(1,0.23,0.2,1),O=U.Color(1,0.69,0.10,1)}
            s.colors.P=U.Color(1,152/255,241/255,1)
            s.colors.D=U.Color(0.68,0.75,0.82,1)
            s.green=U.Color(0.2,1,0.35,1)
            s.yellow,s.aqua=U.Color(1,228/255,131/255,1),U.Color(134/255,1,241/255,1)
            s.font=U.Font.CreateDynamicFontFromOSFont('Microsoft YaHei',14)
            assert(alive(s.font),'Microsoft YaHei font unavailable')
            s.hud=U.GameObject('KiboRouteLabels')
            local canvas=s.hud:AddComponent(typeof(U.Canvas))
            canvas.renderMode=U.RenderMode.ScreenSpaceOverlay
            canvas.sortingOrder=100
            s.canvasRect=s.hud:GetComponent(typeof(U.RectTransform))
            local plane=U.GameObject('RouteComposite')
            s.image=plane:AddComponent(typeof(U.UI.RawImage))
            s.image.raycastTarget=false
            local rect=s.image.rectTransform
            rect:SetParent(s.hud.transform,false)
            rect.anchorMin=U.Vector2(0,0)
            rect.anchorMax=U.Vector2(1,1)
            rect.offsetMin=U.Vector2(0,0)
            rect.offsetMax=U.Vector2(0,0)
            s.commands=U.Rendering.CommandBuffer()
            s.transparent=U.Color(0,0,0,0)
            s.identity=U.Matrix4x4.identity
            U.Canvas.preWillRenderCanvases('+',render)
            s.bound=true
        end
        local function buildLeg(data)
            local s=scene
            local points,dashed,mixed,unknown={},false,false,false
            local function flush()
                line(points,unknown and s.colors.D or mixed and s.colors.P or dashed and s.aqua or s.yellow,0.24,dashed)
                points={}
            end
            for row in data:gmatch('[^\r\n]+') do
                local op=row:sub(1,1)
                if op=='L' then
                    flush()
                    unknown=row=='L 4'
                    dashed=unknown or row=='L 1' or row=='L 3'
                    mixed=row=='L 2' or row=='L 3'
                elseif op=='P' then
                    local x,y,z=row:match('^P (%S+) (%S+) (%S+)$')
                    points[#points+1]=U.Vector3(tonumber(x),tonumber(y),tonumber(z))
                elseif op=='M' then
                    flush()
                    local id,kind,x,y,z,name=row:match('^M (%S+) ([BRODP]) (%S+) (%S+) (%S+) (.+)$')
                    marker(id,kind,U.Vector3(tonumber(x),tonumber(y),tonumber(z)),name)
                    s.batch=s.batch+1
                    if s.batch%12==0 then coroutine.yield() end
                end
            end
            flush()
        end
        -- An edit normally changes only the two legs touching one knot.
        -- Keep all other renderers, text objects, materials and the event binding.
        local function refresh(rows)
            local s=scene
            local wanted,order={},{}
            -- Retain every navigation ID, but draw a shared bend only once.
            -- Deduplicate before comparing legs so deleting the owner moves
            -- the marker to the next surviving leg on a partial refresh.
            local markers={}
            s.aliases={}
            local data=('\n'..rows..'\nG '):gsub('\nM (%S+) O (%S+ %S+ %S+) 顶点%f[\n]',function(id,pos)
                if markers[pos] then
                    s.aliases[id]=markers[pos]
                    return ''
                end
                markers[pos]=id
            end)
            target(s.target)
            local cursor=1
            while true do
                local _,first,id=data:find('\nG (%S+)\n',cursor)
                if not first then break end
                cursor=assert(data:find('\nG ',first,true))
                wanted[id]=data:sub(first+1,cursor-1)
                order[#order+1]=id
            end
            for id,leg in pairs(s.legs) do
                if not leg.complete or leg.data~=wanted[id] then
                    for _,k in ipairs(leg.ids) do
                        if s.active==s.byId[k] then s.active=nil end
                        s.byId[k]=nil
                    end
                    for _,obj in ipairs(leg.objects) do
                        if alive(obj) then obj:SetActive(false); U.Object.Destroy(obj) end
                    end
                    for _,mesh in ipairs(leg.meshes) do U.Object.Destroy(mesh) end
                    s.legs[id]=nil
                end
            end
            s.batch=0
            for _,id in ipairs(order) do
                if not s.legs[id] then
                    local leg={data=wanted[id],objects={},ids={},meshes={}}
                    s.legs[id]=leg
                    s.leg=leg
                    buildLeg(leg.data)
                    leg.complete=true
                    s.leg=nil
                end
            end
        end
        local function tick(w,state,now)
            if state~='play' then clear(); return end
            if now>=v.nextCheck then
                v.nextCheck=now+(scene and 0.08 or 0.2)
                local path=folder..'preview.status'
                local file=S.IO.File
                if not file.Exists(path) then
                    clear()
                    v.error=nil
                    return
                end
                local rev,id,stamp=file.ReadAllText(path):match('^(%d+) (%S+) (%d+)$')
                if not stamp then clear(); return end
                if stamp~=v.stamp then v.stamp=stamp; v.seen=now end
                if now-v.seen>5 then clear(); return end
                if not scene or scene.rev~=rev or scene.world~=w or not alive(scene.hud) then
                    if rev==v.other and w==v.otherWorld then clear(); return end
                    local data=file.ReadAllText(folder..'preview.route')
                    local version,map,rows=data:match('^(%d+)\n(%d+)\n(.*)$')
                    if version~=rev then return end
                    v.error=nil
                    if tonumber(map)~=w then
                        clear()
                        v.other,v.otherWorld=rev,w
                        return
                    end
                    v.other=nil
                    if not scene or scene.world~=w or not alive(scene.hud) then
                        clear()
                        scene={world=w,legs={},byId={},aliases={}}
                        setup()
                    end
                    scene.rev=rev
                    target(id)
                    scene.builder=coroutine.create(function() refresh(rows) end)
                elseif scene.target~=id then
                    target(id)
                end
            end
            if scene and scene.builder then
                local ok,err=coroutine.resume(scene.builder)
                if not ok then error(err) end
                if coroutine.status(scene.builder)=='dead' then scene.builder=nil end
            end
        end
        function v.update(w,state,now)
            local ok,err=pcall(tick,w,state,now)
            if not ok then fail(err) end
            return v.error
        end
        return v
    end
    local v=rawget(_G,key)
    if v and (v.folder~=folder or v.version~=6) then v.dispose(); v=nil end
    if not v then v=create(); rawset(_G,key,v) end
    local err=v.update(world,mode,U.Time.realtimeSinceStartup)
    if err then emit('PREVIEWERR',err) end
end
