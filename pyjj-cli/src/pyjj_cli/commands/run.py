"""pyjj-cli command: run — run a command across a set of revisions.

Mirrors `cli/src/commands/run.rs`. Each revision is checked out into a
scratch slot under `.jj/run/default/`, the command runs there, and the
resulting tree is written back onto the revision. `pyjj.run` owns the
slots and the subprocess; this module owns the reporting.

Jobs run one at a time. `--jobs`/`run.jobs` still sizes the pool, because
the slot count is what decides how many build trees survive between
invocations, but nothing here runs in parallel yet. The repository result
does not depend on it: every command's tree lands in one map, and one
rewrite pass applies them all.
"""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

import pyjj
from pyjj import run as _run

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
        expressions = (list(args.revisions or [])
                       or [settings.get_string("revsets.run") or "reachable(@, mutable())"])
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
        jobs = _run.jobs(settings, args.jobs)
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

        subdir = "" if args.root else _run.subdirectory(ws.workspace_root, os.getcwd())
        new_trees: dict[str, pyjj.raw.TreeId] = {}
        outcomes = _run.execute(
            ws, commits, argv, jobs=jobs, clean=args.clean,
            sparse=_run.sparsity(ws, getattr(args, "sparse_patterns", "copy")),
            subdir=subdir, keep_changes=keep_changes,
            # Under --passthrough the streams go straight to the
            # terminal, so TTY-aware programs work.
            capture=not passthrough)
        for done in outcomes:
            commit = done.commit
            if done.skipped:
                print(f"Skipped commit {commit.id.hex()}: directory does "
                      f"not exist: {subdir}")
                continue
            # Buffered and emitted whole, so one revision's output never
            # interleaves with another's.
            if done.stdout:
                sys.stdout.buffer.write(done.stdout)
                sys.stdout.buffer.flush()
            if done.stderr:
                sys.stderr.buffer.write(done.stderr)
                sys.stderr.buffer.flush()
            if done.failed and not ignore_errors:
                failure = (f"the command '{spec}' failed with "
                           f"{_status_text(done.returncode or 0)}\nHint: Failed revision: "
                           f"{_commit_summary(repo, settings, commit)}")
                if not keep_changes:
                    outcomes.close()
                    raise CommandError(failure)
                print(f"Warning: {failure}", file=sys.stderr)
                failures += 1
            if done.tree is not None and not ignore_changes:
                new_trees[commit.id.hex()] = done.tree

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
    except (CommandError, pyjj.PyjjError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except pyjj.JjError as e:
        print(f"Error: {getattr(e, 'message', e)}", file=sys.stderr)
        return 1
