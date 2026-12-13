# nxs 桌面工作台

默认工作台在一个窗口中展示项目概览、任务、看板、成品和项目资料。
概览、任务和看板由 PyQt6 WebEngine 渲染，成品工具在同一窗口内使用 Qt 页面。
成品预览使用独立的离线浏览器环境，不接入工作台的控制接口。
GUI 与全屏 TUI 共用流水线、检查点与 `.nexus` 数据。

## 页面导航

- 在「项目概览」打开「产品蓝图」，填写产品定位、范围与验收、迁移优势和性能目标。底部可直接保存，缺少必填项时会跳到对应位置。
- 「成品工作室」左侧可切换预览、画布、偏好、授权和打包工具。预览里选中已登记的版本后，使用底部「批注与调整」或「验收交付」。
- 批注时左边保留正在运行的成品，右边分区编辑反馈、样式和保护记录。返回可继续操作原来的预览。
- 「授权与预算」将调用和磁盘额度与后台队列分开。模型渠道、费用授权、用量记录和高级配置各有独立标签页。
- 「单任务」左侧选择阶段，右侧查看输出。「自动跟随」恢复随任务进度切换。点「查看阶段详情」打开日志、产物和运行差异。
- 在工具页按 Esc 返回上一级。任务执行页的 Esc 仍用于中断任务。

## 启动

```powershell
nxs --gui                          # 空白工作台，等你在底部输入
nxs --gui --demo                   # 只用演示数据看界面，不调用任何模型
nxs --gui --run-id 20261208-101500-123456   # 打开指定运行（TUI 里跑的那条也能看）
nxs --gui --resume                 # 打开最近一次并自动接管续跑
nxs --gui "给订单模块加导出 Excel"  # 启动即提交
```

Windows 上双击 `nxs-gui.pyw` 可直接打开无控制台的工作台。`nxs-gui.cmd` 可用于在终端里查看启动日志。

新环境可用 `python -m pip install PyQt6-WebEngine` 安装内嵌浏览器。
设置 `NXS_GUI_NATIVE=1` 可使用原生 Qt 界面。内嵌浏览器缺失或页面加载失败时，程序也会自动切回原生界面。

## Windows 便携版与本地更新

完整包解压到可写目录后，双击 `nxs.exe`。便携包内置 Python 和 Qt WebEngine，Agent CLI 及登录沿用当前 Windows 用户环境。

从 `Ctrl+K` 打开「导入更新包…」，选择 `.nxsupdate`。待执行任务和后台队列结束后，工作台会重启并切到新版本。回退使用 `Ctrl+K` 中的「回退到上一版」。项目和偏好保存在版本目录之外。工作台无法启动时，可以在解压目录执行 `.\nxs.cmd --rollback-build`，再打开 `nxs.exe`。

为已有便携安装生成更高构建号的应用更新包：

```powershell
python scripts/build_windows.py --release 20261210.2 --output outputs/nxs-windows
```

完整包构建额外接收 `--python-zip` 与 `--site-packages`。使用 Python 3.13.17 的 Windows x64 官方嵌入包，以及按 `scripts/windows-runtime-requirements.txt` 下载到独立目录的 Windows x64 CPython 3.13 wheels。构建脚本校验 Python 压缩包的 SHA-256，并使用 Windows 的 .NET Framework C# 编译器生成无控制台启动程序。

正式任务运行时，接棒、首段输出、重试、中断和完成都会触发对应动效。底部可切换动效强度，机械音效默认关闭。

原有入口完全保留：

```powershell
nxs          # 全屏 TUI（现状）
nxs "需求"   # 一次性任务
```

## Phase 1：后台常驻与无头底座

