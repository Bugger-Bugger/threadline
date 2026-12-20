"""Commit Tree layout: the whole history as ONE connected graph, oldest commit at the top.

Pure geometry, no UI and no git calls.

* Every commit gets a **row** that follows real time: commits are taken oldest first (parents
  always before children) and a commit goes below its lowest parent. Two commits that do not depend
  on each other and follow one another in time share a row, side by side, so parallel work looks
  parallel and the tree stays short.
* Commits are cut into **chains** along first parents: a chain is one branch line. A parent is
  continued by exactly one of its children (the one on the mainline, else the longest branch);
  any other child starts a new chain: a *fork*.
* Chains are packed into **columns**; a column is reused once the branch that used it is over.
* **Simplified** mode folds every plain stretch of history (commits with one parent, one child
  and no branch/tag on them) into a single node, so what is left are the points that matter:
  roots, forks, merges and branch tips. A folded node keeps the hash of its newest commit.
* Edges are routed like in a git graph: a fork bends right below its parent, a merge runs down its
  own column and bends right above the merge commit. Rare edges that cannot be routed that way
  (merging a commit from the middle of another branch) are marked ``far`` and drawn as one curve.
"""
from __future__ import annotations

import heapq
from dataclasses import dataclass, field
from typing import Literal

from .models import Commit
from .tree_layout import Rect

EdgeKind = Literal["continue", "fork", "merge", "far"]


@dataclass(frozen=True, slots=True)
class CommitTreeMetrics:
    left: float = 48
    top: float = 64           # room for the "first commit" label above row 0
    node_w: float = 190
    node_h: float = 60
    col_gap: float = 30
    row_gap: float = 32       # empty band between two rows: this is where edges bend and arrows sit
    margin: float = 48

    @property
    def col_pitch(self) -> float:
        return self.node_w + self.col_gap

    @property
    def row_pitch(self) -> float:
        return self.node_h + self.row_gap


@dataclass(frozen=True, slots=True)
class TreeNode:
    commit: Commit
    rect: Rect
    row: int
    col: int
    is_root: bool             # has no parent at all: the very first commit of a line of history
    is_cut: bool              # its first parent exists but is not loaded (history was truncated)
    run: tuple[Commit, ...] = ()   # folded commits, oldest first (empty for a normal node)


@dataclass(frozen=True, slots=True)
class TreeEdge:
    child: str
    parent: str
    kind: EdgeKind
    col: int                  # column whose color the edge uses (the branch it belongs to)
    x1: float                 # start: bottom centre of the parent
    y1: float
    x2: float                 # end: top centre of the child
    y2: float


@dataclass(slots=True)
class CommitTree:
    metrics: CommitTreeMetrics
    width: float
    height: float
    columns: int
    nodes: dict[str, TreeNode] = field(default_factory=dict)
    edges: list[TreeEdge] = field(default_factory=list)
    oldest: str | None = None  # hash of the oldest root commit


MIN_RUN = 3                   # shorter stretches are not worth folding


def fold_runs(commits: list[Commit], expanded: frozenset[str] | set[str] = frozenset()
              ) -> tuple[list[Commit], dict[str, tuple[Commit, ...]]]:
    """Fold plain stretches of history. Returns (commits to lay out, folded node hash -> members).

    A node's key is the hash of the newest commit of its stretch; keys listed in `expanded` stay open.
    """
    by_hash = {c.hash: c for c in commits}
    kids = dict.fromkeys(by_hash, 0)
    for c in commits:
        for p in set(c.parents):
            if p in by_hash:
                kids[p] += 1

    def plain(c: Commit) -> bool:
        return len(c.parents) == 1 and c.parents[0] in by_hash and kids[c.hash] == 1 and not c.refs

    only_child = {c.parents[0]: c.hash for c in commits
                  if len(c.parents) == 1 and c.parents[0] in by_hash and kids[c.parents[0]] == 1}
    seen: set[str] = set()
    runs: list[list[Commit]] = []
    for c in commits:
        if c.hash in seen or not plain(c):
            continue
        top = c
        while plain(by_hash[top.parents[0]]) and top.parents[0] not in seen:
            top = by_hash[top.parents[0]]
        run, cur = [top], top
        seen.add(top.hash)
        while (nxt := only_child.get(cur.hash)) is not None and plain(by_hash[nxt]):
            cur = by_hash[nxt]
            run.append(cur)
            seen.add(cur.hash)
        runs.append(run)

    folded: dict[str, tuple[Commit, ...]] = {}
    replace: dict[str, Commit] = {}
    skip: set[str] = set()
    for run in runs:
        newest = run[-1]
        if len(run) < MIN_RUN or newest.hash in expanded:
            continue
        folded[newest.hash] = tuple(run)
        skip.update(x.hash for x in run[:-1])
        replace[newest.hash] = Commit(
            hash=newest.hash, parents=run[0].parents, author=newest.author, email=newest.email,
            date=newest.date, subject=f"{len(run)} commits")
    return [replace.get(c.hash, c) for c in commits if c.hash not in skip], folded


