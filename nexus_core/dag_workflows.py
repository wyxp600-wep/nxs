# -*- coding: utf-8 -*-
"""Validate a planner response and construct the graph the scheduler will run."""

from __future__ import annotations

from nexus_core.dag_engine import DagError, TaskCard, json_payload, parse_tasks, topological_order


MODES = {
    "auto": "自动选择",
    "orchestrate": "编排执行",
    "pipeline": "严格流水线",
    "review": "执行与评审",
    "parallel": "并行分治 · 只读",
    "race": "多方案赛马 · 并发",
    "worktree": "隔离写入 · 按作用域合入",
    "route": "专家路由",
}
PRIMARY_MODES = ("auto", "race")


def mode_summary(chosen: str, cards: list[TaskCard]) -> str:
    """Return a concise human-readable strategy summary for the chosen DAG mode."""
    work_cards = [c for c in cards if c.kind not in ("review", "summary")]
    count = len(work_cards) or len(cards)
    if chosen == "worktree":
        return f"已自动拆分 {count} 个隔离写模块（按 write_scope 并发合入）"
    if chosen == "race":
        return f"已启用 {count} 路多方案赛马（独立 worktree 产出候选对比）"
    if chosen == "parallel":
        return f"已启用 {count} 路并行只读分析并自动汇总"
    if chosen == "pipeline":
        return f"已按严格流水线串联 {count} 个交接阶段"
    if chosen == "review":
        return f"已拆分 {count} 张执行卡并附加独立军师终审"
    if chosen == "route":
        role = ROLES.get(work_cards[0].kind, "专家") if work_cards else "专家"
        return f"已路由至单一{role}任务卡直接执行"
    return f"已按依赖拓扑编排 {count} 张任务卡"
NATIVE_ROLES: dict[str, dict] = {
    "architect": {
        "label": "架构规划",
        "readonly": True,
        "role_file": "gemini.md",
        "default_slot": "strategist",
        "attach_preview": False,
        "verdict_mode": False,
    },
    "visual_design": {
        "label": "视觉设计",
        "readonly": True,
        "role_file": "visual-design.md",
        "default_slot": "strategist",
        "attach_preview": False,
        "verdict_mode": False,
    },
    "commander": {
        "label": "主指挥",
        "readonly": True,
        "role_file": "commander.md",
        "default_slot": "commander",
        "attach_preview": False,
        "verdict_mode": False,
    },
    "implementation": {
        "label": "代码实现",
        "readonly": False,
        "role_file": "executor.md",
        "default_slot": "worker",
        "attach_preview": False,
        "verdict_mode": False,
    },
    "visual_review": {
        "label": "视觉审校",
        "readonly": True,
        "role_file": "visual-review.md",
        "default_slot": "strategist",
        "attach_preview": True,
        "verdict_mode": True,
    },
    "qa_critic": {
        "label": "测试挑错",
        "readonly": True,
        "role_file": "qa-critic.md",
        "default_slot": "strategist",
        "attach_preview": True,
        "verdict_mode": True,
    },
}
ROLE_NAME_TO_ID: dict[str, str] = {
    "架构规划": "architect",
    "军师": "architect",
    "视觉设计": "visual_design",
    "主指挥": "commander",
    "代码实现": "implementation",
    "执行者": "implementation",
    "视觉审校": "visual_review",
    "测试挑错": "qa_critic",
}
READONLY_ROLES = frozenset(k for k, v in NATIVE_ROLES.items() if v["readonly"])
WRITE_ROLES = frozenset(k for k, v in NATIVE_ROLES.items() if not v["readonly"])
SPECIALIZED_CANVAS_ROLES = frozenset(("visual_design", "visual_review", "qa_critic"))
LEGACY_ROLE_SLOTS: dict[str, str] = {
    "architect": "strategist",
    "visual_design": "strategist",
    "commander": "commander",
    "visual_review": "commander",
    "qa_critic": "commander",
    "implementation": "worker",
}
VALID_CANVAS_ENGINES = frozenset(("claude", "gemini", "codex", "agy", "pi"))

