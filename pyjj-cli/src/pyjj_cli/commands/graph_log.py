"""The graph beside a listing's rows, drawn as `ui.graph.style` asks."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pyjj

from ..formatter import render_block

if TYPE_CHECKING:
    from collections.abc import Sequence

#: How jj's `builtin_*_node_ascii` templates spell each node.
_ASCII: Final = {"◆": "+", "×": "x", "○": "o"}

#: The stand-in jj draws for the commits a revset leaves out between
#: two rows: its glyph, and the text beside it.
ELIDED_GLYPH: Final = "~"
ELIDED_TEXT: Final = "(elided revisions)"


class GraphLog:
    """Rows in order, each with the lines that join it to the others.

    `node_labels` is the label stack a node's glyph prints under.
    `ascii_nodes` follows an ASCII style in the glyphs too, as jj's node
    templates do; `op diff` has no such template and keeps its circle.
    """

    def __init__(self, settings: pyjj.raw.UserSettings, node_labels: str, *,
                 coloured: bool, ascii_nodes: bool = True) -> None:
        style = settings.get_string("ui.graph.style") or "curved"
        self._renderer = pyjj.raw.GraphRenderer(style)
        self._ascii = ascii_nodes and style.startswith("ascii")
        self._node_labels = node_labels
        self._coloured = coloured

    def row(self, key: str, edges: Sequence[tuple[str, str]], glyph: str, labels: str,
            text: str) -> str:
        """`text` beside its node. `labels` are the glyph's own, under
        `node_labels`. renderdag drops a trailing newline of `text`."""
        node = render_block([[(_ASCII.get(glyph, glyph) if self._ascii else glyph, labels)]],
                            self._node_labels, self._coloured)
        return self._renderer.next_row(key, list(edges), node, text)

    def elided(self, target: str) -> str:
        """The row for what a revset leaves out above `target`."""
        text = render_block([[(ELIDED_TEXT, "elided")]], "", self._coloured)
        return self.row(elided_key(target), [(target, "direct")], ELIDED_GLYPH, "elided", text)


def elided_key(target: str) -> str:
    """The node that stands for the commits left out above `target`."""
    return f"{target} elided"


def log_edges(edges: Sequence[tuple[str, str]], *, synthetic: bool
              ) -> tuple[list[tuple[str, str]], list[str]]:
    """A `log` row's edges as jj draws them, and the targets that need
    `GraphLog.elided` after the row.

    With `synthetic` (`ui.log-synthetic-elided-nodes`), an indirect edge
    leads through such a node; without it, the line is dashed. Missing
    edges join into one at the end, so a row draws one line that ends,
    however many parents lie outside the revset.
    """
    drawn: list[tuple[str, str]] = []
    targets: list[str] = []
    missing: tuple[str, str] | None = None
    for target, kind in edges:
        if kind == "missing":
            missing = (target, kind)
        elif kind == "indirect" and synthetic:
            targets.append(target)
            drawn.append((elided_key(target), "direct"))
        else:
            drawn.append((target, kind))
    return [*drawn, *([missing] if missing else [])], targets
