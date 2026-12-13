# nxs 使用手册

[返回首页](../README.md) · [桌面工作台](../gui/README.md) · [调度核心](../nexus_core/README.md)

本手册保留 1.8.8 的阶段说明和历史终端示例。当前命令参数以 python nxs_entry.py --help 为准。

## 桌面工作台（GUI）

```powershell
nxs --gui          # 黑白灰「高定刊物 × 瑞士网格」桌面工作台
nxs --gui --demo   # 只用演示数据预览界面，不调用模型
```

GUI 与全屏 TUI 共用同一套流水线、检查点与 `.nexus` 数据，不是外挂壳。
控制层是 Liquid Glass 悬浮坞 / 状态胶囊 / 游标，内容层保持哑光不透明；
三棒分别用虚线框、反白墨块、双线刻度区分；支持真实 diff、检查点回放与长按签署回滚。
Phase 1 已落地：关闭窗口隐藏到托盘、单实例 IPC、每项目执行引擎、`nexus.db` 兼容账本、
统一锁与检查点 ref 双写。Phase 2 已落地影子时间河、Guard 规则引擎、熔断与 Task DAG：
`nxs --dag "大需求"` 由军师整理意图，主指挥拆卡并按依赖分派；`--dag-file` 可直接跑现成卡片。
Phase 3 已落地零侵占主画布、`[`/`]` 抽屉、项目胶囊 + `Ctrl+K` 命令面板、
影子刻度与 DAG 拓扑看板。Phase 4 已落地 `--attach` 只读接管、`--enqueue`、
`python -m nexus_core.migrate` 历史迁移与 CLI 运行入库；GUI 执行引擎可在空闲时
通过 `Ctrl+K` 切换，后台并发用独立 `nxs --background` 子进程（最多 2 个），
查看该项目时实时进主泳道。
`--sandbox-backend docker` 可把验收脚本放进 PowerShell 容器执行；worker agent
仍由 Codex 原生沙箱约束。

## 启动

从要操作的项目目录运行 `nxs`。会话的历史、日志与检查点保存在该项目的 `.nexus/`。

```powershell
nxs --theme whitespace
```

## 操作

| 操作 | 效果 |
| --- | --- |
| `Enter` | 空闲时发送需求。运行时排队，当前轮结束后接着执行。 |
| `↑` | 运行时从队列取出最后一条未执行的指令。空闲且没有候选时查历史。 |
| `Alt+Enter` | 运行时发纠偏。Codex 交互执行器接到当轮任务，其他引擎在下一棒读取。 |
| `Ctrl+J` | 换行，适合缺少组合键支持的 Windows 终端。 |
| `Ctrl+V`、`Alt+V` | 插入系统剪贴板的文字或图片。若 Windows Terminal 先处理 Ctrl+V，使用 Alt+V 将剪贴板交给 nxs。 |
| 滚轮、`PgUp`、`PgDn`、`End` | 查看输出历史，或恢复贴底跟随。鼠标报告模式下按住 Shift 可拖选复制。 |
| `Ctrl+O` | 展开或收起最近的日志块或 Diff。 |
| `Ctrl+P` | 展示输入框里最后一次粘贴的预览。 |
| `Esc`、`Esc Esc` | 执行时中断。空闲时连按两次查看检查点。 |
| `Ctrl+Y` | 恢复刚用 Esc 或 Ctrl+U 清掉的输入。 |
| `Shift+Tab` | 切换默认推理档和快速档。 |
| `/resume [关键词]`、`/resume 运行编号` | 检索任务摘要或续跑指定任务。`nxs -c` 续最近一次未完成的任务。 |
| `/rollback` | 预览变动文件后选择仅回退文件，或一起恢复对话和草稿。 |
| `/make 名称` | 在当前目录下创建一个新工作区目录。 |

在全屏终端中，军师用 `nxs-handoff` 交接整理过的需求。主指挥制定执行计划并分派给执行者和助理。工作区检查点保存在各运行目录，验收失败先恢复改动，再将报错摘要交回主指挥更新计划，最多返工两轮。验收后由军师核对产物并汇总交付。

全屏单 Codex 执行者使用本机 `codex app-server`。收到引擎审批请求时，`1` 仅允许本次，`2` 在当前会话信任同一目录下完全相同的命令，`3` 拒绝并输入修改意见。独立验收脚本仍需单独批准，并绑定完整脚本的 SHA-256。支持 OSC 8 的终端可以打开本地文件链接。Windows 上已注册 VS Code URL 处理器时，带行号的源码链接会定位到该行。Windows Terminal 的通知通过系统托盘显示，其他已识别终端可使用 OSC 9 或 OSC 777。OSC 52 复制需要显式开启 `NXS_OSC52=1`。

