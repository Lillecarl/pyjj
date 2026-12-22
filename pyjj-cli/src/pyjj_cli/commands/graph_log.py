"""A listing's rows, and the graph beside them, drawn as `ui.graph.style`
asks."""

from __future__ import annotations

import shutil
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal, cast

import pyjj

from ..formatter import render_block

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from ..formatter import Palette

#: How jj's `builtin_*_node_ascii` templates spell each node.
_ASCII: Final = {"◆": "+", "×": "x", "○": "o"}

#: The stand-in jj draws for the commits a revset leaves out between
#: two rows: its glyph, and the text beside it.
ELIDED_GLYPH: Final = "~"
ELIDED_TEXT: Final = "(elided revisions)"


@dataclass(frozen=True, slots=True)
class LogWidth:
    """The columns a listing has, and whether its rows wrap at them: jj's
    `LogContentFormat`."""

    columns: int
    word_wrap: bool = False

    @classmethod
    def read(cls, settings: pyjj.raw.UserSettings) -> LogWidth:
        return cls(shutil.get_terminal_size().columns,
                   settings.get_bool("ui.log-word-wrap") is True)

    def less(self, columns: int) -> LogWidth:
        return LogWidth(max(self.columns - columns, 0), self.word_wrap)

    @property
    def wrap(self) -> int | None:
        """What `render_block` and `Formatter` take."""
        return self.columns if self.word_wrap else None


class GraphLog:
    """Rows in order, each with the lines that join it to the others.

    `node_labels` is the label stack a node's glyph prints under.
    `ascii_nodes` follows an ASCII style in the glyphs too, as jj's node
    templates do; `op diff` has no such template and keeps its circle.
    """

    def __init__(self, settings: pyjj.raw.UserSettings, node_labels: str, *,
                 palette: Palette | None, ascii_nodes: bool = True) -> None:
        # The renderer refuses any other name.
        style = cast("Literal['curved', 'square', 'ascii', 'ascii-large']",
                     settings.get_string("ui.graph.style") or "curved")
        self._renderer = pyjj.raw.GraphRenderer(style)
        self._ascii = ascii_nodes and style.startswith("ascii")
        self._node_labels = node_labels
        self._palette = palette

    def width(self, key: str, edges: Sequence[tuple[str, str]]) -> int:
        """The columns the graph takes beside the row that comes next."""
        return self._renderer.width(key, list(edges))

    def row(self, key: str, edges: Sequence[tuple[str, str]], glyph: str, labels: str,
            text: str) -> str:
        """`text` beside its node. `labels` are the glyph's own, under
        `node_labels`. renderdag drops a trailing newline of `text`."""
        node = render_block([[(_ASCII.get(glyph, glyph) if self._ascii else glyph, labels)]],
                            self._node_labels, self._palette)
        return self._renderer.next_row(key, list(edges), node, text)

    def elided(self, target: str) -> str:
        """The row for what a revset leaves out above `target`."""
        text = render_block([[(ELIDED_TEXT, "elided")]], "", self._palette)
        return self.row(elided_key(target), [(target, "direct")], ELIDED_GLYPH, "elided", text)


class Rows:
    """Prints `log`, `op log` and `evolog` rows one at a time: beside the
    graph, without one (`--no-graph`), or into `dot_labels` for `--dot`,
    which draws them all at the end.

    `palette` is what a caller renders its text with. A DOT label
    carries no colour.
    """

    def __init__(self, settings: pyjj.raw.UserSettings, node_labels: str, *,
                 palette: Palette | None, dot: bool, no_graph: bool) -> None:
        self.palette = None if dot else palette
        self._width = LogWidth.read(settings)
        self.dot_labels: dict[str, str] = {}
        self._dot = dot
        # What went through the text layer comes first.
        sys.stdout.flush()
        self._graph = (None if dot or no_graph
                       else GraphLog(settings, node_labels, palette=palette))

    def row(self, key: str, edges: Sequence[tuple[str, str]], glyph: str, labels: str,
            render: Callable[[LogWidth], str],
            patch: Callable[[LogWidth], str] | None = None,
            elided: Sequence[str] = ()) -> None:
        """What `render` gives for the columns the graph leaves, then
        `patch` in the same buffer, so the graph column runs down beside
        the diff. `--dot` never computes the patch, and wraps nothing.
        `elided` are the targets `log_edges` gave."""
        if self._dot:
            self.dot_labels[key] = render(LogWidth(self._width.columns))
            return
        width = (self._width if self._graph is None
                 else self._width.less(self._graph.width(key, edges)))
        text = render(width)
        body = patch(width) if patch is not None else ""
        if self._graph is None:
            write(f"{text}\n{body}")
            return
        write(self._graph.row(key, edges, glyph, labels, f"{text}\n{body}" if body else text))
        for target in elided:
            write(self._graph.elided(target))


def write(text: str) -> None:
    """One piece of output, through the byte stream.

    A row can carry a patch, and file content need not be text, so the
    spans hold it decoded with `surrogateescape` and this puts it back.
    """
    sys.stdout.buffer.write(text.encode("utf-8", "surrogateescape"))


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
