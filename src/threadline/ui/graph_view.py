"""Draws one cell of the Branch Tree (the graph column of a commit row)."""
from __future__ import annotations

import flet as ft
import flet.canvas as cv

from ..core import GraphRow
from . import theme as t


def _x(lane: int) -> float:
    return lane * t.LANE_WIDTH + t.LANE_WIDTH / 2


def graph_cell(row: GraphRow, lane_count: int) -> cv.Canvas:
    h = t.ROW_HEIGHT
    cy = h / 2
    nx = _x(row.lane)
    shapes: list[cv.Shape] = []

    def line(x1, y1, x2, y2, lane):
        shapes.append(cv.Line(x1, y1, x2, y2, paint=ft.Paint(
            color=t.lane_color(lane), stroke_width=2, style=ft.PaintingStyle.STROKE)))

    for lane in row.through:
        line(_x(lane), 0, _x(lane), h, lane)
    for lane in row.incoming:
        line(_x(lane), 0, nx, cy, lane)
    for lane in row.outgoing:
        line(nx, cy, _x(lane), h, lane)

    color = t.lane_color(row.lane)
    shapes.append(cv.Circle(nx, cy, 6, paint=ft.Paint(color=t.BG, style=ft.PaintingStyle.FILL)))
    if row.commit.is_merge:   # merges are drawn as a ring
        shapes.append(cv.Circle(nx, cy, 5, paint=ft.Paint(
            color=color, stroke_width=2, style=ft.PaintingStyle.STROKE)))
    else:
        shapes.append(cv.Circle(nx, cy, 4.5, paint=ft.Paint(color=color, style=ft.PaintingStyle.FILL)))
    return cv.Canvas(shapes=shapes, width=max(lane_count, 1) * t.LANE_WIDTH + 4, height=h)
