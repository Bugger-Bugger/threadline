"""The “Fix the problem” button and its dialog, driven end to end with real git.

“GitHub” is a bare repository on disk, reached through the address https://github.com/ada/proj.git
(git's url.<base>.insteadOf), so the app sees an ordinary GitHub origin."""
import flet as ft
import pytest
from conftest import git

from threadline.core import GitRepo
from threadline.ui.app import ThreadlineApp

from test_github_ui import FakeClient, StubPage


@pytest.fixture(autouse=True)
def _env(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("THREADLINE_HOME", str(tmp_path_factory.mktemp("tl-home")))
    monkeypatch.setattr(ft.BaseControl, "update", lambda self: None, raising=False)
    for k, v in (("NAME", "Ada"), ("EMAIL", "ada@example.com")):
        monkeypatch.setenv(f"GIT_AUTHOR_{k}", v); monkeypatch.setenv(f"GIT_COMMITTER_{k}", v)


@pytest.fixture
def world(repo, tmp_path_factory, monkeypatch):
    away = tmp_path_factory.mktemp("away")
    bare, other = away / "github.git", away / "colleague"
    git(away, "init", "--bare", "-b", "main", str(bare))
    # reach the bare repository through the GitHub address (config from the environment, as git's -c would)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{bare}.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://github.com/ada/proj.git")

    def raw_remotes(self):                       # `git remote -v` would show the rewritten (local) address
        out = self._run("config", "--get-regexp", r"^remote\..*\.url$", check=False)
        return {line.split()[0].split(".")[1]: line.split()[1] for line in out.splitlines() if line.strip()}

    monkeypatch.setattr(GitRepo, "remotes", raw_remotes)
    r = GitRepo(repo)
    r.set_remote("origin", "https://github.com/ada/proj.git")
    r.push()
    git(away, "clone", str(bare), str(other))
    app = ThreadlineApp(StubPage(), str(repo))
    app.github.client_factory = FakeClient
    app.github.token = "tok"
    app.github.refresh_local()
    return app, r, bare, other


def colleague_pushes(other, name="theirs.txt", text="t\n"):
    (other / name).write_text(text)
    git(other, "add", "."); git(other, "commit", "-m", f"colleague {name}"); git(other, "push")


def remote_files(bare):
    return set(git(bare, "ls-tree", "-r", "--name-only", "main").split())


def texts(control):
    out = []
    def walk(c):
        if isinstance(c, ft.Text) and c.value: out.append(c.value)
        for ch in getattr(c, "controls", None) or []: walk(ch)
        if getattr(c, "content", None) is not None: walk(c.content)
    walk(control)
    return out


def cards(app):
    dialog = app.page.dialogs[-1]
    return {texts(c)[0]: c for c in dialog.content.controls if isinstance(c, ft.Container)}


def click(card):
    card.on_click(None)


def test_no_fix_button_while_everything_is_fine(world):
    app, r, bare, other = world
    assert not app.github.fix_btn.visible


def test_rejected_push_shows_the_button_and_merge_fixes_it(world, repo):
    app, r, bare, other = world; gh = app.github
    colleague_pushes(other)
    (repo / "mine.txt").write_text("m\n")
    gh.refresh_local(); gh.commit_all()
    assert gh.push_ok if hasattr(gh, "push_ok") else True
    gh.push()
    assert gh.push_rejected and gh.fix_btn.visible and gh.fix_btn.content == "Fix the problem"
    assert "Fix the problem" in gh.notice.value and gh.notice.value.startswith("⚠")

    gh.fix_problem()
    dialog = app.page.dialogs[-1]
    assert dialog.title.value == "Fix the problem"
    assert "have both moved on" in texts(dialog.content)[0]
    options = cards(app)
    assert list(options) == ["Merge GitHub's commits into mine, then push",
                             "Put my commits on top of GitHub's, then push", "Overwrite GitHub with my version"]
    assert "recommended" in texts(options["Merge GitHub's commits into mine, then push"])

    click(options["Merge GitHub's commits into mine, then push"])
    assert not app.page.dialogs                                            # the dialog closed
    assert gh.notice.value.startswith("✓ Merged GitHub's commits. Pushed main")
    assert {"mine.txt", "theirs.txt"} <= remote_files(bare)
    assert not gh.push_rejected and not gh.fix_btn.visible
    assert app.commits[0].subject.startswith("Merge")                      # History view shows the merge


def test_rebase_choice(world, repo):
    app, r, bare, other = world; gh = app.github
    colleague_pushes(other)
    (repo / "mine.txt").write_text("m\n"); gh.refresh_local(); gh.commit_all(); gh.push()
    gh.fix_problem()
    click(cards(app)["Put my commits on top of GitHub's, then push"])
    assert gh.notice.value.startswith("✓ Rebased onto GitHub's commits. Pushed")
    assert {"mine.txt", "theirs.txt"} <= remote_files(bare)


def test_overwrite_asks_for_confirmation_first(world, repo):
    app, r, bare, other = world; gh = app.github
    colleague_pushes(other)
    (repo / "mine.txt").write_text("m\n"); gh.refresh_local(); gh.commit_all(); gh.push()
    gh.fix_problem()
    click(cards(app)["Overwrite GitHub with my version"])
    confirm = app.page.dialogs[-1]
    assert confirm.title.value == "Overwrite GitHub?" and "will be removed" in confirm.content.value
    assert "theirs.txt" in remote_files(bare)                              # nothing happened yet
    confirm.actions[0].on_click(None)                                      # Cancel
    assert "theirs.txt" in remote_files(bare)

    gh.fix_problem()
    click(cards(app)["Overwrite GitHub with my version"])
    app.page.dialogs[-1].actions[1].on_click(None)                         # Overwrite GitHub
    assert "overwritten" in gh.notice.value and "theirs.txt" not in remote_files(bare)
    assert "mine.txt" in remote_files(bare)


def test_behind_only_gets_the_button_without_any_failed_push(world, repo):
    app, r, bare, other = world; gh = app.github
    colleague_pushes(other)
    r.fetch("origin", None, "main")
    gh.refresh_local()
    assert gh.fix_btn.visible and "Fix the problem" in gh.push_why.value
    gh.fix_problem()
    assert list(cards(app)) == ["Update from GitHub"]
    click(cards(app)["Update from GitHub"])
    assert (repo / "theirs.txt").exists() and not gh.fix_btn.visible
    assert gh.notice.value.startswith("✓ Updated from GitHub")


def test_conflict_keeps_the_button_and_abort_restores(world, repo):
    app, r, bare, other = world; gh = app.github
    (repo / "app.py").write_text("mine\n"); gh.refresh_local(); gh.commit_all()
    colleague_pushes(other, "app.py", "theirs\n")
    gh.push()
    gh.fix_problem()
    click(cards(app)["Merge GitHub's commits into mine, then push"])
    assert "conflict" in gh.notice.value and "app.py" in gh.notice.value
    assert r.status().operation == "merge" and gh.fix_btn.visible          # stays visible: the merge is unfinished

    gh.fix_problem()
    assert "app.py" in texts(app.page.dialogs[-1].content)[0]
    assert list(cards(app)) == ["Abort the merge"]
    click(cards(app)["Abort the merge"])
    assert r.status().operation is None and (repo / "app.py").read_text() == "mine\n"
    assert gh.notice.value.startswith("✓ Aborted the merge")


def test_resolved_conflict_is_finished_from_the_dialog(world, repo):
    app, r, bare, other = world; gh = app.github
    (repo / "app.py").write_text("mine\n"); gh.refresh_local(); gh.commit_all()
    colleague_pushes(other, "app.py", "theirs\n")
    gh.push(); gh.fix_problem()
    click(cards(app)["Merge GitHub's commits into mine, then push"])
    (repo / "app.py").write_text("both\n")                                  # resolved in the editor
    gh.fix_problem()
    assert list(cards(app))[0] == "Finish the merge and push"
    click(cards(app)["Finish the merge and push"])
    assert gh.notice.value.startswith("✓ Finished. Pushed main")
    assert git(bare, "show", "main:app.py") == "both\n" and not gh.fix_btn.visible


def test_nothing_to_fix_says_so_and_hides_the_button(world):
    app, r, bare, other = world; gh = app.github
    gh.push_rejected = True; gh._paint_buttons()
    assert gh.fix_btn.visible
    gh.fix_problem()
    assert "Try Push again" in texts(app.page.dialogs[-1].content)[0] and not cards(app)
    assert not gh.push_rejected and not gh.fix_btn.visible


def test_fix_flow_on_the_real_threading_path(repo, tmp_path_factory, monkeypatch):
    """diagnose (fetch) and the fix run in worker threads; dialogs and controls are touched on the UI loop only."""
    import threading
    from test_github_async import LoopPage, wait_for

    away = tmp_path_factory.mktemp("away")
    bare, other = away / "github.git", away / "colleague"
    git(away, "init", "--bare", "-b", "main", str(bare))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{bare}.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://github.com/ada/proj.git")
    r = GitRepo(repo); r.set_remote("origin", "https://github.com/ada/proj.git"); r.push()
    monkeypatch.setattr(GitRepo, "remotes", lambda self: {"origin": "https://github.com/ada/proj.git"})
    git(away, "clone", str(bare), str(other)); colleague_pushes(other)
    (repo / "mine.txt").write_text("m\n")

    page = LoopPage()
    try:
        app = ThreadlineApp(page, str(repo)); gh = app.github
        gh.client_factory = FakeClient; gh.token = "tok"
        main = threading.get_ident()
        worker_threads = []
        real = GitRepo.diagnose
        monkeypatch.setattr(GitRepo, "diagnose", lambda self, *a, **k: (worker_threads.append(threading.get_ident()), real(self, *a, **k))[1])

        gh.refresh_local()
        assert wait_for(lambda: gh.local is not None and gh.local.status.changes == 1)
        gh.commit_all()
        assert wait_for(lambda: gh.notice.value.startswith("✓ Committed"))
        gh.push()
        assert wait_for(lambda: gh.push_rejected and gh.fix_btn.visible)
        gh.fix_problem()
        assert wait_for(lambda: bool(page.dialogs))
        assert worker_threads and worker_threads[0] not in (main, page.thread.ident)      # fetch ran in a worker
        click(cards_of(page)["Merge GitHub's commits into mine, then push"])
        assert wait_for(lambda: gh.notice.value.startswith("✓ Merged") and not gh.acting)
        assert {"mine.txt", "theirs.txt"} <= remote_files(bare)
        assert set(page.update_threads) <= {main, page.thread.ident}                      # UI only on UI threads
    finally:
        page.stop()


def cards_of(page):
    return {texts(c)[0]: c for c in page.dialogs[-1].content.controls if isinstance(c, ft.Container)}
