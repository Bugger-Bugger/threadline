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


@dataclass(frozen=True, slots=True)
class RepoStatus:
    """Result of `git status`: what a "commit everything" or a push would do right now."""
    branch: str | None            # None while HEAD is detached
    upstream: str | None = None
    ahead: int = 0
    behind: int = 0
    staged: int = 0
    unstaged: int = 0
    untracked: int = 0
    conflicts: int = 0
    has_commits: bool = True
    operation: str | None = None  # "merge", "rebase", ... while one is unfinished

    @property
    def changes(self) -> int:
        """Files a "commit all" would take (untracked files included)."""
        return self.staged + self.unstaged + self.untracked + self.conflicts

    @property
    def is_clean(self) -> bool:
        return self.changes == 0

    @property
    def summary(self) -> str:
        if self.is_clean:
            return "Working tree clean"
        parts = [(self.staged, "staged"), (self.unstaged, "modified"), (self.untracked, "untracked"),
                 (self.conflicts, "conflicted")]
        return " · ".join(f"{n} {label}" for n, label in parts if n)


@dataclass(frozen=True, slots=True)
class RepoSnapshot:
    """Everything the GitHub tab needs to know about a working copy, read in one go (in a worker thread)."""
    status: RepoStatus
    remotes: dict
    commit_reason: str | None      # None = "commit all" would work
    push_reason: str | None        # git-side reason why a push to origin would not work, else None


@dataclass(frozen=True, slots=True)
class SyncState:
    """How the current branch stands against its GitHub counterpart (right after a fetch)."""
    branch: str | None                  # local branch
    target: str                         # branch on the remote the push goes to
    remote: str
    remote_exists: bool
    remote_sha: str | None = None
    ahead: int = 0                      # commits only we have
    behind: int = 0                     # commits only GitHub has
    unrelated: bool = False             # the two histories share no commit at all
    operation: str | None = None        # an unfinished merge / rebase / ...
    conflicts: tuple[str, ...] = ()
    tracked_changes: int = 0            # staged + modified files (untracked ones do not count)

    @property
    def kind(self) -> str:
        if self.operation:
            return "operation"
        if not self.remote_exists:
            return "missing"
        if self.unrelated:
            return "unrelated"
        if self.ahead and self.behind:
            return "diverged"
        if self.behind:
            return "behind"
        return "in_sync"


@dataclass(frozen=True, slots=True)
class FixOption:
    key: str                            # merge | rebase | force | update | continue | abort
    title: str
    detail: str
    recommended: bool = False
    risky: bool = False
