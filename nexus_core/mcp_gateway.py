# -*- coding: utf-8 -*-
"""Local MCP (Model Context Protocol) JSON-RPC 2.0 stdio gateway for Gembridge nxs.

Exposes DAG orchestration, race scorecard & 3-way merge, recorded Playwright
regression, project taste & pitfall memory bank, and three-engine win-rate radar
as standard MCP tools for external agent clients.
"""
from __future__ import annotations

from contextlib import redirect_stdout
import json
from pathlib import Path
import sys
from typing import Any, TextIO

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "nxs-mcp-gateway"


def _get_host(host: Any = None) -> Any:
    if host is not None:
        return host
    import nxs
    return nxs


def _resolve_root(arguments: dict[str, Any], default_cwd: Path) -> Path:
    raw = str(arguments.get("project_root") or arguments.get("cwd") or "").strip()
    root = Path(raw).resolve() if raw else default_cwd.resolve()
    if not root.is_dir():
        raise ValueError(f"目标项目目录不存在：{root}")
    return root


def tool_definitions() -> list[dict[str, Any]]:
    """Return MCP `tools/list` schema descriptors for all exposed nxs capabilities."""
    root_prop = {
        "type": "string",
        "description": "目标项目根目录路径（省略则使用网关启动时的 --cwd）",
    }
    return [
        {
            "name": "nxs_dag_status",
            "description": "查询当前项目的 Task DAG 卡片列表、依赖拓扑、状态计数与最近运行目录摘要。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_root": root_prop,
                    "workflow_id": {"type": "string", "description": "可选：按工作流 run_id 过滤任务卡"},
                },
            },
        },
        {
            "name": "nxs_dag_run",
            "description": "在目标项目中拆解并运行 Task DAG（传入 goal 自动拆卡，或传入 tasks/cards 列表直接执行）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_root": root_prop,
                    "goal": {"type": "string", "description": "自然语言需求（与 tasks 二选一）"},
                    "mode": {
                        "type": "string",
                        "enum": ["auto", "orchestrate", "pipeline", "parallel", "review", "worktree", "race"],
                        "default": "auto",
                        "description": "DAG 协作模式（默认 auto；race 隔离赛马；worktree 隔离合入）",
                    },
                    "tasks": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "可选：直接传入结构化任务卡列表跳过军师拆解",
                    },
                    "dry_run": {"type": "boolean", "default": False, "description": "仅预览不调用模型或写入"},
                },
            },
        },
        {
            "name": "nxs_dag_retry_card",
            "description": "原地重跑失败或阻塞的 DAG 任务卡（自动复用已完成上游产物，仅重置目标卡及下游）。",
            "inputSchema": {
                "type": "object",
                "required": ["card_id"],
                "properties": {
                    "project_root": root_prop,
                    "card_id": {"type": "string", "description": "要重跑的任务卡 ID"},
                    "extra_hint": {"type": "string", "default": "", "description": "补充给执行者的纠偏提示"},
                },
            },
        },
        {
            "name": "nxs_race_scorecard",
            "description": "获取或重新计算赛马（race）轮次的对比评分卡（含发布卫生审计与录制 Playwright 回归得分）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_root": root_prop,
                    "workflow_id": {"type": "string", "description": "赛马工作流 run_id（与 build_id 二选一）"},
                    "build_id": {"type": "string", "description": "赛马候选构建 ID（与 workflow_id 二选一）"},
                    "refresh": {"type": "boolean", "default": False, "description": "强制重新评测而非读取缓存"},
                },
            },
        },
        {
            "name": "nxs_race_merge_winner",
            "description": "对赛马胜出分支的 race.patch 执行 Guard 门禁校验与带检查点的 3-Way 安全合入主工作区。",
            "inputSchema": {
                "type": "object",
                "required": ["build_id"],
                "properties": {
                    "project_root": root_prop,
                    "build_id": {"type": "string", "description": "胜出候选的 build_id"},
                    "checkpoint_label": {"type": "string", "default": "MCP-RACE-MERGE"},
                },
            },
        },
        {
            "name": "nxs_recorded_regression",
            "description": "将录制交互事件编译为 Playwright 离线验收计划，或针对指定构建/工作区预览执行录制回归验证。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_root": root_prop,
                    "action": {
                        "type": "string",
                        "enum": ["compile", "run", "list"],
                        "default": "run",
                        "description": "compile 仅编译保存计划；run 执行回归验收；list 列出已保存计划",
                    },
                    "build_id": {"type": "string", "description": "目标构建 ID（省略则自动探测工作区预览产物）"},
                    "events": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "可选：前端录制交互事件列表（传入时先编译保存为 plan）",
                    },
                    "task": {"type": "string", "default": "", "description": "验收任务描述"},
                    "assertion": {"type": "object", "description": "可选：显式结果断言（op=text/value/count）"},
                    "max_plans": {"type": "integer", "default": 3, "minimum": 1, "maximum": 10},
                },
            },
        },
        {
            "name": "nxs_taste_memory",
            "description": "管理项目品味与防坑记忆库（从 ShadowWatcher 人工手改 Diff 提炼规则、审核启用/停用或检索注入上下文）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_root": root_prop,
                    "action": {
                        "type": "string",
                        "enum": ["list", "distill", "approve", "disable", "pending", "promote", "context"],
                        "default": "list",
                        "description": "操作类型：list 列表 | distill 提炼 | approve 启用 | disable 停用 | promote 晋升为 Skill | context 检索注入",
                    },
                    "memory_id": {"type": "string", "description": "approve/disable/pending/promote 时的记忆条目 ID"},
                    "domains": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选：promote 时的领域标签（如 ui/runtime/test）",
                    },
                    "skill_type": {
                        "type": "string",
                        "default": "preference",
                        "description": "可选：promote 时的技能类型（preference/pitfall/fix/decision）",
                    },
                    "context_text": {"type": "string", "default": "", "description": "context 模式下的任务文本"},
                    "role": {
                        "type": "string",
                        "enum": ["strategist", "worker"],
                        "default": "strategist",
                    },
                },
            },
        },
        {
            "name": "nxs_engine_radar",
            "description": "查看三引擎（Codex/Claude/AGY/Gemini/Pi）分任务域胜率与性价比雷达、切换路由策略或获取单次推荐。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_root": root_prop,
                    "action": {
                        "type": "string",
                        "enum": ["snapshot", "set_policy", "recommend"],
                        "default": "snapshot",
                        "description": "snapshot 查看雷达 | set_policy 切换策略 | recommend 查询任务推荐引擎",
                    },
                    "policy": {
                        "type": "string",
                        "enum": ["fixed", "balanced", "economy"],
                        "description": "set_policy 时的目标策略",
                    },
                    "slot": {
                        "type": "string",
                        "default": "worker",
                        "description": "recommend 时的角色槽位（strategist/commander/worker/review/research）",
                    },
                    "goal": {"type": "string", "default": "", "description": "recommend 时的任务目标描述"},
                    "write_scope": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "recommend 时的写入文件范围",
                    },
                    "attempt": {"type": "integer", "default": 1, "minimum": 1},
                },
            },
        },
    ]


