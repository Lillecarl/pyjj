"""jj's colour formatter, ported.

Text carries a stack of semantic labels -- `bookmark_list`, then
`bookmark`, then `name` -- and the labels decide the style. That is jj's
design, and copying it is not a matter of taste: the styles compose. A
change id's prefix is one colour, and the same field under a working
copy is another, with the row bold. A table of one style per field
cannot say that, so pyjj-cli's hand-written escape sequences cannot
either.

Three parts, all of them jj's:

* the palette: the `colors` config table, jj's defaults and the user's
  rules together, in the order that breaks ties;
* the matching from `cli/src/formatter.rs`: a rule applies when its
  labels appear in order in the stack, not necessarily next to each
  other, and every rule that applies merges;
* the emitter, which writes only what changed since the last span, one
  escape sequence per attribute.

Colours are the 256-colour indices jj uses, so `red` is `38;5;1`,
`bright red` is `38;5;9` and `ansi-color-81` is `38;5;81`; `#ff1525` is
`38;2;255;21;37`. `default` means no colour, which prints `39` and is
not the same as leaving the attribute alone.
"""

from __future__ import annotations

import collections
import contextlib
import io
import re
import typing
from typing import TYPE_CHECKING

import pyjj

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

#: A byte that is not UTF-8, as `surrogateescape` decodes it.
_SURROGATE = re.compile("[\udc80-\udcff]")

# The eight names and their bright forms, as 256-colour indices. jj
# writes these as `38;5;N` rather than the 30-37 range, so a terminal
# theme cannot reinterpret them.
_COLOURS = {
    "black": 0, "red": 1, "green": 2, "yellow": 3,
    "blue": 4, "magenta": 5, "cyan": 6, "white": 7,
}
_COLOURS.update({f"bright {name}": index + 8
                 for name, index in list(_COLOURS.items())})

#: One rule's attributes, as `UserSettings.color_rules` gives them.
Style: typing.TypeAlias = "dict[str, str | bool]"


class Palette:
    """The `colors` table of one run's config, as rules in table order.

    Always true, so a renderer that only asks whether there is colour can
    test it.
    """

    def __init__(self, rules: Sequence[tuple[Sequence[str], Style]]) -> None:
        self._rules = rules
        self._styles: dict[tuple[str, ...], Style] = {}

    @classmethod
    def from_settings(cls, settings: pyjj.raw.UserSettings) -> Palette:
        return cls(settings.color_rules())

    def style_for(self, labels: tuple[str, ...]) -> Style:
        """The style a label stack asks for.

        A rule matches when its labels appear in the stack in order, though
        not necessarily next to each other, so `diff removed` matches
        `diff color_words removed`. Every matching rule merges, and jj
        ranks them by how late in the stack they matched: the reversed list
        of matched positions, compared as a list. That makes `a d` beat both
        `d` and `a b c` against the stack `a b c d`. Rules that tie fall
        back to the table's own order.
        """
        found = self._styles.get(labels)
        if found is None:
            found = self._styles[labels] = self._merge(labels)
        return found

    def _merge(self, labels: tuple[str, ...]) -> Style:
        matched: list[tuple[list[int], int, Style]] = []
        for index, (required, style) in enumerate(self._rules):
            positions: list[int] = []
            start = 0
            for label in required:
                while start < len(labels) and labels[start] != label:
                    start += 1
                if start == len(labels):
                    break
                positions.append(start)
                start += 1
            if len(positions) == len(required):
                positions.reverse()
                matched.append((positions, index, style))
        matched.sort(key=lambda item: (item[0], item[1]))
        out: Style = {}
        for _positions, _index, style in matched:
            out.update(style)
        return out


def _colour_code(name: str, ground: int) -> str:
    """The parameters that select the colour `name` spells, on the
    foreground (`ground` 38) or the background (48)."""
    if name == "default":
        return str(ground + 1)
    if name.startswith("#"):
        red, green, blue = bytes.fromhex(name[1:])
        return f"{ground};2;{red};{green};{blue}"
    index = name.removeprefix("ansi-color-") if name.startswith("ansi-") else _COLOURS[name]
    return f"{ground};5;{index}"