## 兼容范围

- `NXS_PLAIN=1`、`NXS_NO_TUI=1` 和管道环境走原有滚动式输出。并行执行者保留原有 CLI 路径。
- Git 检查点使用临时索引，覆盖 Git 管理的文件和未忽略的新文件。非 Git 模式使用内容备份。回滚前生成恢复点，以便撤回本次回滚。
- 检查点覆盖每轮执行、带审批的工具操作和调度器的独立验收。具体哪些工具弹出审批由 Codex 的审批策略与终端支持决定。
- agy 连接异常时，可用 `--strategist claude` 继续跑三棒，也可用 `--quick` 跳过架构阶段。

以下是命令、配置和运行产物的详细参考。

# nxs 1.8.8 —— 三棒流水线

需求 → 军师翻译意图 → 主指挥拆解分派 → 执行者做主干、助理做简单任务 → 真实验收 → 军师终审并汇总。

在任意项目目录执行，全程单窗口实时刷出，产物落 `<项目>/.nexus/runs/<运行编号>/`。

```powershell
nxs "给订单模块加导出 Excel"
```

```
① 军师   只读                     → 01-brief.md   需求意图、约束和验收标准
② 主指挥 只读                     → 02-plan.md    任务拆解、分派和验收命令
③ 执行者做主干，助理做简单任务   → 03-exec.md    实现记录和核对结果
④ 调度器独立复跑验收命令
⑤ 军师   只读                     → 04-review.md  审核结论和合并后的交付说明
```

## 安装

把本目录加入 PATH，然后在任意项目里敲 `nxs`。依赖：Python 3.10+、`codex`、`claude`、`agy`（或 `gemini`）已安装并登录。

```powershell
$env:Path += ";$((Get-Location).Path)"
```

文件：`nxs.py`（主程序）、`ui.py`（终端界面层）、`tui.py`（全屏 TUI）、`repl.py`（交互输入框）、`events.py`（不可变事件）、`run_state.py`（任务状态规则）、`checkpoints.py`（状态落盘与工作区检查点）、`nxs.cmd`（PATH 包装）、`roles/*.md`（角色提示词）。

## 界面

nxs 1.8.8 提供三套终端主题。TTY 环境下默认进入 Claude Code 式全屏 TUI，包含像素 Logo、顶部项目信息、流式对话区、置底输入框和状态栏；主输出区没有左右边框。设置 `NXS_NO_TUI=1` 或使用 `NXS_PLAIN=1` 时回到滚动式极简首页：

```
  nxs 1.8.8 · 三棒流水线
  C:\work\erp · main ● 2 处未提交
  agy ❯ claude ❯ codex · ✔ ok 77s 2026-11-27 22:04

  输入需求回车开始 · / 命令 · $ 技能 · Ctrl+C 退出

❯
```

| 主题 | 效果 | 动效 |
| --- | --- | --- |
| `plain`（默认） | ASCII 分隔、无颜色、无 Truecolor；保留全屏 TUI 与输入框 | 完全静态 |
| `whitespace` | 开放细线分区、单一青色强调、Unicode 字形 | 33ms 帧步进，静默时显示状态心跳 |
| `neon` | 青粉柔光、开放标题线；Truecolor 终端启用 RGB | 16ms 帧步进，静默时显示状态流光 |

主题优先级是 `--theme` > `NXS_THEME` > `plain`。交互中可用 `/theme` 查看当前主题与生效能力，用 `/theme neon` 即时切换；切换只对本次会话生效，不写配置文件。`plain` 只是单色皮肤：仍是全屏 TUI，补全、多行、粘贴折叠、历史都可用；用 `NXS_PLAIN=1` 可退回无 ANSI 的滚动式界面，`NXS_NO_TUI=1` 只关闭全屏。

跑起来之后：每棒带 `[1/3]` 序号、结束打 `✔ 军师完成 21.4s · 01-brief.md · 1393 字 · rc=0`，
底下是开放的结果分区：

```
── 完成 ───────────────────────────────────────────────────
  结果  ok
  用时  77s
  改动  tempconv.py
  验收  ✔ 通过
  产物  .nexus\runs\20261127-220404
──────────────────────────────────────────────────────────
```

宽度按**显示宽度**计算，ANSI 序列按 0 列、中文按 2 列，截断时保留颜色重置并关闭 OSC 8 链接。非 TTY、`TERM=dumb`、`NO_COLOR`、旧 conhost 或未开启 Windows ANSI 时自动关闭颜色、同步输出、动效和 OSC；`plain` 始终使用 ASCII 字形。

