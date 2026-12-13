# -*- coding: utf-8 -*-
"""Phase 2 核心：影子时间河、Guard、熔断、DAG、Detox、Features。"""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from nexus_core import breaker, dag_engine, detox, features, guard_engine, shadow_watcher
from nexus_core.db_ledger import Ledger
from nexus_core.lock_manager import WorkspaceLock
from nexus_core.paths import canonical_root


def _git(root: Path, *args: str) -> None:
    import subprocess
    subprocess.run(["git", "-C", str(root), *args], check=True,
                   capture_output=True, text=True)


class ShadowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        _git(self.root, "init", "-q")
        _git(self.root, "config", "user.email", "t@example.com")
        _git(self.root, "config", "user.name", "t")
        (self.root / "a.txt").write_text("one\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_snapshot_and_manual_diff(self) -> None:
        first = shadow_watcher.snapshot(self.root, force=True)
        self.assertIsNotNone(first)
        self.assertIsNone(shadow_watcher.snapshot(self.root, force=True))

        shadow_watcher.mark_run_start(self.root, "run-a")
        (self.root / "a.txt").write_text("two\n", encoding="utf-8")
        record = shadow_watcher.snapshot(self.root, force=True)
        self.assertIsNotNone(record)
        self.assertTrue(record["count"] >= 1)
        diff = shadow_watcher.manual_diff(self.root, "run-a")
        self.assertIn("two", diff)

    def test_non_git_files_shadow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.txt").write_text("one\n", encoding="utf-8")
            record = shadow_watcher.snapshot(root, force=True)
            self.assertEqual(record["mode"], "files")
            shadow_watcher.mark_run_start(root, "R1")
            (root / "a.txt").write_text("two\n", encoding="utf-8")
            shadow_watcher.snapshot(root, force=True)
            self.assertIn("two", shadow_watcher.manual_diff(root, "R1"))
            shadow_watcher.mark_run_end(root, "R1")
            (root / "human.txt").write_text("human\n", encoding="utf-8")
            shadow_watcher.snapshot(root, force=True)
            diff = shadow_watcher.manual_diff(root, "R1")
            self.assertIn("human.txt", diff)
            self.assertNotIn("two", diff)

    def test_lock_pauses_snapshot(self) -> None:
        shadow_watcher.snapshot(self.root, force=True)
        with WorkspaceLock(self.root, run_id="run-lock"):
            (self.root / "b.txt").write_text("x\n", encoding="utf-8")
            self.assertIsNone(shadow_watcher.snapshot(self.root))
        self.assertIsNotNone(shadow_watcher.snapshot(self.root))

    def test_run_end_baselines_ai_changes(self) -> None:
        shadow_watcher.snapshot(self.root, force=True)
        shadow_watcher.mark_run_start(self.root, "run-ai")
        (self.root / "ai.txt").write_text("ai\n", encoding="utf-8")
        shadow_watcher.mark_run_end(self.root, "run-ai")
        self.assertNotIn("ai.txt", shadow_watcher.manual_diff(self.root, "run-ai"))
        (self.root / "human.txt").write_text("human\n", encoding="utf-8")
        shadow_watcher.snapshot(self.root, force=True)
        self.assertIn("human.txt", shadow_watcher.manual_diff(self.root, "run-ai"))


class GuardTests(unittest.TestCase):
    def test_paths_and_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertTrue(guard_engine.evaluate_paths(root, ["src/a.py"]).allowed)
            self.assertTrue(guard_engine.evaluate_paths(
                root, [root.parent / "outside.txt"]).requires_signature)
            self.assertTrue(guard_engine.evaluate_paths(
                root, ["package-lock.json"]).requires_signature)
            self.assertTrue(guard_engine.evaluate_command(
                "git push --force origin main").requires_signature)
            self.assertTrue(guard_engine.evaluate_text(root, "帮我强推一下").requires_signature)
            self.assertTrue(guard_engine.evaluate_text(root, "加一个导出按钮").allowed)
            self.assertTrue(guard_engine.evaluate_plan(
                root, "修改 package-lock.json").requires_signature)
            self.assertTrue(guard_engine.evaluate_plan(
                root, "```powershell\ngit push --force\n```").requires_signature)
            self.assertTrue(guard_engine.evaluate_plan(
                root, "改 src/app.py 并跑 pytest -q").allowed)


class BreakerTests(unittest.TestCase):
    def test_two_failures_trip_and_success_resets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = breaker.record_failure(root, "T1", "test failed")
            self.assertEqual(first.status, "closed")
            second = breaker.record_failure(root, "T1", "test failed again")
            self.assertEqual(second.status, "tripped")
            self.assertTrue(breaker.is_tripped(root, "T1"))
            breaker.record_success(root, "T1")
            self.assertFalse(breaker.is_tripped(root, "T1"))


class DagTests(unittest.TestCase):
    def test_parse_topology_and_runner(self) -> None:
        cards = dag_engine.parse_json(json.dumps({"tasks": [
            {"id": "A", "title": "a", "goal": "do a"},
            {"id": "B", "title": "b", "goal": "do b", "depends_on": ["A"]},
        ]}))
        self.assertEqual([card.id for card in dag_engine.topological_order(cards)],
                         ["A", "B"])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dag_engine.write_cards(root, cards)
            loaded = dag_engine.load_cards(root)
            self.assertEqual([card.id for card in loaded], ["A", "B"])
            order: list[str] = []
            results = dag_engine.DagRunner(root).run(
                loaded, lambda card: (order.append(card.id) or True))
            self.assertEqual(order, ["A", "B"])
            self.assertTrue(all(item.ok for item in results))

            breaker.trip(root, "B", "previous failure")
            results = dag_engine.DagRunner(root).run(
                dag_engine.load_cards(root), lambda card: True)
            self.assertEqual(results[1].status, "blocked")

    def test_cycle_rejected(self) -> None:
        with self.assertRaises(dag_engine.DagError):
            dag_engine.parse_json(json.dumps({"tasks": [
                {"id": "A", "title": "a", "goal": "a", "depends_on": ["B"]},
                {"id": "B", "title": "b", "goal": "b", "depends_on": ["A"]},
            ]}))


class DagCliTests(unittest.TestCase):
    def test_dag_file_runs_in_topological_order(self) -> None:
        import argparse
        from unittest.mock import patch

        import nxs

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "dag.json"
            path.write_text(json.dumps({"tasks": [
                {"id": "B", "title": "b", "goal": "do b", "depends_on": ["A"]},
                {"id": "A", "title": "a", "goal": "do a"},
            ]}), encoding="utf-8")
            args = argparse.Namespace(dag_file=str(path), auto=False,
                                      dry_run=False, resume=False, stage=None,
                                      run_id=None, prompt="")
            calls: list[str] = []

            def fake_execute(a, slots, cwd, text, skill_text="",
                             type_ahead=None, success_context=None):
                calls.append(text)
                active = {card.id: card.status for card in dag_engine.load_cards(cwd)}
                self.assertEqual(active["A" if len(calls) == 1 else "B"], "running")
                return 0

            with patch.object(nxs, "_execute", side_effect=fake_execute):
                rc = nxs._run_dag_file(args, {}, root, path)
            self.assertEqual(rc, 0)
            self.assertEqual(calls, ["/task do a", "/task do b"])
            loaded = {card.id: card for card in dag_engine.load_cards(root)}
            self.assertEqual(loaded["A"].status, "done")
            self.assertEqual(loaded["B"].status, "done")


class Phase3CommandTests(unittest.TestCase):
    def test_dag_slash_command_registered(self) -> None:
        import nxs

        self.assertIn("dag", [name for name, _ in nxs.SLASH_COMMANDS])

    def test_task_card_run_id_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            card = dag_engine.TaskCard(id="T1", title="a", goal="a",
                                       run_id="20261209-000000-000000-x")
            dag_engine.write_cards(root, [card])
            loaded = dag_engine.load_cards(root)
            self.assertEqual(loaded[0].run_id, card.run_id)


class AutoDagTests(unittest.TestCase):
    def test_blocked_agent_answer_with_markdown_emphasis(self) -> None:
        import nxs

        self.assertTrue(nxs.worker_blocked("**BLOCKED：仓库守卫拒绝写入**"))
        self.assertTrue(nxs.worker_blocked("BLOCKED: task is missing a required file"))
        self.assertFalse(nxs.worker_blocked("按要求检查了 BLOCKED: 标记处理"))

    def test_final_review_failure_reports_provider_exit_and_artifact(self) -> None:
        from unittest.mock import patch
        import nxs

        reviewer = {"key": "strategist_review", "cli": "agy", "out": "04-review.md"}
        state = {"stages": {"strategist_review": {
            "status": "failed", "rc": 1, "elapsed": 11.1, "output_chars": 0,
        }}}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(nxs, "run_stage", return_value=("abort", "")):
                with self.assertRaisesRegex(
                    RuntimeError,
                    r"agy 返回 abort；退出码 1；耗时 11\.1s；输出 0 字符，证据文件 04-review\.md",
                ):
                    nxs._review_delivery(
                        reviewer, root, root, "任务", state, None,
                        verbose=False, effort="", skills=False,
                    )

    def test_run_stage_persists_final_reviewer_failure_metadata(self) -> None:
        from io import StringIO
        from unittest.mock import patch
        import nxs

        stage = {
            "key": "strategist_review", "name": "军师终审", "slot": "strategist",
            "role": "strategist-review.md", "out": "04-review.md", "timeout": 30,
            "gate": False, "readonly": True, "cli": "agy",
        }
        state = {"stages": {}}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (patch.object(nxs, "needs_file_prompt", return_value=False),
                  patch.object(nxs, "build_cmd", return_value=["agy"]),
                  patch.object(nxs, "stream_run", return_value=(1, "", False))):
                result = nxs.run_stage(
                    0, stage, root, root, "审核任务", {}, "", 0, True, False,
                    StringIO(), state, verbose=False,
                )

            self.assertEqual(result, ("abort", ""))
            self.assertEqual(state["stages"]["strategist_review"], {
                "status": "failed", "rc": 1, "elapsed": unittest.mock.ANY,
                "cli": "agy", "timed_out": False, "output_chars": 0,
            })

    def test_decompose_to_cards(self) -> None:
        import argparse
        from unittest.mock import patch

        import nxs

        text = (
            "```json\n"
            '{"mode":"orchestrate","constraints":["保留已有数据"],'
            '"tasks":[{"id":"T1","title":"a","goal":"do a",'
            '"acceptance":"ok","test_commands":"true","depends_on":[]}]}\n'
            "```\nNEED_CONFIRM: no\nCONFIDENCE: high\n"
        )
        brief = ('```nxs-handoff\n{"files":[],"steps":["保留已有数据"],"verify":[]}\n'
                 '```\nNEED_CONFIRM: no\nCONFIDENCE: high\n')
        args = argparse.Namespace(
            retries=0, verbose=False, effort="", with_skills=False, auto=True,
            dry_run=False, resume=False, stage=None, run_id=None, prompt="需求",
            dag=True, dag_file=None)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(nxs, "run_stage", side_effect=[("ok", brief), ("ok", text)]) as stage:
                cards = nxs._decompose_to_cards(
                    args, {"strategist": ["pi"], "commander": ["claude"]}, root, "需求")
            self.assertEqual([call.args[1]["cli"] for call in stage.call_args_list], ["pi", "claude"])
            self.assertEqual(stage.call_args_list[0].args[4], "需求")
            self.assertEqual(stage.call_args_list[1].args[5], {"01-brief.md": brief})
            self.assertEqual([card.kind for card in cards], ["work", "review"])
            self.assertTrue(cards[0].id.endswith("-T01"))
            plan = root / ".nexus" / "runs" / cards[0].workflow_id / "dag-plan.json"
            self.assertEqual(json.loads(plan.read_text(encoding="utf-8"))["constraints"], ["保留已有数据"])
            self.assertEqual({card.id: card for card in dag_engine.load_cards(root)},
                             {card.id: card for card in cards})

    def test_single_task_runs_assistant_worker_and_final_review_in_order(self) -> None:
        from unittest.mock import patch
        import nxs

        brief = ('```nxs-handoff\n{"files":[],"steps":["整理交付"],"verify":[]}\n'
                 '```\nNEED_CONFIRM: no\nCONFIDENCE: high\n')
        plan = """## 目标
写入结果文件。
## 分派
### 助理1
- 文件：现状.txt
- 模式：只读
- 任务：核对现状
### 执行者1
- 文件：result.txt
- 任务：写入结果
## 判定
NEED_CONFIRM: no
CONFIDENCE: high
"""
        audit = json.dumps({"verdict": "pass", "summary": "合并成果", "evidence": ["result.txt"]})
        launched = []

        def command(stage, prompt, cwd, prompt_file, context):
            key, cli = stage["key"], stage["cli"]
            access = "read-only" if stage["readonly"] else "workspace-write"
            if key == "commander":
                self.assertIn("整理交付", prompt)
                context["answer_file"].write_text(plan, encoding="utf-8")
            if key == "strategist_review":
                self.assertIn("用户原始目标", prompt)
                self.assertIn(str(cwd), prompt)
                self.assertNotIn("现状已核对", prompt)
                self.assertNotIn("主指挥的计划", prompt)
                self.assertNotIn("执行者与助理的结果", prompt)
            return [cli, key, "-s", access, "-c", "sandbox_workspace_write.network_access=false"]

        def stream(command, cwd, *args, **kwargs):
            cli, key, _, access = command[:4]
            launched.append((key, cli, access))
            if key == "worker":
                if access == "read-only":
                    return 0, "现状已核对", False
                (cwd / "result.txt").write_text("ready", encoding="utf-8")
                return 0, "执行者交付结果文件", False
            trace = "## 分派\n### 执行者1\n- 文件：示例路径\n- 任务：提示词样例\n\n" + plan
            return 0, {"strategist": brief, "commander": trace, "strategist_review": audit}[key], False

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "现状.txt").write_text("现状", encoding="utf-8")
            args = nxs.parse_args(["--auto", "--no-acceptance", "--no-diff", "--strategist", "pi",
                                   "--commander", "claude", "--assistant", "pi", "--worker", "codex"])
            with (patch.object(nxs, "stream_run", side_effect=stream),
                  patch.object(nxs, "needs_file_prompt", return_value=False),
                  patch.object(nxs, "build_cmd", side_effect=command)):
                self.assertEqual(nxs._execute(args, nxs.resolve_slots(args), root, "/task 整理交付"), 0)
            self.assertEqual(launched, [
                ("strategist", "pi", "read-only"), ("commander", "claude", "read-only"),
                ("worker", "pi", "read-only"), ("worker", "codex", "workspace-write"),
                ("strategist_review", "pi", "read-only"),
            ])
            run = nxs.latest_run_dir(root)
            self.assertEqual((run / "02-plan.md").read_text(encoding="utf-8"), plan)
            self.assertEqual(nxs.load_state(run)["final_review"]["summary"], "合并成果")
            self.assertTrue((run / "04-review.md").is_file())

    def test_dag_dispatches_assistant_and_uses_strategist_for_review(self) -> None:
        from unittest.mock import patch
        import nxs
        from nexus_core import dag_workflows

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = nxs.new_run_dir(root)
            planned = [
                {"id": "A", "title": "核对规则", "goal": "核对配置", "acceptance": "列出设置",
                 "assignee": "assistant-readonly"},
                {"id": "B", "title": "整理文档", "goal": "补充操作步骤", "acceptance": "步骤完整",
                 "assignee": "assistant", "depends_on": ["A"]},
                {"id": "C", "title": "实现主流程", "goal": "接通主流程", "acceptance": "主流程通过",
                 "assignee": "worker", "depends_on": ["A"]},
            ]
            plan = {"mode": "orchestrate", "tasks": planned, "constraints": []}
            cards, _ = dag_workflows.make_plan(json.dumps(plan), "auto", run.name, final_review=True)
            (run / "dag-plan.json").write_text(json.dumps(plan), encoding="utf-8")
            results = [{"summary": "已核对", "evidence": ["settings"]},
                       {"verdict": "pass", "summary": "交付通过", "evidence": ["plan"]}]
            with (patch.object(nxs, "_execute", return_value=0) as execute,
                  patch.object(nxs, "_dag_readonly", side_effect=results) as read):
                self.assertEqual(nxs._run_dag_cards(nxs.parse_args([]), {
                    "strategist": ["claude"], "assistant": ["pi"], "worker": ["codex"],
                }, root, cards), 0)
            self.assertEqual([call.kwargs["cli"] for call in read.call_args_list], ["pi", "claude"])
            self.assertIn("助理", execute.call_args_list[0].args[3])
            self.assertTrue(execute.call_args_list[0].args[0]._dag_assistant)
            self.assertFalse(getattr(execute.call_args_list[1].args[0], "_dag_assistant", False))
            self.assertEqual([card.status for card in cards], ["done"] * 4)

    def test_workflow_topologies_and_plan_validation(self) -> None:
        from nexus_core import dag_workflows

        first = {"id": "Z", "title": "先做", "goal": "第一步\n- 保全数据", "acceptance": "检查目录"}
        second = {"id": "A", "title": "后做", "goal": "第二步", "acceptance": "检查报告"}
        workflow = "20261210-120000"

        def make(mode, tasks, **fields):
            return dag_workflows.make_plan(json.dumps(
                {"mode": mode, "tasks": tasks, **fields}), "auto", workflow)[0]

        pipeline = make("pipeline", [first, second])
        self.assertEqual([card.title for card in pipeline], ["先做", "后做"])
        self.assertEqual(pipeline[1].depends_on, (pipeline[0].id,))
        parallel = make("parallel", [first, second])
        self.assertEqual([card.kind for card in parallel], ["research", "research", "summary"])
        self.assertEqual(set(parallel[-1].depends_on), {card.id for card in parallel[:-1]})
        review = make("review", [first, dict(second, depends_on=["Z"])])
        self.assertEqual(review[-1].kind, "review")
        self.assertEqual(review[-1].depends_on, (review[1].id,))
        self.assertEqual(make("route", [first], route="design")[0].kind, "design")
        with self.assertRaises(dag_engine.DagError):
            make("parallel", [first, dict(second, depends_on=["Z"])])
        with self.assertRaises(dag_engine.DagError):
            dag_workflows.make_plan(json.dumps(
                {"mode": "pipeline", "tasks": [first]}), "review", workflow)
        with self.assertRaises(dag_engine.DagError):
            dag_workflows.read_result('{"verdict":"pass","evidence":[]}', review=True)
        with tempfile.TemporaryDirectory() as tmp:
            dag_engine.write_cards(tmp, pipeline)
            self.assertEqual(dag_engine.load_cards(tmp)[0].goal, first["goal"])

    def test_review_veto_is_bounded_and_preserves_evidence(self) -> None:
        from unittest.mock import patch
        import nxs
        from nexus_core import dag_workflows

        args = nxs.parse_args([])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = nxs.new_run_dir(root)
            nxs.save_state(run, nxs.normalize_state({"requirement": "独立评审测试"}))
            cards, _ = dag_workflows.make_plan(json.dumps({"mode": "review", "tasks": [
                {"id": "T1", "title": "实现", "goal": "增加校验", "acceptance": "错误输入被拒绝"},
            ]}), "review", run.name)
            reject = {"verdict": "revise", "summary": "仍接受了错误输入", "evidence": ["case-01"]}
            with (patch.object(nxs, "_execute", return_value=0) as execute,
                  patch.object(nxs, "_dag_readonly", return_value=reject) as inspect):
                self.assertEqual(nxs._run_dag_cards(args, {}, root, cards), 1)
            self.assertEqual(execute.call_count, 2)
            self.assertEqual(inspect.call_count, 2)
            self.assertIn("case-01", execute.call_args.args[3])
            result = json.loads((run / "dag-result.json").read_text(encoding="utf-8"))
            self.assertEqual(result["passed"], 1)
            self.assertTrue(any(card.status == "failed" and "复评仍退回" in card.detail
                                for card in dag_engine.load_cards(root)))

    def test_parallel_branches_run_together_and_failure_blocks_summary(self) -> None:
        from threading import Barrier
        from unittest.mock import patch
        import nxs
        from nexus_core import dag_workflows

        args = nxs.parse_args([])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = nxs.new_run_dir(root)
            cards, _ = dag_workflows.make_plan(json.dumps({"mode": "parallel", "tasks": [
                {"id": name, "title": name, "goal": name, "acceptance": "有证据"}
                for name in ("first", "second")
            ]}), "parallel", run.name)
            ready = Barrier(2, timeout=3)

            def read_only(cwd, card, prompt, review, attempt, cancel=None):
                self.assertEqual(card.kind, "research")
                ready.wait()
                if card.id == cards[0].id:
                    raise RuntimeError("测试分支失败")
                return {"summary": "读取完成", "evidence": ["case-02"]}

            with patch.object(nxs, "_dag_readonly", side_effect=read_only) as inspect:
                self.assertEqual(nxs._run_dag_cards(args, {}, root, cards), 1)
            self.assertEqual(inspect.call_count, 2)
            self.assertEqual([card.status for card in cards], ["failed", "done", "blocked"])


