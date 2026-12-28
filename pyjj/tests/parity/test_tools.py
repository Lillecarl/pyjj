"""External diff and merge tools, against jj: how the config names one,
what a tool is handed, and what comes back from it.

The commands' own scenarios are in `test_parity.py`. These hold what
every one of them gets from the port of jj's `merge_tools`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from .parity_harness import RepoPair


def _sh(name: str, key: str, script: str, *args: str, extra: str = "") -> str:
    """A `[merge-tools.<name>]` table that runs `script`, with `args` as
    its `$1`, `$2`, ..."""
    words = ", ".join(f"'''{word}'''" for word in ("-c", script, "tool", *args))
    return f"[merge-tools.{name}]\nprogram = \"sh\"\n{key} = [{words}]\n{extra}\n"


def _setting(key: str, value: str) -> str:
    """One dotted key, as a table of its own: a bare key would belong to
    whatever table the file ends in."""
    table, _, name = key.rpartition(".")
    return f"[{table}]\n{name} = {value}\n"


def _two_files(pair: RepoPair) -> None:
    pair.init()
    pair.op(files={"base.txt": b"base\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "work"])
    pair.op(files={"one.txt": b"one\n", "two.txt": b"two\n"}, jj=["status"])


def _conflict(pair: RepoPair) -> None:
    pair.init()
    pair.op(files={"f.txt": b"a\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "one"])
    pair.op(files={"f.txt": b"A1\n"}, jj=["status"])
    pair.op(jj=["new", 'subject("base")', "-m", "two"])
    pair.op(files={"f.txt": b"A2\n"}, jj=["status"])
    pair.op(jj=["new", 'subject("one")', 'subject("two")', "-m", "merge"])


ONLY_ONE = {"op": "keep", "paths": ["one.txt"]}


@pytest.mark.parametrize("argv", [
    pytest.param(["split", "-m", "first"],
                 marks=pytest.mark.covers("split", "-m")),
    pytest.param(["split", "-i", "-m", "first"],
                 marks=pytest.mark.covers("split", "-i")),
    pytest.param(["commit", "--interactive", "-m", "first"],
                 marks=pytest.mark.covers("commit", "--interactive")),
    pytest.param(["commit", "-i", "-m", "first"],
                 marks=pytest.mark.covers("commit", "-i")),
    pytest.param(["squash", "-i"], marks=pytest.mark.covers("squash", "-i")),
    pytest.param(["squash", "--interactive"],
                 marks=pytest.mark.covers("squash", "--interactive")),
    pytest.param(["split", "--interactive", "-m", "x"],
                 marks=pytest.mark.covers("split", "--interactive")),
    pytest.param(["absorb", "-i"], marks=pytest.mark.covers("absorb", "-i")),
    pytest.param(["absorb", "--interactive"],
                 marks=pytest.mark.covers("absorb", "--interactive")),
    ["diffedit"],
], ids=" ".join)
def test_the_configured_diff_editor_runs(pair: RepoPair, argv: list[str]) -> None:
    pair.add_config(_setting("ui.diff-editor", '"parity-diff"'))
    _two_files(pair)
    pair.op(jj=argv, diff_spec=ONLY_ONE)
    pair.assert_parity()


@pytest.mark.parametrize("flag", [
    pytest.param("-i", marks=pytest.mark.covers("restore", "-i")),
    pytest.param("--interactive", marks=pytest.mark.covers("restore", "--interactive")),
])
def test_restore_in_the_configured_editor(pair: RepoPair, flag: str) -> None:
    """The right side starts restored, so it holds none of the new files;
    the edit is to the one the parent has."""
    pair.add_config(_setting("ui.diff-editor", '"parity-diff"'))
    pair.init()
    pair.op(files={"a": b"a\n", "b": b"b\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "work"])
    pair.op(files={"a": b"a2\n", "b": b"b2\n"}, jj=["status"])
    pair.op(jj=["restore", flag], diff_spec={
        "op": "edit", "edits": [{"path": "b", "find": "b", "replace": "b3"}]})
    pair.assert_parity()


def test_a_diff_editor_given_as_a_command(pair: RepoPair) -> None:
    pair.add_config(_setting(
        "ui.diff-editor", "['sh', '-c', 'rm \"$1\"/two.txt', 'tool', '$right']"))
    _two_files(pair)
    pair.op(jj=["split", "-m", "first"])
    pair.assert_parity()


@pytest.mark.parametrize("argv", [
    ["split", "--tool", "parity-diff", "-m", "first", "one.txt"],
    ["commit", "--tool", "parity-diff", "-m", "first", "one.txt"],
    ["squash", "--tool", "parity-diff", "one.txt"],
    ["diffedit", "--tool", "parity-diff", "one.txt"],
    ["restore", "--from", "@-", "--tool", "parity-diff", "one.txt"],
    ["absorb", "--tool", "parity-diff", "one.txt"],
], ids=lambda argv: argv[0])
def test_paths_narrow_what_the_editor_shows(pair: RepoPair, argv: list[str]) -> None:
    _two_files(pair)
    pair.op(jj=argv, diff_spec={"op": "drop", "paths": ["base.txt"]})
    pair.assert_parity()


def test_an_editor_keeps_modes_and_symlinks(pair: RepoPair) -> None:
    pair.add_config(_sh("touch-up", "edit-args",
                        'rm "$1"/gone; echo more >> "$1"/run', "$right"))
    _two_files(pair)
    for root in (pair.cli_repo, pair.py_repo):
        (root / "run").write_text("#!/bin/sh\n")
        (root / "run").chmod(0o755)
        (root / "link").symlink_to("run")
        (root / "gone").write_text("gone\n")
    pair.op(jj=["split", "--tool", "touch-up", "-m", "first"])
    pair.assert_parity()


def test_an_editor_is_given_a_conflict_as_markers(pair: RepoPair) -> None:
    pair.add_config(_sh("settle", "edit-args", 'echo settled > "$1"/f.txt', "$right"))
    _conflict(pair)
    pair.op(files={"g.txt": b"g\n"}, jj=["status"])
    pair.op(jj=["diffedit", "--tool", "settle", "--from", 'subject("one")'])
    pair.assert_parity()


def test_an_editor_with_an_output_directory(pair: RepoPair) -> None:
    pair.add_config(_sh("panes", "edit-args",
                        'test -w "$1"/two.txt && exit 1; rm "$2"/two.txt',
                        "$right", "$output"))
    _two_files(pair)
    pair.op(jj=["split", "--tool", "panes", "-m", "first"])
    pair.assert_parity()


def test_an_editor_run_once_a_file(pair: RepoPair) -> None:
    pair.add_config(_sh("each", "edit-args", 'echo edited >> "$1"', "$right",
                        extra='edit-invocation-mode = "file-by-file"'))
    _two_files(pair)
    pair.op(jj=["diffedit", "--tool", "each"])
    pair.assert_parity()


@pytest.mark.parametrize("argv", [
    ["split", "-m", "first"], ["commit", "-m", "first"], ["squash"], ["diffedit"],
    ["restore", "--from", "@-"], ["absorb"],
], ids=lambda argv: argv[0])
@pytest.mark.parametrize("wanted", ["true", "false"])
def test_the_instructions_are_jjs(pair: RepoPair, argv: list[str], wanted: str) -> None:
    """The tool copies them into a file of the commit, so the two
    repositories differ where the words do."""
    pair.add_config(_setting("ui.diff-instructions", wanted))
    pair.add_config(_sh("read", "edit-args",
                        '{ cat "$1"/JJ-INSTRUCTIONS 2>/dev/null || echo none; } > "$1"/one.txt', "$right"))
    _two_files(pair)
    pair.op(jj=[*argv, "--tool", "read"])
    pair.assert_parity()


def test_a_tool_that_cannot_edit(pair: RepoPair) -> None:
    pair.add_config(_setting("merge-tools.viewer.edit-args", "[]"))
    _two_files(pair)
    assert pair.op(jj=["split", "--tool", "viewer", "-m", "x"], may_fail=True) == 1
    pair.assert_parity()


@pytest.mark.covers("squash", "--from")
@pytest.mark.parametrize("place", [["--into", 'subject("base")'],
                                   ["--insert-after", 'subject("base")'],
                                   ["--onto", 'subject("base")']], ids=lambda p: p[0])
def test_squash_from_several(pair: RepoPair, place: list[str]) -> None:
    pair.init()
    pair.op(files={"base.txt": b"base\n"}, jj=["describe", "-m", "base"])
    for name in ("one", "two", "three"):
        pair.op(jj=["new", "-m", name])
        pair.op(files={f"{name}.txt": name.encode()}, jj=["status"])
    pair.op(jj=["squash", "--from", 'subject("one") | subject("three")', *place,
                "-m", "together"])
    pair.assert_parity()


@pytest.mark.covers("squash", "--from", "--into", "--use-destination-message")
@pytest.mark.parametrize("sources", [
    ["--from", 'subject("one") | subject("two") | subject("three")'],
    ["--from", 'subject("one")', "--from", 'subject("three")'],
], ids=["one-revset", "repeated-flag"])
def test_squash_from_several_keeps_the_destination_message(
        pair: RepoPair, sources: list[str]) -> None:
    """Every source changes the same file, so the order they apply in shows."""
    pair.init()
    pair.op(files={"log.txt": b"base\n"}, jj=["describe", "-m", "base"])
    text = b"base\n"
    for name in ("one", "two", "three"):
        text += name.encode() + b"\n"
        pair.op(jj=["new", "-m", name])
        pair.op(files={"log.txt": text}, jj=["status"])
    pair.op(jj=["squash", *sources, "--into", 'subject("base")',
                "--use-destination-message"])
    pair.assert_parity()


def test_squash_from_nothing_changes_nothing(pair: RepoPair) -> None:
    _two_files(pair)
    pair.op(jj=["squash", "--from", "none()", "--into", "@"])
    pair.assert_parity()


# -- merge tools --------------------------------------------------------------


def test_the_configured_merge_editor_runs(pair: RepoPair) -> None:
    pair.add_config(_setting("ui.merge-editor", '"parity-merge"'))
    _conflict(pair)
    pair.op(jj=["resolve"], merge_spec={"op": "pick_left"})
    pair.assert_parity()


def test_a_merge_tool_that_leaves_conflicts(pair: RepoPair) -> None:
    """An exit code in `merge-conflict-exit-codes` says the output holds
    markers; without any, the tool failed."""
    markers = r"<<<<<<<\nA1\n|||||||\na\n=======\nA2\n>>>>>>>\n"
    pair.add_config(_sh("partial", "merge-args", f"printf '{markers}' > \"$1\"; exit 3",
                        "$output", extra="merge-conflict-exit-codes = [3]"))
    pair.add_config(_sh("lying", "merge-args", 'echo x > "$1"; exit 3', "$output",
                        extra="merge-conflict-exit-codes = [3]"))
    _conflict(pair)
    pair.op(jj=["resolve", "--tool", "partial"])
    pair.assert_parity()
    assert pair.op(jj=["resolve", "--tool", "lying"], may_fail=True) == 1
    pair.assert_parity()


def test_a_merge_tool_with_its_own_marker_style(pair: RepoPair) -> None:
    pair.add_config(_sh("styled", "merge-args", 'cp "$1" "$1".new; echo end >> "$1"', "$output",
                        extra='merge-tool-edits-conflict-markers = true\n'
                              'conflict-marker-style = "git"'))
    _conflict(pair)
    pair.op(jj=["resolve", "--tool", "styled"])
    pair.assert_parity()


def test_the_text_editor_as_a_merge_tool(pair: RepoPair) -> None:
    pair.add_config(_setting(
        "ui.editor", "['sh', '-c', 'echo by hand > \"$1\"', 'editor', '$path']"))
    _conflict(pair)
    pair.op(jj=["resolve", "--tool", ":editor"])
    pair.assert_parity()


def test_a_tool_that_cannot_merge(pair: RepoPair) -> None:
    _conflict(pair)
    assert pair.op(jj=["resolve", "--tool", "parity-diff"], may_fail=True) == 1
    pair.assert_parity()


# -- printing a diff ----------------------------------------------------------


@pytest.mark.parametrize(("key", "value"), [
    ("ui.diff-formatter", '":git"'),
    ("ui.diff-formatter", '":summary"'),
    ("ui.diff-formatter", '"parity-format"'),
    ("ui.diff-formatter", """['sh', '-c', 'ls "$1" "$2"', 'tool', '$left', '$right']"""),
    ("diff.git.context", "0"),
    ("diff.color-words.context", "0"),
    ("diff.git.show-path-prefix", "false"),
    ("diff.color-words.max-inline-alternation", "0"),
])
def test_the_diff_settings(pair: RepoPair, key: str, value: str) -> None:
    pair.add_config(_setting(key, value))
    pair.init()
    text = "".join(f"line {n}\n" for n in range(20))
    pair.op(files={"a.txt": text.encode()}, jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "work"])
    pair.op(files={"a.txt": text.replace("line 9\n", "nine is 9\n").encode()}, jj=["status"])
    for argv in (["diff"], ["diff", "--git"], ["diff", "--color=always"],
                 ["diff", "--context=1"], ["diff", "--stat"],
                 ["log", "-r", "@", "--no-graph", "-T", "builtin_log_compact", "-p"],
                 ["interdiff", "--from", "@-", "--to", "@"]):
        pair.assert_output(argv)


def test_a_diff_tool_run_once_a_file(pair: RepoPair) -> None:
    pair.add_config(_sh("each", "diff-args", 'echo "$1" "$2"; cat "$1" "$2"; exit 5',
                        "$left", "$right",
                        extra='diff-invocation-mode = "file-by-file"\n'
                              "diff-expected-exit-codes = [0, 5]"))
    _two_files(pair)
    pair.assert_output(["diff", "--tool", "each"])
