"""`jj sign` and `jj unsign`'s rewrite, shared by the CLI and
`pyjj.Transaction`.

jj rewrites every target in one pass over the descendants, so a target
under another target is written once, on its new parent, with the
behavior asked for. Rewriting the targets one at a time and rebasing in
between is not the same: the rebase signs or unsigns by
`signing.behavior`, and under ``"own"`` it signs again what `unsign`
just unsigned.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pyjj_bindings import Commit, ReadonlyRepo, Transaction, UserSettings

__all__ = ["rewrite"]


def rewrite(tx: Transaction, settings: UserSettings, repo: ReadonlyRepo,
            targets: Sequence[Commit], behavior: Literal["drop", "force"]) -> list[Commit]:
    """Rewrite `targets` with `behavior`, each once, and return the new
    commits parents first.

    `targets` must be ordered children first, as a revset yields them.
    The caller then rebases what follows them, which keeps their trees.
    """
    written: dict[str, Commit] = {}
    for commit in reversed(targets):
        builder = tx.rewrite_commit(settings, commit)
        if any(p.hex() in written for p in commit.parent_ids):
            builder.set_parents([written[p.hex()].id if p.hex() in written else p
                                 for p in commit.parent_ids])
        builder.set_sign_behavior(behavior)
        written[commit.id.hex()] = builder.write(repo)
    return list(written.values())