## 用法

| 命令 | 作用 |
| --- | --- |
| `nxs "需求"` | 开发需求走三棒；问候等简短闲聊由主指挥单独回答 |
| `nxs "需求" --theme neon` | 本次使用霓虹主题 |
| `nxs "需求" --theme plain` | 本次使用单色静态皮肤（默认） |
| `nxs "需求" --auto` | 不打断，闸门只记录；不等于验收批准 |
| `nxs "需求" --approve-acceptance SHA256` | 非交互模式批准指定摘要的验收脚本 |
| `nxs "需求" --allow-uncontained-worker` | 显式允许未验证隔离的 worker，并记录风险 |
| `nxs --doctor` | 查看槽位设置，核对 CLI 是否安装、能否启动 |
| `nxs --doctor --probe` | 向当前配置的模型各发一次简短探测，可能产生调用费用 |
| `nxs --dry-run "需求"` | 预览命令，不调用模型、不写入工作区 |
| `nxs --quick "需求"` | 跳过军师、使用低推理档，照常审批验收 |
| `nxs --verify-only --approve-acceptance SHA256` | 只复跑最近一次任务书里的验收命令 |
| `nxs --resume` | 续跑最近一次 |
| `nxs --resume --run-id 运行编号` | 续跑指定任务，编号在结果卡和运行目录里 |
| `nxs --stage 2` | 从第 2 棒开始（复用已有产物） |
| `nxs --verbose` | 军师/指挥也打完整输出（默认只打骨架） |
| `nxs --no-diff` | 跑完不展示 git diff |
| `nxs --with-skills` | 允许各 CLI 加载自己的技能库（默认关闭） |
| `nxs --strategist claude` | 军师换成别的 CLI（agy/gemini/claude/codex/pi） |
| `nxs "需求" --cwd D:\proj` | 指定工作根目录 |

在交互窗口可用 `/quick 需求` 快速执行本条任务，或用 `/resume 运行编号` 续跑指定任务。用 `/task 需求` 强制按任务处理输入。用户主目录和磁盘根目录只接收闲聊；执行任务前先进入具体项目目录。

环境变量：`NXS_STRATEGIST` / `NXS_COMMANDER` / `NXS_WORKER` 选择 CLI；`NXS_THEME` 选择默认主题。

终端降级变量：

- `NO_COLOR`：存在即关闭 ANSI 颜色、同步序列和动效。
- `NXS_REDUCED_MOTION=1`：保留颜色，但关闭状态行动效。
- `NXS_MOTION=0`：关闭动效；`NXS_MOTION=1` 可恢复，但 `NXS_REDUCED_MOTION` 优先。
- `NXS_PLAIN=1`：旧版兼容开关，关闭 ANSI/Unicode 字形并让输入框退回普通输入。
- `NXS_NO_TUI=1`：跳过 Alternate Screen 全屏模式，保留滚动式极简首页；非 TTY 自动生效。
- `NXS_WIN32_INPUT=0/1`：强制关闭/开启 Windows 原生 win32-input-mode。老 conhost 默认不开启，避免 VT 输入绕过系统输入法（只出拼音、无候选窗）。
- `COLORTERM=truecolor` / `24bit`、`WT_SESSION`、`TERM_PROGRAM`：用于识别 Truecolor 与现代终端；Windows 还需 ANSI 开启成功。
- `NXS_OSC52=1`：在已识别的 TTY 上显式启用 OSC 52 复制；默认关闭，`NO_COLOR`、非 TTY 和未知终端仍不启用。
- 输出重定向到文件或管道时自动关闭 ANSI、DECSET 2026 和状态行。

## Phase 1：流式交互底座

Capable TTY 下使用内存转录视口，原始日志仍完整写入 `run.log`。`PgUp/PgDn` 翻阅历史，`End` 恢复跟随，`Ctrl+O` 展开或折叠最新日志块；窗口尺寸变化会重新排版。`NXS_PLAIN=1`、非 TTY 和未知尺寸终端只追加输出。

子进程输出被包装为不可变 `OutputEvent`，过滤掉的原始行保留在折叠块中，展开时不会丢内容。键盘输入使用独立广播队列，并行 worker 的 Ctrl+C 会取消整组并恢复 worker 前检查点。

## Phase 2：状态机、审批与 Checkpoint

