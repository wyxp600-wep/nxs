"""Run repeatable black-box Web tasks against a bridge-free build."""
from __future__ import annotations

import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import tempfile
import time

from nexus_core.bundles import is_bundle
from nexus_core.deliveries import release_digest, standalone_html
from nexus_core.preview_server import PreviewServer
from nexus_core.product import GATES, Product

_OPERATIONS = {"click", "fill", "press", "drag", "visible", "value", "text", "count", "select",
               "wheel", "invalid_file", "empty_file", "long_text", "check", "uncheck", "disabled"}


def _plan(path: Path) -> dict:
    with path.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("操作计划不能超过 1 MiB")
    plan = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(plan, dict) or plan.get("schema") != 1:
        raise ValueError("操作计划格式无效")
    if not isinstance(plan.get("task"), str) or not plan["task"].strip():
        raise ValueError("请提供一条真实用户任务")
    actions = plan.get("actions")
    if not isinstance(actions, list) or not 1 <= len(actions) <= 60:
        raise ValueError("操作计划需要 1 至 60 个动作")
    for action in actions:
        if (not isinstance(action, dict) or action.get("op") not in _OPERATIONS
                or not isinstance(action.get("target"), str) or not action["target"].strip()):
            raise ValueError("操作需要有效的操作类型和页面定位")
        operation = action["op"]
        value = action.get("value")
        if operation in ("fill", "press", "drag", "value", "text", "select") and not isinstance(value, str):
            raise ValueError(f"{operation} 带有无效的输入值")
        if operation == "wheel" and (type(value) is not int or value == 0 or abs(value) > 10000):
            raise ValueError("滚动像素须在正负 10000 以内，不能为零")
        if operation == "count" and (type(value) is not int or value < 0):
            raise ValueError("记录数量必须为非负整数")
    if not any(action["op"] in ("click", "fill", "drag", "press", "wheel", "select",
                                      "invalid_file", "empty_file", "long_text", "check", "uncheck") for action in actions):
        raise ValueError("需要真实用户操作，不能只读取现有页面")
    last_input = max(i for i, action in enumerate(actions)
                     if action["op"] not in ("value", "text", "count", "visible", "disabled"))
    if not any(action["op"] in ("value", "text", "count") for action in actions[last_input + 1:]):
        raise ValueError("请在最后一次输入后添加至少一条可核验的任务结果")
    repeats = plan.get("repeats", 1)
    if type(repeats) is not int or not 1 <= repeats <= 50:
        raise ValueError("核心任务重复次数应在 1 到 50 之间")
    viewport = plan.get("viewport", {"width": 1280, "height": 800})
    if (not isinstance(viewport, dict) or viewport.keys() != {"width", "height"}
            or any(type(value) is not int or not 280 <= value <= 4096 for value in viewport.values())):
        raise ValueError("视口宽和高需要在 280 到 4096 像素之间")
    for key in ("max_start_ms", "max_task_ms", "max_feedback_ms", "max_frame_ms", "max_heap_mb"):
        if key in plan and (type(plan[key]) is not int or not 1 <= plan[key] <= 60_000):
            raise ValueError("性能上限应在 1 到 60000 毫秒之间")
    return {**plan, "repeats": repeats, "viewport": viewport}


def wait_ui_settled(page, max_ms: int = 1200) -> dict:
    """Wait for 2 animation frames and finite CSS/WAAPI animations to finish within max_ms."""
    budget = max(50, min(5000, int(max_ms)))
    start = time.perf_counter()
    try:
        pending = page.evaluate(
            """async (limitMs) => {
                const raf = () => new Promise(r => requestAnimationFrame(() => r()));
                await raf();
                await raf();
                const finite = (document.getAnimations ? document.getAnimations() : []).filter(a => {
                    try {
                        if (a.playState !== 'running') return false;
                        const t = a.effect && a.effect.getTiming ? a.effect.getTiming() : null;
                        return !t || t.iterations !== Infinity;
                    } catch { return false; }
                });
                if (!finite.length) return 0;
                await Promise.race([
                    Promise.allSettled(finite.map(a => a.finished)),
                    new Promise(r => setTimeout(r, limitMs)),
                ]);
                return finite.filter(a => a.playState === 'running').length;
            }""",
            budget,
        )
        return {
            "settled": int(pending or 0) == 0,
            "elapsed_ms": round((time.perf_counter() - start) * 1000.0, 2),
            "pending_animations": int(pending or 0),
        }
    except Exception:
        page.wait_for_timeout(min(250, budget))
        return {
            "settled": False,
            "elapsed_ms": round((time.perf_counter() - start) * 1000.0, 2),
            "pending_animations": -1,
        }


