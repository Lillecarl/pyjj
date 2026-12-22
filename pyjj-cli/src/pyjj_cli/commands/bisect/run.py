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
from typing import TYPE_CHECKING

import pyjj
from pyjj import run as _run

from ... import report
from ..common import (
    CommandError,
    _finish,
    _load,
    _reload,
    _start_transaction,
)

if TYPE_CHECKING:
    import argparse

def _summary(commit: pyjj.raw.Commit) -> str:
    """A one-line commit summary, in the shape `pyjj log` uses."""
    description = commit.description.splitlines()[0] if commit.description else "(no description set)"
    return f"{commit.change_id.reverse_hex()[:8]} {commit.id.hex()[:8]} {description}"


def bisect_run(args: argparse.Namespace) -> int:
    if not getattr(args, "cmd", None):
        raise CommandError("Command argument is required", exit_code=2)

    settings, ws, repo = _load(args)
    isolated = args.isolated or args.sandbox

    # The op to roll back to. Captured before the search creates anything.
    initial_op = repo.operation_id

    bisector = pyjj.raw.Bisector(repo, settings, list(args.range))

    argv = [args.cmd, *args.cmd_args]

    def _check_out(commit: pyjj.raw.Commit) -> None:
        """Check out `commit` for one evaluation, like `evaluate_commit`
        in `cli/src/commands/bisect/run.rs` does."""
        commit_id_hex = commit.id.hex()
        # Not write_tx: repo/ws are rebound by _reload around every
        # evaluation, and a fresh _load would reseed the RNG.
        tx = _start_transaction(repo, settings)
        tx.check_out(ws.workspace_name, commit)
        _finish(tx, f"Updated to revision {commit_id_hex} for bisection",
                settings, ws, repo)

    def _evaluate(commit: pyjj.raw.Commit):
        """Run the command against `commit`; returns (evaluation, status)."""
        if isolated:
            done, = _run.execute(ws, [commit], argv, discard=True, capture=False,
                                 env={"JJ_BISECT_TARGET": commit.id.hex()},
                                 sandbox=args.sandbox)
            status = done.returncode or 0
            return pyjj.bisect.evaluation_for(status), status
        env = os.environ.copy()
        # jj also sets JJ_EXECUTABLE_PATH (its own binary); there is no
        # jj binary to point at from here, so only the target travels.
        env["JJ_BISECT_TARGET"] = commit.id.hex()
        try:
            status = subprocess.run(
                argv, cwd=ws.workspace_root, env=env, stdout=report.child_stdout()).returncode
        except OSError as e:
            raise CommandError(f"Failed to run evaluation command: {e}") from e
        return pyjj.bisect.evaluation_for(status), status

    def _print_search_complete():
        if isolated:
            print("Search complete.")
            return
        print("Search complete. To discard any revisions created during search, run:")
        print(f"  jj op restore {initial_op[:12]}")

    status = 0

    def _evaluate_one(item: pyjj.bisect.Check | pyjj.bisect.Candidate) -> pyjj.bisect.Evaluation:
        """Check `item` out and run the command against it, printing what
        jj prints around one evaluation."""
        nonlocal ws, repo, status
        commit = item.commit
        if isinstance(item, pyjj.bisect.Check):
            print(f"Pre-bisection check: ensuring this revision is {item.expected}:")
            print(_summary(commit))
        else:
            steps = pyjj.bisect.steps(item.lower)
            if item.upper == item.lower:
                print(f"Bisecting: {item.lower} revisions left to test after this "
                      f"(roughly {steps} steps)")
            else:
                print(f"Bisecting: at least {item.lower} revisions left to test after this "
                      f"(at least roughly {steps} steps)")
            print(f"Now evaluating: {_summary(commit)}")
        if not isolated:
            _check_out(commit)
        evaluation, status = _evaluate(commit)
        if isinstance(item, pyjj.bisect.Candidate):
            print({
                "good": "The revision is good.",
                "bad": "The revision is bad.",
                "skip": "It could not be determined if the revision is good or bad.",
                "abort": "Evaluation command returned 127 (command not found) - "
                         "aborting bisection.",
            }[evaluation])
            print()
        # The evaluation command may have run `jj`, so reload -- but keep
        # the same settings object. A fresh one would reseed jj_lib's
        # change-id RNG and make every checked-out commit draw the same
        # id, where `jj` draws a new one each time.
        if not isolated:
            ws, repo = _reload(settings, args)
        return evaluation

    try:
        result = pyjj.bisect.search(bisector, _evaluate_one, find_good=args.find_good,
                                    verify=not getattr(args, "trust_endpoints", False))
    except pyjj.bisect.PreconditionFailed as e:
        # jj renders the outcome with `Evaluation`'s Display
        # (`skipped`/`aborted`), while the mark vocabulary says
        # `skip`/`abort` -- the message follows jj.
        shown = {"good": "good", "bad": "bad", "skip": "skipped", "abort": "aborted"}[e.actual]
        # `status.code().unwrap_or(-1)`: a signal death has no code.
        code = status if status >= 0 else -1
        print(f"Cannot bisect: this revision was expected to be {e.check.expected}, "
              f"but was {shown} (exit status: {code}) instead.")
        _print_search_complete()
        raise CommandError("Bisection preconditions failed") from e

    _print_search_complete()

    target = "good" if args.find_good else "bad"
    if result.outcome == "abort":
        raise CommandError("Bisection aborted")
    if result.outcome == "indeterminate":
        raise CommandError(f"Could not find the first {target} revision. "
                           "Was the input range empty?")

    found = list(result.commits)
    if result.outcome == "found" and len(found) == 1:
        print(f"The first {target} revision is: {_summary(found[0])}")
    else:
        print(f"The first {target} revisions are:")
        for commit in found:
            print(_summary(commit))
        if result.possibly:
            print(f"These revisions may also be {target}, but couldn't be "
                  f"evaluated:")
            for commit in result.possibly:
                print(_summary(commit))
    return 0
