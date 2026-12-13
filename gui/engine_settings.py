"""Desktop engine preferences. Launch flags and environment overrides take precedence."""

import os

from PyQt6.QtCore import QSettings


ENGINE_LABELS = {
    "agy": "AGY",
    "gemini": "Gemini",
    "claude": "Claude",
    "codex": "Codex",
    "pi": "Pi",
    "gemini-web": "Gemini 网页",
    "gemini-bridge": "Gemini Bridge",
}


def allow_uncontained(args) -> bool:
    return bool(
        getattr(args, "allow_uncontained_worker", False)
        or _settings().value("engines/allow_uncontained_worker", False, type=bool)
    )


def set_allow_uncontained(enabled: bool, args=None) -> bool:
    if args is not None:
        try:
            setattr(args, "allow_uncontained_worker", bool(enabled))
        except (AttributeError, TypeError):
            pass
    settings = _settings()
    settings.setValue("engines/allow_uncontained_worker", bool(enabled))
    settings.sync()
    return settings.status() == QSettings.Status.NoError


def can_select(role: str, engine: str, args) -> bool:
    return (engine in ENGINE_LABELS and
            (role != "worker" or engine == "codex" or
             (engine not in ("gemini-web", "gemini-bridge")
              and allow_uncontained(args))))


def replace_primary(chain: list[str], engine: str) -> list[str]:
    return [engine, *(name for name in chain[1:] if name != engine)]


def _settings() -> QSettings:
    return QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope, "nxs", "workbench")


def restore(slots: dict[str, list[str]], args) -> None:
    settings = _settings()
    for role, chain in slots.items():
        if getattr(args, role, None) or os.environ.get(f"NXS_{role.upper()}"):
            continue
        picked = settings.value(f"engines/{role}", "", type=str)
        if can_select(role, picked, args):
            slots[role] = replace_primary(chain, picked)


def save(role: str, engine: str) -> bool:
    settings = _settings()
    settings.setValue(f"engines/{role}", engine)
    settings.sync()
    return settings.status() == QSettings.Status.NoError
