"""Config keys that change what a command does or prints, against jj."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from conftest import build_chain

if TYPE_CHECKING:
    from pathlib import Path

    from .parity_harness import RepoPair

LONG = ("a subject line that is far too long for the narrow terminal this test asks for, "
        "with  double spaces and a_word_that_no_forty_column_terminal_could_ever_hold")


def _same_but_operation_ids(pair: RepoPair, argv: list[str]) -> None:
    """The two repositories' operations have ids of their own."""
    told = []
    for side, out in zip(("cli", "py"), pair.outputs(argv), strict=True):
        for depth in range(12):
            out = out.replace(pair.op_id(side, depth)[:12], f"<operation {depth}>")
        told.append(out)
    assert told[1] == told[0]


def _advance(enabled: str, disabled: str = "[]") -> str:
    return (f"[experimental-advance-branches]\nenabled-branches = {enabled}\n"
            f"disabled-branches = {disabled}\n")


def _bookmarks(pair: RepoPair) -> None:
    """`main`, `topic` and `other` on `one`, with `two` at `@`."""
    build_chain(pair)
    pair.op(jj=["bookmark", "create", "topic", "other", "-r", 'subject("one")'])


@pytest.mark.parametrize("config", [
    _advance('["*"]'),
    _advance('["*"]', '["main"]'),
    _advance('["topic", "glob:oth*"]'),
    _advance("[]"),
], ids=["all", "all-but-main", "patterns", "off"])
@pytest.mark.parametrize("argv", [
    ["commit", "-m", "two"],
    ["new"],
    ["new", "--no-edit"],
    ["new", 'subject("one")', "@"],
    ["new", "-A", "@"],
    ["new", "-B", "@"],
], ids=" ".join)
def test_bookmarks_advance(pair: RepoPair, config: str, argv: list[str]) -> None:
    pair.add_config(config)
    _bookmarks(pair)
    pair.op(jj=argv)
    pair.assert_parity()


def test_a_conflicted_bookmark_advances_and_stays_conflicted(pair: RepoPair) -> None:
    pair.add_config(_advance('["*"]'))
    _bookmarks(pair)
    pair.op(jj=["bookmark", "set", "topic", "-r", 'subject("base")', "--allow-backwards"])
    for side, depth in (("cli", 1), ("py", 1)):
        assert pair.op_id(side, depth)
    pair.op(jj=["--at-op", pair.op_id("cli", 1), "bookmark", "set", "topic", "-r", "@"],
            py=["--at-op", pair.op_id("py", 1), "bookmark", "set", "topic", "-r", "@"])
    pair.op(jj=["commit", "-m", "two"])
    pair.assert_parity()


@pytest.mark.parametrize("argv", [
    ["new", "-m", "bad pattern"],
    ["commit", "-m", "bad pattern"],
], ids=" ".join)
def test_a_pattern_jj_refuses_stops_the_command(pair: RepoPair, argv: list[str]) -> None:
    build_chain(pair)
    pair.add_config(_advance('["nosuchkind:x"]'))
    pair.op(jj=argv, may_fail=True)
    pair.assert_parity()


@pytest.mark.parametrize("columns", [30, 41, 200])
@pytest.mark.parametrize("color", ["never", "always"])
@pytest.mark.parametrize("argv", [
    ["log", "-r", "all()", "-T", "builtin_log_compact"],
    ["log", "-r", "all()", "-T", "builtin_log_compact", "--summary"],
    ["log", "-r", "all()", "-T", "builtin_log_compact", "--no-graph"],
    ["evolog", "-T", "builtin_evolog_compact"],
    ["op", "diff"],
    ["op", "diff", "--no-graph", "--summary"],
], ids=" ".join)
def test_log_word_wrap(pair: RepoPair, monkeypatch: pytest.MonkeyPatch, argv: list[str],
                       columns: int, color: str) -> None:
    pair.add_config("[ui]\nlog-word-wrap = true")
    build_chain(pair)
    pair.op(jj=["new", 'subject("base")', "-m", LONG])
    pair.op(files={"wide.txt": "\N{CJK UNIFIED IDEOGRAPH-6F22}\n".encode()},
            jj=["describe", "-m", "\N{CJK UNIFIED IDEOGRAPH-6F22} " * 30])
    monkeypatch.setenv("COLUMNS", str(columns))
    _same_but_operation_ids(pair, ["--color", color, *argv])


