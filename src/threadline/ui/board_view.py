"""Timeline view: the whole project by day as one big tree you can zoom and drag with the mouse.

Trunk on the left → one card per day (date, description, extra info) → colored curves down to
the commits made that day. Dashed lines show real Git parents across days (merges included).
"""
from __future__ import annotations

from typing import Callable

import flet as ft
import flet.canvas as cv

from ..core import Commit, DayNode, GraphRow, TreeLayout, group_by_day, layout_tree
from ..core.groups import DayGroup
from . import theme as t

MIN_SCALE, MAX_SCALE = 0.08, 2.5


def _txt(value: str, **kw) -> ft.Text:
    kw.setdefault("color", t.TEXT)
    return ft.Text(value, **kw)


def _paint(color: str, width: float, dashed: bool = False) -> ft.Paint:
    kw = {"stroke_dash_pattern": [6, 5]} if dashed else {}
    return ft.Paint(color=color, stroke_width=width, style=ft.PaintingStyle.STROKE, **kw)


class BoardView:
    def __init__(self, on_select: Callable[[Commit], None]):
        self.on_select = on_select
        self.blocks: dict[str, ft.Container] = {}      # hash -> block, for selection highlight
        self._lanes: dict[str, int] = {}
        self._stats: dict[str, tuple[int, int, int]] = {}
        self._selected: str | None = None
        self.layout: TreeLayout | None = None

        self.viewer = ft.InteractiveViewer(
            content=ft.Container(), constrained=False, expand=True,
            min_scale=MIN_SCALE, max_scale=MAX_SCALE, boundary_margin=ft.Margin.all(600),
            pan_enabled=True, scale_enabled=True,
        )
        toolbar = ft.Container(
            right=10, top=10, bgcolor=t.PANEL, border=ft.Border.all(1, t.BORDER), border_radius=10,
            padding=ft.Padding.symmetric(horizontal=6, vertical=2),
            content=ft.Row(spacing=0, controls=[
                _txt("scroll = zoom · drag = move", size=11, color=t.MUTED),
                ft.IconButton(ft.Icons.ZOOM_OUT, icon_size=20, tooltip="Zoom out", on_click=lambda e: self.zoom(0.8)),
                ft.IconButton(ft.Icons.ZOOM_IN, icon_size=20, tooltip="Zoom in", on_click=lambda e: self.zoom(1.25)),
                ft.IconButton(ft.Icons.CENTER_FOCUS_STRONG, icon_size=20, tooltip="Reset view",
                              on_click=lambda e: self.reset()),
            ]))
        self.view = ft.Stack(expand=True, controls=[self.viewer, toolbar])

    # ------------------------------------------------------------ zoom / pan
    async def zoom(self, factor: float):
        try:
            await self.viewer.zoom(factor)
        except RuntimeError:
            pass

    async def reset(self):
        try:
            await self.viewer.reset()
        except RuntimeError:
            pass

    # ---------------------------------------------------------------- public
    def render(self, groups: list[DayGroup], rows: list[GraphRow],
               stats: dict[str, tuple[int, int, int]], selected: str | None = None):
        self._lanes = {r.commit.hash: r.lane for r in rows}
        self._stats = stats
        self._selected = selected
        self.blocks.clear()
        layout = self.layout = layout_tree(groups)
        m = layout.metrics

        shapes: list[cv.Shape] = []
        cards: list[ft.Control] = []
        blocks: list[ft.Control] = []

        # trunk with a node and a branch to every day card
        if layout.days:
            shapes.append(cv.Line(m.trunk_x, layout.days[0].card.cy, m.trunk_x, layout.days[-1].card.cy,
                                  paint=_paint(t.ACCENT, 3.5)))
        for day in layout.days:
            cy = day.card.cy
            shapes.append(cv.Line(m.trunk_x, cy, day.card.x, cy, paint=_paint(t.ACCENT, 2.5)))
            shapes.append(cv.Circle(m.trunk_x, cy, 7, paint=ft.Paint(color=t.ACCENT, style=ft.PaintingStyle.FILL)))
            shapes.append(cv.Circle(m.trunk_x, cy, 3, paint=ft.Paint(color=t.BG, style=ft.PaintingStyle.FILL)))
            cards.append(self._card(day))
            for c, rect in day.blocks:
                color = t.lane_color(self._lanes.get(c.hash, 0))
                shapes.append(self._curve(day.card.cx, day.card.bottom, rect.cx, rect.y, color, 2.5))
                blocks.append(self._commit_block(c, rect, color))

        # real Git ancestry between days (dashed, thin)
        for link in layout.links:
            a, b = layout.blocks[link.child], layout.blocks[link.parent]
            color = "#d2a8ff" if link.is_merge else t.MUTED
            shapes.append(self._curve(a.cx, a.bottom, b.cx, b.y, color, 1.6, dashed=True))

        canvas = cv.Canvas(shapes=shapes, width=layout.width, height=layout.height, left=0, top=0)
        self.viewer.content = ft.Stack(width=layout.width, height=layout.height,
                                       controls=[canvas, *cards, *blocks])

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
    @staticmethod
    def _curve(x1, y1, x2, y2, color, width, dashed=False) -> cv.Path:
        mid = (y1 + y2) / 2
        return cv.Path(elements=[cv.Path.MoveTo(x1, y1), cv.Path.CubicTo(x1, mid, x2, mid, x2, y2)],
                       paint=_paint(color, width, dashed))

    def _card(self, day: DayNode) -> ft.Control:
        g = day.group
        files = ins = dels = 0
        for c in g.commits:
            f, i, d = self._stats.get(c.hash, (0, 0, 0))
            files, ins, dels = files + f, ins + i, dels + d
        merges = f" · {g.merges} merge" + ("s" if g.merges > 1 else "") if g.merges else ""
        r = day.card
        return ft.Container(
            left=r.x, top=r.y, width=r.w, height=r.h, padding=ft.Padding.symmetric(horizontal=14, vertical=8),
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

    def _commit_block(self, c: Commit, r, color: str) -> ft.Control:
        box = ft.Container(
            left=r.x, top=r.y, width=r.w, height=r.h, padding=8, ink=True,
            border_radius=22 if c.is_merge else 12,
            bgcolor=t.SELECT_BG if c.hash == self._selected else t.PANEL,
            border=ft.Border.all(2, color), on_click=lambda e, c=c: self.on_select(c),
            content=ft.Column(spacing=2, alignment=ft.MainAxisAlignment.CENTER, controls=[
                _txt(c.subject, size=12, weight=ft.FontWeight.W_600, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
                ft.Row(spacing=6, controls=[
                    _txt(c.short, size=11, color=color, font_family=t.MONO),
                    _txt(c.date.strftime("%H:%M"), size=11, color=t.MUTED),
                ]),
                _txt(c.author, size=10, color=t.MUTED, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
            ]))
        self.blocks[c.hash] = box
        return box
