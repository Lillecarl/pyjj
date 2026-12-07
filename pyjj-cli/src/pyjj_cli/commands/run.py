"""pyjj-cli command: run — run a command across a set of revisions.

Mirrors `cli/src/commands/run.rs`. Each revision is checked out into a
scratch slot under `.jj/run/default/`, the command runs there, and the
resulting tree is written back onto the revision. `pyjj.raw.RunPool` owns the
slots; this module owns the subprocess and the reporting.

Jobs run one at a time. `--jobs`/`run.jobs` still sizes the pool, because
the slot count is what decides how many build trees survive between
invocations, but nothing here runs in parallel yet. The repository result
does not depend on it: every command's tree lands in one map, and one
rewrite pass applies them all.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pyjj

from .common import (
    CommandError,
    _check_rewritable,
    _commit_summary,
    _finish,
    _load,
    _resolve_all,
    _start_transaction,
)

if TYPE_CHECKING:
    import argparse

# `revsets.run` in `cli/src/config/revsets.toml`.
_DEFAULT_REVSET = "reachable(@, mutable())"


def _resolve_jobs(settings: pyjj.raw.UserSettings, jobs: int | None) -> int:
    """Precedence: `--jobs`, the `run.jobs` config key, 1."""
    if jobs is not None:
        if jobs < 1:
            raise CommandError(
                f"invalid value for `--jobs`: {jobs} (must be a positive integer)")
        return jobs
    configured = settings.get_int("run.jobs")
    if configured is None:
        return 1
    if configured < 1:
        raise CommandError(
            f"invalid value for `run.jobs`: {configured} (must be a positive integer)")
    return configured


def _subdir(workspace_root: str, use_root: bool) -> str | None:
    """Where in each checked-out tree the command should run.

    `None` means the tree root (`--root`). Otherwise it is the invocation
    directory relative to the workspace root, so `pyjj run` from a
    subdirectory runs the command in the same subdirectory of every
    revision. A cwd outside the workspace gives the empty string, which
    is the root as well -- the same fallback jj takes.
    """
    if use_root:
        return None
    try:
        return str(Path(os.path.realpath(os.getcwd())).relative_to(
            os.path.realpath(workspace_root)))
    except ValueError:
        return ""


def _sparsity(ws: pyjj.raw.Workspace, args: argparse.Namespace) -> list[str] | None:
    """What each slot checks out, for `--sparse-patterns`.

    `full` (the binding default, `None`) materializes the whole tree;
    `empty` (`[]`) nothing; `copy` (jj's default) the workspace's own
    patterns -- `[""]` is "everything", which the binding reads the
    same way `sparse set` does.
    """
    choice = getattr(args, "sparse_patterns", "copy")
    if choice == "full":
        return None
    if choice == "empty":
        return []
    return ws.sparse_patterns()


def _status_text(returncode: int) -> str:
    """Rust's `ExitStatus` Display, which is what jj's error message
    interpolates."""
    if returncode < 0:
        return f"signal: {-returncode}"
    return f"exit status: {returncode}"


def _failed_runs(spec: str, failures: int) -> int:
    """`--keep-changes` defers the failures to one error after the write."""
    if not failures:
        return 0
    print(f"Error: the command '{spec}' failed {failures} time(s).", file=sys.stderr)
    return 1


def run(args: argparse.Namespace) -> int:
    """`jj run [-r REVSETS] [-j JOBS] COMMAND [ARGS...]`."""
    try:
        settings, ws, repo = _load(args)
    except (pyjj.WorkspaceLoadError, pyjj.RepoLoadError) as e:
        print(f"Error: {e.message}", file=sys.stderr)
        return 1

    try:
        expressions = list(args.revisions or []) or [_DEFAULT_REVSET]
        commits = _resolve_all(repo, settings, expressions)
        # Not write_tx: the transaction spans the subprocess loop and the
        # load carries this command's exit-2 error mapping.
        tx = _start_transaction(repo, settings)
        ignore_changes = getattr(args, "ignore_changes", False)
        ignore_errors = getattr(args, "ignore_errors", False)
        keep_changes = getattr(args, "keep_changes", False)
        failures = 0
        if not ignore_changes:
            _check_rewritable(tx, settings, commits)
        jobs = _resolve_jobs(settings, args.jobs)
        passthrough = getattr(args, "passthrough", False)
        if passthrough and jobs > 1:
            raise CommandError(
                "cannot use --passthrough with more than one job")
        if ignore_changes and getattr(args, "restore_descendants", False):
            raise CommandError(
                "the argument '--ignore-changes' cannot be used with "
                "'--restore-descendants'")

        # `argparse.REMAINDER` keeps a leading `--` separator; jj's clap
        # does not.
        extra = list(args.args or [])
        if extra and extra[0] == "--":
            extra = extra[1:]
        argv = [args.command] + extra
        spec = " ".join(argv)

        subdir = _subdir(ws.workspace_root, args.root)
        pool = pyjj.raw.RunPool(ws.repo_path, jobs, clean=args.clean,
                            sparsity=_sparsity(ws, args))

        new_trees: dict[str, pyjj.raw.TreeId] = {}
        for commit in commits:
            slot = pool.acquire(commit)
            try:
                exec_dir = slot.working_copy_dir
                if subdir:
                    exec_dir = os.path.join(exec_dir, subdir)
                if not os.path.isdir(exec_dir):
                    # The directory `pyjj run` was invoked from does not
                    # exist in this revision, so there is nothing to run.
                    slot.discard()
                    print(f"Skipped commit {commit.id.hex()}: directory does "
                          f"not exist: {subdir}")
                    continue
                env = dict(os.environ)
                env["JJ_WORKSPACE_ROOT"] = slot.working_copy_dir
                env["JJ_CHANGE_ID"] = commit.change_id.reverse_hex()
                env["JJ_COMMIT_ID"] = commit.id.hex()
                try:
                    if passthrough:
                        # Stdout and stderr go straight to the terminal,
                        # so TTY-aware programs work; stdin stays null.
                        # There is nothing to buffer and emit afterwards.
                        proc = subprocess.run(
                            argv, cwd=exec_dir, env=env,
                            stdin=subprocess.DEVNULL, check=False)
                        dirty, tree_id = slot.finish(proc.returncode == 0 or keep_changes)
                    else:
                        proc = subprocess.run(
                            argv, cwd=exec_dir, env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, check=False)
                        dirty, tree_id = slot.finish(proc.returncode == 0 or keep_changes)
                except OSError as e:
                    slot.finish(False)
                    raise CommandError(f"failed to run `{spec}`: {e}")
            finally:
                # Releases the slot directory only; the snapshotted
                # tree (`tree_id`, captured above) already lives in the
                # store and survives this.
                slot.discard()

            # Buffered and emitted whole, so one revision's output never
            # interleaves with another's. Under `--passthrough` the
            # streams already went to the terminal, so there is nothing
            # to emit.
            if not passthrough:
                if proc.stdout:
                    sys.stdout.buffer.write(proc.stdout)
                    sys.stdout.buffer.flush()
                if proc.stderr:
                    sys.stderr.buffer.write(proc.stderr)
                    sys.stderr.buffer.flush()
            if proc.returncode != 0 and not ignore_errors:
                failure = (f"the command '{spec}' failed with "
                           f"{_status_text(proc.returncode)}\nHint: Failed revision: "
                           f"{_commit_summary(repo, settings, commit)}")
                if not keep_changes:
                    raise CommandError(failure)
                print(f"Warning: {failure}", file=sys.stderr)
                failures += 1
            if dirty and tree_id is not None and not ignore_changes:
                new_trees[commit.id.hex()] = tree_id

        if ignore_changes or not new_trees:
            # The command changed nothing anywhere. jj drops the empty
            # transaction rather than committing it -- `finish()` in
            # `cli/src/cli_util.rs` returns early on `!has_changes()` --
            # so no operation is written, and the only trace is the
            # message every other no-op rewrite prints.
            print("Nothing changed.", file=sys.stderr)
            return _failed_runs(spec, failures)

        count, moved = tx.run_rewrite(
            [c.id for c in commits], new_trees,
            restore_descendants=args.restore_descendants)
        print(f"Rewrote {count} commits.")
        if moved > 0:
            if args.restore_descendants:
                print(f"Rebased {moved} descendant commits (while preserving "
                      f"their content).")
            else:
                print(f"Rebased {moved} descendant commits.")
        _finish(tx, f"run: rewrite {count} commits", settings, ws, repo)
        return _failed_runs(spec, failures)
    except CommandError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except pyjj.JjError as e:
        print(f"Error: {getattr(e, 'message', e)}", file=sys.stderr)
        return 1
