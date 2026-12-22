"""git subcommand: git_fetch."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj

from ..common import (
    CommandError,
    Status,
    report_fetched,
    report_git_message,
    _finish,
    _select_refs,
    command,
    write_tx,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence

# The remote a fetch reads when nothing names one and the repository
# holds more than one.
_DEFAULT_REMOTE = "origin"


def _configured_remotes(settings: pyjj.raw.UserSettings):
    """The remotes `git.fetch` names, or `None` when it names none.

    jj accepts either a list or a single name there, so both are read.
    """
    names = settings.get_string_list("git.fetch")
    if names:
        return list(names)
    name = settings.get_string("git.fetch")
    return [name] if name else None


def _remotes(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, args: argparse.Namespace) -> list[str]:
    """The remotes this fetch reads, in the order the repository holds them.

    `--all-remotes` takes every one. `--remote` takes patterns, so one
    flag can name a set. With neither, `git.fetch` decides; with that
    unset the only remote wins, and a repository with several falls back
    to `origin`.
    """
    known = repo.git_remotes()
    if getattr(args, "all_remotes", False):
        return known if known else _no_remotes()

    patterns = getattr(args, "remotes", None) or _configured_remotes(settings)
    if patterns is None:
        if len(known) == 1:
            patterns = list(known)
            if patterns != [_DEFAULT_REMOTE]:
                print("Hint: Fetching from the only existing remote: "
                      f"{patterns[0]}", file=sys.stderr)
        else:
            patterns = [_DEFAULT_REMOTE]

    matching = _select_refs(patterns, known, "remote")
    return matching if matching else _no_remotes()


def _no_remotes():
    raise CommandError("No git remotes to fetch from")


def fetch(tx: pyjj.raw.Transaction, repo: pyjj.raw.ReadonlyRepo,
          settings: pyjj.raw.UserSettings, remotes: Sequence[str],
          branches: Sequence[str] | None, tags: Sequence[str] | None,
          *, tracked: bool = False) -> None:
    """Fetch from `remotes` into `tx`, and say what came in."""
    status = Status(tx, settings)
    status.line(f"Fetching from Git remotes: {pyjj.ref_names.symbols(remotes)}")
    stats = tx.git_fetch(settings, remotes, branches, tags, tracked=tracked,
                         on_message=report_git_message)
    for remote, refspec, reason in stats.ignored_refspecs:
        print(f"Warning: Ignored refspec `{refspec}` from `{remote}`: {reason}",
              file=sys.stderr)
    report_fetched(status, stats)
    if branches is None or tracked:
        return
    wanted = pyjj.raw.NamePatterns(list(branches))
    present = {ref.name for ref in [*repo.remote_bookmarks(), *tx.remote_bookmarks()]
               if ref.remote in remotes}
    # `exact_names` holds a negated name too, which nobody asked for.
    missing = [name for name in wanted.exact_names
               if wanted.matches(name) and name not in present]
    if missing:
        print("Warning: No matching branches found on any specified/configured "
              f"remote: {pyjj.ref_names.symbols(missing)}", file=sys.stderr)


@command(catch=(pyjj.WorkspaceLoadError, pyjj.RepoLoadError,))
def git_fetch(args: argparse.Namespace) -> int:
    """`jj git fetch` — fetch from a Git remote."""
    branches = getattr(args, "branches", None)
    tags = getattr(args, "tags", None)
    tracked = getattr(args, "tracked", False)
    with write_tx(args) as (settings, ws, repo, tx):
        remotes = _remotes(repo, settings, args)
        fetch(tx, repo, settings, remotes, branches, tags, tracked=tracked)
        # The remote moved what this imports, not the caller.
        _finish(tx, f"fetch from git remote(s) {pyjj.ref_names.symbols(remotes)}",
                settings, ws, repo, fast_forward_only=False)
        return 0
