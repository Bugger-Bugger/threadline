import subprocess
from pathlib import Path

import pytest


def git(cwd: Path, *args: str) -> str:
    env = {"GIT_AUTHOR_NAME": "Ada", "GIT_AUTHOR_EMAIL": "ada@example.com",
           "GIT_COMMITTER_NAME": "Ada", "GIT_COMMITTER_EMAIL": "ada@example.com",
           "PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(cwd)}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True,
                          capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """main: A - B - M(merge) ; feature: A - B - F1 - F2 merged into main."""
    git(tmp_path, "init", "-b", "main")
    (tmp_path / "app.py").write_text("print('hello')\n")
    git(tmp_path, "add", "."); git(tmp_path, "commit", "-m", "initial commit")
    (tmp_path / "app.py").write_text("print('hello')\nprint('world')\n")
    git(tmp_path, "commit", "-am", "add world")
    git(tmp_path, "checkout", "-b", "feature")
    (tmp_path / "feat.txt").write_text("feature\n")
    git(tmp_path, "add", "."); git(tmp_path, "commit", "-m", "feature 1")
    (tmp_path / "feat.txt").write_text("feature\nmore\n")
    git(tmp_path, "commit", "-am", "feature 2")
    git(tmp_path, "checkout", "main")
    (tmp_path / "main.txt").write_text("main work\n")
    git(tmp_path, "add", "."); git(tmp_path, "commit", "-m", "main work")
    git(tmp_path, "merge", "--no-ff", "feature", "-m", "merge feature")
    return tmp_path
