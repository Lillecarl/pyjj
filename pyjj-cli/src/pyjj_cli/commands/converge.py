"""pyjj-cli command: converge -- resolve divergent changes.

Mirrors `cli/src/commands/converge.rs`. `pyjj.converge` decides, and
this words its facts.

Only the automatic path is implemented: when the heuristics settle
the author, description and parents, the solution is written exactly
like jj writes it. Where jj would prompt (choosing among several
divergent changes, or filling in an attribute the heuristics could
not solve), this prints jj's own "could not" message and exits 1 --
a CLI cannot prompt, so there is no interactive half to fall back to.
`--no-interactive` therefore behaves exactly like jj's; without it,
the auto-solvable cases behave exactly like jj's too.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj
from pyjj import converge as _converge

from .common import (
    CommandError,
    _check_rewritable,
    _finish,
    command,
    write_tx,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence


def _short_change(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, change_id: pyjj.raw.ChangeId) -> str:
    n = repo.shortest_change_id_prefix_len(change_id, settings)
    return change_id.hex()[:n]


def _report(found: Sequence[pyjj.raw.DivergentChange]) -> None:
    """`Found N divergent change(s)...`, jj's shape, on stderr."""
    print(f"Found {len(found)} divergent change(s) in the specified "
          f"revset:", file=sys.stderr)
    for change in found:
        print(f"- Change: {change.change_id.hex()} with "
              f"{len(change.commits)} commits:", file=sys.stderr)
        for commit in change.commits[:10]:
            first_line = commit.description.split("\n", 1)[0]
            print(f"    {commit.id.hex()[:12]} {first_line}",
                  file=sys.stderr)
        if len(change.commits) > 10:
            print(f"    ... and {len(change.commits) - 10} more",
                  file=sys.stderr)
        print(file=sys.stderr)


@command(catch=(pyjj.WorkspaceLoadError, pyjj.RepoLoadError,))
def converge(args: argparse.Namespace) -> int:
    """`jj converge [-r REVSETS] [--no-interactive]`."""
    with write_tx(args) as (settings, ws, repo, tx):
        try:
            revisions = list(getattr(args, "revisions", None) or [])
            if revisions:
                search = " | ".join(f"({expr})" for expr in revisions)
            else:
                search = settings.get_string("revsets.converge")
                if search is None:
                    raise CommandError("revsets.converge is not set")

            _check_rewritable(tx, settings, repo.revset(settings, search))

            found = _converge.divergent(repo, settings, search)
            if not found:
                if revisions:
                    print("No divergence found among the specified "
                          "revisions.", file=sys.stderr)
                else:
                    print("No divergent changes found.", file=sys.stderr)
                return 0
            _report(found)

            try:
                # jj prompts where these refuse; without a prompter, its
                # --no-interactive error is the honest answer.
                change = _converge.only(found)
                print(f"Attempting to converge change {change.change_id.hex()}...\n",
                      file=sys.stderr)
                solved = _converge.solve(repo, change)
            except _converge.ConvergeRefused as e:
                for kind in e.missing:
                    print(f"Could not determine which {kind} to use.", file=sys.stderr)
                print(f"Error: {e.message}", file=sys.stderr)
                if e.hint:
                    print(f"Hint: {e.hint}", file=sys.stderr)
                return 1
            solution, num_rebased = tx.apply_converge_solution(
                solved.author, solved.description, solved.parents, solved.tree,
                change.change_id, [c.id for c in change.commits])
            print(f"Successfully converged change: created commit "
                  f"{solution.id.hex()[:12]}.", file=sys.stderr)
            if num_rebased > 0:
                print(f"Rebased {num_rebased} descendants", file=sys.stderr)
            short = _short_change(repo, settings, change.change_id)
            _finish(tx,
                    f"converge {short} with {len(change.commits)} predecessors",
                    settings, ws, repo)
            return 0
        except (pyjj.JjError, CommandError) as e:
            print(f"Error: {getattr(e, 'message', e)}", file=sys.stderr)
            return 1
        return 0
