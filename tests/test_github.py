"""The GitHub client against a tiny fake GitHub running on localhost."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from threadline.core import (GitHubClient, GitHubError, clear_token, load_token, parse_github_url,
                             parse_repo_ref, save_token)


def _repo(n: int) -> dict:
    return {"full_name": f"ada/repo{n}", "description": None, "private": n % 2 == 0, "default_branch": "main",
            "clone_url": f"https://github.com/ada/repo{n}.git", "html_url": f"https://github.com/ada/repo{n}",
            "updated_at": "2026-12-01T00:00:00Z", "permissions": {"push": n != 3}}


class FakeGitHub(BaseHTTPRequestHandler):
    seen_auth: list = []

    def log_message(self, *a):
        pass

    def _send(self, code, body, headers=None, raw=False):
        data = body if raw else json.dumps(body).encode()
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        FakeGitHub.seen_auth.append(self.headers.get("Authorization"))
        base = f"http://127.0.0.1:{self.server.server_port}"
        path = self.path.split("?")[0]
        anonymous = self.headers.get("Authorization") is None
        if (path == "/user" or path.startswith("/user/")) and self.headers.get("Authorization") != "Bearer good":
            return self._send(401, {"message": "Bad credentials"})
        if path == "/repos/ada/repo1" or path == "/users/ada/repos":
            pub = {k: v for k, v in _repo(1).items() if k != "permissions"} if anonymous else _repo(1)
            return self._send(200, [pub] if path.startswith("/users") else pub)
        if path == "/users/nobody/repos":
            return self._send(404, {"message": "Not Found"})
        if path == "/user":
            return self._send(200, {"login": "ada", "name": "Ada L.", "avatar_url": "http://x/a.png"})
        if path == "/user/repos":
            if "page=2" in self.path:
                return self._send(200, [_repo(3)])
            return self._send(200, [_repo(1), _repo(2)],
                              {"Link": f'<{base}/user/repos?page=2>; rel="next", <{base}/user/repos?page=2>; rel="last"'})
        if path == "/repos/ada/repo1/branches":
            return self._send(200, [{"name": "main"}, {"name": "dev"}])
        if path == "/repos/ada/repo1/git/trees/main":
            return self._send(200, {"truncated": False, "tree": [
                {"path": "src", "type": "tree"}, {"path": "src/a.py", "type": "blob", "size": 5},
                {"path": "sub", "type": "commit"}, {"path": "README.md", "type": "blob", "size": 3}]})
        if path == "/repos/ada/repo1/contents/README.md":
            return self._send(200, b"# hi\n", raw=True)
        if path == "/repos/ada/repo1/contents/logo.png":
            return self._send(200, b"\x89PNG\x00\x01", raw=True)
        self._send(404, {"message": "Not Found"})


@pytest.fixture
def client():
    server = HTTPServer(("127.0.0.1", 0), FakeGitHub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield GitHubClient("good", base_url=f"http://127.0.0.1:{server.server_port}", timeout=5)
    server.shutdown()


def test_user_and_repos_follow_pagination(client):
    assert client.user().login == "ada"
    repos = client.repos()
    assert [r.full_name for r in repos] == ["ada/repo1", "ada/repo2", "ada/repo3"]
    assert repos[1].private and not repos[0].private
    assert repos[0].owner == "ada" and repos[0].name == "repo1"
    assert [r.can_push for r in repos] == [True, True, False]


def test_branches_tree_and_files(client):
    assert client.branches("ada/repo1") == ["main", "dev"]
    entries, truncated = client.tree("ada/repo1", "main")
    assert not truncated
    assert [(e.path, e.kind) for e in entries] == [("src", "tree"), ("src/a.py", "blob"), ("README.md", "blob")]
    assert client.file_text("ada/repo1", "README.md", "main") == "# hi\n"
    assert client.file_text("ada/repo1", "logo.png", "main") is None          # binary


def test_errors_are_readable(client):
    with pytest.raises(GitHubError, match="Not found"):
        client.branches("ada/missing")
    bad = GitHubClient("nope", base_url=client.base_url, timeout=5)
    with pytest.raises(GitHubError, match="rejected the token"):
        bad.user()
    dead = GitHubClient("good", base_url="http://127.0.0.1:1", timeout=2)
    with pytest.raises(GitHubError, match="Cannot reach GitHub"):
        dead.user()


def test_token_file_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("THREADLINE_HOME", str(tmp_path / "home"))
    assert load_token() is None
    save_token("ghp_abc")
    assert load_token() == "ghp_abc"
    f = tmp_path / "home" / "github.json"
    assert (f.stat().st_mode & 0o077) == 0 or not hasattr(f.stat(), "st_mode")
    clear_token()
    assert load_token() is None


@pytest.mark.parametrize("url,expected", [
    ("https://github.com/ada/proj.git", "ada/proj"), ("https://github.com/ada/proj", "ada/proj"),
    ("https://ada:tok@github.com/ada/proj.git", "ada/proj"), ("git@github.com:ada/proj.git", "ada/proj"),
    ("https://gitlab.com/ada/proj.git", None), ("/some/local/path", None)])
def test_parse_github_url(url, expected):
    assert parse_github_url(url) == expected


def test_public_data_works_without_a_token(client):
    anon = GitHubClient("", base_url=client.base_url, timeout=5)
    FakeGitHub.seen_auth.clear()
    repo = anon.repo("ada/repo1")
    assert repo.full_name == "ada/repo1" and not repo.can_push            # no permissions info: read-only
    assert [r.full_name for r in anon.user_repos("ada")] == ["ada/repo1"]
    assert FakeGitHub.seen_auth == [None, None]                           # no Authorization header was sent
    assert client.repo("ada/repo1").can_push                              # with a token: real permissions
    with pytest.raises(GitHubError, match="No GitHub user or organization"):
        anon.user_repos("nobody")


@pytest.mark.parametrize("text,expected", [
    ("ada/proj", ("repo", "ada/proj")), (" ada/proj.git ", ("repo", "ada/proj")),
    ("https://github.com/ada/proj", ("repo", "ada/proj")),
    ("https://github.com/ada/proj/tree/main/src", ("repo", "ada/proj")),
    ("github.com/ada/proj/issues/3", ("repo", "ada/proj")),
    ("git@github.com:ada/proj.git", ("repo", "ada/proj")),
    ("ada", ("user", "ada")), ("https://github.com/ada", ("user", "ada")), ("@ada", ("user", "ada")),
    ("", None), ("two words", None), ("-bad/name", None)])
def test_parse_repo_ref(text, expected):
    assert parse_repo_ref(text) == expected
