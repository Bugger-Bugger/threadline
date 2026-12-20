"""Read-only access to a Git repository through the `git` CLI.

THREADLINE deliberately reads Git history instead of watching the filesystem
(no watchdog): history is the source of truth and it never floods us with events.
"""
from __future__ import annotations

import base64
import logging
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from .models import Branch, Commit, DiffLine, FileDiff, Hunk, RepoSnapshot, RepoStatus

log = logging.getLogger("threadline")

_SEP = "\x1f"
_END = "\x1e"
_LOG_FORMAT = _SEP.join(["%H", "%P", "%an", "%ae", "%aI", "%D", "%s"]) + _END
_BAD_BRANCH_CHARS = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]|\.\.|@\{|//")
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def valid_branch_name(name: str) -> bool:
    """Whether `name` can be a branch name (a conservative version of `git check-ref-format`)."""
    if not name or name == "@" or _BAD_BRANCH_CHARS.search(name):
        return False
    if name.startswith(("-", "/")) or name.endswith(("/", ".")):
        return False
    return not any(part.startswith(".") or part.endswith(".lock") for part in name.split("/"))


class GitError(RuntimeError):
    """Raised when a git command fails or the path is not a repository."""


_WINDOWS_GIT_PATHS = (
    r"C:\Program Files\Git\cmd\git.exe",
    r"C:\Program Files (x86)\Git\cmd\git.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\Git\cmd\git.exe"),
)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no flashing console on Windows


def find_git() -> str:
    """Path to the git executable, or GitError with install instructions."""
    override = os.environ.get("THREADLINE_GIT")      # explicit path always wins
    if override and os.path.isfile(override):
        return override
    exe = shutil.which("git")
    if exe:
        return exe
    for candidate in _WINDOWS_GIT_PATHS:
        if os.path.isfile(candidate):
            return candidate
    raise GitError(
        "Git was not found. Install it from https://git-scm.com/downloads "
        "and restart THREADLINE (open a new terminal so PATH is refreshed), "
        "or set the THREADLINE_GIT environment variable to the full path of git.exe."
    )


