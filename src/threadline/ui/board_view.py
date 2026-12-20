"""Blocks view: one block per day, colored curves down to commit blocks, 'Tree N' under each."""
from __future__ import annotations

from typing import Callable

import flet as ft
import flet.canvas as cv

from ..core import Commit, DayGroup, GraphRow
from . import theme as t

CARD_W, CARD_H = 260, 112
BLOCK_W, BLOCK_H = 150, 78
GAP = 16
V_GAP = 56
LABEL_H = 34
MAX_PER_DAY = 6


def _txt(value: str, **kw) -> ft.Text:
    kw.setdefault("color", t.TEXT)
    return ft.Text(value, **kw)


class BoardView:
    def __init__(self, on_select: Callable[[Commit], None]):
        self.on_select = on_select
        self.view = ft.ListView(expand=True, spacing=22, padding=12)
        self.blocks: dict[str, ft.Container] = {}  # hash -> block, for selection highlight
        self.expanded: set = set()
        self._groups: list[DayGroup] = []
        self._lanes: dict[str, int] = {}
        self._stats: dict[str, tuple[int, int, int]] = {}
        self._selected: str | None = None

    # ---------------------------------------------------------------- public
    def render(self, groups: list[DayGroup], rows: list[GraphRow],
               stats: dict[str, tuple[int, int, int]], selected: str | None = None):
        self._groups = groups
        self._lanes = {r.commit.hash: r.lane for r in rows}
        self._stats = stats
        self._selected = selected
        self.blocks.clear()
        self.view.controls = [self._group(g) for g in groups]

    def mark(self, new_hash: str):
        old = self._selected
        self._selected = new_hash
        for h in (old, new_hash):
            box = self.blocks.get(h) if h else None
            if box is not None:
                box.bgcolor = t.SELECT_BG if h == new_hash else t.PANEL
                try:
                    box.update()
                except RuntimeError:      # board is not on screen (List mode); synced on switch
                    pass

    # --------------------------------------------------------------- building
    def _group(self, g: DayGroup) -> ft.Control:
        limit = None if g.day in self.expanded else MAX_PER_DAY
        shown = g.commits if limit is None else g.commits[:limit]
        hidden = len(g.commits) - len(shown)
        n = len(shown) + (1 if hidden else 0)
        width = max(CARD_W, n * BLOCK_W + (n - 1) * GAP)
        height = CARD_H + V_GAP + BLOCK_H + LABEL_H
        card_x = (width - CARD_W) / 2
        shapes: list[cv.Shape] = []
        controls: list[ft.Control] = []

        for i, c in enumerate(shown):
            x = i * (BLOCK_W + GAP)
            lane = self._lanes.get(c.hash, 0)
            color = t.lane_color(lane)
            controls.extend(self._commit_block(c, x, CARD_H + V_GAP, color, lane))
            shapes.append(self._curve(width / 2, CARD_H, x + BLOCK_W / 2, CARD_H + V_GAP, color))
        if hidden:
            x = len(shown) * (BLOCK_W + GAP)
            controls.append(ft.Container(
                left=x, top=CARD_H + V_GAP, width=BLOCK_W, height=BLOCK_H, border_radius=10,
                border=ft.Border.all(1, t.BORDER), alignment=ft.Alignment.CENTER, ink=True,
                on_click=lambda e, d=g.day: self._expand(d),
                content=_txt(f"+{hidden} more", size=13, color=t.MUTED)))
            shapes.append(self._curve(width / 2, CARD_H, x + BLOCK_W / 2, CARD_H + V_GAP, t.MUTED))

        canvas = cv.Canvas(shapes=shapes, width=width, height=height, left=0, top=0)
        stack = ft.Stack(width=width, height=height, controls=[canvas, self._card(g, card_x), *controls])
        return ft.Row(scroll=ft.ScrollMode.AUTO, controls=[stack])

    def _expand(self, day):
        self.expanded.add(day)
        self._rebuild()

    def _rebuild(self):
        self.blocks.clear()
        self.view.controls = [self._group(g) for g in self._groups]
        try:
            self.view.update()
        except RuntimeError:
            pass

    @staticmethod
    def _curve(x1, y1, x2, y2, color) -> cv.Path:
        mid = (y1 + y2) / 2
        return cv.Path(
            elements=[cv.Path.MoveTo(x1, y1), cv.Path.CubicTo(x1, mid, x2, mid, x2, y2)],
            paint=ft.Paint(color=color, stroke_width=2.5, style=ft.PaintingStyle.STROKE))

    def _card(self, g: DayGroup, x: float) -> ft.Control:
        files = ins = dels = 0
        for c in g.commits:
            f, i, d = self._stats.get(c.hash, (0, 0, 0))
            files, ins, dels = files + f, ins + i, dels + d
        merges = f" · {g.merges} merge" + ("s" if g.merges > 1 else "") if g.merges else ""
        return ft.Container(
            left=x, top=0, width=CARD_W, height=CARD_H, padding=ft.Padding.symmetric(horizontal=14, vertical=8),
            bgcolor=t.PANEL, border=ft.Border.all(1.5, t.ACCENT), border_radius=22,
            content=ft.Column(spacing=4, alignment=ft.MainAxisAlignment.SPACE_BETWEEN, controls=[
                _txt(g.day.strftime("%d %B %Y"), size=14, weight=ft.FontWeight.W_800, color=t.ACCENT),
                ft.Divider(height=1, color=t.BORDER),
                _txt(g.description, size=12, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
                ft.Divider(height=1, color=t.BORDER),
                ft.Row(spacing=8, controls=[
                    _txt(f"{len(g.commits)} commits{merges}", size=11, color=t.MUTED),
                    _txt(f"+{ins}", size=11, color=t.ADD_FG), _txt(f"−{dels}", size=11, color=t.DEL_FG),
                ]),
            ]))

    def _commit_block(self, c: Commit, x: float, y: float, color: str, lane: int) -> list[ft.Control]:
        branches = [r.replace("HEAD -> ", "") for r in c.refs
                    if not r.startswith(("tag:", "origin/")) and r != "HEAD"]
        tree = f"Tree {lane + 1}" + (f" · {branches[0]}" if branches else "")
        box = ft.Container(
            left=x, top=y, width=BLOCK_W, height=BLOCK_H, padding=8, ink=True, border_radius=22 if c.is_merge else 12,
            bgcolor=t.SELECT_BG if c.hash == self._selected else t.PANEL,
            border=ft.Border.all(2, color),
            on_click=lambda e, c=c: self.on_select(c),
            content=ft.Column(spacing=2, alignment=ft.MainAxisAlignment.CENTER, controls=[
                _txt(c.subject, size=12, weight=ft.FontWeight.W_600, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
                ft.Row(spacing=6, controls=[
                    _txt(c.short, size=11, color=color, font_family=t.MONO),
                    _txt(c.date.strftime("%H:%M"), size=11, color=t.MUTED),
                ]),
                _txt(c.author, size=10, color=t.MUTED, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
            ]))
        self.blocks[c.hash] = box
        label = ft.Container(
            left=x, top=y + BLOCK_H + 6, width=BLOCK_W, alignment=ft.Alignment.TOP_CENTER,
            content=_txt(tree, size=12, color=color, weight=ft.FontWeight.W_600, no_wrap=True,
                         overflow=ft.TextOverflow.ELLIPSIS))
        return [box, label]
