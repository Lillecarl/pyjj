"""git subcommand: git_mirror, and the mirroring `git push` ends with."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pyjj
from pyjj import mirror as _mirror

from ... import report
from ..common import CommandError, read_repo

if TYPE_CHECKING:
    import argparse
    from collections.abc import Collection, Sequence

_SHORT = 12


def git_mirror(args: argparse.Namespace) -> int:
    """Make the mirrors of a remote hold what the remote holds."""
    with read_repo(args, snapshot=False) as (settings, ws, repo):
        sources = _mirror.sources(repo, settings)
        if args.remotes:
            sources, unmatched = pyjj.ref_names.select(args.remotes, sources)
            if unmatched:
                raise CommandError(
                    f"No mirrors configured for: {pyjj.ref_names.symbols(unmatched)}",
                    hints=[_how_to_configure(unmatched[0])])
        if not sources:
            raise CommandError("No mirrors configured", hints=[_how_to_configure("origin")])
        results = mirror(settings, ws, repo, sources, force=args.force, dry_run=args.dry_run,
                         verbose=True)
        if not all(result.ok for result in results):
            raise CommandError("Failed to update some mirrors")
        return 0


def _how_to_configure(remote: str) -> str:
    return f"pyjj config set --repo {_mirror.CONFIG}.{remote} URL"


def mirror(settings: pyjj.raw.UserSettings, ws: pyjj.raw.Workspace, repo: pyjj.raw.ReadonlyRepo,
           sources: Sequence[str], *, known: Collection[str] = (), force: bool = False,
           dry_run: bool = False, verbose: bool = False) -> list[_mirror.Mirrored]:
    """Sync the mirrors of each of `sources`, and say what came of it."""
    results: list[_mirror.Mirrored] = []
    for source in sources:
        targets = _mirror.urls(repo, settings, source)
        if not targets:
            continue
        shown = ", ".join(map(_mirror.redact, targets))
        print(f"Mirroring {pyjj.ref_names.symbol(source)} to {shown}", file=sys.stderr, flush=True)
        results += _mirror.sync(ws, repo, settings, source, known=known, force=force,
                                dry_run=dry_run)
    for result in results:
        _print(result, verbose=verbose)
    if results and (found := report.current()) is not None:
        rows = found.rows("mirrors")
        for result in results:
            rows.add(_record(result))
    return results


def _print(result: _mirror.Mirrored, *, verbose: bool) -> None:
    def say(text: str) -> None:
        print(text, file=sys.stderr)

    if result.error is not None:
        say(f"Warning: Could not mirror to {result.url}: {result.error}")
        say("Hint: The next `pyjj git push` or `pyjj git mirror` catches up.")
        return
    if verbose:
        for update in result.updates:
            say(f"  {update.ref} [{_move(update)}]")
    if result.updates:
        count = len(result.updates)
        say(f"{'Would move' if result.dry_run else 'Moved'} {count} "
            f"{'ref' if count == 1 else 'refs'} on {result.url}")
    elif not result.rejected and not result.kept:
        say(f"Already up to date: {result.url}")
    if result.rejected:
        say(f"Warning: {result.url} rejected:")
        for update, reason in result.rejected:
            say(f"  {update.ref} {reason}")
    if result.kept:
        say(f"Warning: Moved on {result.url} by someone else, left alone:")
        for update in result.kept:
            say(f"  {update.ref} [{_short(update.before)}, {result.source} has "
                f"{_short(update.after)}]")
        say("Hint: `pyjj git mirror --force` overwrites them.")


def _short(oid: str | None) -> str:
    return "nothing" if oid is None else oid[:_SHORT]


def _move(update: _mirror.MirrorUpdate) -> str:
    if update.before is None:
        return f"add to {_short(update.after)}"
    if update.after is None:
        return f"delete from {_short(update.before)}"
    return f"move from {_short(update.before)} to {_short(update.after)}"


def _record(result: _mirror.Mirrored) -> dict[str, object]:
    def row(update: _mirror.MirrorUpdate) -> dict[str, object]:
        return {"ref": update.ref, "before": update.before, "after": update.after}

    return {
        "source": result.source, "url": result.url, "error": result.error,
        "dry_run": result.dry_run,
        "updates": [row(update) for update in result.updates],
        "rejected": [{**row(update), "reason": reason} for update, reason in result.rejected],
        "kept": [row(update) for update in result.kept],
    }
