"""“Fix the problem”: what to do when GitHub refuses a push. Real git, the "GitHub" is a bare repository on disk."""
import pytest
from conftest import git

from threadline.core import ConflictError, GitError, GitRepo, PushRejected


@pytest.fixture(autouse=True)
def _identity(monkeypatch):
    for k, v in (("NAME", "Ada"), ("EMAIL", "ada@example.com")):
        monkeypatch.setenv(f"GIT_AUTHOR_{k}", v); monkeypatch.setenv(f"GIT_COMMITTER_{k}", v)


@pytest.fixture
def world(repo, tmp_path_factory):
    """(local GitRepo, bare 'GitHub', a second clone used to make GitHub move on).
    They live outside the repository under test, or they would count as its changes."""
    tmp_path = tmp_path_factory.mktemp("elsewhere")
    bare = tmp_path / "github.git"
    git(tmp_path, "init", "--bare", "-b", "main", str(bare))
    r = GitRepo(repo)
    r.set_remote("origin", str(bare))
    r.push()
    other = tmp_path / "colleague"
    git(tmp_path, "clone", str(bare), str(other))
    return r, bare, other


def colleague_pushes(other, name="theirs.txt", text="t\n"):
    (other / name).write_text(text)
    git(other, "add", "."); git(other, "commit", "-m", f"colleague: {name}"); git(other, "push")


def remote_files(bare):
    return set(git(bare, "ls-tree", "-r", "--name-only", "main").split())


def test_rejected_push_raises_push_rejected(world, repo):
    r, bare, other = world
    colleague_pushes(other)
    (repo / "mine.txt").write_text("m\n"); r.commit_all("mine")
    with pytest.raises(PushRejected, match="Fix the problem"):
        r.push()


def test_diverged_offers_three_ways_and_merge_fixes_it(world, repo):
    r, bare, other = world
    colleague_pushes(other)
    (repo / "mine.txt").write_text("m\n"); r.commit_all("mine")
    merges = len(git(repo, "rev-list", "--merges", "HEAD").split())      # the fixture history has one already
    state = r.diagnose()
    assert (state.kind, state.ahead, state.behind, state.unrelated) == ("diverged", 1, 1, False)
    opts = r.fix_options(state)
    assert [o.key for o in opts] == ["merge", "rebase", "force"]
    assert opts[0].recommended and opts[2].risky and not opts[1].risky
    assert "have both moved on" in r.describe_state(state)

    msg = r.apply_fix("merge")
    assert msg.startswith("Merged GitHub's commits. Pushed main")
    assert {"mine.txt", "theirs.txt"} <= remote_files(bare)               # both sides are on GitHub
    assert git(bare, "rev-parse", "main").strip() == git(repo, "rev-parse", "HEAD").strip()
    assert r.status().is_clean and len(git(repo, "rev-list", "--merges", "HEAD").split()) == merges + 1


def test_rebase_gives_a_straight_history(world, repo):
    r, bare, other = world
    colleague_pushes(other)
    (repo / "mine.txt").write_text("m\n"); r.commit_all("mine")
    merges = git(repo, "rev-list", "--merges", "HEAD").split()
    assert r.apply_fix("rebase").startswith("Rebased onto GitHub's commits. Pushed")
    assert git(repo, "rev-list", "--merges", "HEAD").split() == merges      # no new merge commit
    assert {"mine.txt", "theirs.txt"} <= remote_files(bare)
    assert git(bare, "rev-parse", "main").strip() == git(repo, "rev-parse", "HEAD").strip()


def test_force_overwrites_github_but_only_if_it_did_not_move_again(world, repo):
    r, bare, other = world
    colleague_pushes(other)
    (repo / "mine.txt").write_text("m\n"); r.commit_all("mine")
    state = r.diagnose()
    colleague_pushes(other, "again.txt")                                    # GitHub moves on while we think
    with pytest.raises(GitError, match="new commits"):
        r.apply_fix("force", lease=state.remote_sha)
    assert "again.txt" in remote_files(bare)                                # nothing was destroyed

    state = r.diagnose()                                                    # decide again with fresh facts
    assert "overwritten" in r.apply_fix("force", lease=state.remote_sha)
    assert remote_files(bare) >= {"mine.txt"} and "theirs.txt" not in remote_files(bare)


def test_behind_only_is_a_plain_update(world, repo):
    r, bare, other = world
    colleague_pushes(other)
    state = r.diagnose()
    assert state.kind == "behind" and [o.key for o in r.fix_options(state)] == ["update"]
    r.fetch("origin", None, "main")
    assert "Fix the problem" in r.why_cannot_push()                          # the disabled Push points at the fix
    assert r.apply_fix("update") == "Updated from GitHub — there is nothing of yours left to push"
    assert (repo / "theirs.txt").exists() and r.status().is_clean


