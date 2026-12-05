# 星海控制台

独立于 ok-script Qt GUI 的**监控 + 任务开关**面板：把 `logs/` 里的真实运行记录、
星海进度、八条已标定路线可视化成界面，并能在这里直接启停自动化任务。

监控部分只读磁盘上已存在的数据；开关部分通过**计划任务**以管理员身份拉起
ok-script，全程不弹 UAC（原理见 [环境与运行手册](../docs/环境与运行手册.md)）。

有两种形态，同一份前端与同一个 Starlette 应用：

| 形态 | 入口 | 说明 |
|---|---|---|
| **桌面软件**（推荐） | 桌面「星海控制台」快捷方式 / `start_console_app.py` | 原生窗口（WebView2），无浏览器、无地址栏，双击即用 |
| 浏览器 | `start_console.py` | 起服务并打开默认浏览器，适合远程或分屏查看 |

## 桌面软件

```powershell
# 直接启动
.\.venv-runtime\Scripts\python.exe start_console_app.py

# 首次安装到桌面 / 开始菜单（生成 .lnk，图标用 assets/star-console.ico）
.\.venv-runtime\Scripts\python.exe make_shortcut.py --start-menu

# 生成图标（改了配色再跑）
.\.venv-runtime\Scripts\python.exe make_icon.py
```

实现要点（`start_desktop.py`）：

- 内嵌 uvicorn 在**后台线程**跑同一个 `console.server.app`，只绑 `127.0.0.1`；
- 端口默认**随机空闲**，`--port` 可固定；已开过浏览器版也不会撞端口；
- 窗口用 `pywebview`（WinForms + **WebView2**），不带地址栏与书签条；
- 首个 `/api/snapshot` 要导入 psutil 并枚举进程（实测 ~3 秒），
  启动时后台**预热**一次，窗口打开即出数据，不卡骨架；
- 关窗即停服务、退出进程，**不留后台残留**；
- **单实例**：已有窗口在跑时不重复开（否则两个同名窗口抢焦点）；`--allow-multi` 可绕过。

参数：`--port N` 固定端口 / `--browser` 退回浏览器 / `--debug` 开 DevTools /
`--diag` 在副标题显示布局实测宽度（排查响应式问题用）/ `--allow-multi`。

窗口默认 `1520×940` CSS 尺寸，按显示器缩放折算成物理像素（本机 125% → 1900×1191），
所以 150% 缩放下也不会缩成一列。

打包成单文件 exe（可选，需要先装 pyinstaller）：

```powershell
.\.venv-runtime\Scripts\python.exe -m pip install pyinstaller
.\.venv-runtime\Scripts\pyinstaller.exe --noconfirm --windowed --name 星海控制台 ^
    --icon assets\star-console.ico ^
    --add-data "console;console" --add-data "routes;routes" --add-data "configs;configs" ^
    --hidden-import webview.platforms.winforms start_console_app.py
```

## 浏览器形态

```powershell
$py = "C:\Users\Axium\Documents\Codex\2026-11-17\new-chat-3\.venv-runtime\Scripts\python.exe"
cd C:\Users\Axium\Documents\Codex\2026-11-17\new-chat-3\infinity-nikki

& $py start_console.py                     # 自动开浏览器
& $py -m console.server --port 8770 --open # 直接跑服务
```

打开 <http://127.0.0.1:8770/>。只监听 `127.0.0.1`。换端口：`& $py start_console.py 8780`。

## 五个视图

| 视图 | 数据来源 | 说明 |
|---|---|---|
| **星海地图**（默认） | `routes/*.json` + `routes/_map-frame.png` + `routes/_stations.json` | 实机总览底图上叠八条路线、34 个地标、5 个锚点；可按 P1–P8 单条筛选、缩放拖动、悬停看地标提示 |
| **总览** | `logs/daily/*/starlight.json` + `logs/mcp/*/run.log` | 星海积分、五档奖励、三档采集进度、任务卡、环境参数 |
| **路线** | `routes/*.json` + `routes/_stations.json` | 八个分P的标定状态、地标动作与提示、视频提示原文；点卡片跳到地图并只看该条 |
| **运行历史** | `logs/mcp/*/status.json` | 每次 MCP 运行的状态、错误、时间；点开看完整日志与截图 |
| **任务与环境** | `config.py` + `logs/daily/` | 注册的任务、窗口/截屏/输入参数、日常产出目录 |

## 星海地图怎么画的

