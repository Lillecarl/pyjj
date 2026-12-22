"""The bookmarks, tags and remotes a command line names.

Every name argument is one of jj's string patterns, read by jj's own
parser (`pyjj.raw.NamePatterns`): a glob unless it says `exact:`,
`substring:` or `regex:`, and combined with `|`, `&` and `~`. An exact
name that matches nothing comes back too, because jj warns about it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

from pyjj_bindings import NamePatterns, format_ref_symbol, parse_names_or_remote_symbols

from .session import PyjjError

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from pyjj_bindings import ReadonlyRepo

__all__ = ["RemoteRefs", "remote_refs", "select", "symbol", "symbols"]

#: The remote a colocated repository mirrors every bookmark to. jj
#: leaves it out unless a command names it.
GIT_REMOTE: Final = "git"

symbol = format_ref_symbol


def symbols(names: Iterable[str]) -> str:
    """Names as jj lists them in a message."""
    return ", ".join(symbol(name) for name in names)


def select(patterns: Sequence[str], names: Iterable[str]) -> tuple[list[str], list[str]]:
    """`(matched, unmatched)`: the `names` any pattern selects, sorted as
    jj's view iterates them, and the exact names among `patterns` that
    are not in `names`."""
    parsed = NamePatterns(list(patterns))
    pool = set(names)
    return (sorted(name for name in pool if parsed.matches(name)),
            [name for name in parsed.exact_names if name not in pool])


@dataclass(frozen=True, slots=True)
class RemoteRefs:
    """What `track` and `untrack` act on: `(name, remote, tracked)`, and
    the warnings for the names that found nothing."""

    refs: list[tuple[str, str, bool]]
    warnings: list[str]


def remote_refs(repo: ReadonlyRepo, names: Sequence[str], remotes: Sequence[str] | None,
                kind: Literal["bookmark", "tag"]) -> RemoteRefs:
    """The remote refs `names` select: patterns over every remote that
    `remotes` selects, or exact ``NAME@REMOTE`` symbols.

    A local ref the remote does not have counts, since it can be tracked
    before its first push. Raises `PyjjError` when the two forms are
    mixed, or a symbol comes with `remotes`.
    """
    patterns, remote_symbols = parse_names_or_remote_symbols(list(names))
    if patterns is not None and remote_symbols:
        raise PyjjError(f"Cannot specify both <{kind}> patterns and "
                        f"<{kind}>@<remote> symbols")
    if remotes is not None and remote_symbols:
        raise PyjjError(f"--remote cannot be used with <{kind}>@<remote> symbols")
    present = repo.remote_bookmarks() if kind == "bookmark" else repo.remote_tags()
    tracked = {(ref.name, ref.remote): ref.tracked for ref in present}
    local = {ref.name for ref in (repo.bookmarks() if kind == "bookmark" else repo.tags())}
    views = repo.remote_views()

    if remote_symbols:
        found = {ref for ref in remote_symbols
                 if ref in tracked or (ref[0] in local and ref[1] in views)}
        missing = [symbol(*ref) for ref in remote_symbols if ref not in found]
        return RemoteRefs(
            [(*ref, tracked.get(ref, False)) for ref in sorted(found)],
            [f"No matching remote {kind}s for names: {', '.join(missing)}"] if missing else [])

    if patterns is None:
        return RemoteRefs([], [])
    wanted = None if remotes is None else NamePatterns(list(remotes))
    chosen = [remote for remote in views
              if (remote != GIT_REMOTE if wanted is None else wanted.matches(remote))]
    refs = [(name, remote, state) for (name, remote), state in sorted(tracked.items())
            if remote in chosen and patterns.matches(name)]
    refs += [(name, remote, False) for remote in chosen for name in sorted(local)
             if patterns.matches(name) and (name, remote) not in tracked]
    known = local | {name for name, _ in tracked}
    warnings = []
    if missing := [name for name in patterns.exact_names if name not in known]:
        warnings.append(f"No matching {kind}s for names: {symbols(missing)}")
    if wanted is not None and (
            missing := [name for name in wanted.exact_names if name not in views]):
        warnings.append(f"No matching remotes for names: {symbols(missing)}")
    return RemoteRefs(refs, warnings)
