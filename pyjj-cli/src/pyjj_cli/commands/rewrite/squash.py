"""pyjj-cli rewrite command: squash."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from ..common import (
    CommandError,
    Status,
    _check_rewritable,
    _cli_fileset,
    _commit_location,
    _commit_summary,
    _finish,
    _resolve_all,
    _resolve_one,
    _rev,
    _run_editor,
    _warn_unmatched_paths,
    commit_tree,
    complete_newline,
    is_interactive,
    select_changes,
    write_tx,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence

    import pyjj

def squash(args: argparse.Namespace) -> int:
    with write_tx(args) as (settings, ws, repo, tx):
        # The experimental UI: `-o`/`-A`/`-B` squash into a commit that
        # does not exist yet, so the command creates one and places it.
        inserting = bool(
            args.ontos or args.insert_afters or args.insert_befores)

        sources, dest = _sources_and_destination(
            args, repo, settings, inserting)
        _check_rewritable(tx, settings, sources if dest is None
                          else [*sources, dest])
        # jj names the transaction after the commits it was asked for,
        # before an insertion rebases any of them.
        operation = _operation_name(sources, dest)
        if dest is None:
            dest, sources = _place_new_commit(
                tx, repo, settings, sources, args)

        keep_emptied = getattr(args, "keep_emptied", False)
        paths = _cli_fileset(settings, ws, args.filesets)
        chosen = []
        for source in sources:
            selected = select_changes(
                args, settings, ws, tx.parent_tree(source),
                commit_tree(repo, source), paths, f"""\
You are moving changes from: {_commit_summary(repo, settings, source)}
into commit: {_commit_summary(repo, settings, dest)}

The left side of the diff shows the contents of the parent commit. The
right side initially shows the contents of the commit you're moving
changes from.

