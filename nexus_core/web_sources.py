"""Resolve a local static site's explicit dependencies, without running project scripts."""

from __future__ import annotations

import base64
from hashlib import sha256
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

from nexus_core.candidates import LIMIT

_MEDIA = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
}
_FORBIDDEN = {
    "node_modules",
    "venv",
    ".venv",
    ".cargo",
    "dist",
    "target",
    "build",
    "__pycache__",
    ".git",
    ".nexus",
    "package-lock.json",
    "poetry.lock",
    "cargo.lock",
}


class StaticSite(HTMLParser):
    def __init__(self, root, entry):
        super().__init__(convert_charrefs=False)
        self.root = root.resolve()
        self.entry = entry.absolute()
        self.assets = {}
        self.modules = {}
        self.first_module = None
        self.changes = []
        self.doc = self.read(self.entry, {".html", ".htm"}).decode("utf-8-sig")
        self.lines = [0, *(m.end() for m in re.finditer("\n", self.doc))]
        self.feed(self.doc)
        self.close()

    def read(self, file, allowed):
        if (
            not file.is_relative_to(self.root)
            or file.resolve() != file
            or file.suffix.lower() not in allowed
            or any(
                part.casefold() in _FORBIDDEN or part.startswith(".") or ":" in part
                for part in file.relative_to(self.root).parts
            )
        ):
            raise ValueError("外部、隐藏、重定向或不受支持的依赖，请先构建离线网页")
        name = file.relative_to(self.root).as_posix()
        if name not in self.assets:
            if len(self.assets) >= 120:
                raise ValueError("接管文件超过 120 个，请缩小入口")
            with file.open("rb") as f:
                data = f.read(LIMIT + 1)
            if len(data) > LIMIT or sum(map(len, self.assets.values())) + len(data) > 2 * LIMIT:
                raise ValueError("静态站点过大，请选择独立功能的入口")
            self.assets[name] = data
        return self.assets[name]

    def path(self, owner, url):
        value = urlsplit(url)
        if value.scheme or value.netloc or "\\" in value.path:
            raise ValueError("外部依赖无法离线打包")
        path = unquote(value.path)
        if "\\" in path or ":" in path or path.startswith("//"):
            raise ValueError("资源路径无效")
        candidate = self.root / path[1:] if path.startswith("/") else owner.parent / path
        return Path(os.path.normpath(candidate))

    def media(self, owner, url):
        if url.startswith(("#", "data:")):
            return url
        path = self.path(owner, url)
        data = self.read(path, _MEDIA)
        return "data:" + _MEDIA[path.suffix.lower()] + ";base64," + base64.b64encode(data).decode()

    def module(self, owner, url):
        from nexus_core.deliveries import _DEVELOPMENT

        source = self.path(owner, url)
        data = self.read(source, {".js", ".mjs"})
        key = "site-" + sha256(source.relative_to(self.root).as_posix().encode()).hexdigest()
        if key in self.modules:
            return key
        code = data.decode("utf-8-sig")
        if _DEVELOPMENT.search(code) or re.search(r"\bimport\s*\.\s*meta\b", code):
            raise ValueError("模块含开发信息或依赖原始模块地址，请先在原项目构建")
        self.modules[key] = None
        pattern = re.compile(
            r"""(?P<skip>//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|""" +
            r"""\x60(?:\\.|[^\x60\\])*\x60)|"""
            r"""(?P<prefix>\b(?:from\s*|import\s*(?:\(\s*)?))(?P<quote>["'])(?P<path>[^"'\\\n]+)(?P=quote)"""
            r"""|(?P<dynamic>\bimport\s*\()"""
        )

        def rewrite(match):
            if match["skip"]:
                return match[0]
            if match["dynamic"] or not match["path"].startswith(("./", "../", "/")):
                raise ValueError("只支持显式本地模块路径，依赖包和动态拼接地址须先构建")
            return match["prefix"] + json.dumps(self.module(source, match["path"]))

        self.modules[key] = pattern.sub(rewrite, code)
        return key

    def module_loader(self):
        payload = json.dumps(self.modules, ensure_ascii=False).replace("<", "\\u003c")
        return (
            "<script>(()=>{const imports={};"
            "for(const [key,source] of Object.entries(" + payload + ")){"
            "imports[key]=URL.createObjectURL(new Blob([source],{type:'text/javascript'}));}"
            "const map=document.createElement('script');map.type='importmap';"
            "map.textContent=JSON.stringify({imports});document.head.appendChild(map);})();</script>"
        )

    def stylesheet(self, owner, css):
        if re.search(r"@import\b|</style", css, re.I):
            raise ValueError("请先展开样式导入，样式表不能含 HTML 结束标记")

        def embed(m):
            return 'url("' + self.media(owner, m[2].strip()) + '")'

        return re.sub(r"""url\(\s*(['"]?)(.*?)\1\s*\)""", embed, css, flags=re.I)

    def handle_starttag(self, tag, attrs):
        raw = self.get_starttag_text()
        line, col = self.getpos()
        start = self.lines[line - 1] + col
        values = dict(attrs)
        if tag == "base" or values.get("srcset"):
            raise ValueError("需要固定资源路径的离线网页")
        if tag == "script" and values.get("type") == "importmap":
            raise ValueError("已有模块映射，请先在原项目中构建")
        if tag == "script" and values.get("type") == "module" and values.get("src"):
            if "async" in values or "integrity" in values:
                raise ValueError("异步或带完整性约束的模块需要由原项目预先打包")
            key = self.module(self.entry, values["src"])
            if self.first_module is None:
                self.first_module = start
            replacement = '<script type="module">import "' + key + '";'
        elif tag == "script" and values.get("src"):
            if "async" in values or values.get("integrity"):
                raise ValueError("异步或带完整性约束的脚本需要由原项目预先打包")
            path = self.path(self.entry, values["src"])
            code = self.read(path, {".js", ".mjs"}).decode("utf-8-sig")
            if re.search(r"\bimport\s*(?:['\"({*]|[\w$]+\s+from)|\bexport\s+.*\bfrom\b", code):
                raise ValueError("模块引用需要由原项目先打包为独立入口")
            if "defer" in values and values.get("type") != "module":
                raise ValueError("延迟经典脚本需保留加载顺序，请在原项目将其移动至正文末尾")
            code = re.sub(r"</script", lambda m: "<\\/script", code, flags=re.I)
            mime = ' type="module"' if values.get("type") == "module" else ""
            replacement = "<script" + mime + ">" + code + "\n"
        elif tag == "link" and values.get("href") and (values.get("rel") or "").lower() == "stylesheet":
            path = self.path(self.entry, values["href"])
            css = self.stylesheet(path, self.read(path, {".css"}).decode("utf-8-sig"))
            media = html.escape(values.get("media") or "all", quote=True)
            replacement = '<style media="' + media + '">' + css + "</style>"
        elif tag in ("img", "audio", "source", "link") and (values.get("src") or values.get("href")):
            attr = "href" if tag == "link" else "src"
            if not values.get(attr):
                return
            value = self.media(self.entry, values[attr])
            replacement = (
                "<"
                + tag
                + "".join(
                    " "
                    + k
                    + (
                        '="' + html.escape(value if k == attr else v, quote=True) + '"'
                        if v is not None
                        else ""
                    )
                    for k, v in attrs
                )
                + ">"
            )
        else:
            return
        self.changes.append((start, start + len(raw), replacement))

    def bundle(self):
        content = self.doc
        for start, end, text in reversed(self.changes):
            if start == self.first_module:
                text = self.module_loader() + text
            content = content[:start] + text + content[end:]
        data = content.encode("utf-8")
        if len(data) > LIMIT:
            raise ValueError("内联后超过 8 MiB，请选择更小的独立入口")
        manifest = {
            "entry": self.entry.relative_to(self.root).as_posix(),
            "files": {path: sha256(data).hexdigest() for path, data in self.assets.items()},
        }
        note = json.dumps(manifest, ensure_ascii=False)
        if len(note) > 11800:
            raise ValueError("依赖路径过长，请缩小页面范围")
        return data, note
