"""Hunk- and line-level selection specs, for agents that split commits.

A spec is JSON or YAML:

    {"files": {PATH: FILE, ...}, "default": "keep" | "reset"}

PATH is repo-relative. `default` (`"reset"` when absent) decides every
changed file the spec does not name. A FILE is one of:

    {"action": "keep" | "reset"}            the whole file
    {"hunks": [HUNK, ...], "new": [LINE, ...], "old": [LINE, ...]}

A HUNK is an index (`0`) or an id (`"hunk-<hex>"`, any unique prefix).

A LINE is a line number (`12`) or an inclusive range (`[12, 14]`), 1-based,
as an editor or `grep -n` shows it. `new` selects added lines, numbered as
in the revision's file. `old` selects removed lines, numbered as in its
parent's file. Unchanged lines inside a range are ignored; a range with no
changed line on its side is an error.

A partly selected hunk drops the removed lines selected and adds the added
lines selected. A changed line is a removed line plus an added line, so
taking only its `new` side leaves the old line beside the new one.

Indices follow jj's own line diff, the numbering `Transaction.squash`
and `Transaction.split_selected` take. An id hashes the hunk's type,
removed and added lines, and three lines of context, as jj-hunk does,
so an id survives re-listing.
"""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Final, Literal, Self

import pyjj_bindings
import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictInt,
    ValidationError,
    model_validator,
)

from .errors import PyjjError

if TYPE_CHECKING:
    from collections.abc import Iterable

Action = Literal["keep", "reset"]
HunkType = Literal["insert", "delete", "replace"]
Side = Literal["new", "old"]

HUNK_ID_PREFIX: Final = "hunk-"
CONTEXT_LINES: Final = 3
SHORT_ID_HEX: Final = 12


class SpecError(PyjjError, ValueError):
    """A hunk spec that cannot be read, or names what the change lacks."""


def normalize_hunk_id(value: str) -> str | None:
    """`hunk-<lowercase hex>` from an id in any accepted spelling, or `None`."""
    text = value.strip()
    for prefix in (HUNK_ID_PREFIX, "id:", "sha:", "sha256:"):
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
            break
    if not text or not all(c in "0123456789abcdefABCDEF" for c in text):
        return None
    return f"{HUNK_ID_PREFIX}{text.lower()}"


def short_hunk_id(hunk_id: str) -> str:
    return hunk_id[:len(HUNK_ID_PREFIX) + SHORT_ID_HEX]


def _hunk_id(value: str) -> str:
    normalized = normalize_hunk_id(value)
    if normalized is None:
        raise ValueError(f"invalid hunk id {value!r}")
    return normalized


def _selector(value: object) -> object:
    """A numeric string is an index; any other string is an id."""
    if isinstance(value, dict):
        raise ValueError("a 'hunks' entry is an index or an id; "
                         "select single lines with 'new' and 'old'")
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    return value


def _line_range(value: int | tuple[int, int]) -> tuple[int, int]:
    start, end = (value, value) if isinstance(value, int) else value
    if not 1 <= start <= end:
        raise ValueError(f"line range [{start}, {end}] is empty or not 1-based; "
                         "both ends are included")
    return start, end


HunkId = Annotated[str, AfterValidator(_hunk_id)]
Index = Annotated[StrictInt, Field(ge=0)]
LineSpec = Annotated[StrictInt | tuple[StrictInt, StrictInt], AfterValidator(_line_range)]
HunkSelector = Annotated[Index | HunkId, BeforeValidator(_selector)]

_RETIRED: Final = {
    "ids": "'ids' is gone: put hunk ids in 'hunks'",
    "lines": ("'lines' is gone: select changed lines by number with 'new' (added "
              "lines, numbered as in the revision) and 'old' (removed lines, "
              "numbered as in its parent)"),
}


class FileSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Action | None = Field(
        default=None, description="'keep' takes the whole file, 'reset' none of it")
    # Typed empty literals, not default_factory: `pyjj hunk schema` prints
    # the default, and a factory drops it from the schema.
    hunks: list[HunkSelector] = Field(
        default=list[HunkSelector](),
        description="Whole hunks: an index, or an id or unique id prefix")
    new: list[LineSpec] = Field(
        default=list[LineSpec](),
        description=("Added lines to take, by 1-based line number in the "
                     "revision's file: 12 or [12, 14], both ends included"))
    old: list[LineSpec] = Field(
        default=list[LineSpec](),
        description=("Removed lines to drop, by 1-based line number in the "
                                 "parent's file: 12 or [12, 14], both ends included"))

    @model_validator(mode="before")
    @classmethod
    def _retired_keys(cls, data: object) -> object:
        if isinstance(data, dict):
            for key, message in _RETIRED.items():
                if key in data:
                    raise ValueError(message)
        return data

    @model_validator(mode="after")
    def _action_alone(self) -> Self:
        if self.action is not None and self.selects:
            raise ValueError("'action' decides the whole file; drop hunks, new and old")
        return self

    @property
    def selects(self) -> bool:
        return bool(self.hunks or self.new or self.old)


class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    files: dict[str, FileSpec] = Field(
        default=dict[str, FileSpec](), description="Selection per repo-relative path")
    default: Action = Field(
        default="reset", description="What happens to changed files 'files' does not name")


@dataclass(frozen=True)
class LineRange:
    start: int
    lines: int

    @property
    def numbers(self) -> range:
        return range(self.start, self.start + self.lines)


@dataclass(frozen=True)
class Hunk:
    index: int
    id: str
    type: HunkType
    removed: bytes
    added: bytes
    old: LineRange
    new: LineRange
    context: tuple[bytes, bytes] | None

    def to_json(self) -> dict[str, Any]:
        """The record `pyjj hunk list` prints."""
        def text(data: bytes) -> str:
            return data.decode()
        return {
            "index": self.index,
            "id": self.id,
            "type": self.type,
            "removed": text(self.removed),
            "added": text(self.added),
            "old": {"start": self.old.start, "lines": self.old.lines},
            "new": {"start": self.new.start, "lines": self.new.lines},
            "context": (None if self.context is None else
                        {"pre": text(self.context[0]), "post": text(self.context[1])}),
        }


def compute_hunk_id(hunk_type: str, removed: bytes, added: bytes,
                    context: tuple[bytes, bytes] | None) -> str:
    digest = hashlib.sha256()
    digest.update(b"type\x00" + hunk_type.encode())
    digest.update(b"\x00removed\x00" + removed)
    digest.update(b"\x00added\x00" + added)
    digest.update(b"\x00context\x00")
    if context is not None:
        digest.update(context[0] + b"\x00" + context[1])
    return f"{HUNK_ID_PREFIX}{digest.hexdigest()}"


def split_lines(data: bytes) -> list[bytes]:
    """Lines with their endings. Only `\\n` ends a line, as in jj."""
    *lines, tail = data.split(b"\n")
    return [line + b"\n" for line in lines] + ([tail] if tail else [])


def _segments(before: bytes, after: bytes) -> list[tuple[str, bytes, bytes]]:
    return pyjj_bindings.content_hunks(before, after, by="line")


def is_binary(data: bytes) -> bool:
    try:
        data.decode()
    except UnicodeDecodeError:
        return True
    return False


def get_hunks(before: bytes, after: bytes) -> list[Hunk]:
    """The changed regions between two versions of a file, in jj's order."""
    before_lines = split_lines(before)
    hunks: list[Hunk] = []
    before_line = after_line = 1
    for kind, removed, added in _segments(before, after):
        removed_count, added_count = len(split_lines(removed)), len(split_lines(added))
        if kind != "matching":
            hunk_type: HunkType = ("insert" if not removed else
                                   "delete" if not added else "replace")
            start = before_line - 1
            pre = b"".join(before_lines[max(0, start - CONTEXT_LINES):start])
            end = start + removed_count
            post = b"".join(before_lines[end:end + CONTEXT_LINES])
            context = (pre, post) if pre or post else None
            hunks.append(Hunk(
                index=len(hunks),
                id=compute_hunk_id(hunk_type, removed, added, context),
                type=hunk_type,
                removed=removed,
                added=added,
                old=LineRange(before_line, removed_count),
                new=LineRange(after_line, added_count),
                context=context,
            ))
        before_line += removed_count
        after_line += added_count
    return hunks


@dataclass(frozen=True)
class _Pick:
    """The lines of one hunk to take, as 0-based offsets into its added and
    removed blocks: added lines to add, removed lines to drop."""

    added: frozenset[int]
    removed: frozenset[int]

    @classmethod
    def whole(cls, hunk: Hunk) -> _Pick:
        return cls(frozenset(range(hunk.new.lines)), frozenset(range(hunk.old.lines)))

    def __or__(self, other: _Pick) -> _Pick:
        return _Pick(self.added | other.added, self.removed | other.removed)


