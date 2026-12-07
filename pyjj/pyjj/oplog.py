"""Naming operations the way jj's command line does.

`resolve` is shared by `Repo.at` and the CLI's ``--at-op``, ``op
restore``, ``op show`` and the rest, so a name means the same thing in a
script as on the command line.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pyjj_bindings as _bindings

from .session import PyjjError

if TYPE_CHECKING:
    from pyjj_bindings import Operation, ReadonlyRepo


def resolve(repo: ReadonlyRepo, name: str | None) -> Operation:
    """The operation `name` names, as `jj --at-op NAME` reads it.

    `@` means the operation `repo` is loaded at, and `None` means `@`
    too, so a caller can pass an absent argument straight through.
    Anything else is a hex id, or a unique prefix of one among the
    operations reachable from here.

    A trailing run of `-` or `+` walks the operation log: `@-` is the
    operation before this one, `@--` the one before that, and `+` walks
    the other way. A step with no single operation to land on raises
    `PyjjError`, since the name has to mean exactly one. An unknown id
    raises jj's own error.
    """
    if not name:
        return repo.operation
    symbol = name.rstrip("-+")
    steps = name[len(symbol):]
    if symbol == "@":
        operation = repo.operation
    else:
        try:
            operation = repo.load_operation(symbol)
        except _bindings.JjError as load_error:
            operation = _by_prefix(repo, symbol, load_error)
    children: dict[str, list[Operation]] | None = None
    for index, step in enumerate(steps):
        if step == "-":
            neighbours = operation.parents()
        else:
            if children is None:
                # An operation records its parents, not its children, so
                # finding a child walks the whole log once.
                children = {}
                for other in repo.operation_log():
                    for parent in other.parent_ids:
                        children.setdefault(parent, []).append(other)
            neighbours = children.get(operation.id, [])
        if len(neighbours) != 1:
            reached = name[:len(symbol) + index + 1]
            raise PyjjError(
                f"The operation {reached!r} resolves to "
                f"{'no' if not neighbours else 'more than one'} operation")
        operation = neighbours[0]
    return operation


def _by_prefix(repo: ReadonlyRepo, symbol: str, load_error: _bindings.JjError) -> Operation:
    """The one reachable operation whose id starts with `symbol`. No
    match re-raises `load_error`, so a full id that names nothing stays
    jj's error; several is ambiguous and says so rather than picking."""
    matches = [op for op in repo.operation_log() if op.id.startswith(symbol)]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise load_error
    raise PyjjError(f"operation id prefix {symbol!r} is ambiguous "
                    f"({len(matches)} operations match)")
