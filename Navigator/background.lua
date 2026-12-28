-- Loaded inside the existing game Lua environment. The mailbox contains data only.
do
    local folder=__PROFILE__
    local name='KiboBackground'
    local b=rawget(_G,name)
    if b and (b.folder~=folder or not b.homeQuantity or not b.retryAck) then b.dispose(); b=nil end
    if not b then
        b={folder=folder,physical={},cameraReset=true,homeQuantity=true,retryAck=true}
        local file=S.IO.File
        local cmd,ack=folder..'bg.cmd',folder..'bg.ack'
        local input,keyboard,mouse,submitKeyboard,submitMouse
        local function sender(system,state)
            local methods=typeof(system):GetMethods(S.Enum.Parse(typeof(S.Reflection.BindingFlags),'Public, Static'))
            for i=0,methods.Length-1 do
                local m=methods[i]
                if m.Name=='QueueStateEvent' and m.IsGenericMethodDefinition and m:GetParameters().Length==3 then
                    local q=m:MakeGenericMethod(typeof(state))
                    local invokeFlags=S.Enum.Parse(typeof(S.Reflection.BindingFlags),'Default')
                    local args=S.Array.CreateInstance(typeof(S.Object),3)
                    args[2]=S.Double.Parse('-1')
                    return function(device,value)
                        args[0],args[1]=device,value
                        q:Invoke(nil,invokeFlags,nil,args,nil)
                    end
                end
            end
            error('Unity Input System QueueStateEvent unavailable')
        end
        local function prepare()
            if not submitMouse then
                input=U.InputSystem
                keyboard=input.LowLevel.KeyboardState
                mouse=input.LowLevel.MouseState
                submitKeyboard=sender(input.InputSystem,keyboard)
                submitMouse=sender(input.InputSystem,mouse)
            end
            return b.virtual,b.pointer
        end
        local function getMouse()
            if not b.pointer then
                b.pointer=input.InputSystem.AddDevice('Mouse','KiboLuaMouse',nil)
            end
            local device=assert(b.pointer,'Unity failed to create temporary mouse')
            if not device.enabled then input.InputSystem.EnableDevice(device) end
            assert(device.enabled,'Unity could not enable temporary mouse')
            return device
        end
        local function removeKeyboard()
            if b.virtual then
                input.InputSystem.RemoveDevice(b.virtual)
                b.virtual=nil
            end
        end
        local function getKeyboard()
            if not b.virtual then
                b.virtual=input.InputSystem.AddDevice('Keyboard','KiboLuaKeyboard',nil)
            end
            local device=assert(b.virtual,'Unity failed to create virtual keyboard')
            -- Unity disables devices created while unfocused. Only enable our own.
            if not device.enabled then input.InputSystem.EnableDevice(device) end
            assert(device.enabled,'Unity could not enable temporary keyboard')
            return device
        end
        -- PageBigMap consumes game gestures, independently of Unity UI mouse state.
        local function mapMethod(page,name,arg)
            local flags=S.Enum.Parse(typeof(S.Reflection.BindingFlags),'Public, NonPublic, Instance')
            if not b.mapMethods then
                b.mapMethods={}
                local all=page:GetType():GetMethods(flags)
                for i=0,all.Length-1 do
                    local m=all[i]
                    if m.Name:find('^onUI_drag') then b.mapMethods[m.Name]=m end
                end
            end
            local method=assert(b.mapMethods[name],name..' unavailable')
            local args=S.Array.CreateInstance(typeof(S.Object),1)
            args[0]=arg
            method:Invoke(page,S.Enum.Parse(typeof(S.Reflection.BindingFlags),'Default'),nil,args,nil)
        end
        local dragMethods={
            DragStart='onUI_dragStartHandle',
            Drag='onUI_dragHandle',
            DragEnd='onUI_dragEndHandle'
        }
        local function dragEvent(phase,pos)
            local T=CS.Lens.Gameplay.Tools
            local page=C_UIMgr.GetPage('pageBigMap')
            local now=U.Time.realtimeSinceStartup
            if phase=='DragStart' then
                assert(page and page.bOpen and pos,'Map is not open')
                local flags=S.Enum.Parse(typeof(S.Reflection.BindingFlags),'Public, NonPublic, Instance')
                local image=page:GetType():GetField('m_imgMap',flags):GetValue(page)
                local g=T.Gesture()
                g.fingerId=-1
                g.isOverUI=true
                g.go=image.gameObject
                g.camera=image:GetComponentInParent(typeof(U.Canvas)).rootCanvas.worldCamera
                g.startPosition=pos
                g.position=pos
                g.startActionTime=now
                b.drag={page=page,g=g,time=now}
            end
            local drag=b.drag
            if phase=='DragEnd' then b.drag=nil end
            assert(page and page.bOpen and page==drag.page,'Map changed during drag')
            local g=drag.g
            g.eventType=S.Enum.Parse(typeof(T.ETouchEvent),'On_'..phase)
            g.deltaPosition=pos-g.position
            g.position=pos
            g.actionTime=now-g.startActionTime
            g.deltaTime=math.max(0.001,now-drag.time)
            drag.time=now
            mapMethod(page,dragMethods[phase],g)
        end
        local function release(keepDevices)
            if b.drag then pcall(dragEvent,'DragEnd',b.pos); b.drag=nil end
            if b.keys then
                local kb=b.keys
                b.keys=nil
                pcall(function() submitKeyboard(kb,keyboard()) end)
            end
            if b.buttons then
                local ms=b.buttons
                b.buttons=nil
                pcall(function()
                    local state=mouse()
                    state.position=b.pos or ms.position:ReadValue()
                    submitMouse(ms,state)
                end)
            end
            b.untilTime=nil
            if keepDevices then return end
            if b.pointer then
                local device=b.pointer
                b.pointer=nil
                pcall(function() input.InputSystem.RemoveDevice(device) end)
            end
            pcall(removeKeyboard)
        end

        -- Only mute native devices in this Unity player, never in Windows.
        -- Leave devices which the game already disabled alone.
        local active=folder..'bg.active'
        local function restore()
            for id,d in pairs(b.physical) do
                if pcall(function()
                    if d.added and not d.enabled then input.InputSystem.EnableDevice(d) end
                end) then b.physical[id]=nil end
            end
            if b.isolated then
                b.isolated=nil
                release()
            end
        end
        local function isolate()
            prepare()
            local kb,ms=getKeyboard(),getMouse()
            b.isolated=true
            local devices=input.InputSystem.devices
            local kt,mt=typeof(input.Keyboard),typeof(input.Mouse)
            for i=0,devices.Count-1 do
                local d=devices[i]
                if d~=kb and d~=ms and d.native and d.enabled and
                    (kt:IsInstanceOfType(d) or mt:IsInstanceOfType(d)) then
                    b.physical[d.deviceId]=d
                    input.InputSystem.DisableDevice(d,true)
                end
            end
        end
        -- Unity may change the current device on an input update, even between
        -- consecutive frames of a held key. Do not synthesize another press.
        local function claim()
            if b.virtual and input.Keyboard.current~=b.virtual then b.virtual:MakeCurrent() end
            if b.pointer and input.Mouse.current~=b.pointer then b.pointer:MakeCurrent() end
        end
        function b.afterInput()
            if b.isolated then pcall(claim) end
        end
        local function syncInput(now)
            if not b.bound or now<(b.nextCheck or 0) then return end
            b.nextCheck=now+0.12
            if file.Exists(active) then
                local pid,stamp=file.ReadAllText(active):match('^(%d+) (%d+)$')
                b.pid=b.pid or S.Diagnostics.Process.GetCurrentProcess().Id
                local utc=tonumber(tostring(S.DateTimeOffset.UtcNow:ToUnixTimeMilliseconds()))
                if tonumber(pid)==b.pid and math.abs(utc-tonumber(stamp))<2500 then
                    isolate()
                    return
                end
            end
            restore()
        end
        local function apply(op,list,x,y,w,h)
            local kb,ms=prepare()
            if op=='quantity' then
                -- Virtual key states do not provide TMP with text input.
                -- Only replace digits in the focused home quantity editor.
                local group=S.Enum.GetValues(typeof(CS.Azur.Gameplay.EUIGroup))[0]
                local page=C_UIMgr.GetTopPage(group)
                local name=page and (page.pageName or page.name)
                if list~='-' or not x or x<1 or x>999999 or
                    not ((y==1 and name=='pageHomeCropBox') or (y==2 and name=='pageProduct')) then return end
                local field=page.gameObject:GetComponentInChildren(typeof(CS.TMPro.TMP_InputField))
                if not field or not field.isFocused or tonumber(field.text)~=w then return end
                field.text=tostring(x)
                field:DeactivateInputField()
                return
            end
            if op=='probe' then
                release()
                b.pos=nil
                submitKeyboard(getKeyboard(),keyboard())
                b.untilTime=U.Time.realtimeSinceStartup+0.9
                local test=keyboard()
                test:Press(input.Key.M)
                local pointer=mouse()
                pointer.position=getMouse().position:ReadValue()
                return
            end
            if op=='recenter' then
                -- Retire only our own idle pointer. Never replay a click,
                -- disturb held keys, or move the desktop cursor.
                assert(not b.drag and not b.buttons,'Mouse busy')
                if b.pointer then
                    input.InputSystem.RemoveDevice(b.pointer)
                    b.pointer=nil
                end
                ms=getMouse()
                ms:MakeCurrent()
                b.pos=U.Vector2(U.Screen.width/2,U.Screen.height/2)
                local state=mouse()
                state.position=b.pos
                submitMouse(ms,state)
                b.untilTime=U.Time.realtimeSinceStartup+0.9
                return
            end
            assert(op=='buttons' or op=='point' or op=='turn' or op=='wheel','Bad operation')
            local keys,mask,dragging={},0,false
            for k in list:gmatch('[%w]+') do
                if k=='mapdrag' then dragging=true
                elseif k=='lmb' then mask=mask+1
                elseif k=='rmb' then mask=mask+2
                elseif k=='mmb' then mask=mask+4
                else keys[#keys+1]=S.Enum.Parse(typeof(input.Key),k) end
            end
            if #keys>0 or b.keys then
                kb=getKeyboard()
                local state=keyboard()
                for i=1,#keys do state:Press(keys[i]) end
                b.keys=kb
                submitKeyboard(kb,state)
                if #keys==0 then b.keys=nil end
            end
            if dragging or b.drag then
                if not dragging then dragEvent('DragEnd',b.pos)
                elseif not b.drag then dragEvent('DragStart',b.pos)
                elseif op=='point' then
                    assert(w==U.Screen.width and h==U.Screen.height and x>=0 and x<w and y>=0 and y<h,'Viewport changed')
                    b.pos=U.Vector2(x,h-y)
                    dragEvent('Drag',b.pos)
                end
            elseif mask>0 or b.buttons or op~='buttons' then
                ms=getMouse()
                local state=mouse()
                local pos=b.pos or ms.position:ReadValue()
                if op=='point' then
                    assert(w==U.Screen.width and h==U.Screen.height and x>=0 and x<w and y>=0 and y<h,'Viewport changed')
                    local target=U.Vector2(x,h-y)
                    state.delta=target-pos
                    pos=target
                elseif op=='turn' then
                    if input.Mouse.current~=ms then ms:MakeCurrent() end
                    state.delta=U.Vector2(x,-y)
                    -- Do not leave the gameplay pointer over a map button.
                    pos=mask==0 and U.Vector2(U.Screen.width/2,U.Screen.height/2) or ms.position:ReadValue()
                elseif op=='wheel' then
                    state.scroll=U.Vector2(0,x)
                end
                b.pos=pos
                state.position=pos
                state.buttons=mask
                b.buttons=ms
                submitMouse(ms,state)
                if mask==0 then b.buttons=nil end
            end
            b.untilTime=U.Time.realtimeSinceStartup+0.9
        end
        -- The Windows reader can briefly hold the acknowledgement file
        -- open. Retry only the reply, never a click or a key transition.
        local function acknowledge()
            if b.reply and pcall(file.WriteAllText,ack,b.reply) then b.reply=nil end
        end
        local function poll()
            local now=U.Time.realtimeSinceStartup
            if now-b.seen>1.5 then b.dispose(); return end
            if b.untilTime and now>b.untilTime then release(b.isolated) end
            if b.frame==U.Time.frameCount then return end
            b.frame=U.Time.frameCount
            if not pcall(syncInput,now) then restore() end
            b.afterInput()
            if not file.Exists(cmd) then return end
            local line=file.ReadAllText(cmd)
            local tag,pid,stamp,op,keys,rest=line:match('^(%x+) (%d+) (%d+) (%a+) ([%w,%-]+) *(.*)$')
            if not tag then return end
            if tag==b.tag then acknowledge(); return end
            b.tag,b.reply=tag,nil
            local ok,err=pcall(function()
                b.pid=b.pid or S.Diagnostics.Process.GetCurrentProcess().Id
                assert(tonumber(pid)==b.pid,'Wrong process')
                local utc=tonumber(tostring(S.DateTimeOffset.UtcNow:ToUnixTimeMilliseconds()))
                assert(math.abs(utc-tonumber(stamp))<800,'Expired input')
                local args={}
                for n in rest:gmatch('%-?%d+') do args[#args+1]=tonumber(n) end
                apply(op,keys,args[1],args[2],args[3],args[4])
            end)
            if not ok then release() end
            b.reply=tag..(ok and ' OK' or ' ERR '..tostring(err):sub(1,360)..'\n')
            acknowledge()
        end
        function b.tick()
            local ok=pcall(poll)
            if not ok then restore(); release() end
        end
        function b.dispose()
            restore()
            release()
            if b.inputBound then pcall(function() U.InputSystem.InputSystem.onAfterUpdate('-',b.afterInput) end) end
            if b.bound then pcall(function() U.Canvas.preWillRenderCanvases('-',b.tick) end) end
            if rawget(_G,name)==b then rawset(_G,name,nil) end
        end
        b.bound=pcall(function() U.Canvas.preWillRenderCanvases('+',b.tick) end)
        if b.bound then
            b.inputBound=pcall(function() U.InputSystem.InputSystem.onAfterUpdate('+',b.afterInput) end)
        end
        rawset(_G,name,b)
    end
    b.seen=U.Time.realtimeSinceStartup
    b.tick()
end