def _spans(numbers: Iterable[int]) -> str:
    """`2-3, 9` for [2, 3, 9]."""
    out: list[str] = []
    run: list[int] = []
    for n in sorted(numbers):
        if run and n != run[-1] + 1:
            out.append(f"{run[0]}" if len(run) == 1 else f"{run[0]}-{run[-1]}")
            run = []
        run.append(n)
    if run:
        out.append(f"{run[0]}" if len(run) == 1 else f"{run[0]}-{run[-1]}")
    return ", ".join(out)


def _find_hunk(path: str, key: int | str, hunks: list[Hunk]) -> Hunk:
    if isinstance(key, int):
        if key < len(hunks):
            return hunks[key]
        raise SpecError(f"{path}: no hunk {key}; the file has {len(hunks)}")
    matches = [h for h in hunks if h.id.startswith(key)]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise SpecError(f"{path}: hunk id {key!r} matches {len(matches)} hunks; give more of it")
    raise SpecError(f"{path}: no hunk {key!r}; `pyjj hunk list` shows the ids")


def _line_picks(path: str, side: Side, lines: Iterable[int | tuple[int, int]],
                hunks: list[Hunk]) -> dict[int, _Pick]:
    """Picks for the lines `ranges` name on one side of the diff."""
    owner: dict[int, tuple[Hunk, int]] = {}
    for hunk in hunks:
        span = hunk.new if side == "new" else hunk.old
        for offset, number in enumerate(span.numbers):
            owner[number] = (hunk, offset)
    kind = "added" if side == "new" else "removed"
    picks: dict[int, _Pick] = {}
    for start, end in map(_line_range, lines):
        chosen = [owner[n] for n in range(start, end + 1) if n in owner]
        if not chosen:
            shown = f"{start}" if start == end else f"[{start}, {end}]"
            if owner:
                where = f"its {kind} lines are {_spans(owner)}"
            else:
                other = "old" if side == "new" else "new"
                where = f"it has no {kind} lines; select with '{other}'"
            raise SpecError(f"{path}: {side} {shown} holds no {kind} line; {where}")
        for hunk, offset in chosen:
            one = frozenset({offset})
            pick = _Pick(one, frozenset()) if side == "new" else _Pick(frozenset(), one)
            picks[hunk.index] = picks[hunk.index] | pick if hunk.index in picks else pick
    return picks


def _merge(into: dict[int, _Pick], picks: dict[int, _Pick]) -> None:
    for index, pick in picks.items():
        into[index] = into[index] | pick if index in into else pick


def _half_replace_notes(path: str, hunks: list[Hunk], picks: dict[int, _Pick]) -> list[str]:
    """A note for each replace hunk the selection takes one side of."""
    notes: list[str] = []
    for index, pick in sorted(picks.items()):
        hunk = hunks[index]
        if hunk.type != "replace":
            continue
        old_lines = f"old {_spans(hunk.old.numbers)}"
        new_lines = f"new {_spans(hunk.new.numbers)}"
        if pick.added and not pick.removed:
            notes.append(f"{path}: hunk {index} replaces {old_lines} with {new_lines}; "
                         f"the selection adds new lines but keeps every old one. "
                         f"Add 'old' lines to replace them.")
        elif pick.removed and not pick.added:
            notes.append(f"{path}: hunk {index} replaces {old_lines} with {new_lines}; "
                         f"the selection removes old lines but adds no new one.")
    return notes


@dataclass(frozen=True)
class FileSelection:
    """What a spec selects for one file. `None` content is an absent file."""

    content: bytes | None
    notes: list[str] = field(default_factory=list)