`state.json` 增加 `phase`、`repair_round`、`last_error`，缺少新增字段的旧状态文件可自动推导迁移。状态文件写为单行 UTF-8 JSON，字段与层级兼容缩进版，读写上限 4 MiB。状态损坏、字段不合法或超限时，续跑和复跑验收会报错退出，保留原记录。worker 每次尝试前创建检查点，验收失败时恢复并重跑，初次尝试后最多两轮修复；耗尽或恢复失败立即停止。

Git 检查点使用独立 `GIT_INDEX_FILE`，覆盖脏文件、未跟踪文件和删除，不污染真实暂存区。非 Git 项目保存实际文件备份与 SHA-256 清单；符号链接、路径逃逸、备份损坏和并发修改都会 fail-closed。

验收脚本会展示完整内容、cwd 和 SHA-256，终端控制字符以转义形式显示。执行器从工作区外的绝对 PATH 路径选择，脚本在运行目录原子落盘并复核字节。Windows 在执行期间为验收文件及其运行目录启用系统文件共享保护。交互模式必须输入 `yes`；非交互模式必须提供完全匹配的 `--approve-acceptance`。`--auto` 不是批准。

Codex worker 默认使用 `workspace-write` 并设置 `sandbox_workspace_write.network_access=false`。其他没有已验证原生隔离的 worker 默认拒绝启动，只有显式 `--allow-uncontained-worker` 才放行，并把警告写入 `state.json`。

### guard 副本治理接入（二期收尾）

- 派发前调用 `guard resolve` / `guard check`；目标不是 active 根时拒绝执行，并报出正确 active 根。
- `nxs-handoff` 的 `files` 转成 active 根下的绝对路径；`files_rel` 保留原相对路径，供人对照。
- `runs/<id>/base` 写入 `.project-id` 或 `guard.json` 指纹；`run/guard.json` 记录本次判定。
- Git 项目不再复制整份 base：用基线 Git 树哈希（`baseline-tree.txt`）生成 `patch.diff`；非 Git 项目仍落内容基线。
- 运行成功后自动清理 `base`，保留 `baseline.json` / `baseline-tree.txt` / `changes.json` / `patch.diff`；`NXS_KEEP_BASE=1` 可保留 base 以便排查。

## Phase 3A：富输入基础

输入框以 `Segment[]` 为权威状态，文本、`@file` 和图片标签分别保存。Bracketed Paste 支持分片转义；超过 3 行或 300 字符的粘贴只显示摘要，提交时还原完整内容，一次 Backspace 删除整段。

`@` 触发项目文件补全，排除 `.git`/`.nexus`、符号链接、越界路径和超过 1 MiB 的文件。候选只在插入前再次校验，文件被删除或移动时不会写入失效路径。

每个项目在 `.nexus/input-state.json` 独立保存有界历史和草稿，原子落盘，不保存图片字节。`↑/↓` 在无候选时翻阅历史；有 `/`、`$`、`@` 候选时优先导航候选。

输入编辑支持 `←/→`、`Home/End`、`Delete`、`Ctrl+A/E`、`Ctrl+U/K`，文本、换行、粘贴和候选都插入到光标处。`Enter` 提交，`Ctrl+J` 换行；Windows Terminal 会请求原生 win32-input-mode，直接支持 `Shift+Enter` 与 `Alt+Enter`，无需修改终端设置。传统 PowerShell 不支持该协议时使用 `Ctrl+J` 降级，并且不开启 VT 输入，系统输入法的候选窗照常可用。

`_execute()` 每次只读取一次项目根目录 `NES.md`，作为独立项目上下文注入所有阶段和修复 prompt，不改写用户原始需求。

## 原版 Phase 3B1：滚动式界面的运行期输入

任务执行期间仍可编辑输入。非最终棒按 Enter 提交的内容只作为下一棒 steering；当前 CLI 使用一次性 `-p` 且 stdin 关闭，因此不会声称实时注入当前子进程。最终 worker 期间提交的任务按顺序进入跨任务 type-ahead，下一轮交互自动接上。

运行期输入复用 Phase 1 的唯一键盘线程，不新增读取线程。Ctrl+C 仍取消整组 worker 并执行 Phase 2 的 checkpoint 恢复，不会混入 steering 或 type-ahead。

成功任务后显示一条灰色 Ghost Text 下一步建议，`Tab` 或 `→` 接受，继续输入即隐藏；建议不调用模型，也不持久化。

## Phase 3B2：剪贴板与 OSC

原始输入模式下按 `Ctrl+V` 调用 Windows 原生 PowerShell 剪贴板边界。文本作为单个原子粘贴 Segment 插入，图片最多保存为 `.nexus/input-assets/<UUID>.png`，只把标签和路径放进 Segment、prompt 与 `input-state.json`，不传播图片字节或 base64。图片读取失败、格式不受支持或剪贴板为空时明确警告，不生成假图片。

