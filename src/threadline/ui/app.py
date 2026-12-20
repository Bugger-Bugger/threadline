"""THREADLINE prototype UI (Flet). One window, two views: History and Explorer."""
from __future__ import annotations

import logging
from pathlib import Path

import flet as ft

from ..core import Commit, FileDiff, GitError, GitRepo, find_git, group_by_day, layout_graph
from ..core.recent import add_recent, clear_recent, load_recent
from . import theme as t
from .board_view import BoardView
from .common import refresh as _refresh, txt as _txt
from .github_view import GitHubPanel
from .graph_view import graph_cell
from .split_pane import SplitPane
from .tree_view import TreeView

log = logging.getLogger("threadline")

MAX_DIFF_LINES = 300   # per expanded file
MAX_FILES_SHOWN = 100  # per commit
TREE_LIMIT = 2000      # the Tree reads far more history than the list, to start at the real first commit


def _ref_chip(ref: str) -> ft.Container:
    is_head = ref.startswith("HEAD")
    is_tag = ref.startswith("tag:")
    color = t.ACCENT if is_head else ("#f2cc60" if is_tag else "#58a6ff")
    label = ref.replace("HEAD -> ", "").replace("tag: ", "")
    return ft.Container(
        content=_txt(label, size=11, color=color, weight=ft.FontWeight.W_600),
        padding=ft.Padding.symmetric(horizontal=6, vertical=1),
        border=ft.Border.all(1, color), border_radius=8,
    )


