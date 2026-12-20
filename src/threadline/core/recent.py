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


def clear_recent() -> None:
    try:
        _file().unlink(missing_ok=True)
    except OSError:
        pass