终端能力按 `WT_SESSION`、`TERM_PROGRAM`、`TERM` 保守识别。支持的终端会用 `file:///` OSC 8 链接显示改动文件、阶段产物和结果路径，截断时自动关闭链接；不支持的终端显示普通标签。OSC 52 默认关闭，只有显式 `/copy` 才可能发送，并且只复制最近一次运行的日志或结果**路径**，不复制日志正文或秘密。

通知只在需要人工确认的闸门、验收审批和最终结果时发送。Windows Terminal 使用系统托盘通知，iTerm2 使用 OSC 9，WezTerm 使用 OSC 777；`NXS_PLAIN=1`、非 TTY、`NO_COLOR`、`TERM=dumb` 和未知能力不输出任何 OSC。

限制：真实剪贴板文本/图片、OSC 52 写入效果、链接点击和桌面通知仍需在可见 Windows Terminal 中人工复核；PTY 只验证确定性的 OSC 字节与 `/copy` 回退。图片依赖 Windows Forms/System.Drawing，当前支持 Bitmap、PNG、JFIF/JPG，并统一转存为校验过的 PNG；远程桌面、剪贴板锁定或缺失 PowerShell 时可能失败。

## Phase 4A：统一动效时钟与三核反馈

状态动画由无线程 `Ticker` 按 30fps 边界驱动，空闲时挂起，不新增定时器线程。agy 使用 120ms 星光序列，claude 使用 80ms 盲文序列，codex 使用 100ms 机械脉冲；所有字形单列宽，状态计时定宽，PTY 实测宽度抖动为 0。

Truecolor 终端下，活跃标签使用 1.8s 周期流光，活跃光点使用 1.6s 正弦呼吸并按 15fps 更新。低色深终端关闭 RGB 流光但保留字形动画；plain、非 TTY、NO_COLOR、reduced-motion 保持静态降级。输入队列激活时等待缩短到 10ms，输入和取消优先于下一动画帧。

## Phase 4B1：自适应显示吐字

具备视口能力的单 worker 输出使用 `DisplayPacer` 平滑显示：积压少时每 16ms 释放 2–3 个显示单位，积压多时按比例加速追赶。ANSI/OSC 序列不会被拆开，同一 `run_id` 的片段在视口中合并后再换行。

原始 `chunks`、`run.log`、`OutputEvent` 顺序和 `stream_run()` 返回文本完全不受动画影响；EOF 立即排空显示队列，不等待 cosmetic tail。并行 worker、plain、非 TTY、NO_COLOR、reduced-motion、未知尺寸和渲染失败路径保持立即输出。

## Phase 4B2：软收拢与微衰减

阶段完成符号先保持亮绿 250ms，再在 400ms 内衰减到暗绿；失败状态使用对应红色衰减。日志块收起时按 6 行 → 3 行 → 1 行 → 摘要过渡，总时长约 120ms，原始 `raw_lines` 仍保留供 Ctrl+O 展开。

复制成功等轻提示分四阶灰度在 1.2s 内渐隐；引擎交接箭头高亮扫过 300ms。所有效果由现有 Ticker、`stream_run()` 循环和编辑器空闲回调驱动，不新增线程或定时器；按键、输入和取消始终优先于效果帧。

Truecolor 使用插值颜色，低色深使用离散 ANSI 阶；plain、非 TTY、NO_COLOR、reduced-motion 和未知能力不产生动画重绘。配置切换、最终行和退出清理会结束残留效果，避免留下亮帧或旧定时状态。

## 交互输入框：`/` 命令与 `$` 技能

直接敲 `nxs` 进入输入框（不是光秃秃的 `>`）：

```
  nxs 1.8.8 · 三棒流水线
  C:\work\erp · main ● 2 处未提交
  agy ❯ claude ❯ codex → pi · ✔ ok 84s 2026-11-27 23:06

  输入需求回车开始 · / 命令 · $ 技能 · Ctrl+C 退出

❯ /f
  ❯ /fast    切换低推理档（更快）
```

- 键入 `/` 立刻弹出命令表，继续打字自动过滤，`↑↓` 选、`Tab` 补全
- 键入 `$` 弹出技能表（从五个技能库里汇总，同名只留一份），选中后**三棒都会带上这份技能正文**
- 输入框上方常驻提示，不用记命令