# The order `write_new_style` emits attributes in. Each goes out as its
# own escape sequence, the way jj writes them.
_ATTRIBUTES = (
    ("bold", "1", None),
    ("dim", "2", None),
    ("italic", "3", "23"),
    ("underline", "4", "24"),
    ("crossed_out", "9", "29"),
    ("reverse", "7", "27"),
)


def transition(old: Mapping[str, str | bool], new: Mapping[str, str | bool]) -> str:
    """The escape sequences that carry `old` to `new`.

    Turning bold or dim off is the awkward case. The code for it resets
    intensity, and on some terminals `NoBold` double-underlines instead,
    so jj writes a full reset and re-applies everything else. That is
    why a style change can start with `0`.
    """
    if old == new:
        return ""
    out: list[str] = []
    # A rule's `bold = false` differs from no rule at all, and jj resets
    # for that step too.
    if any(old.get(name) != new.get(name) and not new.get(name)
           for name in ("bold", "dim")):
        out.append("\x1b[0m")
        old = {}
    for name, on, off in _ATTRIBUTES:
        if old.get(name) == new.get(name):
            continue
        if new.get(name):
            out.append(f"\x1b[{on}m")
        elif off is not None:
            out.append(f"\x1b[{off}m")
    for name, ground in (("fg", 38), ("bg", 48)):
        if old.get(name) != new.get(name):
            colour = typing.cast("str", new.get(name, "default"))
            out.append(f"\x1b[{_colour_code(colour, ground)}m")
    return "".join(out)


class Formatter:
    """One output stream, with a label stack over it.

    The style carries across spans and across lines, the way jj's does,
    so this wraps the whole of a command's output rather than one line
    of it. `close()` returns the terminal to plain text, which is what
    jj does when it drops a formatter.

    `palette` `None` writes no escape sequence. With `wrap`, lines break
    at that many columns: the text waits until `flush()` or `close()`,
    since only a whole line says where it breaks. Call `flush()` before
    writing to the stream around the formatter.
    """

    def __init__(self, out: typing.TextIO, palette: Palette | None,
                 wrap: int | None = None) -> None:
        self._out = out
        self._palette = palette
        self._wrap = wrap
        self._waiting: list[tuple[str, tuple[str, ...]]] = []
        self._labels: list[str] = []
        self._style: Style = {}

    def push(self, *labels: str) -> None:
        self._labels.extend(labels)

    def pop(self, count: int = 1) -> None:
        del self._labels[len(self._labels) - count:]

    @contextlib.contextmanager
    def labeled(self, *labels: str):
        self.push(*labels)
        try:
            yield self
        finally:
            self.pop(len(labels))

    def write(self, text: str, *labels: str) -> None:
        """Write `text` under the current stack, plus `labels`."""
        if not text:
            return
        under = (*self._labels, *labels)
        if self._wrap is None:
            self._emit(text, under)
        else:
            self._waiting.append((text, under))

    def sync(self, *labels: str) -> None:
        """Move to the style of `labels` without writing any text.

        jj's templates write empty strings through the formatter, and
        its emitter computes the style even for those. So a row whose
        last span is coloured still steps back to the row's own style
        before the newline, which costs one escape sequence. This is
        that step. Wrapped text goes through jj's recorder first, which
        keeps no empty write, so there it does nothing.
        """
        if self._wrap is None:
            self._emit("", (*self._labels, *labels))

    def _emit(self, text: str, labels: tuple[str, ...]) -> None:
        if self._palette is not None:
            wanted = self._palette.style_for(labels)
            self._out.write(transition(self._style, wanted))
            self._style = wanted
        self._out.write(text)

    def newline(self, *labels: str) -> None:
        """End a line of `labels`: jj steps back to them, then writes the
        newline under no label at all."""
        if self._wrap is None:
            self.sync(*labels)
            self._emit("\n", ())
        else:
            self._waiting.append(("\n", (*self._labels, *labels)))

    def flush(self) -> None:
        """Write what waits to be wrapped: jj's `write_wrapped`."""
        if self._wrap is None or not self._waiting:
            return
        waiting = self._waiting.copy()
        self._waiting.clear()
        text = "".join(part for part, _labels in waiting)
        # Undecodable bytes are lone surrogates here, which the binding
        # cannot take; the stand-in keeps every position.
        lines = collections.deque(pyjj.raw.wrapped_lines(
            _SURROGATE.sub("\ufffd", text), self._wrap))
        end = 0
        for part, labels in waiting:
            start, end = end, end + len(part)
            while lines:
                line_start, line_end = lines[0]
                first, last = max(start, line_start), min(end, line_end)
                if first < last:
                    self._emit(text[first:last], labels)
                if end <= line_end:
                    break
                lines.popleft()
                if lines:
                    self._emit("", labels)
                    self._emit("\n", ())

    def close(self) -> None:
        self.flush()
        if self._palette is not None and self._style:
            self._out.write(transition(self._style, {}))
            self._style = {}

    def __enter__(self) -> Formatter:
        return self

    def __exit__(self, *exc: object) -> None:
        # An error part way through a listing must still leave the
        # terminal plain, so the reset runs even when the block raises.
        self.close()


