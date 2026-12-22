"""The GitHub tab, driven through its handlers with a fake GitHub (no network)."""
import flet as ft
import pytest
from conftest import git

from threadline.core import GitHubError, GitRepo, RemoteEntry, RemoteRepo, load_history, load_token
from threadline.ui.app import ThreadlineApp


@pytest.fixture(autouse=True)
def _env(tmp_path_factory, monkeypatch):
    # the app's own files must live outside the repository under test, or they show up as untracked changes
    monkeypatch.setenv("THREADLINE_HOME", str(tmp_path_factory.mktemp("tl-home")))
    monkeypatch.setattr(ft.BaseControl, "update", lambda self: None, raising=False)
    for k, v in (("NAME", "Ada"), ("EMAIL", "ada@example.com")):
        monkeypatch.setenv(f"GIT_AUTHOR_{k}", v); monkeypatch.setenv(f"GIT_COMMITTER_{k}", v)


class StubPage:
    web = False
    width = 1280
    on_resize = None

    def __init__(self):
        self.controls, self.services, self.dialogs = [], [], []

    def add(self, *c): self.controls += c
    def update(self, *a, **k): pass
    def show_dialog(self, d): self.dialogs.append(d)
    def pop_dialog(self): return self.dialogs.pop()


REPOS = [
    RemoteRepo("ada/proj", "The project", True, "main", "https://github.com/ada/proj.git", "https://github.com/ada/proj"),
    RemoteRepo("org/lib", None, False, "trunk", "https://github.com/org/lib.git", "https://github.com/org/lib",
               can_push=False),
]


class FakeClient:
    def __init__(self, token):
        self.token = token

    def user(self):
        if self.token == "bad":
            raise GitHubError("GitHub rejected the token (expired, revoked or mistyped)")
        from threadline.core import GitHubUser
        return GitHubUser("ada", "Ada L.")

    def repos(self): return REPOS
    def repo(self, full):
        if full == "ghost/none":
            raise GitHubError("Not found on GitHub (or the token cannot see it)")
        return RemoteRepo(full, "Open source", False, "main", f"https://github.com/{full}.git",
                          f"https://github.com/{full}", can_push=bool(self.token))
    def user_repos(self, login):
        return [RemoteRepo(f"{login}/a", None, False, "main", f"https://github.com/{login}/a.git", "u"),
                RemoteRepo(f"{login}/b", None, False, "main", f"https://github.com/{login}/b.git", "u")]
    def branches(self, full): return ["main", "dev"] if full == "ada/proj" else ["trunk"]

    def tree(self, full, ref):
        return [RemoteEntry("src", "tree"), RemoteEntry("src/a.py", "blob", 12),
                RemoteEntry("README.md", "blob", 5), RemoteEntry("src/deep", "tree"),
                RemoteEntry("src/deep/b.txt", "blob", 3)], False

    def file_text(self, full, path, ref):
        return None if path.endswith(".png") else f"content of {path}\nline 2\n"


def make(repo):
    app = ThreadlineApp(StubPage(), str(repo))
    app.github.client_factory = FakeClient
    return app


def rows(app):
    out = []
    def walk(c):
        v = getattr(c, "value", None)
        if isinstance(c, ft.Text) and v: out.append(v)
        for ch in getattr(c, "controls", None) or []: walk(ch)
        if getattr(c, "content", None) is not None: walk(c.content)
    for c in app.github.tree_list.controls: walk(c)
    return out


def test_commit_all_button_follows_status_and_commits(repo):
    app = make(repo); gh = app.github
    app.switch("github")
    assert gh.commit_btn.disabled and "clean" in gh.commit_why.value
    (repo / "a.txt").write_text("a\n"); (repo / "app.py").write_text("changed\n")
    gh.refresh_local()
    assert not gh.commit_btn.disabled and "1 modified" in gh.local_status.value and "1 untracked" in gh.local_status.value
    gh.commit_all()
    assert GitRepo(repo).commit("HEAD").subject == "Update 2 files"      # default message
    assert gh.commit_btn.disabled and gh.notice.value.startswith("✓ Committed")
    assert len(app.commits) == 7 and app.commits[0].subject == "Update 2 files"   # History view refreshed


