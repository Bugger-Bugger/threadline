"""Remembers recently opened repositories (~/.threadline/recent.json)."""
from __future__ import annotations

import json
import os
from pathlib import Path

MAX_RECENT = 8


def _file() -> Path:
    home = Path(os.environ.get("THREADLINE_HOME", Path.home() / ".threadline"))
    return home / "recent.json"


def load_recent() -> list[str]:
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
        return [p for p in data if isinstance(p, str) and Path(p).is_dir()][:MAX_RECENT]
    except (OSError, ValueError):
        return []


def add_recent(path: str | Path) -> None:
    items = [str(path)] + [p for p in load_recent() if p != str(path)]
    try:
        f = _file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(items[:MAX_RECENT]), encoding="utf-8")
    except OSError:
        pass  # remembering is a convenience, never a reason to fail


def _targets_file() -> Path:
    return _file().with_name("push_branches.json")


def _targets() -> dict[str, str]:
    try:
        data = json.loads(_targets_file().read_text(encoding="utf-8"))
        return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}
    except (OSError, ValueError, AttributeError):
        return {}


def load_push_branch(project: str | Path) -> str:
    """The GitHub branch this project was last pushed to by choice ('' = same name as the current branch)."""
    return _targets().get(str(project), "")


def save_push_branch(project: str | Path, branch: str) -> None:
    items = _targets()
    if branch:
        items[str(project)] = branch
    else:
        items.pop(str(project), None)
    try:
        f = _targets_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(items), encoding="utf-8")
    except OSError:
        pass


def clear_recent() -> None:
    try:
        _file().unlink(missing_ok=True)
    except OSError:
        pass