ROLES = {
    "analysis": "分析专家",
    "design": "方案专家",
    "implementation": "实现专家",
    "architect": "架构规划",
    "visual_design": "视觉设计",
    "commander": "主指挥",
    "visual_review": "视觉审校",
    "qa_critic": "测试挑错",
}
WORK_KINDS = ("work", "implementation", "assistant")
STATUS_LABELS = {
    "pending": "待执行", "running": "运行中", "done": "已完成",
    "failed": "失败", "blocked": "已阻塞", "cancelled": "已中断",
}
MAX_NODES = 7
MAX_CANVAS_NODES = 8
REVIEW_REPAIRS = 1


def prepare_isolation(cards: list[TaskCard], requested: str = "auto") -> set[str]:
    """Normalize CLI, saved cards and JSON plans before scheduling any writes."""
    from nexus_core.worktree_pool import normalize_write_scope, WorktreeScopeError

    modes = {"race", "worktree"}
    declared = {c.mode for c in cards if c.mode in modes}
    if requested in modes:
        declared.add(requested)
    if len(declared) > 1:
        raise DagError("DAG 声明的隔离模式与请求不一致")
    mode = next(iter(declared), "")
    if mode == "race" and (not 2 <= len(cards) <= 3 or any(c.depends_on for c in cards)):
        raise DagError("多方案赛马需要 2–3 张互不依赖的候选实现卡")
    active = set()
    for card in cards:
        if mode and card.kind in WORK_KINDS:
            if card.isolation and card.isolation != mode:
                raise DagError(f"{card.id} 的隔离方式与 {mode} 冲突")
            card.mode = card.isolation = mode
            if mode == "race":
                card.kind = "implementation"
        elif mode == "race":
            raise DagError("赛马只接受候选实现卡")
        if not card.isolation:
            continue
        if card.isolation not in modes or card.kind not in WORK_KINDS:
            raise DagError(f"{card.id} 不能使用隔离方式 {card.isolation}")
        try:
            card.write_scope = normalize_write_scope(card.write_scope)
        except WorktreeScopeError as exc:
            raise DagError(f"{card.id}：{exc}") from exc
        if card.isolation == "worktree" and not card.write_scope:
            raise DagError(f"{card.id} 的 worktree 写任务必须声明非空 write_scope")
        active.add(card.isolation)
    if mode and not active:
        raise DagError(f"{mode} 需要至少一张写任务卡")
    return active


def plan_prompt(goal: str, mode: str) -> str:
    if mode not in MODES:
        raise DagError("未知的协作方式")
    return (
        f"{goal}\n\n【多 Agent 协作拆解要求】\n"
        f"指定协作模式为：{mode}。\n"
        "请先只读核对项目真实源码与交接约束，再把目标拆成可独立交付、写集互斥的 DAG 任务卡。\n"
        "只输出一个 JSON 对象的代码块：\n"
        '{"mode":"orchestrate","route":"","constraints":["所有子 Agent 共同遵守的全局硬约束与禁止事项"],"tasks":[{"id":"T1","title":"简短动词标题",'
        '"goal":"明确涉及文件路径、具体改动/核查范围、输入依赖与交付物","acceptance":"可复核的客观验收标准（具体行为/输出/断言）",'
        '"test_commands":"可选，可直接执行的验证命令","assignee":"worker","depends_on":[]}]}\n'
        "拆解规则：\n"
        "1. 每张卡必须有独立目标、交付物与客观验收标准，数量 1–6 张，严禁拆分空壳卡；depends_on 只能引用本批任务且不得成环。\n"
        "2. 写集互斥：不同写入卡禁止并发修改同一文件；存在共享契约或文件依赖时，必须通过 depends_on 串联。\n"
        "3. assignee 必须是 worker（核心逻辑与集成）、assistant（边界清晰、低风险的小改动，若上下文标明助理仅限只读则严禁使用）或 "
        "assistant-readonly（资料核对、代码定位与其他只读小任务）。写入能力受工作区隔离校验约束。\n"
        "4. 模式语义：orchestrate 按真实依赖编排执行；pipeline 按从上游到下游的顺序严格交接；"
        "review 拆执行卡，调度器自动添加独立终审与限额返工；parallel 只用于只读分析，"
        "提供 2–3 个互不依赖（depends_on 为空）的分析任务，调度器自动添加汇总；"
        "route 只给一张任务卡，route 字段为 analysis、design 或 implementation（写入型助理任务必须走 implementation）。\n"
        "race 提供 2–3 张无依赖的独立 worker 候选卡，每张要求交付 nxs-preview/index.html（含本地资源）或 nxs-preview.html；"
        'worktree 每张写卡必须额外给出非空 "write_scope":["src/example.py"] 数组，只能使用项目相对路径及 / 分隔，禁止 ..。\n'
        "5. auto 时选最简单的适用模式：单项任务用 route，有严格交接用 pipeline，"
        "明确需要独立验收用 review，多维度独立只读分析用 parallel，"
        "2–3 个互不重叠文件域的独立写模块可用 worktree（每卡声明非空 write_scope），其余用 orchestrate。"
        "其他情况下 mode 必须严格等于指定模式。\n"
        "6. 保留用户的范围、禁止事项与审批边界。在 JSON 代码块后的最后两行严格输出：\n"
        "NEED_CONFIRM: yes 或 no（确需用户拍板才填 yes，可运行填 no）\n"
        "CONFIDENCE: high、medium 或 low"
    )


