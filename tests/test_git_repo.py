import pytest

from threadline.core import GitError, GitRepo


def test_not_a_repo(tmp_path):
    with pytest.raises(GitError):
        GitRepo(tmp_path)


def test_commits_and_merge(repo):
    r = GitRepo(repo)
    commits = r.commits()
    assert [c.subject for c in commits][0] == "merge feature"
    assert len(commits) == 6
    assert commits[0].is_merge and len(commits[0].parents) == 2
    assert commits[0].author == "Ada"


def test_branches(repo):
    names = {b.name: b for b in GitRepo(repo).branches()}
    assert {"main", "feature"} <= set(names)
    assert names["main"].is_current


def test_line_diff(repo):
    r = GitRepo(repo)
    add_world = next(c for c in r.commits() if c.subject == "add world")
    (fd,) = r.diff(add_world.hash)
    assert fd.path == "app.py" and fd.status == "M"
    assert (fd.additions, fd.deletions) == (1, 0)
    added = [l for l in fd.hunks[0].lines if l.kind == "add"]
    assert added[0].text == "print('world')" and added[0].new_no == 2


def test_root_commit_diff_is_all_additions(repo):
    r = GitRepo(repo)
    root = r.commits()[-1]
    (fd,) = r.diff(root.hash)
    assert fd.status == "A" and fd.deletions == 0 and fd.additions == 1


def test_commit_explorer(repo):
    r = GitRepo(repo)
    root = r.commits()[-1]
    assert r.tree(root.hash) == ["app.py"]
    assert r.read_file(root.hash, "app.py") == "print('hello')\n"
    assert "feat.txt" in r.tree(r.commits()[0].hash)


def test_file_history(repo):
    hist = GitRepo(repo).file_history("app.py")
    assert [c.subject for c in hist] == ["add world", "initial commit"]


def test_missing_git_gives_clear_error(repo, monkeypatch):
    import threadline.core.git_repo as gr
    monkeypatch.setattr(gr.shutil, "which", lambda name: None)
    monkeypatch.setattr(gr, "_WINDOWS_GIT_PATHS", ())
    with pytest.raises(GitError, match="Git was not found"):
        GitRepo(repo)


def test_missing_folder(tmp_path):
    with pytest.raises(GitError, match="does not exist"):
        GitRepo(tmp_path / "nope")


def test_threadline_git_override(repo, monkeypatch):
    import shutil
    import threadline.core.git_repo as gr
    real = shutil.which("git")
    monkeypatch.setattr(gr.shutil, "which", lambda name: None)
    monkeypatch.setattr(gr, "_WINDOWS_GIT_PATHS", ())
    monkeypatch.setenv("THREADLINE_GIT", real)
    assert GitRepo(repo).commits()


def test_picking_the_dot_git_folder_opens_the_project(repo):
    r = GitRepo(repo / ".git")
    assert r.root == repo.resolve() and r.commits()
