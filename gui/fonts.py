# -*- coding: utf-8 -*-
"""三层字体：西文高定衬线 + 思源黑/宋 + IBM Plex Mono。

Qt 在部分环境（尤其 offscreen）里系统字体库为空，因此这里显式加载：
包内西文 TTF + 系统思源 VF（Windows 自带，OFL），全部失败才回退。
"""

from __future__ import annotations

import sys
from pathlib import Path

ASSET_DIR = Path(__file__).resolve().parent / "assets" / "fonts"

BUNDLED = (
    "Newsreader-VF.ttf",
    "InstrumentSerif-Regular.ttf",
    "InstrumentSerif-Italic.ttf",
    "IBMPlexMono-Regular.ttf",
    "IBMPlexMono-Medium.ttf",
)

# 系统思源：Windows 11 自带；也可以把同名文件放进 assets/fonts。
CJK_CANDIDATES = {
    "sans": ("NotoSansSC-VF.ttf", "NotoSansSC-Regular.otf", "SourceHanSansSC-Regular.otf"),
    "serif": ("NotoSerifSC-VF.ttf", "NotoSerifSC-Regular.otf", "SourceHanSerifSC-Regular.otf"),
}
WINDOWS_FONTS = Path("C:/Windows/Fonts")

_SERIF_LATIN = "Newsreader"
_SERIF_FALLBACK = "Instrument Serif"
_MONO = "IBM Plex Mono"

_registry: dict[str, str] | None = None


def _candidate_paths(name: str) -> list[Path]:
    paths = [ASSET_DIR / name]
    if sys.platform == "win32":
        paths.append(WINDOWS_FONTS / name)
    return paths


def _load_font(path: Path) -> list[str]:
    from PyQt6.QtGui import QFontDatabase

    if not path.is_file():
        return []
    font_id = QFontDatabase.addApplicationFont(str(path))
    if font_id < 0:
        return []
    return list(QFontDatabase.applicationFontFamilies(font_id))


def _first_family(paths: list[Path]) -> str:
    for path in paths:
        for family in _load_font(path):
            return family
    return ""


def _system_families() -> set[str]:
    from PyQt6.QtGui import QFontDatabase

    return set(QFontDatabase.families())


def _resolve() -> dict[str, str]:
    loaded: set[str] = set()
    for name in BUNDLED:
        for family in _load_font(ASSET_DIR / name):
            loaded.add(family)

    cjk_sans = ""
    for name in CJK_CANDIDATES["sans"]:
        cjk_sans = cjk_sans or _first_family(_candidate_paths(name))
    cjk_serif = ""
    for name in CJK_CANDIDATES["serif"]:
        cjk_serif = cjk_serif or _first_family(_candidate_paths(name))

    system = _system_families()
    serif_latin = _SERIF_LATIN if _SERIF_LATIN in loaded else (
        _SERIF_FALLBACK if _SERIF_FALLBACK in loaded else
        ("Georgia" if "Georgia" in system else (cjk_serif or "serif")))
    mono = _MONO if _MONO in loaded else (
        "Cascadia Mono" if "Cascadia Mono" in system else (cjk_sans or "monospace"))

    if not cjk_sans:
        for name in ("Microsoft YaHei UI", "Microsoft YaHei", "Noto Sans SC",
                     "SimSun", "Segoe UI"):
            if name in system:
                cjk_sans = name
                break
    if not cjk_serif:
        cjk_serif = cjk_sans or "serif"
    if not cjk_sans:
        cjk_sans = mono

    # 显式绑定回退：即使调用方只写 font-family: Newsreader / IBM Plex Mono，
    # Qt 也会按这里的中文替代表取字形，不再出现 □。
    from PyQt6.QtGui import QFont

    cjk_chain = [name for name in (cjk_serif, cjk_sans, "Microsoft YaHei UI") if name]
    sans_chain = [name for name in (cjk_sans, cjk_serif, "Microsoft YaHei UI") if name]
    for latin in (_SERIF_LATIN, _SERIF_FALLBACK):
        QFont.insertSubstitutions(latin, cjk_chain)
    QFont.insertSubstitutions(_MONO, sans_chain)
    QFont.insertSubstitutions("Cascadia Mono", sans_chain)

    return {
        "serif_latin": serif_latin,
        "serif_cjk": cjk_serif,
        "serif": cjk_serif,
        "mono": mono,
        "ui": cjk_sans,
        "cjk_sans": cjk_sans,
        "cjk_serif": cjk_serif,
    }


def families() -> dict[str, str]:
    global _registry
    if _registry is None:
        from PyQt6.QtWidgets import QApplication

        if QApplication.instance() is None:
            # 字体库需要有 QGuiApplication 才能工作；调用方应先建 QApplication。
            return {"serif_latin": _SERIF_LATIN, "serif_cjk": "Noto Serif SC",
                    "serif": "Noto Serif SC", "mono": _MONO,
                    "ui": "Microsoft YaHei UI",
                    "cjk_sans": "Microsoft YaHei UI", "cjk_serif": "Noto Serif SC"}
        _registry = _resolve()
    return _registry


def _with_fallback(family: str, fallback: str):
    from PyQt6.QtGui import QFont

    font = QFont(family)
    if fallback and fallback != family:
        font.setFamilies([family, fallback])
    return font


def display_font(size: int, weight: int = 400):
    """西文衬线 + 中文宋体；中文标题不会退化成无衬线。"""
    from PyQt6.QtGui import QFont

    fam = families()
    font = _with_fallback(fam["serif_latin"], fam["serif_cjk"])
    font.setPixelSize(size)
    font.setWeight(QFont.Weight(weight))
    return font


def numeral_font(size: int, weight: int = 500):
    """超大阶段序号：瑞士等宽，0 不带衬线歧义。"""
    return mono_font(size, weight)


def mono_font(size: int, weight: int = 400):
    """等宽 + 中文黑体回退；代码里的中文不会变方块。"""
    from PyQt6.QtGui import QFont

    fam = families()
    font = _with_fallback(fam["mono"], fam["cjk_sans"])
    font.setPixelSize(size)
    font.setWeight(QFont.Weight(weight))
    return font


def ui_font(size: int):
    from PyQt6.QtGui import QFont

    fam = families()
    font = QFont(fam["ui"])
    font.setPixelSize(size)
    return font


def describe() -> str:
    return " / ".join(f"{k}={v}" for k, v in families().items())