def _labels(labels: str | Iterable[str]) -> tuple[str, ...]:
    """Labels as a tuple, whether written as one or as a string.

    A span carries `"bookmark name"` in some callers and
    `("bookmark", "name")` in others. Both say the same thing.
    """
    return tuple(labels.split()) if isinstance(labels, str) else tuple(labels)


def separate(
    parts: Iterable[Sequence[tuple[str, str | Iterable[str]]]],
    gap: str = " ",
    labels: str | Iterable[str] = (),
) -> list[tuple[str, str | Iterable[str]]]:
    """jj's `separate(sep, ...)`: a gap between the non-empty parts.

    Each part is a list of spans. A part with no text drops, and so
    does the gap that would have led it -- a commit that carries no
    bookmarks prints no double space.
    """
    spans: list[tuple[str, str | Iterable[str]]] = []
    for part in parts:
        if not any(text for text, _labels in part):
            continue
        if spans:
            spans.append((gap, labels))
        spans.extend(part)
    return spans


class Line(typing.NamedTuple):
    """One line of spans, with labels of its own under the block's.

    A row is not always one label stack. An evolution log writes its
    commit under `working_copy mutable` and the operation under
    neither, so the line carries its own base and the block's is what
    they share.
    """

    spans: Sequence[tuple[str, str | Iterable[str]]]
    base: str | Iterable[str] = ()


def render_block(
    lines: Sequence[Line | Sequence[tuple[str, str | Iterable[str]]]],
    base: str | Iterable[str],
    palette: Palette | None,
    wrap: int | None = None,
) -> str:
    """Rows of labelled spans, rendered into one string.

    `lines` is a list of lines. A line is a list of `(text, labels)`
    pairs, or a `Line` that adds a base of its own. Every `labels` sits
    under `base`. `wrap` breaks lines at that many columns.

    A line that ends in a coloured span costs two escape sequences (see
    `Formatter.newline`). The last line has no newline: the caller adds
    it, either as a graph row or as a print.
    """
    out = io.StringIO()
    base = _labels(base)
    with Formatter(out, palette, wrap) as fmt:
        for line in lines:
            spans, under = line if isinstance(line, Line) else (line, ())
            under = base + _labels(under)
            for text, labels in spans:
                if text:
                    fmt.write(text, *under, *_labels(labels))
                else:
                    # jj computes the style even for an empty write, so
                    # a span that lands empty still costs its escape
                    # sequence -- `diff --stat` writes an empty `-` run
                    # on a file that only gained lines.
                    fmt.sync(*under, *_labels(labels))
            fmt.newline(*under)
    return out.getvalue().removesuffix("\n")
