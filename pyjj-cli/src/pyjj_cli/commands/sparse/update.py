"""The shared tail of `sparse set`, `reset` and `edit`."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pyjj import workspaces

from ..common import _print_checkout_stats

if TYPE_CHECKING:
    from collections.abc import Iterable

    import pyjj


def update_sparse_patterns(ws: pyjj.raw.Workspace, repo: pyjj.raw.ReadonlyRepo, patterns: Iterable[str]) -> None:
    """jj's `update_sparse_patterns_with`: deduplicate and sort, set the
    patterns, then report the checkout like `print_checkout_stats`."""
    stats = ws.set_sparse_patterns(workspaces.ordered_patterns(patterns))
    _print_checkout_stats(stats, repo.view()[ws.workspace_name])
