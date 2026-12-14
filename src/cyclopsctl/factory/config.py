"""Factory listener configuration loaded from ``.cyclopsctl/factory/config.json``."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

_KNOWN_LISTEN_KEYS = frozenset(
    {
        "intervalSeconds",
        "watchIssues",
        "watchPulls",
        "openLimit",
        "ignoreSelf",
        "ignoreAuthors",
    }
)


class FactoryConfigError(Exception):
    """Invalid or unsupported factory config."""


@dataclass
class ListenConfig:
    intervalSeconds: int = 14400
    watchIssues: bool = True
    watchPulls: bool = True
    openLimit: int = 200
    ignoreSelf: bool = True
    ignoreAuthors: list[str] = field(default_factory=list)


def _factory_config_path(project_root: Path) -> Path:
    return (project_root.resolve() / ".cyclopsctl" / "factory" / "config.json").resolve()


def _parse_listen(listen_raw: object) -> ListenConfig:
    if not isinstance(listen_raw, dict):
        raise FactoryConfigError("listen must be an object")

    for key in listen_raw:
        if key not in _KNOWN_LISTEN_KEYS:
            raise FactoryConfigError(key)

    cfg = ListenConfig()

    if "intervalSeconds" in listen_raw:
        value = listen_raw["intervalSeconds"]
        if type(value) is not int:
            raise FactoryConfigError("intervalSeconds must be an integer")
        if value < 60:
            raise FactoryConfigError("intervalSeconds must be >= 60")
        cfg.intervalSeconds = value

    if "watchIssues" in listen_raw:
        value = listen_raw["watchIssues"]
        if not isinstance(value, bool):
            raise FactoryConfigError("watchIssues must be a boolean")
        cfg.watchIssues = value

    if "watchPulls" in listen_raw:
        value = listen_raw["watchPulls"]
        if not isinstance(value, bool):
            raise FactoryConfigError("watchPulls must be a boolean")
        cfg.watchPulls = value

    if "openLimit" in listen_raw:
        value = listen_raw["openLimit"]
        if type(value) is not int:
            raise FactoryConfigError("openLimit must be an integer")
        if value < 1 or value > 200:
            raise FactoryConfigError("openLimit must be between 1 and 200 inclusive")
        cfg.openLimit = value

    if "ignoreSelf" in listen_raw:
        value = listen_raw["ignoreSelf"]
        if not isinstance(value, bool):
            raise FactoryConfigError("ignoreSelf must be a boolean")
        cfg.ignoreSelf = value

    if "ignoreAuthors" in listen_raw:
        value = listen_raw["ignoreAuthors"]
        if not isinstance(value, list):
            raise FactoryConfigError("ignoreAuthors must be an array")
        authors: list[str] = []
        for entry in value:
            if not isinstance(entry, str) or not entry:
                raise FactoryConfigError("ignoreAuthors entries must be non-empty strings")
            authors.append(entry)
        cfg.ignoreAuthors = authors

    if not cfg.watchIssues and not cfg.watchPulls:
        raise FactoryConfigError("Watch issues or pull requests.")

    return cfg


def load_listen_config(project_root: Path) -> ListenConfig:
    """Load listener settings. Never creates or rewrites the config file."""
    path = _factory_config_path(project_root)
    if not path.is_file():
        return ListenConfig()

    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise FactoryConfigError(str(exc)) from exc

    if not isinstance(document, dict):
        raise FactoryConfigError("config root must be an object")

    if document.get("version") != 1:
        raise FactoryConfigError("version must be 1")

    listen_raw = document.get("listen")
    if listen_raw is None:
        return ListenConfig()

    return _parse_listen(listen_raw)