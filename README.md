# 蓝色星原·扫荡助手

> [!WARNING]
> **账号风险提醒**　使用第三方注入和自动化操作可能导致账号受到限制或封禁。后台模式会增加账号风险。请先了解游戏规则，自行评估风险。
>
> 助手采用 **Python + Lua**，通过 AzurLua 将 Lua 脚本注入游戏，读取角色位置、奇波刷新和战斗状态等数据。**读取模块不直接写入或修改这些游戏数据。** Python 端通过模拟键盘和鼠标执行操作。开启路线预览时会在游戏内绘制临时标记，配置和日志保存在本地。

在《蓝色星原》的新芽山谷和弗利斯城邦，选择奇波、BOSS、宝箱或奇波蛋，预览路线后单独扫荡，也可以把四类目标排进同一个定时任务。

**[下载 v1.5.2 · Windows x64](https://github.com/kiawujue/AzurPromilia-Sweep-Assistant/releases/download/v1.5.2/AzurPromilia-Sweep-Assistant-v1.5.2.exe) · [详细使用手册](Navigator/README.md) · [奇波进化与捕捉索引](Navigator/奇波进化与捕捉.md)**

**QQ 群 1121961344**　有什么问题，欢迎进群反馈。

> **必需依赖**
>
> 游戏需要已加载 **AzurLua**。可[下载 AzurModToolbox v1.1.0（Windows x64）](https://github.com/kiawujue/AzurModToolbox/releases/download/v1.1.0/AzurModToolbox-v1.1.0-win-x64.zip)，按[管理器说明](https://github.com/kiawujue/AzurModToolbox#首次使用)在「设置 → 游戏与路径」中检查或安装 AzurLua，再启动游戏。管理器无需常驻。

## v1.5.2 更新

- **菜单和家园恢复**　修复进家园时 Esc 未响应却提示地图数据无效的问题。短暂等待后用新帧确认仍在原页面，最多补按一次。仍无法打开菜单时，确认大世界安全后跳过本轮生产，继续扫荡。
- **延迟处理**　家园库存延迟时重新订阅，普通状态和特技页面等待超时后追加一次只读复核。地图详情、暂停和恢复操作先确认页面，避免重复切换。对无法安全重试的错误提供处理建议。

- **地图点位标记**　点击点位后，助手地图、游戏画面和游戏大地图同步显示目标和距离。单击表单项外的空白处可清除标记。
- **混合扫荡**　路线从地图左上角开始，按每行 150 米从左到右、逐行向下排列。关闭混合扫荡后恢复手动顺序。混合距离上限提高到 500 米，飞行按水平距离衔接，高差计入耗时，步行保留高差限制。
- **路线和传送**　改进 BOSS、宝箱和奇波蛋之间的衔接及路线显示。网络延迟导致大地图打开或传送点确认失败时，助手会重新检查并有限重试。
- **单一临时会话**　宝箱、奇波蛋、技能、防御、捕捉、特技、地图、家园和飞行查询共用一个临时会话。修复重复创建扫描目录导致的 WinError 183。升级后首次连接会清理与旧版完全一致的宝箱和奇波蛋扫描模块，保留改动过的文件。

## v1.5.1 更新

- **跨图重试**。点击「世界地图」后核对选区页，允许按钮坐标轻微抖动。切换失败时根据当前页面重试，最多尝试 3 次。已切换成功时直接沿用当前地图。
- **网络重连**。Lua 检测网络超时弹窗。助手松开按键，核实重连按钮后点击，等待连续 3 帧确认恢复。等待时间不计入主要导航和战斗超时，期间仍能手动停止。
- **定时任务容错**。对地图定位、点位数据延迟等可恢复故障先执行重试。重试耗尽且已确认游戏暂停时，标记当前子任务未完成，继续后续项目。遇到未知弹窗、未确认传送结果或其他状态异常时仍会停止保护现场。
- 改进步行和飞行遇到高度异常时的重试、战斗误锁后的原地复核，以及宝箱和奇波蛋的领取确认。详见[异常恢复与停止条件](Navigator/README.md#异常恢复与停止条件)。

## v1.5.0 更新

- 新增 **BOSS 扫荡**和**奇波蛋扫荡**。前者按点位剩余次数循环，后者按蛋的类型筛选。两者都支持两张地图和定时任务。
- **宝箱扫荡**只列出可用的日常宝箱和宝箱怪，按实际路线编号。赶路时比较传送和直达，接近目标时优先处理领取提示。
- **混合扫荡**可串联四类目标。不同类型或不同种族之间的路段显示为紫色虚线，同类路段按步行和飞行分别显示为绿色和蓝色虚线。
- 统一飞行、步行和接敌逻辑。飞行会检查连续路段并尝试调整高度或绕行。附近有目标时先攻击再补锁，清场后跳过无关敌人。
- 运行时可以切换页面查看进度，编辑功能在任务结束后恢复。定时任务和战斗方案都能单独导入、导出 JSON 文件。

## 第一次使用

1. 下载 [AzurPromilia-Sweep-Assistant-v1.5.2.exe](https://github.com/kiawujue/AzurPromilia-Sweep-Assistant/releases/download/v1.5.2/AzurPromilia-Sweep-Assistant-v1.5.2.exe)，放进有写入权限的文件夹。程序已包含 Python 运行环境。升级前请退出旧版并备份同目录的 `UserData`，再把新版 EXE 放到原目录。
2. 确认游戏已加载 AzurLua，进入大世界并关闭游戏地图。启动助手，按系统提示允许管理员权限，点击「连接游戏」选择前台或后台模式。
3. 如果没有自动识别游戏，选择对应窗口。若提示找不到 AzurLua，点击「选择运行目录」，指定 AzurLua、游戏或管理器所在文件夹。
4. 在「战斗方案」确认编队、动作和召唤坐骑的方式并保存。选择扫荡页面、地图和目标，勾选「游戏内显示路径」检查路线，再点「一键扫荡」。

**停止运行**　前台按 **Esc**，后台按 **Ctrl+F5**。使用后台模式时请勿最小化游戏，助手会隔离发往游戏的手动键鼠输入。

## 新版界面

下图均由 v1.5.0 界面使用示例数据生成。点击各节标题下方的截图可查看大图。详细操作见[使用手册](Navigator/README.md)。

### 奇波扫荡

按名称或种族选择目标。出发时，距离下一站不超过 35 米、确认仍有目标且步行路线完整，助手会优先步行。已清空的点位直接跳过。

![奇波图鉴、扫荡点位和地图](Navigator/validation/new-sweep.png)

### BOSS 扫荡

在顶部勾选精英、普通或日常 BOSS。精英和普通 BOSS 每个点位每天最多 5 次，刷新间隔 1 分钟。日常 BOSS 每个点位每天 1 次。扫完两图后，助手按游戏返回的剩余次数安排下一轮。

![BOSS 类型筛选、图鉴和各点位今日剩余次数](Navigator/validation/new-boss.png)

### 宝箱扫荡

日常宝箱可在骑乘时领取。宝箱怪会先下坐骑再开箱，战斗结束后核对领取结果。

![宝箱路线顺序、前往方式与领取状态](Navigator/validation/new-chests.png)

### 奇波蛋扫荡

白色为普通蛋，紫色为元素蛋，蓝色为稀有普通蛋，红色为特殊蛋。勾选类型后点击「一键扫荡」，助手从当前地图开始，接近后下坐骑、按 F 拾取，等待动画结束并关闭结果界面。

![奇波蛋四种类型及拾取路线](Navigator/validation/new-eggs.png)

### 定时任务与混合扫荡

点击「新建」添加任务，选择执行一次或循环。勾选「混合扫荡」后，助手按地图位置和路线自动排序，默认混合距离为 30 米，最大可设为 500 米。关闭后按手动顺序执行。若奇波和 BOSS 两个步骤选中了同一首领，由 BOSS 步骤统一处理。

![在定时任务编辑器中组合四类扫荡、特殊捕捉和挂机](Navigator/validation/new-task-edit.png)

<details>
<summary>家园中枢</summary>

选择建筑和制品，设置优先级、起做数量与材料预留。可在扫荡间隙检查生产、孵蛋和补种。

![家园中枢页面](Navigator/validation/new-home.png)

</details>

<details>
<summary>自动捕捉</summary>

按种族设置捕捉规则和星结卡优先级。需要捕捉首领时，另行勾选全局「捕捉 BOSS」。

![自动捕捉页面](Navigator/validation/new-capture.png)

</details>

<details>
<summary>战斗方案</summary>

套用当前编队，配置动作序列、末尾循环、防御和坐骑。可导出当前编辑内容，同名方案导入时会自动编号。

![战斗方案页面](Navigator/validation/new-editor.png)

</details>

<details>
<summary>定时任务列表</summary>

在列表中选中任务预览地图，使用「导入」「导出」分享单个任务。

![定时任务列表页面](Navigator/validation/new-tasks.png)

</details>

<details>
<summary>奇波特技</summary>

按图鉴剩余次数安排编队并检查进度。自动换队会重置当前挑战进度。

![奇波特技页面](Navigator/validation/new-tricks.png)

</details>

<details>
<summary>运行日志</summary>

查看传送、战斗、拾取和停止原因。需要反馈时，请在下次运行前复制日志。

![运行日志页面](Navigator/validation/new-log.png)

</details>

## 从源码运行

使用 Windows x64 和 64 位 Python 3.11。在仓库根目录打开 PowerShell，保留 `Navigator` 和 `坐标分析` 的相对位置。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r Navigator\requirements.txt
.\.venv\Scripts\python.exe Navigator\app.py
```

Python 依赖为 `PySide6-Essentials`、`pywin32`、`numpy` 和 `scipy`，版本范围见 [requirements.txt](Navigator/requirements.txt)。首次从源码启动会计算默认路线并缓存到本地。源码版同样需要游戏加载 AzurLua。
