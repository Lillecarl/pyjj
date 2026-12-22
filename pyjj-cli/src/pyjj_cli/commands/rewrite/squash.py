"""pyjj-cli rewrite command: squash."""

from __future__ import annotations

import subprocess
import sys
from typing import TYPE_CHECKING

from ..common import (
    Status,
    CommandError,
    _changed_files,
    _check_rewritable,
    _cli_fileset,
    _finish,
    _commit_location,
    _resolve_all,
    _resolve_one,
    _rev,
    _run_diff_tool,
    _run_editor,
    _split_changed,
    _warn_unmatched_paths,
    command,
    complete_newline,
    write_tx,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence

    import pyjj

@command
def squash(args: argparse.Namespace) -> int:
    try:
        with write_tx(args) as (settings, ws, repo, tx):
            # The experimental UI: `-o`/`-A`/`-B` squash into a commit that
            # does not exist yet, so the command creates one and places it.
            inserting = bool(
                args.ontos or args.insert_afters or args.insert_befores)

            sources, dest = _sources_and_destination(
                args, repo, settings, inserting)
            if len(sources) != 1:
                raise CommandError(
                    "squashing multiple source revisions is not supported yet")
            source = sources[0]
            # jj names the transaction after the commits it was asked for,
            # before an insertion rebases any of them.
            squashed = f"squash commit {source.id.hex()}"

            _check_rewritable(tx, settings, [source] if dest is None
                              else [source, dest])
            target = dest
            if dest is None:
                dest, source = _place_new_commit(
                    tx, repo, settings, source, args)

            keep_emptied = getattr(args, "keep_emptied", False)
            tool = getattr(args, "tool", None)
            if tool:
                builder = tx.squash_edited(
                    source, dest, _selected(repo, settings, tool, source),
                    keep_emptied=keep_emptied)
            else:
                paths = _cli_fileset(settings, ws, getattr(args, "filesets", None))
                # jj checks the selected half, which holds an explicit path
                # exactly when the source does.
                _warn_unmatched_paths(ws, paths, [source])
                builder = tx.squash(source, dest, paths=paths or None,
                                    keep_emptied=keep_emptied)
            if builder is None:
                if tool:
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
                abandoned = [source] if builder.abandoned_sources else []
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
            # jj words this by where the changes landed. A destination that
            # already existed -- `--into`, or the source's parent -- reads
            # `squash commits into <id>`; a destination the command creates
            # reads `squash commit <id>`.
            into = f"squash commits into {target.id.hex()}" if target else squashed

            def report(rebased: int) -> None:
                status = Status(tx, settings)
                if inserting:
                    status.commit("Created new commit ", dest)
                status.rebased(rebased)

            _finish(tx, into, settings, ws, repo, trial=args, report=report)
    except subprocess.CalledProcessError as e:
        print(f"Error: diff editor exited with status {e.returncode}",
              file=sys.stderr)
        return 1
    return 0


def _selected(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, tool: str, source: pyjj.raw.Commit):
    """What a diff editor chose to move, per path.

    The tool edits the source's own diff: left is the source's parent,
    right is the source. Whatever the right side holds when the tool
    exits is what moves, so leaving it alone moves everything.
    """
    parent = repo.get_commit(source.parent_ids[0])
    before, after = _split_changed(_changed_files(repo, settings, parent, source))
    return _run_diff_tool(settings, tool, before, after)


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
                raise CommandError(
                    f"{e.message}\nHint: The squash abandons a described commit, so "
                    "its description and the destination's are combined in the "
                    "editor. Pass `-m`, `--use-destination-message` or "
                    "`--keep-emptied` to squash without it.") from None
        text = candidates[0] if candidates else ""
    if getattr(args, "editor", False):
        return _run_editor(settings, text)
    return text


def _place_new_commit(tx: pyjj.raw.Transaction, repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings,
                      source: pyjj.raw.Commit, args: argparse.Namespace):
    """The empty commit `-o`/`-A`/`-B` squash into, and the source as it
    stands once that commit is in the graph.

    An insertion rebases whatever followed the insertion point, and the
    source is usually one of those: `@` sits below almost anywhere a
    reader would insert. Squashing the commit as it was before the
    rebase would write a second version of it, so the source is read
    back by its change id, which a rebase keeps.
    """
    location = _commit_location(tx, repo, settings, args, "squashed commit")
    if location is None:
        raise CommandError("no placement given for the squashed commit")
    parents, children = location
    dest = tx.new_commit(settings, parents).write(repo)
    if not children:
        return dest, source
    change = source.change_id.reverse_hex()
    tx.move_commits(target_commit_ids=[dest.id], target_root_ids=[],
                    new_parent_ids=parents, new_child_ids=children)
    moved = tx.revset(settings, change)
    return dest, repo.get_commit(moved[0]) if moved else source
