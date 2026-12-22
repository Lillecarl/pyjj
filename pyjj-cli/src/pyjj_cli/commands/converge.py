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
    PROG,
    CommandError,
    Status,
    _check_rewritable,
    _finish,
    command,
    print_error,
    write_tx,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence


def _short_change(change: pyjj.raw.DivergentChange) -> str:
    """jj's `short_change_hash`: twelve digits of the reverse hex."""
    return change.change_id.reverse_hex()[:12]


def _report(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings,
            found: Sequence[pyjj.raw.DivergentChange]) -> None:
    """`Found N divergent change(s)...`, jj's shape, on stderr."""
    print(f"Found {len(found)} divergent change(s) in the specified "
          f"revset:", file=sys.stderr)
    for change in found:
        print(f"- Change: {_short_change(change)} with "
              f"{len(change.commits)} commits:", file=sys.stderr)
        for commit in change.commits[:10]:
            Status(repo, settings).commit("    ", commit)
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
                where = ("among the specified revisions." if revisions
                         else f"in revsets.converge: {search}")
                print("No revisions were found to be divergent with each other "
                      f"{where}", file=sys.stderr)
                alone = repo.revset(settings, f"divergent() & ({search})")
                if alone:
                    print("Hint: Try again by selecting all revisions to converge for "
                          f"some divergent change ID, such as: {PROG} converge -r "
                          f"'change_id({alone[0].change_id.reverse_hex()[:12]})'",
                          file=sys.stderr)
                else:
                    print("Hint: Multiple revisions in the search space must have the "
                          "same change ID to be considered divergent.", file=sys.stderr)
                return 0
            _report(repo, settings, found)

            try:
                # jj prompts where these refuse; without a prompter, its
                # --no-interactive error is the honest answer.
                change = _converge.only(found)
                print(f"Attempting to converge change {_short_change(change)}...\n",
                      file=sys.stderr)
                solved = _converge.solve(repo, change)
            except _converge.ConvergeRefused as e:
                for kind in e.missing:
                    print(f"Could not determine which {kind} to use.", file=sys.stderr)
                print_error(e)
                return 1
            solution, num_rebased = tx.apply_converge_solution(
                solved.author, solved.description, solved.parents, solved.tree,
                change.change_id, [c.id for c in change.commits])
            print(f"Successfully converged change: created commit "
                  f"{solution.id.hex()[:12]}.", file=sys.stderr)
            if num_rebased > 0:
                print(f"Rebased {num_rebased} descendants", file=sys.stderr)
            _finish(tx,
                    f"converge {_short_change(change)} with {len(change.commits)} predecessors",
                    settings, ws, repo)
            return 0
        except (pyjj.JjError, CommandError) as e:
            print_error(e)
            return 1
        return 0
