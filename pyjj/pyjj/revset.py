"""Revset expressions built from Python values, without string surgery.

A `Revset` is a query, not a result. Building one never touches a
repository. Iterating it, testing it for truth, `count()`, `one()`
and `first()` evaluate it against the repository or transaction it is
bound to, and evaluate again on the next use. Inside a transaction
that is the point: the same `Revset` answers for the state after the
last verb. Keep a result with `revset.list()`.

Strings are jj revset expressions, exactly as on the command line.
A name that comes from data -- a bookmark from argv, a tag from a
config file -- goes through `symbol()` or `bookmark()`, which quote it,
so `main"|all()` stays one name rather than becoming a second query.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Protocol

from .objects import Bookmark, Commit, RemoteBookmark, RemoteTag, Tag, WorkspaceRef, _Ref
from .session import RevisionError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from .objects import GraphRow


class _Source(Protocol):
    """What a `Revset` evaluates against: a `Repo` or a `Transaction`."""

    def _evaluate(self, expression: str) -> list[Commit]: ...

    def _graph(self, expression: str, limit: int | None) -> list[GraphRow]: ...


def quote(text: str) -> str:
    """`text` as a revset string literal."""
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def symbol(name: str) -> Revset:
    """A bookmark, tag, change id or commit id named by `name`, quoted.

    The same lookup `jj log -r NAME` does, without `NAME` being parsed
    as an expression.
    """
    return Revset(quote(name))


def bookmark(name: str) -> Revset:
    """The commit the local bookmark `name` points at. Nothing if the
    bookmark does not exist, where `symbol()` raises."""
    return Revset(f"bookmarks(exact:{quote(name)})")


class Revset:
    """A revset expression, optionally bound to what evaluates it.

    Combine with `|` (union), `&` (intersection) and `-` (difference,
    jj's `~`). The methods add jj's operators and functions, so
    `trunk.descendants() & mine` reads as `trunk:: & mine`.
    """

    __slots__ = ("_expression", "_source")

    def __init__(self, expression: str, source: _Source | None = None) -> None:
        self._expression = expression
        self._source = source

    def __str__(self) -> str:
        return self._expression

    def __repr__(self) -> str:
        return f"Revset({self._expression!r})"

    @property
    def expression(self) -> str:
        """The jj revset text."""
        return self._expression

    # ---- building ---------------------------------------------------

    def _derive(self, expression: str, other: RevsetLike | None = None) -> Revset:
        source = self._source
        if source is None and isinstance(other, Revset):
            source = other._source
        return Revset(expression, source)

    def __or__(self, other: RevsetLike) -> Revset:
        return self._derive(f"({self})|({_text(other)})", other)

    def __and__(self, other: RevsetLike) -> Revset:
        return self._derive(f"({self})&({_text(other)})", other)

    def __sub__(self, other: RevsetLike) -> Revset:
        return self._derive(f"({self})~({_text(other)})", other)

    def __ror__(self, other: RevsetLike) -> Revset:
        return self._derive(f"({_text(other)})|({self})", other)

    def __rand__(self, other: RevsetLike) -> Revset:
        return self._derive(f"({_text(other)})&({self})", other)

    def parents(self) -> Revset:
        """`x-`"""
        return self._derive(f"({self})-")

    def children(self) -> Revset:
        """`x+`"""
        return self._derive(f"({self})+")

    def ancestors(self) -> Revset:
        """`::x`, including `x` itself."""
        return self._derive(f"::({self})")

    def descendants(self) -> Revset:
        """`x::`, including `x` itself."""
        return self._derive(f"({self})::")

    def since(self, base: RevsetLike) -> Revset:
        """`base..x`: ancestors of `x` that are not ancestors of `base`.

        The commits a branch adds on top of `base`.
        """
        return self._derive(f"({_text(base)})..({self})", base)

    def roots(self) -> Revset:
        return self._derive(f"roots({self})")

    def heads(self) -> Revset:
        return self._derive(f"heads({self})")

    def bind(self, source: _Source) -> Revset:
        """The same expression, evaluated against `source`."""
        return Revset(self._expression, source)

    # ---- evaluating -------------------------------------------------

    def _evaluate(self) -> list[Commit]:
        if self._source is None:
            raise TypeError(
                f"revset {self._expression!r} is not bound to a repository; "
                "build it with repo.revs(...) or call .bind(repo)")
        return self._source._evaluate(self._expression)

    def __iter__(self) -> Iterator[Commit]:
        """The commits, in jj's order: children before parents."""
        return iter(self._evaluate())

    # No `__len__`: `list(revset)` asks it for a size hint first, and the
    # hint would be a second evaluation.

    def __bool__(self) -> bool:
        """Whether it names any commit. Evaluates."""
        return bool(self._evaluate())

    def list(self) -> list[Commit]:
        """One evaluation, kept."""
        return self._evaluate()

    def count(self) -> int:
        return len(self._evaluate())

    def __contains__(self, commit: object) -> bool:
        return commit in self._evaluate()

    def one(self) -> Commit:
        """The single commit this names. Raises `RevisionError` on none
        or several, naming the count."""
        found = self._evaluate()
        if len(found) != 1:
            raise RevisionError(
                f"revset {self._expression!r} names {len(found)} commits, not 1")
        return found[0]

    def first(self) -> Commit | None:
        """The first commit in jj's order, or `None` when empty."""
        found = self._evaluate()
        return found[0] if found else None

    def graph(self, limit: int | None = None) -> Iterator[GraphRow]:
        """`jj log`'s rows: each commit with its edges down to the
        ancestors this revset keeps, children first and each branch
        kept together. `limit` stops after that many rows.

        Only a revset over a `Repo` draws a graph; inside a transaction,
        read it after the block.
        """
        if self._source is None:
            raise TypeError(
                f"revset {self._expression!r} is not bound to a repository; "
                "build it with repo.revs(...) or call .bind(repo)")
        return iter(self._source._graph(self._expression, limit))


if TYPE_CHECKING:
    _One = (str | Revset | Commit | Bookmark | Tag | RemoteBookmark | RemoteTag
            | WorkspaceRef)
    RevsetLike = _One | Iterable[_One]


def _text(value: RevsetLike) -> str:
    """Any revision argument as revset text.

    A string is an expression. A commit is its commit id. A bookmark or
    tag is its name, looked up where the text is evaluated, so one held
    across a block's verbs names where the ref points by then. Several
    of these are their union, and none is `none()`.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, Revset):
        return value.expression
    if isinstance(value, Commit | _Ref | WorkspaceRef):
        return _one_text(value)
    if isinstance(value, Iterable):
        parts = [_one_text(item) for item in value]
        return "|".join(parts) if parts else "none()"
    raise TypeError(_ACCEPTED + f", not {type(value).__name__}")


_ACCEPTED = ("a revision is a revset string, a Revset, a Commit, a Bookmark, "
             "a Tag, a RemoteBookmark, a RemoteTag, a WorkspaceRef or an iterable of those")


def _one_text(value: object) -> str:
    if isinstance(value, Commit):
        return value.id
    if isinstance(value, str):
        return value if value.isalnum() else f"({value})"
    if isinstance(value, Revset):
        return f"({value.expression})"
    if isinstance(value, RemoteBookmark):
        return f"remote_bookmarks(exact:{quote(value.name)}, exact:{quote(value.remote)})"
    if isinstance(value, RemoteTag):
        return f"remote_tags(exact:{quote(value.name)}, exact:{quote(value.remote)})"
    if isinstance(value, Bookmark):
        return f"bookmarks(exact:{quote(value.name)})"
    if isinstance(value, Tag):
        return f"tags(exact:{quote(value.name)})"
    if isinstance(value, WorkspaceRef):
        return f"{quote(value.name)}@"
    raise TypeError(_ACCEPTED + f", not {type(value).__name__}")