@pytest.mark.parametrize("rules", [
    'commit_id = "ansi-color-81"\nchange_id = "#ff1525"',
    '"working_copy commit_id" = { underline = true, bg = "bright blue" }\nauthor = "default"',
    '"diff added" = { fg = "blue", italic = true, reverse = true, crossed-out = true }',
    'timestamp = { bold = false, dim = true }\n"node working_copy" = "red"',
])
def test_the_users_colours(pair: RepoPair, rules: str) -> None:
    pair.add_config(f"[colors]\n{rules}")
    build_chain(pair)
    pair.assert_output(["--color", "always", "log", "-r", "all()", "-T",
                        "builtin_log_compact", "--git"])


@pytest.mark.parametrize("rule", [
    'commit_id = "mauve"', "commit_id = 7", 'commit_id = { fg = "#12" }',
    'commit_id = "ansi-color-007"', 'commit_id = "ansi-color-256"'])
def test_a_colour_jj_refuses(pair: RepoPair, rule: str) -> None:
    build_chain(pair)
    pair.add_config(f"[colors]\n{rule}")
    pair.assert_output(["--color", "always", "log"], may_fail=True)


@pytest.mark.parametrize("argv", [
    ["log", "-r", "all()", "-T", "builtin_log_compact"],
    ["evolog", "-T", "builtin_evolog_compact"],
    ["show", 'subject("one")'],
    ["show", "@"],
], ids=" ".join)
def test_cryptographic_signatures(pair: RepoPair, signing_keys: list[Path],
                                  argv: list[str]) -> None:
    """`one` is signed by a key the allowed signers name, `two` by one
    they do not, and `@` not at all."""
    first, second = signing_keys
    allowed = pair.home / "allowed"
    allowed.write_text(f"tester@example.com {first.with_suffix('.pub').read_text()}")
    build_chain(pair)
    pair.op(jj=["sign", "-r", 'subject("one")'])
    pair.op(jj=["sign", "-r", 'subject("two")', "--key", str(second)])
    pair.op(jj=["new"])
    pair.add_config(f'[signing.backends.ssh]\nallowed-signers = "{allowed}"')
    pair.add_config("[ui]\nshow-cryptographic-signatures = true")
    _same_but_operation_ids(pair, ["--color", "always", *argv])


BASE = b"def f():\n" + b"".join(b"line %d\n" % n for n in range(12)) + b"last\n"


def _with(*edits: tuple[bytes, bytes]) -> bytes:
    text = BASE
    for old, new in edits:
        text = text.replace(old, new)
    return text


@pytest.mark.parametrize("color", ["never", "always"])
@pytest.mark.parametrize("argv", [
    ["diff", "-r", 'subject("merge")'],
    ["diff", "-r", 'subject("resolve")'],
    ["diff", "-r", 'subject("resolve")', "--context", "0"],
    ["diff", "-r", 'subject("resolve")', "-w"],
    ["diff", "--from", 'subject("one")', "--to", 'subject("merge")'],
    ["diff", "--from", 'subject("merge")', "--to", 'subject("wider")'],
    ["diff", "--from", 'subject("wider")', "--to", 'subject("merge")'],
], ids=" ".join)
def test_a_conflict_compares_by_pair(pair: RepoPair, argv: list[str], color: str) -> None:
    pair.add_config("[diff.color-words]\nconflict = \"pair\"")
    pair.init()
    pair.op(files={"f.py": BASE}, jj=["describe", "-m", "base"])
    for name in (b"one", b"two", b"three"):
        pair.op(jj=["new", 'subject("base")', "-m", name.decode()])
        pair.op(files={"f.py": _with((b"line 1\n", b"line 1 " + name + b"\n"),
                                     (b"line 8\n", b"line 8\nadded " + name + b"\n"))},
                jj=["status"])
    pair.op(jj=["new", 'subject("one")', 'subject("two")', "-m", "wider"])
    pair.op(jj=["new", 'subject("wider")', 'subject("three")', "-m", "merge"])
    pair.op(jj=["new", 'subject("wider")', "-m", "resolve"])
    pair.op(files={"f.py": _with((b"line 1\n", b"line 1 done\n"), (b"last", b"end"))},
            jj=["status"])
    pair.assert_output(["--color", color, *argv])