def _handle_dag_status(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    from nexus_core import dag_engine

    cards = dag_engine.load_cards(root)
    wf_filter = str(args.get("workflow_id") or "").strip()
    if wf_filter:
        cards = [c for c in cards if c.workflow_id == wf_filter]
    counts: dict[str, int] = {}
    for card in cards:
        counts[card.status] = counts.get(card.status, 0) + 1
    return {
        "ok": True,
        "projectRoot": str(root),
        "total": len(cards),
        "counts": counts,
        "cards": [c.as_dict() for c in cards],
    }


def _handle_dag_run(root: Path, args: dict[str, Any], host: Any) -> dict[str, Any]:
    from nexus_core import dag_engine

    mode = str(args.get("mode") or "auto").strip() or "auto"
    dry_run = bool(args.get("dry_run", False))
    tasks = args.get("tasks")
    goal = str(args.get("goal") or "").strip()

    argv = ["--auto", "--dag-mode", mode]
    if dry_run:
        argv.append("--dry-run")
    cli_args = host.parse_args(argv)
    slots = host.resolve_slots(cli_args)

    if isinstance(tasks, list) and tasks:
        cards = dag_engine.parse_tasks({"mode": mode, "tasks": tasks})
        rc = host._run_dag_cards(cli_args, slots, root, cards)
        return {
            "ok": rc == 0,
            "exitCode": rc,
            "mode": mode,
            "cards": [c.as_dict() for c in cards],
        }

    if not goal:
        raise ValueError("nxs_dag_run 需要提供非空 goal 或 tasks 列表")
    rc = host._run_auto_dag(cli_args, slots, root, goal, mode)
    cards = dag_engine.load_cards(root)
    return {
        "ok": rc == 0,
        "exitCode": rc,
        "mode": mode,
        "cards": [c.as_dict() for c in cards],
    }


def _handle_dag_retry_card(root: Path, args: dict[str, Any], host: Any) -> dict[str, Any]:
    from nexus_core import dag_engine

    card_id = str(args.get("card_id") or "").strip()
    if not card_id:
        raise ValueError("nxs_dag_retry_card 需要提供 card_id")
    extra_hint = str(args.get("extra_hint") or "")
    cli_args = host.parse_args(["--auto"])
    slots = host.resolve_slots(cli_args)
    rc = host._retry_dag_card(cli_args, slots, root, card_id, extra_hint)
    cards = dag_engine.load_cards(root)
    return {
        "ok": rc == 0,
        "exitCode": rc,
        "cardId": card_id,
        "cards": [c.as_dict() for c in cards],
    }


def _handle_race_scorecard(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    from nexus_core import race_judge

    workflow_id = str(args.get("workflow_id") or "").strip()
    build_id = str(args.get("build_id") or "").strip()
    refresh = bool(args.get("refresh", False))

    if workflow_id:
        wf_dir = (root / ".nexus" / "runs" / workflow_id).resolve()
        if not wf_dir.is_dir():
            raise ValueError(f"找不到工作流目录：{workflow_id}")
        card = race_judge.evaluate_race_round(root, wf_dir)
        return {"ok": True, **card}
    if build_id:
        return race_judge.load_or_evaluate_scorecard(root, build_id, refresh=refresh)
    raise ValueError("nxs_race_scorecard 需要提供 workflow_id 或 build_id")


def _handle_race_merge_winner(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    from nexus_core import race_judge

    build_id = str(args.get("build_id") or "").strip()
    if not build_id:
        raise ValueError("nxs_race_merge_winner 需要提供 build_id")
    label = str(args.get("checkpoint_label") or "MCP-RACE-MERGE").strip() or "MCP-RACE-MERGE"
    return race_judge.merge_race_winner(root, build_id, checkpoint_label=label)


def _handle_recorded_regression(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    from nexus_core import record_to_test

    action = str(args.get("action") or "run").strip().lower()
    build_id = str(args.get("build_id") or "").strip()
    events = args.get("events")
    task = str(args.get("task") or "")
    assertion = args.get("assertion") if isinstance(args.get("assertion"), dict) else None
    max_plans = max(1, min(10, int(args.get("max_plans") or 3)))

    if action == "list":
        plans = record_to_test.list_recorded_plans(root, limit=max_plans)
        rel_plans = []
        for p in plans:
            try:
                rel_plans.append(p.resolve().relative_to(root).as_posix())
            except ValueError:
                rel_plans.append(str(p))
        return {"ok": True, "count": len(rel_plans), "plans": rel_plans}

    saved_rel = ""
    if isinstance(events, list) and events:
        plan = record_to_test.compile_recording_to_plan(events, task=task, assertion=assertion)
        saved = record_to_test.save_recorded_plan(root, build_id or "mcp", plan)
        try:
            saved_rel = saved.resolve().relative_to(root).as_posix()
        except ValueError:
            saved_rel = str(saved)
        if action == "compile":
            return {
                "ok": True,
                "planPath": saved_rel,
                "actionsCount": len(plan["actions"]),
                "plan": plan,
            }

    if action == "compile":
        raise ValueError("action='compile' 需要提供非空 events 列表")

    summary = record_to_test.run_workspace_regression(
        root,
        build_id=build_id,
        goal=task,
        max_plans=max_plans,
    )
    if saved_rel:
        summary["compiledPlanPath"] = saved_rel
    return summary


def _handle_taste_memory(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    from nexus_core import taste_memory

    action = str(args.get("action") or "list").strip().lower()
    if action == "distill":
        return taste_memory.distill_from_shadow(root)
    if action in ("approve", "disable", "pending"):
        memory_id = str(args.get("memory_id") or "").strip()
        if not memory_id:
            raise ValueError(f"action={action!r} 需要提供 memory_id")
        status_map = {"approve": "approved", "disable": "disabled", "pending": "pending"}
        entry = taste_memory.set_entry_status(root, memory_id, status_map[action])
        return {"ok": True, "entry": entry, "entries": taste_memory.load_entries(root)}
    if action == "promote":
        memory_id = str(args.get("memory_id") or "").strip()
        if not memory_id:
            raise ValueError("action='promote' 需要提供 memory_id")
        raw_domains = args.get("domains") if isinstance(args.get("domains"), list) else ()
        skill_type = str(args.get("skill_type") or "preference")
        return taste_memory.promote_to_skill(
            root,
            memory_id,
            domains=tuple(str(d) for d in raw_domains),
            skill_type=skill_type,
        )
    if action == "context":
        ctx_text = str(args.get("context_text") or "")
        role = str(args.get("role") or "strategist").strip().lower()
        if role not in ("strategist", "worker"):
            role = "strategist"
        prompt_ctx = taste_memory.build_prompt_context(root, ctx_text, role=role)
        return {"ok": True, "role": role, "context": prompt_ctx}
    entries = taste_memory.load_entries(root)
    skills = taste_memory.load_skill_index_entries(root)
    return {
        "ok": True,
        "total": len(entries),
        "entries": entries,
        "skillIndexCount": len(skills),
        "skillIndex": skills,
    }


def _handle_engine_radar(root: Path, args: dict[str, Any], host: Any) -> dict[str, Any]:
    from nexus_core import config_schema, engine_radar

    action = str(args.get("action") or "snapshot").strip().lower()
    if action == "set_policy":
        policy = str(args.get("policy") or "").strip().lower()
        saved = config_schema.set_routing_policy(root, policy)
        snap = engine_radar.radar_snapshot(root)
        return {"ok": True, "policy": saved, "radar": snap}
    if action == "recommend":
        slot = str(args.get("slot") or "worker").strip().lower()
        goal = str(args.get("goal") or "")
        scope = args.get("write_scope") if isinstance(args.get("write_scope"), list) else ()
        attempt = max(1, int(args.get("attempt") or 1))
        available = host._installed_clis() if hasattr(host, "_installed_clis") else None
        rec = engine_radar.recommend_engine(
            root,
            slot,
            goal=goal,
            write_scope=scope,
            available=available,
            attempt=attempt,
        )
        return {"ok": True, **rec}
    return engine_radar.radar_snapshot(root)


def call_tool(
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    default_cwd: Path | str = ".",
    host: Any = None,
) -> dict[str, Any]:
    """Execute a named MCP tool and return structured JSON-serializable result."""
    args = arguments if isinstance(arguments, dict) else {}
    base_cwd = Path(default_cwd).resolve()
    root = _resolve_root(args, base_cwd)
    resolved_host = _get_host(host)

    handlers = {
        "nxs_dag_status": lambda: _handle_dag_status(root, args),
        "nxs_dag_run": lambda: _handle_dag_run(root, args, resolved_host),
        "nxs_dag_retry_card": lambda: _handle_dag_retry_card(root, args, resolved_host),
        "nxs_race_scorecard": lambda: _handle_race_scorecard(root, args),
        "nxs_race_merge_winner": lambda: _handle_race_merge_winner(root, args),
        "nxs_recorded_regression": lambda: _handle_recorded_regression(root, args),
        "nxs_taste_memory": lambda: _handle_taste_memory(root, args),
        "nxs_engine_radar": lambda: _handle_engine_radar(root, args, resolved_host),
    }
    handler = handlers.get(name)
    if handler is None:
        raise KeyError(f"未知的 MCP 工具：{name}")
    return handler()


def handle_message(
    raw_message: str | dict[str, Any],
    *,
    default_cwd: Path | str = ".",
    host: Any = None,
    stderr: TextIO | None = None,
) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 request or notification; return None for notifications."""
    if isinstance(raw_message, str):
        try:
            msg = json.loads(raw_message)
        except json.JSONDecodeError as exc:
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
    elif isinstance(raw_message, dict):
        msg = raw_message
    else:
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request"},
        }

    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return {
            "jsonrpc": "2.0",
            "id": msg.get("id") if isinstance(msg, dict) else None,
            "error": {"code": -32600, "message": "Invalid Request: expected jsonrpc 2.0"},
        }

    method = msg.get("method")
    has_id = "id" in msg
    req_id = msg.get("id")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    if not isinstance(method, str) or not method:
        if not has_id:
            return None
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32600, "message": "Invalid Request: missing method"},
        }

    # Notifications (no id) require no JSON-RPC response
    if not has_id or method.startswith("notifications/"):
        return None

    if method == "initialize":
        client_ver = str(params.get("protocolVersion") or PROTOCOL_VERSION)
        resolved_host = _get_host(host)
        version = str(getattr(resolved_host, "VERSION", "1.0.0"))
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": client_ver if client_ver else PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": version},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": tool_definitions()},
        }

    if method == "tools/call":
        tool_name = str(params.get("name") or "").strip()
        tool_args = params.get("arguments")
        if not tool_name:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid params: missing tool name"},
            }
        log_stream = stderr if stderr is not None else sys.stderr
        try:
            with redirect_stdout(log_stream):
                payload = call_tool(tool_name, tool_args, default_cwd=default_cwd, host=host)
            is_err = not bool(payload.get("ok", True))
        except KeyError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": str(exc)},
            }
        except Exception as exc:
            payload = {"ok": False, "error": str(exc)}
            is_err = True
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(payload, ensure_ascii=False, indent=2),
                    }
                ],
                "isError": is_err,
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio(
    default_cwd: Path | str = ".",
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    host: Any = None,
) -> int:
    """Run blocking newline-delimited JSON-RPC 2.0 MCP server over stdio until EOF."""
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout
    err_stream = stderr if stderr is not None else sys.stderr
    resolved_host = _get_host(host)

    for raw_line in in_stream:
        line = raw_line.strip()
        if not line:
            continue
        response = handle_message(
            line,
            default_cwd=default_cwd,
            host=resolved_host,
            stderr=err_stream,
        )
        if response is not None:
            out_stream.write(json.dumps(response, ensure_ascii=False) + "\n")
            out_stream.flush()
    return 0
