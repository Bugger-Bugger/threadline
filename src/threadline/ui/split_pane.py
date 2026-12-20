"""Two panes with a draggable divider (drag it to make one pane larger and the other smaller)."""
from __future__ import annotations

import flet as ft

from . import theme as t

HANDLE_W = 8


class SplitPane:
    def __init__(self, page: ft.Page, left: ft.Control, right: ft.Control, left_width: float = 520,
                 min_left: float = 220, min_right: float = 300, left_bg: str | None = None,
                 right_bg: str | None = None):
        self.page = page
        self.min_left = min_left
        self.min_right = min_right
        self.left_box = ft.Container(left, width=left_width, bgcolor=left_bg)
        self.grip = ft.Container(width=HANDLE_W, bgcolor=t.BORDER, alignment=ft.Alignment.CENTER,
                                 content=ft.Container(width=2, height=36, bgcolor=t.MUTED, border_radius=2))
        self.handle = ft.GestureDetector(
            content=self.grip, mouse_cursor=ft.MouseCursor.RESIZE_COLUMN, drag_interval=8,
            on_horizontal_drag_start=lambda e: self._highlight(True),
            on_horizontal_drag_update=self._drag,
            on_horizontal_drag_end=lambda e: self._highlight(False),
        )
        self.right_box = ft.Container(right, expand=True, bgcolor=right_bg)
        self.control = ft.Row(expand=True, spacing=0, vertical_alignment=ft.CrossAxisAlignment.STRETCH,
                              controls=[self.left_box, self.handle, self.right_box])

    @property
    def left_width(self) -> float:
        return float(self.left_box.width or 0)

    def _limit(self, width: float) -> float:
        total = float(getattr(self.page, "width", None) or 1200)
        high = max(self.min_left, total - self.min_right - HANDLE_W)
        return max(self.min_left, min(width, high))

    def _highlight(self, on: bool):
        self.grip.bgcolor = t.ACCENT if on else t.BORDER
        self._safe_update(self.grip)

    def _drag(self, e):
        delta = getattr(getattr(e, "local_delta", None), "x", None)
        if delta is None:
            delta = getattr(e, "primary_delta", 0) or 0
        self.set_left_width(self.left_width + delta)

    def set_left_width(self, width: float):
        self.left_box.width = self._limit(width)
        self._safe_update(self.left_box)

    def clamp(self):
        """Call after the window is resized so a pane can never be squeezed out of view."""
        self.set_left_width(self.left_width)

    @staticmethod
    def _safe_update(control: ft.Control):
        try:
            control.update()
        except RuntimeError:      # pane not on screen right now
            pass
