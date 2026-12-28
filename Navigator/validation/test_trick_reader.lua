-- Run from Navigator with a standalone Lua. No game or input access.
-- One equipped instance has no house cell; another has a second copy.
local function reflected(t)
    function t:GetType()
        return {GetField=function(_,key)
            return {GetValue=function(_,o) return o[key] end}
        end}
    end
    return t
end
local function control(x,y)
    return {gameObject={activeInHierarchy=true},rect={center={x=x,y=y}},
        GetComponentInParent=function() return {rootCanvas={}} end,
        TransformPoint=function(_,p) return p end}
end
local unity={Time={realtimeSinceStartup=1},Screen={width=1600,height=900},
    Vector3=function(x,y,z) return {x=x,y=y,z=z} end,
    RectTransformUtility={WorldToScreenPoint=function(_,p) return p end}}
CS={
    UnityEngine=unity,
    System={Enum={GetValues=function() return {[0]=1} end}},
    Azur={Gameplay={}},
    Lens={Gameplay={Modules={BigWorld={},Azur={AzurWorld={Instance={CurWorldId=101}}}}}}
}
function typeof(t) return t end
local roles={Count=3}
local instances={}
local boxes={[1]={}}
local pets,tasks,catalog={},{},{}
for i=1,3 do
    local guid="14416788489004337"..i
    local box=i==2 and 0 or 100+i
    roles[i-1]=reflected{m_slotIndex=i-1,heroGuid=100+i,petGuid=guid,m_goPet=control(i*100,600)}
    instances[i]={guid=guid,configId=i,boxId=box}
    if box>0 then boxes[1][i]=guid end
    pets[i]={name="Pet"..i,iconographyshow=1,iconographyTaskId={10*i}}
    tasks[10*i]={id=10*i,taskcondition={13081,i,25},nextTaskId=10*i+1}
    tasks[10*i+1]={id=10*i+1,taskcondition={13081,i,50},nextTaskId=0}
    catalog[i]={tasks={{task_id=10*i+1,count=i==2 and 48 or 50}}}
end
instances[4]={guid="144167884890043374",configId=3,boxId=102}
boxes[1][2]=instances[4].guid
local store=reflected{ownPetDic={GetEnumerator=function()
    local n=0
    return {MoveNext=function(it)
        n=n+1
        if not instances[n] then return false end
        it.Current={Value=instances[n]}
        return true
    end}
end}}
L_PetStore={getPetBoxList=function() return boxes end,getCsPetStore=function() return store end}
L_CatalogStore={getHasInitSync=function() return true end,data={setCatalogHasInitSync=true,petCatalog=catalog}}
L_GameTpl={
    getPetTpl=function() return {data=pets,getName=function(_,p) return p.name end} end,
    getIconographyTaskTpl=function() return {data=tasks} end
}
local start=control(400,200)
start.name="btn_enterGame"
local page=reflected{
    pageName="pageAbbysLevelPreparation",m_levelCfg={id=10007,team=1},
    m_moduleAbbysLevelTeam=reflected{m_list={Count=1},
        m_cellList={Count=1,[0]=reflected{m_roleList=roles}}},
    m_isCanEdit=true,gameObject={activeInHierarchy=true,transform={
        Find=function() return {childCount=1,GetChild=function() return start end} end}}
}
C_UIMgr={GetTopPage=function() return page end}
local read=assert(loadfile("trick_reader.lua"))()
local first=read()
assert(first:find("T\t2\tPet2\t48\t50\t50\t0\t0\n",1,true))
assert(first:find("H\t2\t102\t144167884890043372\t2\n",1,true))
assert(first:find("T\t3\tPet3\t50\t50\t50\t102\t144167884890043374\n",1,true))
assert(first:find("H\t3\t103\t144167884890043373\t3\n",1,true))
catalog[2].tasks[1].count=49
unity.Time.realtimeSinceStartup=1.2
local cached=read()
assert(cached:find("T\t2\tPet2\t48\t",1,true))
unity.Time.realtimeSinceStartup=1.7
local fresh=read()
assert(fresh:find("T\t2\tPet2\t49\t",1,true))
return first,fresh