def _browser(playwright):
    if os.name == "nt":
        for name in ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData"):
            directory = os.environ.get(name)
            if directory:
                edge = Path(directory) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
                if edge.is_file():
                    return playwright.chromium.launch(executable_path=str(edge))
    return playwright.chromium.launch()


def _action(page, item, expect):
    target = page.locator(item["target"])
    op, value = item["op"], item.get("value")
    timeout = 3000
    if op == "click":
        target.click(timeout=timeout)
    elif op == "fill":
        target.fill(value, timeout=timeout)
    elif op == "press":
        target.press(value, timeout=timeout)
    elif op == "drag":
        target.drag_to(page.locator(value), timeout=timeout)
    elif op == "select":
        target.select_option(value, timeout=timeout)
    elif op in ("check", "uncheck"):
        target.set_checked(op == "check", timeout=timeout)
    elif op == "wheel":
        target.hover(timeout=timeout)
        page.mouse.wheel(0, value)
    elif op in ("invalid_file", "empty_file"):
        target.set_input_files({"name": "sample.csv", "mimeType": "text/csv",
                                "buffer": b"\xff\xfe\x00\xff\x80" if op == "invalid_file" else b""},
                               timeout=timeout)
    elif op == "long_text":
        target.fill("中文长文本 12345678 " * 300, timeout=timeout)
    elif op == "disabled":
        expect(target).to_be_disabled(timeout=timeout)
    elif op == "visible":
        expect(target).to_be_visible(timeout=timeout)
    elif op == "value":
        expect(target).to_have_value(value, timeout=timeout)
    elif op == "text":
        expect(target).to_have_text(value, timeout=timeout)
    elif op == "count":
        expect(target).to_have_count(value, timeout=timeout)


_MONITOR = """
(() => {
 const frames=[], input=[], samples=[];
 let last=0;
 function frame(time) {
   if(last && frames.length < 10000) frames.push(time-last);
   last=time;
   if(performance.memory && samples.length < 10000) samples.push(performance.memory.usedJSHeapSize);
   requestAnimationFrame(frame);
 }
 requestAnimationFrame(frame);
 for (const name of ['keydown','pointerdown','input','wheel','change']) {
   window.addEventListener(name, event => {
     if(!event.isTrusted) return;
     const start=performance.now();
     requestAnimationFrame(()=>requestAnimationFrame(()=>input.push(performance.now()-start)));
   },true);
 }
 Object.defineProperty(window,'__nxsMeasurements',{value:()=>{
   const result={frames:frames.splice(0), input:input.splice(0), peak:Math.max(0,...samples),
                 origin:performance.timeOrigin};
   samples.length=0;
   last=0;
   return result;
 }});
})();
"""