def make_plan(text: str, requested: str, workflow_id: str, *,
              final_review: bool = False) -> tuple[list[TaskCard], list[str]]:
    value = json_payload(text, lambda item: isinstance(item, dict)
                        and isinstance(item.get("tasks"), list))
    chosen = value.get("mode")
    if not isinstance(chosen, str) or chosen not in MODES or chosen == "auto":
        raise DagError("主指挥没有返回有效的协作方式")
    if requested != "auto" and chosen != requested:
        raise DagError("拆解结果与选定的协作方式不符")
    constraints = value.get("constraints", [])
    if (not isinstance(constraints, list) or len(constraints) > 12 or
            any(not isinstance(item, str) or not item.strip() or len(item) > 600
                for item in constraints)):
        raise DagError("全局约束需是简短的文本列表")
    rows = value["tasks"]
    if not 1 <= len(rows) < MAX_NODES:
        raise DagError("每批需有 1–6 张计划卡")
    for row in rows:
        if (not isinstance(row, dict) or
                not all(isinstance(row.get(key), str) and 0 < len(row[key].strip()) <= limit
                        for key, limit in (("id", 40), ("title", 100), ("goal", 2500),
                                           ("acceptance", 1200)))):
            raise DagError("每张卡都需要编号、标题、目标和验收标准")
    planned = parse_tasks(value)
    cards = topological_order(planned)
    if chosen == "route":
        role = value.get("route")
        if len(cards) != 1 or not isinstance(role, str) or role not in ROLES:
            raise DagError("专家路由需要一张任务卡和有效的专家角色")
        if cards[0].kind == "work":
            cards[0].kind = role
        elif cards[0].kind == "assistant" and role != "implementation":
            raise DagError("写入型助理任务必须走实现路由")
    elif chosen == "pipeline":
        # Stable topological order honors explicit dependencies. Ties follow the plan order.
        cards = planned
        emitted: list[TaskCard] = []
        ready_ids: set[str] = set()
        while cards:
            selected = next(card for card in cards if all(
                dep in ready_ids for dep in card.depends_on))
            cards.remove(selected)
            if emitted:
                selected.depends_on = (emitted[-1].id,)
            emitted.append(selected)
            ready_ids.add(selected.id)
        cards = emitted
    elif chosen == "parallel":
        if not 2 <= len(cards) <= 3 or any(card.depends_on for card in cards):
            raise DagError("并行分治需要 2–3 张互不依赖的只读分析卡")
        for card in cards:
            card.kind = "research"
    prepare_isolation(cards, chosen)

    known_ids = {card.id: f"{workflow_id}-T{i:02d}" for i, card in enumerate(cards, 1)}
    for card in cards:
        card.id = known_ids[card.id]
        card.depends_on = tuple(known_ids[dep] for dep in card.depends_on)
        card.workflow_id = workflow_id
        card.mode = chosen
    if chosen == "review" or (final_review and chosen not in ("parallel", "race")):
        upstreams = {dep for card in cards for dep in card.depends_on}
        cards.append(TaskCard(
            id=f"{workflow_id}-review", title="军师终审", goal="审核实际产物并合并各角色交付",
            acceptance="有证据支持的通过或退回结论", kind="review",
            workflow_id=workflow_id, mode=chosen,
            depends_on=tuple(card.id for card in cards if card.id not in upstreams),
        ))
    if chosen == "parallel":
        cards.append(TaskCard(
            id=f"{workflow_id}-summary", title="汇总结果", goal="核对各分支证据，合并结论并标出分歧",
            acceptance="覆盖全部分支并注明各结论的证据", kind="summary",
            workflow_id=workflow_id, mode=chosen, depends_on=tuple(card.id for card in cards),
        ))
    return cards, constraints