class ThreadlineApp:
    def __init__(self, page: ft.Page, repo_path: str | None = None):
        self.page = page
        self.repo: GitRepo | None = None
        self.commits: list[Commit] = []
        self.selected: Commit | None = None
        self.row_boxes: dict[str, ft.Container] = {}
        self.view = "history"
        self.explorer_file: str | None = None
        self._explorer_for: str | None = None      # commit the Explorer is currently drawn for

        page.title = "THREADLINE"
        page.theme_mode = ft.ThemeMode.DARK
        page.bgcolor = t.BG
        page.padding = 0

        # A native folder dialog only exists in the desktop app; in a browser the user types a path.
        self.can_browse = not getattr(page, "web", False)
        self.picker = ft.FilePicker() if self.can_browse else None
        if self.picker is not None:
            page.services.append(self.picker)

        self.path_field = ft.TextField(
            value=repo_path or "", hint_text="Path to a git repository", expand=True, dense=True,
            text_size=13, border_color=t.BORDER, color=t.TEXT, on_submit=lambda e: self.open_repo())
        self.welcome_field = ft.TextField(
            hint_text="…or paste a folder path and press Enter", width=460, text_size=13,
            border_color=t.BORDER, color=t.TEXT, on_submit=lambda e: self.open_repo(self.welcome_field.value))
        self.welcome_error = _txt("", size=12, color=t.DEL_FG)
        self.welcome_recent = ft.Column(spacing=4)
        self.status = _txt("", size=12, color=t.MUTED)
        self.tab_history = self._tab_button("History", "history")
        self.tab_explorer = self._tab_button("Explorer", "explorer")
        self.tab_github = self._tab_button("GitHub", "github", ft.Icons.CLOUD_OUTLINED)

        self.list_view = ft.ListView(expand=True, spacing=0)
        self.details = ft.ListView(expand=True, spacing=8)
        self.explorer_tree = ft.ListView(expand=True, spacing=0)
        self.explorer_code = ft.ListView(expand=True, spacing=0)

        self.board = BoardView(on_select=self.select)      # the Timeline: one card per day
        self.tree = TreeView(on_select=self.select)        # the Tree: connected graph, oldest commit first
        self._tree_stale = True                            # the Tree is built when it is first shown
        self.layout_mode = "list"
        self.mode_list = ft.TextButton("List", icon=ft.Icons.VIEW_LIST, on_click=lambda e: self.set_layout("list"))
        self.mode_timeline = ft.TextButton("Timeline", icon=ft.Icons.TIMELINE, on_click=lambda e: self.set_layout("timeline"))
        self.mode_tree = ft.TextButton("Tree", icon=ft.Icons.ACCOUNT_TREE, on_click=lambda e: self.set_layout("tree"))
        self.left_content = ft.Container(self.list_view, expand=True)
        left_pane = ft.Column(expand=True, spacing=0, controls=[
            ft.Container(ft.Row(spacing=4, controls=[self.mode_list, self.mode_timeline, self.mode_tree]),
                         padding=ft.Padding.symmetric(horizontal=8), bgcolor=t.BG),
            self.left_content,
        ])

        # Both screens are two panes with a draggable divider: drag it to resize them.
        self.history_split = SplitPane(
            page, left_pane, ft.Container(self.details, padding=14), left_width=560,
            min_left=260, min_right=320, left_bg=t.BG, right_bg=t.PANEL)
        self.explorer_split = SplitPane(
            page, ft.Container(self.explorer_tree, padding=4), ft.Container(self.explorer_code, padding=8),
            left_width=300, min_left=160, min_right=300, left_bg=t.BG, right_bg=t.PANEL)
        self.history_view = self.history_split.control
        self.explorer_view = self.explorer_split.control
        self.github = GitHubPanel(page, lambda: self.repo, on_history_changed=self.refresh_history)
        self.github_view = self.github.control
        page.on_resize = lambda e: (self.history_split.clamp(), self.explorer_split.clamp(),
                                    self.github.split.clamp())
        self.body = ft.Container(content=self.history_view, expand=True)

        self.main_layout = ft.Column(expand=True, spacing=0, controls=[
            self._header(), ft.Divider(height=1, color=t.BORDER), self.body,
            ft.Divider(height=1, color=t.BORDER),
            ft.Container(self.status, padding=ft.Padding.symmetric(horizontal=14, vertical=6)),
        ])
        self.root = ft.Container(expand=True)
        page.add(self.root)
        if repo_path:
            self.open_repo(repo_path)
        else:
            self.show_welcome()

    # ----------------------------------------------------------------- chrome
    def _header(self) -> ft.Control:
        logo = ft.Row(spacing=8, controls=[
            ft.Icon(ft.Icons.ACCOUNT_TREE, color=t.ACCENT, size=22),
            _txt("THREADLINE", size=16, weight=ft.FontWeight.W_800),
        ])
        return ft.Container(
            padding=ft.Padding.symmetric(horizontal=14, vertical=10), bgcolor=t.PANEL,
            content=ft.Row(spacing=12, controls=[
                logo, self.path_field,
                *([ft.FilledButton("Browse…", icon=ft.Icons.FOLDER_OPEN, on_click=self.browse,
                                   bgcolor=t.ACCENT, color="#04140c")] if self.can_browse else []),
                ft.OutlinedButton("Open", on_click=lambda e: self.open_repo()),
                self.tab_history, self.tab_explorer, self.tab_github,
            ]))

    def _tab_button(self, label: str, key: str, icon=None) -> ft.TextButton:
        return ft.TextButton(label, icon=icon, on_click=lambda e: self.switch(key))

    def _paint_tabs(self):
        for btn, key in ((self.tab_history, "history"), (self.tab_explorer, "explorer"),
                         (self.tab_github, "github")):
            btn.style = ft.ButtonStyle(color=t.ACCENT if self.view == key else t.MUTED)

    def _paint_modes(self):
        for btn, key in ((self.mode_list, "list"), (self.mode_timeline, "timeline"), (self.mode_tree, "tree")):
            btn.style = ft.ButtonStyle(color=t.ACCENT if self.layout_mode == key else t.MUTED)

    def set_layout(self, mode: str):
        """Left pane of the History view: commit list, Timeline (days) or Tree (connected graph)."""
        self.layout_mode = mode
        if mode == "tree" and self._tree_stale:
            self.render_tree()
        self.left_content.content = {"list": self.list_view, "timeline": self.board.view,
                                     "tree": self.tree.view}[mode]
        self._paint_modes()
        self.page.update()

    def switch(self, key: str):
        self.view = key
        self.body.content = {"history": self.history_view, "explorer": self.explorer_view,
                             "github": self.github_view}[key]
        self._paint_tabs()
        if key == "explorer" and (not self.selected or self._explorer_for != self.selected.hash):
            self.render_explorer(update=False)     # redrawn only when the commit changed: quick tab flips stay cheap
        elif key == "github":
            self.github.on_show()
        self.page.update()

    def say(self, message: str):
        self.status.value = message
        self.page.update()

    # ------------------------------------------------------------ welcome screen
    def show_welcome(self):
        try:
            find_git()
        except GitError as exc:
            self.welcome_error.value = f"⚠ {exc}"
        self.welcome_recent.controls = [
            ft.TextButton(p, icon=ft.Icons.FOLDER_OUTLINED, on_click=lambda e, p=p: self.open_repo(p))
            for p in load_recent()
        ]
        recent_title = [ft.Row(alignment=ft.MainAxisAlignment.CENTER, spacing=4, controls=[
            _txt("Recent", size=12, color=t.MUTED),
            ft.TextButton("Clear", icon=ft.Icons.DELETE_OUTLINE, on_click=self.clear_recent_click)])] \
            if self.welcome_recent.controls else []
        browse = ft.FilledButton(
            "Open repository", icon=ft.Icons.FOLDER_OPEN, on_click=self.browse, bgcolor=t.ACCENT,
            color="#04140c", height=48) if self.can_browse else None
        self.root.content = ft.Container(expand=True, alignment=ft.Alignment.CENTER, content=ft.Column(
            horizontal_alignment=ft.CrossAxisAlignment.CENTER, alignment=ft.MainAxisAlignment.CENTER,
            scroll=ft.ScrollMode.AUTO, spacing=14, controls=[
                ft.Icon(ft.Icons.ACCOUNT_TREE, color=t.ACCENT, size=56),
                _txt("THREADLINE", size=30, weight=ft.FontWeight.W_800),
                _txt("Explore the history of your project", size=14, color=t.MUTED),
                ft.Container(height=8),
                *([browse] if browse else []),
                self.welcome_field,
                self.welcome_error,
                *recent_title,
                self.welcome_recent,
            ]))
        self.page.update()

    def clear_recent_click(self, e=None):
        """Forget the list of recently opened projects (the projects themselves are not touched)."""
        clear_recent()
        self.show_welcome()

    async def browse(self, e=None):
        """Native folder dialog (desktop). The chosen folder is opened right away."""
        if self.picker is None:
            return
        path = await self.picker.get_directory_path(dialog_title="Choose a Git repository folder")
        if path:
            self.open_repo(path)

    # ------------------------------------------------------------ open a repo
    def _fail(self, message: str):
        if self.repo is None:                  # still on the welcome screen
            self.welcome_error.value = f"⚠ {message}"
            self.page.update()
        else:
            self.say(f"⚠ {message}")

    def open_repo(self, path: str | None = None):
        raw = (path if path is not None else self.path_field.value).strip()
        if not raw:
            self._fail("Choose a folder first")
            return
        try:
            repo = GitRepo(Path(raw).expanduser())
        except (GitError, OSError) as exc:
            self._fail(str(exc))
            return
        self.repo = repo
        add_recent(repo.root)
        self.path_field.value = str(repo.root)
        self.welcome_error.value = ""
        self.commits = repo.commits(limit=300)
        self.selected = None
        self.view = "history"
        self.body.content = self.history_view
        self._paint_tabs()
        self.render_list()
        self.details.controls = [_txt("Select a commit to see its changes", color=t.MUTED)]
        branches = [b for b in repo.branches() if not b.is_remote]
        self.status.value = f"{repo.name} · {len(self.commits)} commits · {len(branches)} branches"
        self.root.content = self.main_layout
        self.page.update()
        if self.commits:
            self.select(self.commits[0])
        self.github.on_repo_changed()

    def refresh_history(self):
        """Re-read the history after a commit or push made from the GitHub tab (keeps the current view)."""
        if self.repo is None:
            return
        self.commits = self.repo.commits(limit=300)
        self.render_list()
        branches = [b for b in self.repo.branches() if not b.is_remote]
        self.status.value = f"{self.repo.name} · {len(self.commits)} commits · {len(branches)} branches"
        if self.commits:
            self.select(self.commits[0])

    # ------------------------------------------------------------ history list
    def render_list(self):
        rows, lanes = layout_graph(self.commits)
        self.row_boxes.clear()
        self.board.render(group_by_day(self.commits), rows, self.repo.stats(300) if self.repo else {})
        self._tree_stale = True
        if self.layout_mode == "tree":          # reopening a repository while the Tree is on screen
            self.render_tree()
        self._paint_modes()
        items = []
        for row in rows:
            c = row.commit
            info = ft.Row(spacing=6, expand=True, controls=[
                *[_ref_chip(r) for r in c.refs[:3]],
                _txt(c.subject, size=13, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS, expand=True),
                _txt(c.short, size=11, color=t.MUTED, font_family=t.MONO),
                _txt(c.date.strftime("%d %b"), size=11, color=t.MUTED),
            ])
            box = ft.Container(
                height=t.ROW_HEIGHT, padding=ft.Padding.only(left=8, right=10),
                on_click=lambda e, c=c: self.select(c),
                content=ft.Row(spacing=6, controls=[graph_cell(row, lanes), info]),
            )
            self.row_boxes[c.hash] = box
            items.append(box)
        self.list_view.controls = items

    def render_tree(self):
        """(Re)build the Tree from the whole history (up to TREE_LIMIT); HEAD's line gets the left column."""
        assert self.repo
        history = self.repo.commits(limit=TREE_LIMIT)
        head = next((c.hash for c in history if any(r.startswith("HEAD") for r in c.refs)), None)
        self.tree.show(history, head=head, selected=self.selected.hash if self.selected else None)
        self._tree_stale = False

    def select(self, commit: Commit):
        prev = self.selected
        self.selected = commit
        # Colors are set on both panes; only the visible one is pushed to the screen now,
        # the hidden one is synced by the page.update() in set_layout().
        if prev and prev.hash in self.row_boxes:
            self.row_boxes[prev.hash].bgcolor = None
            _refresh(self.row_boxes[prev.hash])
        if commit.hash in self.row_boxes:
            self.row_boxes[commit.hash].bgcolor = t.SELECT_BG
            _refresh(self.row_boxes[commit.hash])
        self.board.mark(commit.hash)
        self.tree.mark(commit.hash)
        try:
            self.render_details(commit)
            if self.view == "explorer":
                self.render_explorer()
        except Exception as exc:  # never let one bad commit kill the window
            log.exception("Failed to show commit %s", commit.hash)
            self.details.controls = [_txt(f"⚠ Could not display this commit: {exc}", color=t.DEL_FG)]
            _refresh(self.details)

    # ---------------------------------------------------------- commit details
    def render_details(self, c: Commit):
        assert self.repo
        try:
            files = self.repo.diff(c.hash)
        except GitError as exc:
            self.details.controls = [_txt(f"⚠ {exc}")]
            _refresh(self.details)
            return
        adds = sum(f.additions for f in files)
        dels = sum(f.deletions for f in files)
        parents = ", ".join(p[:7] for p in c.parents) or "—"
        ctrls: list[ft.Control] = [
            _txt(c.subject, size=18, weight=ft.FontWeight.W_700, selectable=True),
            ft.Row(wrap=True, spacing=14, controls=[
                _txt(f"{c.author}", size=12, color=t.MUTED),
                _txt(c.date.strftime("%Y-%m-%d %H:%M"), size=12, color=t.MUTED),
                _txt(c.short, size=12, color=t.ACCENT, font_family=t.MONO),
                _txt(f"parents: {parents}", size=12, color=t.MUTED, font_family=t.MONO),
                *([_txt("merge", size=12, color="#d2a8ff")] if c.is_merge else []),
            ]),
            ft.Row(spacing=10, controls=[
                _txt(f"{len(files)} files", size=12, color=t.MUTED),
                _txt(f"+{adds}", size=12, color=t.ADD_FG, weight=ft.FontWeight.W_700),
                _txt(f"−{dels}", size=12, color=t.DEL_FG, weight=ft.FontWeight.W_700),
            ]),
            ft.Divider(height=1, color=t.BORDER),
        ]
        for n, f in enumerate(files[:MAX_FILES_SHOWN]):
            small = f.additions + f.deletions <= 150
            ctrls.append(self._file_block(f, expanded=(n == 0 and small)))
        if len(files) > MAX_FILES_SHOWN:
            ctrls.append(_txt(f"… and {len(files) - MAX_FILES_SHOWN} more files", size=12, color=t.MUTED))
        self.details.controls = ctrls
        _refresh(self.details)

    def _file_block(self, f: FileDiff, expanded: bool = False) -> ft.Control:
        """A file header; its diff lines are built only when the user opens it."""
        color = {"A": t.ADD_FG, "D": t.DEL_FG}.get(f.status, "#f2cc60")
        body = ft.Column(spacing=0, visible=False)
        chevron = ft.Icon(ft.Icons.CHEVRON_RIGHT, size=18, color=t.MUTED)

        def toggle(e=None):
            if not body.controls:
                body.controls = self._diff_controls(f)
            body.visible = not body.visible
            chevron.name = ft.Icons.EXPAND_MORE if body.visible else ft.Icons.CHEVRON_RIGHT
            _refresh(block)

        title = ft.Row(spacing=8, controls=[
            chevron,
            ft.Container(_txt(f.status, size=11, color="#04140c", weight=ft.FontWeight.W_800),
                         bgcolor=color, border_radius=4, padding=ft.Padding.symmetric(horizontal=5)),
            ft.Container(_txt(f.path, size=13, font_family=t.MONO, no_wrap=True,
                              overflow=ft.TextOverflow.ELLIPSIS), expand=True, on_click=toggle),
            _txt(f"+{f.additions}", size=12, color=t.ADD_FG),
            _txt(f"−{f.deletions}", size=12, color=t.DEL_FG),
            ft.IconButton(ft.Icons.HISTORY, icon_size=18, icon_color=t.MUTED, tooltip="File history",
                          on_click=lambda e, p=f.path: self.show_file_history(p)),
        ])
        block = ft.Container(
            bgcolor=t.BG, border=ft.Border.all(1, t.BORDER), border_radius=8, padding=8,
            content=ft.Column(spacing=4, controls=[title, body]),
        )
        if expanded:
            body.controls = self._diff_controls(f)
            body.visible = True
            chevron.name = ft.Icons.EXPAND_MORE
        return block

    @staticmethod
    def _diff_controls(f: FileDiff) -> list[ft.Control]:
        if f.binary:
            return [_txt("Binary file", size=12, color=t.MUTED)]
        out: list[ft.Control] = []
        shown = 0
        for h in f.hunks:
            if shown >= MAX_DIFF_LINES:
                break
            out.append(_txt(h.header, size=11, color="#58a6ff", font_family=t.MONO))
            for l in h.lines:
                if shown >= MAX_DIFF_LINES:
                    break
                shown += 1
                out.append(ThreadlineApp._diff_line(l))
        total = sum(len(h.lines) for h in f.hunks)
        if total > shown:
            out.append(_txt(f"… {total - shown} more lines not shown", size=11, color=t.MUTED))
        return out

    @staticmethod
    def _diff_line(l) -> ft.Control:
        bg = {"add": t.ADD_BG, "del": t.DEL_BG}.get(l.kind)
        fg = {"add": t.ADD_FG, "del": t.DEL_FG}.get(l.kind, t.TEXT)
        sign = {"add": "+", "del": "−"}.get(l.kind, " ")
        return ft.Container(bgcolor=bg, padding=ft.Padding.symmetric(horizontal=4), content=ft.Row(
            spacing=6, controls=[
                _txt(str(l.old_no or ""), size=11, color=t.MUTED, font_family=t.MONO, width=34,
                     text_align=ft.TextAlign.RIGHT),
                _txt(str(l.new_no or ""), size=11, color=t.MUTED, font_family=t.MONO, width=34,
                     text_align=ft.TextAlign.RIGHT),
                _txt(f"{sign} {l.text}", size=12, color=fg, font_family=t.MONO, selectable=True),
            ]))

    # ------------------------------------------------------------ file history
    def show_file_history(self, path: str):
        assert self.repo
        hist = self.repo.file_history(path)
        items: list[ft.Control] = [
            ft.Row(controls=[
                ft.Icon(ft.Icons.HISTORY, color=t.ACCENT, size=18),
                _txt(f"History of {path}", size=15, weight=ft.FontWeight.W_700, font_family=t.MONO),
                ft.TextButton("← back to commit", on_click=lambda e: self.select(self.selected) if self.selected else None),
            ]),
            _txt(f"{len(hist)} commits touched this file", size=12, color=t.MUTED),
        ]
        for c in hist:
            items.append(ft.Container(
                padding=8, border_radius=6, bgcolor=t.BG, ink=True,
                on_click=lambda e, c=c: self._jump(c),
                content=ft.Row(spacing=10, controls=[
                    _txt(c.short, size=12, color=t.ACCENT, font_family=t.MONO),
                    _txt(c.subject, size=13, expand=True, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                    _txt(c.date.strftime("%Y-%m-%d"), size=11, color=t.MUTED),
                ])))
        self.details.controls = items
        _refresh(self.details)

    def _jump(self, c: Commit):
        if c.hash in self.row_boxes:
            self.select(c)
        else:
            self.say("That commit is outside the loaded range")

    # ---------------------------------------------------------------- explorer
    def render_explorer(self, update: bool = True):
        if not (self.repo and self.selected):
            return
        c = self.selected
        self._explorer_for = c.hash
        paths = self.repo.tree(c.hash)
        self.explorer_tree.controls = [
            ft.Container(
                padding=ft.Padding.symmetric(horizontal=8, vertical=4), border_radius=4, ink=True,
                bgcolor=t.SELECT_BG if p == self.explorer_file else None,
                on_click=lambda e, p=p: self.open_explorer_file(p),
                content=ft.Row(spacing=6, controls=[
                    ft.Icon(ft.Icons.DESCRIPTION_OUTLINED, size=14, color=t.MUTED),
                    _txt(p, size=12, font_family=t.MONO, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS, expand=True),
                ]))
            for p in paths
        ]
        if self.explorer_file in paths:
            self.open_explorer_file(self.explorer_file, rebuild_tree=False, update=update)
        else:
            self.explorer_file = None
            self.explorer_code.controls = [_txt(f"Project at {c.short} — {len(paths)} files. Pick a file.", color=t.MUTED)]
            if update:
                self.page.update()

    def open_explorer_file(self, path: str, rebuild_tree: bool = True, update: bool = True):
        assert self.repo and self.selected
        self.explorer_file = path
        text = self.repo.read_file(self.selected.hash, path)
        if text is None:
            self.explorer_code.controls = [_txt("Binary file", color=t.MUTED)]
        else:
            self.explorer_code.controls = [
                ft.Row(spacing=8, controls=[
                    _txt(str(i), size=11, color=t.MUTED, font_family=t.MONO, width=36, text_align=ft.TextAlign.RIGHT),
                    _txt(line, size=12, font_family=t.MONO, selectable=True),
                ]) for i, line in enumerate(text.splitlines()[:1500], 1)
            ]
        if rebuild_tree:
            self.render_explorer(update=update)
        elif update:
            self.page.update()


def build(page: ft.Page, repo_path: str):
    ThreadlineApp(page, repo_path)
