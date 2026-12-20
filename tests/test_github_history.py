"""The saved history of GitHub repositories (no UI)."""
import json

import pytest

from threadline.core import (RemoteRepo, add_history, clear_history, load_history, remove_history)
from threadline.core.history import MAX_HISTORY
from threadline.core.recent import add_recent, clear_recent, load_recent


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("THREADLINE_HOME", str(tmp_path / "home"))


def repo(name: str, private: bool = False, **kw) -> RemoteRepo:
    return RemoteRepo(f"ada/{name}", kw.pop("description", None), private, "main",
                      f"https://github.com/ada/{name}.git", f"https://github.com/ada/{name}", **kw)


def test_empty_by_default_and_round_trip(tmp_path):
    assert load_history() == []
    add_history(repo("secret", True, description="Top secret"))
    add_history(repo("open"))
    loaded = load_history()
    assert [r.full_name for r in loaded] == ["ada/open", "ada/secret"]            # newest first
    assert loaded[1].private and loaded[1].description == "Top secret" and not loaded[0].private
    f = tmp_path / "home" / "github_history.json"
    assert (f.stat().st_mode & 0o077) == 0                                       # private repository names: owner only


def test_permissions_are_not_saved():
    add_history(repo("a", can_push=False))
    assert load_history()[0].can_push is True                                    # asked from GitHub again, never stale


def test_reopening_moves_to_top_without_duplicates():
    add_history(repo("a")); add_history(repo("b")); add_history(repo("A"))      # names are case-insensitive
    assert [r.full_name for r in load_history()] == ["ada/A", "ada/b"]


def test_history_is_capped():
    for i in range(MAX_HISTORY + 5):
        add_history(repo(f"r{i}"))
    items = load_history()
    assert len(items) == MAX_HISTORY and items[0].full_name == f"ada/r{MAX_HISTORY + 4}"


def test_remove_one_and_clear_all(tmp_path):
    add_history(repo("a")); add_history(repo("b", True))
    assert [r.full_name for r in remove_history("ADA/a")] == ["ada/b"]
    assert clear_history() == [] and load_history() == []
    assert not (tmp_path / "home" / "github_history.json").exists()              # nothing is left on disk


def test_damaged_file_is_an_empty_history(tmp_path):
    home = tmp_path / "home"; home.mkdir()
    f = home / "github_history.json"
    f.write_text("{not json", encoding="utf-8")
    assert load_history() == []
    f.write_text(json.dumps([5, {"full_name": "nonsense"}, {"full_name": "a/b/c"}, {"full_name": "ada/ok"}]),
                 encoding="utf-8")
    assert [r.full_name for r in load_history()] == ["ada/ok"]


def test_clear_recent_projects(tmp_path):
    add_recent(tmp_path)
    assert load_recent() == [str(tmp_path)]
    clear_recent()
    assert load_recent() == []
    clear_recent()                                                                # clearing twice is fine
