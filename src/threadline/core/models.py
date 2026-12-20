"""Plain data models. No UI and no git calls in here."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

LineKind = Literal["add", "del", "ctx"]


@dataclass(frozen=True, slots=True)
class Commit:
    hash: str
    parents: tuple[str, ...]
    author: str
    email: str
    date: datetime
    subject: str
    refs: tuple[str, ...] = ()

    @property
    def short(self) -> str:
        return self.hash[:7]

    @property
    def is_merge(self) -> bool:
        return len(self.parents) > 1


@dataclass(frozen=True, slots=True)
class Branch:
    name: str
    head: str
    is_current: bool = False
    is_remote: bool = False


@dataclass(frozen=True, slots=True)
class DiffLine:
    kind: LineKind
    text: str
    old_no: int | None = None
    new_no: int | None = None


@dataclass(slots=True)
class Hunk:
    header: str
    lines: list[DiffLine] = field(default_factory=list)


@dataclass(slots=True)
class FileDiff:
    path: str
    old_path: str | None = None
    status: str = "M"  # A added, D deleted, M modified, R renamed
    binary: bool = False
    hunks: list[Hunk] = field(default_factory=list)

    @property
    def additions(self) -> int:
        return sum(1 for h in self.hunks for l in h.lines if l.kind == "add")

    @property
    def deletions(self) -> int:
        return sum(1 for h in self.hunks for l in h.lines if l.kind == "del")