def test_unrelated_histories_can_be_combined(repo, tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("elsewhere")
    bare = tmp_path / "github.git"                                         # created on GitHub with a README
    git(tmp_path, "init", "--bare", "-b", "main", str(bare))
    seed = tmp_path / "seed"; git(tmp_path, "init", "-b", "main", str(seed))
    (seed / "README.md").write_text("# hello\n"); git(seed, "add", "."); git(seed, "commit", "-m", "Initial commit")
    git(seed, "push", str(bare), "main")
    r = GitRepo(repo); r.set_remote("origin", str(bare))
    with pytest.raises(PushRejected):
        r.push()
    state = r.diagnose()
    assert state.kind == "unrelated" and state.ahead > 0 and state.behind == 1
    assert [o.key for o in r.fix_options(state)] == ["merge", "force"]
    assert "no common history" in r.describe_state(state)
    assert "Pushed main" in r.apply_fix("merge")
    assert {"README.md", "app.py"} <= remote_files(bare)


def test_conflict_is_reported_and_can_be_aborted(world, repo):
    r, bare, other = world
    (repo / "app.py").write_text("mine\n"); r.commit_all("mine")
    colleague_pushes(other, "app.py", "theirs\n")
    with pytest.raises(ConflictError) as exc:
        r.apply_fix("merge")
    assert exc.value.files == ["app.py"] and "Fix the problem" in str(exc.value)
    st = r.status()
    assert st.operation == "merge" and st.conflicts == 1
    state = r.diagnose()                                                    # works in the middle of a merge
    assert state.kind == "operation" and state.conflicts == ("app.py",)
    assert [o.key for o in r.fix_options(state)] == ["abort"]               # cannot "finish" yet
    assert "Fix the problem" in r.why_cannot_push() and "Fix the problem" in r.why_cannot_commit()

    assert "Aborted the merge" in r.apply_fix("abort")
    assert r.status().operation is None and (repo / "app.py").read_text() == "mine\n"


def test_resolved_conflict_can_be_finished_and_pushed(world, repo):
    r, bare, other = world
    (repo / "app.py").write_text("mine\n"); r.commit_all("mine")
    colleague_pushes(other, "app.py", "theirs\n")
    with pytest.raises(ConflictError):
        r.apply_fix("merge")
    (repo / "app.py").write_text("resolved by hand\n")                      # the user edits the file
    state = r.diagnose()
    assert [o.key for o in r.fix_options(state)] == ["continue", "abort"] and state.conflicts == ()
    assert "Finished. Pushed main" in r.apply_fix("continue")
    assert git(bare, "show", "main:app.py") == "resolved by hand\n" and r.status().is_clean


def test_rebase_conflict_continue(world, repo):
    r, bare, other = world
    (repo / "app.py").write_text("mine\n"); r.commit_all("mine")
    colleague_pushes(other, "app.py", "theirs\n")
    with pytest.raises(ConflictError, match="rebase"):
        r.apply_fix("rebase")
    assert r.status().operation == "rebase"
    (repo / "app.py").write_text("both\n")
    assert "Finished. Pushed" in r.apply_fix("continue")
    assert git(bare, "show", "main:app.py") == "both\n" and r.status().operation is None


def test_uncommitted_tracked_changes_block_merge_and_rebase(world, repo):
    r, bare, other = world
    (repo / "mine.txt").write_text("m\n"); r.commit_all("mine")
    colleague_pushes(other)
    (repo / "app.py").write_text("edited, not committed\n")
    for how in ("merge", "rebase"):
        with pytest.raises(GitError, match="Commit all"):
            r.apply_fix(how)
    assert r.status().operation is None and (repo / "app.py").read_text() == "edited, not committed\n"


def test_untracked_files_do_not_block_and_stay_out_of_the_merge(world, repo):
    r, bare, other = world
    (repo / "mine.txt").write_text("m\n"); r.commit_all("mine")
    colleague_pushes(other)
    (repo / "scratch.tmp").write_text("junk\n")
    r.apply_fix("merge")
    assert "scratch.tmp" not in remote_files(bare) and (repo / "scratch.tmp").exists()


def test_missing_branch_on_github_has_nothing_to_fix(world, repo):
    r, bare, other = world
    state = r.diagnose(branch="release")
    assert state.kind == "missing" and not state.remote_exists and r.fix_options(state) == []
    assert "does not exist on GitHub" in r.describe_state(state)
    with pytest.raises(GitError, match="just press Push"):
        r.apply_fix("merge", branch="release")


def test_in_sync_has_nothing_to_fix(world):
    r, *_ = world
    state = r.diagnose()
    assert state.kind == "in_sync" and r.fix_options(state) == []


def test_abort_without_operation_and_unknown_fix(world):
    r, *_ = world
    with pytest.raises(GitError, match="Nothing to abort"):
        r.apply_fix("abort")
    with pytest.raises(GitError, match="Unknown fix"):
        r.apply_fix("explode")
