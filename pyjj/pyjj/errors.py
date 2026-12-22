"""The exceptions pyjj raises itself, beside `pyjj.JjError` from jj."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["PyjjError"]


class PyjjError(Exception):
    """Something this API refused, worded for the caller.

    Distinct from `pyjj.JjError`, which carries jj's own wording: this
    one names the argument that was wrong or the policy that refused.
    `str()` is `message`. `causes` are what led to it and `hints` what to
    do about it, as jj prints them under an error; a hint that names a
    command names `jj`.
    """

    def __init__(self, message: str = "", *, hints: Sequence[str] = (),
                 causes: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.message = message
        self.hints = tuple(hints)
        self.causes = tuple(causes)
