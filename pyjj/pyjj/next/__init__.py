"""Provisional: the Pythonic layer over `pyjj_bindings`.

Not exported from `pyjj` and not part of any promise yet. See
`pyjj/docs/design.rst` for the decisions it is meant to test.
"""

from __future__ import annotations

from pyjj_bindings import JjError

from ..fast_forward import NonFastForwardError
from ..extensions import HookRefusal
from ..session import ConflictError, PyjjError
from .objects import (
    Bookmark,
    ChangeId,
    ChangeKind,
    Commit,
    CommitId,
    FileChange,
    Operation,
    Signature,
    Tree,
)
from .repo import Bookmarks, MutableBookmarks, Repo, Transaction, open
from .revset import Revset, bookmark, quote, symbol

__all__ = [
    "Bookmark",
    "Bookmarks",
    "ChangeId",
    "ChangeKind",
    "Commit",
    "CommitId",
    "ConflictError",
    "FileChange",
    "HookRefusal",
    "JjError",
    "MutableBookmarks",
    "NonFastForwardError",
    "Operation",
    "PyjjError",
    "Repo",
    "Revset",
    "Signature",
    "Transaction",
    "Tree",
    "bookmark",
    "open",
    "quote",
    "symbol",
]
