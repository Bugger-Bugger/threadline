"""Run with:  python -m threadline        (the repository is chosen inside the app)"""
from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path

import flet as ft

from .ui.app import build


def _setup_logging() -> Path:
    """Errors go to ~/.threadline/threadline.log so a crash can always be diagnosed."""
    home = Path(os.environ.get("THREADLINE_HOME", Path.home() / ".threadline"))
    home.mkdir(parents=True, exist_ok=True)
    log_file = home / "threadline.log"
    logging.basicConfig(filename=log_file, level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return log_file


def main() -> None:
    log_file = _setup_logging()
    print(f"THREADLINE log: {log_file}")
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
