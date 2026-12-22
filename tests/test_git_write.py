"""status / commit_all / push against throw-away repositories (the "remote" is a bare repo on disk)."""
import subprocess
from pathlib import Path

import pytest
from conftest import git

from threadline.core import ConflictError, GitError, GitRepo, PushRejected


@pytest.fixture(autouse=True)
def _identity(monkeypatch, tmp_path):
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Ada"); monkeypatch.setenv("GIT_AUTHOR_EMAIL", "ada@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Ada"); monkeypatch.setenv("GIT_COMMITTER_EMAIL", "ada@example.com")


def test_status_counts_each_kind_of_change(repo):
    r = GitRepo(repo)
    assert r.status().is_clean and r.status().branch == "main"
    (repo / "app.py").write_text("changed\n")             # modified, not staged
    (repo / "new.txt").write_text("x\n")                  # untracked
    (repo / "staged.txt").write_text("y\n"); git(repo, "add", "staged.txt")
    st = r.status()
    assert (st.staged, st.unstaged, st.untracked, st.conflicts) == (1, 1, 1, 0)
    assert st.changes == 3 and "1 untracked" in st.summary


def test_commit_all_takes_staged_modified_and_untracked(repo):
    r = GitRepo(repo)
    (repo / "app.py").write_text("changed\n"); (repo / "new.txt").write_text("x\n")
    (repo / "sub").mkdir(); (repo / "sub" / "deep.txt").write_text("d\n")
    assert r.why_cannot_commit() is None
    short = r.commit_all("save everything")
    assert r.status().is_clean
    assert r.commit("HEAD").short == short and r.commit("HEAD").subject == "save everything"
    assert {"new.txt", "sub/deep.txt"} <= set(r.tree("HEAD"))


def test_commit_all_refuses_when_it_cannot(repo):
    r = GitRepo(repo)
    assert "clean" in r.why_cannot_commit()
    with pytest.raises(GitError, match="clean"):
        r.commit_all("nothing here")
    (repo / "a.txt").write_text("a\n")
    with pytest.raises(GitError, match="message"):
        r.commit_all("   ")


def test_conflicts_and_detached_head_block_commit(repo):
    r = GitRepo(repo)
    git(repo, "checkout", "-b", "left"); (repo / "c.txt").write_text("left\n")
    git(repo, "add", "."); git(repo, "commit", "-m", "left")
    git(repo, "checkout", "main"); (repo / "c.txt").write_text("main\n")
    git(repo, "add", "."); git(repo, "commit", "-m", "main side")
    subprocess.run(["git", "merge", "left"], cwd=repo, capture_output=True)       # conflicts
    st = r.status()
    assert st.conflicts == 1 and st.operation == "merge"
    assert "conflict" in r.why_cannot_commit()
    git(repo, "merge", "--abort")
    git(repo, "checkout", "--detach"); (repo / "d.txt").write_text("d\n")
    assert "detached" in r.why_cannot_commit()


def test_missing_identity_is_explained(repo, monkeypatch, tmp_path):
    for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(k)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "nothing")); monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("HOME", str(tmp_path)); monkeypatch.setenv("EMAIL", "")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "")      # blank on purpose: git var must reject it
    (repo / "a.txt").write_text("a\n")
    msg = GitRepo(repo).why_cannot_commit()
    assert msg is None or "who you are" in msg        # a machine with a resolvable hostname may auto-detect


def _with_remote(repo: Path, tmp_path: Path) -> tuple[GitRepo, Path]:
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", "-b", "main", str(bare))
    r = GitRepo(repo)
    r.set_remote("origin", str(bare))
    return r, bare


def test_push_publishes_the_branch_and_then_reports_up_to_date(repo, tmp_path):
    r, bare = _with_remote(repo, tmp_path)
    assert r.remotes() == {"origin": str(bare)}
    assert r.why_cannot_push() is None
    assert r.push() == "Pushed main to origin"
    assert git(bare, "rev-parse", "main").strip() == git(repo, "rev-parse", "main").strip()
    st = r.status()
    assert st.upstream == "origin/main" and st.ahead == 0
    assert "already pushed" in r.why_cannot_push()
    (repo / "more.txt").write_text("m\n"); r.commit_all("one more")
    assert r.status().ahead == 1 and r.why_cannot_push() is None
    r.push()
    assert git(bare, "rev-parse", "main").strip() == git(repo, "rev-parse", "HEAD").strip()


def test_push_without_remote_or_commits_explains(repo, tmp_path):
    r = GitRepo(repo)
    assert "No remote" in r.why_cannot_push()
    with pytest.raises(GitError, match="No remote"):
        r.push()
    empty = tmp_path / "empty"; empty.mkdir(); git(empty, "init", "-b", "main")
    e = GitRepo(empty); e.set_remote("origin", "https://github.com/o/r.git")
    assert "no commits" in e.why_cannot_push()