航点不是绝对坐标，而是**相对「星海」地名标签**的 960×540 偏移（与
`tasks/stardust_route.py` 的 `STATIONS` 同一约定）。前端拿到的坐标已经由
`console/data.py` 用 `map_frame.to_frame()` 换成了底图绝对像素，直接 `drawImage` + 折线即可。

- 底图：`routes/_map-frame.png`（960×495，实机截图缩放后裁掉底部黑边）
- 原点：`frame_origin = [537, 373]`，解自内置 `STATIONS` 与底图上量到的五个塔坐标
- 地标：`legs[].action` 决定配色——`warp` 金色星形、`collect` 紫色圆环、
  拍照/摆饰/召唤/领奖 青色圆环。悬停显示该地标的可执行提示。
- 缩放 100%–400%，可拖动；`适配` 一键回 100%。
- 地图与右栏用 **flex-wrap** 而不是媒体查询决定换行：媒体查询看的是窗口宽度，
  而 WebView2 的布局视口与窗口不等，用容器宽度判断才稳定。

绘制全部在 `<canvas>` 上，不引第三方图表库：零构建、零 npm 是这个面板的硬约束。

## 数据诚实性原则

这是本项目最重要的设计约束，写在 `design-system/star-console/MASTER.md`：

1. **不显示假的 0**。没有数据就显示 `—`，因为 `0/100` 和「没测过」是两件事。
2. **每个数字都带新鲜度和来源**。右上角 `更新于 HH:MM:SS`；超过 5 分钟标「已过期」；块内注明来自哪个文件。
3. **三档计数只从真实 OCR 日志来**。`console/data.py` 的 `counts_from_logs()` 用正则从
   `run.log` 里捞 `星海 | 1/3 | 0/30 | 15/100` 这种行，越界值整行判废，绝不估算。
4. **游戏状态是三态**：运行中 / 未运行 / 未知，不猜。
5. **未实现的动作如实标注**。`route_runner.py` 只自动执行 `warp` 与 `collect`，
   拍照/摆饰/召唤/领奖会写进 `route.json` 的 `pending`，不假装做过。

## 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | 页面（`Cache-Control: no-cache`） |
| GET | `/api/snapshot` | 全部面板数据，一次请求（含 `map` 底图信息与已换算的绝对航点） |
| GET | `/api/run/<run_id>` | 单次运行的日志（末尾 400 行）与截图列表 |
| GET | `/api/map/frame` | 星海总览底图 PNG |
| GET | `/api/file?path=<相对路径>` | 读取截图，**限定** `logs/`、`screenshots/`、`routes/` |
| GET | `/health` | 存活探测 |

`/api/file` 会 `resolve()` 后校验父目录白名单，`../../config.py`、绝对路径、`C:/Windows/...` 一律 403。

## 技术栈

- **后端**：Starlette 1.10 + uvicorn 0.54（都已在 `.venv-runtime` 里，无需安装）
- **前端**：原生 HTML/CSS/JS + Canvas 2D，零构建、零依赖、零 npm
- **字体**：Google Fonts 的 Inter + Fira Code（数字等宽，保证 `0/3`、`0/30`、`0/100` 纵向对齐）

选零依赖的原因：这个面板要能在任何一台装了项目 venv 的机器上双击就跑，不能引入需要
`npm install` 的构建链。

## 设计系统

完整的 token、色彩语义绑定、间距、玻璃层规则见
[`design-system/star-console/MASTER.md`](../design-system/star-console/MASTER.md)。

要点：

- 深空紫黑 `#0B0A14` 基座，星之魄金 `#F2C572` / 结晶紫 `#C9A6FF` / 微尘青 `#6FE3D2` 三色严格绑定语义
- 玻璃模糊只用于**浮在地图之上的层**（顶栏、地图工具栏、图例、抽屉、Toast），普通卡片不透明
- 触控目标 ≥ 44px（`btn`/`nav-item`），`:focus-visible` 金色外环，
  尊重 `prefers-reduced-motion` 与 `prefers-reduced-transparency`
- 图标一律内联 SVG（Lucide 风格 1.5px 描边），**不用 emoji**
- 地图工具栏用 `role="tablist"`，画布等价文字在 `.sr-only` 段落里

## 测试

```powershell
& $py -m unittest tests.test_console -v   # 37 项
& $py -m unittest tests.test_routes -v    # 14 项路线几何
& $py -m unittest tests.test_desktop -v   # 8 项桌面外壳
& $py -m unittest discover -s tests       # 全项目 86 项
```

