"""`jj bookmark rename` and `jj bookmark advance`, shared by the CLI and
`pyjj.Transaction`.

Both read the repository as it was when the command started, as jj does,
and write through the transaction. What jj prints as a warning comes
back as a `Notice`; the CLI prints it, `pyjj.Transaction` warns with it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from .push import matches
from .session import PyjjError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from pyjj_bindings import Bookmark, RemoteBookmark, Transaction, UserSettings

__all__ = ["Notice", "advance_description", "advancing", "rename", "rename_description",
           "symbol"]

#: The remote a colocated repository mirrors every bookmark to. jj
#: leaves it out of tracking decisions.
GIT_REMOTE: Final = "git"

_PLAIN = re.compile(r"[\w/]+(?:[.\-+][\w/]+)*")


@dataclass(frozen=True, slots=True)
class Notice:
    """One of jj's warnings, and the hint that follows it."""

    warning: str
    hint: str | None = None


def symbol(name: str) -> str:
    """A bookmark name as jj writes it in a message: quoted unless it
    reads as a plain revset symbol."""
    if _PLAIN.fullmatch(name):
        return name
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def rename_description(old: str, new: str) -> str:
    return f"rename bookmark {symbol(old)} to {symbol(new)}"


def rename(tx: Transaction, old: str, new: str, *, remotes: Sequence[RemoteBookmark],
           overwrite: bool = False) -> list[Notice]:
    """Rename the local bookmark `old` to `new`, keeping its target as
    it is. Each remote that tracked `old` tracks `new` instead, unless
    `new` exists there untracked. `overwrite` allows `new` to exist; its
    remotes stop being tracked first.

    `remotes` are the remote bookmarks as they stand. Raises `PyjjError`
    when `old` does not exist, or `new` does and `overwrite` is not
    given.
    """
    if tx.get_bookmark(old) is None:
        raise PyjjError(f"No such bookmark: {symbol(old)}")
    if not overwrite and tx.get_bookmark(new) is not None:
        raise PyjjError(f"Bookmark already exists: {symbol(new)}")
    if old == new:
        return []
    remotes = [r for r in remotes if r.remote != GIT_REMOTE]
    on_new = {r.remote: r for r in remotes if r.name == new}
    notices: list[Notice] = []
    if overwrite:
        for ref in on_new.values():
            if ref.tracked:
                tx.git_untrack_remote_bookmark(ref.remote, new)
    tx.rename_bookmark(old, new)
    moved_present = False
    for ref in (r for r in remotes if r.name == old and r.tracked):
        moved_present = moved_present or _present(ref)
        existing = on_new.get(ref.remote)
        if existing is not None and _present(existing) and not (existing.tracked
                                                                and not overwrite):
            notices.append(Notice(
                "The renamed bookmark already exists on the remote "
                f"'{ref.remote}', tracking state was dropped.",
                f"To track the existing remote bookmark, run `jj bookmark track "
                f"{symbol(new)}@{ref.remote}`."))
            continue
        tx.git_track_remote_bookmark(ref.remote, new)
    if overwrite:
        old_tracked = {r.remote for r in remotes if r.name == old and r.tracked}
        for ref in on_new.values():
            if ref.tracked and _present(ref) and ref.remote not in old_tracked:
                notices.append(Notice(
                    f"Tracking of remote bookmark {symbol(new)}@{ref.remote} was dropped.",
                    "Use `jj bookmark track` to re-track if needed."))
    if moved_present:
        notices.append(Notice(
            f"Tracked remote bookmarks for bookmark {symbol(old)} were not renamed.",
            f"To rename the bookmark on the remote, you can `jj git push --bookmark "
            f"{symbol(old)}` first (to delete it on the remote), and then `jj git push "
            f"--bookmark {symbol(new)}`. `jj git push --all --deleted` would also be "
            "sufficient."))
    if not overwrite and any(r.tracked and _present(r) for r in on_new.values()):
        notices.append(Notice(
            f"Tracked remote bookmarks for bookmark {symbol(new)} exist.",
            f"Run `jj bookmark untrack {symbol(new)}` to disassociate them."))
    return notices


def _present(ref: RemoteBookmark) -> bool:
    return bool(ref.target_ids) or ref.has_conflict


def advance_description(names: Sequence[str], target_hex: str) -> str:
    return f"point bookmark {', '.join(symbol(n) for n in names)} to commit {target_hex}"


def advancing(local: Sequence[Bookmark], evaluate: Callable[[UserSettings, str], list[str]],
              settings: UserSettings, target_hex: str,
              names: Sequence[str] | None) -> tuple[list[str], list[str]]:
    """The bookmarks ``jj bookmark advance`` moves to `target`, and the
    exact names among `names` that match no bookmark.

    `local` are the local bookmarks as they stand, and `evaluate` runs a
    revset against the same state, giving commit id hexes. `names` are
    jj's string patterns. Without them, the bookmarks on what
    ``revsets.bookmark-advance-from`` names, with ``to`` bound to the
    target. A bookmark already on the target is left out. Raises
    `PyjjError` when one would move backwards or sideways.
    """
    unmatched: list[str] = []
    if names is not None:
        chosen = [b for b in local if any(matches(b.name, p) for p in names)]
        unmatched = [_exact(p) for p in names
                     if _is_exact(p) and not any(matches(b.name, p) for b in local)]
    else:
        source = settings.get_string("revsets.bookmark-advance-from") or "heads(::to & bookmarks())"
        bound = settings.with_command_args([("config", f'revset-aliases.to="{target_hex}"')])
        sources = set(evaluate(bound, source))
        chosen = [b for b in local if any(i.hex() in sources for i in b.target_ids)]
    moving = [b for b in chosen
              if b.has_conflict or [i.hex() for i in b.target_ids] != [target_hex]]
    for bookmark in moving:
        olds = "|".join(i.hex() for i in bookmark.target_ids)
        if olds and len(evaluate(settings, f"({olds}) & ::{target_hex}")) < len(
                bookmark.target_ids):
            raise PyjjError("Refusing to advance bookmark backwards or sideways: "
                            f"{symbol(bookmark.name)}")
    return [b.name for b in moving], unmatched


def _is_exact(pattern: str) -> bool:
    if pattern.startswith("exact:"):
        return True
    return ":" not in pattern and not any(c in pattern for c in "*?[")


def _exact(pattern: str) -> str:
    return pattern.removeprefix("exact:").strip("\"'")
