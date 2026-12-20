"""Tree view: the history as one connected tree, oldest commit at the top, time flowing down.

* The main line stays in the left column, branches fork off to the right, merges come back in.
* Solid lines are the tree itself (a commit and its first parent); dashed lines are merges.
* *Simplified* (default) folds long plain stretches into one box ("12 commits"); click a box to
  open it. Switch it off to see every commit.

All geometry comes from `core.commit_tree`; this file only draws it.
"""
from __future__ import annotations

from typing import Callable

import flet as ft
import flet.canvas as cv

from ..core import Commit, CommitTree, TreeEdge, TreeNode, layout_commit_tree
from . import theme as t
from .zoom_pane import ZoomPane

ARROW = 6        # half-width of an arrow head


def _txt(value: str, **kw) -> ft.Text:
    kw.setdefault("color", t.TEXT)
    return ft.Text(value, **kw)


def _paint(color: str, width: float, dashed: bool = False) -> ft.Paint:
    kw = {"stroke_dash_pattern": [6, 5]} if dashed else {}
    return ft.Paint(color=color, stroke_width=width, style=ft.PaintingStyle.STROKE, **kw)


def _curve(x1: float, y1: float, x2: float, y2: float, color: str, width: float,
           dashed: bool = False) -> cv.Path:
    mid = (y1 + y2) / 2
    return cv.Path(elements=[cv.Path.MoveTo(x1, y1), cv.Path.CubicTo(x1, mid, x2, mid, x2, y2)],
                   paint=_paint(color, width, dashed))


def _arrow(x: float, y: float, color: str, width: float) -> list[cv.Shape]:
    """A small ▽ pointing down at (x, y): shows which way time flows."""
    paint = _paint(color, width)
    return [cv.Line(x - ARROW, y - 9, x, y, paint=paint), cv.Line(x + ARROW, y - 9, x, y, paint=paint)]


def edge_shapes(e: TreeEdge, gap: float) -> list[cv.Shape]:
    """Canvas shapes of one edge. `gap` is the empty band between two rows, where edges bend."""
    color = t.lane_color(e.col)
    if e.kind == "far":                                  # rare: merging from the middle of a branch
        return [_curve(e.x1, e.y1, e.x2, e.y2, color, 1.6, dashed=True), *_arrow(e.x2, e.y2, color, 1.6)]
    solid = e.kind in ("continue", "fork")               # the tree itself; merges are drawn lighter
    width = 2.6 if solid else 1.8
    if e.kind == "continue" or e.x1 == e.x2:
        return [cv.Line(e.x1, e.y1, e.x2, e.y2, paint=_paint(color, width, not solid)),
                *_arrow(e.x2, e.y2, color, width)]
    if e.kind == "fork":          # bend right below the parent, then straight down the new column
        bend = min(e.y1 + gap, e.y2)
        shapes: list[cv.Shape] = [_curve(e.x1, e.y1, e.x2, bend, color, width)]
        if bend < e.y2:
            shapes.append(cv.Line(e.x2, bend, e.x2, e.y2, paint=_paint(color, width)))
    else:                         # merge: straight down the branch column, bend right above the merge commit
        bend = max(e.y2 - gap, e.y1)
        shapes = []
        if bend > e.y1:
            shapes.append(cv.Line(e.x1, e.y1, e.x1, bend, paint=_paint(color, width, True)))
        shapes.append(_curve(e.x1, bend, e.x2, e.y2, color, width, True))
    return shapes + _arrow(e.x2, e.y2, color, width)


