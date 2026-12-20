"""The real threading path: an event loop in its own thread (like Flet's), git and GitHub calls in workers.

Rules checked here: controls are only touched/updated on the loop thread (Flet has no lock),
a slow GitHub load never blocks Commit/Push, and flipping tabs quickly stays cheap."""
import asyncio
import threading
import time

import flet as ft
import pytest

from threadline.core import GitRepo, GitHubUser, RemoteRepo, save_token
from threadline.ui.app import ThreadlineApp

from test_github_ui import REPOS, FakeClient as _Fake


@pytest.fixture(autouse=True)
def _env(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("THREADLINE_HOME", str(tmp_path_factory.mktemp("tl-home")))
    monkeypatch.setattr(ft.BaseControl, "update", lambda self: None, raising=False)
    for k, v in (("NAME", "Ada"), ("EMAIL", "ada@example.com")):
        monkeypatch.setenv(f"GIT_AUTHOR_{k}", v); monkeypatch.setenv(f"GIT_COMMITTER_{k}", v)


class LoopPage:
    web = False
    width = 1280
    on_resize = None

    def __init__(self):
        self.controls, self.services, self.dialogs = [], [], []
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.update_threads: list[int] = []

    def add(self, *c): self.controls += c
    def update(self, *a, **k): self.update_threads.append(threading.get_ident())
    def show_dialog(self, d): self.dialogs.append(d)
    def pop_dialog(self): return self.dialogs.pop()
    def run_task(self, fn, *a): return asyncio.run_coroutine_threadsafe(fn(*a), self.loop)
    def stop(self): self.loop.call_soon_threadsafe(self.loop.stop)


def wait_for(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def page():
    p = LoopPage()
    yield p
    p.stop()


def make(page, repo, client):
    app = ThreadlineApp(page, str(repo))
    app.github.client_factory = lambda token: client(token)
    return app


def test_updates_only_happen_on_ui_threads_and_work_runs_in_workers(page, repo, monkeypatch):
    work_threads = []
    real = GitRepo.snapshot
    monkeypatch.setattr(GitRepo, "snapshot", lambda self, *a, **k: (work_threads.append(threading.get_ident()), real(self, *a, **k))[1])
    app = make(page, repo, _Fake); gh = app.github
    main = threading.get_ident()
    (repo / "x.txt").write_text("x\n")
    app.switch("github")
    assert wait_for(lambda: gh.local is not None and gh.local.status.changes == 1)
    gh.commit_all()
    assert wait_for(lambda: gh.notice.value.startswith("✓ Committed"))
    assert GitRepo(repo).commit("HEAD").subject == "Update 1 file"
    assert work_threads and all(t not in (main, page.thread.ident) for t in work_threads)   # git ran in workers
    assert set(page.update_threads) <= {main, page.thread.ident}                           # UI only on UI threads


def test_push_works_while_a_slow_github_load_is_running(page, repo, monkeypatch):
    class Slow(_Fake):
        def repos(self):
            time.sleep(0.8)
            return REPOS
    GitRepo(repo).set_remote("origin", "https://github.com/ada/proj.git")
    save_token("good")
    pushed = []
    monkeypatch.setattr(GitRepo, "push", lambda self, remote="origin", token=None, timeout=0: pushed.append(token) or "Pushed main to origin")
    app = make(page, repo, Slow); gh = app.github
    app.switch("github")                                          # starts the slow load with the saved token
    assert wait_for(lambda: gh.local is not None)
    assert gh._loads > 0 and not gh.push_btn.disabled             # still loading, button is usable
    gh.push()
    assert wait_for(lambda: gh.notice.value.startswith("✓ Pushed"))
    assert pushed == ["good"]
    assert wait_for(lambda: gh.user is not None and gh._loads == 0)   # the load still finishes afterwards
    assert gh.notice.value.startswith("✓ Pushed")                 # and did not wipe the result


def test_quick_tab_flipping_stays_cheap_and_merges_git_reads(page, repo, monkeypatch):
    reads = []
    real = GitRepo.snapshot
    monkeypatch.setattr(GitRepo, "snapshot", lambda self, *a, **k: (reads.append(1), time.sleep(0.05), real(self, *a, **k))[2])
    app = make(page, repo, _Fake)
    reads.clear()
    started = time.time()
    for i in range(300):
        app.switch(("history", "explorer", "github")[i % 3])
    elapsed = time.time() - started
    assert elapsed < 3.0, elapsed                                 # git work is off the UI thread
    assert wait_for(lambda: not app.github._refreshing)
    assert len(reads) < 40, len(reads)                            # 100 tab shows -> a handful of reads
    assert app.github.local is not None


def test_two_clicks_on_commit_make_one_commit(page, repo):
    app = make(page, repo, _Fake); gh = app.github
    (repo / "x.txt").write_text("x\n")
    app.switch("github")
    assert wait_for(lambda: gh.local is not None and gh.local.status.changes == 1)
    gh.commit_all(); gh.commit_all()                              # a second click while the first runs
    assert wait_for(lambda: gh.notice.value.startswith("✓ Committed") and not gh.acting)
    assert len(GitRepo(repo).commits(limit=50)) == 7              # 6 + exactly one new commit