| 命令 | 作用 |
| --- | --- |
| `/help` | 全部命令 |
| `/theme` | 查看当前主题与终端能力 |
| `/theme neon` | 切换主题，可选 whitespace / plain / neon |
| `/doctor` | 体检 CLI 与技能库 |
| `/fast` | 切换低推理档 |
| `/auto` | 切换不打断 |
| `/skills` | 列出全部技能 |
| `/stage 2` | 从第 2 棒重跑 |
| `/resume` | 断点续跑 |
| `/verify` | 只复跑上次验收 |
| `/copy` | 复制最近运行日志路径；`/copy result` 复制结果路径 |
| `/quit` | 退出 |
| `$名字` | 选中技能（如 `$poster`），随后输入需求 |

## 多个执行者：并行，由指挥分派

```powershell
nxs --worker codex,pi "需求"
```

指挥在任务书里多写一节 `## 分派`，把改动按**互不重叠的文件组**拆给不同执行者；
nxs 解析后让它们**同时开工**，各自只改自己的文件，最后统一跑一次验收。

```
并行执行：2 个子任务 → codex / pi
  [1] codex   calc.py
  [2] pi      strings.py
✔ [1] codex   31.2s  ·  calc.py
✔ [2] pi      41.4s  ·  strings.py
```

拆不开（改动集中在同一批文件）时，指挥只写一个执行者，自动退回单执行者模式。
`--worker a,b` 同时具备**接力**语义：若某个执行者进程失败，会换下一个重跑（BLOCKED 不接力）。

**并行跑时每个执行者都必须守两条**：不许碰别人负责的文件、不许跑 git/装依赖这类改全局状态的命令。
nxs 仍会在整段并行结束后比对 HEAD——实测 pi 会自己 `git commit`，发现后自动 `reset --soft` 撤销，
改动原样留在工作区。



```powershell
nxs --strategist agy --commander claude --worker codex "需求"
nxs --commander agy "需求"          # 指挥临时换成 Gemini
nxs --worker pi "需求"              # 执行者换成 pi
nxs --worker pi,codex,agy "需求"    # 多个执行者：失败自动接力
```

**执行者可以配多个**，逗号分隔，按顺序接力：前一个超时/报错/输出不合格，自动换下一个，
并把「仓库可能已被改到一半，先核对 git status」写进下一棒的提示词。BLOCKED 不接力
（那是任务书的问题，换人没用）。

**读写能力跟着槽位走，不跟 CLI 走**——同一个 CLI 在军师/指挥槽是只读，在执行者槽才允许改文件：

| CLI | 军师 / 指挥（只读） | 执行者（可写） |
| --- | --- | --- |
| agy | `--mode plan` | `--mode accept-edits` |
| claude | `--permission-mode plan` | `--permission-mode acceptEdits` |
| codex | `-s read-only` | `-s workspace-write` |
| pi | `--tools read,grep,find,ls` | `--tools read,edit,write,bash,…` |
| gemini | `--approval-mode plan` | `--approval-mode yolo` |

## 技能库：默认不加载

审计过一次并做过清理（备份在 `%USERPROFILE%\.nxs-backup\skills-<时间戳>\`，附 `restore.ps1`）：

- 移走 **25 个坏技能目录**（8 个唯一技能，frontmatter 用 `------` 收尾，规范是 `---`）
- 归档 **13 个与 `~/.agents/skills` 完全重复的** `.codex/skills` 副本

清理后 codex 那 17 行 `failed to load skill` 归零。当前各库：

```
codex    64 个  约 4397 token
agents   36 个  约 1239 token
gemini   62 个  约 4358 token
claude   99 个  约 5632 token
pi       71 个  约 5644 token
```

nxs 默认使用内置角色提示词，关闭各 CLI 加载外部技能的选项：

| CLI | 瘦身开关 |
| --- | --- |
| agy | `--disable-slash-commands` |
| claude | `--disable-slash-commands --strict-mcp-config` |
| pi | `--no-skills --no-mcp` |
| codex | `-c mcp_servers={} -c project_doc_max_bytes=0` |

codex 那两个 `-c` 分别干掉 6 个 MCP 服务器的工具定义和 30KB 的 `~/.codex/AGENTS.md` 注入。
想恢复：`nxs --with-skills "需求"`。体检：`nxs --doctor`。

实测（同一 tempconv 任务）：

- `--commander agy`：16s 出任务书，但只有 569 字，比 claude 的 1600–2400 字简略得多
- `--worker claude`：能改文件（实测改对了），但 **print 模式下跑不了 Bash**，它自己没法跑测试，只能靠调度器复跑验收
- `--strategist codex`：能用，但会把自己的启动横幅（workdir/session）混进产物
- `--worker agy` / `--worker gemini`：未实测

## 速度：三档，实测同一任务

| 用法 | 实测 | 差别 |
| --- | --- | --- |
| `nxs "需求"` | 168–210s | 三棒都用各自默认档（高推理） |
| `nxs --fast "需求"` | 97–138s | 三棒统一降到 low effort |
| `nxs --fast --skip-strategist "需求"` | 73s | 跳过军师，直接让指挥拆解你的原话，闸门转到指挥 |

单棒耗时占比（实测）：军师 21–43s、**主指挥 37–100s**、执行者 25–84s。
指挥最慢是因为本机 `claude` 走的是第三方网关，连"只输出两个字"都要 34s——这是模型链路延迟，不是 nxs 的调度开销。

还可以只降某一环的档位：`nxs --effort medium "需求"`（可选 low/medium/high/xhigh/max）。

## 屏幕上会显示什么

- **心跳**：超过 1 秒没输出，横幅下方原地刷状态行；`whitespace` 使用 33ms 帧步进，`neon` 使用 16ms，`plain` 与 reduced-motion 不重绘。管道重定向时自动关闭
- **骨架**：军师和指挥默认只打 `##` 标题 + 每节第一行，其余折叠成一行提示；全文仍在 `01-brief.md` / `02-plan.md` 里
- **噪声折叠**：codex 那十几行 `failed to load skill` 收成 `（已折叠 18 行无关日志）`
- **任务书回显折叠**：codex 会把整段 prompt 回显一遍，已按行匹配折掉（通常 80 行上下）
- **真实改动**：跑完打「本次改动」清单（新增 / 修改 / 删除 / 改名），按内容哈希判定；git 不跟踪的生成物单独一栏；逐行显示 `+/-`，完整补丁存 `patch.diff`

