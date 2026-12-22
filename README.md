# 🧵 THREADLINE

**Explore the history of your project — not just the files.**

THREADLINE turns a Git repository into something you can *read*: a colored branch tree,
a commit explorer, per-file history and line-by-line diffs. It reads Git history directly
(no filesystem watching), so what you see is exactly what happened.

> Status: **v0.1 prototype** — read-only, desktop + web via [Flet](https://flet.dev). Mobile is on the roadmap.

## Features

| | Feature | State |
|---|---|---|
| 🌿 | **Git History** – commits across all branches | ✅ prototype |
| 🌳 | **Branch Tree** – lanes, branch points, merges drawn as rings | ✅ prototype |
| 🧱 | **Timeline** – the project by day: a card per day branching into that day's commits; zoom with the wheel, drag to move | ✅ prototype |
| 🕸 | **Tree** – the history as one connected tree that starts at the oldest commit: main line on the left, branches fork to the right, merges dashed. *Simplified* folds long plain stretches into one box (click to open) | ✅ prototype |
| ↔ | **Resizable panes** – drag the divider between panes | ✅ prototype |
| 🗂 | **Commit Explorer** – browse the whole project as it was at any commit | ✅ prototype |
| 📜 | **File History** – every commit that touched a file (follows renames) | ✅ prototype |
| ± | **Line Diff** – added / removed lines with old and new line numbers | ✅ prototype |
| 🐙 | **GitHub** – link your account with a token, browse your repositories and their file tree (any branch, file preview), **Commit all** (checked against `git status` first) and **Push** to the linked repository | ✅ prototype |
| ⬇ | GitHub: clone a repository, create a new one and publish the current project | 🛠 planned |

## Quick start

```bash
git clone <this repo> && cd threadline
python -m venv .venv && source .venv/bin/activate
pip install -e ".[web]"

python -m threadline          # opens the app — then click “Open repository” and pick a folder
```

That's it: the repository is chosen **inside the app** (folder dialog, a pasted path, or the recent list).
Optionally pass a path to open it straight away: `python -m threadline /path/to/repo`.

Running in a browser (e.g. from a phone or a cloud IDE, where a native folder dialog isn't available):

```bash
python -m threadline --web    # then open http://localhost:8550 and paste a folder path
```

Requirements: Python 3.10+ and `git` on your `PATH`.

## GitHub

Open the **GitHub** tab and paste a personal access token (the *Create a token ↗* button opens the right page
with the `repo` scope selected; a fine-grained token needs *Contents: read & write*).
The token is kept in `~/.threadline/github.json` (readable by your user only) and *Disconnect* deletes it.

- **Public projects** – no account needed: type `owner/name`, paste a github.com link, or a user name (lists their public
  repositories) into the field above the list. Opened projects stay at the top of the list. Anonymous GitHub access is
  limited to 60 requests per hour; connect a token for more.
- **Repositories** – everything your account can see, with a filter. Click one to browse its files on any branch;
  click a file to preview it.
- **Commit all** – runs `git add -A` + `git commit`. The button is enabled only when `git status` says it can work
  (there are changes, no unresolved conflicts, no merge/rebase in progress, HEAD is on a branch, git knows who you are).
  The message field is optional — empty means “Update N files”.
- **Push to GitHub** – pushes the current branch to `origin` and sets it as upstream. Enabled when origin is a GitHub
  repository you can write to and there is something to push. *Link as origin → owner/repo* points the project at
  the repository selected on the left (asks before replacing an existing origin).
- **Saved repositories** – a repository you open by name (or a public one of another user) is remembered **once**
  (`~/.threadline/github_history.json`, your user only; names and descriptions, no token) and stays at the top of the
  list as *Saved*. Repositories of your connected account are never saved or listed twice. ✕ forgets one, *Forget all*
  empties the list (after a confirmation; nothing is deleted on GitHub). A saved private repository needs the account.
  The *Recent* list of local projects on the start screen has its own **Clear** button.
- **Branch on GitHub** – the field above the buttons chooses where *Push* sends the commits: type a name (e.g.
  `feature/login`; it is created if it does not exist) or leave it empty to use the current branch's name. The choice is
  remembered per project.
- **Fix the problem** – appears when GitHub refused a push (“the remote has commits you do not have”), when GitHub is
  ahead of your project, or when a merge/rebase is left unfinished. It checks GitHub first (`git fetch`), explains the
  situation in plain words and lets you choose:
  - *Merge* (recommended) – keeps both histories, adds a merge commit, then pushes;
  - *Rebase* – puts your unpushed commits on top of GitHub's (straight history), then pushes;
  - *Overwrite GitHub with my version* – asks for confirmation and uses `--force-with-lease`, so it refuses if GitHub
    got newer commits meanwhile;
  - *Update from GitHub* (when you are only behind), and *Finish* / *Abort* for a merge or rebase that stopped on
    conflicting files (the dialog lists them; resolve the `<<<<<<<` markers in your editor, then press the button again).
  A repository that was created on GitHub with a README has a history of its own — that case is detected too, and
  merging combines the two. Merge and rebase need your tracked files committed first (press *Commit all*).
- The token is passed to git through the environment and only for github.com — it is never written into the remote URL.
  For the push git is told to ignore credential helpers / askpass programs (Git Credential Manager, VS Code, ...) and to use
  HTTPS even when origin is an SSH address. If a push fails, the message says what to do and shows git's own words below it;
  the details are also written to `~/.threadline/threadline.log`.

## Project layout

```
main.py            # `python main.py` / `flet run`
src/threadline/
  core/            # no UI here — easy to test and reuse on every platform
    models.py      # dataclasses: Commit, Branch, FileDiff, Hunk, DiffLine
    recent.py      # recently opened local projects (can be cleared)
    history.py     # saved history of GitHub repositories, public and private (can be cleared)
    git_repo.py    # reads history through the git CLI, parses diffs; status, commit-all and push
    groups.py      # commits grouped by day (Timeline view)
    tree_layout.py # geometry of the Timeline (trunk, day cards, commit blocks)
    graph.py       # Branch Tree layout: lane per commit + lines to draw
    commit_tree.py # Tree view layout: time rows, branch columns, edge routing, folding of plain stretches
    github.py      # GitHub REST client (stdlib only), saved token, github.com URL parser
  ui/              # Flet interface
    theme.py       # colors and sizes
    graph_view.py  # draws one graph cell on a Canvas
    board_view.py  # Timeline view (zoom + pan)
    tree_view.py   # Tree view (zoom + pan)
    zoom_pane.py   # pan/zoom canvas + toolbar shared by graph-like views
    split_pane.py  # two panes with a draggable divider
    app.py         # History and Explorer views
    github_view.py # GitHub tab: account, repositories, remote file tree, Commit all / Push
    common.py      # small helpers shared by the views
  __main__.py      # CLI entry point
tests/             # pytest; builds throw-away repos with real merges
docs/ROADMAP.md
```

Design rule: **`core` never imports Flet.** The same core will power the desktop, web and mobile builds
(and a future CLI/TUI).

## Development

```bash
pytest
```

## Contributing

Early days and a small team — issues and PRs are welcome. See [docs/ROADMAP.md](docs/ROADMAP.md) for what to pick up.

## License

MIT

---

### По-русски

THREADLINE — инструмент для исследования истории разработки: дерево веток, просмотр проекта на любом коммите,
история отдельных файлов и построчные диффы. Читает историю Git напрямую, без слежения за файловой системой
(поэтому никаких бесконечных событий `watchdog`). Запуск: `python -m threadline`, затем кнопка «Open repository» и выбор папки (`--web` — в браузере, путь вводится вручную).