class TreeView:
    def __init__(self, on_select: Callable[[Commit], None]):
        self.on_select = on_select
        self.nodes: dict[str, ft.Container] = {}        # node hash -> box, for the selection highlight
        self.layout: CommitTree | None = None
        self.simplify = True
        self.expanded: set[str] = set()                 # folded boxes the user opened
        self._commits: list[Commit] = []
        self._head: str | None = None
        self._selected: str | None = None
        self._owner: dict[str, str] = {}                # commit hash -> hash of the box showing it
        self.switch = ft.Switch(label="Simplified", value=True, on_change=self._toggle)
        self.pane = ZoomPane(extra=[self.switch])
        self.view = self.pane.view

    # ---------------------------------------------------------------- public
    def show(self, commits: list[Commit], head: str | None = None, selected: str | None = None) -> None:
        """Show a (new) history. Opened boxes are forgotten."""
        self._commits, self._head, self._selected = commits, head, selected
        self.expanded.clear()
        self._draw()

    def mark(self, new_hash: str) -> None:
        old_key = self._owner.get(self._selected, self._selected) if self._selected else None
        new_key = self._owner.get(new_hash, new_hash)
        self._selected = new_hash
        for key in {old_key, new_key} - {None}:
            box = self.nodes.get(key)
            if box is not None:        # a commit inside a folded box lights up that box
                box.bgcolor = t.SELECT_BG if key == new_key else self._base_bg(key)
                try:
                    box.update()
                except RuntimeError:   # tree is not on screen; synced when it is shown
                    pass

    # ------------------------------------------------------------------ state
    def _toggle(self, e) -> None:
        self.simplify = bool(e.control.value)
        self._redraw()

    def _open(self, key: str) -> None:
        self.expanded.add(key)
        self._redraw()

    def _redraw(self) -> None:
        self._draw()
        try:
            self.pane.viewer.update()
        except RuntimeError:
            pass

    def _base_bg(self, key: str) -> str:
        node = self.layout.nodes.get(key) if self.layout else None
        return t.PANEL_ALT if node is not None and node.run else t.PANEL

    # ---------------------------------------------------------------- drawing
    def _draw(self) -> None:
        self.nodes.clear()
        layout = self.layout = layout_commit_tree(self._commits, head=self._head, simplify=self.simplify,
                                                  expanded=self.expanded)
        self._owner = {c.hash: n.commit.hash for n in layout.nodes.values() for c in n.run}
        gap = layout.metrics.row_gap

        shapes: list[cv.Shape] = []
        for e in layout.edges:
            shapes += edge_shapes(e, gap)
        notes: list[ft.Control] = []
        boxes: list[ft.Control] = []
        for n in layout.nodes.values():
            boxes.append(self._run_box(n) if n.run else self._box(n))
            if n.is_root:
                is_oldest = n.commit.hash == layout.oldest
                notes.append(self._note("first commit" if is_oldest else "another root commit",
                                        n.rect.x, n.rect.y - 22, t.ACCENT if is_oldest else t.MUTED))
            if n.is_cut:           # history is longer than what was loaded
                shapes.append(cv.Line(n.rect.cx, n.rect.y - 20, n.rect.cx, n.rect.y,
                                      paint=_paint(t.MUTED, 1.6, dashed=True)))
                if n.row == 0:
                    notes.append(self._note("older commits are not loaded", n.rect.cx + 8, n.rect.y - 26, t.MUTED))

        canvas = cv.Canvas(shapes=shapes, width=layout.width, height=layout.height, left=0, top=0)
        self.pane.set_content(ft.Stack(width=layout.width, height=layout.height,
                                       controls=[canvas, *notes, *boxes]))

    @staticmethod
    def _note(text: str, x: float, y: float, color: str) -> ft.Control:
        return ft.Container(left=x, top=y, content=_txt(text, size=11, color=color))

    def _selected_bg(self, key: str, default: str) -> str:
        return t.SELECT_BG if self._owner.get(self._selected, self._selected) == key else default

    def _box(self, n: TreeNode) -> ft.Control:
        c, r = n.commit, n.rect
        color = t.lane_color(n.col)
        meta: list[ft.Control] = [
            _txt(c.short, size=11, color=color, font_family=t.MONO),
            _txt(c.date.strftime("%d %b %H:%M"), size=11, color=t.MUTED),
        ]
        ref = next((x.replace("HEAD -> ", "").replace("tag: ", "") for x in c.refs), None)
        if ref:
            meta.append(_txt(ref, size=11, color=t.ACCENT, weight=ft.FontWeight.W_600, no_wrap=True,
                             overflow=ft.TextOverflow.ELLIPSIS, expand=True))
        box = ft.Container(
            left=r.x, top=r.y, width=r.w, height=r.h, ink=True,
            padding=ft.Padding.symmetric(horizontal=10, vertical=6),
            border_radius=24 if c.is_merge else 12,
            bgcolor=self._selected_bg(c.hash, t.PANEL),
            border=ft.Border.all(3 if n.is_root else 2, color),
            on_click=lambda e, c=c: self.on_select(c),
            content=ft.Column(spacing=2, alignment=ft.MainAxisAlignment.CENTER, controls=[
                _txt(c.subject, size=12, weight=ft.FontWeight.W_600, max_lines=2,
                     overflow=ft.TextOverflow.ELLIPSIS),
                ft.Row(spacing=6, controls=meta),
            ]))
        self.nodes[c.hash] = box
        return box

    def _run_box(self, n: TreeNode) -> ft.Control:
        """A folded stretch of plain history; clicking it opens it."""
        c, r = n.commit, n.rect
        first, last = n.run[0], n.run[-1]
        span = f"{first.date.strftime('%d %b')} – {last.date.strftime('%d %b')}"
        authors = len({x.author for x in n.run})
        box = ft.Container(
            left=r.x, top=r.y, width=r.w, height=r.h, ink=True,
            padding=ft.Padding.symmetric(horizontal=10, vertical=6), border_radius=12,
            bgcolor=self._selected_bg(c.hash, t.PANEL_ALT),
            border=ft.Border.all(2, t.lane_color(n.col)),
            tooltip="Click to show these commits",
            on_click=lambda e, key=c.hash: self._open(key),
            content=ft.Column(spacing=2, alignment=ft.MainAxisAlignment.CENTER, controls=[
                ft.Row(spacing=6, controls=[
                    ft.Icon(ft.Icons.UNFOLD_MORE, size=16, color=t.MUTED),
                    _txt(f"{len(n.run)} commits", size=13, weight=ft.FontWeight.W_700),
                ]),
                _txt(span + (f" · {authors} authors" if authors > 1 else f" · {first.author}"),
                     size=11, color=t.MUTED, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
            ]))
        self.nodes[c.hash] = box
        return box
