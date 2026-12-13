"""Run the public rename task and a second-use regression in a real browser."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from nexus_core.product import Product
from nexus_core.deliveries import standalone_html
from nexus_core.web_validation import _browser, run


def check_layout(root, output, build):
    from playwright.sync_api import expect, sync_playwright

    html = root / "test-page.html"
    html.write_bytes(standalone_html(build))
    original = "\n".join(("素材" * 40 if i % 12 == 0 else "测试") + str(i) + ".png" for i in range(1200))
    expected = "\n".join(f"组-{i:02d}.png" for i in range(1, 1201))
    results = {"release_sha256": sha256(html.read_bytes()).hexdigest(), "cases": []}
    with sync_playwright() as driver:
        browser = _browser(driver)
        results["browser"] = browser.version
        for width, height, dpi in [(1920, 1080, 1), (800, 600, 1.5), (360, 640, 2), (280, 480, 1)]:
            page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=dpi)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(html.as_uri())
            page.locator("#names").fill(original)
            page.locator("#prefix").fill("bad?")
            expect(page.locator("#note")).to_have_text("前缀含有文件名禁用字符")
            expect(page.locator("#apply")).to_be_disabled()
            page.locator("#start").fill("-2")
            expect(page.locator("#note")).to_have_text("起始编号须为 0 至 999999 的整数")
            page.locator("#start").fill("1")
            page.locator("#prefix").fill("组-")
            expect(page.locator("#rows tr")).to_have_count(1200)
            page.locator("#apply").click()
            expect(page.locator("#names")).to_have_value(expected)
            page.locator("#undo").click()
            expect(page.locator("#names")).to_have_value(original)
            expect(page.locator("#undo")).to_be_disabled()
            bounds = page.evaluate("""() => {
              const rect = id => document.getElementById(id).getBoundingClientRect();
              return {width: innerWidth, scroll: document.documentElement.scrollWidth,
                      fileRight: rect('files').right, textRight: rect('names').right,
                      fieldGap: rect('start').left - rect('prefix').right};
            }""")
            page.screenshot(path=str(output / f"layout-{width}.png"))
            results["cases"].append(dict(bounds, height=height, scale=dpi, rows=1200, errors=errors))
            (output / "layout.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
            assert not errors and bounds["scroll"] == width, (errors, bounds)
            assert bounds["fileRight"] == bounds["textRight"] and bounds["fieldGap"] >= 8, bounds
            page.close()
        browser.close()
    print("PASS 1200 rows, invalid inputs, undo and layout at four viewport widths", flush=True)


def probe(root, output, plan):
    os.environ["LOCALAPPDATA"] = str(root / "profile")
    app = Product(root)
    app.save_blueprint(dict(
        title="批量改名", platform="Web", core="改名与撤销", goal="减少重复输入",
        excluded="修改磁盘文件", milestones="改名后还原清单",
        advantages=[dict(task="改名", current="逐条修改", friction="重复输入", comparison="同清单对照")],
    ), expected=None)
    page = """<!doctype html><html><head></head><body>
    <button id="add">添加</button><output id="count">0</output>
    <script>let n=0; document.querySelector('#add').onclick=()=>{
      document.querySelector('#count').textContent=String(++n);
    };</script></body></html>"""
    counter = app.create_build(page.encode(), "验证连续累加", revision=1)
    negative = root / "second.json"
    negative.write_text(json.dumps(dict(schema=1, repeats=2, task="每次点击结果都为 1",
        actions=[dict(op="click", target="#add"), dict(op="text", target="#count", value="1")])),
        encoding="utf-8")
    try:
        run(root, counter.id, negative, output)
    except ValueError as exc:
        assert "第 2 轮" in str(exc) and "#count" in str(exc), str(exc)
        print("PASS second-use failure detected", str(exc).splitlines()[-1], flush=True)
    else:
        raise AssertionError("Second click must see the first click's state")
    build = app.create_build((ROOT / "gui/web/rename-preview.html").read_bytes(), "批量改名", revision=1)
    folder = run(root, build.id, plan, output)
    metrics = json.loads((folder / "measurements.json").read_text(encoding="utf-8"))
    rows = metrics["runs"]
    assert len(rows) == 50 and len({row["page_origin"] for row in rows}) == 1
    assert sum(row["cold_start"] for row in rows) == 1
    assert all(row["input_count"] and not row["page_errors"] for row in rows)
    assert all(row["heap_end_bytes"] > 0 and row["dom_nodes"] > 0 for row in rows)
    print("PASS", folder, metrics["browser"], len(rows), sum(len(row["actions"]) for row in rows))
    check_layout(root, folder, build)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("plan", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="nxs-continuous-") as temp:
        probe(Path(temp), args.output.resolve(), args.plan.resolve())