def select_content(path: str, before: bytes | None, after: bytes | None,
                   spec: FileSpec | None, default: Action) -> FileSelection:
    """`before` with the changes `spec` chooses applied."""
    action = default if spec is None else spec.action
    if action is not None:
        return FileSelection(after if action == "keep" else before)
    if spec is None or not spec.selects:
        return FileSelection(before)
    old, new = before or b"", after or b""
    if is_binary(old) or is_binary(new):
        raise SpecError(f"{path}: binary file; select it with action keep or reset")
    hunks = get_hunks(old, new)
    picks: dict[int, _Pick] = {}
    for key in spec.hunks:
        hunk = _find_hunk(path, key, hunks)
        _merge(picks, {hunk.index: _Pick.whole(hunk)})
    _merge(picks, _line_picks(path, "new", spec.new, hunks))
    _merge(picks, _line_picks(path, "old", spec.old, hunks))
    notes = _half_replace_notes(path, hunks, picks)
    out: list[bytes] = []
    index = 0
    for kind, removed, added in _segments(old, new):
        if kind == "matching":
            out.append(removed)
            continue
        pick = picks.get(index, _Pick(frozenset(), frozenset()))
        index += 1
        out.extend(line for n, line in enumerate(split_lines(removed)) if n not in pick.removed)
        out.extend(line for n, line in enumerate(split_lines(added)) if n in pick.added)
    result = b"".join(out)
    if result == new:
        return FileSelection(after, notes)
    if result == old:
        return FileSelection(before, notes)
    return FileSelection(result, notes)


def collect_file_contents_for_commit(
        repo: pyjj_bindings.ReadonlyRepo, commit: pyjj_bindings.Commit,
) -> dict[str, tuple[bytes | None, bytes | None]]:
    """`{path: (before, after)}` for each file `commit` changes against its
    merged parents. `None` is an absent file."""
    paths = [entry.path for entry in commit.diff_from_parents(repo)]
    befores = commit.parent_contents(repo, paths)
    contents: dict[str, tuple[bytes | None, bytes | None]] = {}
    for path in paths:
        if commit.file_kind(path).endswith("conflict"):
            raise SpecError(f"{path}: the file has a conflict; resolve it first")
        after = commit.read_file(path) if commit.file_exists(path) else None
        contents[path] = (befores.get(path), after)
    return contents


@dataclass(frozen=True)
class Selection:
    """`overrides`: the selected content of each file whose selection
    differs from the parent, for `selected_tree`. `notes`: likely mistakes
    worth telling the caller."""

    overrides: dict[str, bytes | None]
    notes: list[str]


def select_changes(repo: pyjj_bindings.ReadonlyRepo, commit: pyjj_bindings.Commit,
                   spec: Spec) -> Selection:
    contents = collect_file_contents_for_commit(repo, commit)
    unknown = sorted(set(spec.files) - set(contents))
    if unknown:
        changed = ", ".join(sorted(contents)) or "nothing"
        raise SpecError(f"{', '.join(unknown)}: not changed in this revision "
                         f"(paths are repo-relative); it changes {changed}")
    overrides: dict[str, bytes | None] = {}
    notes: list[str] = []
    for path, (before, after) in contents.items():
        selected = select_content(path, before, after, spec.files.get(path), spec.default)
        notes.extend(selected.notes)
        if selected.content != before:
            overrides[path] = selected.content
    return Selection(overrides, notes)


def parse_spec(text: str) -> Spec:
    """A spec from JSON or YAML text. Raises `SpecError` on a bad spec."""
    if not text.strip():
        raise SpecError("Spec is empty")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as json_error:
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as yaml_error:
            raise SpecError(
                f"Failed to parse spec as JSON ({json_error}) or YAML ({yaml_error})"
            ) from yaml_error
    if not isinstance(data, dict):
        raise SpecError("Spec must be a JSON object")
    try:
        return Spec.model_validate(data)
    except ValidationError as error:
        raise SpecError("bad spec:\n" + "\n".join(
            f"  {'.'.join(str(part) for part in issue['loc']) or 'spec'}: "
            f"{issue['msg'].removeprefix('Value error, ')}"
            for issue in error.errors())) from None


def load_spec_from_input(spec_str: str | None, spec_file: str | None) -> Spec:
    """A spec from a file, from stdin (`"-"`), or inline."""
    if spec_file:
        return parse_spec(Path(spec_file).read_text())
    if spec_str is None:
        raise SpecError("Spec is required")
    if spec_str == "-":
        return parse_spec(sys.stdin.read())
    return parse_spec(spec_str)


def selected_tree(tx: pyjj_bindings.Transaction, commit: pyjj_bindings.Commit,
                  selection: Selection) -> pyjj_bindings.MergedTree:
    """`commit`'s parents with only the selected changes made: what
    `CommitBuilder.set_tree` and `Transaction.squash_selected` take."""
    return tx.parent_tree(commit).overlaid(selection.overrides, like=commit)
