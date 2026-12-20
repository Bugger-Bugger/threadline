"""History of the GitHub repositories you opened or linked, public and private (~/.threadline/github_history.json).

Only names and descriptions are kept - never the token, never any file content. Because the names of private
repositories are in there, the file is readable by the current user only, and the history can be cleared.
No UI in here.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict
from pathlib import Path

from .github import RemoteRepo

MAX_HISTORY = 20
# `can_push` is deliberately not saved: permissions change, so they are asked from GitHub again every time.
_SAVED = ("full_name", "description", "private", "default_branch", "clone_url", "html_url",
          "updated_at", "fork", "archived")


def _file() -> Path:
    home = Path(os.environ.get("THREADLINE_HOME", Path.home() / ".threadline"))
    return home / "github_history.json"


def _text(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _from_dict(d: object) -> RemoteRepo | None:
    if not isinstance(d, dict):
        return None
    full = _text(d.get("full_name")).strip()
    owner, _, name = full.partition("/")
    if not owner or not name or "/" in name:
        return None
    return RemoteRepo(
        full_name=full,
        description=_text(d.get("description")) or None,
        private=bool(d.get("private")),
        default_branch=_text(d.get("default_branch")) or "main",
        clone_url=_text(d.get("clone_url")) or f"https://github.com/{full}.git",
        html_url=_text(d.get("html_url")) or f"https://github.com/{full}",
        updated_at=_text(d.get("updated_at")),
        fork=bool(d.get("fork")), archived=bool(d.get("archived")))


def load_history() -> list[RemoteRepo]:
    """Most recently used first. A missing or damaged file is simply an empty history."""
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    result: list[RemoteRepo] = []
    seen: set[str] = set()
    for item in data:
        repo = _from_dict(item)
        if repo and repo.full_name.lower() not in seen:
            seen.add(repo.full_name.lower())
            result.append(repo)
    return result[:MAX_HISTORY]


def _save(items: list[RemoteRepo]) -> None:
    f = _file()
    try:
        if not items:
            f.unlink(missing_ok=True)                      # nothing to remember = no file left behind
            return
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps([{k: v for k, v in asdict(r).items() if k in _SAVED} for r in items],
                                ensure_ascii=False, indent=1), encoding="utf-8")
        try:
            f.chmod(0o600)                                 # no-op on Windows, where the profile is private
        except OSError:
            pass
    except OSError:
        pass                                               # remembering is a convenience, never a reason to fail


def add_history(repo: RemoteRepo) -> list[RemoteRepo]:
    """Put `repo` first (moving it up if it is already there). Returns the new history."""
    items = [repo, *[r for r in load_history() if r.full_name.lower() != repo.full_name.lower()]][:MAX_HISTORY]
    _save(items)
    return items


def remove_history(full_name: str) -> list[RemoteRepo]:
    items = [r for r in load_history() if r.full_name.lower() != full_name.lower()]
    _save(items)
    return items


def clear_history() -> list[RemoteRepo]:
    """Forget everything. Returns the (empty) history."""
    _save([])
    return []
