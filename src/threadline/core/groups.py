"""Groups commits by calendar day for the Timeline view."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .models import Commit


@dataclass(slots=True)
class DayGroup:
    day: date
    commits: list[Commit] = field(default_factory=list)   # newest first

    @property
    def authors(self) -> list[str]:
        seen: dict[str, None] = {}
        for c in self.commits:
            seen.setdefault(c.author, None)
        return list(seen)

    @property
    def merges(self) -> int:
        return sum(1 for c in self.commits if c.is_merge)

    @property
    def description(self) -> str:
        subjects = [c.subject for c in self.commits[:2]]
        extra = len(self.commits) - len(subjects)
        text = " · ".join(subjects)
        return f"{text} (+{extra})" if extra > 0 else text


def group_by_day(commits: list[Commit]) -> list[DayGroup]:
    """Newest day first; commits inside a day keep the order they came in."""
    groups: dict[date, DayGroup] = {}
    for c in sorted(commits, key=lambda c: c.date, reverse=True):
        groups.setdefault(c.date.date(), DayGroup(c.date.date())).commits.append(c)
    return list(groups.values())
