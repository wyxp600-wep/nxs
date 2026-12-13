"""Reusable state transitions for alternative interfaces, checked without a DOM."""
from __future__ import annotations

from contextlib import closing
from hashlib import sha256
from html.parser import HTMLParser
import json


CONTRACT = """
多个方向必须共用一个可脱离界面的业务内核。包含且只包含一个 <script id="product-core">
仅定义纯函数 function reduceProduct(state, action)，输入 JSON 数据，返回新状态，不依赖 DOM。
再以 <script type="application/json" id="product-cases"> 内联至少三组不同的业务测试，
每组为 {"state":初始状态,"action":真实操作,"expected":预期新状态}，合为一个 JSON 数组。
另写界面脚本调用 reduceProduct，沿用相同持久化结构与键名。不得把测试逻辑写入内核。
"""


class Scripts(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.parts = {}
        self.current = None
        self.views = []

    def handle_starttag(self, tag, attrs):
        if tag != "script":
            return
        fields = dict(attrs)
        name = fields.get("id")
        if name in ("product-core", "product-cases"):
            if name in self.parts or "src" in fields:
                raise ValueError("共用内核或测试数据重复，或引用了外部文件")
            if fields.get("type", "") != ("application/json" if name == "product-cases" else ""):
                raise ValueError("共用脚本格式无效")
            self.current = name
            self.parts[name] = ""
        else:
            self.current = "view"

    def handle_data(self, data):
        if self.current == "view":
            self.views.append(data)
        elif self.current:
            self.parts[self.current] += data

    def handle_endtag(self, tag):
        if tag == "script":
            self.current = None


def extract(html):
    parser = Scripts()
    parser.feed(html)
    parser.close()
    code = parser.parts.get("product-core", "").strip()
    examples = parser.parts.get("product-cases", "").strip()
    if not code or not examples or "reduceProduct" not in "".join(parser.views):
        raise ValueError("缺少共用内核、业务测试或界面调用")
    cases = json.loads(examples)
    if not isinstance(cases, list) or not 3 <= len(cases) <= 100:
        raise ValueError("需要 3 至 100 组业务测试")
    inputs = set()
    changes = 0
    for case in cases:
        if not isinstance(case, dict) or set(case) != {"state", "action", "expected"}:
            raise ValueError("业务测试字段不符合内核约定")
        inputs.add(json.dumps([case["state"], case["action"]], sort_keys=True, allow_nan=False))
        changes += case["expected"] != case["state"]
    if len(inputs) != len(cases) or changes < 2:
        raise ValueError("业务测试必须有不同输入并覆盖有效状态变化")
    return code, examples


def guidance(reference):
    if reference is None:
        return CONTRACT
    code, examples = reference
    return CONTRACT + "\n下列核心及用例须逐字保留，只改变外壳：\n" + code + "\n" + examples


_RUN = r"""async ({code, inputs}) => {
    const blob = new Blob(["'use strict';\n",code,
      "\nself.onmessage = e => postMessage(e.data.map(pair => reduceProduct(...pair)))"],
      {type:"text/javascript"});
    const uri = URL.createObjectURL(blob);
    const worker = new Worker(uri);
    try {
        return await new Promise((resolve,reject) => {
            const timer = setTimeout(() => reject(new Error("业务内核超时")), 3000);
            worker.onerror = () => reject(new Error("业务内核不能脱离界面运行"));
            worker.onmessage = event => {
                clearTimeout(timer);
                resolve(JSON.stringify(event.data));
            };
            worker.postMessage(inputs);
        });
    } finally {worker.terminate(); URL.revokeObjectURL(uri);}
}"""


def check(html, reference=None):
    code, examples = extract(html)
    if reference and (code, examples) != reference:
        raise ValueError("分支更改了共用内核或原有测试")
    cases = json.loads(examples)
    try:
        from playwright.sync_api import sync_playwright, Error
        from nexus_core.web_validation import _browser
    except ImportError as exc:
        raise ValueError("未安装浏览器验收运行时，无法验证共用内核") from exc
    try:
        with sync_playwright() as pw, closing(_browser(pw)) as browser:
            with closing(browser.new_context(offline=True, service_workers="block", accept_downloads=False)) as ctx:
                ctx.route("**/*", lambda route: route.abort())
                page = ctx.new_page()
                page.set_content("""<meta http-equiv="Content-Security-Policy"
                    content="default-src 'none'; worker-src blob:; connect-src 'none'">""")
                raw = page.evaluate(_RUN, {"code": code, "inputs": [[c["state"], c["action"]] for c in cases]})
                if not isinstance(raw, str) or len(raw) > 2_000_000:
                    raise ValueError("共用内核返回内容无效")
                actual = json.loads(raw)
                expected = [c["expected"] for c in cases]
                if json.dumps(actual, sort_keys=True) != json.dumps(expected, sort_keys=True):
                    raise ValueError("去掉界面后业务状态与测试预期不符")
    except Error as exc:
        raise ValueError("共用内核独立运行失败：" + str(exc)[:400]) from exc
    return {"core_sha256": sha256(code.encode()).hexdigest(),
            "cases_sha256": sha256(examples.encode()).hexdigest(), "checks": len(cases)}
