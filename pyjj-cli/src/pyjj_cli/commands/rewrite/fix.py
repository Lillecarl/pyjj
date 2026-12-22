"""pyjj-cli rewrite command: fix."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from pyjj import fix as _fix

from ..common import (
    PROG,
    CommandError,
    ConfigFailure,
    Status,
    _cli_fileset,
    _finish,
    _ignore_immutable,
    immutable_summary,
    write_tx,
)

if TYPE_CHECKING:
    import argparse

    import pyjj


def fix(args: argparse.Namespace) -> int:
    """`jj fix [-s REVSET] [--include-unchanged-files] [FILESETS]`: run
    the `fix.tools` from config, by the rules in `pyjj.fix`."""
    if getattr(args, "revisions", None):
        raise CommandError(
            f"`{PROG} fix` does not have a `--revision`/`-r` option.",
            hints=["Fixing a revision without also fixing its descendants can "
                   "cause confusing and unnecessary merge conflicts in descendants.",
                   "To fix files in a revision and its descendants, use "
                   "`--source`/`-s` (see `jj help fix`)."],
            exit_code=2)
    with write_tx(args) as (settings, ws, repo, tx):
        try:
            configured = _fix.configured(settings)
        except _fix.ConfigError as e:
            raise ConfigFailure(e.message) from e
        source = getattr(args, "source", None)
        revset = ("|".join(f"({s})" for s in source) if source
                  else settings.get_string("revsets.fix") or "reachable(@, mutable())")
        include_unchanged = bool(getattr(args, "include_unchanged", False))
        # jj also warns about unmatched paths here, against the trees of
        # the commits it fixes; those are chosen inside the binding.
        paths = _cli_fileset(settings, ws, getattr(args, "filesets", None)) or None
        with immutable_summary(repo, settings):
            files = tx.fix_enumerate(settings, revset=revset, paths=paths,
                                     include_unchanged_files=include_unchanged,
                                     check_immutable=not _ignore_immutable())

        root = ws.workspace_root
        commits = repo.revset(settings, f"({revset})::")
        matches = {t.name: _fix.matched_paths(t, settings, root, commits)
                   for t in configured.tools}
        fixes: dict[str, bytes] = {}
        for file in files:
            outcome = _fix.run([t for t in configured.tools if file.path in matches[t.name]],
                               file, root, all_lines=bool(getattr(args, "all_lines", False)))
            for run in outcome.runs:
                _report(run)
            if outcome.content != file.content:
                fixes[file.key] = outcome.content

        summary = tx.fix_apply(settings, fixes, revset=revset, paths=paths,
                               include_unchanged_files=include_unchanged)

        def report(rebased: int) -> None:
            status = Status(tx, settings)
            status.line(f"Fixed {summary.num_fixed_commits} commits of "
                        f"{summary.num_checked_commits} checked.")
            status.rebased(rebased)

        _finish(tx, f"fixed {summary.num_fixed_commits} commits", settings, ws, repo,
                trial=args, report=report)
        return 0


def _report(run: pyjj.fix.ToolRun) -> None:
    """Word one tool run as jj does: its stderr under the path, then a
    warning when it failed."""
    program = run.tool.command[0]
    if run.returncode is None:
        print(f"Warning: Failed to start `{program}`.", file=sys.stderr)
        return
    if run.stderr:
        sys.stderr.write(f"{run.path}:\n")
        sys.stderr.flush()
        sys.stderr.buffer.write(run.stderr)
        sys.stderr.write("\n")
    if run.failed:
        print(f"Warning: Fix tool `{program}` exited with non-zero exit code for "
              f"`{run.path}`", file=sys.stderr)
