"""Read-only access to a Git repository through the `git` CLI.

THREADLINE deliberately reads Git history instead of watching the filesystem
(no watchdog): history is the source of truth and it never floods us with events.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from .models import Branch, Commit, DiffLine, FileDiff, Hunk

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
    def _run(self, *args: str, check: bool = True) -> str:
        try:
            proc = subprocess.run(
                [find_git(), "-c", "core.quotepath=off", *args],
                cwd=self.path, capture_output=True, text=True,
                encoding="utf-8", errors="replace", creationflags=_NO_WINDOW,
            )
        except FileNotFoundError as exc:      # folder vanished, or git disappeared
            raise GitError(f"Cannot run git in {self.path}: {exc}") from exc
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