def layout_commit_tree(commits: list[Commit], head: str | None = None,
                       m: CommitTreeMetrics | None = None, simplify: bool = False,
                       expanded: frozenset[str] | set[str] = frozenset()) -> CommitTree:
    """Lay out `commits` (any order). `head` is the commit that gets the leftmost column;
    when omitted the first commit of the list (git log lists the newest first) is used.
    With `simplify` plain stretches are folded (see `fold_runs`), except those in `expanded`."""
    m = m or CommitTreeMetrics()
    folded: dict[str, tuple[Commit, ...]] = {}
    if simplify:
        commits, folded = fold_runs(commits, expanded)
    by_hash = {c.hash: c for c in commits}
    if not by_hash:
        return CommitTree(m, m.left + m.node_w + m.margin, m.top + m.margin, 0)

    # parents that were actually loaded; first parent kept separately (it defines branch lines)
    parents = {h: list(dict.fromkeys(p for p in c.parents if p in by_hash)) for h, c in by_hash.items()}
    fp = {h: (c.parents[0] if c.parents and c.parents[0] in by_hash else None) for h, c in by_hash.items()}
    children: dict[str, list[str]] = {h: [] for h in by_hash}
    for h, ps in parents.items():
        for p in ps:
            children[p].append(h)

    # ------------- order: oldest first, but a parent is always placed before its children
    indegree = {h: len(ps) for h, ps in parents.items()}
    ready = [(by_hash[h].date, h) for h, n in indegree.items() if n == 0]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        _, h = heapq.heappop(ready)
        order.append(h)
        for ch in children[h]:
            indegree[ch] -= 1
            if indegree[ch] == 0:
                heapq.heappush(ready, (by_hash[ch].date, ch))
    if len(order) != len(by_hash):                       # cannot happen in a real git DAG
        placed = set(order)
        order += [h for h in by_hash if h not in placed]

    # --------------------------------------------------------------- rows
    row: dict[str, int] = {}
    previous_row = 0                                     # rows never go back up
    for h in order:
        row[h] = max(previous_row, 1 + max((row[p] for p in parents[h]), default=-1))
        previous_row = row[h]

    # ------------------------------------------------- branch lines (chains)
    depth = dict.fromkeys(by_hash, 1)                    # length of the longest first-parent line above
    for h in reversed(order):
        if fp[h] is not None:
            depth[fp[h]] = max(depth[fp[h]], depth[h] + 1)

    start = head if head in by_hash else commits[0].hash
    mainline: set[str] = set()
    cur: str | None = start
    while cur is not None and cur not in mainline:
        mainline.add(cur)
        cur = fp[cur]

    continues: dict[str, str] = {}                       # parent -> the child that continues its line
    for p in order:
        candidates = [c for c in children[p] if fp[c] == p]
        if candidates:
            continues[p] = max(candidates, key=lambda c: (c in mainline, depth[c], by_hash[c].date, c))

    chain_of: dict[str, int] = {}
    chains: list[list[str]] = []
    for h in order:
        p = fp[h]
        if p is not None and continues.get(p) == h:
            cid = chain_of[p]
        else:
            cid = len(chains)
            chains.append([])
        chain_of[h] = cid
        chains[cid].append(h)

    # ------------------------------------------------------- edge kinds
    kinds: dict[tuple[str, str], EdgeKind] = {}
    start_row: list[int] = []
    end_row: list[int] = []
    for nodes in chains:
        first, last = nodes[0], nodes[-1]
        start_row.append(row[fp[first]] + 1 if fp[first] is not None else row[first])
        end_row.append(row[last])
    for c in order:
        for p in parents[c]:
            if chain_of[p] == chain_of[c]:
                kinds[(c, p)] = "continue" if fp[c] == p else "far"
            elif fp[c] == p:
                kinds[(c, p)] = "fork"
            elif chains[chain_of[p]][-1] == p:           # tip of another branch merged into c
                kinds[(c, p)] = "merge"
                end_row[chain_of[p]] = max(end_row[chain_of[p]], row[c] - 1)
            else:
                kinds[(c, p)] = "far"

    # ------------------------------------------------------ columns
    main_chain = chain_of[start]
    col_of_chain: dict[int, int] = {}
    col_end: list[int] = []                              # last row each column is reserved until
    for cid in sorted(range(len(chains)), key=lambda i: (start_row[i], i != main_chain, i)):
        fork_parent = fp[chains[cid][0]]
        preferred = col_of_chain[chain_of[fork_parent]] if fork_parent is not None else 0
        free = [k for k, end in enumerate(col_end) if end < start_row[cid]]
        if free:
            col = min(free, key=lambda k: (abs(k - preferred), k))
        else:
            col = len(col_end)
            col_end.append(-1)
        col_end[col] = end_row[cid]
        col_of_chain[cid] = col

    # --------------------------------------------------------- geometry
    nodes: dict[str, TreeNode] = {}
    for h in order:
        c = by_hash[h]
        col = col_of_chain[chain_of[h]]
        rect = Rect(m.left + col * m.col_pitch, m.top + row[h] * m.row_pitch, m.node_w, m.node_h)
        nodes[h] = TreeNode(c, rect, row[h], col,
                            is_root=not c.parents,
                            is_cut=bool(c.parents) and c.parents[0] not in by_hash,
                            run=folded.get(h, ()))

    edges: list[TreeEdge] = []
    for c in order:
        for p in parents[c]:
            kind = kinds[(c, p)]
            a, b = nodes[p].rect, nodes[c].rect
            color_col = nodes[c].col if kind in ("fork", "continue") else nodes[p].col
            edges.append(TreeEdge(c, p, kind, color_col, a.cx, a.bottom, b.cx, b.y))

    roots = [h for h in order if not by_hash[h].parents] or [h for h in order if row[h] == 0]
    oldest = min(roots, key=lambda h: (by_hash[h].date, h))
    columns = len(col_end)
    max_row = max(row.values())
    width = m.left + columns * m.col_pitch - m.col_gap + m.margin
    height = m.top + (max_row + 1) * m.row_pitch - m.row_gap + m.margin
    return CommitTree(m, width, height, columns, nodes, edges, oldest)