def test_rejected_push_says_pull_first(repo, tmp_path):
    r, bare = _with_remote(repo, tmp_path)
    r.push()
    other = tmp_path / "other"; git(tmp_path, "clone", str(bare), str(other))
    (other / "x.txt").write_text("x\n"); git(other, "add", "."); git(other, "commit", "-m", "elsewhere"); git(other, "push")
    (repo / "y.txt").write_text("y\n"); r.commit_all("local")
    with pytest.raises(PushRejected, match="Fix the problem"):
        r.push()


def test_token_is_sent_by_environment_not_by_argument(repo, tmp_path, monkeypatch):
    """The token must not appear on the command line or in the remote URL."""
    r, _ = _with_remote(repo, tmp_path)
    seen = {}
    real = r._run

    def spy(*args, **kw):
        seen["args"], seen["env"] = args, kw.get("env") or {}
        return real(*args, **kw)

    monkeypatch.setattr(r, "_run", spy)
    r.push(token="ghp_SECRET123")
    assert not any("ghp_SECRET123" in a for a in seen["args"])
    assert seen["env"]["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert "ghp_SECRET123" not in r.remotes()["origin"]


def test_push_ignores_credential_helpers_and_keeps_existing_git_config_from_the_environment(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.abbrev"); monkeypatch.setenv("GIT_CONFIG_VALUE_0", "9")
    r, _ = _with_remote(repo, tmp_path)
    seen = {}
    real = r._run

    def spy(*args, **kw):
        seen["args"], seen["env"] = args, kw.get("env") or {}
        return real(*args, **kw)

    monkeypatch.setattr(r, "_run", spy)
    r.push(token="ghp_SECRET123")
    assert "credential.helper=" in seen["args"]                                  # no GCM window, no stale password
    assert seen["env"]["GIT_ASKPASS"] == "" and seen["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert seen["env"]["GIT_CONFIG_COUNT"] == "2"                                # the user's own entry survives
    assert seen["env"]["GIT_CONFIG_KEY_1"] == "http.https://github.com/.extraheader"
    assert any(a == "url.https://github.com/.insteadOf=git@github.com:" for a in seen["args"])   # ssh origin -> https


@pytest.mark.parametrize("git_said,expected", [
    ("remote: Permission to ada/p.git denied to bob.\nfatal: unable to access 'x': The requested URL returned error: 403",
     "no write access"),
    ("fatal: could not read Username for 'https://github.com': terminal prompts disabled", "did not accept the token"),
    ("fatal: unable to access 'x': SSL certificate problem: unable to get local issuer certificate", "certificate"),
    ("fatal: unable to access 'x': Could not resolve host: github.com", "Cannot reach GitHub"),
    ("remote: error: GH013: Repository rule violations found\nremote: - Push cannot contain secrets", "secret"),
    ("! [rejected] main -> main (fetch first)", "Fix the problem"),
])
def test_push_errors_are_explained_and_keep_gits_own_words(git_said, expected):
    from threadline.core.git_repo import _explain_push_error
    text = _explain_push_error(git_said, "ghp_SECRET123")
    assert expected in text
    assert git_said.splitlines()[-1].strip() in text                             # the original line stays visible


def test_push_error_never_shows_the_token():
    from threadline.core.git_repo import _explain_push_error
    import base64
    basic = base64.b64encode(b"x-access-token:ghp_SECRET123").decode()
    text = _explain_push_error(f"fatal: odd ghp_SECRET123\nAuthorization: Basic {basic}", "ghp_SECRET123")
    assert "ghp_SECRET123" not in text and basic not in text


def test_push_to_a_branch_of_your_choice(repo, tmp_path):
    r, bare = _with_remote(repo, tmp_path)
    assert r.push(branch="release/1.0") == "Pushed main to origin as branch “release/1.0”"
    assert git(bare, "rev-parse", "release/1.0").strip() == git(repo, "rev-parse", "HEAD").strip()
    assert "main" not in git(bare, "branch")                                  # nothing went to main
    assert r.status().upstream == "origin/release/1.0"
    assert "already pushed" in r.why_cannot_push(branch="release/1.0")        # the tracked branch is up to date ...
    assert r.why_cannot_push(branch="other") is None                          # ... another one is a new target
    r.push(branch="other")
    assert git(bare, "rev-parse", "other").strip() == git(repo, "rev-parse", "HEAD").strip()


def test_push_without_branch_keeps_using_the_current_branch(repo, tmp_path):
    r, bare = _with_remote(repo, tmp_path)
    assert r.push() == "Pushed main to origin"
    assert git(bare, "branch", "--format=%(refname:short)").split() == ["main"]


@pytest.mark.parametrize("name,ok", [("main", True), ("feature/a-b_c.d", True), ("", False), ("bad name", False),
                                     ("a..b", False), ("-x", False), ("x/", False), ("x.lock", False),
                                     ("a:b", False), ("a~1", False), ("/x", False), ("@", False)])
def test_branch_names(name, ok):
    from threadline.core import valid_branch_name
    assert valid_branch_name(name) is ok


def test_invalid_target_branch_is_refused_before_git_is_called(repo, tmp_path):
    r, _ = _with_remote(repo, tmp_path)
    with pytest.raises(GitError, match="not a valid branch name"):
        r.push(branch="no good")
