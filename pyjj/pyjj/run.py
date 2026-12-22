"""`jj run`'s loop: check out each revision into a scratch slot, run a
command there, and keep the tree it leaves.

Shared by `pyjj run` and `pyjj.Transaction.run`. Ported from jj 0.48's
`cli/src/commands/run.rs`. The slots are `pyjj.raw.RunPool`'s, under
`.jj/run/default/`; they persist between runs, so a build tree survives.
Nothing here prints: `execute` yields one `Outcome` per revision, as it
finishes, and the caller decides what to show and when to stop.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import pyjj_bindings as _bindings

from .session import PyjjError

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Sequence

    from pyjj_bindings import Commit, TreeId, UserSettings, Workspace

__all__ = ["Outcome", "RunFailed", "Sparse", "execute", "jobs", "sparsity", "subdirectory"]

#: `--sparse-patterns`: the invoking workspace's own patterns, the
#: whole tree, or nothing.
Sparse = Literal["copy", "full", "empty"]


class RunFailed(PyjjError):
    """A run exited non-zero, so jj stops and writes nothing.
    `returncode`, `stdout` and `stderr` are that run's."""

    def __init__(self, command: str, outcome: Outcome) -> None:
        status = outcome.returncode or 0
        text = f"signal: {-status}" if status < 0 else f"exit status: {status}"
        super().__init__(f"the command '{command}' failed with {text} "
                         f"in commit {outcome.commit.id.hex()[:12]}")
        self.returncode = status
        self.stdout = outcome.stdout
        self.stderr = outcome.stderr


@dataclass(frozen=True, slots=True)
class Outcome:
    """One revision's run.

    `returncode` is `None` when the revision was skipped because the
    subdirectory does not exist in it. `tree` is the tree the run left,
    when it changed anything and the change is kept: a failed run keeps
    nothing unless `keep_changes` was asked for.
    """

    commit: Commit
    returncode: int | None
    stdout: bytes = b""
    stderr: bytes = b""
    tree: TreeId | None = None

    @property
    def skipped(self) -> bool:
        return self.returncode is None

    @property
    def failed(self) -> bool:
        return self.returncode is not None and self.returncode != 0


def jobs(settings: UserSettings, requested: int | None = None) -> int:
    """How many slots: `requested`, else `run.jobs`, else 1."""
    if requested is not None:
        if requested < 1:
            raise PyjjError(f"invalid value for `--jobs`: {requested} "
                            "(must be a positive integer)")
        return requested
    configured = settings.get_int("run.jobs")
    if configured is None:
        return 1
    if configured < 1:
        raise PyjjError(f"invalid value for `run.jobs`: {configured} "
                        "(must be a positive integer)")
    return configured


def sparsity(workspace: Workspace, choice: Sparse) -> list[str] | None:
    """What each slot checks out: `None` is the whole tree, `[]`
    nothing, else the invoking workspace's patterns."""
    if choice == "full":
        return None
    if choice == "empty":
        return []
    return workspace.sparse_patterns()


def subdirectory(workspace_root: str, cwd: str | os.PathLike[str]) -> str:
    """`cwd` relative to the workspace root: where in each checkout the
    command runs. A `cwd` outside the workspace is the root, as in jj."""
    try:
        return str(Path(os.path.realpath(cwd)).relative_to(os.path.realpath(workspace_root)))
    except ValueError:
        return ""


def execute(workspace: Workspace, commits: Sequence[Commit],
            command: Sequence[str] | Callable[[Path, Commit], bool | None], *,
            jobs: int = 1, clean: bool = False, sparse: list[str] | None = None,
            subdir: str = "", keep_changes: bool = False,
            capture: bool = True) -> Generator[Outcome]:
    """Run `command` in a checkout of each commit, one at a time.

    `commits` come children first, as a revset yields them, and run
    parents first.

    `command` is an argv, run with stdin closed and `JJ_WORKSPACE_ROOT`,
    `JJ_CHANGE_ID` and `JJ_COMMIT_ID` set, or a Python function. Output
    is captured unless `capture` is false, when it goes straight to the
    terminal as `--passthrough` does. Raises `PyjjError` when the
    command cannot start.
    """
    pool = _bindings.RunPool(workspace.repo_path, jobs, clean=clean, sparsity=sparse)
    for commit in reversed(commits):
        slot = pool.acquire(commit)
        try:
            where = Path(slot.working_copy_dir, subdir)
            if not where.is_dir():
                yield Outcome(commit, None)
                continue
            stdout = stderr = b""
            try:
                if callable(command):
                    returncode = 1 if command(where, commit) is False else 0
                else:
                    env = {**os.environ, "JJ_WORKSPACE_ROOT": slot.working_copy_dir,
                           "JJ_CHANGE_ID": commit.change_id.reverse_hex(),
                           "JJ_COMMIT_ID": commit.id.hex()}
                    try:
                        done = subprocess.run(list(command), cwd=where, env=env,
                                              stdin=subprocess.DEVNULL,
                                              capture_output=capture, check=False)
                    except OSError as e:
                        raise PyjjError(f"failed to run `{' '.join(command)}`: {e}") from e
                    returncode = done.returncode
                    stdout, stderr = done.stdout or b"", done.stderr or b""
            except BaseException:
                # Keeps nothing of a run that raised.
                slot.finish(False)
                raise
            dirty, tree = slot.finish(returncode == 0 or keep_changes)
            yield Outcome(commit, returncode, stdout, stderr,
                          tree if dirty and tree is not None else None)
        finally:
            # Frees the slot directory; the tree is already in the store.
            slot.discard()
