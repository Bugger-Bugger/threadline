"""GitHub: a small REST client (standard library only) and the saved access token.

No UI in here. The token is stored in ~/.threadline/github.json, readable by the current user only.
"""
from __future__ import annotations

import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("threadline")

API_URL = "https://api.github.com"
MAX_REPO_PAGES = 10          # 1000 repositories is plenty for a picker


class GitHubError(RuntimeError):
    """A GitHub request failed; the message is meant to be shown to the user."""


@dataclass(frozen=True, slots=True)
class GitHubUser:
    login: str
    name: str | None = None
    avatar_url: str | None = None


@dataclass(frozen=True, slots=True)
class RemoteRepo:
    full_name: str                 # "owner/name"
    description: str | None
    private: bool
    default_branch: str
    clone_url: str                 # https://github.com/owner/name.git
    html_url: str
    updated_at: str = ""
    fork: bool = False
    archived: bool = False
    can_push: bool = True

    @property
    def owner(self) -> str:
        return self.full_name.split("/", 1)[0]

    @property
    def name(self) -> str:
        return self.full_name.split("/", 1)[1]


@dataclass(frozen=True, slots=True)
class RemoteEntry:
    path: str
    kind: str                      # "blob" (file) or "tree" (folder)
    size: int = 0


# ------------------------------------------------------------------------ token storage
def _token_file() -> Path:
    home = Path(os.environ.get("THREADLINE_HOME", Path.home() / ".threadline"))
    return home / "github.json"


def load_token() -> str | None:
    f = _token_file()
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        token = data.get("token")
    except FileNotFoundError:
        log.info("token: no saved token (%s does not exist)", f)
        return None
    except (OSError, ValueError, AttributeError) as exc:
        log.warning("token: cannot read %s: %s", f, exc)
        return None
    ok = isinstance(token, str) and bool(token)
    log.info("token: %s in %s", "loaded" if ok else "file has no token", f)
    return token if ok else None


def save_token(token: str) -> None:
    f = _token_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"token": token}), encoding="utf-8")
    log.info("token: saved to %s", f)
    try:
        f.chmod(0o600)             # no-op on Windows, where the profile folder is already private
    except OSError:
        pass


def clear_token() -> None:
    try:
        _token_file().unlink()
    except OSError:
        pass


_URL_RE = re.compile(r"^(?:https?://(?:[^@/]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)"
                     r"([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", re.IGNORECASE)


def parse_github_url(url: str) -> str | None:
    """'https://github.com/o/r.git', 'git@github.com:o/r.git' ... -> 'o/r'; other hosts -> None."""
    m = _URL_RE.match(url.strip())
    return f"{m.group(1)}/{m.group(2)}" if m else None


_REF_RE = re.compile(r"^(?:https?://)?(?:www\.)?(?:github\.com/)?@?([A-Za-z0-9][A-Za-z0-9-]*)"
                     r"(?:/([A-Za-z0-9._-]+?))?(?:\.git)?(?:/.*)?$")


def parse_repo_ref(text: str) -> tuple[str, str] | None:
    """What the user typed -> ("repo", "owner/name") or ("user", "login"); None if it is neither.

    Accepts owner/name, https://github.com/owner/name(/tree/main/...), git@github.com:owner/name.git, owner."""
    text = text.strip()
    full = parse_github_url(text)
    if full:
        return "repo", full
    m = _REF_RE.match(text)
    if not m or " " in text:
        return None
    return ("repo", f"{m.group(1)}/{m.group(2)}") if m.group(2) else ("user", m.group(1))