def test_custom_message_is_used_and_cleared(repo):
    app = make(repo); gh = app.github
    (repo / "x.txt").write_text("x\n"); gh.refresh_local()
    gh.message_field.value = "my own words"
    gh.commit_all()
    assert GitRepo(repo).commit("HEAD").subject == "my own words" and gh.message_field.value == ""


def test_commit_is_blocked_during_a_conflict(repo):
    app = make(repo); gh = app.github
    git(repo, "checkout", "-b", "left"); (repo / "c.txt").write_text("left\n"); git(repo, "add", "."); git(repo, "commit", "-m", "l")
    git(repo, "checkout", "main"); (repo / "c.txt").write_text("main\n"); git(repo, "add", "."); git(repo, "commit", "-m", "m")
    import subprocess; subprocess.run(["git", "merge", "left"], cwd=repo, capture_output=True)
    gh.refresh_local()
    assert gh.commit_btn.disabled and "conflict" in gh.commit_why.value
    gh.commit_all()
    assert GitRepo(repo).status().conflicts == 1                         # nothing was touched


def test_connect_saves_token_lists_repos_and_browses_files(repo):
    app = make(repo); gh = app.github
    assert gh.push_btn.disabled and "Connect" in gh.push_why.value
    gh.token_field.value = "good"
    gh.connect()
    assert gh.user.login == "ada" and load_token() == "good" and gh.token_field.value == ""
    assert len(gh.repo_list.controls) == 2
    gh.filter_field.value = "lib"; gh.render_repos()
    assert len(gh.repo_list.controls) == 1
    gh.filter_field.value = ""; gh.render_repos()

    gh.select_repo(REPOS[0])
    assert gh.branch == "main" and [o.key for o in gh.branch_dropdown.options] == ["main", "dev"]
    assert rows(app)[0] == "3 files" and "src" in rows(app) and "a.py" not in rows(app)    # folders start collapsed
    gh._toggle(RemoteEntry("src", "tree"))
    assert "a.py" in rows(app) and "deep" in rows(app)
    gh._toggle(RemoteEntry("src/a.py", "blob"))
    assert "content of src/a.py" in rows(app)                                           # inline preview
    gh._toggle(RemoteEntry("src/a.py", "blob"))
    assert "content of src/a.py" not in rows(app)

    class E: control = ft.Dropdown(value="dev")
    gh._on_branch(E)
    assert gh.branch == "dev"


def test_bad_token_is_reported_and_not_saved(repo):
    app = make(repo); gh = app.github
    gh.token_field.value = "bad"; gh.connect()
    assert gh.user is None and load_token() is None and "rejected the token" in gh.notice.value


def test_disconnect_forgets_everything(repo):
    app = make(repo); gh = app.github
    gh.token_field.value = "good"; gh.connect(); gh.select_repo(REPOS[0])
    gh.disconnect()
    assert load_token() is None and gh.user is None and gh.selected is None and not gh.entries


def test_link_origin_then_push(repo, monkeypatch):
    app = make(repo); gh = app.github; r = GitRepo(repo)
    gh.token_field.value = "good"; gh.connect(); gh.select_repo(REPOS[0])
    assert gh.link_btn.visible and "Link as origin → ada/proj" in gh.link_btn.content
    assert gh.push_btn.disabled
    gh.link_origin()                                                    # no origin yet: no confirmation
    assert r.remotes()["origin"] == "https://github.com/ada/proj.git" and not gh.link_btn.visible
    assert not gh.push_btn.disabled and gh.push_why.value == ""

    calls = []
    monkeypatch.setattr(GitRepo, "push", lambda self, remote="origin", token=None, timeout=0: calls.append((remote, token)) or "Pushed main to origin")
    gh.push()
    assert calls == [("origin", "good")] and gh.notice.value.startswith("✓ Pushed main to origin")