- **关闭即隐藏**：点窗口 `X` 只 `hide()`，后台引擎与队列继续跑；托盘右键仅 `打开工作台 / 暂停队列 / 彻底退出`。
- **零 Toast**：不调用 `QSystemTrayIcon.showMessage`，托盘图标只用黑白状态点表示空闲 / 运行中 / 待签署。
- **单实例 IPC**：第二个 `nxs --gui` 通过 `QLocalServer/QLocalSocket` 把 `--cwd / --run-id / 需求` 转给主实例并聚焦后退出。
- **退出语义**：有任务时弹出退出确认框（`Enter` 中断退出 / `Esc` 继续后台）；确认后先发 `CTRL_BREAK_EVENT`，最多等 5s，超时用 Windows Job Object 整组强杀；`state.json` 写 `interrupted`，并释放 `.nexus` 锁与 `workspace_locks`。
- **执行模型**：`nexus_core.supervisor` 每项目独立引擎、项目内串行、全局最多 2 个并行；超出排队。
- **数据底座**：`nexus_core` 兼容 `nexus.db`（WAL / busy_timeout / 单写者 / 首次备份 / `workspace_locks` / `nxs_schema`），真相源仍是 `.nexus/runs`。
- **检查点**：保留 `refs/nexus/checkpoints/<uuid>`，双写 `refs/nexus/runs/<run_id>/<kind>-NN` 与 `latest`。

## Phase 4：三入口协同

- `nxs --attach [--run-id]`：只读接管正在运行的流水线；TUI 在检测到同项目 GUI 持锁时也会自动进入该模式，不抢 `.nexus/run.lock`。
- `nxs --enqueue "需求"`：通过 QLocalSocket 把需求加入 GUI 队列；目标项目不是当前执行项目时会拒绝。
- `nxs "需求"`：无头执行，`run_started` / `run_finished` 事件写入 `nexus.db`。
- `nxs --background "需求"` + Ctrl+K「后台执行 · 项目」：独立子进程并发，最多 2 个；
  高危需求/计划/写后改动 fail-closed，日志落 `.nexus/background-*.log`。
  BackgroundManager 会 tail 最新 `run.log` / `state.json`：视图位于该项目时实时显示在对应阶段，
  切走时按项目缓冲、回来回放。
- `nxs --decompose-only "需求"` 先由军师整理意图，再由主指挥拆卡，写卡后退出。
- `nxs --sandbox-backend docker "需求"`：验收脚本进 PowerShell 容器执行
  （network=none、read-only rootfs、tmpfs /tmp、no-new-privileges、资源限额）；
  worker agent 仍由 Codex 原生沙箱约束。
- `python -m nexus_core.migrate [--dry-run] [--scan-root PATH]`：把旧 `T_*.md` 与 `TASK-*.md` 无损并入 `tasks` 表。
- [调度核心与运行数据](../nexus_core/README.md)

Phase 2 已接入影子时间河、DAG 自动连发与 Guard 规则引擎：

- GUI 在 Git 项目里启动 `ShadowWatcher`（3 秒），运行期间自动跳过；人类手改 Diff 会作为
  前置上下文交给军师，避免覆盖手写代码。
- 高风险需求（删 `.git`、强推、改锁文件等）在提交时走门禁条；常规需求不打扰。
- 验收连续失败两次后，执行者阶段显示 `[ BREAKER ]` 档案印章，运行挂起。
- `nxs --dag "需求"` 由主指挥拆卡，按依赖把主干交给执行者、简单工作交给助理，最后由军师终审汇总。

项目切换胶囊/Ctrl+K、TUI 只读接管与 `--enqueue` 分别属 Phase 3、Phase 4。

## 架构：为什么不用解析终端输出

- **输出**：`ui.write_event()` / `write_line()` / `write_pieces()` 全部收敛到 `ui._surface`。
  `gui/surface.py` 的 `QtSurface` 实现与 `tui.FullScreen` 相同的契约，worker 线程只写缓冲，
  GUI 线程每 40ms 排空。真实输出、流式片段、审批、状态行都不经过文本解析。
- **输入**：`gui/editor.py` 的 `GuiEditor` 继承 `repl.LineEditor`，只覆写唯一的阻塞点 `read()`。
  命令解析、`/resume`、技能、历史、草稿全部复用。审批把 `read_choice()` 转成底部门禁条。
- **宿主模块**：`python nxs.py` 的模块名是 `__main__`，GUI 通过参数接收 `_interactive_session`
  与宿主模块，**绝不二次 `import nxs`**（否则会得到第二个模块实例，`STAGES` 状态不共享）。

