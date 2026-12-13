"""Source edits for components that expose a stable HTML id."""
from __future__ import annotations

from html.parser import HTMLParser
import re


COMPONENT = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,79}")
LAYOUTS = {
    "grid": {"display": "grid", "grid-template-columns": "repeat(auto-fit,minmax(min(100%,16rem),1fr))"},
    "wrap": {"display": "flex", "flex-wrap": "wrap", "flex-direction": "row"},
    "stack": {"display": "flex", "flex-direction": "column", "flex-wrap": "nowrap"},
}
_STYLE_VALUE = {
    "display": re.compile("grid|flex"),
    "grid-template-columns": re.compile(re.escape(LAYOUTS["grid"]["grid-template-columns"])),
    "flex-direction": re.compile("row|column"),
    "flex-wrap": re.compile("wrap|nowrap"),
    "color": re.compile(r"#[0-9a-fA-F]{6}"),
    "background-color": re.compile(r"#[0-9a-fA-F]{6}"),
    "font-family": re.compile(r"[\w -]{1,60}"),
    "gap": re.compile(r"(?:[0-9]|[1-5][0-9]|60)px"),
    "font-size": re.compile(r"(?:[8-9]|[1-7][0-9]|80)px"),
    "border-radius": re.compile(r"(?:[0-9]|[1-5][0-9]|60)px"),
    "padding": re.compile(r"(?:[0-9]|[1-5][0-9]|60)px"),
    "translate": re.compile(r"-?[0-9]{1,3}px -?[0-9]{1,3}px"),
}
_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())


class _Components(HTMLParser):
    def __init__(self, body: str, component: str):
        super().__init__(convert_charrefs=True)
        self.component = component
        self.body = body
        self.lines = [0]
        self.lines.extend(match.end() for match in re.finditer(r"\n", body))
        self.spans = []
        self.open = []
        self.head_end = None
        self.feed(body)
        self.close()

    def _offset(self) -> int:
        line, column = self.getpos()
        return self.lines[line - 1] + column

    def handle_starttag(self, tag, attrs):
        start = self._offset()
        last = start + len(self.get_starttag_text())
        match = dict(attrs).get("id") == self.component
        if tag in _VOID:
            if match:
                self.spans.append((start, last))
        else:
            self.open.append((tag, start, match))

    def handle_startendtag(self, tag, attrs):
        if dict(attrs).get("id") == self.component:
            offset = self._offset()
            self.spans.append((offset, offset + len(self.get_starttag_text())))

    def handle_endtag(self, tag):
        end = self._offset()
        if tag == "head":
            self.head_end = end
        for index in range(len(self.open) - 1, -1, -1):
            current, start, match = self.open[index]
            if current == tag:
                if match:
                    self.spans.append((start, self.body.index(">", end) + 1))
                del self.open[index:]
                break


def source_fragment(body: str, component: str) -> str:
    if not COMPONENT.fullmatch(component):
        raise ValueError("组件没有受支持的源码 ID")
    parser = _Components(body, component)
    if len(parser.spans) != 1:
        raise ValueError(f"源码中找不到唯一完整的组件 #{component}，可改用视觉批注")
    first, last = parser.spans[0]
    return body[first:last]


def apply_style(body: str, component: str, changes: dict[str, str]) -> str:
    source_fragment(body, component)
    if not changes or any(key not in _STYLE_VALUE or not _STYLE_VALUE[key].fullmatch(value)
                          for key, value in changes.items()):
        raise ValueError("没有有效的样式修改")
    selector = f"#{component}"
    start = f'<style data-nxs-edit="{component}">'
    pattern = re.compile(re.escape(start + selector + "{") + r"([^}]+)\}</style>")
    style = {}
    occurrence = pattern.search(body)
    if occurrence:
        for entry in occurrence[1].split(";"):
            key, _, value = entry.partition(":")
            if key in _STYLE_VALUE and _STYLE_VALUE[key].fullmatch(value):
                style[key] = value
    if "display" in changes:
        for preset in LAYOUTS.values():
            for prop in preset:
                style.pop(prop, None)
    style.update(changes)
    text = start + selector + "{" + ";".join(f"{key}:{value}" for key, value in style.items()) + "}</style>"
    if occurrence:
        return body[:occurrence.start()] + text + body[occurrence.end():]
    end = _Components(body, component).head_end
    if end is None:
        raise ValueError("网页缺少显式 head，样式修改可改为视觉批注")
    return body[:end] + text + "\n" + body[end:]


def component_signature(body: str, component: str, mode="locked") -> tuple[str, str]:
    fragment = source_fragment(body, component)
    rule = re.findall(r'<style data-nxs-edit="' + re.escape(component) + r'">([^<]*)</style>', body)
    styles = []
    for tag, css in re.findall(r"<style\b([^>]*)>(.*?)</style\s*>",body,re.S|re.I):
        target = re.fullmatch(r'\s*data-nxs-edit="([A-Za-z][A-Za-z0-9_-]{0,79})"\s*',tag)
        if target and target[1] != component and re.fullmatch(
                re.escape("#"+target[1])+r"\{[^{}]+\}",css):
            continue
        styles.append(css)
    scripts = re.findall(r"<script\b[^>]*>(.*?)</script\s*>", body, re.S | re.I)
    if mode == "interaction":
        fragment = re.sub(r"""\s+(?:class|style)\s*=\s*(["']).*?\1""", "", fragment, flags=re.S | re.I)
        return fragment, "\n".join(scripts)
    if mode == "visual":
        fragment = re.sub(r"""\s+on\w+\s*=\s*(["']).*?\1""", "", fragment, flags=re.S | re.I)
        return fragment, "\n".join(styles)
    return fragment, "\n".join(rule + styles + scripts)
