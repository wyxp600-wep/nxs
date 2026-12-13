# -*- coding: utf-8 -*-
"""S5 architecture regression tests: nxs.py DAG extraction & frontend store contract."""
from __future__ import annotations

import inspect
from pathlib import Path
from unittest.mock import patch

import nxs
from nexus_core import dag_dispatch, dag_engine


def test_nxs_delegates_dag_orchestration_to_dag_dispatch_and_preserves_patching(tmp_path: Path):
    src = inspect.getsource(nxs._run_dag_cards)
    assert "dag_dispatch.run_dag_cards" in src
    assert callable(dag_dispatch.run_dag_cards)
    assert callable(dag_dispatch.retry_dag_card)
    assert callable(dag_dispatch.decompose_to_cards)
    assert callable(dag_dispatch.run_auto_dag)

    # 验证通过 nxs 薄壳转发后，patch.object(nxs, ...) 依然完全生效
    card = dag_engine.TaskCard(id="S5-1", title="转发验证", goal="验证", acceptance="通过")
    called: list[str] = []

    def fake_execute(card_args, card_slots, exec_cwd, goal):
        called.append(goal)
        return 0

    args = nxs.parse_args(["--auto"])
    slots = nxs.resolve_slots(args)
    with (
        patch.object(nxs, "_check_dag_workspace"),
        patch.object(nxs, "_execute", side_effect=fake_execute),
        patch.object(nxs, "cprint"),
    ):
        rc = nxs._run_dag_cards(args, slots, tmp_path, [card])

    assert rc == 0
    assert len(called) == 1 and "验证" in called[0]


def test_frontend_store_script_order_and_ticket_contract():
    web = Path(__file__).resolve().parents[1] / "gui" / "web"
    html = (web / "index.html").read_text(encoding="utf-8")
    store_js = (web / "store.js").read_text(encoding="utf-8")
    workbench_js = (web / "workbench.js").read_text(encoding="utf-8")

    # store.js 必须在 workbench.js 之前加载
    assert html.index('src="store.js"') < html.index('src="workbench.js"')
    for symbol in ("window.workbenchStore", "nextTicket", "isLatestTicket", "dispatch", "subscribe", "PROJECT_RESET"):
        assert symbol in store_js
    assert "const store = window.workbenchStore;" in workbench_js
    assert "store.nextTicket('html')" in workbench_js
    assert "store.nextTicket('dag')" in workbench_js
    assert "store.nextTicket('inspect')" in workbench_js
    assert "store?.dispatch('STATE_SYNC'" in workbench_js
    assert "store?.dispatch('PROJECT_RESET')" in workbench_js
