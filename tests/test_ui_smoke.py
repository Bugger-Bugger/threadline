"""Builds the whole UI against a stub page to catch wrong Flet arguments early."""
import flet as ft
import pytest

from threadline.core import GitRepo
from threadline.ui.app import ThreadlineApp


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("THREADLINE_HOME", str(tmp_path / "tl-home"))


class StubPage:
    web = False
    width = 1280
    on_resize = None

    def __init__(self):
        self.controls = []
        self.services = []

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
    assert app.repo is None and "Not a git repository" in app.welcome_error.value


def test_starts_on_welcome_screen_and_opens_by_path(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("THREADLINE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(ft.BaseControl, "update", lambda self: None, raising=False)
    app = ThreadlineApp(StubPage())               # no repository given
    assert app.repo is None and app.root.content is not app.main_layout
    app.open_repo("/definitely/not/here")
    assert "Not a git repository" in app.welcome_error.value or "⚠" in app.welcome_error.value
    app.open_repo(str(repo))
    assert app.repo is not None and app.root.content is app.main_layout
    from threadline.core.recent import load_recent
    assert load_recent() == [str(app.repo.root)]


def test_huge_commit_stays_light(tmp_path, monkeypatch):
    """A first commit with hundreds of big files must not create thousands of controls."""
    from conftest import git
    monkeypatch.setattr(ft.BaseControl, "update", lambda self: None, raising=False)
    git(tmp_path, "init", "-b", "main")
    for i in range(250):
        (tmp_path / f"f{i}.txt").write_text("\n".join(f"line {j}" for j in range(200)))
    git(tmp_path, "add", "."); git(tmp_path, "commit", "-m", "big import")
    app = ThreadlineApp(StubPage(), str(tmp_path))

    def count(c):
        n = 1
        for attr in ("controls", ):
            for ch in getattr(c, attr, None) or []:
                n += count(ch)
        inner = getattr(c, "content", None)
        return n + (count(inner) if inner is not None else 0)

    total = sum(count(c) for c in app.details.controls)
    assert total < 1500, total


def test_blocks_view_builds_and_selection_follows(repo, monkeypatch):
    monkeypatch.setattr(ft.BaseControl, "update", lambda self: None, raising=False)
    app = ThreadlineApp(StubPage(), str(repo))
    app.set_layout("blocks")
    assert app.left_content.content is app.board.view
    assert app.board.layout is not None and len(app.board.blocks) == 6
    app.select(app.commits[3])
    assert app.board.blocks[app.commits[3].hash].bgcolor is not None


def test_selecting_never_touches_controls_that_are_not_on_screen(repo, monkeypatch):
    """Real Flet raises RuntimeError when update() is called on a control that is not on the page."""
    holder = {}

    def strict_update(self):
        app = holder.get("app")
        if app is None:          # still constructing
            return
        hidden = (app.board.blocks.values() if app.layout_mode == "list" else app.row_boxes.values())
        if any(self is c for c in hidden):
            raise RuntimeError("Control must be added to the page first")

    monkeypatch.setattr(ft.BaseControl, "update", strict_update, raising=False)
    app = holder["app"] = ThreadlineApp(StubPage(), str(repo))
    for mode in ("list", "blocks", "list"):
        app.set_layout(mode)
        for c in app.commits:
            app.select(c)


def test_split_pane_drag_resizes_and_respects_limits(repo, monkeypatch):
    monkeypatch.setattr(ft.BaseControl, "update", lambda self: None, raising=False)
    app = ThreadlineApp(StubPage(), str(repo))
    sp = app.history_split
    start = sp.left_width
    class Ev:  # what Flet sends on a horizontal drag
        local_delta = type("D", (), {"x": 120})()
    sp._drag(Ev())
    assert sp.left_width == start + 120
    sp.set_left_width(-500)
    assert sp.left_width == sp.min_left
    sp.set_left_width(99999)
    assert sp.left_width <= 1280 - sp.min_right
    sp.set_left_width(900)
    app.page.width = 700          # window shrinks
    sp.clamp()
    assert sp.left_width <= 700 - sp.min_right
