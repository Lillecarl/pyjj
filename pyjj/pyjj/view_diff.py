"""What a transaction changes, read from its view against the base repo.

Shared by the CLI's `--dry-run`/`--abort-on-conflict` trial, the
fast-forward check and the extension write hooks, so each reads the
same answer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from pyjj_bindings import ReadonlyRepo

if TYPE_CHECKING:
    import pyjj_bindings


class _HasBookmarks(Protocol):
    def bookmarks(self) -> list[pyjj_bindings.Bookmark]: ...


@dataclass(frozen=True, slots=True)
class BookmarkChange:
    """A local bookmark whose targets differ. Empty `old`: created;
    empty `new`: deleted. More than one id: conflicted."""

    name: str
    old: tuple[str, ...]
    new: tuple[str, ...]


def _targets(source: _HasBookmarks) -> dict[str, tuple[str, ...]]:
    return {b.name: tuple(sorted(i.hex() for i in b.target_ids)) for b in source.bookmarks()}


def bookmark_changes(before: _HasBookmarks, after: _HasBookmarks) -> list[BookmarkChange]:
    """Each local bookmark whose targets differ between two views,
    by name. Either side is a `ReadonlyRepo` or a `Transaction`."""
    old, new = _targets(before), _targets(after)
    return [
        BookmarkChange(name, old.get(name, ()), new.get(name, ()))
        for name in sorted(old.keys() | new.keys())
        if old.get(name, ()) != new.get(name, ())
    ]


def written_and_hidden(
    after: pyjj_bindings.Transaction | pyjj_bindings.ReadonlyRepo,
    base: pyjj_bindings.ReadonlyRepo,
    settings: pyjj_bindings.UserSettings,
) -> tuple[list[pyjj_bindings.Commit], list[pyjj_bindings.Commit]]:
    """Commits `after` made visible since `base`, and commits it hid.

    `after` is a transaction started from `base`, or a repository at a
    later operation. Its index holds the base commits too, so both sides
    are revsets against the old heads. That reaches commits an
    `--ignore-immutable` rewrite touched, which a `mutable()` scan
    misses, and never walks history both sides share. `base.get_commit`
    loads a transaction's commits: they are in the store, only the base
    index lacks them.
    """
    old_heads = " | ".join(c.id.hex() for c in base.revset(settings, "visible_heads()"))
    written_expr = f"::visible_heads() ~ ::({old_heads})"
    hidden_expr = f"::({old_heads}) ~ ::visible_heads()"
    if isinstance(after, ReadonlyRepo):
        return after.revset(settings, written_expr), after.revset(settings, hidden_expr)
    written = [base.get_commit(i) for i in after.revset(settings, written_expr)]
    hidden = [base.get_commit(i) for i in after.revset(settings, hidden_expr)]
    return written, hidden
