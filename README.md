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
| 🧱 | **Blocks view** – the whole project as one big tree: a card per day branching into that day's commits; zoom with the wheel, drag to move | ✅ prototype |
| ↔ | **Resizable panes** – drag the divider between panes | ✅ prototype |
| 🗂 | **Commit Explorer** – browse the whole project as it was at any commit | ✅ prototype |
| 📜 | **File History** – every commit that touched a file (follows renames) | ✅ prototype |
| ± | **Line Diff** – added / removed lines with old and new line numbers | ✅ prototype |
| 🐙 | **GitHub Integration** – publish, clone and create repos from the app | 🛠 planned |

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

## Project layout

```
main.py            # `python main.py` / `flet run`
src/threadline/
  core/            # no UI here — easy to test and reuse on every platform
    models.py      # dataclasses: Commit, Branch, FileDiff, Hunk, DiffLine
    recent.py      # recently opened repositories
    git_repo.py    # reads history through the git CLI, parses diffs
    groups.py      # commits grouped by day (Blocks view)
    tree_layout.py # geometry of the project tree (trunk, day cards, commit blocks)
    graph.py       # Branch Tree layout: lane per commit + lines to draw
  ui/              # Flet interface
    theme.py       # colors and sizes
    graph_view.py  # draws one graph cell on a Canvas
    board_view.py  # Blocks view (zoom + pan)
    split_pane.py  # two panes with a draggable divider
    app.py         # History and Explorer views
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
