"""`jj sign` and `jj unsign`'s rewrite, shared by the CLI,
`pyjj.Transaction` and `pyjj.push`.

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

    from pyjj_bindings import Commit, RewrittenSignatures, Transaction, UserSettings

__all__ = ["can_sign", "description", "rewrite"]


def can_sign(settings: UserSettings) -> bool:
    """Whether a signing backend is configured. Signing without one would
    rewrite every commit and attach nothing."""
    return (settings.get_string("signing.backend") or "none") != "none"


def rewrite(tx: Transaction, targets: Sequence[Commit], behavior: Literal["drop", "force"],
            key: str | None = None) -> RewrittenSignatures:
    """Rewrite `targets` with `behavior`, each once, and put their
    descendants onto the new commits. `key` is `jj sign --key`."""
    return tx.rewrite_signatures([commit.id for commit in targets], behavior, key)


def description(verb: str, written: Sequence[Commit]) -> str:
    """The operation description jj gives `sign` and `unsign`."""
    if not written:
        return ""
    more = f" and {len(written) - 1} more" if len(written) > 1 else ""
    return f"{verb} commit {written[0].id.hex()}{more}"
