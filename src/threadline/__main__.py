"""Run with:  python -m threadline        (the repository is chosen inside the app)"""
from __future__ import annotations

import argparse
from pathlib import Path

import flet as ft

from .ui.app import build


def main() -> None:
    parser = argparse.ArgumentParser(prog="threadline", description="Explore your project's Git history.")
    parser.add_argument("repo", nargs="?", default=None, help="optional: open this repository right away")
    parser.add_argument("--web", action="store_true", help="serve in the browser instead of a desktop window")
    parser.add_argument("--port", type=int, default=8550, help="port for --web mode")
    args = parser.parse_args()

    repo = str(Path(args.repo).expanduser().resolve()) if args.repo else None
    view = ft.AppView.WEB_BROWSER if args.web else ft.AppView.FLET_APP
    ft.run(lambda page: build(page, repo), view=view, port=args.port if args.web else 0)


if __name__ == "__main__":
    main()
