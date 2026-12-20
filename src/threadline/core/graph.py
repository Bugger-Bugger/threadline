"""Branch Tree layout: assigns every commit a lane and describes the lines to draw.

Rows come in topological order (children first). For each row we return what to
draw in that row's cell:

* `through`  – lanes whose line just passes straight through the row
* `incoming` – lanes that arrive at the node from above (children / merge-ins)
* `outgoing` – lanes that leave the node towards the bottom (parents)
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .models import Commit


@dataclass(slots=True)
class GraphRow:
    commit: Commit
    lane: int
    through: list[int] = field(default_factory=list)
    incoming: list[int] = field(default_factory=list)
    outgoing: list[int] = field(default_factory=list)


def layout_graph(commits: list[Commit]) -> tuple[list[GraphRow], int]:
    """Return (rows, lane_count)."""
    lanes: list[str | None] = []   # lanes[i] = hash that lane i is waiting for
    rows: list[GraphRow] = []
    max_lanes = 1

    def free_slot() -> int:
        for i, h in enumerate(lanes):
            if h is None:
                return i
        lanes.append(None)
        return len(lanes) - 1

    for c in commits:
        waiting = [i for i, h in enumerate(lanes) if h == c.hash]
        if waiting:
            lane = waiting[0]
        else:                       # a branch tip nobody points at yet
            lane = free_slot()
        row = GraphRow(commit=c, lane=lane)
        row.incoming = waiting[:]
        row.through = [i for i, h in enumerate(lanes) if h is not None and h != c.hash]
        for i in waiting:
            lanes[i] = None

        for n, parent in enumerate(c.parents):
            if parent in lanes:                 # parent already has a lane: join it
                target = lanes.index(parent)
            elif n == 0:                        # first parent continues our lane
                target = lane
                lanes[target] = parent
            else:                               # extra parent of a merge: new lane
                target = free_slot()
                lanes[target] = parent
            if target not in row.outgoing:
                row.outgoing.append(target)

        while lanes and lanes[-1] is None:
            lanes.pop()
        used = [lane, *row.outgoing, *row.through, *row.incoming]
        max_lanes = max(max_lanes, max(used) + 1)
        rows.append(row)
    return rows, max_lanes
