"""Read-only access to a Git repository through the `git` CLI.

THREADLINE deliberately reads Git history instead of watching the filesystem
(no watchdog): history is the source of truth and it never floods us with events.
"""
from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from .models import Branch, Commit, DiffLine, FileDiff, Hunk, RepoSnapshot, RepoStatus

_SEP = "\x1f"
_END = "\x1e"
_LOG_FORMAT = _SEP.join(["%H", "%P", "%an", "%ae", "%aI", "%D", "%s"]) + _END
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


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
            raise GitError(f"git {args[0]} timed out after {int(exc.timeout)} s") from exc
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
                        remotes: dict[str, str] | None = None) -> str | None:
        st = status or self.status()
        if remote not in (remotes if remotes is not None else self.remotes()):
            return f"No remote named “{remote}” — link a GitHub repository first"
        if not st.has_commits:
            return "There are no commits yet — commit first"
        if st.branch is None:
            return "HEAD is detached — switch to a branch before pushing"
        if st.operation:
            return f"A {st.operation} is in progress — finish or abort it first"
        if st.upstream and st.ahead == 0 and st.behind == 0:
            return "Everything is already pushed"
        if st.behind and not st.ahead:
            return f"The remote is {st.behind} commit(s) ahead — pull first"
        return None

    def push(self, remote: str = "origin", token: str | None = None, timeout: float = 180) -> str:
        """Push the current branch and set it as upstream. The token never lands in a URL or argv:
        it is handed to git through the environment and only sent to github.com."""
        st = self.status()
        reason = self.why_cannot_push(remote, st)
        if reason:
            raise GitError(reason)
        env = {"GIT_TERMINAL_PROMPT": "0"}          # never hang waiting for a password prompt
        if token:
            basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
            env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
                       GIT_CONFIG_VALUE_0=f"Authorization: Basic {basic}")
        try:
            self._run("push", "--set-upstream", remote, f"HEAD:refs/heads/{st.branch}",
                      env=env, timeout=timeout)
        except GitError as exc:
            raise GitError(_explain_push_error(str(exc), token)) from exc
        return f"Pushed {st.branch} to {remote}"


def _explain_push_error(message: str, token: str | None) -> str:
    text = message.replace(token, "***") if token else message
    low = text.lower()
    if "non-fast-forward" in low or "fetch first" in low:
        return "GitHub rejected the push: the remote has commits you do not have — pull first."
    if "protected branch" in low:
        return "GitHub rejected the push: this branch is protected — push to another branch and open a pull request."
    if "authentication failed" in low or "invalid username or password" in low or "403" in low:
        return "GitHub refused the token. It needs write access to this repository (scope “repo”, or Contents: read & write)."
    if "repository not found" in low or "not found" in low:
        return "Repository not found — it does not exist, or the token cannot see it."
    if "could not resolve host" in low or "unable to access" in low:
        return "Cannot reach GitHub — check your internet connection."
    return text.strip() or "git push failed"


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