Adjust the right side until the diff shows the changes you want to move
to the destination. If you don't make any changes, then all the changes
from the source will be moved into the destination.
""")
            chosen.append((source, selected))
        if paths:
            # jj checks the selected halves, which hold an explicit path
            # exactly when a source does.
            _warn_unmatched_paths(ws, paths, sources)
        builder = tx.squash_selected(chosen, dest, keep_emptied=keep_emptied)
        if builder is None:
            if is_interactive(args):
                # A selection that moved nothing is a mistake rather than
                # a no-op: the reader was asked to choose and chose none.
                raise CommandError("No changes selected")
            if not inserting:
                print("Nothing changed.", file=sys.stderr)
                return 0
            # The placement still created a commit, so the operation is
            # not empty even though nothing moved into it.
        else:
            # Only a source the squash emptied gives its description;
            # one that keeps changes keeps it.
            emptied = {i.hex() for i in builder.abandoned_sources}
            abandoned = [c for c in sources if c.id.hex() in emptied]
            builder = builder.set_description(
                _description(args, settings, abandoned, dest, inserting))
            if inserting:
                # Forget the empty commit the placement created. It is a
                # step nobody asked for, and an evolog naming it would
                # read as a history the user never made.
                builder = builder.set_predecessors(
                    [p for p in builder.predecessors()
                     if p.hex() != dest.id.hex()])
            dest = builder.write(repo)

        def report(rebased: int) -> None:
            status = Status(tx, settings)
            if inserting:
                status.commit("Created new commit ", dest)
            status.rebased(rebased)

        _finish(tx, operation, settings, ws, repo, trial=args, report=report)
    return 0


def _operation_name(sources: Sequence[pyjj.raw.Commit],
                    dest: pyjj.raw.Commit | None) -> str:
    """jj's description. It names a destination that already existed,
    and otherwise the sources."""
    if dest is not None:
        return f"squash commits into {dest.id.hex()}"
    if not sources:
        return "squash 0 commits"
    first = f"squash commit {sources[0].id.hex()}"
    return first if len(sources) == 1 else f"{first} and {len(sources) - 1} more"


def _sources_and_destination(args: argparse.Namespace, repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, inserting: bool):
    """The commits to squash from, and the one to squash into.

    The destination is `None` when a placement flag asks for a commit
    that does not exist yet. Note the two defaults jj uses: `--from`
    defaults to `@` and `--into` defaults to `@` as well, so `jj squash
    --from X` moves X into the working copy -- it is only the plain
    `-r` form that squashes into the source's own parent.
    """
    if args.from_ or args.into or inserting:
        sources = _resolve_all(repo, settings, list(args.from_ or ["@"]))
        if inserting:
            return _oldest_first(sources), None
        dest = _resolve_one(repo, settings, _rev(args, "into"))
        # A destination named on both sides is not a source.
        sources = [c for c in sources if c.id.hex() != dest.id.hex()]
        return _oldest_first(sources), dest
    source = _resolve_one(repo, settings, _rev(args, "revision"))
    if len(source.parent_ids) != 1:
        raise CommandError(
            "Cannot squash merge commits without a specified destination")
    return [source], repo.get_commit(source.parent_ids[0])


def _oldest_first(sources: Sequence[pyjj.raw.Commit]) -> list[pyjj.raw.Commit]:
    """jj applies the oldest source first, which avoids building a
    conflict that the next source would only resolve again."""
    return list(reversed(sources))


def _description(args: argparse.Namespace, settings: pyjj.raw.UserSettings,
                 abandoned: Sequence[pyjj.raw.Commit], dest: pyjj.raw.Commit,
                 inserting: bool) -> str:
    """The description the squashed commit ends up with.

    `-m` gives it outright and `-u` keeps the destination's. With
    neither, jj combines the destination with the sources the squash
    abandoned (`try_combine_messages`): a single non-empty one wins, two
    open the combining editor, destination block first. A placement's
    destination is the empty commit it created, so the editor leaves its
    block out.
    """
    if args.message is not None:
        text = complete_newline(args.message)
    elif args.use_destination_message:
        text = dest.description
    else:
        candidates = [c.description for c in [*abandoned, dest] if c.description]
        if len(candidates) > 1:
            # Two descriptions cannot be joined without a choice, so the
            # editor opens whether or not `--editor` asked for it.
            combined = "" if inserting else (
                "JJ: Description from the destination commit:\n" + dest.description)
            for commit in abandoned:
                combined += "\nJJ: Description from source commit:\n" + commit.description
            try:
                return _run_editor(settings, combined)
            except CommandError as e:
                # More than jj says: an agent with no terminal does not know
                # why an editor opened, nor how to squash without one (#62).
                e.hints = (
                    *e.hints,
                    "The squash abandons a described commit, so "
                    "its description and the destination's are combined in the "
                    "editor. Pass `-m`, `--use-destination-message` or "
                    "`--keep-emptied` to squash without it.")
                raise
        text = candidates[0] if candidates else ""
    if getattr(args, "editor", False):
        return _run_editor(settings, text)
    return text


def _place_new_commit(tx: pyjj.raw.Transaction, repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings,
                      sources: list[pyjj.raw.Commit], args: argparse.Namespace,
                      ) -> tuple[pyjj.raw.Commit, list[pyjj.raw.Commit]]:
    """The empty commit `-o`/`-A`/`-B` squash into, and the sources as
    they stand once that commit is in the graph.

    An insertion rebases whatever followed the insertion point, and a
    source is usually one of those: `@` sits below almost anywhere a
    reader would insert. Squashing the commit as it was before the
    rebase would write a second version of it, so each source is read
    back by its change id, which a rebase keeps.
    """
    location = _commit_location(tx, repo, settings, args, "squashed commit")
    if location is None:
        raise CommandError("no placement given for the squashed commit")
    parents, children = location
    dest = tx.new_commit(settings, parents).write(repo)
    if not children:
        return dest, sources
    changes = [source.change_id.reverse_hex() for source in sources]
    tx.move_commits(target_commit_ids=[dest.id], target_root_ids=[],
                    new_parent_ids=parents, new_child_ids=children)
    moved = []
    for source, change in zip(sources, changes, strict=True):
        now = tx.revset(settings, change)
        moved.append(repo.get_commit(now[0]) if now else source)
    return dest, moved
