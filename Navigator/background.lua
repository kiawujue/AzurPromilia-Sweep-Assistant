-- Loaded inside the existing game Lua environment. The mailbox contains data only.
do
    local folder=__PROFILE__
    local name='KiboBackground'
    local b=rawget(_G,name)
    if b and (b.folder~=folder or not b.recoverPage) then b.dispose(); b=nil end
    if not b then
        b={folder=folder,physical={},cameraReset=true,homeQuantity=true,retryAck=true,independentTurn=true,dismountOnly=true,flightHold=true,directionLease=true,navPair=true}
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
            if not device.enabled then
                input.InputSystem.EnableDevice(device)
                if b.keys==device then b.resumeList=b.keyList end
            end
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
            b.untilTime,b.resumeList=nil,nil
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
        -- PlayerInput can pair itself to our devices during a scene reload.
        -- Enabling the native devices alone then leaves the player without a
        -- keyboard when the virtual pair is removed. Keep the original pair
        -- only for this player, scheme and isolation interval.
        local function nativePair()
            local players=input.PlayerInput.all
            if players.Count~=1 then return end
            local p=players[0]
            if not p.enabled or p.currentControlScheme~='Keyboard&Mouse' or p.hasMissingRequiredDevices then return end
            local devices,kb,ms=p.devices
            for i=0,devices.Count-1 do
                local d=devices[i]
                if d.native and d.enabled then
                    if typeof(input.Keyboard):IsInstanceOfType(d) then
                        if kb then return end
                        kb=d
                    elseif typeof(input.Mouse):IsInstanceOfType(d) then
                        if ms then return end
                        ms=d
                    end
                end
            end
            if kb and ms then b.originalPair={p,kb,ms} end
        end
        local function restorePair(pair)
            local p,kb,ms=pair[1],pair[2],pair[3]
            local players=input.PlayerInput.all
            if players.Count==1 and players[0]==p and p.enabled and p.hasMissingRequiredDevices
                and p.currentControlScheme=='Keyboard&Mouse' and kb.added and ms.added
                and kb.enabled and ms.enabled then
                p:SwitchCurrentControlScheme(p.currentControlScheme,kb,ms)
            end
        end
        local function pairInputs(kb,ms)
            -- MakeCurrent selects a device for polling, but the movement and
            -- look actions can still belong to two different control pairs.
            -- Only pair during an owned interval with a known return pair.
            if not b.isolated or not b.originalPair or b.buttons or b.drag then return end
            local p=b.originalPair[1]
            local players=input.PlayerInput.all
            if players.Count~=1 or players[0]~=p or not p.enabled or not p.inputIsActive
                or p.currentControlScheme~='Keyboard&Mouse' then return end
            local ds=p.devices
            local k,m=false,false
            for i=0,ds.Count-1 do
                k=k or ds[i]==kb
                m=m or ds[i]==ms
            end
            if k and m then return end
            local now=U.Time.realtimeSinceStartup
            if b.pairedMouse==ms and now<(b.pairAfter or 0) then return end
            b.pairedMouse,b.pairAfter=ms,now+.4
            p:SwitchCurrentControlScheme(p.currentControlScheme,kb,ms)
        end
        local function restore()
            b.readGrace=nil
            for id,d in pairs(b.physical) do
                if pcall(function()
                    if d.added and not d.enabled then input.InputSystem.EnableDevice(d) end
                end) then b.physical[id]=nil end
            end
            if b.isolated then
                b.isolated=nil
                b.pairedMouse,b.pairAfter=nil,nil
                b.pageName,b.pageCheck,b.restoredMap,b.mapAttempt=nil,nil,nil,nil
                release()
                if b.originalPair then
                    pcall(restorePair,b.originalPair)
                    b.originalPair=nil
                end
            end
        end
        function b.recoverPage(mode,world,fighting)
            -- A reconnect from the transfer panel can leave PlayerInput
            -- active with *no* page or UI actions. Only repair this exact
            -- state on a stable, unobscured map or its return to the world.
            if not b.isolated or not b.originalPair or fighting or (world~=100 and world~=101)
                or (mode~='map' and mode~='play') then return end
            local now=U.Time.realtimeSinceStartup
            if mode=='play' and not b.restoredMap and now>(b.mapAttempt or -1) then return end
            local pageName=mode=='map' and 'pageBigMap' or 'pageMainCity'
            if b.pageName~=pageName then
                b.pageName,b.pageCheck=pageName,now+.32
                return
            end
            if now<b.pageCheck or b.keys or b.buttons or b.drag then return end
            b.pageCheck=now+.18
            local groups=S.Enum.GetValues(typeof(CS.Azur.Gameplay.EUIGroup))
            local main,layer=C_UIMgr.GetTopPage(groups[0]),C_UIMgr.GetTopPage(groups[1])
            if not main or (main.pageName or main.name)~=pageName or not main.bOpen
                or not main.gameObject.activeInHierarchy or not layer
                or (layer.pageName or layer.name)~='pageShortcutGuidePc' then return end
            local players=input.PlayerInput.all
            local p=b.originalPair[1]
            if players.Count~=1 or players[0]~=p or not p.enabled or not p.inputIsActive
                or p.currentActionMap or p.currentControlScheme~='Keyboard&Mouse' then return end
            local ev=U.EventSystems.EventSystem.current.currentInputModule
            if not ev or not ev.enabled or ev.actionsAsset~=p.actions then return end
            local ui=p.actions:FindActionMap('UI',true)
            local want=p.actions:FindActionMap(mode=='map' and 'BigMapInput' or 'MainInput',true)
            if want.enabled then return end
            local previous=b.restoredMap
            if not previous and (ui.enabled or ev.point.action.enabled or ev.leftClick.action.enabled) then return end
            local list=input.InputSystem.ListEnabledActions()
            for i=0,list.Count-1 do
                local m=list[i].actionMap
                if m and m~=previous and m~=ui then return end
            end
            -- Only retire a map which this interval itself restored.
            if previous and previous~=want and previous.enabled then previous:Disable() end
            if not ui.enabled then ui:Enable() end
            want:Enable()
            b.restoredMap=want
            b.pageCheck=now+1
        end
        local function isolate()
            prepare()
            if not b.isolated then pcall(nativePair) end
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
            pcall(pairInputs,kb,ms)
        end
        -- Unity may change the current device on an input update, even between
        -- consecutive frames of a held key. Do not synthesize another press.
        local function claim()
            -- A focus transition can reset our own virtual keyboard before
            -- the next heartbeat. Recover only an unexpired held direction
            -- once per disable. Never replay a toggle, tap or altitude key.
            if b.keys and b.keys==b.virtual and b.untilTime and U.Time.realtimeSinceStartup<b.untilTime
                and not b.buttons and not b.drag and b.recoveredFrame~=U.Time.frameCount
                and (not b.keys.enabled or b.resumeList) then
                local kb=getKeyboard()
                local list=b.resumeList
                b.resumeList=nil
                if list and list==b.keyList and list:match('^[WASD,]+$') then
                    local state,missing=keyboard(),false
                    for key in list:gmatch('%a+') do
                        if not kb[key:lower()..'Key'].isPressed then missing=true end
                        state:Press(input.Key[key])
                    end
                    if missing then
                        b.recoveredFrame=U.Time.frameCount
                        submitKeyboard(kb,state)
                    end
                end
            end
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
                local readable,line=pcall(file.ReadAllText,active)
                -- An atomic heartbeat replacement can race a read. Retry
                -- once while the last owner and key leases are both valid.
                -- Deletion, an invalid owner or a stale marker still release.
                if not readable and b.isolated and b.keys and now<(b.readGrace or 0) then
                    b.readGrace=nil
                    b.nextCheck=now+0.03
                    return
                end
                local pid,stamp=(readable and line or ''):match('^(%d+) (%d+)$')
                b.pid=b.pid or S.Diagnostics.Process.GetCurrentProcess().Id
                local utc=tonumber(tostring(S.DateTimeOffset.UtcNow:ToUnixTimeMilliseconds()))
                local age=stamp and math.abs(utc-tonumber(stamp))
                if tonumber(pid)==b.pid and age<2500 then
                    isolate()
                    b.readGrace=now+math.min(0.26,(2500-age)*0.001)
                    return
                end
            end
            restore()
        end
        -- T is a toggle. A late command must not board an unmounted hero.
        -- Resolve the live handle at dispatch, not when the reader last ran.
        local function onMount()
            local hero=CS.Lens.Gameplay.Modules.BigWorld.EntityManager.ControllingHeroEntity
            if not hero or not hero:IsValid() then return false end
            local data=hero.entity.data
            local ride=data.mountPetEntity
            return data.OnMount==true and ride and ride:IsValid()
                and S.Convert.ToInt32(ride.entity.data.mountStatus)>0
        end
        local function sustain(kb,list,x,turning)
            -- Keep the primary direction and any altitude hold throughout.
            -- A straight ascent or descent never needs a neutral edge.
            if not b.isolated or not kb or b.keys~=kb or not kb.enabled
                or b.buttons or b.drag or list~=b.keyList then return end
            local ok,mounted=pcall(onMount)
            if not ok or not mounted then return end
            local trim,full,along,across,altitude=keyboard(),keyboard(),false,false,false
            for k in list:gmatch('[%w]+') do
                if k=='Space' or k=='LeftCtrl' then
                    altitude=true
                elseif k=='W' or k=='S' then
                    along=true
                elseif k=='A' or k=='D' then
                    across=true
                else return end
                full:Press(input.Key[k])
            end
            if along or across or (altitude and not turning) then
                if along or across then
                    -- Keep the main axis down. A correction on the other
                    -- axis lets the movement action see a changed vector
                    -- even when the physical state already reads held.
                    for k in list:gmatch('[%w]+') do
                        if not (along and (k=='A' or k=='D')) then trim:Press(input.Key[k]) end
                    end
                    if along and not across then trim:Press(x<0 and input.Key.A or input.Key.D)
                    elseif not along then trim:Press(x<0 and input.Key.S or input.Key.W) end
                end
                if along or across then submitKeyboard(kb,trim) end
                submitKeyboard(kb,full)
                b.untilTime=U.Time.realtimeSinceStartup+0.9
            end
        end
        local function apply(op,list,x,y,w,h)
            local kb,ms=prepare()
            if op=='buttons' and list=='M' then b.mapAttempt=U.Time.realtimeSinceStartup+6 end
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
                pcall(pairInputs,kb,ms)
                b.pos=U.Vector2(U.Screen.width/2,U.Screen.height/2)
                local state=mouse()
                state.position=b.pos
                submitMouse(ms,state)
                -- Rebind an unresponsive camera without releasing the
                -- active flight direction, even for a single input tick.
                if list~='-' then
                    sustain(kb,list,0,true)
                end
                b.untilTime=U.Time.realtimeSinceStartup+0.9
                return
            end
            if op=='resume' then
                b.flightAssist=true
                sustain(kb,list,x or 0,false)
                return
            end
            assert(op=='buttons' or op=='point' or op=='turn' or op=='wheel','Bad operation')
            local keys,mask,dragging={},0,false
            for k in list:gmatch('[%w]+') do
                if k=='mapdrag' then dragging=true
                elseif k=='lmb' then mask=mask+1
                elseif k=='rmb' then mask=mask+2
                elseif k=='mmb' then mask=mask+4
                elseif k=='T' then
                    local ok,riding=pcall(onMount)
                    if ok and riding then keys[#keys+1]=S.Enum.Parse(typeof(input.Key),k) end
                else keys[#keys+1]=S.Enum.Parse(typeof(input.Key),k) end
            end
            -- A pan is a mouse update. Keep the active movement state
            -- intact instead of queuing another keyboard event with it.
            -- A changed mask, newly enabled device or a buttons heartbeat
            -- still publishes the full state.
            local panOnly=op=='turn' and b.keys and b.keys==b.virtual
                and b.keys.enabled and b.keyList==list
            if not panOnly and (#keys>0 or b.keys) then
                kb=getKeyboard()
                local state=keyboard()
                for i=1,#keys do state:Press(keys[i]) end
                b.keys=kb
                submitKeyboard(kb,state)
                b.resumeList=nil
                b.keyList=list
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
                if panOnly and mask==0 and b.flightAssist then
                    sustain(kb,list,x or 0,true)
                end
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
            -- The writer removes a command as soon as its acknowledgement
            -- arrives. A re-read in the next render tick can race that
            -- deletion. Do not tear down the live keyboard in that case.
            -- A missed read never extends an input or isolation lease.
            local readable,line=pcall(file.ReadAllText,cmd)
            if not readable then return end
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
    if b.isolated then pcall(b.recoverPage,mode,world,fighting) end
end