def run(root: Path, build_id: str, plan_path: Path, destination: Path, *, variant=None, check_grant=None) -> Path:
    from playwright.sync_api import Error as BrowserError, expect, sync_playwright

    plan = _plan(plan_path)
    product = Product(root)
    build = product.get(build_id)
    bundle_mode = is_bundle(build.candidate)
    rel_digest = release_digest(build)
    release = b"" if bundle_mode else standalone_html(build)
    limits = product.blueprint(build.blueprint_revision) or {}
    for key in ("max_start_ms", "max_task_ms", "max_frame_ms", "max_feedback_ms", "max_heap_mb"):
        if key in limits:
            plan[key] = min(limits[key], plan.get(key, limits[key]))
    variant = variant or {}
    if variant:
        plan.update(repeats=1, viewport=variant["viewport"])
    parent = destination.resolve()
    if parent.is_relative_to(product.root / ".nexus") or not parent.is_dir():
        raise ValueError("请选择运行档案之外的证据目录")
    target = Path(tempfile.mkdtemp(prefix="nxs-web-check-", dir=parent))
    runs = []
    (target / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    failure = ""
    metrics = {"browser": "", "platform": platform.platform(), "viewport": plan["viewport"],
               "release_sha256": rel_digest, "variant": variant,
               "cpu": platform.processor(), "logical_cpus": os.cpu_count(), "first_run_traced": True}
    from nexus_core.product_nodes import capacity
    metrics["load_at_start"] = capacity()
    with tempfile.TemporaryDirectory(prefix="nxs-release-web-") as directory:
        preview_srv = PreviewServer(root, inject_html=None) if bundle_mode else None
        try:
            if preview_srv is not None:
                preview_srv.start()
                url = preview_srv.url_for(build.id, build.candidate.entry_path())
                allowed_prefix = preview_srv.url_prefix
                offline_flag = False
            else:
                path = Path(directory) / "index.html"
                path.write_bytes(release)
                url = path.as_uri()
                allowed_prefix = ""
                offline_flag = True
            with sync_playwright() as playwright, closing(_browser(playwright)) as browser:
                metrics["browser"] = browser.version
                if check_grant:
                    check_grant()
                with closing(browser.new_context(viewport=plan["viewport"], accept_downloads=False,
                                                 service_workers="block", offline=offline_flag,
                                                 color_scheme=variant.get("theme", "light"),
                                                 device_scale_factor=variant.get("dpi", 1))) as context:
                    if allowed_prefix:
                        context.route("**/*", lambda route:
                                      route.continue_() if route.request.url.startswith(allowed_prefix) else route.abort())
                    else:
                        context.route("**/*", lambda route:
                                      route.continue_() if route.request.url == url else route.abort())
                    context.add_init_script(_MONITOR)
                    page = context.new_page()
                    errors = []
                    page.on("pageerror", lambda error, current=errors: current.append(str(error)[:2000]))
                    session = context.new_cdp_session(page)
                    origin = None
                    for index in range(plan["repeats"]):
                        if check_grant:
                            check_grant()
                        first = index == 0
                        if first:
                            context.tracing.start(screenshots=True, snapshots=True)
                        try:
                            start = 0
                            if first:
                                clock = time.perf_counter()
                                page.goto(url, wait_until="load", timeout=12_000)
                                start = round(1000 * (time.perf_counter() - clock), 2)
                                origin = page.evaluate("() => performance.timeOrigin")
                                page.screenshot(path=str(target / "start.png"), timeout=5000)
                                metrics["graphics"] = page.evaluate("""() => {
                                  const c = document.createElement('canvas');
                                  const gl = c.getContext('webgl2') || c.getContext('webgl');
                                  if (!gl) return {available:false};
                                  const ext = gl.getExtension('WEBGL_debug_renderer_info');
                                  const value = {available:true, version:gl.getParameter(gl.VERSION),
                                    renderer:gl.getParameter(ext ? ext.UNMASKED_RENDERER_WEBGL : gl.RENDERER)};
                                  gl.getExtension('WEBGL_lose_context')?.loseContext();
                                  return value;
                                }""")
                            clock = time.perf_counter()
                            actions = []
                            for action in plan["actions"]:
                                if check_grant:
                                    check_grant()
                                _action(page, action, expect)
                                actions.append({"op": action["op"], "ms": round(1000*(time.perf_counter()-clock))})
                            elapsed = round(1000 * (time.perf_counter() - clock), 2)
                            page.wait_for_timeout(100)
                            values = page.evaluate("() => window.__nxsMeasurements()")
                            if values["origin"] != origin:
                                raise ValueError("连续操作期间页面被重新加载，不能作为连续实测")
                            if not values["input"]:
                                raise ValueError("本轮没有采集到真实输入反馈")
                            heap = session.send("Runtime.getHeapUsage")["usedSize"]
                            nodes = session.send("Memory.getDOMCounters")["nodes"]
                            frames = sorted(values["frames"])
                            if not frames or not values["peak"]:
                                raise ValueError("浏览器未报告帧间隔或页面内存")
                            performance = {"max_frame_ms": frames[int((len(frames)-1)*.95)],
                                           "max_heap_mb": max(heap, values["peak"])/1024**2,
                                           "max_feedback_ms": max(values["input"], default=0)}
                            runs.append({"iteration": index + 1, "start_ms": start, **performance,
                                         "cold_start": first, "page_origin": origin, "heap_end_bytes": heap,
                                         "dom_nodes": nodes, "input_count": len(values["input"]),
                                         "task_ms": elapsed, "actions": actions, "page_errors": list(errors)})
                            for key, value in performance.items():
                                if key in plan and value > plan[key]:
                                    raise ValueError(f"{key} 超出蓝图上限，实测 {value:.2f}，上限 {plan[key]}")
                            if errors:
                                raise ValueError("网页运行时抛出异常：" + errors[0])
                            if start > plan.get("max_start_ms", 60_000):
                                raise ValueError(f"冷启动越过性能上限：{start} ms")
                            if elapsed > plan.get("max_task_ms", 60_000):
                                raise ValueError(f"核心任务越过性能上限：{elapsed} ms")
                            if first or index + 1 == plan["repeats"]:
                                page.screenshot(path=str(target / f"result-{index + 1}.png"), timeout=5000)
                        finally:
                            if first:
                                context.tracing.stop(path=str(target / "trace.zip"))
                        if errors:
                            raise ValueError("网页运行时抛出异常：" + errors[0])
        except (AssertionError, BrowserError, OSError, ValueError) as exc:
            failure = f"第 {index + 1} 轮：{exc}"[:3600] if runs else str(exc)[:3600]
        finally:
            if preview_srv is not None:
                preview_srv.close()
    metrics.update({"runs": runs, "failure": failure, "clock": "performance.now / requestAnimationFrame",
                    "memory_scope": "Continuous page, JS heap sampled at frame and round end",
                    "session": "single_document", "feedback_scope": "trusted input to double animation frame"})
    if len(runs) >= 10:
        metrics["heap_change_bytes"] = {"first_five_mean":sum(row["heap_end_bytes"] for row in runs[:5])/5,
                                        "last_five_mean":sum(row["heap_end_bytes"] for row in runs[-5:])/5}
    trace = target / "measurements.json"
    trace.write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    digest = sha256(trace.read_bytes()).hexdigest()
    for layer in ("hard", "experience"):
        checks = {key: {"outcome": "unverified", "observed": "该操作计划不覆盖此条"}
                  for key in sorted(GATES[layer])}
        result = {"outcome": "fail" if failure else "pass",
                  "observed": failure or f"同一页面连续完成 {len(runs)} 轮操作，详见测量记录",
                  "attachment": trace.name, "sha256": digest}
        if layer == "hard":
            checks["core"] = result
            if "max_start_ms" in plan and "max_task_ms" in plan:
                checks["performance"] = result
        else:
            checks["positive_task"] = result
            records = min((item["value"] for item in plan["actions"]
                           if item["op"] == "count" and item["value"] >= 200), default=0)
            if plan["repeats"] == 50 and records:
                checks["repetition"] = {**result, "completed": len(runs), "records": records}
        report = {"schema": 1, "build": build.id, "artifact_sha256": build.artifact_sha256,
                  "release_sha256": metrics["release_sha256"],
                  "layer": layer, "reviewer": "隔离浏览器操作器", "source": "instrumented_run",
                  "environment": f"{metrics['platform']} / Chromium {metrics['browser']} / {plan['viewport']}",
                  "task": plan["task"], "checks": checks}
        if layer == "hard":
            report["protections"] = [rule["id"] for rule in product.protections()]
        (target / f"{layer}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                               encoding="utf-8")
    if failure:
        raise ValueError(f"{failure}\n原始证据：{target}")
    return target


def main(argv=None):
    parser = argparse.ArgumentParser(description="用独立浏览器执行成品的操作计划")
    parser.add_argument("root", type=Path)
    parser.add_argument("build")
    parser.add_argument("plan", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    try:
        print(run(args.root, args.build, args.plan, args.output), flush=True)
    except (OSError, ValueError, ImportError) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