def read_result(text: str, *, review: bool = False) -> dict:
    data = json_payload(text, lambda item: isinstance(item, dict))
    summary = data.get("summary")
    evidence = data.get("evidence")
    if (not isinstance(summary, str) or not summary.strip() or len(summary) > 10_000 or
            not isinstance(evidence, list) or not 1 <= len(evidence) <= 12 or
            any(not isinstance(item, str) or not item.strip() or len(item) > 1000
                for item in evidence)):
        raise DagError("结果缺少有效结论或可回查证据")
    result = {"summary": summary, "evidence": evidence}
    if review:
        verdict = data.get("verdict")
        if verdict not in ("pass", "revise"):
            raise DagError("评审结论必须是通过或退回")
        result["verdict"] = verdict
    return result


def result_schema(review: bool) -> dict:
    fields = {
        "summary": {"type": "string"},
        "evidence": {"type": "array", "items": {"type": "string"}},
    }
    if review:
        fields["verdict"] = {"type": "string", "enum": ["pass", "revise"]}
    return {"type": "object", "properties": fields, "required": list(fields),
            "additionalProperties": False}


def resolve_role_id(role: str) -> str:
    clean = (role or "").strip()
    if clean in NATIVE_ROLES:
        return clean
    return ROLE_NAME_TO_ID.get(clean, "implementation")


def needs_canvas_dag(nodes: list, wires: list | None = None) -> bool:
    """Return True when canvas topology exceeds the legacy 3-slot linear pipeline."""
    valid = [n for n in (nodes or []) if isinstance(n, dict)]
    if not valid:
        return False
    if len(valid) > 3:
        return True
    seen_slots: set[str] = set()
    node_ids: set[str] = set()
    for idx, node in enumerate(valid):
        nid = str(node.get("id") or f"node-{idx + 1}").strip()
        node_ids.add(nid)
        rid = resolve_role_id(str(node.get("role") or ""))
        if rid in SPECIALIZED_CANVAS_ROLES:
            return True
        slot = LEGACY_ROLE_SLOTS.get(rid, "worker")
        if slot in seen_slots:
            return True
        seen_slots.add(slot)
    # 检查是否存在非单链分叉/合流连线
    in_deg: dict[str, int] = {nid: 0 for nid in node_ids}
    out_deg: dict[str, int] = {nid: 0 for nid in node_ids}
    for wire in (wires or []):
        if not isinstance(wire, dict):
            continue
        src = str(wire.get("from") or "").strip()
        dst = str(wire.get("to") or "").strip()
        if src in node_ids and dst in node_ids and src != dst:
            out_deg[src] += 1
            in_deg[dst] += 1
            if out_deg[src] > 1 or in_deg[dst] > 1:
                return True
    return False


_ROLE_ACCEPTANCE: dict[str, str] = {
    "architect": "输出清晰的架构边界、关键约束与下游可核验标准",
    "visual_design": "输出可直接落地的视觉 Token、信息层级与交互规范，无模板化冗余",
    "commander": "输出写集互斥、锚点精确的改动计划与可复制验收命令",
    "implementation": "按上游规范与约束完成真实改动并通过验收验证",
    "visual_review": "对照真实界面截图与源码给出有证据支撑的 pass/revise 视觉审校结论",
    "qa_critic": "完成红队边界与核心路径核查，给出有可复现证据的 pass/revise 结论",
}


