"""bisect subcommand: run — binary-search for the first bad revision.

Mirrors `cli/src/commands/bisect/run.rs`. The search itself is
`pyjj.raw.Bisector`; this module only drives it, and the order of repo
operations matters: each candidate is checked out in its own
transaction described `Updated to revision <hex> for bisection`, the
same shape `jj` writes, so the operation log comes out the same.
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import CommandError, _finish, _load, _reload, _start_transaction

if TYPE_CHECKING:
    import argparse

# The exit-status protocol `jj bisect run` documents.
_SKIP_STATUS = 125
_ABORT_STATUS = 127


def _evaluation_for(status: int) -> str:
    if status == 0:
        return "good"
    if status == _SKIP_STATUS:
        return "skip"
    if status == _ABORT_STATUS:
        return "abort"
    return "bad"


def _summary(commit: pyjj.raw.Commit) -> str:
    """A one-line commit summary, in the shape `pyjj log` uses."""
    description = commit.description.splitlines()[0] if commit.description else "(no description set)"
    return f"{commit.change_id.reverse_hex()[:8]} {commit.id.hex()[:8]} {description}"


def bisect_run(args: argparse.Namespace) -> int:
    if not getattr(args, "cmd", None):
        print("Error: Command argument is required", file=sys.stderr)
        return 2

    try:
        settings, ws, repo = _load(args)
    except (pyjj.WorkspaceLoadError, pyjj.RepoLoadError) as e:
        print(f"Error: {e.message}", file=sys.stderr)
        return 1

    # The op to roll back to. Captured before the search creates anything.
    initial_op = repo.operation_id

    try:
        bisector = pyjj.raw.Bisector(repo, settings, list(args.range))
    except (pyjj.JjError, ValueError) as e:
        print(f"Error: {getattr(e, 'message', e)}", file=sys.stderr)
        return 1

    # `argparse.REMAINDER` keeps a leading `--` separator; jj's clap does not.
    extra = list(getattr(args, "cmd_args", None) or [])
    if extra and extra[0] == "--":
        extra = extra[1:]
    argv = [args.cmd] + extra

    def _check_out(commit: pyjj.raw.Commit) -> int | None:
        """Check out `commit` for one evaluation, like `evaluate_commit`
        in `cli/src/commands/bisect/run.rs` does. Returns None, or an
        exit code when the checkout itself failed."""
        commit_id_hex = commit.id.hex()
        try:
            # Not write_tx: repo/ws are rebound by _reload around every
            # evaluation, and a fresh _load would reseed the RNG.
            tx = _start_transaction(repo, settings)
            tx.check_out(ws.workspace_name, commit)
            _finish(tx, f"Updated to revision {commit_id_hex} for bisection",
                    settings, ws, repo)
        except (pyjj.JjError, CommandError) as e:
            print(f"Error: {getattr(e, 'message', e)}", file=sys.stderr)
            return 1
        return None

    def _evaluate(commit: pyjj.raw.Commit):
        """Run the command against `commit`; returns (evaluation, status)."""
        env = os.environ.copy()
        # jj also sets JJ_EXECUTABLE_PATH (its own binary); there is no
        # jj binary to point at from here, so only the target travels.
        env["JJ_BISECT_TARGET"] = commit.id.hex()
        try:
            status = subprocess.run(argv, cwd=ws.workspace_root, env=env).returncode
        except OSError as e:
            print(f"Error: Failed to run evaluation command: {e}", file=sys.stderr)
            return None
        return _evaluation_for(status), status

    def _print_search_complete():
        print("Search complete. To discard any revisions created during search, run:")
        print(f"  jj op restore {initial_op[:12]}")

    if not getattr(args, "trust_endpoints", False):
        # The pre-bisection checks: every revision `Bisector` assumes
        # bad or good is evaluated once up front, and a mismatch fails
        # the whole run before the search starts. `--trust-endpoints`
        # skips this, like `jj`'s own flag.
        try:
            checks = bisector.verify_steps()
        except (pyjj.JjError, ValueError) as e:
            print(f"Error: {getattr(e, 'message', e)}", file=sys.stderr)
            return 1
        for commit, expected in checks:
            if args.find_good:
                # The assumptions flip with the search direction.
                expected = pyjj.raw.Bisector.invert(expected)
            print(f"Pre-bisection check: ensuring this revision is {expected}:")
            print(_summary(commit))
            if (rc := _check_out(commit)) is not None:
                return rc
            outcome = _evaluate(commit)
            if outcome is None:
                return 1
            evaluation, status = outcome
            if evaluation != expected:
                # jj renders the outcome with `Evaluation`'s Display
                # (`skipped`/`aborted`), while the mark vocabulary says
                # `skip`/`abort` -- the message follows jj.
                shown = {"good": "good", "bad": "bad", "skip": "skipped",
                         "abort": "aborted"}[evaluation]
                # `status.code().unwrap_or(-1)`: a signal death has no
                # code, and prints as -1.
                code = status if status >= 0 else -1
                print(f"Cannot bisect: this revision was expected to be {expected}, "
                      f"but was {shown} (exit status: {code}) instead.")
                _print_search_complete()
                print("Error: Bisection preconditions failed", file=sys.stderr)
                return 1
            # As in the main loop below: the evaluation command may
            # have run `jj`, so reload -- keeping the same settings
            # object, so the change-id RNG sequence continues.
            try:
                ws, repo = _reload(settings, args)
            except (pyjj.WorkspaceLoadError, pyjj.RepoLoadError) as e:
                print(f"Error: {e.message}", file=sys.stderr)
                return 1

    while True:
        try:
            step = bisector.next_step()
        except (pyjj.JjError, ValueError) as e:
            print(f"Error: {getattr(e, 'message', e)}", file=sys.stderr)
            return 1

        if step.kind == "done":
            break

        commit = step.commit
        if commit is None:
            print(f"Error: bisection step {step.kind!r} names no revision", file=sys.stderr)
            return 1
        lower, upper = bisector.remaining_count()
        steps = 0
        while (1 << steps) < lower + 1:
            steps += 1
        if upper == lower:
            print(f"Bisecting: {lower} revisions left to test after this "
                  f"(roughly {steps} steps)")
        else:
            print(f"Bisecting: at least {lower} revisions left to test after this "
                  f"(at least roughly {steps} steps)")
        print(f"Now evaluating: {_summary(commit)}")

        if (rc := _check_out(commit)) is not None:
            return rc

        outcome = _evaluate(commit)
        if outcome is None:
            return 1
        evaluation, _status = outcome
        print({
            "good": "The revision is good.",
            "bad": "The revision is bad.",
            "skip": "It could not be determined if the revision is good or bad.",
            "abort": "Evaluation command returned 127 (command not found) - "
                     "aborting bisection.",
        }[evaluation])
        print()

        if args.find_good:
            # Looking for the first good revision inverts good and bad.
            # Skip and abort keep their meaning.
            evaluation = pyjj.raw.Bisector.invert(evaluation)
        bisector.mark(commit.id, evaluation)

        # The evaluation command may have run `jj`, so reload -- but keep
        # the same settings object. A fresh one would reseed jj_lib's
        # change-id RNG and make every checked-out commit draw the same
        # id, where `jj` draws a new one each time.
        try:
            ws, repo = _reload(settings, args)
        except (pyjj.WorkspaceLoadError, pyjj.RepoLoadError) as e:
            print(f"Error: {e.message}", file=sys.stderr)
            return 1

    _print_search_complete()

    target = "good" if args.find_good else "bad"
    if step.result == "abort":
        print("Error: Bisection aborted", file=sys.stderr)
        return 1
    if step.result == "indeterminate":
        print(f"Error: Could not find the first {target} revision. "
              "Was the input range empty?", file=sys.stderr)
        return 1

    found = list(step.commits)
    if step.result == "found" and len(found) == 1:
        print(f"The first {target} revision is: {_summary(found[0])}")
    else:
        print(f"The first {target} revisions are:")
        for commit in found:
            print(_summary(commit))
        if step.possibly_bad:
            print(f"These revisions may also be {target}, but couldn't be "
                  f"evaluated:")
            for commit in step.possibly_bad:
                print(_summary(commit))
    return 0