## Phase 3：零侵占、多项目与 DAG

- 打开「文件与历史」并搜索运行记录，或在「产物与差异」选择阶段、运行差异和检查点差异。快捷键分别为 `[` 和 `]`。
- **项目胶囊 + Ctrl+K**：点顶栏项目名打开项目选择器，可切换已接入项目或直接选择文件夹。
  `Ctrl+K` 打开完整的命令面板，包含项目总览、DAG 拆解、Workspace Detox、
  实验功能开关、手动检查点。平时完全隐身。
- **DAG 拓扑看板**：`单任务 / DAG 看板` 切换；节点显示任务状态
  pending / running / done / breaker，点击节点打开对应运行或任务详情。
- **影子刻度**：时间轴在 AI 检查点之间画极细虚线 `H` 刻度；悬停显示改动文件数，
  点击在「产物与差异」查看该段人工改动。
- **门禁**：常规全自动；Guard 高危或熔断才展开底部签署坞，`1/3` 或长按 `Enter 0.8s`。

**执行切换**：空闲时直接切到所选项目。原项目有任务或排队项时，可先查看所选项目，
原队列处理完后自动切换执行目录。

**运行 DAG**：打开「DAG 看板」，输入目标后按 Enter 或点「拆解并运行」。协作方式默认自动判断。
手动选择时，可以用「编排执行」按依赖分派，「严格流水线」逐卡交接，「执行与评审」验收并最多
退回修订一次，「并行分治」同时运行 2–3 个独立的 Codex 只读会话，完成后汇总，或用
「专家路由」将单项需求交给分析、方案或实现角色。写入项目的任务按顺序执行。
点卡片可查目标、验收标准、结果证据或对应运行。右上角可以切回以前的任务批次。
每批的计划和结果保存在对应运行目录的 `dag-plan.json`、`dag-result.json`。

## 界面实现

- `web/index.html`、`web/workbench.css`、`web/workbench.js` 负责工作台布局、任务状态和右侧详情栏。
- `workspace.py` 管理页内导航、返回栈、滚动区域及深浅色。`page_design.py` 提供图形标题和字段布局。
- `candidate_studio.py` 保持预览隔离，`product_tools.py` 提供蓝图、版本画布、验收和打包入口。
- `tokens.py` 和 `widgets.py` 还用于原生回退界面及审批控件。

## 功能

- 时间轴可选择检查点，双击复制续跑命令。回滚前展示变更清单，需要长按 0.8 秒确认，并自动生成恢复点。
- 文件与历史页支持运行记录搜索，产物与差异页可切换阶段和检查点。
- 门禁：常规内联条（1 允许 / 2 信任 / 3 拒绝）；验收、删除、回滚等高风险动作升级为
  反白签署令 + 0.6s 防误触 + 长按 0.8s
- 运行目录锁探针：另一个 nxs 进程占用时顶部显示 `BUSY`，并禁止回滚
- 设置：点选引擎即保存到桌面工作台偏好。前台未启动的阶段采用最新选择，正在运行的阶段继续原有引擎。重开工作台会恢复偏好，启动参数和环境变量仍可覆盖。
- 助理的 Agent 在设置独立选择，也可用 `--assistant` 或 `NXS_ASSISTANT` 指定。写入型任务默认仅允许通过隔离校验的 Codex。需要使用其他写入引擎时，可以显式通过 `--allow-uncontained-worker` 启动。
- 导出复盘报告：Markdown / JSON（三棒决策链、检查点、耗时、异常归因）

## 已知边界

- 时间轴回放展示的是该时刻已产出的产物，不是逐字节的文件快照回放。
- 运行中的 `Alt+Enter` 纠偏仍建议在 TUI 使用；GUI 里回车是排队，`Esc` 是中断。
- GUI 与 TUI 可以同时**看**同一条运行；写操作（续跑 / 回滚）由 `nxs.workspace_lock` 串行化，
  冲突时 GUI 会拒绝并提示。

## 自测

```powershell
python -m pytest -q tests/test_gui_lifecycle.py tests/test_gui_steer.py tests/test_gui_stream.py
```
