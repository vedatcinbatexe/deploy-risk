"""Read-only access to a local git clone (ARCHITECTURE §3.1).

Only plumbing commands that read are ever run (``rev-parse``, ``ls-tree``,
``cat-file``, ``rev-list``, ``log``, ``diff``, ``patch-id``); there is no method that
writes. ``GIT_OPTIONAL_LOCKS=0`` stops git from refreshing the index as a side
effect, and the user's and system git config are ignored so aliases, hooks or
pagers can't change the output.

Git gives drift a direction without any baseline: ``commits(prod, test)`` are
the commits test has and prod doesn't. Patch-ids make a cherry-picked commit
equal to its original, so "tested" means "the same change was on test", not
"the same SHA".
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

_ENV: Final = {
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_TERMINAL_PROMPT": "0",
    "LC_ALL": "C",
}
_REMOTE: Final = "origin/"
_RECORD: Final = "\x1e"
_FIELD: Final = "\x1f"


class GitError(RuntimeError):
    """A git command failed (bad ref, not a repository, …)."""


@dataclass(frozen=True, slots=True)
class TreeEntry:
    path: str  # repo-relative, "/" separators
    blob: str  # git object id
    mode: str  # "100644", "100755", "120000" (symlink)


@dataclass(frozen=True, slots=True)
class Commit:
    sha: str
    subject: str
    author: str
    date: str  # ISO 8601, author date
    files: tuple[str, ...]  # paths changed by the commit (vs its first parent)
    patch_id: str | None = None  # None for commits without a diff (e.g. empty)

    @property
    def short(self) -> str:
        return self.sha[:7]


class GitRepo:
    def __init__(self, path: Path | str, *, timeout_s: float = 120.0) -> None:
        self.path = Path(path)
        self.timeout_s = timeout_s
        if not self.path.is_dir():
            raise GitError(f"not a directory: {self.path}")
        inside = self._git("rev-parse", "--is-inside-work-tree", "--is-bare-repository")
        if "true" not in inside.split():
            raise GitError(f"not a git repository: {self.path}")

    # --- low level ---------------------------------------------------------------------
    def _run(self, args: Sequence[str], stdin: bytes | None = None) -> bytes:
        env = {**os.environ, **_ENV}
        try:
            done = subprocess.run(  # noqa: S603 - argv list, no shell
                ["git", "-C", str(self.path), "-c", "core.quotePath=false", *args],  # noqa: S607
                input=stdin, capture_output=True, env=env, timeout=self.timeout_s, check=False,
            )  # fmt: skip
        except FileNotFoundError as exc:
            raise GitError("git is not installed") from exc
        except subprocess.TimeoutExpired as exc:
            raise GitError(f"git {args[0]} timed out after {self.timeout_s}s") from exc
        if done.returncode != 0:
            message = done.stderr.decode(errors="replace").strip()
            raise GitError(f"git {args[0]} failed: {message or done.returncode}")
        return done.stdout

    def _git(self, *args: str) -> str:
        return self._run(args).decode()

    # --- refs and trees ----------------------------------------------------------------
    def resolve(self, ref: str) -> str:
        """Full commit SHA of a ref (branch, tag, SHA, ``HEAD~2`` …).

        A branch that exists only as ``origin/<ref>`` resolves too: a CI checkout
        has the environment branches (``env/test``) as remote-tracking refs only.
        """
        if ref.startswith("-"):
            raise GitError(f"invalid ref: {ref!r}")
        try:
            return self._rev_parse(ref)
        except GitError:
            if ref.startswith(_REMOTE):
                raise
            try:
                return self._rev_parse(_REMOTE + ref)
            except GitError:
                pass
            raise

    def _rev_parse(self, ref: str) -> str:
        return self._git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").strip()

    def changed_files(self, base: str, head: str) -> list[str]:
        """Paths ``head`` changed since it diverged from ``base`` (``git diff base...head``)."""
        span = f"{self.resolve(base)}...{self.resolve(head)}"
        out = self._run(["diff", "--name-only", "-z", "--no-renames", span])
        return [p.decode("utf-8", errors="surrogateescape") for p in out.split(b"\0") if p]

    def tree(self, ref: str) -> dict[str, TreeEntry]:
        """Every file at ``ref``. Submodules are skipped."""
        out = self._run(["ls-tree", "-r", "-z", "--full-tree", self.resolve(ref)])
        entries: dict[str, TreeEntry] = {}
        for record in out.split(b"\0"):
            if not record:
                continue
            meta, _, raw_path = record.partition(b"\t")
            mode, kind, blob = meta.decode().split()
            if kind != "blob":
                continue
            path = raw_path.decode("utf-8", errors="surrogateescape")
            entries[path] = TreeEntry(path, blob, mode)
        return entries

    def read_blobs(self, blobs: Iterable[str]) -> dict[str, bytes]:
        """Contents of many blobs in one ``cat-file --batch`` call."""
        wanted = list(dict.fromkeys(blobs))
        if not wanted:
            return {}
        out = self._run(["cat-file", "--batch"], stdin=("\n".join(wanted) + "\n").encode())
        contents: dict[str, bytes] = {}
        pos = 0
        for blob in wanted:
            header_end = out.index(b"\n", pos)
            header = out[pos:header_end].decode().split()
            if len(header) < 3 or header[1] == "missing":
                raise GitError(f"blob not found: {blob}")
            size = int(header[2])
            start = header_end + 1
            contents[blob] = out[start : start + size]
            pos = start + size + 1  # trailing newline after each object
        return contents

    def read_file(self, ref: str, path: str) -> bytes | None:
        entry = self.tree(ref).get(path)
        return None if entry is None else self.read_blobs([entry.blob])[entry.blob]

    # --- history -----------------------------------------------------------------------
    def merge_base(self, a: str, b: str) -> str | None:
        try:
            return self._git("merge-base", self.resolve(a), self.resolve(b)).strip() or None
        except GitError:
            return None

    def commits(self, exclude: str, include: str) -> list[Commit]:
        """Non-merge commits reachable from ``include`` but not from ``exclude`` (oldest first).

        Each commit carries the files it changed and its stable patch-id.
        """
        span = f"{self.resolve(exclude)}..{self.resolve(include)}"
        log = self._git(
            "log", "--no-merges", "--reverse", "--name-only", "--no-renames",
            f"--format={_RECORD}%H{_FIELD}%an{_FIELD}%aI{_FIELD}%s", span,
        )  # fmt: skip
        patch_ids = self._patch_ids(span)
        commits: list[Commit] = []
        for record in log.split(_RECORD):
            if not record.strip():
                continue
            header, _, rest = record.partition("\n")
            sha, author, date, subject = header.split(_FIELD, 3)
            files = tuple(line for line in rest.splitlines() if line)
            commits.append(Commit(sha, subject, author, date, files, patch_ids.get(sha)))
        return commits

    def _patch_ids(self, span: str) -> dict[str, str]:
        diff = self._run(["log", "--no-merges", "-p", "--no-color", "--format=commit %H", span])
        if not diff.strip():
            return {}
        out = self._run(["patch-id", "--stable"], stdin=diff).decode()
        ids: dict[str, str] = {}
        for line in out.splitlines():
            patch_id, _, sha = line.partition(" ")
            ids[sha] = patch_id
        return ids


def unmatched(commits: Sequence[Commit], others: Iterable[Commit]) -> list[Commit]:
    """``commits`` whose change (patch-id) is not among ``others``.

    ``unmatched(repo.commits(test, release), repo.commits(release, test))`` is
    the release's work that was never on test, cherry-picks counted as tested.
    """
    seen = {c.patch_id for c in others if c.patch_id}
    return [c for c in commits if c.patch_id is None or c.patch_id not in seen]


def touched_files(commits: Iterable[Commit]) -> Mapping[str, list[Commit]]:
    """path → the commits (in order) that changed it."""
    by_path: dict[str, list[Commit]] = {}
    for commit in commits:
        for path in commit.files:
            by_path.setdefault(path, []).append(commit)
    return by_path
