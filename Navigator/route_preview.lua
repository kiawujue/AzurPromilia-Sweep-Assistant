-- Inserted in the game-side reader. Route data is plain text, never Lua.
do
    local folder=__PROFILE__
    local key='KiboRoutePreview'
    local function create()
        local v={folder=folder,nextCheck=0,version=26}
        local scene,render
        local function alive(obj)
            return obj and L_CommonUtil.isValid(obj)
        end
        -- WAYPOINT
        local function clear()
            if v.driver then v.driver.stop('已停止') end
            local old=scene
            scene=nil
            if not old then return end
            if old.bound then pcall(function() U.Canvas.preWillRenderCanvases('-',render) end) end
            for _,leg in pairs(old.legs) do
                for _,mesh in ipairs(leg.meshes) do
                    pcall(function() U.Object.Destroy(mesh) end)
                end
            end
            for _,mesh in ipairs(old.indicators or {}) do
                pcall(function() U.Object.Destroy(mesh) end)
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
            v.clearPin()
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
            s.station=id:gsub(':[^:]+$',':end')
            s.active=s.byId[s.station]
            if s.active and not s.active.kibo then s.active=nil end
            if s.active then caption(s.active,true) end
        end
        -- This game's world pass can omit built-in transparent renderers.
        -- Use the live camera's exact 3D projection for a dedicated mesh pass.
        -- The canvas composites the finished texture, never screen-space lines.
        -- Signed errors are foot minus route. Clip the edge to the
        -- permitted Y interval first, then minimise XZ within that interval.
        -- This also handles sloping segments that enter through an end cap.
        local function intersects(e,x,y,z)
            local dx,dy,dz=x-e.x,y-e.y,z-e.z
            local lo,hi=0,1
            if e.dy==0 then
                if dy<FlightLane.low or dy>FlightLane.high then return false end
            else
                local a,b=(dy-FlightLane.high)/e.dy,(dy-FlightLane.low)/e.dy
                lo,hi=math.max(0,math.min(a,b)),math.min(1,math.max(a,b))
                if lo>hi then return false end
            end
            local t=math.max(lo,math.min(hi,(dx*e.dx+dz*e.dz)*e.inv))
            dx,dz=dx-t*e.dx,dz-t*e.dz
            return dx*dx+dz*dz<=FlightLane.radius^2+1e-6
        end
        local function measure(s)
            local hero=E.ControllingHeroEntity.entity
            local collider=hero.characterMovement.collider
            s.sole,s.landingFoot=nil,nil
            if not collider or not collider.enabled or collider.isTrigger then return end
            local bounds=collider.bounds
            if bounds.size.y<.1 then return end
            local mid=bounds.center
            local foot=U.Vector3(mid.x,bounds.min.y,mid.z)
            if heroSole then foot=heroSole(hero,foot) end
            if hero.data.OnMount or (s.legs.nearby and not s.legs.fixed) then s.landingFoot=foot end
            local x,y,z=foot.x,foot.y,foot.z
            local active=s.legs.fixed or s.legs[(s.target or ''):match('^([^:]+):')]
            s.inside=false
            for _,leg in pairs(s.legs) do
                if (not active or leg==active) and leg.complete and leg.edges then
                    s.sole=foot
                    -- Bounds are expanded once when the route changes. Recheck
                    -- nearby segments every frame at the same pose we draw.
                    local box=leg.box
                    if x>=box.x0 and x<=box.x1 and y>=box.y0 and y<=box.y1
                            and z>=box.z0 and z<=box.z1 then
                        for _,e in ipairs(leg.edges) do
                            if intersects(e,x,y,z) then
                                s.inside=true
                                return
                            end
                        end
                    end
                end
            end
        end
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
            local zone=s.legs.fixed and s.legs.fixed.zone
            local nearby=not s.legs.fixed and s.legs.nearby
            if s.indicators or zone or nearby then measure(s) end
            for _,leg in pairs(s.legs) do
                if not leg.nearby then
                    for _,mesh in ipairs(leg.meshes) do
                        if not zone or mesh~=zone.inside and mesh~=zone.outside and mesh~=zone.core then
                            cb:DrawMesh(mesh,s.identity,s.solid,0,0)
                        end
                    end
                end
            end
            if s.landingFoot and (zone or nearby) then
                local foot=s.landingFoot
                local function drawZone(z,preview)
                    local dx,dy,dz=foot.x-z.pos.x,foot.y-z.pos.y,foot.z-z.pos.z
                    local flat=dx*dx+dz*dz
                    local distance2=flat+dy*dy
                    if preview and distance2>15*15 then return end
                    local inside
                    if z.height==0 then
                        inside=distance2<=z.radius^2
                    else
                        inside=flat<=z.radius^2 and dy>=z.bottom and dy<=z.height
                            and (not z.core or flat>(z.inner+1e-9)^2)
                    end
                    if z.core then cb:DrawMesh(z.core,z.matrix or s.identity,s.solid,0,0) end
                    cb:DrawMesh(inside and z.inside or z.outside,z.matrix or s.identity,s.solid,0,0)
                end
                if zone then drawZone(zone,false)
                elseif nearby.complete then
                    for _,z in ipairs(nearby.nearby or {}) do drawZone(z,true) end
                end
            end
            if s.indicators and s.sole then
                cb:DrawMesh(s.indicators[s.inside and 1 or 2],U.Matrix4x4.Translate(s.sole),s.solid,0,0)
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
            if v.driver then v.driver.frame() end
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
        local function line(points,color,width,dashed,meshes,breaks)
            if #points<2 then return end
            local vertices,indices={},{}
            local function upload()
                if #vertices==0 then return end
                local mesh=U.Mesh()
                table.insert(meshes or scene.leg.meshes,mesh)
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
                if distance>0.0001 and not (breaks and breaks[i]) then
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
        -- Shared outline for the moving foot cylinder and arrival zones.
        local function outline(pos,r,low,high,footRing)
            local V=U.Vector3
            local wire,breaks={},{}
            local function circle(point)
                breaks[#wire+1]=true
                for i=0,48 do
                    local a=i*math.pi/24
                    wire[#wire+1]=pos+point(r*math.cos(a),r*math.sin(a))
                end
            end
            circle(function(x,z) return V(x,low,z) end)
            if high>low then
                circle(function(x,z) return V(x,high,z) end)
                if footRing then circle(function(x,z) return V(x,0,z) end) end
                for i=0,3 do
                    local a=i*math.pi/2
                    local p=pos+V(r*math.cos(a),low,r*math.sin(a))
                    breaks[#wire+1]=true
                    wire[#wire+1]=p
                    wire[#wire+1]=p+V(0,high-low,0)
                end
            else
                circle(function(x,y) return V(x,y,0) end)
                circle(function(z,y) return V(0,y,z) end)
            end
            return wire,breaks
        end
        local function corridor(points)
            local s,V=scene,U.Vector3
            local leg,r=s.leg,FlightLane.radius+.000001
            for i=2,#points do
                local a,b=points[i-1],points[i]
                local d=b-a
                if d.sqrMagnitude>1e-8 then
                    if not leg.edges then
                        leg.edges={}
                        leg.box={x0=a.x-r,y0=a.y+FlightLane.low,z0=a.z-r,x1=a.x+r,y1=a.y+FlightLane.high,z1=a.z+r}
                    end
                    local box=leg.box
                    box.x0,box.x1=math.min(box.x0,a.x-r,b.x-r),math.max(box.x1,a.x+r,b.x+r)
                    box.y0,box.y1=math.min(box.y0,math.min(a.y,b.y)+FlightLane.low),math.max(box.y1,math.max(a.y,b.y)+FlightLane.high)
                    box.z0,box.z1=math.min(box.z0,a.z-r,b.z-r),math.max(box.z1,a.z+r,b.z+r)
                    local flat=d.x*d.x+d.z*d.z
                    leg.edges[#leg.edges+1]={x=a.x,y=a.y,z=a.z,dx=d.x,dy=d.y,dz=d.z,
                        inv=flat>0 and 1/flat or 0}
                end
            end
            if s.indicators then return end
            -- Express the route relative to the feet, reversing the
            -- foot-minus-route limits. Cache both tints once per scene.
            local wire,breaks=outline(V(0,0,0),FlightLane.radius,-FlightLane.high,-FlightLane.low,true)
            s.indicators={}
            line(wire,U.Color(.17,1,.36,.82),.021,false,s.indicators,breaks)
            line(wire,U.Color(1,.21,.19,.82),.021,false,s.indicators,breaks)
        end
        -- All idle markers of the same shape share two local-space meshes.
        -- The owning leg releases these meshes on edits and scene changes.
        local function landing(row)
            local kind,x,y,z,r,h,inner=row:match('^Z ([SC]) (%S+) (%S+) (%S+) (%S+) (%S+) ?(%S*)$')
            x,y,z,r,h=tonumber(x),tonumber(y),tonumber(z),tonumber(r),tonumber(h)
            if not (x and y and z and r and r>0 and r<=12 and h and
                    (kind=='S' and h==0 or kind=='C' and h>0 and h<=12)) then return end
            inner=inner=='' and 0 or tonumber(inner)
            if not inner or inner<0 or inner>=r or (inner>0 and kind~='C') then return end
            local leg,V=scene.leg,U.Vector3
            local preview=leg==scene.legs.nearby
            if leg.zone or (not preview and leg~=scene.legs.fixed) then return end
            local pos=V(x,y,z)
            local shape=kind..':'..r..':'..h..':'..inner
            local zone={pos=pos,radius=r,height=h,bottom=FlightLane.bottom(r,h),inner=inner}
            if preview then
                leg.nearby=leg.nearby or {}
                leg.shapes=leg.shapes or {}
                leg.nearby[#leg.nearby+1]=zone
                zone.matrix=U.Matrix4x4.Translate(pos)
                local cached=leg.shapes[shape]
                if cached then
                    zone.inside,zone.outside,zone.core=cached.inside,cached.outside,cached.core
                    return
                end
                leg.shapes[shape]=zone
            else leg.zone=zone end
            local wire,breaks=outline(preview and V(0,0,0) or pos,r,zone.bottom,h)
            local function tint(color)
                line(wire,color,.038,false,leg.meshes,breaks)
                return leg.meshes[#leg.meshes]
            end
            zone.outside=tint(U.Color(1,.72,.16,.75))
            zone.inside=tint(U.Color(.17,1,.36,.9))
            if inner>0 then
                wire,breaks=outline(preview and V(0,0,0) or pos,inner,0,h)
                zone.core=tint(U.Color(1,.2,.14,.90))
            end
        end
        local function marker(id,kind,pos,name)
            local s=scene
            local color=s.colors.O
            if kind=='H' then
                if name:match('^普通蛋') then color=U.Color(1,1,1,1)
                elseif name:match('^元素蛋') then color=U.Color(.72,.42,1,1)
                elseif name:match('^稀有普通蛋') then color=U.Color(.2,.55,1,1)
                elseif name:match('^特殊蛋') then color=U.Color(1,.2,.2,1) end
            end
            local top=U.Vector3(pos.x,pos.y+0.85,pos.z)
            if kind=='K' then line({pos,top},color,0.38) end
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
            local m={go=obj,text=label,pos=top,name=name,color=color,rect=rect,show=false,kibo=kind=='K'}
            obj:SetActive(false)
            s.byId[id]=m
            table.insert(s.leg.ids,id)
            local selected=m.kibo and id==s.station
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
            s.colors.P=U.Color(174/255,96/255,1,1)
            s.colors.D=U.Color(0.68,0.75,0.82,1)
            s.green=U.Color(0.2,1,0.35,1)
            s.colors.G=s.green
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
            local flightColor
            local mixedLeg=false
            local function flush()
                local color=flightColor or (unknown and s.colors.D or mixed and s.colors.P or dashed and s.aqua or s.yellow)
                if flightColor==s.colors.B and #points>=2 then corridor(points) end
                if mixedLeg or mixed then
                    line(points,s.colors.P,.105,true)
                else
                    line(points,color,flightColor==s.green and .19 or flightColor and .105 or .24,dashed)
                end
                points={}
            end
            for row in data:gmatch('[^\r\n]+') do
                local op=row:sub(1,1)
                if row=='Q mixed' then mixedLeg=true
                elseif op=='L' then
                    flush()
                    unknown=row=='L 4'
                    flightColor=({['L 5']=s.colors.B,['L 6']=s.green,['L 7']=s.colors.R,['L 8']=s.green})[row]
                    dashed=unknown or row=='L 1' or row=='L 3' or row=='L 5' or row=='L 7' or row=='L 8'
                    mixed=row=='L 2' or row=='L 3'
                elseif op=='P' then
                    local x,y,z=row:match('^P (%S+) (%S+) (%S+)$')
                    points[#points+1]=U.Vector3(tonumber(x),tonumber(y),tonumber(z))
                elseif op=='Z' then
                    flush()
                    landing(row)
                elseif op=='M' then
                    flush()
                    -- Only Kibo and chest endpoints have captions.
                    local id,kind,x,y,z,name=row:match('^M (%S+:end) ([KH]) (%S+) (%S+) (%S+) (.+)$')
                    if id then marker(id,kind,U.Vector3(tonumber(x),tonumber(y),tonumber(z)),name) end
                end
            end
            flush()
        end
        -- An edit normally changes only the two legs touching one knot.
        -- Keep all other renderers, text objects, materials and the event binding.
        local function refresh(rows)
            local s=scene
            local wanted,order={},{}
            local data='\n'..rows..'\nG '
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
                    s.batch=s.batch+1
                    if s.batch%8==0 then coroutine.yield() end
                end
            end
        end
        local function tick(w,state,now,liveRows)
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
                if liveRows==false then clear(); return end
                local header=liveRows and v.liveHeader
                if not header then
                    local ok,data=pcall(function() return file.ReadAllText(path) end)
                    if not ok then return end
                    header=data
                end
                local rev,id,stamp=header:match('^(%d+) (%S+) (%d+)$')
                if not stamp then clear(); return end
                if stamp~=v.stamp then v.stamp=stamp; v.seen=now end
                if now-v.seen>5 then clear(); return end
                if liveRows then rev=liveRows end
                if not scene or scene.rev~=rev or scene.world~=w or not alive(scene.hud) then
                    if rev==v.other and w==v.otherWorld then clear(); return end
                    local map,rows=w,liveRows
                    if not rows then
                        local ok,data=pcall(function() return file.ReadAllText(folder..'preview.route') end)
                        if not ok then return end
                        local version
                        version,map,rows=data:match('^(%d+)\n(%d+)\n(.*)$')
                        if version~=rev then return end
                    end
                    v.error=nil
                    if tonumber(map)~=w then
                        clear()
                        v.other,v.otherWorld=rev,w
                        return
                    end
                    v.other=nil
                    if not scene or scene.world~=w or not alive(scene.hud) then
                        clear()
                        scene={world=w,legs={},byId={}}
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
        function v.update(w,state,now,liveRows)
            local ok,err=pcall(tick,w,state,now,liveRows)
            if not ok then fail(err) end
            return v.error
        end
        return v
    end
    local v=rawget(_G,key)
    if v and (v.folder~=folder or v.version~=26) then v.dispose(); v=nil end
    if not v then v=create(); rawset(_G,key,v) end
    local liveRows
    -- DYNAMIC_PREVIEW
    local err=v.update(world,mode,U.Time.realtimeSinceStartup,liveRows)
    local pinError=v.updatePin(world,mode,player,page)
    if pinError then emit('PINERR',pinError) end
    if err then emit('PREVIEWERR',err) end
end