## 改动清单：内容级比对

「这次到底改了什么」不再依赖 `git status`。每次运行在开跑前建立全量基线，跑完重扫一遍，两边做内容级差集：

- **判定依据是 SHA-256**，不是时间戳：跑前就脏的文件、改了又改回原样的文件都不会被误报或漏报
- **删除、改名也算改动**：内容相同的一对删除 + 新增会被识别成改名
- **`.gitignore` 里的文件照样看得见**：`dist/`、日志、SQLite 单独列在「生成/忽略文件（git 不跟踪）」一栏，不混进代码改动
- **非 git 项目完全可用**：以前非 git 目录一律报「没有任何文件变动」，现在是同一套清单
- **补丁只含本次内容**：基线里存了小的文本正文，`patch.diff` 由它和当前内容对比生成，不会混进跑前的历史未提交改动
- **并行执行抓越界**：每个执行者分派的文件会对照实际改动，任务书没分派却被改的文件单独警告

产物里新增 `baseline.json`（基线清单）、`base/`（基线正文，文本 ≤ 512 KiB）、`changes.json`（机器可读的改动清单）。

排除规则：默认跳过 `.git`、`.nexus`、`node_modules`、`__pycache__`、`.venv`、`target` 等依赖/缓存目录（完整列表见 `checkpoints.py` 的 `MANIFEST_EXCLUDED_DIRS`）。改动清单也跳过 `.env` 和 `.env.*`，以免把配置正文放入报告。项目根放一个 `.nexusignore`（一行一个 glob，`#` 注释）可继续追加排除。

已知边界：

- 只监控当前工作目录；执行者写到目录之外（如 `~/.claude`）不在清单里，这取决于 CLI 自己的沙箱
- 符号链接、非普通文件跳过不扫
- 单个文件超过 512 KiB 不存基线正文，只按哈希列出改动、不生成补丁；超过 512 MiB 只按大小 + 时间戳判等
- 内容级扫描是额外的启动开销：本仓库（十来个文件）0.0s，几万文件的大仓会慢一些

## 闸门：什么时候会停下来问你

只有军师那一棒默认设闸：

- `NEED_CONFIRM: yes` 或 `CONFIDENCE: low` → 停下，摊出「歧义与默认假设」，等你输入
- `CONFIDENCE: medium` → 黄色警告，继续
- 解析不到这两行锚点 → 按 low 处理（宁可多问，不拿残缺内容喂下一棒）

停下来时：`回车`=按它的默认假设继续 ／ `输入补充说明`=重跑这一棒（最多 3 次）／ `q`=中止。

主指挥那棒只在 `NEED_CONFIRM: yes` 时停，`--auto` 全部不阻塞。

## 三道保险

