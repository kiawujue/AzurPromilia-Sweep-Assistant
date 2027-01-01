# 蓝色星原·扫荡助手

> [!WARNING]
> **账号风险提醒**　使用第三方注入和自动化操作可能导致账号受到限制或封禁。后台模式会增加账号风险。请先了解游戏规则，自行评估风险。
>
> 助手采用 **Python + Lua**，通过 AzurLua 将 Lua 脚本注入游戏，读取角色位置、奇波刷新和战斗状态等数据。**读取模块不直接写入或修改这些游戏数据。** Python 端通过模拟键盘和鼠标执行操作。开启路线预览时会在游戏内绘制临时标记，配置和日志保存在本地。

在《蓝色星原》的新芽山谷和弗利斯城邦，选择奇波、BOSS、宝箱或奇波蛋，预览路线后单独扫荡，也可以把四类目标排进同一个定时任务。

**[下载 v1.5.3 · Windows x64](https://github.com/kiawujue/AzurPromilia-Sweep-Assistant/releases/download/v1.5.3/AzurPromilia-Sweep-Assistant-v1.5.3.exe) · [详细使用手册](Navigator/README.md) · [奇波进化与捕捉索引](Navigator/奇波进化与捕捉.md)**

**QQ 群 1121961344**　有什么问题，欢迎进群反馈。

> **必需依赖**
>
> 游戏需要已加载 **AzurLua**。可[下载 AzurModToolbox v1.1.0（Windows x64）](https://github.com/kiawujue/AzurModToolbox/releases/download/v1.1.0/AzurModToolbox-v1.1.0-win-x64.zip)，按[管理器说明](https://github.com/kiawujue/AzurModToolbox#首次使用)在「设置 → 游戏与路径」中检查或安装 AzurLua，再启动游戏。管理器无需常驻。

## v1.5.3 更新

- 修复混合扫荡清完本站后，接续下一段路线时因 `capture_only` 未初始化而暂停的问题。普通扫荡继续按战斗方案执行，特殊奇波捕捉保持仅捕捉模式。
- 宝箱怪和奇波蛋在最后约 12 米减速，检查地面支撑、下降空间和墙体遮挡。脚下悬空或隔墙时，从周围 16 个方向、3 个高度寻找安全落点，贴墙时尝试侧移脱困。
- 宝箱怪仅在水平距离大于 0.8 米、且不超过 2 米时降落。奇波蛋降落半径为 1.8 米。两者均在停稳后复查，落地后面向目标直接靠近，出现匹配的提示再按 F。靠近奇波蛋时若被鸟巢挡住约 2 秒，会尝试跳一次。
- 寻找安全落点限时 20 秒，落地后的步行交互限时 12 秒。超时后进入任务重试流程。
- 修复切换区域时反复打开世界地图和按 Esc 的问题。
- 任务执行期间，连续 120 秒没有进展时会松键并停止当前任务。网络重连单独限时 180 秒。详见[异常恢复与停止条件](Navigator/README.md#异常恢复与停止条件)。

## 第一次使用

1. 下载 [AzurPromilia-Sweep-Assistant-v1.5.3.exe](https://github.com/kiawujue/AzurPromilia-Sweep-Assistant/releases/download/v1.5.3/AzurPromilia-Sweep-Assistant-v1.5.3.exe)，放进有写入权限的文件夹。程序已包含 Python 运行环境。升级前请退出旧版并备份同目录的 `UserData`，再把新版 EXE 放到原目录。
2. 确认游戏已加载 AzurLua，进入大世界并关闭游戏地图。启动助手，按系统提示允许管理员权限，点击「连接游戏」选择前台或后台模式。
3. 如果没有自动识别游戏，选择对应窗口。若提示找不到 AzurLua，点击「选择运行目录」，指定 AzurLua、游戏或管理器所在文件夹。
4. 在「战斗方案」确认编队、动作和召唤坐骑的方式并保存。选择扫荡页面、地图和目标，勾选「游戏内显示路径」检查路线，再点「一键扫荡」。

**停止运行**　前台按 **Esc**，后台按 **Ctrl+F5**。使用后台模式时请勿最小化游戏，助手会隔离发往游戏的手动键鼠输入。

## 新版界面

下图使用示例数据，实际界面以当前版本为准。点击各节标题下方的截图可查看大图。详细操作见[使用手册](Navigator/README.md)。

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
