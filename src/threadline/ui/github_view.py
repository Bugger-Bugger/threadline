"""The GitHub section: link an account, browse repositories and their files,
commit everything and push the current branch to the linked repository.

Threading rule (Flet has no lock around updates): git and network calls run in worker threads
(`asyncio.to_thread`) and must not touch controls; everything that changes the UI runs on the event loop.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections import defaultdict
from typing import Callable

import flet as ft

from ..core import (FIX_LABEL, FixOption, GitError, GitHubClient, GitHubError, GitHubUser, GitRepo, RemoteEntry, RemoteRepo,
                    PushRejected, RepoSnapshot, SyncState, add_history, clear_history, clear_token, load_history, load_push_branch,
                    load_token, parse_github_url, parse_repo_ref, remove_history, save_push_branch,
                    save_token)
from . import theme as t
from .common import refresh, txt
from .split_pane import SplitPane

log = logging.getLogger("threadline")

TOKEN_PAGE = "https://github.com/settings/tokens/new?scopes=repo&description=THREADLINE"
MAX_TREE_ROWS = 1500       # rows drawn at once; folders are collapsed, so this is rarely reached
PREVIEW_LINES = 150


def _hide_credentials(url: str) -> str:
    return re.sub(r"//[^/@]+@", "//", url)


class GitHubPanel:
    def __init__(self, page: ft.Page, get_repo: Callable[[], GitRepo | None],
                 on_history_changed: Callable[[], None] = lambda: None,
                 client_factory: Callable[[str], GitHubClient] = GitHubClient):
        self.page = page
        self.get_repo = get_repo
        self.on_history_changed = on_history_changed
        self.client_factory = client_factory

        self.token: str | None = load_token()
        self.client: GitHubClient | None = None
        self.user: GitHubUser | None = None
        self.repos: list[RemoteRepo] = []
        self.repos_loaded = False
        self.opened: list[RemoteRepo] = load_history()    # repositories opened by name, saved once (no duplicates)
        self.other: list[RemoteRepo] = []                 # public repositories of another user
        self.other_login: str | None = None
        self.selected: RemoteRepo | None = None
        self.branch: str | None = None
        self.entries: list[RemoteEntry] = []
        self.truncated = False
        self.expanded: set[str] = set()
        self.preview_open: set[str] = set()
        self.preview_cache: dict[str, tuple[str, str]] = {}
        self.local: RepoSnapshot | None = None            # last read of the working copy
        self.local_error: str | None = None
        self.acting = False                               # a commit / push / link is running
        self._loads = 0                                   # loads in flight (they never block the buttons)
        self._refreshing = False
        self._refresh_again = False
        self.push_rejected = False                        # GitHub refused the last push: offer "Fix the problem"
        self._want_auto = True                            # preselect the repository that origin points to
        self._logged_state: tuple | None = None           # last button state written to the log

        self.launcher = ft.UrlLauncher()
        page.services.append(self.launcher)

        # ---- left pane: account + repositories
        self.token_field = ft.TextField(
            hint_text="Personal access token (ghp_… or github_pat_…)", password=True, can_reveal_password=True,
            dense=True, text_size=13, border_color=t.BORDER, color=t.TEXT, on_submit=self.connect)
        self.account_box = ft.Container(padding=12)
        self.open_field = ft.TextField(
            hint_text="Open any public repository: owner/name, link or user", dense=True, text_size=13,
            border_color=t.BORDER, color=t.TEXT, expand=True, prefix_icon=ft.Icons.PUBLIC,
            on_submit=self.open_public)
        self.filter_field = ft.TextField(
            hint_text="Filter repositories", dense=True, text_size=13, border_color=t.BORDER, color=t.TEXT,
            prefix_icon=ft.Icons.SEARCH, on_change=lambda e: self.render_repos())
        self.repo_list = ft.ListView(expand=True, spacing=0)
        self.ring = ft.ProgressRing(width=16, height=16, stroke_width=2, color=t.ACCENT, visible=False)
        self.left = ft.Column(expand=True, spacing=0, controls=[
            self.account_box, ft.Divider(height=1, color=t.BORDER),
            ft.Container(ft.Row(spacing=4, controls=[
                self.open_field, ft.IconButton(ft.Icons.ARROW_FORWARD, icon_size=18, icon_color=t.ACCENT,
                                               tooltip="Open", on_click=self.open_public)]),
                         padding=ft.Padding.only(left=12, right=8, top=8)),
            ft.Container(self.filter_field, padding=ft.Padding.symmetric(horizontal=12, vertical=8)),
            self.repo_list])

        # ---- right pane: local project actions + the selected repository
        self.notice = txt("", size=12, color=t.MUTED, selectable=True)
        self.local_title = txt("", size=14, weight=ft.FontWeight.W_700)
        self.local_info = txt("", size=12, color=t.MUTED)
        self.local_status = txt("", size=13)
        self.message_field = ft.TextField(
            hint_text="Commit message (optional)", dense=True, text_size=13, border_color=t.BORDER,
            color=t.TEXT, expand=True, on_submit=self.commit_all)
        self.target_field = ft.TextField(
            hint_text="Branch on GitHub (empty = same as the current branch)", dense=True, text_size=13,
            border_color=t.BORDER, color=t.TEXT, expand=True, prefix_icon=ft.Icons.CALL_SPLIT,
            on_change=self._target_changed, on_submit=self._target_changed)
        self.commit_btn = ft.FilledButton("Commit all", icon=ft.Icons.CHECK, on_click=self.commit_all,
                                          bgcolor=t.ACCENT, color="#04140c")
        self.push_btn = ft.FilledButton("Push to GitHub", icon=ft.Icons.CLOUD_UPLOAD, on_click=self.push,
                                        bgcolor=t.ACCENT, color="#04140c")
        self.link_btn = ft.OutlinedButton("", icon=ft.Icons.LINK, on_click=self.link_origin, visible=False)
        self.fix_btn = ft.FilledButton(FIX_LABEL, icon=ft.Icons.BUILD, on_click=self.fix_problem, visible=False,
                                       bgcolor="#f2cc60", color="#1a1400",
                                       tooltip="GitHub and your project have drifted apart: choose how to join them")
        self.commit_why = txt("", size=11, color=t.MUTED)
        self.push_why = txt("", size=11, color=t.MUTED)
        local_card = ft.Container(
            bgcolor=t.BG, border=ft.Border.all(1, t.BORDER), border_radius=8, padding=12,
            content=ft.Column(spacing=8, controls=[
                ft.Row(spacing=8, controls=[
                    ft.Icon(ft.Icons.FOLDER_OPEN, size=18, color=t.ACCENT), self.local_title, self.ring,
                    ft.Container(expand=True),
                    ft.IconButton(ft.Icons.REFRESH, icon_size=18, icon_color=t.MUTED, tooltip="Re-read git status",
                                  on_click=self.refresh_local)]),
                self.local_info, self.local_status,
                ft.Row(controls=[self.message_field]),
                ft.Row(controls=[self.target_field]),
                ft.Row(spacing=8, wrap=True, controls=[self.commit_btn, self.push_btn, self.fix_btn, self.link_btn]),
                self.commit_why, self.push_why, self.notice]))
        self.repo_header = ft.Column(spacing=6)
        self.branch_dropdown = ft.Dropdown(options=[], dense=True, text_size=13, width=220,
                                           on_select=self._on_branch, visible=False)
        self.tree_list = ft.Column(spacing=0)
        self.right = ft.ListView(expand=True, spacing=12, padding=14, controls=[
            local_card, self.repo_header, self.tree_list])

        self.split = SplitPane(page, self.left, self.right, left_width=380, min_left=300, min_right=440,
                               left_bg=t.BG, right_bg=t.PANEL)
        self.control = self.split.control
        self.render_account()
        self.render_repos()
        self.render_repo_header()
        self._paint_local()

    # ------------------------------------------------------------------ plumbing
    def _spawn(self, work: Callable[[], object], done: Callable[[object], None],
               fail: Callable[[str], None]) -> None:
        """Run `work` in a worker thread; `done(result)` or `fail(message)` then runs on the UI loop.

        `work` must not touch controls. Without a running Flet page (tests) everything runs inline."""
        def guarded():
            try:
                return "ok", work()
            except (GitError, GitHubError) as exc:
                log.warning("GitHub tab: %s", exc)
                return "err", str(exc)
            except Exception as exc:                      # never let a worker die silently
                log.exception("GitHub tab: background work failed")
                return "err", f"Unexpected error: {exc}"

        def settle(outcome):
            kind, value = outcome
            done(value) if kind == "ok" else fail(value)

        run_task = getattr(self.page, "run_task", None)
        if run_task is None:
            settle(guarded())
            return

        async def task():
            settle(await asyncio.to_thread(guarded))

        run_task(task)

    def _notice(self, message: str, color: str = t.MUTED) -> None:
        self.notice.value, self.notice.color = message, color

    def _ok(self, message: str) -> None:
        self._notice(f"✓ {message}", t.ADD_FG)

    def _sync_ring(self) -> None:
        self.ring.visible = self.acting or self._loads > 0

    def _load(self, label: str, work: Callable[[], object], done: Callable[[object], None],
              quiet: bool = False) -> None:
        """A read (account, repositories, files). Several can run at once and none of them blocks a button;
        a result that is no longer wanted is dropped by `done` itself."""
        self._loads += 1
        if not quiet:                                     # quiet: a refresh that must not hide a ✓ message
            self._notice(label)
        self._sync_ring()
        self.page.update()

        def finish(error: str | None = None) -> None:
            self._loads -= 1
            if error:
                self._notice(f"⚠ {error}", t.DEL_FG)
            elif not quiet and self.notice.value == label:   # nothing replaced the "Loading…" text
                self._notice("")
            self._sync_ring()
            self.render_account()
            self._paint_buttons()
            self.page.update()

        def ok(result):
            try:
                done(result)
            except Exception as exc:
                log.exception("GitHub tab: could not show a result")
                finish(f"Unexpected error: {exc}")
            else:
                finish()

        self._spawn(work, ok, finish)

    def _act(self, label: str, action: Callable[[], object], done: Callable[[object], None]) -> None:
        """commit / push / link: one at a time. The new git state is read in the same worker, so the
        buttons are right the moment the action is over."""
        repo = self.get_repo()
        if self.acting or repo is None:
            log.info("%s ignored: acting=%s repo=%s", label, self.acting, repo is not None)
            return
        log.info("%s started", label)
        self.acting = True
        self._notice(label)
        self._sync_ring()
        self._paint_buttons()
        self.page.update()

        rejected = {"yes": False}

        def work():
            try:
                value = action()
            except PushRejected:
                rejected["yes"] = True                   # (worker thread: only a flag, no controls)
                raise
            try:
                return value, repo.snapshot()
            except GitError:
                return value, None

        def finish(error: str | None = None, snapshot: RepoSnapshot | None = None) -> None:
            self.acting = False
            log.info("%s %s", label, f"FAILED: {error}" if error else "finished")
            if snapshot is not None and repo is self.get_repo():
                self.local, self.local_error = snapshot, None
            if rejected["yes"]:
                self.push_rejected = True
            if error:
                self._notice(f"⚠ {error}", t.DEL_FG)
                self.refresh_local()                      # the state may have changed anyway
            self._sync_ring()
            self._paint_local()
            self.page.update()

        def ok(result):
            value, snapshot = result
            finish(snapshot=snapshot)
            try:
                done(value)
            except Exception as exc:
                log.exception("GitHub tab: follow-up failed")
                self._notice(f"⚠ Unexpected error: {exc}", t.DEL_FG)
            self._paint_local()                           # `done` may have changed what the buttons depend on
            self.page.update()

        self._spawn(work, ok, lambda msg: finish(error=msg))

    def _api(self) -> GitHubClient:
        return self.client or self.client_factory("")      # no token: public repositories only

    def _known(self, full_name: str | None) -> RemoteRepo | None:
        if not full_name:
            return None
        pool = [*self.repos, *self.opened, *self.other, *([self.selected] if self.selected else [])]
        return next((r for r in pool if r.full_name.lower() == full_name.lower()), None)

    # ------------------------------------------------------------------- showing
    def on_show(self) -> None:
        """Called when the GitHub tab is opened. Cheap: the slow parts run in the background."""
        self.refresh_local()
        if self.token and not self.repos_loaded and not self._loads:
            self._load_account()

    def on_repo_changed(self) -> None:
        """A different local repository was opened."""
        self.local, self.local_error = None, None
        self.message_field.value = ""
        repo = self.get_repo()
        self.target_field.value = load_push_branch(repo.root) if repo else ""
        self._notice("")
        self._want_auto = True
        self._paint_local()
        self.refresh_local()

    # ------------------------------------------------------------------- account
    def render_account(self) -> None:
        if self.user:
            who = f"{self.user.login}" + (f" ({self.user.name})" if self.user.name else "")
            self.account_box.content = ft.Row(spacing=8, controls=[
                ft.Icon(ft.Icons.CIRCLE, size=10, color=t.ACCENT),
                ft.Column(spacing=0, expand=True, controls=[
                    txt(who, size=13, weight=ft.FontWeight.W_700, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                    txt("GitHub connected", size=11, color=t.MUTED)]),
                ft.IconButton(ft.Icons.REFRESH, icon_size=18, icon_color=t.MUTED, tooltip="Reload repositories",
                              on_click=lambda e: self._load_account()),
                ft.TextButton("Disconnect", on_click=self.disconnect)])
        elif self.token:
            self.account_box.content = ft.Row(spacing=8, controls=[
                ft.Icon(ft.Icons.CIRCLE, size=10, color="#f2cc60"),
                txt("Token saved — checking…" if self._loads else "Token saved but not verified", size=13,
                    expand=True),
                ft.TextButton("Retry", on_click=lambda e: self._load_account()),
                ft.TextButton("Forget", on_click=self.disconnect)])
        else:
            self.account_box.content = ft.Column(spacing=8, controls=[
                txt("Link your GitHub account", size=14, weight=ft.FontWeight.W_700),
                txt("Paste a personal access token. It needs the “repo” scope (classic) or Contents: "
                    "read & write (fine-grained). It stays on this computer. Not needed just to look at "
                    "public projects.", size=11, color=t.MUTED),
                self.token_field,
                ft.Row(spacing=8, controls=[
                    ft.FilledButton("Connect", icon=ft.Icons.LOGIN, on_click=self.connect, bgcolor=t.ACCENT,
                                    color="#04140c"),
                    ft.TextButton("Create a token ↗", on_click=self.open_token_page)])])

    async def open_token_page(self, e=None):
        await self.launcher.launch_url(TOKEN_PAGE)

    def connect(self, e=None) -> None:
        token = (self.token_field.value or "").strip()
        log.info("Connect clicked: token field %s", "filled" if token else "EMPTY")
        if not token:
            self._notice("⚠ Paste a token first", t.DEL_FG)
            self.page.update()
            return
        client = self.client_factory(token)

        def work():
            return client.user(), client.repos()

        def done(result):
            user, repos = result
            log.info("Connect: GitHub accepted the token, user=%s repos=%d", user.login, len(repos))
            save_token(token)
            self.token, self.client, self.user = token, client, user
            self.token_field.value = ""
            self._set_repos(repos)
            self._ok(f"Connected as {user.login} · {len(repos)} repositories")

        self._load("Checking the token…", work, done)

    def _load_account(self) -> None:
        """Verify the saved token and load the repository list."""
        if not self.token:
            return
        client = self.client_factory(self.token)

        def work():
            return client.user(), client.repos()

        def done(result):
            user, repos = result
            self.client, self.user = client, user
            self._set_repos(repos)

        self._load("Loading your repositories…", work, done)

    def disconnect(self, e=None) -> None:
        clear_token()
        self.token = self.client = self.user = None
        self.repos, self.repos_loaded, self.selected = [], False, None
        self.entries, self.branch = [], None
        self.render_account(); self.render_repos(); self.render_repo_header(); self.render_tree()
        self._notice("Disconnected — the saved token was deleted")
        self._paint_buttons()
        self.page.update()

    def _set_repos(self, repos: list[RemoteRepo]) -> None:
        self.repos, self.repos_loaded = repos, True
        self.render_account()
        self.render_repos()
        self._select_matching_origin()

    # -------------------------------------------------------------- repositories
    def render_repos(self) -> None:
        """Saved repositories first (only those that are not in the account list - nothing appears twice),
        then the account's own repositories."""
        needle = (self.filter_field.value or "").strip().lower()
        rows: list[ft.Control] = []
        saved: list[RemoteRepo] = []
        if self.other_login:
            source = self.other
            rows.append(ft.Container(padding=ft.Padding.symmetric(horizontal=12, vertical=4), content=ft.Row(
                controls=[txt(f"Public repositories of {self.other_login}", size=12, color=t.MUTED, expand=True),
                          ft.TextButton("← back", on_click=self.back_to_account)])))
        else:
            mine = {r.full_name.lower() for r in self.repos}
            saved = [r for r in self.opened if r.full_name.lower() not in mine]
            source = [*saved, *self.repos]

        def matches(r: RemoteRepo) -> bool:
            return not needle or needle in r.full_name.lower() or needle in (r.description or "").lower()

        repo_rows: list[ft.Control] = []
        saved_names = {r.full_name.lower() for r in saved}
        shown_saved = [r for r in saved if matches(r)]
        if shown_saved:
            repo_rows.append(ft.Container(
                padding=ft.Padding.only(left=12, right=4), content=ft.Row(spacing=6, controls=[
                    ft.Icon(ft.Icons.PUSH_PIN_OUTLINED, size=14, color=t.MUTED),
                    txt(f"Saved · {len(saved)}", size=12, color=t.MUTED, expand=True),
                    ft.TextButton("Forget all", on_click=self.clear_history_click)])))
        shown_account = False
        for r in source:
            if not matches(r):
                continue
            is_saved = r.full_name.lower() in saved_names
            if shown_saved and not is_saved and not shown_account:
                shown_account = True
                repo_rows.append(ft.Container(padding=ft.Padding.only(left=12, top=6),
                                              content=txt("Your repositories", size=12, color=t.MUTED)))
            on = self.selected is not None and r.full_name == self.selected.full_name
            repo_rows.append(ft.Container(
                padding=ft.Padding.symmetric(horizontal=12, vertical=6), ink=True,
                bgcolor=t.SELECT_BG if on else None,
                on_click=(lambda e, r=r: self.open_saved(r)) if is_saved else (lambda e, r=r: self.select_repo(r)),
                content=ft.Column(spacing=2, controls=[
                    ft.Row(spacing=6, controls=[
                        ft.Icon(ft.Icons.LOCK_OUTLINE if r.private else ft.Icons.PUBLIC, size=14, color=t.MUTED),
                        txt(r.full_name, size=13, weight=ft.FontWeight.W_600, no_wrap=True,
                            overflow=ft.TextOverflow.ELLIPSIS, expand=True),
                        *([txt("archived", size=10, color="#f2cc60")] if r.archived else []),
                        *([txt("read-only", size=10, color=t.MUTED)] if not r.can_push and not is_saved else []),
                        *([ft.IconButton(ft.Icons.CLOSE, icon_size=14, icon_color=t.MUTED,
                                         tooltip="Forget this repository", on_click=lambda e, r=r: self.forget_repo(r))]
                          if is_saved else [])]),
                    *([txt(r.description, size=11, color=t.MUTED, no_wrap=True,
                           overflow=ft.TextOverflow.ELLIPSIS)] if r.description else [])])))
        if not any(isinstance(c, ft.Container) and c.on_click for c in repo_rows):
            msg = ("No repositories match" if source else "Connect your account, or open a public repository above"
                   if not self.user else "This account has no repositories")
            repo_rows.append(ft.Container(txt(msg, size=12, color=t.MUTED), padding=12))
        self.repo_list.controls = [*rows, *repo_rows]
        refresh(self.repo_list)

    # ------------------------------------------------------------ saved repositories
    def _remember(self, repo: RemoteRepo | None) -> None:
        """Save a repository the user opened or linked - once. Repositories of the connected account are
        already in the list, so they are not saved again (and a saved copy of one is dropped)."""
        if repo is None:
            return
        if repo.full_name.lower() in {r.full_name.lower() for r in self.repos}:
            if any(r.full_name.lower() == repo.full_name.lower() for r in self.opened):
                self.opened = remove_history(repo.full_name)
        else:
            self.opened = add_history(repo)
        self.render_repos()

    def open_saved(self, repo: RemoteRepo) -> None:
        if repo.private and not self.token:
            self._notice(f"⚠ {repo.full_name} is private — connect your GitHub account to open it", t.DEL_FG)
            self.page.update()
            return
        self.select_repo(repo)

    def forget_repo(self, repo: RemoteRepo) -> None:
        self.opened = remove_history(repo.full_name)
        self.render_repos()
        self.page.update()

    def clear_history_click(self, e=None) -> None:
        n = len(self.opened)
        if not n:
            return

        def confirmed(ev):
            self.page.pop_dialog()
            self.opened = clear_history()
            self.render_repos()
            self._ok("Saved repositories forgotten")
            self.page.update()

        self.page.show_dialog(ft.AlertDialog(
            modal=True, title=ft.Text("Forget saved repositories?"),
            content=ft.Text(f"{n} saved repositor{'y' if n == 1 else 'ies'} will be removed from the list on this "
                            "computer.\nNothing is deleted on GitHub or on disk."),
            actions=[ft.TextButton("Cancel", on_click=lambda ev: self.page.pop_dialog()),
                     ft.FilledButton("Forget", on_click=confirmed)]))

    def open_public(self, e=None) -> None:
        """Open a public repository by name or link, or list the public repositories of a user."""
        ref = parse_repo_ref(self.open_field.value or "")
        if ref is None:
            self._notice("⚠ Type owner/name, a github.com link, or a user name", t.DEL_FG)
            self.page.update()
            return
        kind, name = ref
        api = self._api()

        if kind == "repo":
            def done(repo):
                self.other_login = None
                self.open_field.value = ""
                self.render_repos()
                self.select_repo(repo)

            self._load(f"Looking for {name}…", lambda: api.repo(name), done)
        else:
            def done(repos):
                self.other, self.other_login = repos, name
                self.open_field.value = ""
                self.render_repos()
                self._ok(f"{len(repos)} public repositories of {name}")

            self._load(f"Looking for {name}…", lambda: api.user_repos(name), done)

    def back_to_account(self, e=None) -> None:
        self.other, self.other_login = [], None
        self.render_repos()

    def select_repo(self, repo: RemoteRepo, branch: str | None = None, quiet: bool = False) -> None:
        self._want_auto = False                      # the user chose: stop preselecting by origin
        self.selected = repo
        if not quiet:                                # opened / clicked by the user (not the automatic origin match)
            self._remember(repo)
        self.branch = branch or repo.default_branch
        self.entries, self.expanded, self.preview_open, self.preview_cache = [], set(), set(), {}
        self.render_repos(); self.render_repo_header(); self.render_tree()
        self._paint_local()
        self._load_tree(branches=True, quiet=quiet)

    def _select_matching_origin(self) -> None:
        """Once per opened project: show the account repository that origin points to."""
        if not (self._want_auto and self.local and self.repos):
            return
        origin = self.local.remotes.get("origin")
        full = parse_github_url(origin) if origin else None
        match = next((r for r in self.repos if full and r.full_name.lower() == full.lower()), None)
        if match:
            self.select_repo(match, quiet=True)      # automatic: must not hide a ✓ / ⚠ message

    def _load_tree(self, branches: bool = False, quiet: bool = False) -> None:
        if not (self.selected and self.branch):
            return
        client, repo, branch = self._api(), self.selected, self.branch

        def work():
            names = client.branches(repo.full_name) if branches else None
            entries, truncated = client.tree(repo.full_name, branch)
            return names, entries, truncated

        def done(result):
            if self.selected is not repo or self.branch != branch:     # the user moved on meanwhile
                return
            names, self.entries, self.truncated = result
            if names is not None:
                self.branch_dropdown.options = [ft.DropdownOption(key=n, text=n) for n in names]
            self.branch_dropdown.value = branch
            self.branch_dropdown.visible = True
            self.render_repo_header()
            self.render_tree()

        self._load(f"Reading {repo.full_name}@{branch}…", work, done, quiet)

    def _on_branch(self, e) -> None:
        value = getattr(e.control, "value", None)
        if value and value != self.branch and self.selected:
            self.branch = value
            self.entries, self.expanded, self.preview_open, self.preview_cache = [], set(), set(), {}
            self.render_tree()
            self._load_tree()

    def render_repo_header(self) -> None:
        r = self.selected
        if r is None:
            self.repo_header.controls = [txt("Select a repository on the left to see its files.", size=13,
                                             color=t.MUTED)]
            self.branch_dropdown.visible = False
        else:
            self.repo_header.controls = [
                ft.Row(spacing=8, controls=[
                    ft.Icon(ft.Icons.LOCK_OUTLINE if r.private else ft.Icons.PUBLIC, size=18, color=t.ACCENT),
                    txt(r.full_name, size=16, weight=ft.FontWeight.W_700, selectable=True, expand=True),
                    ft.IconButton(ft.Icons.OPEN_IN_NEW, icon_size=18, icon_color=t.MUTED,
                                  tooltip="Open on github.com", on_click=lambda e, u=r.html_url: self._open(u))]),
                *([txt(r.description, size=12, color=t.MUTED)] if r.description else []),
                ft.Row(spacing=10, controls=[txt("Branch", size=12, color=t.MUTED), self.branch_dropdown])]
        refresh(self.repo_header)

    async def _open_async(self, url: str):
        await self.launcher.launch_url(url)

    def _open(self, url: str) -> None:
        self.page.run_task(self._open_async, url)

    # ---------------------------------------------------------- remote file tree
    def render_tree(self) -> None:
        if not self.selected:
            self.tree_list.controls = []
            refresh(self.tree_list)
            return
        kids: dict[str, list[RemoteEntry]] = defaultdict(list)
        for e in self.entries:
            kids[e.path.rpartition("/")[0]].append(e)
        for group in kids.values():
            group.sort(key=lambda e: (e.kind != "tree", e.path.lower()))
        rows: list[ft.Control] = []

        def walk(parent: str, depth: int) -> None:
            for e in kids.get(parent, []):
                if len(rows) >= MAX_TREE_ROWS:
                    return
                rows.append(self._tree_row(e, depth))
                if e.kind == "tree" and e.path in self.expanded:
                    walk(e.path, depth + 1)
                elif e.kind == "blob" and e.path in self.preview_open:
                    rows.append(self._preview(e.path, depth + 1))

        walk("", 0)
        header = [txt(f"{sum(e.kind == 'blob' for e in self.entries)} files", size=12, color=t.MUTED)] \
            if self.entries else [txt("Empty repository, or still loading…", size=12, color=t.MUTED)]
        if self.truncated:
            header.append(txt("GitHub returned a partial tree (the repository is very large)", size=11,
                              color="#f2cc60"))
        if len(rows) >= MAX_TREE_ROWS:
            header.append(txt(f"Showing the first {MAX_TREE_ROWS} rows — collapse some folders", size=11,
                              color="#f2cc60"))
        self.tree_list.controls = [*header, *rows]
        refresh(self.tree_list)

    def _tree_row(self, e: RemoteEntry, depth: int) -> ft.Control:
        name = e.path.rpartition("/")[2]
        is_dir = e.kind == "tree"
        if is_dir:
            icon = ft.Icons.FOLDER_OPEN if e.path in self.expanded else ft.Icons.FOLDER
            color = "#f2cc60"
        else:
            icon, color = ft.Icons.DESCRIPTION_OUTLINED, t.MUTED
        return ft.Container(
            padding=ft.Padding.only(left=6 + depth * 18, top=3, bottom=3, right=6), ink=True, border_radius=4,
            on_click=lambda ev, e=e: self._toggle(e),
            content=ft.Row(spacing=6, controls=[
                ft.Icon(icon, size=15, color=color),
                txt(name, size=12, font_family=t.MONO, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS, expand=True),
                *([] if is_dir else [txt(self._size(e.size), size=11, color=t.MUTED)])]))

    @staticmethod
    def _size(n: int) -> str:
        return f"{n} B" if n < 1024 else f"{n / 1024:.1f} KB" if n < 1024 ** 2 else f"{n / 1024 ** 2:.1f} MB"

    def _toggle(self, e: RemoteEntry) -> None:
        if e.kind == "tree":
            self.expanded ^= {e.path}
        elif e.path in self.preview_open:
            self.preview_open.discard(e.path)
        else:
            self.preview_open.add(e.path)
            if e.path not in self.preview_cache:
                self._load_preview(e.path)
        self.render_tree()

    def _load_preview(self, path: str) -> None:
        if not (self.selected and self.branch):
            return
        client, repo, branch = self._api(), self.selected, self.branch

        def work():
            try:
                text = client.file_text(repo.full_name, path, branch)
            except GitHubError as exc:
                return ("err", str(exc))
            return ("bin", "") if text is None else ("ok", text)

        def done(result):
            if self.selected is repo and self.branch == branch:
                self.preview_cache[path] = result
                self.render_tree()

        self._load(f"Opening {path}…", work, done)

    def _preview(self, path: str, depth: int) -> ft.Control:
        kind, text = self.preview_cache.get(path, ("wait", ""))
        if kind == "wait":
            body: list[ft.Control] = [txt("Loading…", size=11, color=t.MUTED)]
        elif kind == "err":
            body = [txt(f"⚠ {text}", size=11, color=t.DEL_FG)]
        elif kind == "bin":
            body = [txt("Binary file", size=11, color=t.MUTED)]
        else:
            lines = text.splitlines()
            body = [txt(line or " ", size=11, font_family=t.MONO, selectable=True) for line in lines[:PREVIEW_LINES]]
            if len(lines) > PREVIEW_LINES:
                body.append(txt(f"… {len(lines) - PREVIEW_LINES} more lines", size=11, color=t.MUTED))
        return ft.Container(margin=ft.Margin.only(left=6 + depth * 18, bottom=4), padding=8, bgcolor=t.BG,
                            border=ft.Border.all(1, t.BORDER), border_radius=6,
                            content=ft.Column(spacing=0, controls=body))

    # ------------------------------------------------------------- local project
    def refresh_local(self, e=None) -> None:
        """Re-read the working copy in the background. Calls made while a read runs are merged into one more."""
        repo = self.get_repo()
        if repo is None:
            self.local, self.local_error = None, None
            self._paint_local()
            self.page.update()
            return
        if self._refreshing:
            self._refresh_again = True
            return
        self._refreshing = True

        def finish(snapshot: RepoSnapshot | None, error: str | None = None) -> None:
            self._refreshing = False
            if repo is self.get_repo():
                self.local, self.local_error = snapshot, error
                self._select_matching_origin()
                self._paint_local()
                self.page.update()
            if self._refresh_again:
                self._refresh_again = False
                self.refresh_local()

        self._spawn(repo.snapshot, lambda snap: finish(snap), lambda msg: finish(None, msg))

    def _target(self) -> str | None:
        """The GitHub branch typed by the user, None = same name as the current branch."""
        return (self.target_field.value or "").strip() or None

    def _target_changed(self, e=None) -> None:
        self.push_rejected = False                          # a different target branch: the old refusal is moot
        self._paint_buttons()
        self.page.update()

    def _origin(self) -> tuple[str | None, str | None]:
        """(origin URL without credentials, 'owner/name' when it is a GitHub repository)."""
        url = self.local.remotes.get("origin") if self.local else None
        return (_hide_credentials(url) if url else None), (parse_github_url(url) if url else None)

    def _paint_local(self) -> None:
        repo, snap = self.get_repo(), self.local
        self.local_title.value = repo.name if repo else "No project open"
        if snap is None:
            self.local_info.value = ""
            self.local_status.value = f"⚠ {self.local_error}" if self.local_error else (
                "Reading git status…" if repo else "")
            self.local_status.color = t.DEL_FG if self.local_error else t.MUTED
            self.link_btn.visible = False
            self._paint_buttons()
            return
        st = snap.status
        url, gh = self._origin()
        branch = st.branch or "detached HEAD"
        self.target_field.hint_text = f"Branch on GitHub (empty = {st.branch or 'current branch'})"
        track = ""
        if st.upstream:
            track = f" · {st.upstream}" + (f" ↑{st.ahead}" if st.ahead else "") + (f" ↓{st.behind}" if st.behind else "")
        remote = f"origin → {gh}" if gh else f"origin → {url}" if url else "no remote yet"
        self.local_info.value = f"branch {branch}{track} · {remote}"
        self.local_status.value = st.summary
        self.local_status.color = t.DEL_FG if st.conflicts else t.TEXT if st.changes else t.ADD_FG
        sel = self.selected
        differs = sel is not None and (gh is None or gh.lower() != sel.full_name.lower())
        self.link_btn.visible = differs
        if differs:
            self.link_btn.content = f"{'Set' if url else 'Link as'} origin → {sel.full_name}"   # Flet 1.x: no .text
        self._paint_buttons()

    def _commit_reason(self) -> str | None:
        if self.local is None:
            return self.local_error or ("Reading git status…" if self.get_repo() else "Open a project first")
        return self.local.commit_reason

    def _push_reason(self) -> str | None:
        if self.local is None:
            return self.local_error or ("Reading git status…" if self.get_repo() else "Open a project first")
        if not self.token:
            return "Connect your GitHub account first"
        url, gh = self._origin()
        if url is not None and gh is None:
            return "origin is not a GitHub repository — link one with the button on the left"
        repo = self.get_repo()
        why = repo.why_cannot_push("origin", self.local.status, self.local.remotes, branch=self._target()) \
            if repo else self.local.push_reason
        if why:
            return why
        match = self._known(gh)
        if match and not match.can_push:
            return f"Your account has no write access to {match.full_name}"
        return None

    def _paint_buttons(self) -> None:
        commit_why, push_why = self._commit_reason(), self._push_reason()
        self.commit_btn.disabled = self.acting or commit_why is not None
        self.push_btn.disabled = self.acting or push_why is not None
        self.link_btn.disabled = self.acting
        self.fix_btn.visible = self._fix_needed()
        self.fix_btn.disabled = self.acting
        self.commit_why.value = commit_why or ""
        extra = ""
        if push_why is None and self.local and self.local.status.changes:
            extra = f"{self.local.status.changes} uncommitted file(s) will not be pushed — commit first"
        self.push_why.value = push_why or extra
        self.push_why.color = "#f2cc60" if push_why else t.MUTED      # a reason must be noticed
        self.commit_why.visible, self.push_why.visible = bool(commit_why), bool(push_why or extra)
        state = (self.push_btn.disabled, push_why, self.commit_btn.disabled, commit_why)
        if state != self._logged_state:                     # one line per change, not one per repaint
            self._logged_state = state
            log.info("buttons: Push %s%s | Commit %s%s | %s", "DISABLED" if self.push_btn.disabled else "enabled",
                     f" ({push_why})" if push_why else (" (acting)" if self.acting else ""),
                     "DISABLED" if self.commit_btn.disabled else "enabled", f" ({commit_why})" if commit_why else "",
                     self._describe_state())

    def _describe_state(self) -> str:
        """The facts the buttons depend on, for the log (never the token itself)."""
        snap = self.local
        if snap is None:
            return f"local=unread({self.local_error or 'reading'}) token={'yes' if self.token else 'no'}"
        st = snap.status
        url, gh = self._origin()
        return (f"token={'yes' if self.token else 'no'} verified={'yes' if self.user else 'no'} "
                f"branch={st.branch} upstream={st.upstream} ahead={st.ahead} behind={st.behind} "
                f"changes={st.changes} target={self._target()} origin={url} github={gh} selected={self.selected.full_name if self.selected else None} "
                f"acting={self.acting}")

    # --------------------------------------------------------------- the buttons
    def commit_all(self, e=None) -> None:
        repo = self.get_repo()
        log.info("Commit clicked: acting=%s blocked_by=%s", self.acting, self._commit_reason())
        if self.acting or repo is None or self.local is None or self._commit_reason():
            return
        n = self.local.status.changes
        message = (self.message_field.value or "").strip() or f"Update {n} file{'s' if n != 1 else ''}"

        def done(short):
            self.message_field.value = ""
            self._ok(f"Committed {short}: {message}")
            self.on_history_changed()

        self._act("Committing…", lambda: repo.commit_all(message), done)

    def push(self, e=None) -> None:
        repo = self.get_repo()
        reason = self._push_reason()
        log.info("Push clicked: acting=%s repo=%s blocked_by=%s | %s", self.acting, repo is not None, reason,
                 self._describe_state())
        if self.acting or repo is None or reason:
            if reason and not self.acting:
                self._notice(f"⚠ Cannot push: {reason}", t.DEL_FG)
                self.page.update()
            return
        token = self.token
        _, gh = self._origin()
        target = self._target()
        save_push_branch(repo.root, target or "")          # remembered for this project

        def done(result):
            self.push_rejected = False
            self._ok(f"{result}" + (f" — github.com/{gh}" if gh else ""))
            self._remember(self._known(gh))
            self.on_history_changed()
            if self.selected and gh and self.selected.full_name.lower() == gh.lower():
                self._load_tree(branches=True, quiet=True)

        self._act("Pushing…", lambda: repo.push("origin", token=token, **({"branch": target} if target else {})),
                  done)

    def link_origin(self, e=None) -> None:
        repo, sel = self.get_repo(), self.selected
        if self.acting or repo is None or sel is None:
            return
        url, _ = self._origin()
        if url is None:
            self._do_link(repo, sel)
            return

        def confirmed(ev):
            self.page.pop_dialog()
            self._do_link(repo, sel)

        self.page.show_dialog(ft.AlertDialog(
            modal=True, title=ft.Text("Change origin?"),
            content=ft.Text(f"origin currently points to\n{url}\n\nIt will be changed to\n{sel.clone_url}"),
            actions=[ft.TextButton("Cancel", on_click=lambda ev: self.page.pop_dialog()),
                     ft.FilledButton("Change origin", on_click=confirmed)]))

    def _do_link(self, repo: GitRepo, sel: RemoteRepo) -> None:
        # plain URL: the token is never stored in git config
        self._act("Linking…", lambda: repo.set_remote("origin", sel.clone_url),
                  lambda _: (self._remember(sel), self._ok(f"origin now points to {sel.full_name}")))

    # ------------------------------------------------------- fix the problem
    def _fix_needed(self) -> bool:
        """Show the button when GitHub refused a push, GitHub is ahead, or a merge/rebase is unfinished."""
        if self.local is None:
            return False
        st = self.local.status
        return bool(self.push_rejected or st.operation or st.conflicts or st.behind)

    def fix_problem(self, e=None) -> None:
        repo = self.get_repo()
        if self.acting or repo is None or self.local is None:
            return
        token, target = self.token, self._target()

        def done(state: SyncState) -> None:
            if repo is not self.get_repo():
                return
            if state.kind in ("in_sync", "missing") and self.push_rejected:
                self.push_rejected = False                  # nothing is wrong any more
                self._paint_buttons()
            self._show_fix_dialog(repo, state)

        self._load("Checking what GitHub has…", lambda: repo.diagnose("origin", token=token, branch=target), done)

    def _close_dialog(self, e=None) -> None:
        self.page.pop_dialog()

    def _show_fix_dialog(self, repo: GitRepo, state: SyncState) -> None:
        options = repo.fix_options(state)
        body: list[ft.Control] = [txt(repo.describe_state(state), size=13, selectable=True)]
        if options:
            body += [txt("Choose how to fix it:", size=12, color=t.MUTED),
                     *[self._fix_card(repo, state, o) for o in options]]
        self.page.show_dialog(ft.AlertDialog(
            modal=True, title=ft.Text(FIX_LABEL),
            content=ft.Column(tight=True, spacing=10, width=540, scroll=ft.ScrollMode.AUTO, controls=body),
            actions=[ft.TextButton("Cancel" if options else "Close", on_click=self._close_dialog)]))

    def _fix_card(self, repo: GitRepo, state: SyncState, option: FixOption) -> ft.Control:
        tag = [txt("recommended", size=11, color=t.ADD_FG)] if option.recommended else \
              [txt("destructive", size=11, color=t.DEL_FG)] if option.risky else []
        return ft.Container(
            ink=True, padding=10, border_radius=8, on_click=lambda e: self._choose_fix(repo, state, option),
            border=ft.Border.all(1, t.DEL_FG if option.risky else t.ACCENT if option.recommended else t.BORDER),
            content=ft.Column(spacing=2, controls=[
                ft.Row(spacing=8, controls=[txt(option.title, size=13, weight=ft.FontWeight.W_700, expand=True), *tag]),
                txt(option.detail, size=12, color=t.MUTED)]))

    def _choose_fix(self, repo: GitRepo, state: SyncState, option: FixOption) -> None:
        self.page.pop_dialog()
        if not option.risky:
            self._run_fix(repo, state, option)
            return
        self.page.show_dialog(ft.AlertDialog(
            modal=True, title=ft.Text("Overwrite GitHub?"),
            content=ft.Text(f"The {state.behind} commit(s) that are only on GitHub's “{state.target}” will be removed "
                            "from that branch. THREADLINE cannot bring them back. Continue?"),
            actions=[ft.TextButton("Cancel", on_click=self._close_dialog),
                     ft.FilledButton("Overwrite GitHub", bgcolor=t.DEL_FG, color="#ffffff",
                                     on_click=lambda e: (self.page.pop_dialog(), self._run_fix(repo, state, option)))]))

    def _run_fix(self, repo: GitRepo, state: SyncState, option: FixOption) -> None:
        token, target = self.token, self._target()
        lease = state.remote_sha if option.key == "force" else None   # "only if GitHub still has what I saw"
        _, gh = self._origin()
        labels = {"merge": "Merging and pushing…", "rebase": "Rebasing and pushing…", "force": "Overwriting GitHub…",
                  "update": "Updating from GitHub…", "continue": "Finishing and pushing…", "abort": "Aborting…"}

        def action():
            return repo.apply_fix(option.key, "origin", token=token, branch=target, lease=lease)

        def done(message):
            self.push_rejected = False
            self._ok(message + (f" — github.com/{gh}" if gh and option.key != "abort" else ""))
            self._remember(self._known(gh))
            self.on_history_changed()
            if self.selected and gh and self.selected.full_name.lower() == gh.lower():
                self._load_tree(branches=True, quiet=True)

        self._act(labels.get(option.key, "Fixing…"), action, done)