`test_console` 覆盖：快照契约、日志计数解析（含越界拒绝）、目录穿越防护、UTF-8 无 BOM、
SVG 图标（无 emoji）、设计 token 存在性、触控尺寸、进度条无障碍、缓存版本号、抽屉焦点恢复。

`test_routes` 覆盖：八条路线齐全且已标定、航点是相对偏移、投影后在图内、
落在陆地（非水面/UI）、相邻段不跨水、legs 必须指向真实航点、动作白名单、
首地标必须是传送、锚点与实测塔像素误差 < 14px、底图尺寸与原点往返换算。

`test_desktop` 覆盖：端口选择（空闲/被占用回退）、内嵌服务真的能应答 `/health` 与
`/api/snapshot`、`stop()` 后线程退出、预热生效（第二次快照 < 3s）、
窗口尺寸按 DPI 折算、入口文件存在。

## 已知限制

- **只读**。不能在界面上启动任务——那需要接 MCP，会把凭据暴露给渲染进程，当前刻意不做。
- **30 秒轮询**，不是 WebSocket 推送。页面不可见时暂停轮询，回到前台补一次。
- 三档采集进度可能来自较早的日志（`counts_source` 会标明哪一次运行），
  因为最近一次任务报告未必记录这三项。
- 无鉴权。只绑回环，同机其他用户可见——单人本地工具的取舍。
- 路线的航点覆盖**区域走法与地标**；每天星之魄的具体点位仍由 `stardust_route.py`
  按当天摇铃结果重规划，地图视图不假装知道今天的点位。
- 桌面版依赖 **WebView2 运行时**（Win10/11 自带；缺失时装 Microsoft Edge WebView2 Runtime）。
- 打包 exe 尚未实际出包验证：PyInstaller 未安装，命令写在上面，首次打包需要自行确认
  `routes/`、`console/static/` 是否被完整收集。

---

## 任务开关

「任务与环境」页顶部是**任务开关**：选任务 → 启动 / 停止，下方实时显示日志。

### 工作方式

```
浏览器点「启动」
  → POST /api/tasks/start（带 X-Console: 1）
  → console/control.py 写 work/job.json
  → schtasks /Run OkScriptNikkiElevated
  → 计划任务以管理员身份跑 work/run_ok_task.py <task_id>
  → ok-script 执行任务，日志写 logs/jobs/<nonce>.log
  → 前端每 2 秒轮询 /api/tasks/status，实时显示
```

关键点：**提权由计划任务完成**，浏览器和 Python 进程都不需要管理员，所以不弹 UAC。

### 三道守卫

1. **只接受注册过的任务 ID**。`start()` 会比对 `config.py` 的 `onetime_tasks` /
   `trigger_tasks`，`os.system`、任意路径、空串一律拒绝——避免变成通用命令执行。
2. **CSRF 防护**。所有 POST 必须带 `X-Console: 1`，挡住跨站表单提交。
3. **前置条件检查**。游戏未运行、计划任务未注册、已有任务在跑，都会直接拒绝并给出原因。

### 停止

「停止」会结束命令行含 `run_ok_task.py` 或 `elevated_worker.py` 的进程，
用 `TerminateProcess`（`Stop-Process` 对提权进程会失败），不碰其他 Python 进程。

### 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/tasks` | 任务列表 + 当前状态 + 计划任务/游戏是否就绪 |
| POST | `/api/tasks/start` | body `{"task_id": "..."}`，需 `X-Console: 1` |
| POST | `/api/tasks/stop` | 需 `X-Console: 1` |
| GET | `/api/tasks/status` | 当前状态 + 日志尾部 |

### 状态机

`idle → running → succeeded / failed / cancelled`

`current()` 会自动校正「进程已死但状态还写 running」的情况，读 `logs/jobs/<nonce>.json`
判断真实结果。

### 前提

计划任务 `OkScriptNikkiElevated` 必须已注册（`work/setup_task.py`，只需一次）。
未注册时面板会显示提示而不是报错。

### 一键清日常的实际可用性（2026-12-05 实测）

**链路是通的**，但「一键」要真的把日常清完，目前还差两件事。
按钮本身没问题，问题是链路末端和任务本体的成熟度。

#### 已实测通过