class DetoxTests(unittest.TestCase):
    def test_scan_purge_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / ".nexus" / "runs" / "old-run"
            old.mkdir(parents=True)
            (old / "state.json").write_text("{}", encoding="utf-8")
            past = time.time() - 40 * 86400
            os.utime(old, (past, past))
            items = detox.scan(root, older_than_days=30)
            self.assertEqual(len(items), 1)
            batch = detox.purge(root, [items[0].path])
            self.assertFalse(old.exists())
            self.assertTrue(detox.list_batches(root))
            self.assertEqual(detox.restore(root, batch), 1)
            self.assertTrue(old.exists())

    def test_scan_purge_restore_orphan_blobs_and_fail_safe(self) -> None:
        from hashlib import sha256
        from nexus_core.product import Product

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prod = Product(root)
            live_html = b"<!doctype html><html><body><h1>Live</h1></body></html>"
            live_js = b"console.log('live');\n"
            prod.create_bundle({"index.html": live_html, "app.js": live_js}, "存活多文件")

            blobs_dir = root / ".nexus" / "product" / "blobs"
            live_digest = sha256(live_js).hexdigest()
            orphan_old = blobs_dir / sha256(b"orphan-old").hexdigest()
            orphan_old.write_bytes(b"orphan-old")
            orphan_fresh = blobs_dir / sha256(b"orphan-fresh").hexdigest()
            orphan_fresh.write_bytes(b"orphan-fresh")

            past = time.time() - 40 * 86400
            os.utime(blobs_dir / live_digest, (past, past))
            os.utime(orphan_old, (past, past))

            items = detox.scan(root, older_than_days=30)
            blob_items = [i for i in items if i.kind == "blob"]
            self.assertEqual(len(blob_items), 1)
            self.assertEqual(Path(blob_items[0].path).name, orphan_old.name)

            batch = detox.purge(root, [blob_items[0].path])
            self.assertFalse(orphan_old.exists())
            self.assertTrue((blobs_dir / live_digest).exists())
            self.assertTrue(orphan_fresh.exists())

            self.assertEqual(detox.restore(root, batch), 1)
            self.assertTrue(orphan_old.exists())

            # 清单损坏时 fail-safe，拒绝扫描/误删任何 Blob
            bad_manifest = root / ".nexus" / "product" / "builds" / ("bundle-" + "a" * 64 + ".json")
            bad_manifest.write_text("{corrupt", encoding="utf-8")
            self.assertIsNone(detox.referenced_bundle_blobs(root))
            self.assertEqual([i for i in detox.scan(root, older_than_days=30) if i.kind == "blob"], [])


class FeaturesTests(unittest.TestCase):
    def test_feature_store(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "nexus.db"
            ledger = Ledger(db)
            try:
                project_id = ledger.upsert_project("demo", canonical_root(root))
                store = features.FeatureStore(root, project_id, ledger)
                store.set("detox", {"enabled": True, "scope": "workspace"})
                self.assertTrue(store.get("detox")["enabled"])
                self.assertIn("detox", store.listing())
                store.disable("detox")
                self.assertFalse(store.get("detox")["enabled"])
                store.expire("detox")
                self.assertIsNone(store.get("detox"))
            finally:
                ledger.close()


if __name__ == "__main__":
    unittest.main()
