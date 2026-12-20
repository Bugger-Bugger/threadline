"""Layout of the project tree for the Timeline view (pure geometry, no UI).

Newest day is at the top. A vertical *trunk* runs down the left edge; every day is a card
hanging off the trunk, and the commits made that day fan out below their card. Commits keep
their real Git ancestry through `links` (parent edges that cross from one day to another).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from math import ceil

from .groups import DayGroup
from .models import Commit


@dataclass(frozen=True, slots=True)
class Rect:
    x: float
    y: float
    w: float
    h: float

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2

    @property
    def right(self) -> float:
        return self.x + self.w

    @property
    def bottom(self) -> float:
        return self.y + self.h


@dataclass(frozen=True, slots=True)
class TreeMetrics:
    trunk_x: float = 28
    left: float = 76          # where the widest branch may start
    top: float = 24
    card_w: float = 260
    card_h: float = 104
    block_w: float = 150
    block_h: float = 78
    gap: float = 16           # between blocks in a row
    row_gap: float = 30       # between rows of one day
    v_gap: float = 52         # card -> first row of commits
    day_gap: float = 60       # between days
    cols: int = 6             # commits per row before wrapping
    margin: float = 48


@dataclass(slots=True)
class DayNode:
    group: DayGroup
    card: Rect
    blocks: list[tuple[Commit, Rect]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Link:
    child: str
    parent: str
    is_merge: bool            # an extra parent (second, third…) of a merge commit


@dataclass(slots=True)
class TreeLayout:
    metrics: TreeMetrics
    width: float
    height: float
    days: list[DayNode]
    links: list[Link]
    blocks: dict[str, Rect]


def layout_tree(groups: list[DayGroup], m: TreeMetrics | None = None) -> TreeLayout:
    m = m or TreeMetrics()
    days: list[DayNode] = []
    blocks: dict[str, Rect] = {}
    day_of: dict[str, int] = {}
    y = m.top
    width = m.left + m.card_w + m.margin

    for i, g in enumerate(groups):
        n = len(g.commits)
        per_row = max(1, min(n, m.cols))
        row_w = per_row * m.block_w + (per_row - 1) * m.gap
        # card sits centered above its row of commits, so wide days branch out symmetrically
        card_x = m.left + max(0.0, (row_w - m.card_w) / 2)
        card = Rect(card_x, y, m.card_w, m.card_h)
        node = DayNode(g, card)
        y_blocks = card.bottom + m.v_gap
        rows = ceil(n / m.cols) if n else 0
        for k, c in enumerate(g.commits):
            r, col = divmod(k, m.cols)
            rect = Rect(m.left + col * (m.block_w + m.gap), y_blocks + r * (m.block_h + m.row_gap),
                        m.block_w, m.block_h)
            node.blocks.append((c, rect))
            blocks[c.hash] = rect
            day_of[c.hash] = i
        end = y_blocks + rows * m.block_h + max(0, rows - 1) * m.row_gap if rows else card.bottom
        width = max(width, m.left + row_w + m.margin, card.right + m.margin)
        days.append(node)
        y = end + m.day_gap

    links = [
        Link(c.hash, p, idx > 0)
        for node in days for c, _ in node.blocks
        for idx, p in enumerate(c.parents)
        if p in day_of and day_of[p] != day_of[c.hash]
    ]
    height = (y - m.day_gap if days else m.top) + m.margin
    return TreeLayout(m, width, height, days, links, blocks)
