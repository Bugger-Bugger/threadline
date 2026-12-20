"""The GitHub section: link an account, browse repositories and their files,
commit everything and push the current branch to the linked repository."""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from typing import Callable

import flet as ft

from ..core import (GitError, GitHubClient, GitHubError, GitHubUser, GitRepo, RemoteEntry, RemoteRepo,
                    RepoStatus, clear_token, load_token, parse_github_url, parse_repo_ref, save_token)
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
        self.opened: list[RemoteRepo] = []                # public repositories opened by name
        self.other: list[RemoteRepo] = []                 # public repositories of another user
        self.other_login: str | None = None
        self.selected: RemoteRepo | None = None
        self.branch: str | None = None
        self.entries: list[RemoteEntry] = []
        self.truncated = False
        self.expanded: set[str] = set()
        self.preview_open: set[str] = set()
        self.preview_cache: dict[str, tuple[str, str]] = {}
        self.status: RepoStatus | None = None
        self.busy = False
        self._followups: list[Callable[[], None]] = []
        self._progress = ""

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
        self.commit_btn = ft.FilledButton("Commit all", icon=ft.Icons.CHECK, on_click=self.commit_all,
                                          bgcolor=t.ACCENT, color="#04140c")
        self.push_btn = ft.FilledButton("Push to GitHub", icon=ft.Icons.CLOUD_UPLOAD, on_click=self.push,
                                        bgcolor=t.ACCENT, color="#04140c")
        self.link_btn = ft.OutlinedButton("", icon=ft.Icons.LINK, on_click=self.link_origin, visible=False)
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
                ft.Row(spacing=8, wrap=True, controls=[self.commit_btn, self.push_btn, self.link_btn]),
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
        self.refresh_local(update=False)

    # ------------------------------------------------------------------ plumbing
    def _bg(self, label: str, work: Callable[[], object], done: Callable[[object], None] | None = None) -> None:
        """Run `work` off the UI thread (git push and GitHub calls can take seconds)."""
        if self.busy:
            return
        self.busy = True
        self.ring.visible = True
        self._progress = label
        self.notice.value, self.notice.color = label, t.MUTED
        self.render_account()
        self._paint_buttons()
        self.page.update()

        def job():
            try:
                result = work()
            except (GitError, GitHubError) as exc:
                self._finish(error=str(exc))
                return
            except Exception as exc:            # never leave the buttons disabled
                log.exception("GitHub action failed")
                self._finish(error=f"Unexpected error: {exc}")
                return
            try:
                if done:
                    done(result)
            except Exception as exc:
                log.exception("GitHub action: follow-up failed")
                self._finish(error=f"Unexpected error: {exc}")
                return
            self._finish()

        spawn = getattr(self.page, "run_thread", None)
        spawn(job) if spawn else job()

    def _finish(self, error: str | None = None) -> None:
        self.busy = False
        self.ring.visible = False
        if error:
            self.notice.value, self.notice.color = f"⚠ {error}", t.DEL_FG
        elif self.notice.value == self._progress:       # nothing replaced the "Loading…" text: clear it
            self.notice.value = ""
        self.render_account()
        self.refresh_local(update=False)
        self.page.update()
        followups, self._followups = self._followups, []
        for fn in followups:                    # e.g. open the repository that matches origin
            fn()

    def _later(self, fn: Callable[[], None]) -> None:
        """Run `fn` now, or right after the running action finishes."""
        self._followups.append(fn) if self.busy else fn()

    def _api(self) -> GitHubClient:
        return self.client or self.client_factory("")      # no token: public repositories only

    def _known(self, full_name: str | None) -> RemoteRepo | None:
        if not full_name:
            return None
        pool = [*self.repos, *self.opened, *self.other, *([self.selected] if self.selected else [])]
        return next((r for r in pool if r.full_name.lower() == full_name.lower()), None)

    def _ok(self, message: str) -> None:
        self.notice.value, self.notice.color = f"✓ {message}", t.ADD_FG

    # ------------------------------------------------------------------- showing
    def on_show(self) -> None:
        """Called when the GitHub tab is opened."""
        self.refresh_local()
        if self.token and not self.repos_loaded and not self.busy:
            self._load_account()

    def on_repo_changed(self) -> None:
        """A different local repository was opened."""
        self.status = None
        self.message_field.value = ""
        self.notice.value = ""
        self.refresh_local(update=False)
        self._later(self._select_matching_origin)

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
                txt("Token saved — checking…" if self.busy else "Token saved but not verified", size=13, expand=True),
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
        if not token:
            self.notice.value, self.notice.color = "⚠ Paste a token first", t.DEL_FG
            self.page.update()
            return
        client = self.client_factory(token)

        def work():
            return client.user(), client.repos()

        def done(result):
            user, repos = result
            save_token(token)
            self.token, self.client, self.user = token, client, user
            self.token_field.value = ""
            self._set_repos(repos)
            self._ok(f"Connected as {user.login} · {len(repos)} repositories")

        self._bg("Checking the token…", work, done)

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

        self._bg("Loading your repositories…", work, done)

    def disconnect(self, e=None) -> None:
        clear_token()
        self.token = self.client = self.user = None
        self.repos, self.repos_loaded, self.selected = [], False, None
        self.entries, self.branch = [], None
        self.render_account(); self.render_repos(); self.render_repo_header(); self.render_tree()
        self.notice.value, self.notice.color = "Disconnected — the saved token was deleted", t.MUTED
        self.refresh_local()

    def _set_repos(self, repos: list[RemoteRepo]) -> None:
        self.repos, self.repos_loaded = repos, True
        self.render_account()
        self.render_repos()
        self._later(self._select_matching_origin)

    # -------------------------------------------------------------- repositories
    def render_repos(self) -> None:
        needle = (self.filter_field.value or "").strip().lower()
        rows: list[ft.Control] = []
        if self.other_login:
            source = self.other
            rows.append(ft.Container(padding=ft.Padding.symmetric(horizontal=12, vertical=4), content=ft.Row(
                controls=[txt(f"Public repositories of {self.other_login}", size=12, color=t.MUTED, expand=True),
                          ft.TextButton("← back", on_click=self.back_to_account)])))
        else:
            mine = {r.full_name.lower() for r in self.repos}
            source = [*[r for r in self.opened if r.full_name.lower() not in mine], *self.repos]
        for r in source:
            if needle and needle not in r.full_name.lower() and needle not in (r.description or "").lower():
                continue
            on = self.selected is not None and r.full_name == self.selected.full_name
            rows.append(ft.Container(
                padding=ft.Padding.symmetric(horizontal=12, vertical=6), ink=True,
                bgcolor=t.SELECT_BG if on else None, on_click=lambda e, r=r: self.select_repo(r),
                content=ft.Column(spacing=2, controls=[
                    ft.Row(spacing=6, controls=[
                        ft.Icon(ft.Icons.LOCK_OUTLINE if r.private else ft.Icons.PUBLIC, size=14, color=t.MUTED),
                        txt(r.full_name, size=13, weight=ft.FontWeight.W_600, no_wrap=True,
                            overflow=ft.TextOverflow.ELLIPSIS, expand=True),
                        *([txt("archived", size=10, color="#f2cc60")] if r.archived else []),
                        *([txt("read-only", size=10, color=t.MUTED)] if not r.can_push else [])]),
                    *([txt(r.description, size=11, color=t.MUTED, no_wrap=True,
                           overflow=ft.TextOverflow.ELLIPSIS)] if r.description else [])])))
        if not any(isinstance(c, ft.Container) and c.on_click for c in rows):
            msg = ("No repositories match" if source else "Connect your account, or open a public repository above"
                   if not self.user else "This account has no repositories")
            rows.append(ft.Container(txt(msg, size=12, color=t.MUTED), padding=12))
        self.repo_list.controls = rows
        refresh(self.repo_list)

    def open_public(self, e=None) -> None:
        """Open a public repository by name or link, or list the public repositories of a user."""
        ref = parse_repo_ref(self.open_field.value or "")
        if ref is None:
            self.notice.value, self.notice.color = "⚠ Type owner/name, a github.com link, or a user name", t.DEL_FG
            self.page.update()
            return
        kind, name = ref
        api = self._api()

        if kind == "repo":
            def done(repo):
                self.opened = [repo, *[r for r in self.opened if r.full_name != repo.full_name]][:20]
                self.other_login = None
                self.open_field.value = ""
                self.render_repos()
                self._later(lambda: self.select_repo(repo))

            self._bg(f"Looking for {name}…", lambda: api.repo(name), done)
        else:
            def done(repos):
                self.other, self.other_login = repos, name
                self.open_field.value = ""
                self.render_repos()
                self._ok(f"{len(repos)} public repositories of {name}")

            self._bg(f"Looking for {name}…", lambda: api.user_repos(name), done)

    def back_to_account(self, e=None) -> None:
        self.other, self.other_login = [], None
        self.render_repos()

    def select_repo(self, repo: RemoteRepo, branch: str | None = None) -> None:
        if self.busy:
            return
        self.selected = repo
        self.branch = branch or repo.default_branch
        self.entries, self.expanded, self.preview_open, self.preview_cache = [], set(), set(), {}
        self.render_repos(); self.render_repo_header(); self.render_tree()
        self.refresh_local(update=False)
        self._load_tree(branches=True)

    def _select_matching_origin(self) -> None:
        """When the local project's origin is one of the account's repositories, show that one."""
        repo = self.get_repo()
        if not (repo and self.repos):
            return
        origin = repo.remotes().get("origin")
        full = parse_github_url(origin) if origin else None
        match = next((r for r in self.repos if full and r.full_name.lower() == full.lower()), None)
        if match and (self.selected is None or self.selected.full_name != match.full_name):
            self.select_repo(match)

    def _load_tree(self, branches: bool = False) -> None:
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

        self._bg(f"Reading {repo.full_name}@{branch}…", work, done)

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

        self._bg(f"Opening {path}…", work, done)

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
    def refresh_local(self, e=None, update: bool = True) -> None:
        repo = self.get_repo()
        if repo is None:
            self.status = None
            self.local_title.value, self.local_info.value, self.local_status.value = "No project open", "", ""
            self._paint_buttons()
        else:
            self.local_title.value = repo.name
            try:
                self.status = repo.status()
            except GitError as exc:
                self.status = None
                self.local_status.value, self.local_status.color = f"⚠ {exc}", t.DEL_FG
            else:
                self._paint_local(repo, self.status)
        if update:
            self.page.update()

    def _origin(self, repo: GitRepo) -> tuple[str | None, str | None]:
        """(origin URL without credentials, 'owner/name' when it is a GitHub repository)."""
        url = repo.remotes().get("origin")
        return (_hide_credentials(url) if url else None), (parse_github_url(url) if url else None)

    def _paint_local(self, repo: GitRepo, st: RepoStatus) -> None:
        url, gh = self._origin(repo)
        branch = st.branch or "detached HEAD"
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
            self.link_btn.text = f"{'Set' if url else 'Link as'} origin → {sel.full_name}"
        self._paint_buttons()

    def _commit_reason(self) -> str | None:
        repo, st = self.get_repo(), self.status
        if repo is None or st is None:
            return "Open a project first"
        return repo.why_cannot_commit(st)

    def _push_reason(self) -> str | None:
        repo, st = self.get_repo(), self.status
        if repo is None or st is None:
            return "Open a project first"
        if not self.token:
            return "Connect your GitHub account first"
        url, gh = self._origin(repo)
        if url is not None and gh is None:
            return "origin is not a GitHub repository — link one with the button on the left"
        reason = repo.why_cannot_push("origin", st)
        if reason:
            return reason
        match = self._known(gh)
        if match and not match.can_push:
            return f"Your account has no write access to {match.full_name}"
        return None

    def _paint_buttons(self) -> None:
        commit_why, push_why = self._commit_reason(), self._push_reason()
        self.commit_btn.disabled = self.busy or commit_why is not None
        self.push_btn.disabled = self.busy or push_why is not None
        self.link_btn.disabled = self.busy
        self.commit_why.value = commit_why or ""
        extra = ""
        if push_why is None and self.status and self.status.changes:
            extra = f"{self.status.changes} uncommitted file(s) will not be pushed — commit first"
        self.push_why.value = push_why or extra
        self.commit_why.visible, self.push_why.visible = bool(commit_why), bool(push_why or extra)

    # --------------------------------------------------------------- the buttons
    def commit_all(self, e=None) -> None:
        repo, st = self.get_repo(), self.status
        if self.busy or repo is None or st is None or self._commit_reason():
            return
        n = st.changes
        message = (self.message_field.value or "").strip() or f"Update {n} file{'s' if n != 1 else ''}"

        def done(short):
            self.message_field.value = ""
            self._ok(f"Committed {short}: {message}")
            self.on_history_changed()

        self._bg("Committing…", lambda: repo.commit_all(message), done)

    def push(self, e=None) -> None:
        repo = self.get_repo()
        if self.busy or repo is None or self._push_reason():
            return
        token = self.token
        _, gh = self._origin(repo)

        def done(result):
            self._ok(f"{result}" + (f" — github.com/{gh}" if gh else ""))
            self.on_history_changed()
            if self.selected and gh and self.selected.full_name.lower() == gh.lower():
                self._load_tree()

        self._bg("Pushing…", lambda: repo.push("origin", token=token), done)

    def link_origin(self, e=None) -> None:
        repo, sel = self.get_repo(), self.selected
        if self.busy or repo is None or sel is None:
            return
        url, _ = self._origin(repo)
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
        repo.set_remote("origin", sel.clone_url)       # plain URL: the token is never stored in git config
        self._ok(f"origin now points to {sel.full_name}")
        self.refresh_local()