def test_changing_an_existing_origin_asks_first(repo):
    app = make(repo); gh = app.github; r = GitRepo(repo)
    r.set_remote("origin", "https://github.com/someone/else.git")
    gh.refresh_local()                                  # the tab re-reads git when it is shown
    gh.token_field.value = "good"; gh.connect(); gh.select_repo(REPOS[0])
    gh.link_origin()
    assert len(app.page.dialogs) == 1 and r.remotes()["origin"].endswith("someone/else.git")   # still unchanged
    app.page.dialogs[0].actions[1].on_click(None)                                              # “Change origin”
    assert r.remotes()["origin"] == "https://github.com/ada/proj.git"


def test_origin_repository_is_preselected_and_read_only_blocks_push(repo):
    r = GitRepo(repo); r.set_remote("origin", "https://github.com/org/lib.git")
    app = make(repo); gh = app.github
    gh.token_field.value = "good"; gh.connect()
    assert gh.selected is not None and gh.selected.full_name == "org/lib"        # matched by origin
    assert gh.push_btn.disabled and "no write access" in gh.push_why.value


def test_non_github_origin_cannot_push(repo, tmp_path):
    GitRepo(repo).set_remote("origin", str(tmp_path / "somewhere.git"))
    app = make(repo); gh = app.github
    gh.token_field.value = "good"; gh.connect()
    assert gh.push_btn.disabled and "not a GitHub repository" in gh.push_why.value


def test_credentials_in_origin_are_not_shown(repo):
    GitRepo(repo).set_remote("origin", "https://ada:SECRET@example.com/x/y.git")
    app = make(repo); app.github.refresh_local()
    assert "SECRET" not in app.github.local_info.value


def test_progress_text_does_not_linger_after_loading(repo):
    GitRepo(repo).set_remote("origin", "https://github.com/ada/proj.git")
    from threadline.core import save_token
    save_token("good")
    app = make(repo); gh = app.github
    app.switch("github")                      # saved token is verified when the tab opens
    assert gh.user is not None and gh.notice.value == "" and gh.selected.full_name == "ada/proj"


def test_public_repository_opens_without_an_account(repo):
    app = make(repo); gh = app.github
    assert gh.user is None
    gh.open_field.value = "https://github.com/torvalds/linux/tree/master"
    gh.open_public()
    assert gh.selected.full_name == "torvalds/linux" and gh.opened[0].full_name == "torvalds/linux"
    assert [e for e in rows(app)][0] == "3 files"                      # its files are browsable
    assert gh.open_field.value == "" and len(gh.repo_list.controls) == 2      # "Saved" header + the repository
    gh._toggle(RemoteEntry("README.md", "blob"))
    assert "content of README.md" in rows(app)
    assert gh.link_btn.visible and gh.push_btn.disabled                  # linking is possible, pushing needs the token


def test_user_name_lists_their_public_repositories_and_back_returns(repo):
    app = make(repo); gh = app.github
    gh.token_field.value = "good"; gh.connect()
    gh.open_field.value = "someone"; gh.open_public()
    assert gh.other_login == "someone" and len(gh.repo_list.controls) == 3        # header + 2 repositories
    gh.select_repo(gh.other[0])
    assert gh.selected.full_name == "someone/a"
    gh.back_to_account()
    assert gh.other_login is None and len(gh.repo_list.controls) == 5    # Saved header + someone/a, "Your repositories" + 2


def test_open_public_reports_bad_input_and_missing_repos(repo):
    app = make(repo); gh = app.github
    gh.open_field.value = "two words"; gh.open_public()
    assert "owner/name" in gh.notice.value
    gh.open_field.value = "ghost/none"; gh.open_public()
    assert "Not found" in gh.notice.value and gh.selected is None and not gh.opened


# ------------------------------------------------------- saved repositories (remembered once)
def names(gh):
    out = []
    def walk(c):
        v = getattr(c, "value", None)
        if isinstance(c, ft.Text) and v: out.append(v)
        for ch in getattr(c, "controls", None) or []: walk(ch)
        if getattr(c, "content", None) is not None: walk(c.content)
    for c in gh.repo_list.controls: walk(c)
    return out


