"""`jj metaedit`'s rewrite, shared by the CLI and `pyjj.Transaction`.

jj walks the targets and everything after them once, parents first. A
target is written with the new metadata on its new parents; anything
else whose parents moved is reparented, its tree kept. Rewriting each
target and rebasing after it writes a target under another target
twice, and evolog shows both versions.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import pyjj_bindings as _bindings

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pyjj_bindings import Commit, ReadonlyRepo, Timestamp, Transaction, UserSettings

__all__ = ["Edit", "Outcome", "description", "rewrite"]


@dataclass(frozen=True, slots=True)
class Edit:
    """What to change. Each field is one of ``jj metaedit``'s flags.

    `author` is a ``(name, email)`` pair; `update_author` takes the
    configured user instead. `author_timestamp` sets the date;
    `update_author_timestamp` sets it to now. The date and the name
    move separately.
    """

    author: tuple[str, str] | None = None
    update_author: bool = False
    author_timestamp: Timestamp | None = None
    update_author_timestamp: bool = False
    description: str | None = None
    update_change_id: bool = False
    force_rewrite: bool = False


@dataclass(frozen=True, slots=True)
class Outcome:
    """The targets that were written, by their old commit id hex,
    parents first; and how many other commits moved onto them."""

    modified: dict[str, Commit]
    reparented: int


def description(target_ids: Sequence[str]) -> str:
    """jj's operation description for a metaedit of `target_ids`."""
    first, *rest = target_ids
    more = f" and {len(rest)} more" if rest else ""
    return f"edit commit metadata for commit {first}{more}"


def rewrite(tx: Transaction, settings: UserSettings, repo: ReadonlyRepo,
            targets: Sequence[Commit], walk: Sequence[Commit], edit: Edit) -> Outcome:
    """Apply `edit` to `targets`.

    `walk` is the targets and all their descendants, children first, as
    the revset ``descendants(targets)`` yields them. After this, nothing
    is left for ``rebase_descendants`` to do.
    """
    chosen = {c.id.hex() for c in targets}
    written: dict[str, Commit] = {}
    modified: dict[str, Commit] = {}
    reparented = 0
    for commit in reversed(walk):
        old_parents = list(commit.parent_ids)
        parents = [written[p.hex()].id if p.hex() in written else p for p in old_parents]
        moved = parents != old_parents
        key = commit.id.hex()
        if key not in chosen:
            if moved:
                written[key] = tx.rewrite_commit(settings, commit).set_parents(parents).write(repo)
                reparented += 1
            continue
        builder = tx.rewrite_commit(settings, commit)
        if moved:
            builder.set_parents(parents)
        changed = _apply(builder, commit, edit)
        if changed or moved or edit.force_rewrite:
            written[key] = builder.write(repo)
            modified[key] = written[key]
    return Outcome(modified, reparented)


def _apply(builder: _bindings.CommitBuilder, commit: Commit, edit: Edit) -> bool:
    """Set what `edit` asks for on `builder`; whether anything differs."""
    changed = False
    old, start, committer = commit.author, builder.author, builder.committer
    name, email, timestamp = start.name, start.email, start.timestamp
    if edit.author is not None:
        name, email = edit.author
    elif edit.update_author:
        name, email = committer.name, committer.email
    if edit.update_author_timestamp:
        timestamp = committer.timestamp
    if edit.author_timestamp is not None:
        timestamp = edit.author_timestamp
    # The builder may already carry a new date (a discardable commit) or
    # the configured name (an unset author); only a request moves it.
    if (name != old.name or email != old.email
            or (timestamp not in (start.timestamp, old.timestamp))):
        builder.set_author(_bindings.Signature(name, email, timestamp))
        changed = True
    if edit.description is not None and edit.description != builder.description:
        builder.set_description(edit.description)
        changed = True
    if edit.update_change_id:
        builder.generate_new_change_id()
        changed = True
    return changed
