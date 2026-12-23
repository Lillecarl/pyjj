"""Fast-forward-only bookmarks: a published trunk moves forward only.

A name in `pyjj.fast-forward-bookmarks` (default jj's `trunk()`
candidates `main`, `master` and `trunk`, plus the bookmark a
`trunk()` alias such as `develop@origin` names) is protected once it
has a remote counterpart on a remote other than `git`. Every colocated
bookmark has a `@git` mirror, so that one does not count, and a repo
that was never pushed stays unconstrained. A protected bookmark may be
created or moved to a descendant of where it was; moving it backwards
or sideways, deleting it, or leaving it conflicted is refused before
the transaction commits, so nothing is written. A trunk a fetch left
conflicted may move to a descendant of its remote target: that rebases
unpushed local work onto what the remote published.

The check reads the transaction's final view, so it catches every way
of moving the bookmark: `bookmark set --allow-backwards`, an abandon or
`--ignore-immutable` rewrite that drags it along, `undo`, `op restore`,
or a script's `tx.set_bookmark`.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from . import neighbours
from .errors import PyjjError

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pyjj_bindings

CONFIG_KEY = "pyjj.fast-forward-bookmarks"
DEFAULT_NAMES = ("main", "master", "trunk")
TRUNK_KEY = 'revset-aliases."trunk()"'
_REMOTE_SYMBOL = re.compile(
    r"""(?:"(?P<quoted>[^"\\]+)"|(?P<name>[^\s"'@()|&~:]+))@(?:"[^"\\]+"|[^\s"'@()|&~:]+)""")


class NonFastForwardError(PyjjError):
    """A transaction would move a fast-forward-only bookmark otherwise."""

    def __init__(self, refused: list[tuple[str, str]], *, hints: Sequence[str] = ()) -> None:
        self.refused = refused
        super().__init__("\n".join(
            f"Refusing to {how} fast-forward-only bookmark {name}"
            for name, how in refused), hints=hints)


def trunk_bookmark(settings: pyjj_bindings.UserSettings) -> str | None:
    """The bookmark a `trunk()` alias names, when the alias is one remote
    bookmark (`develop@origin`), the form `git clone` writes. Read from
    the alias text: evaluating it would also match any other bookmark
    that happens to sit on the same commit."""
    alias = settings.get_string(TRUNK_KEY)
    match = _REMOTE_SYMBOL.fullmatch(alias.strip()) if alias else None
    if match is None:
        return None
    return match["quoted"] if match["quoted"] is not None else match["name"]


def protected_names(settings: pyjj_bindings.UserSettings,
                    base_repo: pyjj_bindings.ReadonlyRepo) -> list[str]:
    """The configured names that have a remote counterpart beside `@git`."""
    names = settings.get_string_list(CONFIG_KEY)
    if names is None:
        names = list(DEFAULT_NAMES)
        trunk = trunk_bookmark(settings)
        if trunk is not None and trunk not in names:
            names.append(trunk)
    published = {rb.name for rb in base_repo.remote_bookmarks() if rb.remote != "git"}
    return [name for name in names if name in published]


def refusals(tx: pyjj_bindings.Transaction, base_repo: pyjj_bindings.ReadonlyRepo,
             settings: pyjj_bindings.UserSettings) -> list[tuple[str, str]]:
    """`(name, what the move does)` for each protected bookmark the
    transaction moves other than forward."""
    refused = []
    for name in protected_names(settings, base_repo):
        old = base_repo.get_bookmark(name)
        new = tx.get_bookmark(name)
        if old is None:
            continue
        if new is None or not new.target_ids:
            refused.append((name, "delete"))
            continue
        old_ids = sorted(i.hex() for i in old.target_ids)
        new_ids = sorted(i.hex() for i in new.target_ids)
        if old_ids == new_ids and old.has_conflict == new.has_conflict:
            continue
        if new.has_conflict:
            refused.append((name, "conflict"))
            continue
        target = new_ids[0]
        # The transaction's revset sees commits it wrote; the base's
        # would not.
        if all(tx.revset(settings, f"{old_id} & ::{target}") for old_id in old_ids):
            continue
        if old.has_conflict and _follows_remote(tx, base_repo, settings, name, target):
            continue
        refused.append((name, "move backwards or sideways"))
    return refused


def _follows_remote(tx: pyjj_bindings.Transaction, base_repo: pyjj_bindings.ReadonlyRepo,
                    settings: pyjj_bindings.UserSettings, name: str, target: str) -> bool:
    """A trunk conflicted between unpushed local work and a remote that
    moved resolves forward when the new target descends from every
    remote side: the local side was never published."""
    remote_ids = [i.hex() for rb in base_repo.remote_bookmarks()
                  if rb.name == name and rb.remote != "git" for i in rb.target_ids]
    return bool(remote_ids) and all(
        tx.revset(settings, f"{remote_id} & ::{target}") for remote_id in remote_ids)


def _what_it_loses(tx: pyjj_bindings.Transaction, base_repo: pyjj_bindings.ReadonlyRepo,
                   settings: pyjj_bindings.UserSettings, name: str,
                   workspace: str) -> list[str]:
    """Hints: the commits `name` holds now and not after `tx`, the other
    workspaces that build on them, and what to do instead."""
    old, new = base_repo.get_bookmark(name), tx.get_bookmark(name)
    if old is None:
        return []
    held = " | ".join(i.hex() for i in old.target_ids)
    kept = " | ".join(i.hex() for i in new.target_ids) if new is not None else ""
    lost = f"::({held})" + (f" ~ ::({kept})" if kept else " ~ ::remote_bookmarks()")
    count = len(tx.revset(settings, lost))
    if not count:
        return []
    hints = [f"{name} would lose {count} commit{'' if count == 1 else 's'} that it holds now."]
    roots = " | ".join(i.hex() for i in tx.revset(settings, f"roots({lost})"))
    others = neighbours.building_on(base_repo, settings, roots, workspace)
    if others:
        hints.append(f"Other workspaces build on them: {', '.join(others)}.")
    hints.append(f"To change what {name} holds, add a new commit on top of it.")
    return hints


def check(tx: pyjj_bindings.Transaction, base_repo: pyjj_bindings.ReadonlyRepo,
          settings: pyjj_bindings.UserSettings, workspace: str) -> None:
    """Raise `NonFastForwardError` if `tx`, written from `workspace`,
    moves a protected bookmark other than forward."""
    refused = refusals(tx, base_repo, settings)
    if refused:
        raise NonFastForwardError(refused, hints=[
            hint for name, _how in refused
            for hint in _what_it_loses(tx, base_repo, settings, name, workspace)])
