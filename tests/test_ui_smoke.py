"""Builds the whole UI against a stub page to catch wrong Flet arguments early."""
import flet as ft

from threadline.core import GitRepo
from threadline.ui.app import ThreadlineApp


class StubPage:
    def __init__(self):
        self.controls = []

    def add(self, *c):
        self.controls += c

    def update(self, *a, **k):
        pass


def test_ui_builds_and_navigates(repo, monkeypatch):
    monkeypatch.setattr(ft.BaseControl, "update", lambda self: None, raising=False)
    app = ThreadlineApp(StubPage(), str(repo))
    assert app.repo is not None and len(app.commits) == 6
    assert app.selected is app.commits[0]
    assert len(app.list_view.controls) == 6
    app.select(app.commits[2])
    app.show_file_history("app.py")
    app.switch("explorer")
    app.open_explorer_file("app.py")
    assert app.explorer_code.controls


def test_bad_path_reports_error(tmp_path, monkeypatch):
    monkeypatch.setattr(ft.BaseControl, "update", lambda self: None, raising=False)
    app = ThreadlineApp(StubPage(), str(tmp_path))
    assert app.repo is None and "Not a git repository" in app.status.value
