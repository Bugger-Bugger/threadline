"""Tiny helpers shared by the Flet views."""
from __future__ import annotations

import flet as ft

from . import theme as t


def refresh(control: ft.Control) -> None:
    """update() that is a no-op for controls not on the page (e.g. a hidden pane)."""
    try:
        control.update()
    except RuntimeError:
        pass


def txt(value: str, **kw) -> ft.Text:
    kw.setdefault("color", t.TEXT)
    return ft.Text(value, **kw)