1. **验收由调度器独立复跑**：把任务书里 ```powershell 块整段落成 `.nexus/runs/<运行编号>/acceptance.ps1` 执行，拿真实退出码。Codex 说"测试通过"不算数。
2. **改动范围对比**：跑前建立全量内容基线（路径 + 大小 + SHA-256），跑完重扫一次，差集就是本次改动——包括 `.gitignore` 里的生成物、删除和改名，非 git 项目同样有效。
3. **不自动 commit / push**，只提示改动清单。

## 失败处理

- 任一棒失败（超时、崩溃、锚点缺失）→ 自动重试 1 次，重试时把失败摘要带进提示词
- 仍失败 → 停在原地，保留全部产物，可 `nxs --resume`
- 执行者输出 `BLOCKED:` → 说明任务书有缺口，直接停并提示 `nxs --stage 2` 重写任务书（重跑同一份没有意义）
- `Ctrl+C` → 杀进程树，产物不丢

## 这台机器上实测出来的坑

| 现象 | 原因 | 现在的做法 |
| --- | --- | --- |
| 提示词只送到第一行 | npm 的 `<cli>.cmd` 会过 cmd.exe，参数里的换行和 `& \| < > ^` 被破坏 | 绕过 shim，直接调包内 `claude.exe` / `node codex.js` |
| `gemini` 报 `client is no longer supported` | Gemini Code Assist 个人版客户端已被 Google 停止服务 | 军师默认改用 `agy` |
| `agy` 报地区不支持 | 出口 IP 不被接受 | 换节点后可用；仍需 `--dangerously-skip-permissions`，否则 headless 无法弹权限框 |
| 执行者跑不了 `python` | 沙箱只允许访问工作目录，解释器装在别处 | 自动 `--add-dir <python 所在目录>` |
| 沙箱内 `python` 指向 WindowsApps 别名 | PATH 顺序 | 提示词里直接给出 `sys.executable` 绝对路径 |
| 单次调度 4–5 万 token | 三个 CLI 各自的全局 AGENTS.md / skills 注入 | 属固定开销，任务书本身只有 1–3k |

## 产物

```
.nexus/
  .gitignore          # 内容为 *，不进版本库
  input-assets/       # Ctrl+V 图片，UUID 命名的单个 PNG
  run.lock            # 进程退出后由系统释放工作区锁
  runs/<运行编号>/
    acceptance.ps1    独立复跑的验收脚本
    01-brief.md       军师分析
    02-plan.md        任务书
    03-exec.md        执行者全过程日志
    03-answer.md      执行者最终回答（-o 落盘，判 BLOCKED 只看这个）
    baseline.json     跑前的全量内容基线（路径 + 大小 + SHA-256）
    base/             基线正文（文本 ≤ 512 KiB），用于生成精确补丁
    changes.json      本次改动清单（机器可读，含 ignored 标记）
    patch.diff        本次真实改动的完整补丁
    run.log           全量日志
    state.json        断点状态
    result.json       给自动化读取的任务结果
```

每次新任务使用独立编号。旧的时间戳编号仍能续跑，`--stage` 和 `--verify-only` 也能配合 `--run-id`。同一 Git 工作区的根目录和子目录共用写入锁。

自动化从本次运行的 `result.json` 读取 `schema_version`、`run_id`、`status`、`exit_code`、`acceptance`、`changed_count` 和 `elapsed_seconds`。状态从 `running` 更新为 `succeeded`、`already_satisfied`、`failed` 或 `cancelled`。验收通过且无需改动时返回 `already_satisfied`。进程被强制终止时，文件可能停留在 `running`，调用方可结合进程状态判断。`--verify-only` 的复跑结果记录到 `state.json` 的 `acceptance`。

## 本次 1.8.8 范围

1.8.8 原版已实施三主题、开放分区、ANSI 宽度处理、共享输出锁、DECSET 2026、流式事件视口、审批与 Checkpoint、Segment 富输入、运行期 steering/type-ahead、Phase 3B2 的剪贴板与 OSC 能力，以及内容级改动清单（`baseline.json` / `changes.json` / `patch.diff`）。`STAGES`、`PROFILES`、`build_cmd()`、`run_stage()` 的三棒业务控制流和既有子进程参数保持不变。

主题不持久化，也没有新增动画线程。真实桌面通知和真实剪贴板图片提取需在可见终端验证。

## 退出码

`0` 成功或验收通过且无需改动 ／ `1` 任务失败或验收未通过 ／ `2` 参数、历史任务或工作区不可用 ／ `130` 用户取消任务

## 附：nexus_dispatch.py

上一版的**双棒**实现（DeepSeek 出任务书 + Codex 执行，纯标准库、不依赖任何 CLI 调度），
`nxs` 是它的三棒升级版。两套都保留，互不影响。