class GitRepo:
    def __init__(self, path: str | Path):
        self.path = Path(path).resolve()
        if self.path.name == ".git":          # the user picked the hidden .git folder itself
            self.path = self.path.parent
        if not self.path.is_dir():
            raise GitError(f"Folder does not exist: {self.path}")
        find_git()                            # a missing git must not look like "not a repository"
        try:
            top = self._run("rev-parse", "--show-toplevel").strip()
        except GitError as exc:
            raise GitError(
                f"Not a git repository: {self.path}. Pick the project folder that contains a "
                "hidden .git folder. A ZIP downloaded from GitHub has no history — use `git clone`."
            ) from exc
        self.root = Path(top)

    @property
    def name(self) -> str:
        return self.root.name

    # ------------------------------------------------------------------ plumbing
    def _run(self, *args: str, check: bool = True, env: dict[str, str] | None = None,
             timeout: float | None = None) -> str:
        try:
            proc = subprocess.run(
                [find_git(), "-c", "core.quotepath=off", *args],
                cwd=self.path, capture_output=True, text=True,
                encoding="utf-8", errors="replace", creationflags=_NO_WINDOW,
                env={**os.environ, **env} if env else None, timeout=timeout,
            )
        except FileNotFoundError as exc:      # folder vanished, or git disappeared
            raise GitError(f"Cannot run git in {self.path}: {exc}") from exc
        except subprocess.TimeoutExpired as exc:
            sub = next((a for a in args if not a.startswith("-") and "=" not in a), args[0])
            raise GitError(f"git {sub} timed out after {int(exc.timeout)} s") from exc
        if check and proc.returncode != 0:
            raise GitError(proc.stderr.strip() or f"git {' '.join(args)} failed")
        return proc.stdout

    # ------------------------------------------------------------------- history
    def commits(self, limit: int = 300, rev: str | None = None, path: str | None = None,
                follow: bool = False) -> list[Commit]:
        """Commits in topological order (children before parents).

        With `path` only commits touching that file are returned (File History).
        """
        args = ["log", "--topo-order", f"--max-count={limit}", f"--format={_LOG_FORMAT}"]
        if rev:
            args.append(rev)
        elif path is None:
            args.append("--all")
        if path:
            if follow:
                args.append("--follow")
            args += ["--", path]
        out = self._run(*args, check=False)
        return [c for c in (self._parse_commit(r) for r in out.split(_END)) if c]

    @staticmethod
    def _parse_commit(record: str) -> Commit | None:
        record = record.strip("\n")
        if not record:
            return None
        h, parents, name, email, date, refs, subject = record.split(_SEP, 6)
        return Commit(
            hash=h,
            parents=tuple(parents.split()),
            author=name,
            email=email,
            date=datetime.fromisoformat(date),
            subject=subject,
            refs=tuple(r.strip() for r in refs.split(",") if r.strip()),
        )

    def commit(self, rev: str) -> Commit:
        out = self._run("log", "-1", f"--format={_LOG_FORMAT}", rev)
        c = self._parse_commit(out.split(_END)[0])
        if c is None:
            raise GitError(f"Unknown revision: {rev}")
        return c

    def branches(self) -> list[Branch]:
        fmt = "%(HEAD)%00%(refname)%00%(refname:short)%00%(objectname)"
        out = self._run("for-each-ref", f"--format={fmt}", "refs/heads", "refs/remotes")
        result = []
        for line in out.splitlines():
            head, ref, short, sha = line.split("\x00")
            if ref.endswith("/HEAD"):
                continue
            result.append(Branch(short, sha, head == "*", ref.startswith("refs/remotes")))
        return result

    def stats(self, limit: int = 300) -> dict[str, tuple[int, int, int]]:
        """hash -> (files changed, insertions, deletions) in a single git call."""
        out = self._run("log", "--all", f"--max-count={limit}", "--shortstat", f"--format={_END}%H",
                        check=False)
        result: dict[str, tuple[int, int, int]] = {}
        for record in out.split(_END):
            lines = [l for l in record.strip().splitlines() if l.strip()]
            if not lines:
                continue
            nums = {"file": 0, "insertion": 0, "deletion": 0}
            for key in nums:
                m = re.search(rf"(\d+) {key}", " ".join(lines[1:]))
                nums[key] = int(m.group(1)) if m else 0
            result[lines[0].strip()] = (nums["file"], nums["insertion"], nums["deletion"])
        return result

    # -------------------------------------------------------------- Line Diff
    def diff(self, rev: str) -> list[FileDiff]:
        """Diff of a commit against its first parent (root commits: against empty)."""
        out = self._run("show", "--format=", "-m", "--first-parent", "-M",
                        "--patch", "--no-color", rev)
        return parse_diff(out)

    # ------------------------------------------------------- Commit Explorer
    def tree(self, rev: str) -> list[str]:
        """All file paths in the project as it was at `rev`."""
        out = self._run("ls-tree", "-r", "--name-only", rev)
        return [l for l in out.splitlines() if l]

    def read_file(self, rev: str, path: str, max_bytes: int = 200_000) -> str | None:
        """Text of a file at a commit, or None if it looks binary."""
        proc = subprocess.run([find_git(), "show", f"{rev}:{path}"], cwd=self.path,
                              capture_output=True, creationflags=_NO_WINDOW)
        if proc.returncode != 0:
            raise GitError(proc.stderr.decode("utf-8", "replace").strip())
        data = proc.stdout[:max_bytes]
        if b"\x00" in data:
            return None
        return data.decode("utf-8", errors="replace")

    # ---------------------------------------------------------- File History
    def file_history(self, path: str, limit: int = 100) -> list[Commit]:
        return self.commits(limit=limit, path=path, follow=True)

    # ------------------------------------------------- status, commit, push
    def status(self) -> RepoStatus:
        """What `git status` says, in numbers (one git call, nothing is changed)."""
        out = self._run("status", "--porcelain=v2", "--branch", "--untracked-files=all")
        branch: str | None = None
        upstream: str | None = None
        ahead = behind = staged = unstaged = untracked = conflicts = 0
        has_commits = True
        for line in out.splitlines():
            if line.startswith("# branch.oid "):
                has_commits = line.split(" ", 2)[2] != "(initial)"
            elif line.startswith("# branch.head "):
                head = line.split(" ", 2)[2]
                branch = None if head == "(detached)" else head
            elif line.startswith("# branch.upstream "):
                upstream = line.split(" ", 2)[2]
            elif line.startswith("# branch.ab "):
                plus, minus = line.split(" ")[2:4]
                ahead, behind = int(plus[1:]), int(minus[1:])
            elif line.startswith(("1 ", "2 ")):
                x, y = line[2], line[3]
                staged += x != "."
                unstaged += y != "."
            elif line.startswith("u "):
                conflicts += 1
            elif line.startswith("? "):
                untracked += 1
        return RepoStatus(branch, upstream, ahead, behind, staged, unstaged, untracked,
                          conflicts, has_commits, self._operation_in_progress())

    def _operation_in_progress(self) -> str | None:
        git_dir = Path(self._run("rev-parse", "--absolute-git-dir").strip())
        for marker, name in (("MERGE_HEAD", "merge"), ("rebase-merge", "rebase"), ("rebase-apply", "rebase"),
                             ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert")):
            if (git_dir / marker).exists():
                return name
        return None

    def identity_missing(self) -> str | None:
        """Explains what is missing when git cannot tell who is committing, else None.

        Asks git itself (`git var`), so config files and GIT_AUTHOR_* variables all count."""
        if all(self._run("var", ident, check=False).strip() for ident in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT")):
            return None
        return ("Git does not know who you are. Run: git config --global user.name \"Your Name\" "
                "&& git config --global user.email you@example.com")

    def why_cannot_commit(self, status: RepoStatus | None = None) -> str | None:
        """None when "commit all" is possible, otherwise the reason in plain words."""
        st = status or self.status()
        if st.conflicts:
            return f"{st.conflicts} file(s) have unresolved merge conflicts — resolve them first"
        if st.operation:
            return f"A {st.operation} is in progress — finish or abort it first"
        if st.branch is None:
            return "HEAD is detached — switch to a branch before committing"
        if st.is_clean:
            return "Nothing to commit — the working tree is clean"
        return self.identity_missing()

    def snapshot(self, remote: str = "origin") -> RepoSnapshot:
        """status + remotes + both "why not" answers, so a UI can paint its buttons from one read."""
        st = self.status()
        remotes = self.remotes()
        return RepoSnapshot(st, remotes, self.why_cannot_commit(st), self.why_cannot_push(remote, st, remotes))

    def commit_all(self, message: str) -> str:
        """Stage everything (`git add -A`) and commit it. Returns the new short hash."""
        message = message.strip()
        if not message:
            raise GitError("Write a commit message first")
        reason = self.why_cannot_commit()
        if reason:
            raise GitError(reason)
        self._run("add", "-A")
        self._run("commit", "-m", message)
        return self._run("rev-parse", "--short", "HEAD").strip()

    def remotes(self) -> dict[str, str]:
        """Remote name -> fetch URL."""
        result: dict[str, str] = {}
        for line in self._run("remote", "-v", check=False).splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[2] == "(fetch)":
                result[parts[0]] = parts[1]
        return result

    def set_remote(self, name: str, url: str) -> None:
        """Create the remote, or point an existing one at a new URL."""
        verb = "set-url" if name in self.remotes() else "add"
        self._run("remote", verb, name, url)

    def why_cannot_push(self, remote: str = "origin", status: RepoStatus | None = None,
                        remotes: dict[str, str] | None = None, branch: str | None = None) -> str | None:
        """`branch` is the branch name to push to on the remote; None = same name as the current branch."""
        st = status or self.status()
        if remote not in (remotes if remotes is not None else self.remotes()):
            return f"No remote named “{remote}” — link a GitHub repository first"
        if not st.has_commits:
            return "There are no commits yet — commit first"
        if st.branch is None:
            return "HEAD is detached — switch to a branch before pushing"
        if st.operation:
            return f"A {st.operation} is in progress — finish or abort it first"
        if branch is not None and not valid_branch_name(branch):
            return f"“{branch}” is not a valid branch name"
        # ahead / behind only describe the branch the current one tracks: they say nothing about another target
        tracks_target = st.upstream == f"{remote}/{branch or st.branch}"
        if tracks_target and st.ahead == 0 and st.behind == 0:
            return "Everything is already pushed"
        if tracks_target and st.behind and not st.ahead:
            return f"The remote is {st.behind} commit(s) ahead — pull first"
        return None

    def git_version(self) -> tuple[int, ...]:
        """(2, 43, 0) for 'git version 2.43.0.windows.1'; () when it cannot be read."""
        m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", self._run("--version", check=False))
        return tuple(int(g) for g in m.groups() if g is not None) if m else ()

    def push(self, remote: str = "origin", token: str | None = None, timeout: float = 180,
             branch: str | None = None) -> str:
        """Push the current branch and set it as upstream. With `branch` the commits go to the branch of that
        name on the remote (created if it does not exist yet) instead of one named like the current branch.

        The token never lands in a URL or in argv: it is handed to git through the environment and is
        only sent to github.com. For this one command git is also told to
          * ignore credential helpers and askpass programs (Git Credential Manager, the helper that
            VS Code / PyCharm put into the environment ...) - they pop up windows, wait forever or
            answer with stale credentials instead of the token;
          * talk HTTPS to github.com even if origin is an SSH address (the token cannot be used by ssh).
        """
        st = self.status()
        reason = self.why_cannot_push(remote, st, branch=branch)
        if reason:
            raise GitError(reason)
        target = branch or st.branch
        args: list[str] = []
        env = {"GIT_TERMINAL_PROMPT": "0",          # never hang waiting for a password prompt
               "GCM_INTERACTIVE": "never",          # Git Credential Manager: no sign-in window
               "GIT_ASKPASS": "", "SSH_ASKPASS": ""}   # empty = "no helper", so nothing can pop up
        if token:
            version = self.git_version()
            if version and version < (2, 31):
                raise GitError(f"Your git is too old ({'.'.join(map(str, version))}): pushing with a token needs "
                               "git 2.31 or newer. Update it from https://git-scm.com/downloads")
            basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
            n = int(os.environ.get("GIT_CONFIG_COUNT") or 0)      # keep config the user's environment already has
            env.update({"GIT_CONFIG_COUNT": str(n + 1),
                        f"GIT_CONFIG_KEY_{n}": "http.https://github.com/.extraheader",
                        f"GIT_CONFIG_VALUE_{n}": f"Authorization: Basic {basic}"})
            args += ["-c", "credential.helper=",
                     "-c", "url.https://github.com/.insteadOf=git@github.com:",
                     "-c", "url.https://github.com/.insteadOf=ssh://git@github.com/"]
        log.info("git push: remote=%s %s -> %s git=%s token=%s extra_args=%s", remote, st.branch, target,
                 ".".join(map(str, self.git_version())), "yes" if token else "no", args)
        try:
            self._run(*args, "push", "--set-upstream", remote, f"HEAD:refs/heads/{target}",
                      env=env, timeout=timeout)
            log.info("git push: ok")
        except GitError as exc:
            log.warning("git push failed: %s", _redact(str(exc), token))
            raise GitError(_explain_push_error(str(exc), token)) from exc
        return f"Pushed {st.branch} to {remote}" + (f" as branch “{target}”" if target != st.branch else "")


def _redact(message: str, token: str | None) -> str:
    """The message without the token and without the Authorization header built from it."""
    if token:
        message = message.replace(token, "***")
        message = message.replace(base64.b64encode(f"x-access-token:{token}".encode()).decode(), "***")
    return re.sub(r"(?i)(authorization: *\w+ )\S+", r"\1***", message)


def _git_said(text: str, limit: int = 500) -> str:
    """The useful tail of git's own message (progress noise removed), for showing under our explanation."""
    lines = [l.strip() for l in text.splitlines()
             if l.strip() and not l.strip().startswith(("Enumerating", "Counting", "Compressing", "Writing",
                                                         "Delta", "Total", "To http", "To git@"))]
    out = "\n".join(lines)
    return out if len(out) <= limit else "…" + out[-limit:]


def _explain_push_error(message: str, token: str | None) -> str:
    """Turn git's stderr into a sentence that says what to do. The original text follows it, so a case
    that is not recognised (or recognised wrongly) can still be diagnosed from the screen."""
    text = _redact(message, token).strip()
    low = text.lower()
    why: str | None = None
    if "non-fast-forward" in low or "fetch first" in low or "tip of your current branch is behind" in low:
        why = "GitHub rejected the push: the remote has commits you do not have — pull first."
    elif "gh006" in low or "protected branch" in low:
        why = "GitHub rejected the push: this branch is protected — push to another branch and open a pull request."
    elif "gh013" in low or "push protection" in low or "secret scanning" in low:
        why = ("GitHub blocked the push because it found a secret (a token or password) in the commits. "
               "Remove it from the history, or follow the link in the message below to allow it.")
    elif "workflow" in low and "scope" in low:
        why = "The token may not change .github/workflows files: add the “workflow” scope to it."
    elif "gh001" in low or "file size limit" in low or "exceeds github" in low:
        why = "GitHub refuses files over 100 MB: remove the large file from the commits (or use Git LFS)."
    elif ("could not read username" in low or "terminal prompts disabled" in low or "authentication failed" in low
          or "invalid username or password" in low or "bad credentials" in low or "error: 401" in low):
        why = "GitHub did not accept the token (expired, revoked or mistyped). Create a new one and connect again."
    elif "permission to" in low and "denied" in low or "error: 403" in low or "write access" in low:
        why = ("The token has no write access to this repository. Classic token: scope “repo”; fine-grained: "
               "this repository with Contents → Read and write. For an organization the token may also need "
               "SSO authorization.")
    elif "repository not found" in low or "error: 404" in low:
        why = "Repository not found — it does not exist, or the token cannot see it (private repositories need access)."
    elif "ssl" in low and ("certificate" in low or "schannel" in low or "unable to get local issuer" in low):
        why = ("git does not trust the HTTPS certificate (antivirus / proxy / outdated CA store). On Windows try: "
               "git config --global http.sslBackend schannel")
    elif "could not resolve host" in low or "failed to connect" in low or "timed out" in low \
            or "connection was reset" in low or "unable to access" in low and "403" not in low:
        why = "Cannot reach GitHub — check your internet connection, proxy or firewall."
    if why is None:
        return _git_said(text) or "git push failed"
    detail = _git_said(text)
    return f"{why}\n\ngit said:\n{detail}" if detail else why


def parse_diff(text: str) -> list[FileDiff]:
    """Parse unified `git diff` output into FileDiff / Hunk / DiffLine objects."""
    files: list[FileDiff] = []
    cur: FileDiff | None = None
    hunk: Hunk | None = None
    old_no = new_no = 0
    for raw in text.split("\n"):
        if raw.startswith("diff --git "):
            m = re.match(r"diff --git a/(.*) b/(.*)$", raw)
            old, new = (m.group(1), m.group(2)) if m else ("?", "?")
            cur = FileDiff(path=new, old_path=old if old != new else None)
            files.append(cur)
            hunk = None
        elif cur is None:
            continue
        elif hunk is None and raw.startswith("new file mode"):
            cur.status = "A"
        elif hunk is None and raw.startswith("deleted file mode"):
            cur.status = "D"
        elif hunk is None and raw.startswith("rename from "):
            cur.status = "R"
        elif hunk is None and raw.startswith("Binary files"):
            cur.binary = True
        elif raw.startswith("@@"):
            m = _HUNK_RE.match(raw)
            if m:
                old_no, new_no = int(m.group(1)), int(m.group(2))
            hunk = Hunk(header=raw)
            cur.hunks.append(hunk)
        elif hunk is not None:
            if raw.startswith("+"):
                hunk.lines.append(DiffLine("add", raw[1:], None, new_no)); new_no += 1
            elif raw.startswith("-"):
                hunk.lines.append(DiffLine("del", raw[1:], old_no, None)); old_no += 1
            elif raw.startswith(" "):
                hunk.lines.append(DiffLine("ctx", raw[1:], old_no, new_no)); old_no += 1; new_no += 1
            # "\ No newline at end of file" and anything else is ignored
    return files