def compile_canvas_workflow(
    nodes: list,
    wires: list | None,
    prompt_text: str,
    workflow_id: str,
    *,
    constraints: list[str] | None = None,
) -> tuple[list[TaskCard], list[str]]:
    """Compile canvas 6-role Agent graph into an ordered TaskCard DAG without slot collapse."""
    valid_nodes = [n for n in (nodes or []) if isinstance(n, dict)]
    if not 1 <= len(valid_nodes) <= MAX_CANVAS_NODES:
        raise DagError(f"画布工作流需要 1 至 {MAX_CANVAS_NODES} 个 Agent 节点")

    norm_nodes: list[dict] = []
    seen_ids: set[str] = set()
    for idx, node in enumerate(valid_nodes, 1):
        raw_id = str(node.get("id") or f"node-{idx}").strip()
        if not raw_id or raw_id in seen_ids:
            raw_id = f"node-{idx}"
        seen_ids.add(raw_id)
        role_id = resolve_role_id(str(node.get("role") or ""))
        eng = str(node.get("engine") or "").strip().lower()
        if eng not in VALID_CANVAS_ENGINES:
            eng = ""
        custom_prompt = " ".join(str(node.get("prompt") or "").split())[:1200]
        norm_nodes.append({
            "canvas_id": raw_id,
            "role_id": role_id,
            "role_label": NATIVE_ROLES[role_id]["label"],
            "engine": eng,
            "custom_prompt": custom_prompt,
        })

    id_to_card_id = {
        item["canvas_id"]: f"{workflow_id}-N{idx:02d}"
        for idx, item in enumerate(norm_nodes, 1)
    }
    deps_by_canvas: dict[str, list[str]] = {item["canvas_id"]: [] for item in norm_nodes}
    has_agent_wire = False
    for wire in (wires or []):
        if not isinstance(wire, dict):
            continue
        src = str(wire.get("from") or "").strip()
        dst = str(wire.get("to") or "").strip()
        if src in id_to_card_id and dst in id_to_card_id and src != dst:
            has_agent_wire = True
            dep_id = id_to_card_id[src]
            if dep_id not in deps_by_canvas[dst]:
                deps_by_canvas[dst].append(dep_id)

    # 若节点间没有显式连线，按画布排列顺序自动串联，避免写节点竞态
    if not has_agent_wire and len(norm_nodes) > 1:
        for idx in range(1, len(norm_nodes)):
            prev_cid = id_to_card_id[norm_nodes[idx - 1]["canvas_id"]]
            deps_by_canvas[norm_nodes[idx]["canvas_id"]].append(prev_cid)

    goal_base = (prompt_text or "").strip() or "按画布规格文档与编排工作流完成目标"
    cards: list[TaskCard] = []
    for item in norm_nodes:
        rid = item["role_id"]
        meta = NATIVE_ROLES[rid]
        card_id = id_to_card_id[item["canvas_id"]]
        title = f"{item['role_label']}" + (f" · {item['engine']}" if item["engine"] else "")
        node_goal = goal_base
        if item["custom_prompt"]:
            node_goal = f"{goal_base}\n\n【本节点职责指令（{item['role_label']}）】\n{item['custom_prompt']}"
        cards.append(TaskCard(
            id=card_id,
            title=title,
            goal=node_goal,
            acceptance=_ROLE_ACCEPTANCE.get(rid, "产出可核验结果与证据"),
            depends_on=tuple(deps_by_canvas[item["canvas_id"]]),
            workflow_id=workflow_id,
            mode="orchestrate",
            kind="implementation" if rid in WRITE_ROLES else rid,
            role_id=rid,
            engine=item["engine"],
            custom_prompt=item["custom_prompt"],
            canvas_node_id=item["canvas_id"],
            attach_preview=bool(meta["attach_preview"]),
        ))

    ordered = topological_order(cards)
    shared_constraints = list(constraints or [])
    return ordered, shared_constraints