def test_repository_opened_by_name_is_saved_once_and_survives_restart(repo):
    app = make(repo); gh = app.github
    for _ in range(3):                                                        # opened again and again
        gh.open_field.value = "torvalds/linux"; gh.open_public()
    assert [r.full_name for r in load_history()] == ["torvalds/linux"]
    assert names(gh).count("torvalds/linux") == 1                             # and shown once
    assert [r.full_name for r in make(repo).github.opened] == ["torvalds/linux"]


def test_account_repositories_are_never_listed_or_saved_twice(repo):
    app = make(repo); gh = app.github
    gh.open_field.value = "ada/proj"; gh.open_public()                        # saved while no account is connected
    assert [r.full_name for r in load_history()] == ["ada/proj"]
    gh.token_field.value = "good"; gh.connect()                               # now it is one of the account's own
    assert names(gh).count("ada/proj") == 1
    gh.select_repo(REPOS[0])
    assert load_history() == []                                               # the saved copy is dropped


def test_automatic_origin_match_is_not_saved(repo):
    GitRepo(repo).set_remote("origin", "https://github.com/ada/proj.git")
    from threadline.core import save_token
    save_token("good")
    app = make(repo); app.switch("github")
    assert app.github.selected.full_name == "ada/proj" and load_history() == []


def test_saved_repository_can_be_forgotten_one_by_one_or_all(repo):
    app = make(repo); gh = app.github
    for name in ("a/one", "b/two"):
        gh.open_field.value = name; gh.open_public()
    assert [r.full_name for r in load_history()] == ["b/two", "a/one"]
    gh.forget_repo(gh.opened[0])
    assert [r.full_name for r in load_history()] == ["a/one"]
    gh.clear_history_click()
    gh.page.dialogs[-1].actions[0].on_click(None)                             # Cancel
    assert len(load_history()) == 1
    gh.clear_history_click(); gh.page.dialogs[-1].actions[1].on_click(None)   # Forget
    assert gh.opened == [] and load_history() == []


def test_saved_private_repository_needs_the_account(repo):
    app = make(repo); gh = app.github
    r = RemoteRepo("ada/secret", None, True, "main", "https://github.com/ada/secret.git", "u")
    gh.open_saved(r)
    assert "private" in gh.notice.value and gh.selected is None


# ------------------------------------------------------------- push to a branch of your choice
def _github_repo(repo, tmp_path):
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", "-b", "main", str(bare))
    r = GitRepo(repo); r.set_remote("origin", str(bare))
    return r, bare


def test_push_goes_to_the_typed_branch_and_is_remembered(repo, tmp_path, monkeypatch):
    app = make(repo); gh = app.github
    gh.token_field.value = "good"; gh.connect()
    calls = []
    monkeypatch.setattr(GitRepo, "push", lambda self, remote="origin", token=None, timeout=0, branch=None:
                        calls.append(branch) or "Pushed")
    GitRepo(repo).set_remote("origin", "https://github.com/ada/proj.git")
    gh.refresh_local()
    gh.push()
    assert calls == [None]                                                    # empty field: current branch
    gh.target_field.value = "feature/login"; gh._target_changed(); gh.push()
    assert calls == [None, "feature/login"]
    from threadline.core import load_push_branch
    assert load_push_branch(GitRepo(repo).root) == "feature/login"
    again = make(repo).github                                                 # restart: the field is filled again
    assert again.target_field.value == "feature/login"


def test_invalid_branch_name_blocks_push_with_a_reason(repo):
    app = make(repo); gh = app.github
    gh.token_field.value = "good"; gh.connect()
    GitRepo(repo).set_remote("origin", "https://github.com/ada/proj.git"); gh.refresh_local()
    gh.target_field.value = "bad name"; gh._target_changed()
    assert gh.push_btn.disabled and "not a valid branch name" in gh.push_why.value
