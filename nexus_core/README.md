# nexus_core 无头底座

Phase 1 的共享数据与进程底座。只依赖 Python 3.10 标准库，GUI / TUI / CLI 共用。

## 模块

| 文件 | 职责 |
| --- | --- |
| `paths.py` | `%LOCALAPPDATA%\AIDevNexus`、`\\?\` 项目根、UTC+8 时间、`proj_<ms>_<seq>` ID |
| `config_schema.py` | `<项目>/.nexus/config.json` 读写；兼容旧字段并扩展 `guardRules` / `shadowWatchEnabled` / `engines` |
| `db_ledger.py` | `nexus.db` 兼容账本：WAL、`busy_timeout=5000`、单写者队列、首次备份 |
| `lock_manager.py` | `.nexus/run.lock` 唯一权威锁 + `run.lock.json` 元数据 + 僵尸锁回收 |
| `git_refs.py` | 检查点双写 `refs/nexus/runs/<run_id>/<kind>-NN` 与 `latest` |
| `process_job.py` | Windows Job Object、`CTRL_BREAK_EVENT`、整组强杀 |
| `supervisor.py` | 每项目独立引擎、项目内串行、全局并行上限（默认 2） |
| `shadow_watcher.py` | 2–5 秒影子时间河；Git 用 `refs/nexus/watch/**`，非 Git 用文件快照 + difflib；手改 Diff 注入军师 |
| `guard_engine.py` | 规则级安全闸门；需求、worker 计划、写后改动、审批命令；常规放行，高危才签署 |
| `breaker.py` | 连续两次验收失败熔断；回滚挂起；`[ BREAKER ]` 状态 |
| `dag_engine.py` | Task 卡读写、拓扑排序、DAG 连续执行 |
| `detox.py` | 过期运行产物扫描 → `.nexus/trash` 归档 → 可恢复 |
| `features.py` | 实验开关；优先 `feature_mirror`，缺库时本地 JSON |
| `indexer.py` | 把真实运行的 `run_started/run_finished` 写入 `nexus.db` |
| `migrate.py` | 旧 `T_*.md` / `TASK-*.md` → 统一 `tasks` 索引 |
| `sandbox.py` | 沙箱后端审计 + Docker 验收容器（network none、read-only、资源限额）；worker agent 仍走 Codex 原生 |

## 数据契约

- **真相源**：`<项目>/.nexus/runs/<run_id>/` 下的 JSON/MD 文件。
- **nexus.db**：只做全局索引与审计；不写 `schema_migrations`，用 `settings.nxs_schema = {"version": 1}` 标记。
- **表**：复用 `projects / tasks / events / telemetry_usage / audit_log / settings / feature_mirror`，新增 `workspace_locks`。
- **不污染**：`locks` 仍是 nexus 的代码行锁；实验开关仍用 `feature_mirror`；不创建 `feature_flags`。
- **备份**：首次修改已存在的库前生成 `nexus.db.pre-nxs.bak`。

## 锁的两个文件

Windows 的 `msvcrt.locking` 是强制锁，`run.lock` 被锁住后**同进程其他句柄也无法读取**。因此：

- `.nexus/run.lock`：只加锁，不写元数据；
- `.nexus/run.lock.json`：`pid / run_id / project_id / started_at / heartbeat_at`，供 TUI 与 GUI 读取。

## Phase 2 工作流

- **影子时间河**：GUI 在 Git 项目里每 3 秒拍一次快照；检测到 `.nexus` 锁就跳过。
  运行开始时记基线，运行结束时把 AI 改动记成 `ai` 基线；下一次运行把“人类手改 Diff”
  注入军师上下文。不额外调用任何模型。
- **Guard**：`evaluate_text / evaluate_command / evaluate_paths` 只做判定；
  `nxs` 在高危需求时走现有门禁条（`1/2/3`），常规需求全自动放行。
- **DAG**：`nxs --dag "大需求"` 先让配置的军师 CLI 输出 DAG JSON，再按拓扑序逐卡执行
  完整三棒；`nxs --dag-file <json|目录>` 直接跑现成卡片。每张卡都走验收与检查点。
- **熔断**：同一任务连续两次验收失败后写 `.nexus/breaker.json`，回滚到检查点并挂起；
  GUI 在档案印章位置显示 `[ BREAKER ]`。

## 检查点引用

`checkpoints.create_checkpoint` 保存 manifest 后，`git_refs.sync_manifest` 会写：

```text
refs/nexus/runs/<run_id>/code-01
refs/nexus/runs/<run_id>/accept-02
refs/nexus/runs/<run_id>/latest
```

旧的 `refs/nexus/checkpoints/<uuid>` 保留，双写不破坏历史。

## 测试

```powershell
python -m unittest discover -s tests -p "test_nexus_core.py" -v
python -m unittest discover -s tests -q
```