# ------------------------------------------------------------------------------- client
class GitHubClient:
    def __init__(self, token: str, base_url: str = API_URL, timeout: float = 20):
        self.token = token.strip()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    # -- plumbing
    def _get(self, path_or_url: str, params: dict | None = None, raw: bool = False):
        url = path_or_url if path_or_url.startswith("http") else self.base_url + path_or_url
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={
            **({"Authorization": f"Bearer {self.token}"} if self.token else {}),   # no token: public data only
            "Accept": "application/vnd.github.raw+json" if raw else "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "THREADLINE",
        })
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read()
                link = resp.headers.get("Link", "")
        except urllib.error.HTTPError as exc:
            raise GitHubError(self._explain(exc)) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise GitHubError(f"Cannot reach GitHub — check your internet connection ({exc})") from exc
        if raw:
            return body, link
        try:
            return json.loads(body.decode("utf-8")), link
        except ValueError as exc:
            raise GitHubError("GitHub sent an answer that is not JSON") from exc

    @staticmethod
    def _explain(exc: urllib.error.HTTPError) -> str:
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("message", "")
        except (ValueError, OSError, AttributeError):
            detail = ""
        if exc.code == 401:
            return "GitHub rejected the token (expired, revoked or mistyped)"
        if exc.code == 403 and exc.headers.get("X-RateLimit-Remaining") == "0":
            return "GitHub rate limit reached — try again in a few minutes"
        if exc.code == 403:
            return f"GitHub refused the request: {detail or 'the token lacks permission'}"
        if exc.code == 404:
            return "Not found on GitHub (or the token cannot see it)"
        return f"GitHub error {exc.code}: {detail or exc.reason}"

    @staticmethod
    def _next_link(link_header: str) -> str | None:
        for part in link_header.split(","):
            m = re.match(r'\s*<([^>]+)>\s*;\s*rel="next"', part)
            if m:
                return m.group(1)
        return None

    # -- account
    def user(self) -> GitHubUser:
        data, _ = self._get("/user")
        return GitHubUser(data["login"], data.get("name"), data.get("avatar_url"))

    # -- repositories
    def repos(self) -> list[RemoteRepo]:
        """Every repository the account can see (own, collaborator, organization), newest first."""
        result: list[RemoteRepo] = []
        url: str | None = "/user/repos"
        params: dict | None = {"per_page": 100, "sort": "updated",
                               "affiliation": "owner,collaborator,organization_member"}
        for _ in range(MAX_REPO_PAGES):
            data, link = self._get(url, params)
            result += [self._repo(d) for d in data]
            url, params = self._next_link(link), None
            if not url:
                break
        return result

    @staticmethod
    def _repo(d: dict) -> RemoteRepo:
        perms = d.get("permissions") or {}      # absent for anonymous requests: then we cannot push
        return RemoteRepo(
            full_name=d["full_name"], description=d.get("description"), private=bool(d.get("private")),
            default_branch=d.get("default_branch") or "main", clone_url=d["clone_url"], html_url=d["html_url"],
            updated_at=d.get("updated_at") or "", fork=bool(d.get("fork")), archived=bool(d.get("archived")),
            can_push=bool(perms.get("push", False)))

    def repo(self, full_name: str) -> RemoteRepo:
        """Any repository you can see, public ones included (works without a token)."""
        data, _ = self._get(f"/repos/{full_name}")
        return self._repo(data)

    def user_repos(self, login: str) -> list[RemoteRepo]:
        """Public repositories of any user or organization, newest first (works without a token)."""
        try:
            data, _ = self._get(f"/users/{login}/repos", {"per_page": 100, "sort": "updated"})
        except GitHubError as exc:
            raise GitHubError(f"No GitHub user or organization “{login}”") if "Not found" in str(exc) else exc
        return [self._repo(d) for d in data]

    def branches(self, full_name: str) -> list[str]:
        data, _ = self._get(f"/repos/{full_name}/branches", {"per_page": 100})
        return [b["name"] for b in data]

    def tree(self, full_name: str, ref: str) -> tuple[list[RemoteEntry], bool]:
        """The whole file tree of `ref` in one request. Second value: True if GitHub cut it short."""
        data, _ = self._get(f"/repos/{full_name}/git/trees/{urllib.parse.quote(ref, safe='')}",
                            {"recursive": "1"})
        entries = [RemoteEntry(e["path"], e["type"], e.get("size", 0))
                   for e in data.get("tree", []) if e.get("type") in ("blob", "tree")]
        return entries, bool(data.get("truncated"))

    def file_text(self, full_name: str, path: str, ref: str, max_bytes: int = 200_000) -> str | None:
        """Text of a file, or None if it looks binary."""
        body, _ = self._get(f"/repos/{full_name}/contents/{urllib.parse.quote(path)}", {"ref": ref}, raw=True)
        body = body[:max_bytes]
        return None if b"\x00" in body else body.decode("utf-8", errors="replace")