| 环节 | 状态 | 证据 |
|---|---|---|
| 控制台服务启动 | ✅ | `python -m console.server --port 8791` → `/health` 返回 `ok=True` |
| 任务列表接口 | ✅ | `/api/tasks` 返回 8 个任务，`tasks.daily.Task` 标记 `destructive=true` |
| 任务类可实例化 | ✅ | 8 个任务类全部可 import 且属性齐全 |
| 前端二次确认 | ✅ | `app.js:754` 对 `destructive` 弹 `window.confirm` |
| `daily.py` 图像识别 | ✅ 离线 | `world_visible()` 在 world/map/dig/photo 四张实机截图上判定全对 |
| `daily.py` 关键读屏 | ✅ 离线 | `dig.png` 读出 4 个挖掘倒计时；`map.png` 读出 `350/350 +` |
| `run_worker.cmd` | ✅ | ASCII 无 BOM，路径全部存在（已改为 `setup_task.py` 自动生成） |

#### 两个硬阻塞（实测）

```
[FAIL] 计划任务已注册    未注册 → 用管理员跑 work/setup_task.py（会弹一次 UAC）
[FAIL] 游戏进程          游戏未运行 → 先启动并登录进大世界
```

这两个不解决，点「启动」会直接被 `control.start()` 拒绝，
面板显示「计划任务未注册」/「游戏未运行」而不是报错——这是设计好的行为。

#### 一个真正的功能缺口：`daily.py` 的大部分流程没有实机验证过

`daily.py` 里 **24 个界面关键词**，拿包里 9 张实机截图逐个正则匹配，
**只有 7 个有截图证据**：

| 有证据（7） | 无证据（17） |
|---|---|
| `^地图$`、`挖掘队列`、`无限之心`、`无限之心\|CapsLock`、`每日灵感\|美鸭梨挖掘`、`编辑照片\|趣拼海报\|照片已保存`、`美鸭梨挖掘` | `^幻境挑战$`、`^朝夕心愿$`、`^立即前往$`、`^素材激化幻境$`、`^闪亮泡泡$`、`大喵相机`、`恭喜获得`、`打开素材激化台`、`挖掘产出`、`朝夕心愿`、`每日灵感`、`活跃能量\|素材激化幻境`、`空白区域继续`、`请选择放入珠链蝶的数量`、`选择产物`、`选择材料`、`预计获得` |

意思不是「这些一定错」，而是**没有证据说它们对**。`daily.py` 从 `pearpal()`
往后的 `dig` / `photo` / `exchange_bubbles` / `claim_wishes` 四段，
每段的坐标（`.048,.48`、`.946,.709`、`.938,.5`、`.584,.435` 等）都是照着界面截图的
相对位置估的，没在运行中的游戏里点过一次。

复现这条统计（不需要游戏）：

```powershell
& $py work\doctor_daily.py     # 第 [4] 节会打印夹具与判据状态
```

意思不是「这些一定错」，而是**没有证据说它们对**。`daily.py` 从 `pearpal()`
往后的 `dig` / `photo` / `exchange_bubbles` / `claim_wishes` 四段，
每段的坐标（`.048,.48`、`.946,.709`、`.938,.5`、`.584,.435` 等）都是照着界面截图的
相对位置估的，没在运行中的游戏里点过一次。

**所以「一键清日常」现在的真实状态是：能点、能启动、能跑前几步，
但走不到「日常清完」。** 第一次实机跑必然在某一步 `await_text` 超时。

#### 建议的推进顺序

```powershell
$py = "<项目父目录>\.venv-runtime\Scripts\python.exe"
cd <项目父目录>\infinity-nikki

# 0. 先自检，看还缺什么（只读，不发按键）
& $py work\doctor_daily.py

# 1. 注册计划任务（管理员，会弹一次 UAC）
Start-Process -FilePath $py -ArgumentList "`"$PWD\work\setup_task.py`"" -Verb RunAs -Wait

# 2. 启动游戏并登录进大世界，然后钉死按键映射
& $py work\run_job.py work\verify_keys_live.py --timeout 300 --tail 80

# 3. 验证界面导航 7 项，预期 7/7
& $py work\run_job.py work\verify_ui.py --timeout 300 --tail 80

# 4. 前 3 步都过了，再去控制台点「启动」跑清日常
#    第一次跑一定会停在某一步，看 logs/jobs/<nonce>.log 定位缺哪个关键词
```

第 4 步第一次失败是**预期行为**，不是 bug。每失败一次就把那个
`await_text` 的关键词补进 `tests/images/` 对应的实机截图回归里，
跑一轮补一轮，直到走通。这是唯一能真正「一键清日常」的路径。

> 更稳的做法：先只跑 `tasks.starlight.Task`（不消耗体力、流程短），
> 确认整条提权 + 截屏 + 按键 + OCR 链路在实机上完全没问题，
> 再动 `tasks.daily.Task`。清日常会把现有体力全部换成泡泡，不可撤销。
