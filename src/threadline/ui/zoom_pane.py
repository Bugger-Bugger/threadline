"""A pannable, zoomable canvas with a small zoom toolbar (shared by big graph-like views)."""
from __future__ import annotations

import flet as ft

from . import theme as t

MIN_SCALE, MAX_SCALE = 0.08, 2.5


class ZoomPane:
    def __init__(self, extra: list[ft.Control] | None = None):
        self.viewer = ft.InteractiveViewer(
            content=ft.Container(), constrained=False, expand=True,
            min_scale=MIN_SCALE, max_scale=MAX_SCALE, boundary_margin=ft.Margin.all(600),
            pan_enabled=True, scale_enabled=True,
        )

        async def zoom_out(e):
            await self.zoom(0.8)

        async def zoom_in(e):
            await self.zoom(1.25)

        async def reset(e):
            await self.reset()

        toolbar = ft.Container(
            right=10, top=10, bgcolor=t.PANEL, border=ft.Border.all(1, t.BORDER), border_radius=10,
            padding=ft.Padding.symmetric(horizontal=6, vertical=2),
            content=ft.Row(spacing=0, controls=[
                *(extra or []),
                ft.Text("scroll = zoom · drag = move", size=11, color=t.MUTED),
                ft.IconButton(ft.Icons.ZOOM_OUT, icon_size=20, tooltip="Zoom out", on_click=zoom_out),
                ft.IconButton(ft.Icons.ZOOM_IN, icon_size=20, tooltip="Zoom in", on_click=zoom_in),
                ft.IconButton(ft.Icons.CENTER_FOCUS_STRONG, icon_size=20, tooltip="Back to the start",
                              on_click=reset),
            ]))
        self.view = ft.Stack(expand=True, controls=[self.viewer, toolbar])

    def set_content(self, content: ft.Control) -> None:
        self.viewer.content = content

    async def zoom(self, factor: float) -> None:
        try:
            await self.viewer.zoom(factor)
        except RuntimeError:          # not on screen right now
            pass

    async def reset(self) -> None:
        try:
            await self.viewer.reset()
        except RuntimeError:
            pass
