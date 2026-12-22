"""Conformance scenarios: the same argv through real jj and pyjj-cli
must produce bit-identical repositories (see parity_harness module docs).

Both sides get literally the same command line (the `py=` override exists
only for the asymmetric `git init` destination), so every flag and value
here must exist in pyjj-cli's parser with jj's semantics for the suite to
pass at all.

Revisions are addressed by description glob (`description(glob:"x*")`)
because change ids/commit ids cannot be written into scenarios by hand --
they are an *output* of these tests, not an input. The glob form absorbs
the trailing newline `jj -m` stores in every description.
"""

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

import re

import pytest

import cli_surface
from parity_harness import DRIVER, PIN_TIME, RepoPair, make_bare_remote

from pyjj_cli.commands.help import KEYWORDS

pytestmark = pytest.mark.skipif(
    shutil.which(os.environ.get("PYJJ_PARITY_JJ", "jj")) is None,
    reason="jj binary not available",
)


def rev(name: str) -> str:
    return f'description(glob:"{name}*")'


def chain(pair: RepoPair) -> None:
    """base <- one <- two, with base.txt/one.txt/two.txt and bookmark main
    on 'one' -- the shared prefix most scenarios start from.

    Restored from a copy built once per session rather than replayed;
    `conftest.build_chain` is the definition. Replaying costs ten CLI
    runs, and 164 tests start here.
    """
    template, step = pair.chain_template
    pair.load_template(template, step)


def test_init_only(pair: RepoPair) -> None:
    pair.init()
    pair.assert_parity()


def test_describe_and_commit_chain(pair: RepoPair) -> None:
    chain(pair)
    pair.assert_parity()


@pytest.mark.covers("squash", "-r", "--use-destination-message")
def test_squash_non_wc_commit(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["squash", "-r", rev("one"), "--use-destination-message"])
    pair.assert_parity()


def test_rebase_revision_onto_sibling(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["new", rev("base"), "-m", "side"])
    # Rebasing 'one' onto 'side' must graft its descendant 'two' onto
    # one's ORIGINAL parent (real -r treats the moved slot as abandoned),
    # leaving the same rewritten graph on both sides.
    pair.op(jj=["rebase", "-r", rev("one"), "-d", rev("side")])
    pair.assert_parity()


def test_abandon_middle_commit(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["abandon", rev("one")])
    pair.assert_parity()


@pytest.mark.covers("abandon", "-r")
def test_abandon_r_flag_names_revisions(pair: RepoPair) -> None:
    """`-r` is an alias of abandon's positional in jj, so both spellings
    abandon the same commit."""
    chain(pair)
    pair.op(jj=["abandon", "-r", rev("one")])
    pair.assert_parity()


def test_duplicate_commit(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["duplicate", rev("one")])
    pair.assert_parity()


def test_bookmark_move(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "set", "main", "-r", rev("two")])
    pair.assert_parity()


def test_edit_moves_working_copy(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["edit", rev("base")])
    pair.assert_parity()


@pytest.mark.covers("edit", "-r")
def test_edit_r_flag_checks_out_the_revision(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["edit", "-r", rev("base")])
    pair.assert_parity()


@pytest.mark.covers("commit", "-m")
def test_commit_describes_and_advances(pair: RepoPair) -> None:
    pair.init()
    pair.op(files={"a.txt": b"a\n"}, jj=["commit", "-m", "one"])
    pair.assert_parity()


def test_describe_multiple_revisions_shared_message(pair: RepoPair) -> None:
    chain(pair)
    pair.op(
        jj=["describe", "-r", rev("base"), "-r", rev("one"),
            "-m", "shared description"]
    )
    pair.assert_parity()


def test_describe_writes_a_revision_under_another_once(pair: RepoPair) -> None:
    """Each version of a commit is an entry in its evolution log."""
    chain(pair)
    pair.op(jj=["describe", rev("one"), rev("two"), "-m", "shared"])
    pair.assert_parity()
    cli, py = pair.outputs_asymmetric(
        ["evolog", "-r", "@-", "--no-graph", "-T", 'commit.commit_id().short(8) ++ "\\n"'],
        ["evolog", "-r", "@-", "--no-graph", "-T", "{{ commit_id_short }}"])
    assert cli == py


@pytest.mark.parametrize("message", ["one\n", "renamed\n"], ids=["same", "new"])
def test_describe_with_the_description_it_has(pair: RepoPair, message: str) -> None:
    chain(pair)
    pair.op(jj=["describe", rev("one"), "-m", message])
    pair.assert_parity()


@pytest.mark.parametrize("spec", [
    {"op": "drop_jj_comments"},
    {"op": "set_first_section", "value": "first edited\n"},
    {"op": "append", "value": "typed at the end\n"},
], ids=lambda spec: spec["op"])
@pytest.mark.parametrize("flags", [[], ["-m", "seed"]], ids=["bare", "message"])
def test_describe_edits_several_revisions_in_one_buffer(
        pair: RepoPair, flags: list[str], spec: dict[str, str]) -> None:
    chain(pair)
    pair.op(jj=["describe", rev("one"), rev("two"), *flags, *(["--editor"] if flags else [])],
            editor_spec=spec, any_exit=True)
    pair.assert_parity()


@pytest.mark.covers("describe", "--stdin")
def test_describe_stdin_description(pair: RepoPair) -> None:
    pair.init()
    pair.op(files={"a.txt": b"a\n"}, jj=["describe", "--stdin"], stdin="from stdin\n")
    pair.assert_parity()


@pytest.mark.covers("restore")
def test_restore_all_from_parent(pair: RepoPair) -> None:
    chain(pair)
    # The implicit snapshot absorbs the edit into @ first; the restore
    # then pulls @'s whole tree back to @-'s.
    pair.op(files={"two.txt": b"changed\n"}, jj=["restore"])
    pair.assert_parity()


def test_restore_single_path_between_revisions(pair: RepoPair) -> None:
    chain(pair)
    pair.op(
        jj=["restore", "--from", rev("base"), "--into", rev("two"), "one.txt"]
    )
    pair.assert_parity()


@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("split", "-m")
def test_split_paths_on_wc(pair: RepoPair) -> None:
    pair.init()
    pair.op(
        files={"base.txt": b"base\n", "one.txt": b"one\n"},
        jj=["describe", "-m", "base"],
    )
    pair.op(jj=["split", "base.txt", "-m", "first"])
    pair.assert_parity()


@pytest.mark.parametrize("parallel", [[], ["--parallel"]], ids=["chained", "parallel"])
def test_split_without_legacy_bookmarks_keeps_them_on_the_selected_half(
        pair: RepoPair, parallel: list[str]) -> None:
    pair.add_config("[split]\nlegacy-bookmark-behavior = false")
    pair.init()
    pair.op(files={"a.txt": b"a\n", "b.txt": b"b\n"}, jj=["describe", "-m", "both"])
    pair.op(jj=["bookmark", "create", "feat", "-r", "@"])
    pair.op(jj=["new", "-m", "child"])
    pair.op(jj=["split", "-r", "@-", *parallel, "a.txt", "-m", "sel"])
    pair.assert_parity()


def _subdir_changes(pair: RepoPair) -> None:
    """`@` changes two files in `sub/` and one at the top, on a base that
    already has all three, so a path argument from `sub/` has something
    to select, and `../top.txt` reaches back out."""
    pair.init()
    pair.op(files={"sub/a.txt": b"a\n", "sub/b.txt": b"b\n", "top.txt": b"t\n"},
            jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "change"])
    pair.op(files={"sub/a.txt": b"a2\n", "sub/b.txt": b"b2\n", "top.txt": b"t2\n"},
            jj=["status"])


@pytest.mark.parametrize("argv", [
    ["split", "a.txt", "../top.txt", "-m", "first"],
    ["squash", "--into", "@-", "a.txt"],
    ["restore", "b.txt"],
    ["commit", "a.txt", "-m", "first"],
    ["file", "chmod", "x", "a.txt"],
    ["file", "delete", "b.txt"],
    ["absorb", "a.txt"],
], ids=lambda argv: argv[0] if argv[0] != "file" else f"file-{argv[1]}")
def test_paths_resolve_from_the_working_directory(pair: RepoPair, argv) -> None:
    """jj reads a path argument relative to where it runs, not to the
    workspace root. From `sub/`, `a.txt` is `sub/a.txt`; read from the
    root, it names nothing, and the command changes nothing."""
    _subdir_changes(pair)
    pair.op(jj=argv, cwd="sub")
    pair.assert_parity()


def test_new_merge_two_parents(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["new", rev("base"), "-m", "side"])
    pair.op(jj=["new", rev("one"), rev("side"), "-m", "merge"])
    pair.assert_parity()


# -- operation-level commands ------------------------------------------------
#
# Both CLIs commit an identical operation structure per step: when the
# working copy is dirty, each emits its own "snapshot working copy"
# operation followed by the command's operation (verified against real
# jj 0.43's op log). Undoing across file-write boundaries is therefore
# fair game -- see the *_crossing scenarios below.


@pytest.mark.covers("undo")
def test_undo_bookmark_move(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "set", "main", "-r", rev("two")])
    pair.op(jj=["undo"])
    pair.assert_parity()


@pytest.mark.covers("redo")
@pytest.mark.covers("undo")
def test_undo_then_redo(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "set", "main", "-r", rev("two")])
    pair.op(jj=["undo"])
    pair.op(jj=["redo"])
    pair.assert_parity()


@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("undo")
def test_undo_describe(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["describe", "-m", "renamed"])
    pair.op(jj=["undo"])
    pair.assert_parity()


@pytest.mark.covers("bookmark create")
@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("undo")
def test_undo_twice(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "create", "extra"])
    pair.op(jj=["describe", "-m", "renamed"])
    pair.op(jj=["undo"])
    pair.op(jj=["undo"])
    pair.assert_parity()


@pytest.mark.covers("bookmark create")
@pytest.mark.covers("new", "-m")
def test_op_restore_skips_last_operation(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "create", "extra"])
    # Depth 1 = the state before the last logical operation: the new
    # empty commit disappears, the bookmark creation stays.
    pair.op(jj=["new", "-m", "transient"])
    pair.op_restore(1)
    pair.assert_parity()


@pytest.mark.covers("new", "-m")
def test_op_restore_across_wc_move(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["new", "-m", "later"])
    # Back two ops lands on the pre-chain-head working copy; both sides
    # must check the on-disk working copy back out to it.
    pair.op_restore(2)
    pair.assert_parity()


@pytest.mark.covers("operation restore", "--what")
def test_op_restore_what_repo_only(pair: RepoPair) -> None:
    """`--what repo` restores the repo view but keeps remote tracking.

    Operation ids differ per side, so each side names its own.
    """
    chain(pair)
    pair.op(jj=["bookmark", "create", "extra"])
    pair.op(
        jj=["op", "restore", "--what", "repo", pair.op_id("cli", 1)],
        py=["op", "restore", "--what", "repo", pair.op_id("py", 1)],
    )
    pair.assert_parity()


@pytest.mark.covers("operation restore")
def test_operation_restore_long_form(pair: RepoPair) -> None:
    """`operation restore` is `op restore` spelled out.

    The long form crashed with AttributeError: it names the argument
    `operation` while the handler read `operation_pos`.
    """
    chain(pair)
    pair.op(jj=["new", "-m", "later"])
    pair.op(
        jj=["operation", "restore", pair.op_id("cli", 1)],
        py=["operation", "restore", pair.op_id("py", 1)],
    )
    pair.assert_parity()


@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("undo")
def test_undo_across_file_write(pair: RepoPair) -> None:
    chain(pair)
    # The dirty-wc describe emits "snapshot working copy" then "describe
    # commit" on both sides; one undo removes only the describe.
    pair.op(files={"two.txt": b"changed\n"}, jj=["describe", "-m", "renamed"])
    pair.op(jj=["undo"])
    pair.assert_parity()


@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("undo")
def test_undo_twice_past_describe_onto_snapshot(pair: RepoPair) -> None:
    chain(pair)
    pair.op(files={"two.txt": b"changed\n"}, jj=["describe", "-m", "renamed"])
    pair.op(jj=["bookmark", "set", "main", "-r", rev("renamed")])
    pair.op(jj=["undo"])
    # The second undo removes the describe; the standalone snapshot op is
    # now head on both sides.
    pair.op(jj=["undo"])
    pair.assert_parity()


@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("undo")
def test_undo_three_times_through_snapshot_op(pair: RepoPair) -> None:
    chain(pair)
    pair.op(files={"two.txt": b"changed\n"}, jj=["describe", "-m", "renamed"])
    # The third undo removes the "snapshot working copy" operation itself,
    # reverting the absorbed tree change on both sides.
    pair.op(jj=["undo"])
    pair.op(jj=["undo"])
    pair.op(jj=["undo"])
    pair.assert_parity()


# -- conflicts ----------------------------------------------------------------


def conflict_pair(pair: RepoPair) -> None:
    """base <- one, two (siblings editing the same line); @ = merge with a
    2-sided conflict on f.txt."""
    pair.init()
    pair.op(files={"f.txt": b"line1\nline2\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "one"])
    pair.op(files={"f.txt": b"ONE\nline2\n"}, jj=["status"])
    pair.op(jj=["new", rev("base"), "-m", "two"])
    pair.op(files={"f.txt": b"TWO\nline2\n"}, jj=["status"])
    pair.op(
        jj=["new", rev("one"), rev("two"), "-m", "merge"]
    )


def test_new_merge_conflict(pair: RepoPair) -> None:
    conflict_pair(pair)
    # The extractor hashes `jj file show` output, which materializes the
    # conflicted path deterministically -- so byte parity here covers the
    # whole conflict object.
    pair.assert_parity()


def test_resolve_by_editing_working_copy(pair: RepoPair) -> None:
    conflict_pair(pair)
    # Writing marker-free text and letting any command's implicit snapshot
    # pick it up is how real jj resolves non-interactively too.
    for side in ("cli", "py"):
        pair.write_wc_file(side, "f.txt", b"RESOLVED\nline2\n")
    pair.op(jj=["status"])
    pair.assert_parity()


def test_partial_resolution_keeps_conflict(pair: RepoPair) -> None:
    conflict_pair(pair)
    # Marker text embeds repo-local change ids, so each side edits its own
    # copy: append a line inside one conflict side. Both sides must parse
    # their edited text back into an equivalent (still-conflicted) shape.
    for side in ("cli", "py"):
        text = pair.read_wc_file(side, "f.txt")
        assert b"<<<<<<<" in text
        pair.write_wc_file(side, "f.txt", text.replace(b"\nline2\n", b"\nline2 edited\n"))
    pair.op(jj=["status"])
    pair.assert_parity()


# -- resolve (3-way merge tool) ------------------------------------------------
#
# merge-tools.parity-merge / parity-write (scratch-HOME config, loaded by
# both sides) point at the scripted merge tool; PARITY_MERGE_SPEC arms it.
# This is real jj's own resolve protocol: $base/$left/$right/$output
# files per conflicted path; the output file's final content decides.


def multi_hunk_conflict(pair: RepoPair) -> None:
    """Like conflict_pair, but the two siblings change TWO separate lines,
    so the materialized conflict carries two distinct marker regions."""
    pair.init()
    pair.op(files={"f.txt": b"a\nm\nz\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "one"])
    pair.op(files={"f.txt": b"A1\nm\nZ1\n"}, jj=["status"])
    pair.op(jj=["new", rev("base"), "-m", "two"])
    pair.op(files={"f.txt": b"A2\nm\nZ2\n"}, jj=["status"])
    pair.op(jj=["new", rev("one"), rev("two"), "-m", "merge"])


@pytest.mark.covers("resolve", "-l")
def test_resolve_list_shows_conflicts(pair: RepoPair) -> None:
    conflict_pair(pair)
    pair.op(jj=["resolve", "-l"])
    # --list must not touch state at all.
    pair.assert_parity()
    # Each path carries jj's description, `f.txt    2-sided conflict`.
    assert "2-sided conflict" in pair.assert_output(["resolve", "-l"])


@pytest.mark.covers("resolve")
def test_resolve_no_conflicts_is_an_error(pair: RepoPair) -> None:
    chain(pair)
    rc = pair.op(jj=["resolve"], may_fail=True)
    # jj's cli_error, not a runtime failure.
    assert rc == 2
    pair.assert_parity()


@pytest.mark.covers("resolve", "--tool")
def test_resolve_partial_region_leaves_conflict(pair: RepoPair) -> None:
    multi_hunk_conflict(pair)
    # Resolving only the first region of a two-region conflict still
    # leaves the file conflicted (partial resolution).
    pair.op(
        jj=["resolve", "--tool", "parity-merge"],
        merge_spec={"op": "resolve_first_region", "text": "chosen-a"},
    )
    assert b"chosen-a" in (pair.cli_repo / "f.txt").read_bytes()
    assert b"<<<<<<<" in (pair.cli_repo / "f.txt").read_bytes()
    pair.assert_parity()


@pytest.mark.covers("resolve", "--tool")
def test_resolve_pick_left_resolves_fully(pair: RepoPair) -> None:
    multi_hunk_conflict(pair)
    # A whole-side pick collapses every region of both hunks at once.
    pair.op(
        jj=["resolve", "--tool", "parity-merge"],
        merge_spec={"op": "pick_left"},
    )
    pair.assert_parity()


@pytest.mark.covers("resolve", "--tool")
def test_resolve_verbatim_output_is_taken_as_is(pair: RepoPair) -> None:
    conflict_pair(pair)
    # parity-write runs without merge-tool-edits-conflict-markers: $output
    # starts empty and its final bytes become the resolved file verbatim.
    pair.op(
        jj=["resolve", "--tool", "parity-write"],
        merge_spec={"op": "pick_right"},
    )
    pair.assert_parity()


@pytest.mark.covers("resolve", "--tool")
def test_resolve_unchanged_output_fails_without_writing(pair: RepoPair) -> None:
    """Upstream's EmptyOrUnchanged on the first file: the command fails
    and records no operation."""
    conflict_pair(pair)
    pair.op(
        jj=["resolve", "--tool", "parity-merge"],
        merge_spec={"op": "unchanged"},
        may_fail=True,
    )
    pair.assert_parity()


@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("new", "-m")
@pytest.mark.covers("resolve", "--tool")
def test_resolve_specific_file_only(pair: RepoPair) -> None:
    """Two conflicted files; FILESETS restricts the tool run to one."""
    pair.init()
    pair.op(files={"f.txt": b"f0\n", "g.txt": b"g0\n"},
            jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "one"])
    pair.op(files={"f.txt": b"F1\n", "g.txt": b"G1\n"}, jj=["status"])
    pair.op(jj=["new", rev("base"), "-m", "two"])
    pair.op(files={"f.txt": b"F2\n", "g.txt": b"G2\n"}, jj=["status"])
    pair.op(jj=["new", rev("one"), rev("two"), "-m", "merge"])
    pair.op(jj=["resolve", "--tool", "parity-write", "g.txt"],
            merge_spec={"op": "pick_right"})
    # f.txt stays conflicted; only g.txt resolved.
    pair.assert_parity()


@pytest.mark.covers("resolve", "--tool")
def test_resolve_keeps_files_resolved_before_an_unchanged_one(
        pair: RepoPair) -> None:
    """EmptyOrUnchanged after the first file: the files resolved so far
    are committed, then the command fails."""
    pair.init()
    pair.op(files={"f.txt": b"f0\n", "g.txt": b"g0\n"},
            jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "one"])
    pair.op(files={"f.txt": b"F1\n", "g.txt": b"G1\n"}, jj=["status"])
    pair.op(jj=["new", rev("base"), "-m", "two"])
    pair.op(files={"f.txt": b"F2\n", "g.txt": b"G2\n"}, jj=["status"])
    pair.op(jj=["new", rev("one"), rev("two"), "-m", "merge"])
    pair.op(jj=["resolve", "--tool", "parity-merge"],
            merge_spec={"op": "by_path", "paths": {
                "f.txt": {"op": "pick_left"},
                "g.txt": {"op": "unchanged"},
            }},
            may_fail=True)
    pair.assert_parity()


# -- flag combinations --------------------------------------------------------


@pytest.mark.covers("bookmark create")
def test_bookmark_create_multiple_names(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "create", "alpha", "beta"])
    pair.assert_parity()


def test_abandon_two_revisions_at_once(pair: RepoPair) -> None:
    chain(pair)
    # Includes @ itself, so both sides must also produce a fresh empty
    # working-copy commit on top.
    pair.op(jj=["abandon", rev("one"), rev("two")])
    pair.assert_parity()


def test_duplicate_two_revisions_at_once(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["new", rev("base"), "-m", "side"])
    pair.op(jj=["duplicate", rev("one"), rev("side")])
    pair.assert_parity()


@pytest.mark.covers("squash", "-r", "-m")
def test_squash_with_explicit_message(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["squash", "-r", rev("one"), "-m", "explicit message"])
    pair.assert_parity()


def test_describe_ancestor_rebases_descendants(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["describe", "-r", rev("base"), "-m", "renamed base"])
    pair.assert_parity()


# -- editor-driven flows -------------------------------------------------------
#
# $EDITOR is the scripted parity-editor (see editor.py); a spec arms it
# per invocation. An unexpected editor launch without a spec fails loudly
# on both sides, so these scenarios can't silently skip the mechanism.


@pytest.mark.covers("describe")
def test_describe_via_editor(pair: RepoPair) -> None:
    pair.init()
    pair.op(
        files={"a.txt": b"a\n"},
        jj=["describe"],
        editor_spec={"op": "set", "value": "edited description\n"},
    )
    pair.assert_parity()


@pytest.mark.covers("describe")
def test_describe_editor_append_keeps_typed_text(pair: RepoPair) -> None:
    # Appending proves the buffer actually round-tripped through the
    # editor: whatever survives cleanup must be identical on both sides.
    pair.init()
    pair.op(
        files={"a.txt": b"a\n"},
        jj=["describe"],
        editor_spec={"op": "append", "value": "typed by the fake editor\n"},
    )
    pair.assert_parity()


@pytest.mark.covers("commit")
def test_commit_via_editor(pair: RepoPair) -> None:
    pair.init()
    pair.op(
        files={"a.txt": b"a\n"},
        jj=["commit"],
        editor_spec={"op": "set", "value": "committed via editor\n"},
    )
    pair.assert_parity()


@pytest.mark.covers("describe", "--editor")
def test_describe_editor_opens_over_an_explicit_message(pair: RepoPair) -> None:
    """`-m` normally means no editor. `--editor` opens one anyway (on
    the message text), and what it writes is what the commit keeps."""
    pair.init()
    pair.op(
        files={"a.txt": b"a\n"},
        jj=["describe", "-m", "explicit", "--editor"],
        editor_spec={"op": "set", "value": "edited over the message\n"},
    )
    pair.assert_parity()


def test_squash_combines_messages_via_editor(pair: RepoPair) -> None:
    chain(pair)
    # Both source ('one') and destination ('base') have descriptions, so
    # plain squash opens the combining editor; dropping its JJ: comment
    # lines keeps both descriptions in file order.
    pair.op(jj=["squash", "-r", rev("one")],
            editor_spec={"op": "drop_jj_comments"})
    pair.assert_parity()


def test_a_failed_combining_editor_names_the_ways_around_it(pair: RepoPair) -> None:
    """The combining editor fails as jj's does, and pyjj adds a hint
    naming the flags that squash without it (#62)."""
    chain(pair)
    pair.op(jj=["squash", "-r", rev("one")], may_fail=True,
            stderr_differs="pyjj's own hint, and the name of the file with the text")
    jj_err, py_err = pair.stderr
    assert "\nError: Failed to edit description\n" in jj_err, jj_err
    assert "\nError: Failed to edit description\n" in py_err, py_err
    assert "Pass `-m`, `--use-destination-message` or `--keep-emptied`" in py_err
    pair.assert_parity()


@pytest.mark.covers("squash", "--from", "--into")
def test_squash_partial_keeps_both_descriptions(pair: RepoPair) -> None:
    """A source that keeps changes is not abandoned, so jj combines no
    descriptions and opens no editor, though both sides have one: the
    destination keeps its own. No `editor_spec`, so an editor would fail
    the step."""
    chain(pair)
    pair.op(files={"moved.txt": b"moved\n", "kept.txt": b"kept\n"},
            jj=["describe", "-m", "source"])
    pair.op(jj=["squash", "--from", "@", "--into", "@-", "moved.txt"])
    pair.assert_parity()


@pytest.mark.covers("squash", "--keep-emptied")
def test_squash_keep_emptied_opens_no_combining_editor(pair: RepoPair) -> None:
    """`--keep-emptied` leaves the source in place, so it too gives no
    description to combine."""
    chain(pair)
    pair.op(files={"moved.txt": b"moved\n"}, jj=["describe", "-m", "source"])
    pair.op(jj=["squash", "--keep-emptied"])
    pair.assert_parity()


@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("split")
def test_split_first_half_message_via_editor(pair: RepoPair) -> None:
    """No `-m` opens the editor for the first half's message; what it
    writes there is what the first half keeps (the remainder keeps the
    revision's description).

    Since jj 0.46 that is one session with a `JJ: describe` section
    per half, so the spec replaces the first section's body rather
    than the whole buffer.
    """
    pair.init()
    pair.op(
        files={"base.txt": b"base\n", "one.txt": b"one\n"},
        jj=["describe", "-m", "base"],
    )
    pair.op(jj=["split", "base.txt"],
            editor_spec={"op": "set_first_section",
                         "value": "split-off message\n"})
    pair.assert_parity()


# -- diff-editor flows ---------------------------------------------------------
#
# merge-tools.parity-diff (scratch-HOME config, loaded by both sides)
# points at the scripted dir-based diff tool; PARITY_DIFF_SPEC arms it.
# This is real jj's own protocol: $left/$right directories holding the
# changed paths, result = a snapshot of the right directory.


def two_file_change(pair: RepoPair) -> None:
    """base <- work, where 'work' adds one.txt AND two.txt in one commit."""
    pair.init()
    pair.op(files={"base.txt": b"base\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "work"])
    pair.op(files={"one.txt": b"one\n", "two.txt": b"two\n"}, jj=["status"])


def test_split_of_an_empty_commit_needs_no_diff_editor(pair: RepoPair) -> None:
    """An empty diff runs no editor; the commit splits into two empty
    commits, as jj does."""
    chain(pair)
    pair.op(jj=["new", "-m", "empty"])
    pair.op(jj=["split", "-m", "x"],
            stderr_differs="pyjj has no built-in diff editor to announce as the default")
    pair.assert_parity()


def test_split_where_the_tool_selects_nothing_still_splits(pair: RepoPair) -> None:
    two_file_change(pair)
    pair.op(
        jj=["split", "--tool", "parity-diff", "-m", "first"],
        diff_spec={"op": "keep", "paths": []},
    )
    pair.assert_parity()


@pytest.mark.covers("split", "--tool", "-m")
def test_split_via_diff_tool_selects_whole_files(pair: RepoPair) -> None:
    two_file_change(pair)
    pair.op(
        jj=["split", "--tool", "parity-diff", "-m", "first"],
        diff_spec={"op": "keep", "paths": ["one.txt"]},
    )
    pair.assert_parity()


@pytest.mark.covers("split", "--tool", "-m")
def test_split_diff_tool_partial_edit_is_verbatim(pair: RepoPair) -> None:
    two_file_change(pair)
    # Editing a single line inside the right directory selects that file
    # with the EDITED bytes -- fidelity beyond whole-file selection.
    pair.op(
        jj=["split", "--tool", "parity-diff", "-m", "first"],
        diff_spec={"op": "edit",
                   "edits": [{"path": "one.txt",
                              "find": "one", "replace": "one-edited"}]},
    )
    pair.assert_parity()


@pytest.mark.covers("split", "--tool", "-m")
def test_split_diff_tool_dropped_file_stays_in_remainder(pair: RepoPair) -> None:
    two_file_change(pair)
    pair.op(
        jj=["split", "--tool", "parity-diff", "-m", "first"],
        diff_spec={"op": "drop", "paths": ["two.txt"]},
    )
    pair.assert_parity()


@pytest.mark.covers("diffedit", "--tool")
def test_diffedit_rewrites_destination(pair: RepoPair) -> None:
    chain(pair)
    pair.op(
        jj=["diffedit", "--tool", "parity-diff"],
        diff_spec={"op": "edit",
                   "edits": [{"path": "two.txt",
                              "find": "two", "replace": "TWO-edited"}]},
    )
    pair.assert_parity()


# -- absorb -------------------------------------------------------------------

@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("new")
def test_absorb_moves_change_into_parent(pair: RepoPair) -> None:
    pair.init()
    pair.op(files={"a.txt": b"line1\nline2\nline3\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new"])
    pair.op(files={"a.txt": b"line1\nLINE2-MODIFIED\nline3\n"}, jj=["status"])
    pair.op(jj=["absorb", "--from", "@", "--into", rev("base")])
    pair.assert_parity()


@pytest.mark.covers("absorb")
@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("new")
def test_absorb_default_mutable_destination(pair: RepoPair) -> None:
    pair.init()
    pair.op(files={"a.txt": b"line1\nline2\nline3\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new"])
    pair.op(files={"a.txt": b"line1\nLINE2-MODIFIED\nline3\n"}, jj=["status"])
    pair.op(jj=["absorb"])
    pair.assert_parity()


@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("new")
def test_absorb_with_path_filter(pair: RepoPair) -> None:
    pair.init()
    pair.op(files={"a.txt": b"a1\n", "b.txt": b"b1\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new"])
    pair.op(files={"a.txt": b"a1-changed\n", "b.txt": b"b1-changed\n"}, jj=["status"])
    pair.op(jj=["absorb", "--into", rev("base"), "a.txt"])
    pair.assert_parity()


@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("new", "-m")
def test_absorb_keeps_described_source(pair: RepoPair) -> None:
    pair.init()
    pair.op(files={"a.txt": b"line1\nline2\nline3\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "keep me"])
    pair.op(files={"a.txt": b"line1\nLINE2-MODIFIED\nline3\n"}, jj=["status"])
    pair.op(jj=["absorb", "--into", rev("base")])
    pair.assert_parity()


def _absorb_two_files(pair: RepoPair) -> None:
    pair.init()
    pair.op(files={"a.txt": b"a1\na2\n", "b.txt": b"b1\nb2\n"},
            jj=["describe", "-m", "base"])
    pair.op(jj=["new"])
    pair.op(files={"a.txt": b"a1\nA2\n", "b.txt": b"b1\nB2\n"},
            jj=["status"])


@pytest.mark.covers("absorb", "--tool")
def test_absorb_tool_absorbs_only_the_selection(pair: RepoPair) -> None:
    """What the diff editor leaves on the right is all that absorbs;
    `b.txt` stays in the source."""
    _absorb_two_files(pair)
    pair.op(jj=["absorb", "--tool", "parity-diff"],
            diff_spec={"op": "keep", "paths": ["a.txt"]})
    pair.assert_parity()


@pytest.mark.covers("absorb", "--tool")
def test_absorb_tool_with_nothing_selected_fails(pair: RepoPair) -> None:
    _absorb_two_files(pair)
    # An emptied $right selects deletions; only $right == $left is none.
    revert = [{"path": "a.txt", "find": "A2", "replace": "a2"},
              {"path": "b.txt", "find": "B2", "replace": "b2"}]
    assert pair.op(jj=["absorb", "--tool", "parity-diff"],
                   diff_spec={"op": "edit", "edits": revert},
                   may_fail=True) != 0
    pair.assert_parity()


# -- fix ----------------------------------------------------------------------

def _add_fix_tool(pair: RepoPair) -> None:
    """Inject a trivial fix tool (tr a-z A-Z) into the pair's scratch config."""
    config_path = pair.home / ".config" / "jj" / "config.toml"
    with open(config_path, "a") as f:
        f.write('\n[fix.tools.trivial]\ncommand = ["tr", "a-z", "A-Z"]\npatterns = ["glob:\'**/*.txt\'"]\n')


_RANGE_TOOL_SCRIPT = (
    "import sys\n"
    "ranges = []\n"
    "for a in sys.argv[1:]:\n"
    " if a.startswith('--lines='):\n"
    "  f, l = a[8:].split('-')\n"
    "  ranges.append((int(f), int(l)))\n"
    "lines = sys.stdin.read().splitlines(keepends=True)\n"
    "out = []\n"
    "for i, ln in enumerate(lines, 1):\n"
    " if any(f <= i <= l for f, l in ranges):\n"
    "  out.append(ln.upper())\n"
    " else:\n"
    "  out.append(ln)\n"
    "sys.stdout.write(''.join(out))\n"
)


def _add_line_range_fix_tool(pair: RepoPair) -> None:
    """A fix tool that uppercases only the lines its `--lines=N-M`
    arguments name -- the shape a clang-format-style `line-range-arg`
    tool has. Both sides run the same interpreter, so `sys.executable`
    is a valid tool path on each."""
    config_path = pair.home / ".config" / "jj" / "config.toml"
    with open(config_path, "a") as f:
        f.write(
            "\n[fix.tools.ranges]\n"
            f"command = [{json.dumps(sys.executable)}, \"-c\", "
            f"{json.dumps(_RANGE_TOOL_SCRIPT)}]\n"
            "patterns = [\"glob:'**/*.txt'\"]\n"
            "line-range-arg = \"--lines=$first-$last\"\n"
        )


@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("fix")
@pytest.mark.covers("new")
def test_fix_basic(pair: RepoPair) -> None:
    _add_fix_tool(pair)
    pair.init()
    pair.op(files={"a.txt": b"hello\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new"])
    pair.op(files={"a.txt": b"hello world\n"}, jj=["status"])
    pair.op(jj=["fix"])
    pair.assert_parity()


@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("fix")
@pytest.mark.covers("new")
def test_fix_with_path_filter(pair: RepoPair) -> None:
    _add_fix_tool(pair)
    pair.init()
    pair.op(files={"a.txt": b"a\n", "b.txt": b"b\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new"])
    pair.op(files={"a.txt": b"a changed\n", "b.txt": b"b changed\n"}, jj=["status"])
    pair.op(jj=["fix", "a.txt"])
    pair.assert_parity()


@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("new", "-m")
def test_fix_with_source_filter(pair: RepoPair) -> None:
    _add_fix_tool(pair)
    pair.init()
    pair.op(files={"a.txt": b"hello\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "child"])
    pair.op(files={"a.txt": b"hello world\n"}, jj=["status"])
    pair.op(jj=["fix", "-s", rev("base")])
    pair.assert_parity()


@pytest.mark.parametrize("flag", ["-r", "--revision", "--revisions"])
def test_fix_refuses_a_revision_flag(pair: RepoPair, flag) -> None:
    """jj 0.48 accepts `-r` only to refuse it and point at `-s`."""
    _add_fix_tool(pair)
    chain(pair)
    pair.assert_output(["fix", flag, "@"], may_fail=True)
    pair.assert_parity()


@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("new")
def test_fix_propagates_to_descendant(pair: RepoPair) -> None:
    _add_fix_tool(pair)
    pair.init()
    pair.op(files={"a.txt": b"a\n", "b.txt": b"b\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new"])
    pair.op(files={"b.txt": b"b changed\n"}, jj=["status"])
    pair.op(jj=["describe", "-m", "child"])
    # Fixing base's a.txt should propagate to child even though child didn't touch a.txt
    pair.op(jj=["fix", "-s", rev("base")])
    pair.assert_parity()


@pytest.mark.covers("fix", "-a", "--all-lines")
def test_fix_all_lines_formats_beyond_the_changed_lines(
    pair: RepoPair,
) -> None:
    """A range-aware tool only sees the changed lines by default. The
    child touches line 2 alone, so plain `fix -s` leaves lines 1 and 3
    lowercase; `-a` hands the tool the whole file and everything goes
    uppercase. The two modes must agree with jj each way."""
    _add_line_range_fix_tool(pair)
    pair.init()
    pair.op(files={"a.txt": b"aaa\nbbb\nccc\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "child"])
    pair.op(files={"a.txt": b"aaa\nBBB\nccc\n"}, jj=["status"])
    pair.op(jj=["fix", "-s", rev("child"), "-a"])
    pair.assert_parity()
    assert pair.read_wc_file("cli", "a.txt") == b"AAA\nBBB\nCCC\n"
    assert pair.read_wc_file("py", "a.txt") == b"AAA\nBBB\nCCC\n"


def _fix_config(pair: RepoPair, toml: str) -> None:
    with open(pair.home / ".config" / "jj" / "config.toml", "a") as f:
        f.write("\n" + toml)


def _fix_one_change(pair: RepoPair, files: dict[str, bytes]) -> None:
    pair.init()
    pair.op(files={"a.txt": b"hello\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new"])
    pair.op(files=files, jj=["status"])


def test_fix_without_tools_fails_and_writes_nothing(pair: RepoPair) -> None:
    _fix_one_change(pair, {"a.txt": b"hello world\n"})
    assert pair.op(jj=["fix"], may_fail=True) != 0
    pair.assert_parity()


def test_fix_skips_a_failing_tool_and_runs_the_next(pair: RepoPair) -> None:
    _fix_config(pair, '[fix.tools.a]\ncommand = ["false"]\npatterns = ["a.txt"]\n'
                      '[fix.tools.b]\ncommand = ["tr", "a-z", "A-Z"]\npatterns = ["a.txt"]\n')
    _fix_one_change(pair, {"a.txt": b"hello world\n"})
    pair.op(jj=["fix"])
    pair.assert_parity()
    assert pair.read_wc_file("py", "a.txt") == b"HELLO WORLD\n"


def test_fix_patterns_are_filesets(pair: RepoPair) -> None:
    """A bare directory is a prefix, as on the command line."""
    _fix_config(pair, '[fix.tools.up]\ncommand = ["tr", "a-z", "A-Z"]\npatterns = ["sub"]\n')
    _fix_one_change(pair, {"a.txt": b"hello world\n", "sub/b.txt": b"bee\n"})
    pair.op(jj=["fix"])
    pair.assert_parity()
    assert pair.read_wc_file("py", "sub/b.txt") == b"BEE\n"


def test_fix_takes_a_command_string_and_leaves_empty_files_alone(pair: RepoPair) -> None:
    _fix_config(pair, '[fix.tools.x]\ncommand = "sed s/^/x/"\npatterns = ["glob:*.txt"]\n')
    _fix_one_change(pair, {"a.txt": b"hello world\n", "e.txt": b""})
    pair.op(jj=["fix"])
    pair.assert_parity()
    assert pair.read_wc_file("py", "e.txt") == b""


@pytest.mark.covers("fix")
def test_fix_line_range_args_is_a_list(pair: RepoPair) -> None:
    _fix_config(pair, "[fix.tools.ranges]\n"
                      f"command = [{json.dumps(sys.executable)}, \"-c\", "
                      f"{json.dumps(_RANGE_TOOL_SCRIPT)}]\n"
                      "patterns = [\"glob:'**/*.txt'\"]\n"
                      "line-range-args = [\"--lines=$first-$last\"]\n")
    pair.init()
    pair.op(files={"a.txt": b"aaa\nbbb\nccc\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "child"])
    pair.op(files={"a.txt": b"aaa\nbbb!\nccc\n"}, jj=["status"])
    pair.op(jj=["fix", "-s", rev("child")])
    pair.assert_parity()
    assert pair.read_wc_file("py", "a.txt") == b"aaa\nBBB!\nccc\n"


@pytest.mark.covers("fix")
def test_fix_default_formats_only_changed_lines(pair: RepoPair) -> None:
    """The same setup without `-a`: the tool only ever sees line 2,
    which is already uppercase, so the child is untouched."""
    _add_line_range_fix_tool(pair)
    pair.init()
    pair.op(files={"a.txt": b"aaa\nbbb\nccc\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "child"])
    pair.op(files={"a.txt": b"aaa\nBBB\nccc\n"}, jj=["status"])
    pair.op(jj=["fix", "-s", rev("child")])
    pair.assert_parity()
    assert pair.read_wc_file("cli", "a.txt") == b"aaa\nBBB\nccc\n"
    assert pair.read_wc_file("py", "a.txt") == b"aaa\nBBB\nccc\n"


# -- revert -------------------------------------------------------------------

@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("new", "-m")
@pytest.mark.covers("revert", "-r", "--onto")
def test_revert_single_onto_parent(pair: RepoPair) -> None:
    pair.init()
    pair.op(files={"file.txt": b"hello\n"}, jj=["describe", "-m", "A"])
    pair.op(jj=["new", "-m", "B"])
    pair.op(files={"file.txt": b"hello\nworld\n"}, jj=["status"])
    pair.op(jj=["revert", "-r", rev("B"), "--onto", rev("A")])
    pair.assert_parity()


@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("new", "-m")
def test_revert_onto_self(pair: RepoPair) -> None:
    pair.init()
    pair.op(files={"file.txt": b"hello\n"}, jj=["describe", "-m", "A"])
    pair.op(jj=["new", "-m", "B"])
    pair.op(files={"file.txt": b"hello\nworld\n"}, jj=["status"])
    pair.op(jj=["revert", "-r", rev("B"), "--onto", rev("B")])
    pair.assert_parity()


@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("new", "-m")
@pytest.mark.covers("revert", "-r", "--onto")
def test_revert_multiple_in_reverse_topological(pair: RepoPair) -> None:
    pair.init()
    pair.op(files={"file.txt": b"a\n"}, jj=["describe", "-m", "A"])
    pair.op(jj=["new", "-m", "B"])
    pair.op(files={"file.txt": b"a\nb\n"}, jj=["status"])
    pair.op(jj=["new", "-m", "C"])
    pair.op(files={"file.txt": b"a\nb\nc\n"}, jj=["status"])
    # Revert B and C onto A (B is parent of C, so C should be reverted first)
    pair.op(jj=["revert", "-r", rev("B"), "-r", rev("C"), "--onto", rev("A")])
    pair.assert_parity()


@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("new", "-m")
@pytest.mark.covers("revert", "-r", "--insert-after")
def test_revert_insert_after(pair: RepoPair) -> None:
    pair.init()
    pair.op(files={"file.txt": b"hello\n"}, jj=["describe", "-m", "A"])
    pair.op(jj=["new", "-m", "B"])
    pair.op(files={"file.txt": b"hello\nworld\n"}, jj=["status"])
    pair.op(jj=["new", "-m", "C"])
    pair.op(files={"file.txt": b"hello\nworld\nmore\n"}, jj=["status"])
    # Revert B insert-after A (A's child C should be rebased onto the revert)
    pair.op(jj=["revert", "-r", rev("B"), "--insert-after", rev("A")])
    pair.assert_parity()


# -- git ----------------------------------------------------------------------

# The helper lives in the harness now, so the corpus fixtures can build
# a remote too. Read-only listings that mention one need a repository
# that has one, and no catalogue entry conjures it.
_make_bare_remote = make_bare_remote


def _clone_both(pair: RepoPair, *argv: str) -> None:
    """`git clone` with `argv` into each side's `clone`, compared by
    state. The pair's own repositories are only where it runs from."""
    pair.init()
    dests = [repo.with_name("clone") for repo in (pair.cli_repo, pair.py_repo)]
    pair.op(jj=["git", "clone", *argv, str(dests[0])],
            py=["git", "clone", *argv, str(dests[1])])
    cli, py = map(pair._extract_repo, dests)
    assert cli == py
    assert (dests[0] / "file.txt").exists() == (dests[1] / "file.txt").exists()


@pytest.mark.parametrize("flags", [
    [],
    ["--no-colocate"],
    ["--remote", "upstream"],
    ["-b", "main"],
    ["-b", "main", "-b", "absent"],
    ["-b", "absent"],
], ids=" ".join)
def test_git_clone(pair: RepoPair, tmp_path_factory: pytest.TempPathFactory,
                   flags: list[str]) -> None:
    remote = _make_bare_remote(tmp_path_factory.mktemp("remote"))
    _clone_both(pair, *flags, str(remote))


@pytest.mark.parametrize("config", [
    "[git]\ntrack-default-bookmark-on-clone = false",
    '[remotes.origin]\nfetch-bookmarks = "none*"',
], ids=["untracked-default", "fetch-bookmarks"])
def test_git_clone_follows_its_settings(pair: RepoPair, tmp_path_factory: pytest.TempPathFactory,
                                        config: str) -> None:
    pair.add_config(config)
    remote = _make_bare_remote(tmp_path_factory.mktemp("remote"))
    _clone_both(pair, str(remote))


def test_git_clone_reads_a_relative_source_from_here(pair: RepoPair) -> None:
    """Git would read it relative to the new repository."""
    _make_bare_remote(pair.root)
    _clone_both(pair, "../../remote.git")



@pytest.mark.covers("git fetch")
def test_git_fetch(pair: RepoPair) -> None:
    base = Path(tempfile.mkdtemp())
    try:
        remote = _make_bare_remote(base)
        pair.init()
        pair.op(jj=["git", "remote", "add", "origin", str(remote)])
        pair.op(jj=["git", "fetch"])
        pair.assert_parity()
    finally:
        import shutil
        shutil.rmtree(str(base), ignore_errors=True)


GIT_FETCH_TAG_ARGV = [["--tag", "v*"], ["-t", "v*"]]


@pytest.mark.covers("git fetch", "--tag", "-t")
@pytest.mark.parametrize("argv", GIT_FETCH_TAG_ARGV,
                         ids=lambda a: a[0].lstrip("-"))
def test_git_fetch_tag_spellings(pair: RepoPair, deep_remote, argv) -> None:
    """`--tag`/`-t` fetches only the tags it names: the branches stay
    home, and the tag tracks nothing by itself."""
    pair.init()
    pair.op(jj=["git", "remote", "add", "origin", str(deep_remote)])
    pair.op(jj=["git", "fetch", *argv])
    pair.assert_parity()


@pytest.mark.covers("bookmark create")
@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("git fetch")
@pytest.mark.covers("git push", "--remote", "-b")
def test_git_push(pair: RepoPair) -> None:
    base = Path(tempfile.mkdtemp())
    try:
        remote = _make_bare_remote(base)
        pair.init()
        pair.op(jj=["git", "remote", "add", "origin", str(remote)])
        pair.op(jj=["git", "fetch"])
        pair.op(files={"new.txt": b"new\n"}, jj=["describe", "-m", "new"])
        pair.op(jj=["bookmark", "create", "mybranch"])
        pair.op(jj=["git", "push", "--remote", "origin", "-b", "mybranch"])
        pair.assert_parity()
    finally:
        import shutil
        shutil.rmtree(str(base), ignore_errors=True)


@pytest.mark.covers("git remote add")
@pytest.mark.covers("git remote remove")
def test_git_remote_add_list_remove(pair: RepoPair) -> None:
    pair.init()
    pair.op(jj=["git", "remote", "add", "origin", "https://example.com/repo.git"])
    pair.op(jj=["git", "remote", "add", "upstream", "https://example.com/upstream.git"])
    pair.op(jj=["git", "remote", "list"])
    pair.op(jj=["git", "remote", "remove", "upstream"])
    pair.assert_parity()


@pytest.mark.covers("git init", "--object-hash")
def test_git_init_object_hash_sha256(pair: RepoPair) -> None:
    """`--object-hash sha256` creates a SHA-256 git repo on both sides;
    the empty repositories compare equal."""
    cli_ws = pair.cli_repo.with_name("ws")
    py_ws = pair.py_repo.with_name("ws")
    pair.op(
        jj=["git", "init", "--object-hash", "sha256", str(cli_ws)],
        py=["git", "init", "--object-hash", "sha256", str(py_ws)],
    )
    cli_state = pair._extract_repo(cli_ws)
    py_state = pair._extract_repo(py_ws)
    assert cli_state == py_state


@pytest.mark.covers("git init", "--git-repo")
def test_git_init_external_backing_repo(pair: RepoPair) -> None:
    """`--git-repo` backs the new workspace with an existing git repo,
    importing its branches -- the only `git init` form that reads
    history instead of starting empty."""
    base = Path(tempfile.mkdtemp())
    try:
        remote = _make_bare_remote(base)
        cli_ws = pair.cli_repo.with_name("ws")
        py_ws = pair.py_repo.with_name("ws")
        pair.op(
            jj=["git", "init", "--git-repo", str(remote), str(cli_ws)],
            py=["git", "init", "--git-repo", str(remote), str(py_ws)],
        )
        cli_state = pair._extract_repo(cli_ws)
        py_state = pair._extract_repo(py_ws)
        assert cli_state == py_state
        # Anti-vacuity: the import really landed (not two equally
        # empty repos agreeing with each other).
        assert any(
            "main" in commit["bookmarks"]
            for commit in cli_state["commits"].values()
        ), cli_state
    finally:
        import shutil
        shutil.rmtree(str(base), ignore_errors=True)


def _clone_pair(pair: RepoPair, base: Path) -> tuple[Path, Path]:
    """The same git clone on each side: identical commit ids, an
    `origin/HEAD`, and `main` checked out."""
    remote = _make_bare_remote(base)
    sides = (pair.cli_repo.with_name("ws"), pair.py_repo.with_name("ws"))
    for side in sides:
        subprocess.run(["git", "clone", "-q", str(remote), str(side)],
                       check=True, capture_output=True)
    return sides


@pytest.mark.parametrize("flags", [["--colocate"], []], ids=["colocate", "default"])
def test_git_init_colocates_an_existing_git_repo(pair: RepoPair, flags: list[str]) -> None:
    """With colocation on, an existing `.git` at the destination backs
    the new repo: its refs are imported, `@` sits on its HEAD, and
    `trunk()` follows `origin/HEAD`."""
    base = Path(tempfile.mkdtemp())
    try:
        cli_ws, py_ws = _clone_pair(pair, base)
        pair.op(jj=["git", "init", *flags, str(cli_ws)],
                py=["git", "init", *flags, str(py_ws)])
        cli_state = pair._extract_repo(cli_ws)
        py_state = pair._extract_repo(py_ws)
        assert cli_state == py_state
        assert any("main" in commit["bookmarks"]
                   for commit in cli_state["commits"].values()), cli_state
        assert _git_config(py_ws, "--get", "core.bare") == "false"
        assert (py_ws / "file.txt").read_text() == "hello\n"
    finally:
        import shutil
        shutil.rmtree(str(base), ignore_errors=True)


def test_git_init_no_colocate_refuses_an_existing_git_repo(pair: RepoPair) -> None:
    base = Path(tempfile.mkdtemp())
    try:
        cli_ws, py_ws = _clone_pair(pair, base)
        rc = pair.op(jj=["git", "init", "--no-colocate", str(cli_ws)],
                     py=["git", "init", "--no-colocate", str(py_ws)], may_fail=True)
        assert rc == 1
        assert not (py_ws / ".jj").exists()
    finally:
        import shutil
        shutil.rmtree(str(base), ignore_errors=True)


def _git_out(repo: Path, *args: str) -> str:
    """What read-only `git` prints in a colocated repo."""
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=False).stdout.strip()


def _git_config(repo: Path, *args: str) -> str:
    """One `git config` value from a colocated repo's own git dir."""
    return _git_out(repo, "config", *args)


def _repo_config(repo: Path, home: Path) -> dict[str, object]:
    config_id = (repo / ".jj" / "repo" / "config-id").read_text().strip()
    path = home / ".config" / "jj" / "repos" / config_id / "config.toml"
    return tomllib.loads(path.read_text())


@pytest.mark.parametrize("argv", [
    ["rename", "origin", "elsewhere"],
    ["remove", "origin"],
], ids=" ".join)
def test_git_remote_settings_follow_the_remote(
        pair: RepoPair, tmp_path_factory: pytest.TempPathFactory, argv: list[str]) -> None:
    """`trunk()` and `remotes.<name>` in the repo config name the remote,
    so a rename moves them and a removal drops them."""
    remote = _make_bare_remote(tmp_path_factory.mktemp("remote"))
    pair.init()
    dests = [repo.with_name("clone") for repo in (pair.cli_repo, pair.py_repo)]
    env = pair._env(bump=False)
    for dest, tool in zip(dests, ([pair.jj_bin], [sys.executable, str(DRIVER), str(pair.py_repo)]),
                          strict=True):
        pair._run([*tool, "git", "clone", "-b", "main", str(remote), str(dest)], env,
                  cwd=dest.parent)
    for dest, tool in zip(dests, ([pair.jj_bin], [sys.executable, str(DRIVER), str(dests[1])]),
                          strict=True):
        pair._run([*tool, "git", "remote", *argv], env, cwd=dest)
    configs = [_repo_config(dest, pair.home) for dest in dests]
    assert configs[0] == configs[1]
    assert pair._extract_repo(dests[0]) == pair._extract_repo(dests[1])


def test_git_remote_reads_a_path_from_here(pair: RepoPair) -> None:
    pair.init()
    pair.op(jj=["git", "remote", "add", "origin", "../elsewhere", "--push-url", "./push"])
    pair.op(jj=["git", "remote", "set-url", "origin", "--push", "../push"])
    cli, py = pair.outputs(["git", "remote", "list"])
    assert pair.told(cli) == pair.told(py)
    assert str(pair.py_repo.with_name("elsewhere")) in py


def test_git_remote_add_warns_about_a_url_in_use(pair: RepoPair) -> None:
    pair.init()
    pair.op(jj=["git", "remote", "add", "origin", "https://example.com/repo.git"])
    pair.op(jj=["git", "remote", "add", "again", "https://example.com/repo.git"])
    pair.assert_parity()


@pytest.mark.covers("git remote add", "--push-url")
@pytest.mark.covers("git remote set-url", "--fetch", "--push")
def test_git_remote_add_and_set_url_flags(pair: RepoPair) -> None:
    """The URL options land in git config, not just the parser: both
    sides' `remote.origin.pushurl` (and fetch URL) must read the same."""
    base = Path(tempfile.mkdtemp())
    try:
        remote = _make_bare_remote(base)
        pair.init()
        pair.op(jj=["git", "remote", "add", "origin", str(remote),
                    "--push-url", str(remote)])
        pair.op(jj=["git", "remote", "set-url", "origin",
                    "--fetch", str(remote), "--push", str(remote)])
        pair.assert_parity()
        # jj 0.48 requires at least one new URL.
        assert pair.op(jj=["git", "remote", "set-url", "origin"],
                       may_fail=True) == 2
        pair.assert_parity()
        for key in ("remote.origin.url", "remote.origin.pushurl"):
            assert _git_config(pair.cli_repo, "--get", key) == \
                _git_config(pair.py_repo, "--get", key), key
    finally:
        import shutil
        shutil.rmtree(str(base), ignore_errors=True)


def bisect_line(pair: RepoPair, count: int) -> None:
    """`count` commits where `n.txt` holds the commit's index."""
    pair.init()
    pair.op(files={"n.txt": b"0\n"}, jj=["describe", "-m", "c0"])
    for i in range(1, count):
        pair.op(jj=["new", "-m", f"c{i}"])
        pair.op(files={"n.txt": f"{i}\n".encode()}, jj=["status"])


def bisect_predicate(tmp_path, cutoff: int) -> str:
    """A predicate script that calls index >= cutoff 'bad'.

    It lives outside both repos on purpose: bisection checks out a
    different tree at every step, so a script stored in the working copy
    would vanish after the first one.
    """
    script = tmp_path / "bisect_check.py"
    script.write_text(
        "import pathlib, sys\n"
        "n = int(pathlib.Path('n.txt').read_text())\n"
        f"sys.exit(1 if n >= {cutoff} else 0)\n"
    )
    return str(script)


def test_bisect_run(pair: RepoPair, tmp_path) -> None:
    """`bisect run` must leave both repos in the same state.

    Bisection is the one flow that writes commits from inside a loop --
    one `check_out` per candidate -- so the repos only match if both
    sides evaluate the same candidates in the same order.

    Since jj 0.46 the range's endpoints are verified before the search
    starts, and this range's root cannot run the predicate -- so both
    sides fail the pre-bisection check identically, and the failed
    state (two verification checkouts, no search) is what is compared.
    """
    bisect_line(pair, 8)
    script = bisect_predicate(tmp_path, cutoff=5)
    rc = pair.op(jj=["bisect", "run", "--range", "root()..@",
                     sys.executable, script], may_fail=True)
    assert rc != 0
    pair.assert_parity()


@pytest.mark.covers("bisect run", "--trust-endpoints")
def test_bisect_run_trust_endpoints(pair: RepoPair, tmp_path) -> None:
    """`--trust-endpoints` skips the pre-bisection checks, so the same
    unverifiable range runs the search the way every range did before
    jj 0.46."""
    bisect_line(pair, 8)
    script = bisect_predicate(tmp_path, cutoff=5)
    pair.op(jj=["bisect", "run", "--trust-endpoints", "--range", "root()..@",
                sys.executable, script])
    pair.assert_parity()


@pytest.mark.covers("bisect run", "--trust-endpoints")
@pytest.mark.covers("bisect run", "--find-good")
@pytest.mark.covers("bisect run", "--range")
def test_bisect_run_find_good(pair: RepoPair, tmp_path) -> None:
    bisect_line(pair, 8)
    script = bisect_predicate(tmp_path, cutoff=5)
    pair.op(jj=["bisect", "run", "--trust-endpoints", "--find-good", "--range", "root()..@",
                sys.executable, script])
    pair.assert_parity()


@pytest.mark.covers("bisect run", "--trust-endpoints")
def test_bisect_run_skip(pair: RepoPair, tmp_path) -> None:
    """Exit 125 skips, so no candidate is ever marked good or bad."""
    bisect_line(pair, 6)
    script = tmp_path / "bisect_skip.py"
    script.write_text("import sys\nsys.exit(125)\n")
    pair.op(jj=["bisect", "run", "--trust-endpoints", "--range", "root()..@",
                sys.executable, str(script)])
    pair.assert_parity()


# -- run ----------------------------------------------------------------
#
# `jj run` checks each revision out into a scratch slot under
# `.jj/run/default/`, runs a command there, and writes the result back.
# The command itself lives outside both repos, for the same reason the
# bisect predicate does: every slot holds a different tree, so a script
# stored in the working copy would not survive the first checkout.


def run_script(tmp_path, name: str, body: str) -> str:
    script = tmp_path / name
    script.write_text(body)
    return str(script)


@pytest.mark.covers("run", "-r")
def test_run_command_that_changes_nothing(pair: RepoPair, tmp_path) -> None:
    """A command that touches no file must leave both repos alone."""
    chain(pair)
    script = run_script(tmp_path, "noop.py", "pass\n")
    pair.op(jj=["run", "-r", rev("one"), sys.executable, script])
    pair.assert_parity()


def test_run_no_op_writes_no_operation(pair: RepoPair, tmp_path) -> None:
    """A command that changes nothing must not leave an operation
    behind. jj's `finish()` returns early on an empty transaction, so
    the operation log does not grow. `op_restore` addresses operations
    by depth per side, so a side that wrote one extra restores to a
    different state and the repos diverge here."""
    chain(pair)
    script = run_script(tmp_path, "noop.py", "pass\n")
    pair.op(jj=["run", "-r", rev("one"), sys.executable, script])
    pair.op_restore(1)
    pair.assert_parity()


def _sparse_conditional_script(tmp_path) -> str:
    """Appends to base.txt, but only when one.txt is visible: what the
    slot materializes decides whether the rewrite happens at all."""
    return run_script(
        tmp_path, "conditional.py",
        "import pathlib\n"
        "base = pathlib.Path('base.txt')\n"
        "one = pathlib.Path('one.txt')\n"
        "if one.exists() and base.exists():\n"
        "    base.write_bytes(base.read_bytes() + b'ran\\n')\n",
    )


@pytest.mark.covers("run", "--sparse-patterns")
def test_run_sparse_patterns_copy_narrows_the_slot(pair: RepoPair,
                                                   tmp_path) -> None:
    """The default inherits the workspace's narrowed patterns, so the
    command never sees one.txt and the rewrite never happens."""
    chain(pair)
    pair.op(jj=["sparse", "set", "--clear", "--add", "base.txt"])
    pair.op(jj=["run", "-r", rev("one"), sys.executable,
                _sparse_conditional_script(tmp_path)])
    out = pair.assert_output(["file", "show", "base.txt"])
    assert "ran" not in out
    pair.assert_parity()


@pytest.mark.covers("run", "--sparse-patterns")
def test_run_sparse_patterns_full_materializes(pair: RepoPair,
                                               tmp_path) -> None:
    """`full` checks out the whole tree whatever the workspace narrows
    to, so the command sees one.txt and the rewrite lands."""
    chain(pair)
    pair.op(jj=["sparse", "set", "--clear", "--add", "base.txt"])
    pair.op(jj=["run", "--sparse-patterns", "full", "-r", rev("one"),
                sys.executable, _sparse_conditional_script(tmp_path)])
    out = pair.assert_output(["file", "show", "base.txt"])
    assert "ran" in out
    pair.assert_parity()


@pytest.mark.covers("run", "--sparse-patterns")
def test_run_sparse_patterns_empty_hides_everything(pair: RepoPair,
                                                    tmp_path) -> None:
    """`empty` materializes nothing, so even base.txt is missing and
    the command is a no-op."""
    chain(pair)
    pair.op(jj=["sparse", "set", "--clear", "--add", "base.txt"])
    pair.op(jj=["run", "--sparse-patterns", "empty", "-r", rev("one"),
                sys.executable, _sparse_conditional_script(tmp_path)])
    out = pair.assert_output(["file", "show", "base.txt"])
    assert "ran" not in out
    pair.assert_parity()


@pytest.mark.covers("run", "--ignore-changes")
def test_run_ignore_changes_discards_the_result(pair: RepoPair, tmp_path) -> None:
    """`--ignore-changes` runs the command but rewrites nothing: a
    script that would append to every file leaves both repos alone."""
    chain(pair)
    script = run_script(
        tmp_path, "append.py",
        "import pathlib\n"
        "p = pathlib.Path('base.txt')\n"
        "p.write_bytes(p.read_bytes() + b'ran\\n')\n",
    )
    pair.op(jj=["run", "--ignore-changes", sys.executable, script])
    pair.assert_parity()


@pytest.mark.covers("run", "--ignore-errors")
def test_run_ignore_errors_continues_past_failure(pair: RepoPair, tmp_path) -> None:
    """`--ignore-errors` keeps going after a failing command, and the
    failure does not touch the exit code either side reports."""
    chain(pair)
    script = run_script(tmp_path, "fail.py", "raise SystemExit(3)\n")
    pair.op(jj=["run", "-r", rev("one"), "--ignore-errors",
                sys.executable, script])
    pair.assert_parity()


@pytest.mark.covers("run", "--keep-changes")
def test_run_keep_changes_writes_what_a_failed_command_left(pair: RepoPair, tmp_path) -> None:
    """`--keep-changes` saves a failed command's edits and still exits
    non-zero, after the rewrite is written."""
    chain(pair)
    script = run_script(
        tmp_path, "append_then_fail.py",
        "import pathlib\n"
        "p = pathlib.Path('base.txt')\n"
        "p.write_bytes(p.read_bytes() + b'ran\\n')\n"
        "raise SystemExit(3)\n")
    assert pair.op(jj=["run", "-r", f"{rev('one')} | {rev('two')}",
                       "--keep-changes", sys.executable, script],
                   may_fail=True) != 0
    pair.assert_parity()


@pytest.mark.covers("run", "--keep-changes", "--ignore-errors")
def test_run_keep_changes_with_ignore_errors_exits_zero(pair: RepoPair, tmp_path) -> None:
    chain(pair)
    script = run_script(
        tmp_path, "append_then_fail.py",
        "import pathlib\n"
        "p = pathlib.Path('base.txt')\n"
        "p.write_bytes(p.read_bytes() + b'ran\\n')\n"
        "raise SystemExit(3)\n")
    pair.op(jj=["run", "-r", rev("one"), "--keep-changes", "--ignore-errors",
                sys.executable, script])
    pair.assert_parity()


@pytest.mark.covers("run", "--passthrough")
def test_run_passthrough_still_rewrites(pair: RepoPair, tmp_path) -> None:
    """`--passthrough` only changes where the command's output goes,
    not what lands in the repo: the rewrite is identical."""
    chain(pair)
    script = run_script(
        tmp_path, "append.py",
        "import pathlib\n"
        "p = pathlib.Path('base.txt')\n"
        "p.write_bytes(p.read_bytes() + b'ran\\n')\n",
    )
    pair.op(jj=["run", "-r", rev("one"), "--passthrough",
                sys.executable, script])
    pair.assert_parity()


def test_run_rewrites_and_propagates_to_descendants(pair: RepoPair, tmp_path) -> None:
    """The real claim: a command that edits a file rewrites its revision
    AND every descendant, so both sides must reproduce the same commit
    ids all the way down the chain."""
    chain(pair)
    script = run_script(
        tmp_path, "append.py",
        "import pathlib\n"
        "p = pathlib.Path('base.txt')\n"
        "p.write_bytes(p.read_bytes() + b'ran\\n')\n",
    )
    pair.op(jj=["run", "-r", rev("one"), sys.executable, script])
    pair.assert_parity()


def test_run_adding_a_file_across_the_whole_chain(pair: RepoPair, tmp_path) -> None:
    """No `-r` means the `revsets.run` default, `reachable(@, mutable())`
    -- every mutable revision, each in its own slot, one after another."""
    chain(pair)
    script = run_script(
        tmp_path, "add.py",
        "import pathlib\n"
        "pathlib.Path('added.txt').write_bytes(b'added\\n')\n",
    )
    pair.op(jj=["run", sys.executable, script])
    pair.assert_parity()


@pytest.mark.covers("run", "--restore-descendants")
def test_run_restore_descendants_keeps_their_content(pair: RepoPair, tmp_path) -> None:
    """`--restore-descendants` reparents the descendants instead of
    rebasing them, so their trees do not move -- a different set of
    commit ids from the default, and both sides must pick the same one."""
    chain(pair)
    script = run_script(
        tmp_path, "append.py",
        "import pathlib\n"
        "p = pathlib.Path('base.txt')\n"
        "p.write_bytes(p.read_bytes() + b'ran\\n')\n",
    )
    pair.op(jj=["run", "--restore-descendants", "-r", rev("base"),
                sys.executable, script])
    pair.assert_parity()


def test_run_failing_command_writes_nothing(pair: RepoPair, tmp_path) -> None:
    """A nonzero exit aborts the whole run. Both sides must fail, and
    neither may keep the edit the command already made."""
    chain(pair)
    script = run_script(
        tmp_path, "fail.py",
        "import pathlib, sys\n"
        "pathlib.Path('base.txt').write_bytes(b'ruined\\n')\n"
        "sys.exit(1)\n",
    )
    pair.op(jj=["run", "-r", rev("one"), sys.executable, script],
            may_fail=True)
    pair.assert_parity()


@pytest.mark.covers("run", "--clean")
def test_run_clean_slot_each_time(pair: RepoPair, tmp_path) -> None:
    """`--clean` wipes each slot before the checkout, so nothing a
    previous revision left behind can leak into the next one."""
    chain(pair)
    script = run_script(
        tmp_path, "add.py",
        "import pathlib\n"
        "pathlib.Path('added.txt').write_bytes(b'added\\n')\n",
    )
    pair.op(jj=["run", "--clean", sys.executable, script])
    pair.assert_parity()


@pytest.mark.covers("run", "--revision")
def test_run_by_the_long_revision_spelling(pair: RepoPair, tmp_path) -> None:
    chain(pair)
    script = run_script(
        tmp_path, "add.py",
        "import pathlib\n"
        "pathlib.Path('added.txt').write_bytes(b'added\\n')\n",
    )
    pair.op(jj=["run", "--revision", rev("one"), sys.executable, script])
    pair.assert_parity()


RUN_JOBS_ARGV = [["-j", "2"], ["--jobs", "2"]]


@pytest.mark.covers("run", "--jobs", "-j")
@pytest.mark.parametrize("argv", RUN_JOBS_ARGV, ids=lambda a: a[0].lstrip("-"))
def test_run_with_several_jobs(pair: RepoPair, tmp_path, argv) -> None:
    """How many processes run at once decides nothing about the result:
    each revision gets its own slot, and every tree lands in the same
    rewrite. So the repositories must match a one-job run exactly."""
    chain(pair)
    script = run_script(
        tmp_path, "add.py",
        "import pathlib\n"
        "pathlib.Path('added.txt').write_bytes(b'added\\n')\n",
    )
    pair.op(jj=["run", *argv, sys.executable, script])
    pair.assert_parity()


@pytest.mark.covers("run", "--root")
def test_run_root_runs_from_the_tree_root(pair: RepoPair, tmp_path) -> None:
    """`--root` runs the command at the top of each checked-out tree
    rather than where the caller stood. The script writes a file beside
    itself, so where it ran decides where the file lands."""
    chain(pair)
    pair.op(files={"sub/deep.txt": b"deep\n"}, jj=["status"])
    script = run_script(
        tmp_path, "mark.py",
        "import pathlib\n"
        "pathlib.Path('here.txt').write_bytes(b'here\\n')\n",
    )
    pair.op(jj=["run", "--root", "-r", "@", sys.executable, script], cwd="sub")
    pair.assert_parity()


@pytest.mark.covers("run")
def test_run_without_root_runs_where_the_caller_stood(pair: RepoPair,
                                                      tmp_path) -> None:
    """The other half of `--root`: with no flag the command runs in the
    same subdirectory of every revision, so the file lands under `sub`."""
    chain(pair)
    pair.op(files={"sub/deep.txt": b"deep\n"}, jj=["status"])
    script = run_script(
        tmp_path, "mark.py",
        "import pathlib\n"
        "pathlib.Path('here.txt').write_bytes(b'here\\n')\n",
    )
    pair.op(jj=["run", "-r", "@", sys.executable, script], cwd="sub")
    pair.assert_parity()


# -- operation log family -----------------------------------------------
#
# `op log`, `op show` and `op diff` only read. Parity for them is the
# claim that they exit 0 on both sides and leave the repository exactly
# as they found it -- a renderer that snapshots differently, or crashes,
# fails here. The operation log itself is deliberately not compared:
# snapshot-op folding differs between the two drivers by design (see the
# harness module docs).


def test_op_log_leaves_the_repo_alone(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["op", "log"])
    pair.assert_parity()


def test_op_show_leaves_the_repo_alone(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["op", "show"])
    pair.assert_parity()


def test_op_show_named_operation(pair: RepoPair) -> None:
    """Op ids differ between the repos, so each side names its own."""
    chain(pair)
    pair.op(
        jj=["op", "show", pair.op_id("cli", 1)],
        py=["op", "show", pair.op_id("py", 1)],
    )
    pair.assert_parity()


def test_op_diff_leaves_the_repo_alone(pair: RepoPair) -> None:
    """With no arguments, the diff is the newest operation against its
    parent."""
    chain(pair)
    pair.op(jj=["op", "diff"])
    pair.assert_parity()


def test_op_diff_named_operation(pair: RepoPair) -> None:
    """Op ids differ between the repos, so each side names its own."""
    chain(pair)
    pair.op(
        jj=["op", "diff", "--operation", pair.op_id("cli", 1)],
        py=["op", "diff", "--operation", pair.op_id("py", 1)],
    )
    pair.assert_parity()


def test_op_diff_from_and_to(pair: RepoPair) -> None:
    """A range of operations, not just one against its parent."""
    chain(pair)
    pair.op(
        jj=["op", "diff", "--from", pair.op_id("cli", 3),
            "--to", pair.op_id("cli", 1)],
        py=["op", "diff", "--from", pair.op_id("py", 3),
            "--to", pair.op_id("py", 1)],
    )
    pair.assert_parity()


def test_operation_long_form_diff(pair: RepoPair) -> None:
    """`jj operation diff` is the same command as `jj op diff`."""
    chain(pair)
    pair.op(jj=["operation", "diff"])
    pair.assert_parity()


def test_operation_long_form_log(pair: RepoPair) -> None:
    """`jj operation` is the same command as `jj op`."""
    chain(pair)
    pair.op(jj=["operation", "log"])
    pair.assert_parity()


def test_op_abandon_old_operations(pair: RepoPair) -> None:
    """Abandoning old operations drops history, not repository state."""
    chain(pair)
    pair.op(
        jj=["op", "abandon", f"..{pair.op_id('cli', 2)}"],
        py=["op", "abandon", f"..{pair.op_id('py', 2)}"],
    )
    assert "Abandoned" in pair.stderr[0]
    assert pair.stderr[1] == pair.stderr[0]
    pair.assert_parity()


@pytest.mark.parametrize("argv", [
    ["describe", "-m", "elsewhere"], ["new", rev("base")],
    ["bookmark", "set", "main", "-r", rev("two")],
    ["abandon", rev("one")], ["workspace", "forget"],
], ids=lambda argv: argv[0])
@pytest.mark.covers("", "--no-integrate-operation")
@pytest.mark.covers("operation integrate")
def test_no_integrate_operation_leaves_the_log_alone(pair: RepoPair, argv) -> None:
    """The write waits outside the operation log, with git's refs and the
    files untouched, until `op integrate` takes it in."""
    chain(pair)
    before = [pair.op_id(side, 0) for side in ("cli", "py")]
    pair.op(jj=[*argv, "--no-integrate-operation"], files={"new.txt": b"new\n"})
    assert [pair.op_id(side, 0) for side in ("cli", "py")] == before
    pair.assert_parity()
    left = [re.findall(r"^(\S+ ?\S*) left uncommitted.*: ([0-9a-f]+)$", side, re.M)
            for side in pair.stderr]
    assert [kind for kind, _id in left[1]] == [kind for kind, _id in left[0]]
    pair.op(jj=["op", "integrate", left[0][-1][1]], py=["op", "integrate", left[1][-1][1]])
    assert pair.op_id("py", 0) != before[1]
    pair.assert_parity()


@pytest.mark.parametrize("flags", [
    ["--ignore-working-copy"], ["--at-op", "@-"], ["--no-integrate-operation"],
], ids=" ".join)
@pytest.mark.parametrize("argv", [
    ["file", "track", "x"], ["file", "untrack", "x"], ["sparse", "reset"],
    ["sparse", "set", "--add", "x"], ["workspace", "rename", "other"],
    ["workspace", "add", "../second"], ["workspace", "remove", "default"],
    ["git", "init", "../third"], ["git", "export"], ["git", "import"],
    ["git", "push", "--all"], ["op", "abandon", "@--"],
], ids=" ".join)
@pytest.mark.covers("", "--ignore-working-copy", "--at-op")
def test_what_a_global_flag_cannot_go_with(pair: RepoPair, argv, flags) -> None:
    chain(pair)
    pair.op(jj=[*argv, *flags], any_exit=True)


#: Every command that takes an operation, `{}` standing for it.
OPERATION_ARGUMENTS = (
    ["op", "show", "{}"], ["op", "diff", "--operation", "{}"],
    ["op", "diff", "--from", "{}"], ["op", "diff", "--from", "@-", "--to", "{}"],
    ["op", "restore", "{}"], ["op", "revert", "{}"], ["op", "abandon", "{}"],
    ["op", "abandon", "..{}"], ["op", "integrate", "{}"],
    ["log", "--at-op", "{}"],
)


@pytest.mark.parametrize("argv", OPERATION_ARGUMENTS, ids=" ".join)
def test_every_operation_argument_reads_the_same_names(pair: RepoPair, argv) -> None:
    chain(pair)
    for depth, name in (
        (0, "@"), (1, "@-"), (3, "@---"), (2, "@---+"), (1, None), (1, "short"),
        (0, "nonsense"), (0, "ffffffff"), (0, "@+"), (0, ""),
    ):
        sides = []
        for side in ("cli", "py"):
            full = pair.op_id(side, depth)
            text = {None: full, "short": full[:10]}.get(name, name)
            sides.append([word.replace("{}", text) for word in argv])
        pair.op(jj=sides[0], py=sides[1], any_exit=True)
        pair.assert_parity()


# -- bookmarks ----------------------------------------------------------
#
# `chain()` leaves bookmark `main` on the commit described "one".


@pytest.mark.covers("bookmark delete")
def test_bookmark_delete(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "delete", "main"])
    pair.assert_parity()


@pytest.mark.covers("bookmark forget")
def test_bookmark_forget(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "forget", "main"])
    pair.assert_parity()


@pytest.mark.covers("bookmark forget", "--include-remotes")
@pytest.mark.covers("git push", "--remote", "-b")
def test_bookmark_forget_include_remotes(pair: RepoPair) -> None:
    """Forgetting with `--include-remotes` removes the tracked remote
    bookmarks too, not just the local one."""
    base = Path(tempfile.mkdtemp())
    try:
        remote = _make_bare_remote(base)
        pair.init()
        pair.op(files={"a.txt": b"a\n"}, jj=["describe", "-m", "base"])
        pair.op(jj=["bookmark", "create", "mybranch"])
        pair.op(jj=["git", "remote", "add", "origin", str(remote)])
        pair.op(jj=["git", "push", "--remote", "origin", "-b", "mybranch"])
        pair.op(jj=["bookmark", "forget", "--include-remotes", "mybranch"])
        pair.assert_parity()
        cli, py = pair.outputs(["bookmark", "list", "--all-remotes"])
        assert "mybranch" not in cli
        assert "mybranch" not in py
    finally:
        import shutil
        shutil.rmtree(str(base), ignore_errors=True)


def test_bookmark_forget_include_remotes_takes_a_glob_and_remote_only_names(
        pair: RepoPair) -> None:
    """A name whose only refs are remote is still forgettable, and the
    names are glob patterns, as in jj."""
    base = Path(tempfile.mkdtemp())
    try:
        remote = _make_bare_remote(base)
        pair.init()
        pair.op(files={"a.txt": b"a\n"}, jj=["describe", "-m", "base"])
        pair.op(jj=["bookmark", "create", "ci/a", "ci/b", "keep"])
        pair.op(jj=["git", "remote", "add", "origin", str(remote)])
        pair.op(jj=["git", "push", "--remote", "origin", "--all"])
        pair.op(jj=["bookmark", "forget", "ci/a", "ci/b"])
        pair.op(jj=["bookmark", "forget", "--include-remotes", "glob:ci/*"])
        pair.assert_parity()
        _, py = pair.outputs(["bookmark", "list", "--all-remotes"])
        assert "ci/" not in py
    finally:
        import shutil
        shutil.rmtree(str(base), ignore_errors=True)


def test_bookmark_delete_takes_a_glob(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "create", "feat/a", "feat/b", "-r", rev("one")])
    pair.op(jj=["bookmark", "delete", "glob:feat/*", "nosuch"])
    pair.assert_parity()


@pytest.mark.covers("bookmark forget")
def test_bookmark_forget_untracks_remotes_by_default(pair: RepoPair) -> None:
    """Without the flag the remote bookmarks stay but stop being
    tracked, so a later push does not touch them -- same as jj."""
    base = Path(tempfile.mkdtemp())
    try:
        remote = _make_bare_remote(base)
        pair.init()
        pair.op(files={"a.txt": b"a\n"}, jj=["describe", "-m", "base"])
        pair.op(jj=["bookmark", "create", "mybranch"])
        pair.op(jj=["git", "remote", "add", "origin", str(remote)])
        pair.op(jj=["git", "push", "--remote", "origin", "-b", "mybranch"])
        pair.op(jj=["bookmark", "forget", "mybranch"])
        pair.assert_parity()
    finally:
        import shutil
        shutil.rmtree(str(base), ignore_errors=True)


@pytest.mark.covers("bookmark rename")
def test_bookmark_rename(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "rename", "main", "trunk"])
    pair.assert_parity()


@pytest.mark.covers("", "--config")
def test_config_flag_overrides_author_on_both_sides(pair: RepoPair) -> None:
    """The same `--config` argv runs on both sides, so the author
    override lands in both commits and the ids still agree."""
    chain(pair)
    pair.op(jj=["--config", "user.name=Parity",
                "--config", "user.email=parity@example.com",
                "new", "-m", "flagged"])
    pair.assert_parity()


@pytest.mark.covers("", "--config-file")
def test_config_file_flag_overrides_author_on_both_sides(pair: RepoPair) -> None:
    """The overlay is staged into both working copies first, so the
    relative path resolves on both sides and the ids still agree."""
    chain(pair)
    pair.op(jj=["--config-file", "overlay.toml", "new", "-m", "flagged"],
            files={"overlay.toml": b'user.name = "Parity"\n'
                                    b'user.email = "parity@example.com"\n'})
    pair.assert_parity()


@pytest.mark.covers("", "--config")
def test_config_flag_error_leaves_both_sides_untouched(pair: RepoPair) -> None:
    """A `--config` without `=` fails before either side writes, so the
    repos stay identical."""
    chain(pair)
    pair.op(jj=["--config", "user.name", "describe", "-m", "x"],
            may_fail=True)
    pair.assert_parity()


@pytest.mark.covers("", "--ignore-immutable")
def test_ignore_immutable_rewrites_a_tagged_commit(pair: RepoPair) -> None:
    """A tag makes its commit immutable, so plain `describe` refuses on
    both sides; the global flag skips the guard on both sides instead."""
    chain(pair)
    pair.op(jj=["tag", "set", "v1", "-r", rev("one")])
    pair.op(jj=["describe", "-r", rev("one"), "-m", "renamed"],
            may_fail=True)
    pair.assert_parity()
    pair.op(jj=["--ignore-immutable", "describe", "-r", rev("one"),
                "-m", "renamed"])
    pair.assert_parity()


@pytest.mark.covers("bookmark rename", "--overwrite-existing")
def test_bookmark_rename_overwrite_existing(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "create", "other", "-r", rev("two")])
    pair.op(jj=["bookmark", "rename", "main", "other", "--overwrite-existing"])
    pair.assert_parity()


@pytest.mark.covers("bookmark rename", "--overwrite-existing")
def test_bookmark_rename_onto_itself_is_a_noop(pair: RepoPair) -> None:
    """Renaming onto the same name with the flag changes nothing and,
    like jj, records no new operation."""
    chain(pair)
    pair.op(jj=["bookmark", "rename", "main", "main", "--overwrite-existing"])
    pair.assert_parity()


def test_bookmark_rename_keeps_a_conflict(pair: RepoPair) -> None:
    """Two concurrent operations leave `main` conflicted; jj renames the
    conflict as it is.

    The order of the conflict's added terms follows the merged operations'
    ids, which differ per side and per run, so the listing is compared as
    a set of lines."""
    chain(pair)
    pair.op(jj=["bookmark", "set", "main", "-r", rev("two")])
    pair.op(jj=["--at-op", "@-", "bookmark", "set", "main", "-r", rev("base")])
    pair.op(jj=["bookmark", "rename", "main", "trunk"])
    pair.assert_parity()
    jj_out, py_out = pair.outputs(["bookmark", "list", "trunk"])
    assert jj_out.startswith("trunk (conflicted):")
    assert sorted(jj_out.splitlines()) == sorted(py_out.splitlines())


def test_bookmark_rename_carries_remote_tracking(pair: RepoPair) -> None:
    base = Path(tempfile.mkdtemp())
    try:
        remote = _make_bare_remote(base)
        pair.init()
        pair.op(jj=["git", "remote", "add", "origin", str(remote)])
        pair.op(jj=["git", "fetch"])
        pair.op(jj=["bookmark", "track", "main@origin"])
        # pyjj's own fast-forward policy guards `main`; jj has no such key.
        pair.op(jj=["config", "set", "--repo", "pyjj.fast-forward-bookmarks", "[]"])
        pair.op(jj=["bookmark", "rename", "main", "trunk"])
        pair.assert_parity()
        pair.assert_output(["bookmark", "list", "--all-remotes"])
    finally:
        shutil.rmtree(str(base), ignore_errors=True)


def test_bookmark_move_to_revision(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "move", "main", "--to", rev("two")])
    pair.assert_parity()


def test_bookmark_list_is_read_only(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "list"])
    pair.assert_parity()


# -- rebase modes -------------------------------------------------------


def test_rebase_source_onto_grandparent(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["rebase", "-s", rev("two"), "-d", rev("base")])
    pair.assert_parity()


@pytest.mark.covers("rebase", "-b")
@pytest.mark.parametrize("argv", [
    ["-s", "base", "-o", "two"],
    ["-s", "one", "-o", "one"],
    ["-r", "two", "-o", "two"],
])
def test_rebase_onto_itself_or_a_descendant_fails(pair: RepoPair, argv: list[str]) -> None:
    """jj refuses these; a pyjj that accepted them recorded an operation
    that changed nothing."""
    chain(pair)
    resolved = [rev(a) if a in ("base", "one", "two") else a for a in argv]
    rc = pair.op(jj=["rebase", *resolved], may_fail=True)
    assert rc != 0
    pair.assert_parity()


def test_rebase_takes_parents_in_order_across_spellings(pair: RepoPair) -> None:
    """`-d` and `-o` are one option, and a merge's parent order is part
    of its commit id."""
    chain(pair)
    pair.op(jj=["new", rev("base"), "-m", "side"])
    pair.op(jj=["rebase", "-r", rev("two"), "-d", rev("side"), "-o", rev("one")])
    pair.assert_parity()


def test_rebase_branch_onto_grandparent(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["rebase", "-b", rev("two"), "-d", rev("base")])
    pair.assert_parity()


@pytest.mark.covers("rebase", "-r", "--insert-after")
def test_rebase_insert_after(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["rebase", "-r", rev("two"), "--insert-after", rev("base")])
    pair.assert_parity()


@pytest.mark.covers("rebase", "-r", "--insert-before")
def test_rebase_insert_before(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["rebase", "-r", rev("two"), "--insert-before", rev("one")])
    pair.assert_parity()


# -- rebase's rebase options --------------------------------------------
#
# These three reach `RebaseOptions`, which the binding used to leave at
# its default. The scenarios are jj's own, from
# `cli/tests/test_rebase_command.rs`: a graph that shows the flag off
# is not a graph that shows it on.


def test_rebase_defaults_to_the_whole_branch(pair: RepoPair) -> None:
    """With no `-r`, `-s` or `-b`, jj rebases `-b @`: the roots of @'s
    branch relative to the destination, and everything under them. `-s @`
    would move only @ itself, which is a different graph."""
    chain(pair)
    pair.op(jj=["new", rev("base"), "-m", "side"])
    pair.op(jj=["edit", rev("two")])
    pair.op(jj=["rebase", "-d", rev("side")])
    pair.assert_parity()


@pytest.mark.covers("rebase", "--skip-emptied")
def test_rebase_skip_emptied(pair: RepoPair) -> None:
    """A commit the rebase newly empties is abandoned. One that was
    already empty is kept, which is the whole distinction."""
    pair.init()
    pair.op(files={"file.txt": b"base\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "target"])
    pair.op(files={"file.txt": b"target\n"}, jj=["status"])
    pair.op(jj=["new", rev("base"), "-m", "becomes empty"])
    pair.op(jj=["restore", "--from", rev("target")])
    pair.op(jj=["new", "-m", "emptyone"])
    pair.op(jj=["new", "-m", "emptytwo"])
    pair.op(jj=["rebase", "-d", rev("target"), "--skip-emptied"])
    pair.assert_parity()


@pytest.mark.covers("rebase", "--simplify-parents")
def test_rebase_simplify_parents(pair: RepoPair) -> None:
    """A merge whose parents are ancestors of each other loses the
    redundant one."""
    pair.init()
    pair.op(files={"root.txt": b"root\n"}, jj=["describe", "-m", "aroot"])
    pair.op(jj=["new", "-m", "aone"])
    pair.op(files={"one.txt": b"one\n"}, jj=["status"])
    pair.op(jj=["new", "-m", "atwo"])
    pair.op(files={"two.txt": b"two\n"}, jj=["status"])
    pair.op(jj=["new", rev("atwo"), rev("aone"), "-m", "athree"])
    pair.op(files={"three.txt": b"three\n"}, jj=["status"])
    pair.op(jj=["new", "root()", "-m", "side"])
    pair.op(files={"side.txt": b"side\n"}, jj=["status"])
    pair.op(jj=["rebase", "-s", rev("aroot"), "-o", rev("side"),
                "--simplify-parents"])
    pair.assert_parity()


def divergence(pair: RepoPair) -> None:
    """A repository holding two versions of one change.

    `at_operation` resurrects the commit the rebase rewrote, so the
    change id now names two visible commits. This is jj's own setup, from
    `test_rebase_skip_duplicate_divergent`.
    """
    pair.init()
    pair.op(files={"file1": b"initial\n"}, jj=["describe", "-m", "aroot"])
    pair.op(jj=["new", "-m", "btwo"])
    pair.op(files={"file1": b"initial\nb\n"}, jj=["status"])
    pair.op(jj=["new", rev("aroot"), "-m", "cee"])
    pair.op(files={"file2": b"c\n"}, jj=["status"])
    pair.op(jj=["rebase", "-r", rev("btwo"), "-o", rev("cee")])
    pair.op(jj=["bookmark", "create", "bone",
                "-r", f'at_operation(@-, {rev("btwo")})'])
    pair.op(jj=["new", "bone", "-m", "dee"])
    pair.op(files={"file3": b"d\n"}, jj=["status"])


def test_rebase_abandons_a_duplicate_divergent_commit(pair: RepoPair) -> None:
    """The default. One of the two versions is already in the
    destination with identical contents, so the rebase drops it."""
    divergence(pair)
    pair.op(jj=["rebase", "-r", f'{rev("cee")}::', "-o", rev("dee")])
    pair.assert_parity()


@pytest.mark.covers("rebase", "--keep-divergent")
def test_rebase_keeps_a_divergent_commit_when_asked(pair: RepoPair) -> None:
    """With the flag, both versions survive the rebase."""
    divergence(pair)
    pair.op(jj=["rebase", "-s", rev("cee"), "-o", rev("dee"),
                "--keep-divergent"])
    pair.assert_parity()


# -- converge -----------------------------------------------------------


@pytest.mark.covers("converge")
@pytest.mark.covers("converge", "--no-interactive")
def test_converge_with_no_divergence_reports_success(pair: RepoPair) -> None:
    """Nothing divergent: both sides exit 0 and write nothing. The bare
    `converge` never prompts without divergence, so it is safe to run
    headlessly here too."""
    chain(pair)
    pair.op(jj=["converge"])
    pair.op(jj=["converge", "--no-interactive"])
    pair.assert_parity()


@pytest.mark.covers("converge", "--no-interactive")
def test_converge_resolves_a_divergent_change(pair: RepoPair) -> None:
    """The `divergence()` fixture's two `btwo` versions share author,
    description, parents and tree, so the heuristics settle everything
    and both sides write the same solution with the same rebases."""
    divergence(pair)
    pair.op(jj=["converge", "--no-interactive"])
    pair.assert_parity()


def test_converge_describes_its_operation_as_jj_does(pair: RepoPair) -> None:
    """`converge <12 digits of the change id> with N predecessors`."""
    divergence(pair)
    pair.op(jj=["converge", "--no-interactive"])
    cli, py = pair.outputs_asymmetric(
        ["op", "log", "--no-graph", "-n", "1", "-T", 'self.description() ++ "\n"'],
        ["op", "log", "--no-graph", "-n", "1", "-T", "{{ description }}"])
    assert cli.startswith("converge ")
    assert py == cli


def two_divergent_changes(pair: RepoPair) -> None:
    """Two independent divergent changes, each a describe-rewrite with
    its predecessor resurrected under a bookmark (`at_operation` with a
    relative offset resolves per side, so the argv stays identical).

    Operation counts are exact: every `describe`/`bookmark create` is
    one operation on both sides, and the `files=` writes fold into the
    following command's implicit snapshot.
    """
    pair.init()
    pair.op(files={"one.txt": b"one\n"}, jj=["describe", "-m", "tone"])
    pair.op(jj=["new", "-m", "ttwo"])
    pair.op(files={"two.txt": b"two\n"}, jj=["status"])
    # Rewriting `tone` rebases `ttwo` onto the rewrite; `@-` is the
    # snapshot op, where `tone*` still names only the original.
    pair.op(jj=["describe", "-r", rev("tone"), "-m", "tone-v2"])
    pair.op(jj=["bookmark", "create", "res-tone", "-r",
                f'at_operation(@-, {rev("tone")})'])
    # Same for `ttwo`: `@-` is the bookmark op, where `ttwo*` still
    # names only the pre-rewrite version.
    pair.op(jj=["describe", "-r", rev("ttwo"), "-m", "ttwo-v2"])
    pair.op(jj=["bookmark", "create", "res-ttwo", "-r",
                f'at_operation(@-, {rev("ttwo")})'])


@pytest.mark.covers("converge", "-r")
@pytest.mark.covers("converge", "--revision")
def test_converge_r_narrows_the_search_space(pair: RepoPair) -> None:
    """`-r` restricts the search to one divergent change: solving it
    leaves the other untouched. Each spelling gets its own operation,
    since every spelling is its own coverage item."""
    two_divergent_changes(pair)
    pair.op(jj=["converge", "-r", rev("tone")])
    pair.op(jj=["converge", "--revision", rev("ttwo")])
    pair.assert_parity()


def three_way_split(pair: RepoPair) -> None:
    """One change with three visible versions carrying three distinct
    descriptions -- the description merge cannot resolve trivially, so
    `--no-interactive` fails on both sides without writing anything."""
    pair.init()
    pair.op(files={"f": b"base\n"}, jj=["status"])
    pair.op(jj=["describe", "-m", "v1"])
    pair.op(jj=["describe", "-m", "v2"])
    pair.op(jj=["describe", "-m", "v3"])
    # Head is the second bookmark op: `@-`/`@---` walk back to the
    # describe ops, where each glob still names one version.
    pair.op(jj=["bookmark", "create", "r2", "-r",
                'at_operation(@-, description(glob:"v2*"))'])
    pair.op(jj=["bookmark", "create", "r1", "-r",
                'at_operation(@---, description(glob:"v1*"))'])


@pytest.mark.covers("converge", "--no-interactive")
def test_converge_without_a_solution_changes_nothing(pair: RepoPair) -> None:
    """Three descriptions, no trivial merge: both sides refuse with a
    nonzero exit and the repositories are untouched."""
    three_way_split(pair)
    assert pair.op(jj=["converge", "--no-interactive"],
                   may_fail=True) != 0
    pair.assert_parity()


@pytest.mark.covers("converge", "--no-interactive")
def test_converge_with_two_changes_refuses_to_choose(pair: RepoPair) -> None:
    """Two divergent changes and no `-r`: automatic choice is
    impossible, so both sides fail without writing anything."""
    three_way_split(pair)
    pair.op(jj=["new", "-m", "other"])
    pair.op(files={"other.txt": b"other\n"}, jj=["status"])
    pair.op(jj=["describe", "-m", "other2"])
    pair.op(jj=["bookmark", "create", "rother", "-r",
                'at_operation(@-, description(glob:"other*"))'])
    assert pair.op(jj=["converge", "--no-interactive"],
                   may_fail=True) != 0
    pair.assert_parity()


@pytest.mark.covers("duplicate", "-r")
def test_duplicate_by_the_hidden_revision_flag(pair: RepoPair) -> None:
    """The revisions are positional here. jj hides a `-r` beside them
    for the reader who types it out of habit."""
    chain(pair)
    pair.op(jj=["duplicate", "-r", rev("one")])
    pair.assert_parity()


# -- the other spellings of the placement flags -------------------------
#
# jj gives each placement option several names: `-o` is also `--onto`,
# `-d` and `--destination`; `-A` is also `--after`; `-B` is also
# `--before`. Every spelling is its own item on the checklist, because
# pyjj-cli accepted two of three for `split` until the surface
# comparison found the third.

REBASE_SPELLING_ARGV = [
    ["rebase", "--revision", rev("two"), "--destination", rev("base")],
    ["rebase", "--revisions", rev("two"), "--destination", rev("base")],
    ["rebase", "--branch", rev("two"), "--onto", rev("base")],
    ["rebase", "--source", rev("two"), "-o", rev("base")],
    ["rebase", "-r", rev("two"), "--after", rev("base")],
    ["rebase", "-r", rev("two"), "--before", rev("one")],
]


# `--revisions` is not on the checklist: `markdown-help` hides it, the
# same way it hides `jj squash -d`. The row still types it, because jj
# accepts it and so must pyjj-cli.
@pytest.mark.covers("rebase", "--revision")
@pytest.mark.covers("rebase", "--destination", "--branch")
@pytest.mark.covers("rebase", "--source", "--onto", "-o")
@pytest.mark.covers("rebase", "--after", "--before")
@pytest.mark.parametrize("argv", REBASE_SPELLING_ARGV,
                         ids=lambda a: a[1] + "_" + a[3])
def test_rebase_by_each_spelling(pair: RepoPair, argv) -> None:
    chain(pair)
    pair.op(jj=argv)
    pair.assert_parity()


REVERT_SPELLING_ARGV = [
    ["revert", "--revision", rev("one"), "-o", rev("base")],
    ["revert", "-r", rev("one"), "--destination", rev("base")],
    ["revert", "-r", rev("one"), "--after", rev("base")],
    ["revert", "-r", rev("one"), "--before", rev("two")],
    ["revert", "-r", rev("one"), "--insert-before", rev("two")],
]


@pytest.mark.covers("revert", "--revision", "--destination", "-o")
@pytest.mark.covers("revert", "--after", "--before", "--insert-before")
@pytest.mark.parametrize("argv", REVERT_SPELLING_ARGV,
                         ids=lambda a: a[1] + "_" + a[3])
def test_revert_by_each_spelling(pair: RepoPair, argv) -> None:
    chain(pair)
    pair.op(jj=argv)
    pair.assert_parity()


DUPLICATE_SPELLING_ARGV = [
    ["duplicate", rev("one"), "--destination", rev("base")],
    ["duplicate", rev("one"), "-o", rev("base")],
    ["duplicate", rev("one"), "--after", rev("base")],
    ["duplicate", rev("one"), "--before", rev("two")],
]


@pytest.mark.covers("duplicate", "--destination", "-o")
@pytest.mark.covers("duplicate", "--after", "--before")
@pytest.mark.parametrize("argv", DUPLICATE_SPELLING_ARGV,
                         ids=lambda a: a[2])
def test_duplicate_by_each_spelling(pair: RepoPair, argv) -> None:
    chain(pair)
    pair.op(jj=argv)
    pair.assert_parity()


# -- squash and restore variants ----------------------------------------


@pytest.mark.covers("squash", "-u")
def test_squash_working_copy_into_parent(pair: RepoPair) -> None:
    """`-u` is `--use-destination-message`: no editor, so no prompt."""
    chain(pair)
    pair.op(jj=["squash", "-u"])
    pair.assert_parity()


def test_squash_from_into_named_revisions(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["squash", "--from", rev("two"), "--into", rev("one"), "-u"])
    pair.assert_parity()


@pytest.mark.covers("squash", "-f")
def test_squash_from_defaults_to_the_working_copy(pair: RepoPair) -> None:
    """`--into` defaults to `@`, not to the source's own parent. Only the
    plain `-r` form squashes into the parent."""
    chain(pair)
    pair.op(jj=["squash", "-f", rev("one"), "-u"])
    pair.assert_parity()


@pytest.mark.covers("squash", "--to")
def test_squash_to_is_another_spelling_of_into(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["squash", "--from", rev("two"), "--to", rev("one"), "-u"])
    pair.assert_parity()


@pytest.mark.covers("squash", "-t")
def test_squash_into_short_spelling(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["squash", "-f", rev("two"), "-t", rev("one"), "-u"])
    pair.assert_parity()


@pytest.mark.covers("squash", "-k")
def test_squash_keeping_the_emptied_source(pair: RepoPair) -> None:
    """Without `-k` the source is abandoned once it holds nothing."""
    chain(pair)
    pair.op(jj=["squash", "-k", "-u"])
    pair.assert_parity()


@pytest.mark.covers("squash", "--revision", "--message")
def test_squash_with_the_long_flag_spellings(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["squash", "--revision", rev("one"),
                "--message", "explicit message"])
    pair.assert_parity()


@pytest.mark.covers("squash", "--tool")
def test_squash_via_diff_tool_selects_whole_files(pair: RepoPair) -> None:
    """The tool edits a copy of the source's own diff. What the right
    side holds when it exits is what moves, so a file deleted there
    stays behind in the source."""
    two_file_change(pair)
    pair.op(jj=["squash", "--tool", "parity-diff", "-u"],
            diff_spec={"op": "keep", "paths": ["one.txt"]})
    pair.assert_parity()


@pytest.mark.covers("squash", "--tool")
def test_squash_diff_tool_partial_edit_is_verbatim(pair: RepoPair) -> None:
    """Editing a line inside the right directory moves that file with the
    edited bytes -- fidelity beyond whole-file selection."""
    two_file_change(pair)
    pair.op(jj=["squash", "--tool", "parity-diff", "-u"],
            diff_spec={"op": "edit",
                       "edits": [{"path": "one.txt",
                                  "find": "one", "replace": "one-edited"}]})
    pair.assert_parity()


@pytest.mark.covers("squash", "--tool")
def test_squash_diff_tool_selecting_nothing_fails(pair: RepoPair) -> None:
    """A selection that moves nothing is a mistake, not a no-op: the
    reader was asked to choose and chose none."""
    two_file_change(pair)
    assert pair.op(jj=["squash", "--tool", "parity-diff", "-u"],
                   diff_spec={"op": "drop", "paths": ["one.txt", "two.txt"]},
                   may_fail=True) != 0
    pair.assert_parity()


@pytest.mark.covers("squash", "--editor")
def test_squash_editor_opens_over_an_explicit_message(pair: RepoPair) -> None:
    """`-m` normally means no editor. `--editor` opens one anyway, and
    what it writes is what the commit keeps."""
    chain(pair)
    pair.op(jj=["squash", "-r", rev("one"), "-m", "explicit", "--editor"],
            editor_spec={"op": "set", "value": "edited over the message\n"})
    pair.assert_parity()


@pytest.mark.covers("squash", "--editor")
def test_squash_editor_opens_over_the_destination_message(pair: RepoPair) -> None:
    """`-u` normally keeps the destination's description untouched."""
    chain(pair)
    pair.op(jj=["squash", "-r", rev("one"), "-u", "--editor"],
            editor_spec={"op": "set", "value": "edited\n"})
    pair.assert_parity()


# -- squash's experimental placement UI ----------------------------------
#
# `-o`, `-A` and `-B` squash into a commit that does not exist yet: jj
# creates an empty one at the named place, rebases whatever followed it,
# and squashes the source into that. The source is usually one of the
# commits the insertion rebases -- `@` sits below almost any insertion
# point -- so a scenario that inserted above `@` and then squashed the
# pre-rebase `@` would write a second version of it.

SQUASH_PLACEMENT_ARGV = [
    ["squash", "--onto", rev("base")],
    ["squash", "-o", rev("base")],
    ["squash", "--destination", rev("base")],
    ["squash", "-d", rev("base")],
    ["squash", "--insert-after", rev("base")],
    ["squash", "-A", rev("base")],
    ["squash", "--after", rev("base")],
    ["squash", "--insert-before", rev("one")],
    ["squash", "-B", rev("one")],
    ["squash", "--before", rev("one")],
]


@pytest.mark.covers("squash", "-o", "--onto", "--destination")
@pytest.mark.covers("squash", "-A", "--insert-after", "--after")
@pytest.mark.covers("squash", "-B", "--insert-before", "--before")
@pytest.mark.parametrize("argv", SQUASH_PLACEMENT_ARGV,
                         ids=lambda a: "_".join(a[:2]))
def test_squash_into_a_commit_it_creates(pair: RepoPair, argv) -> None:
    chain(pair)
    pair.op(jj=argv)
    pair.assert_parity()


@pytest.mark.covers("squash", "--onto", "-B")
def test_squash_placed_below_a_named_source(pair: RepoPair) -> None:
    """`--from` names the source outright, so the insertion point is not
    the working copy's own ancestry."""
    chain(pair)
    pair.op(jj=["new", rev("base"), "-m", "side"])
    pair.op(files={"side.txt": b"side\n"}, jj=["status"])
    pair.op(jj=["squash", "--from", rev("side"), "--onto", rev("one")])
    pair.assert_parity()


SQUASH_REFUSED_ARGV = [
    ["squash", "-r", rev("one"), "--into", rev("base")],
    ["squash", "-r", rev("one"), "--from", rev("two")],
    ["squash", "--onto", rev("base"), "--into", rev("one")],
    ["squash", "-A", rev("base"), "--onto", rev("one")],
    ["squash", "-B", rev("two"), "--into", rev("one")],
    ["squash", "-m", "text", "--use-destination-message"],
]


@pytest.mark.parametrize("argv", SQUASH_REFUSED_ARGV,
                         ids=lambda a: "_".join(a[:4])[:40])
def test_squash_refuses_the_flag_pairs_jj_refuses(pair: RepoPair, argv) -> None:
    """`-r` names a commit and its parent, so nothing that names a
    destination fits beside it, and `-o` names the parents outright, so
    an insertion point does not."""
    chain(pair)
    assert pair.op(jj=argv, may_fail=True) != 0
    pair.assert_parity()


def test_restore_into_named_revision(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["restore", "--into", rev("two"), "--from", rev("base")])
    pair.assert_parity()


# -- working-copy navigation --------------------------------------------


@pytest.mark.covers("prev")
def test_prev_moves_to_the_parent(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["prev"])
    pair.assert_parity()


def test_prev_then_next_abandon_the_empty_working_copy_they_leave(
        pair: RepoPair) -> None:
    """Each move leaves an empty, undescribed `@` behind; jj abandons it."""
    chain(pair)
    pair.op(jj=["new"])
    pair.op(jj=["prev"])
    pair.op(jj=["next"])
    pair.assert_parity()


@pytest.mark.covers("prev", "--edit")
def test_prev_with_edit_moves_onto_the_parent(pair: RepoPair) -> None:
    """`--edit` moves onto the parent itself, one step less far back than
    the default, which lands a NEW commit below it."""
    chain(pair)
    pair.op(jj=["prev", "--edit"])
    pair.assert_parity()


@pytest.mark.covers("prev", "--edit")
def test_prev_with_an_offset(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["prev", "2", "--edit"])
    pair.assert_parity()


@pytest.mark.covers("next")
def test_next_moves_onto_the_sibling_line(pair: RepoPair) -> None:
    """`next` walks forward from `@`'s PARENT and skips `@` itself, so
    from a sibling branch it lands on the other line of development."""
    chain(pair)
    pair.op(jj=["new", rev("base"), "-m", "side"])
    pair.op(jj=["next"])
    pair.assert_parity()


@pytest.mark.covers("next", "--edit")
def test_next_with_edit_moves_onto_the_descendant(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["edit", rev("base")])
    pair.op(jj=["next", "--edit"])
    pair.assert_parity()


@pytest.mark.covers("next")
def test_next_without_a_descendant_fails_on_both(pair: RepoPair) -> None:
    """At the tip there is nothing to move to. Both sides must refuse,
    and neither may change the repository while refusing."""
    chain(pair)
    pair.op(jj=["next"], may_fail=True)
    pair.assert_parity()


@pytest.mark.covers("next")
def test_next_refuses_when_the_working_copy_has_children(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["edit", rev("base")])
    pair.op(jj=["next"], may_fail=True)
    pair.assert_parity()


@pytest.mark.covers("prev")
def test_prev_refuses_when_the_working_copy_has_children(pair: RepoPair) -> None:
    """Same guard as `next`: a new commit goes on top, so `@` must be
    childless first. pyjj was missing this and created the commit
    where jj refuses."""
    chain(pair)
    pair.op(jj=["edit", rev("base")])
    pair.op(jj=["prev"], may_fail=True)
    pair.assert_parity()


@pytest.mark.covers("next", "--conflict")
def test_next_conflict_with_edit_jumps_to_the_conflicted_child(
    pair: RepoPair,
) -> None:
    conflict_pair(pair)
    pair.op(jj=["edit", rev("one")])
    pair.op(jj=["next", "--conflict", "--edit"])
    pair.assert_parity()


@pytest.mark.covers("next", "--conflict")
def test_next_conflict_from_a_sibling_line(pair: RepoPair) -> None:
    """Without `--edit` the landing is a new child of the conflicted
    descendant, the same shape plain `next` makes."""
    conflict_pair(pair)
    pair.op(jj=["new", rev("base"), "-m", "side"])
    pair.op(jj=["next", "--conflict"])
    pair.assert_parity()


@pytest.mark.covers("next", "--conflict")
def test_next_conflict_without_a_conflicted_descendant_fails_on_both(
    pair: RepoPair,
) -> None:
    chain(pair)
    pair.op(jj=["next", "--conflict"], may_fail=True)
    pair.assert_parity()


@pytest.mark.covers("prev", "--conflict")
def test_prev_conflict_with_edit_fails_past_clean_ancestors(
    pair: RepoPair,
) -> None:
    """The merge itself is conflicted but it is `@`, not an ancestor,
    and everything behind it is clean: both sides refuse."""
    conflict_pair(pair)
    pair.op(jj=["prev", "--conflict", "--edit"], may_fail=True)
    pair.assert_parity()


@pytest.mark.covers("prev", "--conflict")
def test_prev_conflict_skips_the_parents(pair: RepoPair) -> None:
    """Without `--edit` the parents are context, never candidates: `@`
    is a clean child of the conflicted merge, and both sides refuse
    rather than landing beside it."""
    conflict_pair(pair)
    pair.op(jj=["new", "-m", "after"])
    pair.op(jj=["prev", "--conflict"], may_fail=True)
    pair.assert_parity()


@pytest.mark.covers("next", "--conflict")
def test_next_conflict_skips_the_parents(pair: RepoPair) -> None:
    """Same rule forward: `@` is a clean child of the conflicted merge,
    the only candidate generation is its (clean) children, so both
    sides refuse."""
    conflict_pair(pair)
    pair.op(jj=["new", "-m", "after"])
    pair.op(jj=["next", "--conflict"], may_fail=True)
    pair.assert_parity()


@pytest.mark.covers("prev", "--conflict")
def test_prev_conflict_lands_beside_a_grandparent_conflict(
    pair: RepoPair,
) -> None:
    """Two clean levels above the conflicted merge: the walk reaches
    through them, and the landing is a new child of the merge -- the
    same shape plain `prev` makes."""
    conflict_pair(pair)
    pair.op(jj=["new", "-m", "after"])
    pair.op(jj=["new", "-m", "after2"])
    pair.op(jj=["prev", "--conflict"])
    pair.assert_parity()


def test_next_drops_an_empty_working_copy_and_describes_the_move(pair: RepoPair) -> None:
    """jj checks the new commit out, which abandons an empty,
    undescribed `@`; its operation names both commits."""
    chain(pair)
    pair.op(jj=["new", rev("base")])
    pair.op(jj=["next"])
    pair.assert_parity()
    cli, py = pair.outputs_asymmetric(
        ["op", "log", "--no-graph", "-n", "1", "-T", 'self.description() ++ "\n"'],
        ["op", "log", "--no-graph", "-n", "1", "-T", "{{ description }}"])
    assert cli.startswith("next: ")
    assert py == cli


def test_prev_edits_when_the_config_says_so(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["--config", "ui.movement.edit=true", "prev"])
    pair.assert_parity()
    cli, py = pair.outputs_asymmetric(
        ["op", "log", "--no-graph", "-n", "1", "-T", 'self.description() ++ "\n"'],
        ["op", "log", "--no-graph", "-n", "1", "-T", "{{ description }}"])
    assert "-> editing " in cli
    assert py == cli


@pytest.mark.covers("next", "--conflict")
@pytest.mark.covers("prev", "--conflict")
def test_conflict_rejects_an_offset_on_both(pair: RepoPair) -> None:
    """`--conflict` always means the nearest one; jj refuses it with
    an offset (exit 2, usage error)."""
    chain(pair)
    assert pair.op(jj=["next", "--conflict", "2"], may_fail=True) == 2
    assert pair.op(jj=["prev", "--conflict", "2"], may_fail=True) == 2
    pair.assert_parity()


# -- new: graph insertion -----------------------------------------------


def test_new_insert_after(pair: RepoPair) -> None:
    """`-A` puts the change between its target and that target's
    children, which are rebased onto it."""
    chain(pair)
    pair.op(jj=["new", "--insert-after", rev("one"), "-m", "inserted"])
    pair.assert_parity()


def test_new_insert_before(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["new", "--insert-before", rev("two"), "-m", "inserted"])
    pair.assert_parity()


@pytest.mark.covers("new", "--no-edit", "-m")
def test_new_no_edit_keeps_the_working_copy(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["new", "--no-edit", "-m", "detached"])
    pair.assert_parity()


# -- file commands ------------------------------------------------------


def test_file_list_is_read_only(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["file", "list"])
    pair.assert_parity()


def test_file_show_is_read_only(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["file", "show", "base.txt"])
    pair.assert_parity()


def test_file_annotate_is_read_only(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["file", "annotate", "base.txt"])
    pair.assert_parity()


def test_file_search_is_read_only(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["file", "search", "-p", "base"])
    pair.assert_parity()


@pytest.mark.covers("file chmod")
def test_file_chmod_executable(pair: RepoPair) -> None:
    """The executable bit is part of the git tree, so a divergence here
    changes the commit id."""
    chain(pair)
    pair.op(jj=["file", "chmod", "x", "two.txt"])
    pair.assert_parity()


@pytest.mark.covers("file chmod")
def test_file_chmod_several_paths_one_rewrite(pair: RepoPair) -> None:
    """Every path lands in one commit, not one divergent copy each."""
    chain(pair)
    pair.op(jj=["file", "chmod", "x", "base.txt", "two.txt"])
    pair.assert_parity()


@pytest.mark.covers("file chmod")
def test_file_chmod_back_to_normal(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["file", "chmod", "x", "two.txt"])
    pair.op(jj=["file", "chmod", "n", "two.txt"])
    pair.assert_parity()


@pytest.mark.covers("file edit", "--revision")
def test_file_edit_changes_content(pair: RepoPair) -> None:
    """The editor's saved bytes become the file's new content."""
    chain(pair)
    pair.op(jj=["file", "edit", "--revision", "@", "two.txt"],
            editor_spec={"op": "set", "value": "edited\n"})
    pair.assert_parity()


@pytest.mark.covers("file edit", "-r")
def test_file_edit_saving_unchanged_is_a_no_op(pair: RepoPair) -> None:
    """Saving without changes prints `Nothing changed` and writes no
    commit -- the head operation is the same afterwards, on both
    sides."""
    chain(pair)
    before_cli = pair.op_id("cli", 0)
    before_py = pair.op_id("py", 0)
    pair.op(jj=["file", "edit", "-r", "@", "two.txt"],
            editor_spec={"op": "set", "value": "two\n"})
    assert pair.op_id("cli", 0) == before_cli
    assert pair.op_id("py", 0) == before_py
    pair.assert_parity()


@pytest.mark.covers("file edit")
def test_file_edit_creates_a_missing_file(pair: RepoPair) -> None:
    """Editing a path the revision does not have starts the editor
    empty; saving creates the file."""
    chain(pair)
    pair.op(jj=["file", "edit", "three.txt"],
            editor_spec={"op": "create", "value": "three\n"})
    pair.assert_parity()


@pytest.mark.covers("file edit")
def test_file_edit_empty_save_still_creates_the_file(pair: RepoPair) -> None:
    """Saving the empty seed for a missing path creates an empty file
    rather than reporting `Nothing changed`."""
    chain(pair)
    pair.op(jj=["file", "edit", "three.txt"],
            editor_spec={"op": "create", "value": ""})
    pair.assert_parity()


@pytest.mark.covers("file edit")
def test_file_edit_round_trips_binary(pair: RepoPair) -> None:
    """Non-UTF8 bytes survive the editor round trip instead of
    crashing it."""
    chain(pair)
    pair.op(files={"bin.dat": b"\x00\x01\x02\n"}, jj=["status"])
    pair.op(jj=["file", "edit", "bin.dat"],
            editor_spec={"op": "append", "value": "\x03\n"})
    pair.assert_parity()


@pytest.mark.covers("file edit")
def test_file_edit_resolves_a_conflict(pair: RepoPair) -> None:
    """Marker text materializes in the editor; saving it resolved
    resolves the path on both sides."""
    conflict_pair(pair)
    pair.op(jj=["file", "edit", "f.txt"],
            editor_spec={"op": "set", "value": "ONE\nline2\n"})
    pair.assert_parity()


@pytest.mark.covers("file edit", "--restore-descendants")
def test_file_edit_restore_descendants(pair: RepoPair) -> None:
    """`--restore-descendants` reparents rather than rebases whatever
    follows the edited revision."""
    chain(pair)
    pair.op(jj=["file", "edit", "-r", rev("one"), "one.txt",
                "--restore-descendants"],
            editor_spec={"op": "set", "value": "one edited\n"})
    pair.assert_parity()


@pytest.mark.covers("file edit")
def test_file_edit_directory_is_an_error(pair: RepoPair) -> None:
    """A directory is not editable; both sides refuse without writing."""
    pair.init()
    pair.op(files={"sub/nested.txt": b"nested\n"}, jj=["status"])
    rc = pair.op(jj=["file", "edit", "sub"], may_fail=True)
    assert rc != 0
    pair.assert_parity()


@pytest.mark.covers("file delete")
@pytest.mark.covers("file delete", "--revision")
def test_file_delete_removes_the_file(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["file", "delete", "--revision", "@", "two.txt"])
    pair.assert_parity()


@pytest.mark.covers("file delete")
def test_file_delete_matches_globs(pair: RepoPair) -> None:
    """Filesets are a real language, not just exact paths."""
    chain(pair)
    pair.op(jj=["file", "delete", "glob:*.txt"])
    pair.assert_parity()


@pytest.mark.covers("file delete")
def test_file_delete_unmatched_warns_without_failing(pair: RepoPair) -> None:
    """A pattern matching nothing warns and changes nothing, on both
    sides -- and still exits 0."""
    chain(pair)
    pair.op(jj=["file", "delete", "nope.txt"])
    pair.assert_parity()


@pytest.mark.covers("file delete", "-r")
def test_file_delete_in_another_revision(pair: RepoPair) -> None:
    """Deleting in a parent rebases the children onto the rewritten
    commit."""
    chain(pair)
    pair.op(jj=["file", "delete", "-r", rev("one"), "one.txt"])
    pair.assert_parity()


@pytest.mark.covers("file delete", "--restore-descendants")
def test_file_delete_restore_descendants(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["file", "delete", "-r", rev("one"), "one.txt",
                "--restore-descendants"])
    pair.assert_parity()


@pytest.mark.covers("file track")
def test_file_track_is_a_no_op_by_default(pair: RepoPair) -> None:
    """`snapshot.auto-track` defaults to `all()`, so tracking an already
    tracked path changes nothing."""
    chain(pair)
    pair.op(jj=["file", "track", "two.txt"])
    pair.assert_parity()


@pytest.mark.covers("file track", "--include-ignored")
def test_file_track_an_ignored_path(pair: RepoPair) -> None:
    """The next snapshot takes the forced path into `@`."""
    chain(pair)
    pair.op(files={".gitignore": b"*.log\n", "build.log": b"noise\n"}, jj=["status"])
    pair.op(jj=["file", "track", "--include-ignored", "build.log"])
    pair.op(jj=["status"])
    pair.assert_parity()


def test_file_track_what_auto_track_leaves_out(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["config", "set", "--repo", "snapshot.auto-track", "none()"])
    pair.op(files={"new.txt": b"new\n"}, jj=["status"])
    pair.op(jj=["file", "track", "new.txt"])
    pair.op(jj=["status"])
    pair.assert_parity()


@pytest.mark.covers("file untrack")
def test_file_untrack_an_ignored_path(pair: RepoPair) -> None:
    """`file untrack` drops a path from the tree but leaves it on disk."""
    chain(pair)
    pair.op(files={".gitignore": b"two.txt\n"}, jj=["status"])
    pair.op(jj=["file", "untrack", "two.txt"])
    pair.assert_parity()
    for side in ("cli", "py"):
        assert pair.read_wc_file(side, "two.txt") == b"two\n"


@pytest.mark.covers("file untrack")
def test_file_untrack_refuses_a_tracked_path(pair: RepoPair) -> None:
    """A path that is not ignored comes straight back, so both sides
    must refuse rather than silently doing nothing."""
    chain(pair)
    pair.op(jj=["file", "untrack", "two.txt"], may_fail=True)
    pair.assert_parity()


# -- sparse checkouts ---------------------------------------------------


def test_sparse_list_is_read_only(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["sparse", "list"])
    pair.assert_parity()


@pytest.mark.covers("sparse set", "--add", "--clear")
def test_sparse_set_narrows_the_working_copy(pair: RepoPair) -> None:
    """Narrowing removes paths from disk but not from the commit."""
    chain(pair)
    pair.op(jj=["sparse", "set", "--clear", "--add", "base.txt"])
    pair.assert_parity()


@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("sparse set", "--add", "--clear")
def test_sparse_set_then_edit_only_touches_the_visible_path(pair: RepoPair) -> None:
    """A snapshot taken through a narrowed working copy must not drop the
    paths that are no longer materialized."""
    chain(pair)
    pair.op(jj=["sparse", "set", "--clear", "--add", "base.txt"])
    pair.op(files={"base.txt": b"base edited\n"}, jj=["describe", "-m", "narrow"])
    pair.assert_parity()


@pytest.mark.covers("sparse reset")
@pytest.mark.covers("sparse set", "--add", "--clear")
def test_sparse_reset_restores_everything(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["sparse", "set", "--clear", "--add", "base.txt"])
    pair.op(jj=["sparse", "reset"])
    pair.assert_parity()
    _assert_sparse_parity(pair)


def _assert_sparse_parity(pair: RepoPair) -> None:
    """Sparse patterns are workspace-local, so `assert_parity` cannot
    see them. Compare the recorded patterns and what is on disk."""
    def state(root: Path) -> tuple[str, list[str]]:
        patterns = subprocess.run(
            [pair.jj_bin, "-R", str(root), "--ignore-working-copy",
             "sparse", "list"],
            capture_output=True, text=True, check=True).stdout
        files = sorted(str(p.relative_to(root)) for p in root.rglob("*")
                       if p.is_file() and p.relative_to(root).parts[0]
                       not in (".jj", ".git"))
        return patterns, files
    assert state(pair.py_repo) == state(pair.cli_repo)


@pytest.mark.covers("sparse set", "--add", "--clear", "--remove")
def test_sparse_set_sorts_and_removes(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["sparse", "set", "--clear", "--add", "one.txt",
                "--add", "base.txt", "--add", "base.txt"])
    pair.op(jj=["sparse", "set", "--remove", "one.txt"])
    pair.assert_parity()
    _assert_sparse_parity(pair)


@pytest.mark.covers("sparse edit")
def test_sparse_edit_narrows_the_working_copy(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["sparse", "edit"],
            editor_spec={"op": "set",
                         "value": "one.txt\nJJ: dropped\n\n  base.txt  \n"})
    pair.assert_parity()
    _assert_sparse_parity(pair)


@pytest.mark.covers("sparse edit")
def test_sparse_edit_keeps_the_root_pattern(pair: RepoPair) -> None:
    """The root pattern round-trips through the editor as `.`."""
    chain(pair)
    pair.op(jj=["sparse", "set", "--clear", "--add", "base.txt"])
    pair.op(jj=["sparse", "edit"], editor_spec={"op": "set", "value": ".\n"})
    pair.assert_parity()
    _assert_sparse_parity(pair)


@pytest.mark.covers("sparse edit")
def test_sparse_edit_refuses_a_path_outside_the_repo(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["sparse", "edit"],
            editor_spec={"op": "set", "value": "../outside\n"},
            may_fail=True)
    pair.assert_parity()
    _assert_sparse_parity(pair)


# -- read-only smoke ----------------------------------------------------
#
# These render; they must not perturb the repository while doing it.


@pytest.mark.parametrize(
    "argv",
    [
        ["log"],
        ["diff"],
        ["show"],
        ["status"],
        ["evolog"],
        ["root"],
        ["version"],
        ["git", "root"],
        ["git", "colocation", "status"],
        ["workspace", "list"],
        ["workspace", "root"],
        ["tag", "list"],
        ["config", "get", "user.name"],
    ],
    ids=lambda a: "_".join(a),
)
def test_read_only_command_does_not_perturb_the_repo(pair: RepoPair, argv) -> None:
    chain(pair)
    pair.op(jj=argv)
    pair.assert_parity()


# -- tags ---------------------------------------------------------------
#
# Tags are refs, not part of any commit id, so the harness compares them
# explicitly (`tags` in the extracted per-commit state).


@pytest.mark.covers("bookmark create", "--to")
def test_bookmark_create_by_the_to_spelling(pair: RepoPair) -> None:
    """`create`, `set` and `move` all answer to `--to`, so a reader who
    picks the wrong one of the three does not have to retype it."""
    chain(pair)
    pair.op(jj=["bookmark", "create", "feature", "--to", rev("one")])
    pair.assert_parity()


@pytest.mark.covers("tag set", "-r")
def test_tag_set(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["tag", "set", "v1", "-r", rev("one")])
    pair.assert_parity()


@pytest.mark.covers("tag set", "--revision")
def test_tag_set_by_the_long_revision_spelling(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["tag", "set", "v1", "--revision", rev("one")])
    pair.assert_parity()


@pytest.mark.covers("tag set", "--to")
def test_tag_set_by_the_to_spelling(pair: RepoPair) -> None:
    """`--to` is the same flag under the name `bookmark move` uses, so
    that moving between the three commands needs no retyping."""
    chain(pair)
    pair.op(jj=["tag", "set", "v1", "--to", rev("one")])
    pair.assert_parity()


@pytest.mark.covers("tag set")
def test_tag_set_defaults_to_the_working_copy(pair: RepoPair) -> None:
    """Naming no revision tags `@`."""
    chain(pair)
    pair.op(jj=["tag", "set", "v1"])
    pair.assert_parity()


@pytest.mark.covers("tag set")
def test_tag_set_takes_several_names(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["tag", "set", "v1", "v2", "-r", rev("one")])
    pair.assert_parity()


@pytest.mark.covers("tag delete")
def test_tag_delete(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["tag", "set", "v1", "-r", rev("one")])
    pair.op(jj=["tag", "delete", "v1"])
    pair.assert_parity()


def test_tag_delete_takes_a_glob(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["tag", "set", "v1", "-r", rev("one")])
    pair.op(jj=["tag", "set", "v2", "-r", rev("two")])
    pair.op(jj=["tag", "set", "keep", "-r", rev("two")])
    pair.op(jj=["tag", "delete", "glob:v*"])
    pair.assert_parity()


@pytest.mark.covers("tag set", "--allow-move")
def test_tag_set_then_move(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["tag", "set", "v1", "-r", rev("one")])
    pair.op(jj=["tag", "set", "v1", "--allow-move", "-r", rev("two")])
    pair.assert_parity()


@pytest.mark.covers("tag set", "--allow-move")
def test_remote_bookmarks_ignore_the_git_remote(pair: RepoPair) -> None:
    """A colocated repo exports `main` as `main@git`, and jj leaves the
    `git` remote out of `remote_bookmarks()`. If one side counted it,
    the abandon would remove `one` there and not on the other."""
    chain(pair)
    pair.op(jj=["git", "export"])
    pair.op(jj=["abandon", "remote_bookmarks()"])
    pair.assert_parity()


# -- arrange --------------------------------------------------------------
#
# The TUI itself cannot run here; these cover what both sides decide
# before it opens. pyjjui's own tests drive the screen and the plan.


@pytest.mark.covers("arrange")
def test_arrange_refuses_a_set_with_gaps(pair: RepoPair) -> None:
    chain(pair)
    assert pair.op(jj=["arrange", f"{rev('base')} | {rev('two')}"],
                   may_fail=True) != 0
    pair.assert_parity()


@pytest.mark.covers("arrange", "-r")
def test_arrange_with_nothing_to_arrange(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["arrange", "-r", "none()"])
    pair.assert_parity()


@pytest.mark.covers("arrange")
def test_arrange_refuses_an_immutable_target(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["tag", "set", "v1", "-r", rev("one")])
    assert pair.op(jj=["arrange", rev("one")], may_fail=True) != 0
    pair.assert_parity()


def test_tag_set_refuses_to_move_without_the_flag(pair: RepoPair) -> None:
    """A tag is meant to stay put: moving it needs `--allow-move`."""
    chain(pair)
    pair.op(jj=["tag", "set", "v1", "-r", rev("one")])
    pair.op(jj=["tag", "set", "v1", "-r", rev("two")], may_fail=True)
    pair.assert_parity()


# -- workspaces ---------------------------------------------------------
#
# Workspace paths are given relative to the repo, so the same argv works
# on both sides even though the two repos live in different directories.
# `working_copies` in the extracted state carries the workspace names.


@pytest.mark.covers("workspace add", "--name")
def test_workspace_add(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["workspace", "add", "--name", "second", "../second"])
    pair.assert_parity()


@pytest.mark.covers("workspace add")
def test_workspace_add_starts_on_the_closest_immutable_ancestor(pair: RepoPair) -> None:
    """Since jj 0.48 the default parents are `revsets.workspace-add`,
    `heads(::@ & immutable())`: here 'one', not the working copy's
    parent 'two'."""
    chain(pair)
    pair.add_config(f"[revset-aliases]\n'immutable_heads()' = '{rev('one')}'")
    pair.op(jj=["workspace", "add", "--name", "second", "../second"])
    pair.assert_parity()


@pytest.mark.covers("workspace add")
def test_workspace_add_reads_revsets_workspace_add(pair: RepoPair) -> None:
    chain(pair)
    pair.add_config("[revsets]\nworkspace-add = '@-'")
    pair.op(jj=["workspace", "add", "--name", "second", "../second"])
    pair.assert_parity()


@pytest.mark.covers("workspace add")
def test_workspace_add_refuses_an_empty_default(pair: RepoPair) -> None:
    chain(pair)
    pair.add_config("[revsets]\nworkspace-add = 'none()'")
    assert pair.op(jj=["workspace", "add", "--name", "second", "../second"],
                   may_fail=True) != 0
    pair.assert_parity()


@pytest.mark.covers("workspace add", "--name")
@pytest.mark.covers("workspace forget")
def test_workspace_add_then_forget(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["workspace", "add", "--name", "second", "../second"])
    pair.op(jj=["workspace", "forget", "second"])
    pair.assert_parity()


def _second_git_file(pair: RepoPair, side: str) -> Path:
    """The `.git` entry a colocated second workspace carries -- a file
    linking the Git worktree, never a directory. Only its existence is
    asserted: the content embeds absolute paths, which differ per side
    by construction."""
    root = pair.cli_repo if side == "cli" else pair.py_repo
    return root.parent / "second" / ".git"


def _second_git_state(pair: RepoPair, side: str) -> dict:
    """What Git itself sees in the second workspace. `assert_parity`
    reads only jj's view, so an unborn HEAD or an empty index here
    compares equal without this."""
    root = _second_git_file(pair, side).parent

    def git(*argv: str) -> str:
        # No `check`: an unborn HEAD fails `rev-parse` and must read as "".
        return subprocess.run(["git", "-C", str(root), *argv],
                              capture_output=True, text=True).stdout.strip()

    return {
        "head": git("rev-parse", "--verify", "--quiet", "HEAD^{commit}"),
        "worktree": Path(git("rev-parse", "--git-dir")).name,
        "status": git("status", "--porcelain"),
    }


def _assert_second_git_parity(pair: RepoPair) -> None:
    cli = _second_git_state(pair, "cli")
    assert cli["head"] and cli["worktree"] == "second"
    assert _second_git_state(pair, "py") == cli


@pytest.mark.covers("workspace add", "--colocate")
def test_workspace_add_colocate_creates_a_git_worktree(pair: RepoPair) -> None:
    """`--colocate` puts a Git worktree beside the new workspace, so
    git-native tools see a repository there too."""
    chain(pair)
    # `-r @-`: jj 0.48's default parent here is the root, and a worktree
    # on the root has no HEAD to compare.
    pair.op(jj=["workspace", "add", "--name", "second", "--colocate",
                "-r", "@-", "../second"])
    assert _second_git_file(pair, "cli").is_file()
    assert _second_git_file(pair, "py").is_file()
    _assert_second_git_parity(pair)
    pair.assert_parity()


@pytest.mark.covers("workspace add", "--no-colocate")
def test_workspace_add_no_colocate_creates_no_worktree(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["workspace", "add", "--name", "second", "--no-colocate",
                "../second"])
    assert not _second_git_file(pair, "cli").exists()
    assert not _second_git_file(pair, "py").exists()
    pair.assert_parity()


def test_workspace_add_colocates_by_default(pair: RepoPair) -> None:
    """No flag: a worktree is created when the current workspace is
    itself colocated and `git.colocate` (true by default) says so."""
    chain(pair)
    pair.op(jj=["workspace", "add", "--name", "second", "-r", "@-", "../second"])
    assert _second_git_file(pair, "cli").is_file()
    assert _second_git_file(pair, "py").is_file()
    _assert_second_git_parity(pair)
    pair.assert_parity()


@pytest.mark.covers("workspace rename")
def test_workspace_rename(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["workspace", "rename", "renamed"])
    pair.assert_parity()


@pytest.mark.covers("workspace remove")
def test_workspace_remove_deletes_the_directory(pair: RepoPair) -> None:
    """Uncommitted work in the removed workspace survives as a new child
    of its `@`, described `SNAPSHOT OF REMOVED WORKSPACE`, made visible
    by the removal's own operation. Its commit id pins tree, parent,
    description and timestamps, so `assert_parity` covers all four."""
    chain(pair)
    pair.op(jj=["workspace", "add", "--name", "second", "../second"])
    pair.op(files={"../second/late.txt": b"late\n"},
            jj=["util", "exec", "--", sys.executable, "-c", "pass"])
    pair.op(jj=["workspace", "remove", "second"])
    worktrees = [_git_out(repo, "worktree", "list") for repo in (pair.cli_repo, pair.py_repo)]
    assert [len(listed.splitlines()) for listed in worktrees] == [1, 1], worktrees
    out = pair.assert_output(
        ["file", "show", "-r",
         'description(substring:"SNAPSHOT OF REMOVED WORKSPACE `second`")',
         "late.txt"])
    assert "late" in out
    pair.assert_parity()


@pytest.mark.covers("workspace remove")
def test_workspace_remove_unknown_name_changes_nothing(pair: RepoPair) -> None:
    """An unknown name warns and changes nothing, and still exits 0."""
    chain(pair)
    pair.op(jj=["workspace", "remove", "nope"])
    pair.assert_parity()


@pytest.mark.covers("workspace remove")
def test_workspace_remove_main_workspace_is_an_error(pair: RepoPair) -> None:
    """The repository lives inside the main workspace, so removing it
    would destroy the repository itself. Both sides refuse."""
    chain(pair)
    rc = pair.op(jj=["workspace", "remove", "default"], may_fail=True)
    assert rc != 0
    pair.assert_parity()


@pytest.mark.covers("workspace add", "-r")
def test_workspace_add_at_a_named_revision(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["workspace", "add", "--name", "second", "-r", rev("one"),
                "../second"])
    pair.assert_parity()


@pytest.mark.covers("workspace add", "--sparse-patterns")
def test_workspace_add_revision_with_sparse_patterns(pair: RepoPair) -> None:
    """A narrowed checkout of another revision: the new workspace holds
    that revision's files under those patterns, on both sides."""
    chain(pair)
    pair.op(jj=["workspace", "add", "--name", "second", "-r", rev("one"),
                "--sparse-patterns", "full", "../second"])
    pair.op(files={"../second/late.txt": b"late\n"}, jj=["status"],
            cwd="../second")
    pair.assert_parity()


@pytest.mark.covers("workspace add", "--revision")
def test_workspace_add_by_the_long_revision_spelling(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["workspace", "add", "--name", "second", "--revision",
                rev("one"), "../second"])
    pair.assert_parity()


@pytest.mark.covers("workspace add", "-m")
def test_workspace_add_with_a_description(pair: RepoPair) -> None:
    """The new workspace's working-copy commit takes the message, which
    is what stops it being discarded the moment it stops being `@`."""
    chain(pair)
    pair.op(jj=["workspace", "add", "--name", "second", "-m", "second work",
                "../second"])
    pair.assert_parity()


@pytest.mark.covers("workspace add", "--message")
def test_workspace_add_joins_message_paragraphs(pair: RepoPair) -> None:
    """`-m` repeats, and the paragraphs join with a blank line between."""
    chain(pair)
    pair.op(jj=["workspace", "add", "--name", "second",
                "--message", "first", "--message", "second", "../second"])
    pair.assert_parity()


@pytest.mark.covers("workspace add", "--sparse-patterns")
def test_workspace_add_with_empty_sparse_patterns(pair: RepoPair) -> None:
    """`--sparse-patterns empty` gives the new workspace no path at all,
    so nothing written there is snapshotted -- where `full` would take
    the file into the workspace's own working-copy commit."""
    chain(pair)
    pair.op(jj=["workspace", "add", "--name", "second",
                "--sparse-patterns", "empty", "../second"])
    pair.op(files={"../second/loose.txt": b"loose\n"}, jj=["status"],
            cwd="../second")
    pair.assert_parity()


@pytest.mark.covers("workspace add", "--sparse-patterns")
def test_workspace_add_with_full_sparse_patterns(pair: RepoPair) -> None:
    """The other side of it: an unrestricted workspace snapshots the
    file, so its working-copy commit is a different one."""
    chain(pair)
    pair.op(jj=["workspace", "add", "--name", "second",
                "--sparse-patterns", "full", "../second"])
    pair.op(files={"../second/loose.txt": b"loose\n"}, jj=["status"],
            cwd="../second")
    pair.assert_parity()


# -- git refs and remote-tracking bookmarks -----------------------------
#
# `git export`/`import` move refs inside the backing git repository, and
# refs are not part of any commit id. These scenarios therefore compare
# the git refs directly, on top of the usual repository comparison.


def git_refs(pair: RepoPair, side: str) -> dict[str, str]:
    """Every ref in one side's backing git repository.

    Read-only git against the path `jj git root` reports -- the parity
    harness never writes through git.
    """
    repo = pair.cli_repo if side == "cli" else pair.py_repo
    root = subprocess.run(
        [pair.jj_bin, "-R", str(repo), "--no-pager", "git", "root"],
        capture_output=True, text=True, check=True, cwd=str(repo),
    ).stdout.strip()
    out = subprocess.run(
        ["git", "-C", root, "for-each-ref", "--format=%(refname) %(objectname)"],
        capture_output=True, text=True, check=True,
    ).stdout
    return dict(line.split(" ", 1) for line in out.splitlines() if line)


def assert_ref_parity(pair: RepoPair) -> None:
    cli, py = git_refs(pair, "cli"), git_refs(pair, "py")
    assert cli == py, f"git refs diverged:\ncli: {cli}\npy:  {py}"


@pytest.mark.covers("git export")
def test_git_export_writes_bookmarks_as_git_refs(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["git", "export"])
    pair.assert_parity()
    assert_ref_parity(pair)
    assert any(name.startswith("refs/heads/main") for name in git_refs(pair, "cli"))


@pytest.mark.covers("git export")
@pytest.mark.covers("git import")
def test_git_import_after_export_is_a_no_op(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["git", "export"])
    pair.op(jj=["git", "import"])
    pair.assert_parity()
    assert_ref_parity(pair)


@pytest.mark.covers("bookmark delete")
@pytest.mark.covers("git export")
def test_git_export_after_bookmark_delete(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["git", "export"])
    pair.op(jj=["bookmark", "delete", "main"])
    pair.op(jj=["git", "export"])
    pair.assert_parity()
    assert_ref_parity(pair)
    assert not any(n.startswith("refs/heads/main") for n in git_refs(pair, "cli"))


@pytest.mark.covers("git colocation enable")
def test_git_colocation_enable(pair: RepoPair) -> None:
    """Colocation puts a real `.git` beside `.jj`, so git refs must match
    afterwards too.

    Both repos are colocated already -- that is what `git init` does
    now -- so this is the no-op path: both sides say so and change
    nothing. `test_git_colocation_disable_then_enable` converts.
    """
    chain(pair)
    pair.op(jj=["git", "colocation", "enable"])
    pair.assert_parity()
    assert_ref_parity(pair)


@pytest.mark.covers("git colocation disable")
@pytest.mark.covers("git colocation enable")
def test_git_colocation_enable_then_disable(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["git", "colocation", "enable"])
    pair.op(jj=["git", "colocation", "disable"])
    for root in (pair.cli_repo, pair.py_repo):
        assert not (root / ".git").exists()
        assert not (root / ".jj" / ".gitignore").exists()
    pair.assert_parity()
    pair.op(jj=["git", "colocation", "status"])


@pytest.mark.covers("git colocation disable")
@pytest.mark.covers("git colocation enable")
def test_git_colocation_disable_then_enable(pair: RepoPair) -> None:
    """The round trip back: `.git` moves out of the store again, and
    HEAD and the index match `@-` the way jj leaves them."""
    chain(pair)
    pair.op(jj=["git", "colocation", "disable"])
    pair.op(jj=["git", "colocation", "enable"])
    for root in (pair.cli_repo, pair.py_repo):
        assert (root / ".git").is_dir()
    pair.assert_parity()
    assert_ref_parity(pair)
    pair.op(jj=["git", "colocation", "status"])


@pytest.mark.covers("bookmark track")
@pytest.mark.covers("bookmark untrack")
@pytest.mark.covers("git fetch")
def test_bookmark_track_and_untrack_a_remote_bookmark(pair: RepoPair) -> None:
    """A fetched bookmark starts untracked; tracking it makes the local
    name follow the remote one."""
    base = Path(tempfile.mkdtemp())
    try:
        remote = _make_bare_remote(base)
        pair.init()
        pair.op(jj=["git", "remote", "add", "origin", str(remote)])
        pair.op(jj=["git", "fetch"])
        pair.op(jj=["bookmark", "untrack", "main@origin"])
        pair.assert_parity()
        pair.op(jj=["bookmark", "track", "main@origin"])
        pair.assert_parity()
    finally:
        shutil.rmtree(str(base), ignore_errors=True)


#: Name arguments jj's string expressions select with, over the
#: bookmarks `main`, `feat-a`, `feat-b` and `old`.
NAME_PATTERNS = (
    ["feat-a"], ["feat-*"], ["glob:FEAT-*"], ["glob-i:FEAT-*"], ["exact:old"],
    ["substring:eat"], ['regex:"^feat-[ab]$"'], ["feat-* | old"],
    ["feat-* ~ feat-b"], ["~main"], ["missing", "old"], ['"feat-a"'],
)


def _named_bookmarks(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "create", "feat-a", "feat-b", "old", "-r", rev("one")])


@pytest.mark.parametrize("names", NAME_PATTERNS, ids=" ".join)
@pytest.mark.parametrize("argv", [
    ["bookmark", "delete"], ["bookmark", "forget"],
    ["bookmark", "move", "--to", rev("two")],
    ["bookmark", "advance", "--to", rev("two")],
], ids=lambda a: a[1])
def test_name_patterns_select_as_jj_does(pair: RepoPair, argv, names) -> None:
    _named_bookmarks(pair)
    pair.op(jj=[*argv, *names])
    assert ("No matching" in pair.stderr[0]) == ("No matching" in pair.stderr[1])
    pair.assert_parity()


@pytest.mark.parametrize("names", NAME_PATTERNS, ids=" ".join)
def test_a_listing_reads_the_same_patterns(pair: RepoPair, names) -> None:
    _named_bookmarks(pair)
    pair.assert_output(["bookmark", "list", *names])


@pytest.mark.parametrize("argv", [
    ["bookmark", "delete", "a |"], ["bookmark", "list", "nope:x"],
    ["bookmark", "track", "main", "main@origin"],
    ["bookmark", "track", "main@origin", "--remote", "origin"],
], ids=" ".join)
def test_a_bad_name_pattern_is_refused(pair: RepoPair, argv) -> None:
    chain(pair)
    assert pair.op(jj=argv, may_fail=True) in (1, 2)
    pair.assert_parity()


@pytest.mark.parametrize("argv", [
    ["log", "-r", "a |"], ["log", "-r", "@ ^"], ["log", "-r", "ancestor(@)"],
    ["log", "-r", "ancestors()"], ["log", "-r", "description(nope:x)"],
    ["log", "-r", "files(nope:x)"], ["log", "-r", "a && b"],
    ["file", "list", "a |"], ["file", "list", "nope:x"], ["file", "list", "al()"],
    ["file", "list", "../../x"],
], ids=" ".join)
def test_what_does_not_parse_is_explained(pair: RepoPair, argv) -> None:
    chain(pair)
    pair.op(jj=argv, may_fail=True)


@pytest.mark.parametrize("argv", [
    ["untrack", "main"], ["untrack", "m*"], ["untrack", "main", "--remote", "ori*"],
    ["untrack", "missing"], ["untrack", "main", "--remote", "nowhere"],
    ["untrack", "main@origin", "gone@origin"], ["track", "local"], ["track", "*"],
], ids=" ".join)
def test_track_selects_remote_refs_by_pattern(pair: RepoPair, deep_remote, argv) -> None:
    pair.init()
    pair.op(jj=["git", "remote", "add", "origin", str(deep_remote)])
    pair.op(jj=["git", "fetch"])
    pair.op(jj=["bookmark", "create", "local"])
    pair.op(jj=["bookmark", *argv])
    assert pair.stderr[0].replace("`jj ", "`pyjj ") == pair.stderr[1]
    pair.assert_parity()


@pytest.mark.covers("bookmark advance")
def test_bookmark_advance_moves_to_the_working_copy_parent(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "advance", "main"])
    pair.assert_parity()


def test_bookmark_advance_without_names_takes_the_nearest(pair: RepoPair) -> None:
    """No names: jj moves the bookmarks `revsets.bookmark-advance-from`
    finds below the target, and names them in its operation."""
    chain(pair)
    pair.op(jj=["bookmark", "advance", "--to", rev("two")])
    pair.assert_parity()
    cli, py = pair.outputs_asymmetric(
        ["op", "log", "--no-graph", "-n", "1", "-T", 'self.description() ++ "\n"'],
        ["op", "log", "--no-graph", "-n", "1", "-T", "{{ description }}"])
    assert cli.startswith("point bookmark main to commit ")
    assert py == cli


def test_bookmark_advance_refuses_sideways(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "create", "side", "-r", rev("two")])
    pair.op(jj=["bookmark", "advance", "side", "--to", rev("base")], may_fail=True)
    pair.assert_parity()
    pair.op(jj=["bookmark", "advance", "glob:s*", "--to", rev("base")], may_fail=True)
    pair.assert_parity()


# -- global options -----------------------------------------------------


@pytest.mark.covers("describe", "-m")
@pytest.mark.parametrize(
    "argv",
    [
        ["status", "--no-pager"],
        ["--no-pager", "status"],
        ["log", "--color", "never"],
        ["log", "--color=never"],
        ["status", "--quiet"],
        ["describe", "--no-pager", "-m", "renamed"],
    ],
    ids=lambda a: "_".join(a).replace("-", ""),
)
def test_display_only_global_options_are_accepted(pair: RepoPair, argv) -> None:
    """jj takes its global options anywhere on the command line. These
    four change only what is printed, so both sides must accept them and
    end up with the same repository."""
    chain(pair)
    pair.op(jj=argv)
    pair.assert_parity()


# -- abandon and duplicate placement ------------------------------------


def test_abandon_retain_bookmarks(pair: RepoPair) -> None:
    """Without the flag jj deletes a bookmark on an abandoned commit;
    with it, the bookmark moves to the parent."""
    chain(pair)
    pair.op(jj=["abandon", "--retain-bookmarks", rev("one")])
    pair.assert_parity()


def test_abandon_restore_descendants(pair: RepoPair) -> None:
    """The descendants keep their trees verbatim; a plain abandon would
    replay each one's diff against its new parent instead."""
    chain(pair)
    pair.op(jj=["abandon", "--restore-descendants", rev("one")])
    pair.assert_parity()


@pytest.mark.covers("describe", "-m")
@pytest.mark.covers("new", "-m")
def test_abandon_restore_descendants_with_a_conflicting_change(
    pair: RepoPair,
) -> None:
    """Where a rebase would have to merge, reparenting simply keeps the
    child's own content -- so the two modes give different trees."""
    pair.init()
    pair.op(files={"a.txt": b"base\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "one"])
    pair.op(files={"a.txt": b"one\n"}, jj=["status"])
    pair.op(jj=["new", "-m", "two"])
    pair.op(files={"a.txt": b"two\n"}, jj=["status"])
    pair.op(jj=["abandon", "--restore-descendants", rev("one")])
    pair.assert_parity()


@pytest.mark.covers("duplicate", "--onto")
def test_duplicate_onto_another_revision(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["duplicate", rev("two"), "--onto", rev("base")])
    pair.assert_parity()


@pytest.mark.covers("duplicate", "--insert-after")
def test_duplicate_insert_after(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["duplicate", rev("two"), "--insert-after", rev("base")])
    pair.assert_parity()


@pytest.mark.covers("duplicate", "--insert-before")
def test_duplicate_insert_before(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["duplicate", rev("base"), "--insert-before", rev("two")])
    pair.assert_parity()


# -- --stat ---------------------------------------------------------------


def test_log_stat(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["log", "--stat"])
    pair.assert_parity()


def test_log_stat_no_graph(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["log", "--stat", "--no-graph"])
    pair.assert_parity()


@pytest.mark.covers("describe", "-m")
def test_log_stat_over_a_binary_file(pair: RepoPair) -> None:
    """A NUL in the first bytes makes it binary, and it has no lines."""
    pair.init()
    pair.op(files={"a.bin": b"\x00\x01\x02"}, jj=["describe", "-m", "one"])
    pair.op(jj=["log", "--stat"])
    pair.assert_parity()


def test_diff_stat(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["diff", "--stat"])
    pair.assert_parity()


def test_diff_stat_from_and_to(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["diff", "--stat", "--from", rev("base"), "--to", rev("two")])
    pair.assert_parity()


def test_show_stat(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["show", "--stat", rev("one")])
    pair.assert_parity()


@pytest.mark.covers("config gc")
def test_config_gc_with_nothing_to_collect(pair: RepoPair) -> None:
    """Both repos still exist, so neither side has a leftover config."""
    chain(pair)
    pair.op(jj=["config", "gc"])
    pair.assert_parity()


# -- behaviour-changing global options -----------------------------------


def test_ignore_working_copy_skips_the_snapshot(pair: RepoPair) -> None:
    """The new file stays out of every commit: no snapshot, no operation.

    Without the flag, `status` would have absorbed it into `@`."""
    chain(pair)
    pair.op(files={"unsnapshotted.txt": b"dirty\n"},
            jj=["--ignore-working-copy", "status"])
    pair.assert_parity()


def test_ignore_working_copy_before_a_write(pair: RepoPair) -> None:
    """A write command must not snapshot either.

    This checks the first half only. The second -- not updating the
    working copy afterwards -- leaves the same bytes on disk here, so
    the harness cannot tell it apart."""
    chain(pair)
    pair.op(files={"unsnapshotted.txt": b"dirty\n"},
            jj=["--ignore-working-copy", "describe", "-m", "renamed"])
    pair.assert_parity()


def test_ignore_working_copy_exports_no_git_refs(pair: RepoPair) -> None:
    """Since jj 0.48 the flag also leaves git's refs and HEAD alone in a
    colocated repo: `main@git` stays on 'one' while `main` moves."""
    chain(pair)
    pair.op(jj=["--ignore-working-copy", "bookmark", "set", "main",
                "-r", rev("two")])
    pair.assert_parity()


def test_at_operation_reads_a_past_view(pair: RepoPair) -> None:
    """Op ids differ between the repos, so each side names its own."""
    chain(pair)
    pair.op(
        jj=["--at-operation", pair.op_id("cli", 2), "log"],
        py=["--at-operation", pair.op_id("py", 2), "log"],
    )
    pair.assert_parity()


def test_at_op_equals_form(pair: RepoPair) -> None:
    """`--at-op=<id>` is the short spelling of the same option."""
    chain(pair)
    pair.op(
        jj=[f"--at-op={pair.op_id('cli', 2)}", "status"],
        py=[f"--at-op={pair.op_id('py', 2)}", "status"],
    )
    pair.assert_parity()


# -- util ---------------------------------------------------------------


@pytest.mark.covers("util gc")
def test_util_gc_leaves_the_repo_alone(pair: RepoPair) -> None:
    """The default keeps everything written in the last two weeks, so a
    fresh repo loses nothing."""
    chain(pair)
    pair.op(jj=["util", "gc"])
    pair.assert_parity()


@pytest.mark.covers("util gc", "--expire")
def test_util_gc_expire_now(pair: RepoPair) -> None:
    """`--expire=now` drops the grace period, so the sweep runs for real.

    What it collects is unreachable by definition, so this cannot claim
    the objects went -- `_extract_repo` only sees visible ones. The claim
    is the one the op-read family makes: both sides exit 0 and the
    visible repository is untouched."""
    chain(pair)
    pair.op(jj=["util", "gc", "--expire", "now"])
    pair.assert_parity()


def test_util_backend_name(pair: RepoPair) -> None:
    """Both repos are Git-backed, so both print the same name."""
    chain(pair)
    pair.op(jj=["util", "backend", "name"])
    pair.assert_parity()


def test_util_exec_runs_a_command(pair: RepoPair) -> None:
    """`util exec` does not snapshot, so a dirty working copy stays
    dirty on both sides."""
    chain(pair)
    pair.op(files={"unsnapshotted.txt": b"dirty\n"},
            jj=["util", "exec", "--", sys.executable, "-c", "pass"])
    pair.assert_parity()


def test_util_exec_propagates_the_exit_status(pair: RepoPair) -> None:
    """jj exits with the child's own status, so a failure is not jj's."""
    chain(pair)
    pair.op(jj=["util", "exec", "--", sys.executable, "-c",
                "raise SystemExit(3)"],
            may_fail=True)
    pair.assert_parity()


@pytest.mark.covers("util snapshot")
def test_util_snapshot_with_a_dirty_working_copy(pair: RepoPair) -> None:
    """A changed file makes the snapshot real on both sides."""
    chain(pair)
    pair.op(files={"late.txt": b"late\n"}, jj=["util", "snapshot"])
    pair.assert_parity()


@pytest.mark.covers("util snapshot")
def test_util_snapshot_with_a_clean_working_copy(pair: RepoPair) -> None:
    """Nothing moved, so nothing is written and no operation is made."""
    chain(pair)
    pair.op(jj=["util", "snapshot"])
    pair.assert_parity()


@pytest.mark.covers("util gc", "--expire")
def test_util_gc_rejects_other_expire_values(pair: RepoPair) -> None:
    """jj accepts only the literal `now`."""
    chain(pair)
    pair.op(jj=["util", "gc", "--expire", "1h"], may_fail=True)
    pair.assert_parity()


@pytest.mark.covers("util diff")
def test_util_diff_compares_disk_files(pair: RepoPair) -> None:
    """The default color-words format names the after path, with the
    rename arrow when the two paths differ."""
    chain(pair)
    out = pair.assert_output(["util", "diff", "one.txt", "two.txt"])
    assert "Modified two.txt (one.txt => two.txt):" in out


@pytest.mark.covers("util diff", "--git")
def test_util_diff_git_format(pair: RepoPair) -> None:
    chain(pair)
    out = pair.assert_output(["util", "diff", "--git", "one.txt", "two.txt"])
    assert out.startswith("diff --git a/one.txt b/two.txt\n")


@pytest.mark.covers("util diff", "--color-words")
def test_util_diff_color_words_format(pair: RepoPair) -> None:
    chain(pair)
    pair.assert_output(["util", "diff", "--color-words",
                        "one.txt", "two.txt"])


@pytest.mark.covers("util diff", "--context")
def test_util_diff_context_lines(pair: RepoPair) -> None:
    chain(pair)
    pair.op(files={"long1.txt": b"a\nb\nc\nd\ne\nf\ng\n",
                   "long2.txt": b"a\nb\nc\nD\ne\nf\ng\n"},
            jj=["status"])
    out = pair.assert_output(["util", "diff", "--git", "--context", "1",
                              "long1.txt", "long2.txt"])
    assert "@@ -3,3 +3,3 @@" in out
    pair.assert_parity()


@pytest.mark.covers("util diff", "-w")
@pytest.mark.covers("util diff", "--ignore-all-space")
@pytest.mark.covers("util diff", "-b")
@pytest.mark.covers("util diff", "--ignore-space-change")
@pytest.mark.covers("util diff", "--tool")
def test_util_diff_whitespace_and_tool_flags(pair: RepoPair) -> None:
    """`-w`/`-b` (either spelling) hide whitespace-only changes from
    the `--git` hunks; color-words renders them however the flags read
    (identically on both sides, which is what that half asserts); an
    external `--tool` prints nothing, since there is no repository
    content to materialize for it."""
    chain(pair)
    pair.op(files={"tab1.txt": b"a b\n", "tab2.txt": b"a\tb\n",
                   "dbl1.txt": b"a  b\n", "dbl2.txt": b"a b\n"},
            jj=["status"])
    for argv in (["util", "diff", "--git", "-w", "tab1.txt", "tab2.txt"],
                 ["util", "diff", "--git", "--ignore-all-space",
                  "tab1.txt", "tab2.txt"],
                 ["util", "diff", "--git", "-b", "dbl1.txt", "dbl2.txt"],
                 ["util", "diff", "--git", "--ignore-space-change",
                  "dbl1.txt", "dbl2.txt"]):
        # The header prints; the whitespace-only hunks do not.
        out = pair.assert_output(argv)
        assert "@@" not in out
        assert out.startswith(f"diff --git a/{argv[-2]} b/{argv[-1]}\n")
    pair.assert_output(["util", "diff", "-w", "tab1.txt", "tab2.txt"])
    pair.assert_output(["util", "diff", "-b", "dbl1.txt", "dbl2.txt"])
    assert pair.assert_output(["util", "diff", "--tool", "false",
                               "one.txt", "two.txt"]) == ""
    pair.assert_parity()


@pytest.mark.covers("util diff")
def test_util_diff_identical_files_print_nothing(pair: RepoPair) -> None:
    chain(pair)
    assert pair.assert_output(["util", "diff", "one.txt", "one.txt"]) == ""


@pytest.mark.covers("util diff")
def test_util_diff_missing_file_is_an_error(pair: RepoPair) -> None:
    """An unreadable path fails on both sides without touching the repo."""
    chain(pair)
    pair.assert_output(["util", "diff", "one.txt", "nope.txt"],
                       may_fail=True)
    pair.assert_parity()


# -- the root commit is immutable ---------------------------------------
#
# `root()` is the one commit that is immutable in every repository,
# including a local one with no remote where `trunk()` collapses to
# `root()`. jj refuses to rewrite it. jj_lib does not: it asserts, and an
# assertion inside a native extension aborts the process instead of
# raising, so pyjj has to refuse before the call. Each scenario asserts
# both sides fail and neither writes anything.

ROOT_REWRITE_ARGV = [
    ["describe", "-r", "root()", "-m", "nope"],
    ["abandon", "root()"],
    ["abandon", "--restore-descendants", "root()"],
    ["squash", "--into", "root()"],
    ["duplicate", "root()"],
    ["split", "-r", "root()", "base.txt"],
    ["rebase", "-r", "root()", "-d", "@"],
    ["metaedit", "-r", "root()", "--author", "Someone <someone@example.com>"],
    ["edit", "root()"],
    ["restore", "--into", "root()"],
    ["run", "-r", "root()", "true"],
    ["simplify-parents", "-r", "root()"],
    ["fix", "-s", "root()"],
    ["unsign", "-r", "root()"],
]
#
# `parallelize root()` is missing on purpose: the pinned jj panics on it.
# `parallelize` is the one rewrite command whose check covers only the
# commits whose parents change, and the root has none, so the argv
# reaches a `jj_lib` assertion. There is nothing to compare against.


@pytest.mark.covers("split", "-r")
@pytest.mark.covers("simplify-parents", "-r")
@pytest.mark.covers("fix", "-s")
@pytest.mark.covers("unsign", "-r")
@pytest.mark.covers("abandon", "--restore-descendants")
@pytest.mark.parametrize("argv", ROOT_REWRITE_ARGV, ids=lambda a: "_".join(a)[:40])
def test_rewriting_the_root_commit_must_fail(pair: RepoPair, argv) -> None:
    chain(pair)
    # State parity alone would pass a command that changed nothing and
    # still exited 0, which is exactly the bug this guards. `op()` returns
    # the pyjj-cli side's exit code; jj's side stays covered by the state
    # comparison.
    assert pair.op(jj=argv, may_fail=True) != 0
    pair.assert_parity()


# -- immutable commits ---------------------------------------------------
#
# `immutable()` is `present(trunk()) | tags() | untracked_remote_bookmarks()`.
# In a local repo with no remote, `trunk()` collapses to the root, so a
# tag is the only way to make a real commit immutable. Every scenario
# below tags `one`, which puts `base` and `one` out of reach and leaves
# `two` writable.


TAGGED_REWRITE_ARGV = [
    ["describe", "-r", rev("one"), "-m", "nope"],
    ["abandon", rev("one")],
    ["squash", "--into", rev("one")],
    ["squash", "--from", rev("one")],
    ["rebase", "-r", rev("one"), "-d", "root()"],
    ["rebase", "-s", rev("one"), "-d", "root()"],
    ["edit", rev("one")],
    ["restore", "--into", rev("one")],
    ["metaedit", "-r", rev("one"), "--author", "Someone <someone@example.com>"],
    ["run", "-r", rev("one"), "true"],
]


@pytest.mark.covers("describe", "-m", "-r")
@pytest.mark.covers("abandon")
@pytest.mark.covers("squash", "--into", "--from")
@pytest.mark.covers("rebase", "-r", "-s")
@pytest.mark.covers("edit")
@pytest.mark.covers("restore", "--into")
@pytest.mark.covers("metaedit", "--author", "-r")
@pytest.mark.covers("run", "-r")
@pytest.mark.parametrize("argv", TAGGED_REWRITE_ARGV, ids=lambda a: "_".join(a)[:40])
def test_rewriting_a_tagged_commit_must_fail(pair: RepoPair, argv) -> None:
    """A tag makes a commit immutable, so every rewrite that targets it
    must refuse and leave the repository alone."""
    chain(pair)
    pair.op(jj=["tag", "set", "v1", "-r", rev("one")])
    assert pair.op(jj=argv, may_fail=True) != 0
    pair.assert_parity()


@pytest.mark.covers("absorb", "--into")
def test_absorbing_into_a_tagged_commit_must_fail(pair: RepoPair) -> None:
    """`absorb` checks the destinations a hunk actually lands in, so the
    scenario has to produce one: the working copy edits `one.txt`, whose
    lines the tagged commit wrote. `--into` is needed too, because the
    default destination set is `mutable()`, which already excludes the
    tag."""
    chain(pair)
    pair.op(jj=["tag", "set", "v1", "-r", rev("one")])
    pair.op(files={"one.txt": b"one edited\n"}, jj=["status"])
    assert pair.op(jj=["absorb", "--into", rev("one")], may_fail=True) != 0
    pair.assert_parity()


INSERT_AROUND_TAG_ARGV = [
    ["new", "-A", rev("one")],
    ["new", "-B", rev("two")],
    ["duplicate", rev("base"), "-A", rev("one")],
    ["revert", "-r", rev("base"), "-A", rev("one")],
    ["rebase", "-r", rev("three"), "-A", rev("one")],
    ["squash", "-A", rev("one")],
]


@pytest.mark.covers("new", "-m", "-A", "-B")
@pytest.mark.covers("duplicate", "-A")
@pytest.mark.covers("revert", "-r", "-A")
@pytest.mark.covers("rebase", "-r", "-A")
@pytest.mark.parametrize("argv", INSERT_AROUND_TAG_ARGV,
                         ids=lambda a: "_".join(a)[:40])
def test_inserting_before_a_tagged_commit_must_fail(pair: RepoPair, argv) -> None:
    """`-A` and `-B` rebase whatever followed the insertion point, so an
    immutable follower blocks the insertion even though the commit being
    inserted is brand new."""
    chain(pair)
    pair.op(jj=["new", "-m", "three"])
    pair.op(files={"three.txt": b"three\n"}, jj=["status"])
    pair.op(jj=["tag", "set", "v1", "-r", rev("two")])
    assert pair.op(jj=argv, may_fail=True) != 0
    pair.assert_parity()


def test_rewriting_below_a_tag_still_works(pair: RepoPair) -> None:
    """The check must not spread past what `immutable()` covers: `two` is
    a descendant of the tagged commit and stays writable."""
    chain(pair)
    pair.op(jj=["tag", "set", "v1", "-r", rev("one")])
    pair.op(jj=["describe", "-r", rev("two"), "-m", "two rewritten"])
    pair.assert_parity()


# -- commands this suite leaves out ---------------------------------------
#
# Excluded on purpose:
#   gerrit        needs a Gerrit server
#   debug         hidden developer command
#   hunk,         pyjj-cli's own commands; jj has no such subcommand, so
#   templates     there is nothing to run on the other side
#   op integrate  needs an operation created concurrently elsewhere, and
#                 this harness runs strictly one operation at a time
#   workspace     has to run inside the stale workspace, and `op()` always
#   update-stale  runs with the primary repo as cwd and prepends its own
#                 `-R`; jj rejects a second one


# -- util generators ----------------------------------------------------


def _run_side(pair: RepoPair, side: str,
              argv: list[str]) -> subprocess.CompletedProcess:
    repo = pair.cli_repo if side == "cli" else pair.py_repo
    cmd = ([pair.jj_bin, "-R", str(repo), "--no-pager", *argv] if side == "cli"
           else [sys.executable, str(DRIVER), str(repo), *argv])
    return subprocess.run(cmd, capture_output=True, cwd=str(repo),
                          env=pair._env(bump=False))


def _stdout(pair: RepoPair, side: str, argv: list[str]) -> bytes:
    proc = _run_side(pair, side, argv)
    assert proc.returncode == 0, (side, argv, proc.stderr)
    return proc.stdout


def _assert_same_stdout(pair: RepoPair, argv: list[str]) -> None:
    assert _stdout(pair, "py", argv) == _stdout(pair, "cli", argv)


# -- debug ---------------------------------------------------------------
#
# jj-lib's Debug output, so the bytes match wherever they name nothing
# repo-local. Operation ids, index file names and mtimes differ per side
# by construction; those scenarios compare what is left.


@pytest.mark.parametrize("flags", [[], ["--no-resolve"], ["--no-optimize"],
                                   ["--no-resolve", "--no-optimize"]],
                         ids=lambda f: "_".join(f) or "full")
def test_debug_revset(pair: RepoPair, flags: list[str]) -> None:
    chain(pair)
    _assert_same_stdout(pair, ["debug", "revset", "::@ ~ root()", *flags])
    pair.assert_parity()


@pytest.mark.parametrize("pattern", ["base.txt", "glob:*.txt ~ one.txt"])
def test_debug_fileset(pair: RepoPair, pattern: str) -> None:
    chain(pair)
    _assert_same_stdout(pair, ["debug", "fileset", pattern])


def test_debug_tree(pair: RepoPair) -> None:
    chain(pair)
    _assert_same_stdout(pair, ["debug", "tree", "-r", rev("one")])
    _assert_same_stdout(pair, ["debug", "tree", "base.txt"])


def test_debug_tree_by_id(pair: RepoPair) -> None:
    chain(pair)
    tree_id = _stdout(pair, "cli", ["log", "--no-graph", "-r", "@", "-T",
                                    "commit_id"]).decode()
    commit = _stdout(pair, "cli", ["debug", "object", "commit", tree_id]).decode()
    root_tree = re.search(r'TreeId\(\s*"([0-9a-f]+)"', commit).group(1)
    _assert_same_stdout(pair, ["debug", "tree", "--id", root_tree])


def test_debug_copy_detection(pair: RepoPair) -> None:
    chain(pair)
    pair.op(files={"copy.txt": b"base\n"}, jj=["status"])
    _assert_same_stdout(pair, ["debug", "copy-detection"])


def test_debug_object(pair: RepoPair) -> None:
    chain(pair)
    commit_id = _stdout(pair, "cli", ["log", "--no-graph", "-r", rev("one"),
                                      "-T", "commit_id"]).decode()
    _assert_same_stdout(pair, ["debug", "object", "commit", commit_id])
    _assert_same_stdout(pair, ["debug", "object", "file", "-r", rev("one"),
                               "base.txt"])
    _assert_same_stdout(pair, ["debug", "object", "tree", "-r", rev("one"), ""])
    _assert_same_stdout(pair, ["debug", "object", "view", "--op", "@"])


def test_debug_object_by_id(pair: RepoPair) -> None:
    """Operation ids are per repository, so each side asks for its own;
    the commit ids inside the view still agree."""
    chain(pair)
    for side in ("cli", "py"):
        out = _stdout(pair, side, ["debug", "object", "operation",
                                   pair.op_id(side, 0)])
        assert out.startswith(b"Operation {")
        assert _run_side(pair, side, ["debug", "object", "symlink",
                                      "-r", "@", "base.txt"]).returncode != 0


def _without_names(text: bytes) -> list[bytes]:
    return [line for line in text.splitlines()
            if not line.strip().startswith(b"Name:")]


def test_debug_index(pair: RepoPair) -> None:
    chain(pair)
    for argv in (["debug", "reindex"],
                 ["debug", "index-changed-paths", "-n", "2"]):
        cli, py = (_run_side(pair, side, argv) for side in ("cli", "py"))
        assert (py.returncode, py.stderr) == (cli.returncode, cli.stderr)
    assert (_without_names(_stdout(pair, "py", ["debug", "index"]))
            == _without_names(_stdout(pair, "cli", ["debug", "index"])))
    pair.assert_parity()


def test_debug_working_copy(pair: RepoPair) -> None:
    """Both name the operation, which differs per side, and the local
    form lists mtimes; the tree and the tracked paths agree."""
    chain(pair)
    for argv in (["debug", "working-copy"], ["debug", "local-working-copy"]):
        cli, py = (_stdout(pair, side, argv).splitlines()
                   for side in ("cli", "py"))
        drop = (b"Current operation:",)
        cli = [l for l in cli if not l.startswith(drop)]
        py = [l for l in py if not l.startswith(drop)]
        if argv[-1] == "local-working-copy":
            cli = [l.split()[-1] if l.startswith(b"Normal") else l for l in cli]
            py = [l.split()[-1] if l.startswith(b"Normal") else l for l in py]
        assert py == cli


def test_debug_init_simple(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["debug", "init-simple", "../simple"])
    for root in (pair.cli_repo, pair.py_repo):
        assert (root.parent / "simple" / ".jj" / "repo" / "store").is_dir()


def test_debug_stacked_table_without_a_table(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["debug", "stacked-table", "-n", "20", "../no-such-table"],
            may_fail=True)


def test_debug_template(pair: RepoPair) -> None:
    """jj prints its own template AST and pyjj prints Jinja's, so only
    success is compared."""
    chain(pair)
    pair.op(jj=["debug", "template", "commit_id"])


def test_debug_watchman(pair: RepoPair) -> None:
    chain(pair)
    for sub in ("status", "query-clock", "query-changed-files", "reset-clock"):
        cli, py = (_run_side(pair, side, ["debug", "watchman", sub])
                   for side in ("cli", "py"))
        assert (py.returncode, py.stdout) == (cli.returncode, cli.stdout), sub


@pytest.mark.covers("util config-schema")
def test_util_config_schema_matches_the_pinned_jj(pair: RepoPair) -> None:
    """pyjj-cli ships a copy of jj's schema. This is what fails when the
    pin moves and the copy does not."""
    chain(pair)
    argv = ["util", "config-schema"]
    assert _stdout(pair, "py", argv) == _stdout(pair, "cli", argv)
    pair.assert_parity()


@pytest.mark.covers("util completion")
@pytest.mark.parametrize("shell", ["bash", "fish", "power-shell", "zsh"])
def test_util_completion(pair: RepoPair, shell: str) -> None:
    """The scripts differ by construction: clap's against argcomplete's.
    Both must exist and name their own program."""
    chain(pair)
    pair.op(jj=["util", "completion", shell])
    assert b"pyjj" in _stdout(pair, "py", ["util", "completion", shell])
    pair.assert_parity()


@pytest.mark.covers("util completion")
@pytest.mark.xfail(strict=True,
                   reason="argcomplete cannot generate elvish or nushell")
@pytest.mark.parametrize("shell", ["elvish", "nushell"])
def test_util_completion_without_argcomplete_support(pair: RepoPair,
                                                     shell: str) -> None:
    chain(pair)
    pair.op(jj=["util", "completion", shell])


@pytest.mark.covers("util markdown-help")
def test_util_markdown_help_describes_the_parser(pair: RepoPair) -> None:
    """The page parses, with jj's own reader, back into the visible
    surface the argparse tree declares. Hidden flags stay off the page,
    as clap leaves them off jj's."""
    import argparse

    from pyjj_cli.__main__ import build_parser
    from pyjj_cli.cli.command_line import add_globals

    declared: dict[str, set[str]] = {}
    seen: set[int] = set()

    def walk(parser: argparse.ArgumentParser, path: str) -> None:
        declared[path] = set()
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                helps = {a.dest: a.help for a in action._choices_actions}
                for name, sub in action.choices.items():
                    if id(sub) not in seen and helps.get(name) != argparse.SUPPRESS:
                        seen.add(id(sub))
                        walk(sub, f"{path} {name}".strip())
            elif (action.help != argparse.SUPPRESS
                  and not isinstance(action, argparse._HelpAction)):
                declared[path] |= set(action.option_strings)

    parser = build_parser()
    add_globals(parser)
    walk(parser, "")
    chain(pair)
    page = _stdout(pair, "py", ["util", "markdown-help"]).decode()
    assert cli_surface.parse_markdown_help(page, "pyjj") == declared


@pytest.mark.covers("util install-man-pages")
def test_util_install_man_pages(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["util", "install-man-pages", "../man"])
    jj_pages = {p.name for p in (pair.cli_repo.parent / "man" / "man1").iterdir()}
    py_pages = {p.name for p in (pair.py_repo.parent / "man" / "man1").iterdir()}
    assert "jj-abandon.1" in jj_pages
    assert "pyjj-abandon.1" in py_pages and "pyjj.1" in py_pages
    pair.assert_parity()


def test_sign_without_a_backend_must_fail(pair: RepoPair) -> None:
    """Signing with no backend configured would rewrite the commit and
    attach nothing, so both sides must refuse and change nothing."""
    chain(pair)
    pair.op(jj=["sign", "-r", rev("one")], may_fail=True)
    pair.assert_parity()


@pytest.fixture
def signing_keys(pair: RepoPair) -> list[Path]:
    """Two ssh keys, the first of them `signing.key`. An ed25519
    signature is deterministic, so signed commit ids still compare."""
    if shutil.which("ssh-keygen") is None:
        pytest.skip("ssh-keygen not available")
    keys = []
    for name in ("first", "second"):
        key = pair.home / name
        subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-C", name, "-f", str(key)],
                       check=True, capture_output=True)
        keys.append(key)
    pair.add_config(f'[signing]\nbackend = "ssh"\nbehavior = "drop"\nkey = "{keys[0]}"')
    return keys


@pytest.mark.covers("sign", "-r")
@pytest.mark.covers("unsign", "-r")
def test_sign_and_unsign_a_stack(pair: RepoPair, signing_keys: list[Path]) -> None:
    """A target under another target is signed once; what follows is put
    on the new parents."""
    chain(pair)
    pair.op(jj=["sign", "-r", f"{rev('one')}|{rev('base')}"])
    pair.assert_parity()
    pair.op(jj=["sign", "-r", rev("two")])
    pair.assert_parity()
    pair.op(jj=["unsign", "-r", "mutable()"])
    pair.assert_parity()
    pair.op(jj=["unsign", "-r", "mutable()"])
    pair.assert_parity()
    pair.op(jj=["sign", "-r", "none()"])
    pair.assert_parity()


@pytest.mark.covers("sign", "--key")
def test_sign_with_another_key(pair: RepoPair, signing_keys: list[Path]) -> None:
    chain(pair)
    pair.op(jj=["sign", "-r", rev("one"), "--key", str(signing_keys[1])])
    pair.assert_parity()


def test_sign_warns_about_commits_of_others(pair: RepoPair, signing_keys: list[Path]) -> None:
    chain(pair)
    pair.op(jj=["metaedit", "-r", rev("one"), "--author", "Else <else@example.com>"])
    pair.op(jj=["sign"])
    pair.assert_parity()


# -- simplify-parents ---------------------------------------------------


def redundant_merge(pair: RepoPair) -> None:
    """`two` has both `one` and `base` as parents, and `base` is already
    an ancestor of `one` -- so the edge to `base` says nothing."""
    pair.init()
    pair.op(files={"base.txt": b"base\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "one"])
    pair.op(files={"one.txt": b"one\n"}, jj=["status"])
    pair.op(jj=["new", rev("one"), rev("base"), "-m", "two"])
    pair.op(files={"two.txt": b"two\n"}, jj=["status"])


def test_simplify_parents_drops_the_redundant_edge(pair: RepoPair) -> None:
    redundant_merge(pair)
    pair.op(jj=["simplify-parents", "-r", rev("two")])
    pair.assert_parity()


def test_simplify_parents_by_source(pair: RepoPair) -> None:
    redundant_merge(pair)
    pair.op(jj=["simplify-parents", "-s", rev("base")])
    pair.assert_parity()


def test_simplify_parents_writes_a_merge_under_a_merge_once(pair: RepoPair) -> None:
    """`three` repeats `two`'s redundant edge on top of it. With no
    arguments jj takes `revsets.simplify-parents`, writes `three` once
    on the simplified `two`, and counts every target in its operation
    description."""
    redundant_merge(pair)
    pair.op(jj=["new", rev("two"), rev("base"), "-m", "three"])
    pair.op(jj=["simplify-parents"])
    pair.assert_parity()
    cli, py = pair.outputs_asymmetric(
        ["evolog", "-r", rev("three"), "--no-graph", "-T",
         'commit.commit_id().short(8) ++ "\n"'],
        ["evolog", "-r", rev("three"), "--no-graph", "-T", "{{ commit_id_short }}"])
    assert py == cli
    cli, py = pair.outputs_asymmetric(
        ["op", "log", "--no-graph", "-n", "1", "-T", 'self.description() ++ "\n"'],
        ["op", "log", "--no-graph", "-n", "1", "-T", "{{ description }}"])
    assert cli.startswith("simplify ")
    assert py == cli


def test_simplify_parents_leaves_a_real_merge_alone(pair: RepoPair) -> None:
    """Neither parent of a genuine merge reaches the other, so nothing
    is dropped."""
    chain(pair)
    pair.op(jj=["new", rev("base"), "-m", "side"])
    pair.op(files={"side.txt": b"side\n"}, jj=["status"])
    pair.op(jj=["new", rev("two"), rev("side"), "-m", "merge"])
    pair.op(jj=["simplify-parents", "-r", rev("merge")])
    pair.assert_parity()


@pytest.mark.covers("squash", "--keep-emptied", "-u")
def test_squash_keep_emptied_leaves_the_source_behind(pair: RepoPair) -> None:
    """Squashing everything out of a revision empties it, and jj abandons
    it -- unless asked not to."""
    chain(pair)
    pair.op(jj=["squash", "--keep-emptied", "-u"])
    pair.assert_parity()



def test_unsign_an_unsigned_commit_changes_nothing(pair: RepoPair) -> None:
    """No signature to remove, so both sides must leave the commit alone
    rather than rewriting it."""
    chain(pair)
    pair.op(jj=["unsign", "-r", rev("one")])
    pair.assert_parity()


@pytest.mark.covers("unsign", "-r")
def test_unsign_the_whole_chain_changes_nothing(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["unsign", "-r", "mutable()"])
    pair.assert_parity()


# -- metaedit -----------------------------------------------------------


def test_metaedit_sets_the_author(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["metaedit", "-r", rev("one"), "--author", "Bob <bob@example.com>"])
    pair.assert_parity()


def test_metaedit_update_author(pair: RepoPair) -> None:
    """Name and email move to the configured user; the date does not."""
    chain(pair)
    pair.op(jj=["metaedit", "-r", rev("one"), "--update-author"])
    pair.assert_parity()


def test_metaedit_update_author_timestamp(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["metaedit", "-r", rev("one"), "--update-author-timestamp"])
    pair.assert_parity()


def test_metaedit_update_change_id(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["metaedit", "-r", rev("one"), "--update-change-id"])
    pair.assert_parity()


def test_metaedit_message(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["metaedit", "-r", rev("one"), "-m", "renamed"])
    pair.assert_parity()


def test_metaedit_force_rewrite_with_a_new_committer(pair: RepoPair) -> None:
    """The documented use: restamp the committer, nothing else."""
    chain(pair)
    pair.op(jj=["metaedit", "-r", rev("one"), "--force-rewrite",
                "--update-author"])
    pair.assert_parity()


def test_metaedit_several_revisions(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["metaedit", "-r", rev("one"), "-r", rev("two"),
                "--author", "Bob <bob@example.com>"])
    pair.assert_parity()


def test_metaedit_with_nothing_asked_changes_nothing(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["metaedit", "-r", rev("one")])
    pair.assert_parity()


def test_metaedit_joins_message_paragraphs(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["metaedit", "-r", rev("one"), "-m", "subject", "-m", "body"])
    pair.assert_parity()


def test_metaedit_writes_a_target_under_a_target_once(pair: RepoPair) -> None:
    """`base` and `two` are targets with `one` between: jj writes `two`
    once, on the reparented `one`, and describes the operation by the
    first target."""
    chain(pair)
    pair.op(jj=["metaedit", "-r", rev("base"), "-r", rev("two"),
                "--author", "Bob <bob@example.com>"])
    pair.assert_parity()
    cli, py = pair.outputs_asymmetric(
        ["evolog", "-r", rev("two"), "--no-graph", "-T", 'commit.commit_id().short(8) ++ "\n"'],
        ["evolog", "-r", rev("two"), "--no-graph", "-T", "{{ commit_id_short }}"])
    assert py == cli
    cli, py = pair.outputs_asymmetric(
        ["op", "log", "--no-graph", "-n", "1", "-T", 'self.description() ++ "\n"'],
        ["op", "log", "--no-graph", "-n", "1", "-T", "{{ description }}"])
    assert cli.startswith("edit commit metadata for commit ")
    assert py == cli


# -- parallelize --------------------------------------------------------


def test_parallelize_a_two_commit_chain(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["parallelize", rev("one"), rev("two")])
    pair.assert_parity()


@pytest.mark.covers("new", "-m")
def test_parallelize_leaves_a_follower_on_both(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["new", "-m", "three"])
    pair.op(files={"three.txt": b"three\n"}, jj=["status"])
    pair.op(jj=["parallelize", rev("one"), rev("two")])
    pair.assert_parity()


def test_parallelize_part_of_a_chain_keeps_the_rest_in_place(pair: RepoPair) -> None:
    """`two` follows the targets and takes both; what follows `two`
    stays on it."""
    chain(pair)
    pair.op(jj=["parallelize", rev("base"), rev("one")])
    pair.assert_parity()


def test_parallelize_a_follower_off_the_middle_takes_only_its_lineage(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["new", rev("one"), "-m", "side"])
    pair.op(files={"side.txt": b"side\n"}, jj=["status"])
    pair.op(jj=["parallelize", rev("base"), rev("one"), rev("two")])
    pair.assert_parity()


def test_parallelize_a_merge_keeps_its_parent_outside_the_chain(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["new", "root()", "-m", "outside"])
    pair.op(files={"outside.txt": b"outside\n"}, jj=["status"])
    pair.op(jj=["new", rev("two"), rev("outside"), "-m", "merge"])
    pair.op(files={"merge.txt": b"merge\n"}, jj=["status"])
    pair.op(jj=["parallelize", rev("two"), rev("merge")])
    pair.assert_parity()


# -- repo-level config --------------------------------------------------
#
# Repo config lives OUTSIDE the repository, under
# `$XDG_CONFIG_HOME/jj/repos/<id>/`, so the harness never sees the file
# itself. What it sees is the effect: a commit written afterwards
# carries the configured author.


@pytest.mark.covers("config set", "--repo")
@pytest.mark.covers("new", "-m")
def test_config_set_repo_changes_later_commits(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["config", "set", "--repo", "user.name", "Bob"])
    pair.op(jj=["new", "-m", "after"])
    pair.assert_parity()


@pytest.mark.covers("config set", "--repo")
@pytest.mark.covers("config unset", "--repo")
@pytest.mark.covers("new", "-m")
def test_config_set_then_unset_restores_the_author(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["config", "set", "--repo", "user.email", "bob@example.com"])
    pair.op(jj=["config", "unset", "--repo", "user.email"])
    pair.op(jj=["new", "-m", "after"])
    pair.assert_parity()


@pytest.mark.covers("config set", "--file")
@pytest.mark.covers("config unset", "--file")
@pytest.mark.covers("new", "-m")
def test_config_set_unset_file(pair: RepoPair) -> None:
    """`--file` targets the named config file directly: set a key
    through the shared user file, prove a later commit reads it back,
    then unset through per-side user files.

    The unset needs its own files because both sides share the pair's
    scratch HOME: one shared file means the second unset finds nothing
    left to remove. (The two sides can even share a secure config id --
    init runs under one seed -- so per-side repo files are no safer.)
    Fresh repos, not the chain template: the template restores by
    copying, and jj treats a copied repo's config path as no longer a
    valid `--file` location."""
    pair.init()
    shared = str(pair.home / ".config" / "jj" / "config.toml")
    pair.op(jj=["config", "set", "--file", shared,
                "user.email", "bob@example.com"])
    pair.op(jj=["new", "-m", "after"])
    for side, repo in (("cli", pair.cli_repo), ("py", pair.py_repo)):
        home = pair.root / f"{side}-home"
        cfg = home / ".config" / "jj"
        cfg.mkdir(parents=True, exist_ok=True)
        (cfg / "config.toml").write_text('user.name = "Bob"\n')
        env = {**pair._env(bump=False), "HOME": str(home),
               "XDG_CONFIG_HOME": str(cfg.parent)}
        if side == "cli":
            proc = subprocess.run(
                [pair.jj_bin, "-R", str(repo), "--no-pager",
                 "config", "unset", "--file", str(cfg / "config.toml"),
                 "user.name"],
                capture_output=True, text=True, env=env)
        else:
            proc = subprocess.run(
                [sys.executable, str(DRIVER), str(repo),
                 "config", "unset", "--file", str(cfg / "config.toml"),
                 "user.name"],
                capture_output=True, text=True, env=env, cwd=str(repo))
        assert proc.returncode == 0, (
            f"{side} unset --file failed:\n{proc.stdout}\n{proc.stderr}")
    assert ((pair.root / "cli-home" / ".config" / "jj" / "config.toml")
            .read_text() == (pair.root / "py-home" / ".config" / "jj"
                             / "config.toml").read_text())
    pair.op(jj=["new", "-m", "after-unset"])
    pair.assert_parity()


@pytest.mark.covers("config set", "--repo")
@pytest.mark.parametrize("value", ['[]', '["a", "b"]', "true", "7", "plain words"])
def test_config_set_parses_a_toml_value(pair: RepoPair, value: str) -> None:
    """jj stores `[]` as an array, not as the string "[]"; only text
    that is no TOML value falls back to a string. Fresh repos: a
    copied template makes both tools warn that the repo moved."""
    pair.init()
    pair.op(jj=["config", "set", "--repo", "test.value", value])
    pair.assert_output(["config", "get", "test.value"])
    pair.assert_output(["config", "list", "--repo", "test"])


@pytest.mark.parametrize("key", [
    "split.legacy-bookmark-behavior", "ui.diff-formatter", "git.private-commits",
    "merge-tools.meld.merge-args", "templates.log", "colors.error", "aliases",
])
def test_config_get_reports_jjs_built_in_defaults(pair: RepoPair, key: str) -> None:
    """A key no file sets prints jj's built-in value, as `jj config get`
    does, from each of jj's default layers (#52)."""
    pair.init()
    assert pair.assert_output(["config", "get", key]).strip()


@pytest.mark.covers("config set", "--repo")
@pytest.mark.covers("config unset", "--repo")
def test_config_quoted_key_parts(pair: RepoPair) -> None:
    """`revset-aliases."trunk()"` is two parts, the quotes TOML's own;
    the file must stay TOML and the alias must take effect."""
    pair.init()
    pair.op(jj=["config", "set", "--repo", 'revset-aliases."trunk()"', "root()"])
    pair.assert_output(["log", "-r", "trunk()", "-T", "builtin_log_compact"])
    pair.op(jj=["config", "set", "--repo", 'aliases."a.b"', '["log"]'])
    pair.assert_output(["config", "get", 'aliases."a.b"'])
    pair.op(jj=["config", "unset", "--repo", 'revset-aliases."trunk()"'])
    pair.assert_output(["config", "list", "--repo"])


def test_config_list_keeps_file_order(pair: RepoPair) -> None:
    """jj lists a layer's keys in the order the file holds them, layer
    by layer, with an inline table split into its values (#43)."""
    pair.init()
    pair.op(jj=["config", "set", "--repo", 'revset-aliases."trunk()"', "root()"])
    pair.op(jj=["config", "set", "--repo", 'aliases."a.b"', '["log"]'])
    pair.op(jj=["config", "set", "--repo", "zzz.inline", "{ b = 1, a = 2 }"])
    pair.op(jj=["config", "set", "--repo", "aaa", "1"])
    pair.assert_output(["config", "list", "--repo"])
    pair.assert_output(["config", "list", "--include-overridden", "--repo"])
    pair.assert_output(["config", "list", "aliases"])


@pytest.mark.covers("config unset", "--repo")
def test_config_unset_a_missing_key_fails_on_both(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["config", "unset", "--repo", "user.name"], may_fail=True)
    pair.assert_parity()


@pytest.mark.covers("config set", "--repo")
@pytest.mark.parametrize(
    "argv",
    [
        ["config", "list"],
        ["config", "list", "--repo"],
        ["config", "path", "--repo"],
        ["config", "path", "--user"],
    ],
    ids=lambda a: "_".join(a).replace("-", ""),
)
def test_config_read_only_command(pair: RepoPair, argv) -> None:
    chain(pair)
    pair.op(jj=["config", "set", "--repo", "user.name", "Bob"])
    pair.op(jj=argv)
    pair.assert_parity()


def test_show_with_the_revision_flag(pair: RepoPair) -> None:
    """jj takes show's revisions positionally and accepts `-r` too."""
    chain(pair)
    pair.op(jj=["show", "-r", rev("one")])
    pair.assert_parity()


def test_help_prints_and_changes_nothing(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["help"])
    pair.assert_parity()


def test_help_for_one_command(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["help", "describe"])
    pair.assert_parity()


@pytest.mark.parametrize("keyword", list(KEYWORDS))
@pytest.mark.covers("help", "-k", "--keyword")
def test_help_for_a_keyword(pair: RepoPair, keyword) -> None:
    """The pages are copies of jj's: this is what catches a stale one."""
    pair.op(jj=["git", "init"])
    pair.assert_output(["help", "-k", keyword])
    pair.assert_output(["help", f"--keyword={keyword}"])


def test_help_knows_every_keyword(pair: RepoPair) -> None:
    pair.op(jj=["git", "init"])
    pair.op(jj=["help", "-k", "nosuch"], may_fail=True)
    offered = re.search(r"possible values: ([^]]*)]", pair.stderr[0])
    assert offered and offered[1].split(", ") == list(KEYWORDS)


def test_metaedit_author_timestamp(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["metaedit", "-r", rev("one"),
                "--author-timestamp", "2011-12-13T14:15:16+00:00"])
    pair.assert_parity()


# -- interdiff and split --parallel -------------------------------------


def test_interdiff_between_two_revisions(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["interdiff", "--from", rev("base"), "--to", rev("one")])
    pair.assert_parity()


def test_interdiff_with_only_from(pair: RepoPair) -> None:
    """One of --from/--to is enough; the other defaults to `@`."""
    chain(pair)
    pair.op(jj=["interdiff", "--from", rev("one")])
    pair.assert_parity()


def test_interdiff_needs_from_or_to(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["interdiff"], may_fail=True)
    pair.assert_parity()


@pytest.mark.covers("split", "--parallel", "-m")
def test_split_parallel_makes_siblings(pair: RepoPair) -> None:
    """`--parallel` puts the two halves side by side, so the second one
    hangs from the original's parents and loses the first one's changes."""
    chain(pair)
    pair.op(jj=["split", "--parallel", "two.txt", "-m", "half"])
    pair.assert_parity()


SPLIT_PLACEMENT_ARGV = [
    ["-A", "root()"],
    ["-B", rev("two")],
    ["--onto", "root()"],
    ["-d", rev("base")],
    ["-A", rev("base"), "-B", rev("two")],
]


@pytest.mark.covers("split", "-A", "-B", "--onto", "--destination", "-r")
@pytest.mark.parametrize("placement", SPLIT_PLACEMENT_ARGV,
                         ids=lambda a: "_".join(a)[:40])
def test_split_places_the_selected_half(pair: RepoPair, placement) -> None:
    """`--onto`/`-A`/`-B` send the selected changes elsewhere and leave
    the rest where the revision was. The half that stays keeps the
    original change id, which is the opposite of a plain split."""
    chain(pair)
    pair.op(jj=["split", "-r", rev("one"), *placement, "-m", "sel", "one.txt"])
    pair.assert_parity()


SPLIT_PLACEMENT_CONFLICTS = [
    ["--parallel", "-A", "root()"],
    ["--onto", "root()", "-A", "root()"],
    ["--onto", "root()", "-B", rev("two")],
]


@pytest.mark.covers("split", "--parallel", "-p")
@pytest.mark.parametrize("placement", SPLIT_PLACEMENT_CONFLICTS,
                         ids=lambda a: "_".join(a)[:40])
def test_split_rejects_conflicting_placement(pair: RepoPair, placement) -> None:
    """`--parallel` makes siblings and a placement flag moves one half
    away; `--onto` names the parents outright and `-A`/`-B` derive them.
    Neither pair can hold at once."""
    chain(pair)
    assert pair.op(jj=["split", "-r", rev("one"), *placement, "-m", "sel",
                       "one.txt"], may_fail=True) != 0
    pair.assert_parity()


def test_split_before_the_root_commit_must_fail(pair: RepoPair) -> None:
    """`-B root()` would rebase the root, so the follower check refuses
    it before anything is written."""
    chain(pair)
    assert pair.op(jj=["split", "-r", rev("one"), "-B", "root()", "-m", "sel",
                       "one.txt"], may_fail=True) != 0
    pair.assert_parity()


# -- inserting between two named revisions ------------------------------
#
# `-A` and `-B` given together name both sides of the insertion point, so
# the child keeps whatever other parents it had and gains the inserted
# commit. That is different from either flag alone, where the child's old
# parent IS the insertion point and gets replaced.


INSERT_BETWEEN_ARGV = [
    ["new", "-A", rev("base"), "-B", rev("two"), "-m", "ins"],
    ["new", "-A", rev("base"), "-m", "ins"],
    ["new", "-B", rev("two"), "-m", "ins"],
    ["revert", "-r", rev("one"), "-A", rev("base"), "-B", rev("two")],
    ["revert", "-r", rev("one"), "-A", rev("base")],
    ["revert", "-r", rev("one"), "-B", rev("two")],
    ["rebase", "-r", rev("one"), "-A", rev("base"), "-B", rev("two")],
    ["duplicate", rev("one"), "-A", rev("base"), "-B", rev("two")],
    ["split", "-r", rev("one"), "-A", rev("base"), "-B", rev("two"),
     "-m", "sel", "one.txt"],
]


@pytest.mark.covers("new", "-A", "-B")
@pytest.mark.covers("revert", "-A", "-B")
@pytest.mark.covers("rebase", "-A", "-B")
@pytest.mark.covers("duplicate", "-A", "-B")
@pytest.mark.parametrize("argv", INSERT_BETWEEN_ARGV,
                         ids=lambda a: "_".join(a)[:40])
def test_inserting_between_two_revisions(pair: RepoPair, argv) -> None:
    """`two` hangs from `one`, so naming `base` and `two` as the two sides
    makes `two` a merge: it keeps `one` and gains the inserted commit."""
    chain(pair)
    pair.op(jj=argv)
    pair.assert_parity()


@pytest.mark.parametrize("argv", [
    ["rebase", "-r", rev("one"), "-A", rev("base"), "-B", rev("side")],
    ["rebase", "-s", rev("two"), "-A", rev("base"), "-B", rev("side")],
    ["duplicate", rev("two"), "-A", rev("base"), "-B", rev("side")],
    ["new", "-A", rev("base"), "-B", rev("side"), "-m", "ins"],
], ids=lambda a: "_".join(a)[:12])
def test_before_narrows_what_after_moves(pair: RepoPair, argv) -> None:
    """`base` has two children, and `-B side` names the one that moves."""
    chain(pair)
    pair.op(jj=["new", rev("base"), "-m", "side"])
    pair.op(jj=argv)
    pair.assert_parity()


@pytest.mark.parametrize("argv", [
    ["new", "-A", rev("two"), "-B", rev("one"), "-m", "ins"],
    ["rebase", "-r", "@", "-A", rev("two"), "-B", rev("one")],
    ["duplicate", "@", "-A", rev("two"), "-B", rev("one")],
    ["revert", "-r", rev("two"), "-A", rev("two"), "-B", rev("one")],
    ["split", "-r", rev("two"), "-A", rev("two"), "-B", rev("one"),
     "-m", "sel", "two.txt"],
    ["squash", "--from", "@", "-A", rev("two"), "-B", rev("one"), "-m", "s"],
], ids=lambda a: a[0])
def test_a_placement_that_loops_is_refused(pair: RepoPair, argv) -> None:
    chain(pair)
    assert pair.op(jj=argv, may_fail=True) == 1
    assert all("Refusing to create a loop" in side for side in pair.stderr)
    pair.assert_parity()


@pytest.mark.parametrize("argv", [
    ["new", rev("one"), rev("one"), "-m", "again"],
    ["rebase", "-r", rev("two"), "-d", rev("base"), "-d", rev("base")],
], ids=lambda a: a[0])
def test_a_parent_named_twice_counts_once(pair: RepoPair, argv) -> None:
    chain(pair)
    pair.op(jj=argv)
    pair.assert_parity()


@pytest.mark.covers("new", "-m")
def test_split_parallel_with_a_descendant(pair: RepoPair) -> None:
    """A commit below the split point ends up on both halves."""
    chain(pair)
    pair.op(jj=["new", "-m", "three"])
    pair.op(files={"three.txt": b"three\n"}, jj=["status"])
    pair.op(jj=["split", "--parallel", "-r", rev("two"), "two.txt", "-m", "half"])
    pair.assert_parity()


# -- op revert ----------------------------------------------------------
#
# Reverting is not restoring: `op restore` makes the view *be* a past
# view and drops everything after it, while `op revert` merges one
# operation back out and keeps the rest.


def test_op_revert_the_last_operation(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["op", "revert"])
    pair.assert_parity()


@pytest.mark.covers("new", "-m")
def test_op_revert_an_earlier_operation_keeps_later_ones(pair: RepoPair) -> None:
    """The bookmark move is reverted; the commit made after it stays."""
    chain(pair)
    pair.op(jj=["bookmark", "set", "main", "-r", rev("two")])
    pair.op(jj=["new", "-m", "three"])
    pair.op(
        jj=["op", "revert", pair.op_id("cli", 1)],
        py=["op", "revert", pair.op_id("py", 1)],
    )
    pair.assert_parity()


def test_op_revert_takes_a_short_operation_id(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "set", "main", "-r", rev("two")])
    pair.op(jj=["new", "-m", "three"])
    pair.op(
        jj=["op", "revert", pair.op_id("cli", 1)[:12]],
        py=["op", "revert", pair.op_id("py", 1)[:12]],
    )
    pair.assert_parity()


def test_op_revert_takes_at_minus(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "set", "main", "-r", rev("two")])
    pair.op(jj=["new", "-m", "three"])
    pair.op(jj=["op", "revert", "@-"])
    pair.assert_parity()


@pytest.mark.covers("describe", "-m")
def test_op_revert_a_describe(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["describe", "-m", "renamed"])
    pair.op(jj=["op", "revert"])
    pair.assert_parity()


@pytest.mark.covers("operation revert", "--what")
def test_op_revert_what_repo_only(pair: RepoPair) -> None:
    """`--what repo` reverts the repo view but keeps remote tracking."""
    chain(pair)
    pair.op(jj=["bookmark", "set", "main", "-r", rev("two")])
    pair.op(
        jj=["op", "revert", "--what", "repo", pair.op_id("cli", 0)],
        py=["op", "revert", "--what", "repo", pair.op_id("py", 0)],
    )
    pair.assert_parity()


# -- what commands print -------------------------------------------------
#
# `assert_parity()` compares repository state, so a command that writes
# nothing is compared against nothing. `log`, `diff`, `show` and the
# rest had no coverage at all beyond their exit code. `assert_output()`
# runs a read-only argv on both sides and compares stdout verbatim,
# which is a fair bar: the two repos are bit-identical down to commit
# ids by then, so every id and column should line up.
#
# This is the gap the CLI-surface ledger cannot see. That ledger reads
# argument parsers, so a flag counts as covered once argparse accepts
# it. `diff --git` was the case in point: parsed for a long time, and
# ignored for just as long, until comparing its output caught it.
# Adding the remaining flags without this half would add more of the
# same.
#
# Which bar applies is a per-command decision, and there are three:
#
# - **Bytes.** A machine format has to match jj exactly, because a tool
#   downstream may refuse anything else: `diff --git`, `--stat`,
#   `--summary`, `--name-only`, `file list`, `file show`.
# - **Bytes, because matching came free.** `status`, `show` and the
#   default `diff` reached parity by binding jj's own presentation code
#   rather than by imitating its output, so the bytes agree and the
#   tests may as well say so.
# - **Facts.** `log` prints the author's name where jj prints the
#   email, and a timestamp without the century, both on request. Its
#   scenario asserts that nothing jj shows goes missing, not that the
#   columns line up. Adding a flag here means adding a fact to check,
#   not a column to match.
#
# `outputs()` covers the fourth case: a command whose output *should*
# differ per side, like `root`, which prints a path.
#
# Output gaps that remain are tracked as `todo` entries in the corpus
# (`pyjj/tests/parity/corpus/`), which fails strictly until flipped --
# the same discipline as the xfails above.


@pytest.mark.covers("log", "--reversed")
def test_log_reversed_puts_the_root_first(pair: RepoPair) -> None:
    """`--reversed` shows the oldest commit first. The rows diverge from
    jj's on purpose, as `log`'s do, so this checks the order."""
    chain(pair)
    _, forward = pair.outputs(["log"])
    _, backward = pair.outputs(["log", "--reversed"])
    rows = lambda text: [l for l in text.splitlines() if l[:1] in "@\u25cb\u25c6\u25cf"]
    assert rows(backward) == list(reversed(rows(forward)))
    assert "root()" in rows(backward)[0]


@pytest.mark.covers("log")
def test_log_draws_the_same_graph(pair: RepoPair) -> None:
    """`log`'s rows diverge from jj's on purpose. Its graph does not.

    The choice recorded in `log`'s `facts` bar is about what each row
    says -- the author's name, a timestamp without the century. The
    column of lanes to the left of it is jj's drawing, and a reader
    following a merge back to its parents needs it to be the same
    drawing. So this compares that column alone, on a history with a
    merge in it, where lanes actually branch and rejoin.

    Both sides draw with the same renderer -- jj's own `renderdag` --
    so a merge's fork lands on the line below its node, where jj puts
    it, rather than on the node's own line.
    """
    conflict_pair(pair)
    cli, py = pair.outputs(["log"])
    lanes = lambda text: [
        re.match(r"[@\u25cb\u25c6\u25cf~\u2502\u2500\u256d\u256e\u256f\u2570 ]*",
                 line).group(0).rstrip() or None
        for line in text.splitlines()
    ]
    cli_lanes, py_lanes = lanes(cli), lanes(py)
    assert any(lane and len(lane) > 1 for lane in cli_lanes), (
        f"scenario drew no branching graph\njj:\n{cli}"
    )
    assert cli_lanes == py_lanes, f"graph columns differ\njj:\n{cli}\npyjj:\n{py}"


@pytest.mark.covers("log")
def test_log_carries_the_facts_jj_shows(pair: RepoPair) -> None:
    """`log` is the one command where byte parity is not the goal.

    pyjj-cli prints the author's name where jj prints the email, and a
    timestamp without the century, because that was asked for. Equal or
    better is the bar, so this asserts that nothing jj shows goes
    missing: the same rows, the same ids, the same descriptions, the
    same bookmark, and `root()` on the root commit.

    The change ids have to match exactly, though, and not as a matter of
    taste. jj resolves only its reverse-hex spelling as a revset, so an
    id printed any other way is one the reader cannot paste back.
    """
    chain(pair)
    cli, py = pair.outputs(["log"])
    cli_rows = [line for line in cli.splitlines() if line[:1] in "@\u25cb\u25c6\u25cf"]
    py_rows = [line for line in py.splitlines() if line[:1] in "@\u25cb\u25c6\u25cf"]
    assert len(cli_rows) == len(py_rows), f"row counts differ\njj:\n{cli}\npyjj:\n{py}"

    ids = set(re.findall(r"\b[0-9a-f]{8}\b", cli)) | set(re.findall(r"\b[k-z]{8}\b", cli))
    missing = sorted(i for i in ids if i not in py)
    assert not missing, f"pyjj's log drops {missing}\njj:\n{cli}\npyjj:\n{py}"

    for fact in ("base", "one", "two", "main", "root()"):
        assert fact in py, f"pyjj's log drops {fact!r}\npyjj:\n{py}"


@pytest.mark.covers("diff")
def test_diff_output_matches(pair: RepoPair) -> None:
    chain(pair)
    pair.assert_output(["diff", "-r", rev("one")])


@pytest.mark.covers("diff")
def test_diff_color_words_trims_context(pair: RepoPair) -> None:
    """The default format keeps three unchanged lines around a change
    and replaces the rest with `    ...`. This file is long enough for
    the rule to bite at the start, in the middle and at the end.
    """
    lines = [f"line{n}\n".encode() for n in range(1, 41)]
    pair.init()
    pair.op(files={"long.txt": b"".join(lines)}, jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "change"])
    changed = list(lines)
    changed[14] = b"LINE15\n"
    changed[34] = b"LINE35\n"
    pair.op(files={"long.txt": b"".join(changed)}, jj=["status"])
    pair.assert_output(["diff", "-r", "@"])


@pytest.mark.covers("diff")
def test_diff_color_words_prints_every_file_shape(pair: RepoPair) -> None:
    """Each shape gets its own sentence: a mode change reads as one, and
    an added empty file reads as `(empty)` rather than no lines."""
    pair.init()
    pair.op(
        files={
            "edited.txt": b"one\ntwo\n",
            "removed.txt": b"gone\n",
            "mode.txt": b"same content\n",
        },
        jj=["describe", "-m", "base"],
    )
    pair.op(jj=["new", "-m", "every shape"])
    pair.op(
        files={
            "edited.txt": b"one\nTWO\n",
            "removed.txt": None,
            "added.txt": b"brand new\n",
            "empty.txt": b"",
        },
        jj=["file", "chmod", "x", "mode.txt"],
    )
    pair.assert_output(["diff", "-r", "@"])


@pytest.mark.covers("diff", "--git")
def test_diff_git_format_output_matches(pair: RepoPair) -> None:
    """`--git` is parsed by both, so the surface ledger counted it as
    present while it printed nothing. Only comparing what it prints says
    whether it works.

    Byte parity is the right bar here, unlike the human-readable
    formats: a git-format diff is a machine format, and a patch that
    differs from jj's is a patch some other tool may refuse.
    """
    chain(pair)
    pair.assert_output(["diff", "--git", "-r", rev("one")])


@pytest.mark.covers("diff", "--git")
def test_diff_git_format_prints_every_file_shape(pair: RepoPair) -> None:
    """The chain fixture holds plain additions only. A git-format diff
    has five other shapes, and each prints its own header lines:
    a modification, a deletion, a new file, a mode-only change, and a
    file with no trailing newline.

    The last one is the reason the hunks come from a binding rather than
    from Python's `difflib`: jj prints `\\ No newline at end of file`
    under both sides, and its hunk boundaries are its own.
    """
    pair.init()
    pair.op(
        files={
            "edited.txt": b"one\ntwo\nthree\nfour\nfive\nsix\nseven\neight\n",
            "removed.txt": b"gone\n",
            "mode.txt": b"same content\n",
            "nonewline.txt": b"no trailing newline",
        },
        jj=["describe", "-m", "base"],
    )
    pair.op(jj=["new", "-m", "every shape"])
    pair.op(
        files={
            "edited.txt": b"one\nTWO\nthree\nfour\nfive\nsix\nseven\nEIGHT\n",
            "removed.txt": None,
            "added.txt": b"brand new\n",
            "nonewline.txt": b"no trailing newline, now longer",
        },
        jj=["file", "chmod", "x", "mode.txt"],
    )
    pair.assert_output(["diff", "--git", "-r", "@"])


@pytest.mark.covers("diff", "--git")
def test_diff_git_format_reads_a_root_commit(pair: RepoPair) -> None:
    """A commit with no parent diffs against the root commit, whose tree
    is empty, so every file reads as a new file."""
    pair.init()
    pair.op(files={"first.txt": b"first\n"}, jj=["describe", "-m", "root child"])
    pair.assert_output(["diff", "--git", "-r", "@"])


@pytest.mark.covers("bookmark list")
def test_bookmark_list_output_matches(pair: RepoPair) -> None:
    """A bookmark lists as `name: <commit summary>`, and the summary
    carries no bookmark name of its own -- the line already names it."""
    chain(pair)
    pair.assert_output(["bookmark", "list"])


@pytest.mark.covers("bookmark list")
@pytest.mark.parametrize("key", ["author-name", "committer-date-"])
def test_bookmark_list_sorts_by_a_signature_key(pair: RepoPair, key: str) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "create", "side", "-r", rev("two")])
    pair.assert_output(["bookmark", "list", "--sort", key])


@pytest.mark.covers("bookmark list")
@pytest.mark.covers("bookmark delete")
def test_bookmark_list_drops_a_deleted_bookmark(pair: RepoPair) -> None:
    """Deleting `main` leaves `side` behind, so the listing still has a
    row to agree on -- an empty listing agrees vacuously."""
    chain(pair)
    pair.op(jj=["bookmark", "create", "side", "-r", rev("two")])
    pair.op(jj=["bookmark", "delete", "main"])
    pair.assert_output(["bookmark", "list"])


@pytest.mark.covers("bookmark list")
@pytest.mark.covers("bookmark delete")
def test_bookmark_list_marks_a_deleted_tracked_bookmark(
        pair: RepoPair, deep_remote) -> None:
    """A deleted local bookmark with a remote-tracking counterpart
    still lists as `name (deleted)` -- the line no local-only scenario
    reaches."""
    pair.init()
    pair.op(jj=["git", "remote", "add", "origin", str(deep_remote)])
    pair.op(jj=["git", "fetch"])
    pair.op(jj=["bookmark", "delete", "main"])
    pair.assert_output(["bookmark", "list"])


@pytest.mark.covers("workspace list")
def test_workspace_list_output_matches(pair: RepoPair) -> None:
    chain(pair)
    pair.assert_output(["workspace", "list"])


@pytest.mark.covers("diff", "--stat")
def test_diff_stat_output_matches(pair: RepoPair) -> None:
    chain(pair)
    pair.assert_output(["diff", "--stat", "-r", rev("one")])


@pytest.mark.covers("file list")
def test_file_list_output_matches(pair: RepoPair) -> None:
    chain(pair)
    pair.assert_output(["file", "list"])


@pytest.mark.covers("evolog")
def test_evolog_carries_the_facts_jj_shows(pair: RepoPair) -> None:
    """`evolog` cannot be compared byte for byte, for two reasons.

    Its rows share `log`'s deliberate divergence, and every row names
    the operation that made that version -- and operation ids are
    repo-local, so the two sides differ there however correct both are.
    Hence facts: one row per version, every commit id jj shows, the
    change id, and `(hidden)` on the versions jj calls hidden.
    """
    chain(pair)
    pair.op(files={"two.txt": b"two again\n"}, jj=["describe", "-m", "two rewritten"])
    cli, py = pair.outputs(["evolog"])
    cli_rows = [line for line in cli.splitlines() if line[:1] in "@\u25cb\u25c6\u25cf"]
    py_rows = [line for line in py.splitlines() if line[:1] in "@\u25cb\u25c6\u25cf"]
    # Guard the scenario itself: without a rewrite there is nothing
    # hidden to find, and every assertion below would pass on empty.
    assert len(cli_rows) > 1, f"scenario produced no evolution\njj:\n{cli}"
    assert cli.count("(hidden)") >= 1, f"scenario hid nothing\njj:\n{cli}"
    assert len(cli_rows) == len(py_rows), f"row counts differ\njj:\n{cli}\npyjj:\n{py}"
    assert cli.count("(hidden)") == py.count("(hidden)"), (
        f"hidden markers differ\njj:\n{cli}\npyjj:\n{py}"
    )
    ids = set(re.findall(r"\b[0-9a-f]{8}\b", cli)) | set(re.findall(r"\b[k-z]{8}\b", cli))
    # Operation ids are repo-local, so drop the ones only they contribute.
    op_ids = set(re.findall(r"operation ([0-9a-f]{12})", cli))
    ids = {i for i in ids if not any(i in op for op in op_ids)}
    missing = sorted(i for i in ids if i not in py)
    assert not missing, f"pyjj's evolog drops {missing}\njj:\n{cli}\npyjj:\n{py}"


@pytest.mark.covers("bookmark list", "--template", "-T")
def test_bookmark_list_renders_a_jinja_template(pair: RepoPair) -> None:
    chain(pair)
    cli, py = pair.outputs_asymmetric(
        ["bookmark", "list", "-T", 'name ++ " " ++ normal_target.commit_id().short(8) ++ "\n"'],
        ["bookmark", "list", "-T", "{{ name }} {{ commit_id_short }}"],
    )
    assert cli == py


@pytest.mark.covers("tag list", "--template", "-T")
def test_tag_list_renders_a_jinja_template(pair: RepoPair) -> None:
    """The template renders the one tag here; an empty listing would
    agree vacuously, so the scenario sets one first."""
    chain(pair)
    pair.op(jj=["tag", "set", "v1", "-r", rev("one")])
    cli, py = pair.outputs_asymmetric(
        ["tag", "list", "-T", 'name ++ "\n"'],
        ["tag", "list", "-T", "{{ name }}"],
    )
    assert cli == py != ""


@pytest.mark.covers("file list", "--template", "-T")
def test_file_list_renders_a_jinja_template(pair: RepoPair) -> None:
    chain(pair)
    cli, py = pair.outputs_asymmetric(
        ["file", "list", "-T", 'format_path(path) ++ "!\n"'],
        ["file", "list", "-T", "{{ path }}!"],
    )
    assert cli == py


@pytest.mark.covers("file show", "--template", "-T")
def test_file_show_renders_a_jinja_template(pair: RepoPair) -> None:
    """`templates.file_show` heads each file's content, and is empty by
    default -- so a template is the only way to see which file a block
    of content came from."""
    chain(pair)
    cli, py = pair.outputs_asymmetric(
        ["file", "show", "-T", 'format_path(path) ++ ":\n"', "base.txt", "one.txt"],
        ["file", "show", "-T", "{{ path }}:", "base.txt", "one.txt"],
    )
    assert cli == py


@pytest.mark.covers("file annotate", "--template", "-T")
def test_file_annotate_renders_a_jinja_template(pair: RepoPair) -> None:
    chain(pair)
    cli, py = pair.outputs_asymmetric(
        ["file", "annotate", "-T",
         'line_number ++ ": " ++ content', "one.txt"],
        ["file", "annotate", "-T", "{{ line_number }}: {{ content }}", "one.txt"],
    )
    assert cli == py


@pytest.mark.covers("file annotate", "-T")
def test_file_annotate_template_sees_hunks(pair: RepoPair) -> None:
    """jj 0.48's `hunk_index`: a hunk is a run of lines from one commit."""
    chain(pair)
    before = pair.read_wc_file("cli", "one.txt")
    pair.op(files={"one.txt": before + b"added\nalso added\n"}, jj=["status"])
    cli, py = pair.outputs_asymmetric(
        ["file", "annotate", "-T",
         'hunk_index ++ " " ++ if(first_line_in_hunk, "first", "rest") ++ "\n"',
         "one.txt"],
        ["file", "annotate", "-T",
         "{{ hunk_index }} {{ 'first' if first_line_in_hunk else 'rest' }}",
         "one.txt"],
    )
    assert cli == py


@pytest.mark.covers("workspace list", "--template", "-T")
def test_workspace_list_renders_a_jinja_template(pair: RepoPair) -> None:
    chain(pair)
    cli, py = pair.outputs_asymmetric(
        ["workspace", "list", "-T", 'name ++ " " ++ target.commit_id().short(8) ++ "\n"'],
        ["workspace", "list", "-T", "{{ name }} {{ commit_id_short }}"],
    )
    assert cli == py


@pytest.mark.covers("show", "--template", "-T")
def test_show_renders_a_jinja_template(pair: RepoPair) -> None:
    """`show`'s template replaces the header block. The diff below it
    still prints, as it does for jj."""
    chain(pair)
    cli, py = pair.outputs_asymmetric(
        ["show", "-T", 'commit_id.short(8) ++ "\n"', rev("one")],
        ["show", "-T", "{{ commit_id_short }}", rev("one")],
    )
    assert cli == py


@pytest.mark.covers("operation log", "--template", "-T")
def test_op_log_renders_a_jinja_template(pair: RepoPair) -> None:
    """A template of one's own, rather than a builtin name.

    The corpus covers the builtin names, whose argv is shared. This
    covers the other path: a raw template, spelled in each side's own
    language. It asks for descriptions only, because an operation id is
    minted per repository and could never agree.
    """
    chain(pair)
    cli, py = pair.outputs_asymmetric(
        ["op", "log", "--no-graph", "-T",
         'self.description().first_line() ++ "\n"'],
        ["op", "log", "--no-graph", "-T", "{{ description }}"],
    )
    assert cli == py
    assert "snapshot working copy" in cli, f"scenario printed nothing\n{cli}"


@pytest.mark.covers("evolog", "--template", "-T")
def test_evolog_renders_a_jinja_template(pair: RepoPair) -> None:
    """`evolog` takes a template, as jj does, and pyjj-cli's template
    language is Jinja rather than jj's own.

    So the argv cannot be shared: the two sides get the same request
    written in each one's language, and the output has to agree.
    """
    chain(pair)
    cli, py = pair.outputs_asymmetric(
        ["evolog", "--no-graph", "-T", 'commit.commit_id().short(8) ++ "\n"'],
        ["evolog", "--no-graph", "-T", "{{ commit_id_short }}"],
    )
    assert cli == py


@pytest.mark.covers("interdiff")
def test_interdiff_output_matches(pair: RepoPair) -> None:
    """`interdiff` compares two commits' patches, and their
    descriptions, so its output leads with a description block."""
    chain(pair)
    pair.assert_output(["interdiff", "--from", rev("one"), "--to", rev("two")])


@pytest.mark.covers("interdiff", "--git")
def test_interdiff_git_format_output_matches(pair: RepoPair) -> None:
    """In `--git` format the description diff gets a dummy path, so the
    whole output stays a parsable patch."""
    chain(pair)
    pair.assert_output(
        ["interdiff", "--git", "--from", rev("one"), "--to", rev("two")]
    )


@pytest.mark.covers("interdiff", "--from", "--to")
def test_interdiff_of_revision_sets(pair: RepoPair) -> None:
    """Since jj 0.48 each side may be several revisions, read as if
    squashed into one: 'one' and 'two' together against 'two' alone."""
    chain(pair)
    pair.assert_output(["interdiff", "--git", "--from", rev("one"),
                        "--from", rev("two"), "--to", rev("two")])
    pair.assert_output(["interdiff", "--from", f"{rev('base')}::{rev('two')}",
                        "--to", rev("one")])


@pytest.mark.covers("interdiff")
def test_interdiff_refuses_a_set_with_gaps(pair: RepoPair) -> None:
    chain(pair)
    pair.assert_output(["interdiff", "--from", f"{rev('base')} | {rev('two')}",
                        "--to", rev("one")], may_fail=True)


@pytest.mark.covers("interdiff", "--summary")
def test_interdiff_summary_omits_the_description(pair: RepoPair) -> None:
    """The short formats leave the description out: a summary line is
    only a path, and the description has none."""
    chain(pair)
    pair.assert_output(
        ["interdiff", "--summary", "--from", rev("one"), "--to", rev("two")]
    )


@pytest.mark.covers("file annotate")
def test_file_annotate_output_matches(pair: RepoPair) -> None:
    """Each line names the change that last touched it, not the commit:
    a change id is what jj resolves back to a revision."""
    chain(pair)
    pair.assert_output(["file", "annotate", "one.txt"])


@pytest.mark.covers("file show")
def test_file_show_output_matches(pair: RepoPair) -> None:
    chain(pair)
    pair.assert_output(["file", "show", "one.txt"])


@pytest.mark.covers("tag list")
def test_tag_list_output_matches(pair: RepoPair) -> None:
    """Both sides list the tag. Empty-agrees-with-empty proves
    nothing (either side could print nothing at all), so the scenario
    sets one first."""
    chain(pair)
    pair.op(jj=["tag", "set", "v1", "-r", rev("one")])
    cli, py = pair.outputs_asymmetric(
        ["tag", "list"],
        ["tag", "list"],
    )
    assert cli == py != ""


@pytest.mark.covers("tag list", "--tracked", "-t")
@pytest.mark.parametrize("flag", ["--tracked", "-t"], ids=["long", "short"])
def test_tag_list_tracked_spellings(pair: RepoPair, deep_remote, flag) -> None:
    """`--tracked`/`-t` lists only the tags following a remote."""
    pair.init()
    pair.op(jj=["git", "remote", "add", "origin", str(deep_remote)])
    pair.op(jj=["git", "fetch"])
    pair.assert_output(["tag", "list", flag])


@pytest.mark.covers("tag list", "--remote")
def test_tag_list_remote(pair: RepoPair, deep_remote) -> None:
    """`--remote` narrows the remotes whose tags are shown."""
    pair.init()
    pair.op(jj=["git", "remote", "add", "origin", str(deep_remote)])
    pair.op(jj=["git", "fetch"])
    pair.assert_output(["tag", "list", "--remote", "origin"])


@pytest.mark.covers("tag track")
@pytest.mark.covers("tag track", "--remote")
@pytest.mark.covers("tag untrack")
@pytest.mark.covers("tag untrack", "--remote")
def test_tag_track_and_untrack(pair: RepoPair, deep_remote) -> None:
    """Tracking makes the local tag follow the remote one; untracking
    stops it. Bare and `--remote` spellings select the same tag."""
    pair.init()
    pair.op(jj=["git", "remote", "add", "origin", str(deep_remote)])
    pair.op(jj=["git", "fetch"])
    pair.op(jj=["tag", "untrack", "v1"])
    pair.op(jj=["tag", "track", "v1"])
    pair.op(jj=["tag", "untrack", "v1", "--remote", "origin"])
    pair.op(jj=["tag", "track", "v1", "--remote", "origin"])
    pair.assert_parity()


@pytest.mark.covers("util backend name")
def test_util_backend_name_output_matches(pair: RepoPair) -> None:
    chain(pair)
    pair.assert_output(["util", "backend", "name"])


@pytest.mark.covers("root")
def test_root_prints_the_workspace_root(pair: RepoPair) -> None:
    """`jj root` prints a path, and the two workspaces are at different
    paths by construction, so each side is checked against its own."""
    chain(pair)
    cli, py = pair.outputs(["root"])
    assert cli.strip() == str(pair.cli_repo)
    assert py.strip() == str(pair.py_repo)


@pytest.mark.covers("workspace root")
def test_workspace_root_prints_the_workspace_root(pair: RepoPair) -> None:
    chain(pair)
    cli, py = pair.outputs(["workspace", "root"])
    assert cli.strip() == str(pair.cli_repo)
    assert py.strip() == str(pair.py_repo)


@pytest.mark.covers("workspace root", "--name")
def test_workspace_root_names_another_workspace(pair: RepoPair) -> None:
    """`--name` prints a sibling workspace's root, not this one's."""
    chain(pair)
    pair.op(jj=["workspace", "add", "--name", "second", "../second"])
    cli, py = pair.outputs(["workspace", "root", "--name", "second"])
    assert cli.strip() == str(pair.cli_repo.parent / "second")
    assert py.strip() == str(pair.py_repo.parent / "second")


@pytest.mark.covers("diff", "--summary", "-s")
def test_diff_summary_output_matches(pair: RepoPair) -> None:
    """`--summary` prints one status letter and the path. pyjj-cli used
    to print the status word instead, padded to a column."""
    chain(pair)
    pair.assert_output(["diff", "--summary", "-r", rev("one")])
    pair.assert_output(["diff", "-s", "-r", rev("one")])


@pytest.mark.covers("diff", "--name-only")
def test_diff_name_only_output_matches(pair: RepoPair) -> None:
    chain(pair)
    pair.assert_output(["diff", "--name-only", "-r", rev("one")])


@pytest.mark.covers("diff", "--summary")
def test_diff_summary_reads_a_root_commit(pair: RepoPair) -> None:
    """A parentless commit diffs against the root commit, so every file
    in it reads as added."""
    pair.init()
    pair.op(files={"first.txt": b"first\n"}, jj=["describe", "-m", "root child"])
    pair.assert_output(["diff", "--summary", "-r", "@"])


@pytest.mark.covers("status")
def test_status_output_matches(pair: RepoPair) -> None:
    chain(pair)
    pair.assert_output(["status"])


@pytest.mark.covers("status")
def test_status_reports_a_clean_working_copy(pair: RepoPair) -> None:
    """A working copy with nothing in it prints one sentence instead of
    a change list, and its parent is the root commit."""
    pair.init()
    pair.assert_output(["status"])


@pytest.mark.covers("status")
def test_status_reports_conflicts(pair: RepoPair) -> None:
    """A conflicted working copy makes jj print more than the change
    list: a `(conflict)` marker in the commit summary, a warning, and
    the conflicted paths under it."""
    conflict_pair(pair)
    pair.assert_output(["status"])


@pytest.mark.covers("status")
def test_status_names_a_bookmark_on_the_parent(pair: RepoPair) -> None:
    """The commit summary puts bookmarks before the description, with
    ` | ` between them."""
    chain(pair)
    pair.op(jj=["new", rev("one")])
    pair.assert_output(["status"])


@pytest.mark.covers("show")
def test_show_output_matches(pair: RepoPair) -> None:
    chain(pair)
    pair.assert_output(["show", rev("one")])


@pytest.mark.covers("show")
def test_show_prints_bookmarks_and_a_long_description(pair: RepoPair) -> None:
    """The header carries a `Bookmarks:` line only when there are some,
    and it names an exported bookmark twice -- `main` and `main@git`.

    The description is indented by four, except that a blank line stays
    blank rather than becoming four spaces.
    """
    pair.init()
    pair.op(files={"f.txt": b"one\n"}, jj=["describe", "-m", "subject\n\nbody line\n"])
    pair.op(jj=["bookmark", "create", "main"])
    pair.assert_output(["show", "@"])


@pytest.mark.covers("show", "--no-patch")
def test_show_no_patch_output_matches(pair: RepoPair) -> None:
    chain(pair)
    pair.assert_output(["show", "--no-patch", rev("one")])


# -- the other spellings of split, new and commit ------------------------------
#
# jj gives most of its options a long name and a short one, and several
# a second long name on top. Every spelling is its own item on the
# checklist, because a parser can accept one and miss another.

SPLIT_SPELLING_ARGV = [
    ["--insert-after", rev("base")],
    ["--after", rev("base")],
    ["--insert-before", rev("two")],
    ["--before", rev("two")],
    ["-o", "root()"],
]


@pytest.mark.covers("split", "--insert-after", "--after")
@pytest.mark.covers("split", "--insert-before", "--before")
@pytest.mark.covers("split", "-o", "--revision", "--message")
@pytest.mark.parametrize("placement", SPLIT_SPELLING_ARGV,
                         ids=lambda a: a[0].lstrip("-"))
def test_split_by_each_spelling(pair: RepoPair, placement) -> None:
    chain(pair)
    pair.op(jj=["split", "--revision", rev("one"), *placement,
                "--message", "sel", "one.txt"])
    pair.assert_parity()


@pytest.mark.covers("split", "--editor")
def test_split_editor_opens_over_an_explicit_message(pair: RepoPair) -> None:
    """`-m` normally means no editor. `--editor` opens one anyway, and
    what it writes is what the first half keeps.

    Since jj 0.46 the session holds a `JJ: describe` section per half,
    so the spec replaces the first section's body (seeded with `-m`'s
    text) rather than the whole buffer.
    """
    pair.init()
    pair.op(files={"one.txt": b"one\n", "two.txt": b"two\n"}, jj=["status"])
    pair.op(jj=["split", "one.txt", "-m", "typed", "--editor"],
            editor_spec={"op": "set_first_section",
                         "value": "written by the editor\n"})
    pair.assert_parity()


NEW_SPELLING_ARGV = [
    ["-o", rev("base")],
    ["-r", rev("base")],
    ["--insert-after", rev("base")],
    ["--after", rev("base")],
    ["--insert-before", rev("two")],
    ["--before", rev("two")],
]


@pytest.mark.covers("new", "-o", "-r", "--message")
@pytest.mark.covers("new", "--insert-after", "--after")
@pytest.mark.covers("new", "--insert-before", "--before")
@pytest.mark.parametrize("argv", NEW_SPELLING_ARGV,
                         ids=lambda a: a[0].lstrip("-"))
def test_new_by_each_spelling(pair: RepoPair, argv) -> None:
    """`-o` and `-r` are the parents `jj new` also takes positionally.
    jj hides both, and documents them on the positional itself."""
    chain(pair)
    pair.op(jj=["new", *argv, "--message", "fresh"])
    pair.assert_parity()


@pytest.mark.covers("commit", "--message", "--editor")
def test_commit_editor_opens_over_an_explicit_message(pair: RepoPair) -> None:
    """The same rule `split` and `squash` follow: `--editor` opens an
    editor that `-m` alone would have skipped."""
    pair.init()
    pair.op(files={"a.txt": b"a\n"},
            jj=["commit", "--message", "typed", "--editor"],
            editor_spec={"op": "set", "value": "written by the editor\n"})
    pair.assert_parity()


@pytest.mark.covers("commit", "--tool")
def test_commit_via_diff_tool_keeps_one_file(pair: RepoPair) -> None:
    """The diff editor picks what stays in the commit; the rest becomes
    the new working copy."""
    two_file_change(pair)
    pair.op(jj=["commit", "--tool", "parity-diff", "-m", "first"],
            diff_spec={"op": "keep", "paths": ["one.txt"]})
    pair.assert_parity()


@pytest.mark.covers("commit", "--tool")
def test_commit_diff_tool_selecting_nothing_is_allowed(pair: RepoPair) -> None:
    """`jj squash --tool` refuses a selection that moves nothing. This
    one does not: the commit ends up empty and the whole change goes to
    the new working copy, which is a state a reader can undo."""
    two_file_change(pair)
    pair.op(jj=["commit", "--tool", "parity-diff", "-m", "first"],
            diff_spec={"op": "drop", "paths": ["one.txt", "two.txt"]})
    pair.assert_parity()


# -- git push ------------------------------------------------------------------
#
# Each side gets its own bare remote. One remote would not do: a push is
# not idempotent -- the second side deleting a ref the first side already
# deleted fails -- and one side's push would decide what the other side's
# push sees. The two remotes hold the same seed commit, so the repository
# state the two sides end up in still compares.


@contextlib.contextmanager
def push_pair(pair: RepoPair):
    """A pair of repositories, each with its own `origin` to push to.

    `@` starts as a child of what the remote holds, since that is the
    shape `jj git push` is about: work built on top of a fetched
    bookmark. The remotes advertise push options, so `-o` has somewhere
    to send them.
    """
    base = Path(tempfile.mkdtemp())
    try:
        remotes = {side: _make_bare_remote(base / side) for side in ("cli", "py")}
        for remote in remotes.values():
            subprocess.run(["git", "-C", str(remote), "config",
                            "receive.advertisePushOptions", "true"],
                           check=True, capture_output=True)
        pair.init()
        pair.op(jj=["git", "remote", "add", "origin", str(remotes["cli"])],
                py=["git", "remote", "add", "origin", str(remotes["py"])])
        pair.op(jj=["git", "fetch"])
        pair.op(jj=["new", "main@origin", "-m", "work"])
        pair.op(files={"work.txt": b"work\n"}, jj=["status"])
        yield
    finally:
        shutil.rmtree(str(base), ignore_errors=True)


@pytest.mark.covers("git push", "--bookmark")
def test_git_push_by_the_long_bookmark_spelling(pair: RepoPair) -> None:
    with push_pair(pair):
        pair.op(jj=["bookmark", "create", "feature"])
        pair.op(jj=["git", "push", "--bookmark", "feature"])
        pair.assert_parity()


@pytest.mark.covers("bookmark create")
@pytest.mark.covers("bookmark set")
def test_a_new_bookmark_is_tracked_where_the_config_says(pair: RepoPair) -> None:
    pair.add_config('[remotes.origin]\nauto-track-created-bookmarks = "f*"\n'
                    '[remotes.nosuch]\nauto-track-bookmarks = "*"')
    with push_pair(pair):
        pair.op(jj=["bookmark", "create", "feature", "other"])
        pair.assert_parity()
        pair.op(jj=["bookmark", "set", "feature", "fresh", "-r", "@-"])
        pair.assert_parity()
        pair.op(jj=["git", "push", "-b", "f*"], any_exit=True)
        pair.op(jj=["bookmark", "delete", "feature"])
        pair.op(jj=["bookmark", "create", "feature"], may_fail=True)
        pair.op(jj=["bookmark", "create", "other"], may_fail=True)
        pair.assert_parity()


@pytest.mark.covers("tag set")
@pytest.mark.covers("bookmark rename")
def test_names_that_need_quotes(pair: RepoPair) -> None:
    """A name on the command line is a revset symbol, and jj writes it
    back as one."""
    chain(pair)
    for command in (["bookmark", "create"], ["bookmark", "set"], ["tag", "set"]):
        pair.op(jj=[*command, "a b"], any_exit=True)
        pair.op(jj=[*command, '"x#1"', "plain"], any_exit=True)
    pair.op(jj=["bookmark", "rename", '"x#1"', '"y#1"'])
    pair.op(jj=["bookmark", "move", '"y#1"', "--to", rev("one")])
    pair.op(jj=["tag", "set", '"x#1"'], may_fail=True)
    pair.assert_parity()
    pair.assert_output(["bookmark", "list"])
    pair.assert_output(["tag", "list"])
    pair.assert_output(["show", "--no-patch", rev("one"), rev("two")])
    pair.op(jj=["bookmark", "delete", 'exact:"y#1"'])
    pair.op(jj=["bookmark", "forget", "plain"])
    pair.assert_parity()


@pytest.mark.covers("bookmark track", "--remote")
@pytest.mark.covers("git push", "-b")
def test_git_push_a_tracked_bookmark_the_remote_lacks(pair: RepoPair) -> None:
    """Tracking NAME on a remote that has no NAME makes an absent
    tracked ref; jj pushes it as a creation, with no --allow-new."""
    with push_pair(pair):
        pair.op(jj=["bookmark", "create", "feature"])
        pair.op(jj=["bookmark", "track", "feature", "--remote", "origin"])
        pair.op(jj=["git", "push", "-b", "feature"])
        pair.assert_parity()


@pytest.mark.covers("git push", "-b")
def test_git_push_matches_a_bookmark_pattern(pair: RepoPair) -> None:
    """`-b` takes a glob, not only a name, so one flag pushes a set."""
    with push_pair(pair):
        pair.op(jj=["bookmark", "create", "feature-one"])
        pair.op(jj=["bookmark", "create", "feature-two"])
        pair.op(jj=["bookmark", "create", "other"])
        pair.op(jj=["git", "push", "-b", "feature-*"])
        pair.assert_parity()


GIT_PUSH_TAG_ARGV = [["--tag", "v*"], ["-t", "v*"]]


@pytest.mark.covers("git push", "--tag", "-t")
@pytest.mark.parametrize("argv", GIT_PUSH_TAG_ARGV,
                         ids=lambda a: a[0].lstrip("-"))
def test_git_push_tag_spellings(pair: RepoPair, argv) -> None:
    """`--tag`/`-t` takes a glob, not only a name, so one flag pushes
    a set -- and a pushed tag tracks on the way, like a bookmark.

    All three name the described 'work' commit: since jj 0.48 a push
    checks immutable commits too, and the empty `@` a tag leaves
    behind has no description."""
    with push_pair(pair):
        for name in ("v-one", "v-two", "other"):
            pair.op(jj=["tag", "set", "-r", rev("work"), name])
        pair.op(jj=["git", "push", *argv])
        pair.assert_parity()


@pytest.mark.covers("git push", "--allow-conflicts")
def test_git_push_allow_conflicts(pair: RepoPair) -> None:
    """`--allow-conflicts` pushes a commit whose merge conflicts; the
    validator refuses it without the flag."""
    with push_pair(pair):
        pair.op(files={"f.txt": b"left\n"}, jj=["new", "-m", "left"])
        pair.op(files={"f.txt": b"right\n"}, jj=["new", "@-", "-m", "right"])
        pair.op(jj=["new", rev("left"), rev("right"), "-m", "merge"])
        pair.op(jj=["bookmark", "create", "merge"])
        pair.op(jj=["git", "push", "--allow-conflicts", "-b", "merge"])
        pair.assert_parity()


@pytest.mark.covers("git push", "--all")
def test_git_push_all_bookmarks(pair: RepoPair) -> None:
    """`--all` creates a remote bookmark for every local one, which is
    what makes it different from the default."""
    with push_pair(pair):
        pair.op(jj=["bookmark", "create", "one"])
        pair.op(jj=["bookmark", "create", "two"])
        pair.op(jj=["git", "push", "--all"])
        pair.assert_parity()


@pytest.mark.covers("git push", "--tracked")
def test_git_push_only_tracked_bookmarks(pair: RepoPair) -> None:
    """`--tracked` moves the bookmarks the remote already has and
    refuses to create one it does not."""
    with push_pair(pair):
        pair.op(jj=["bookmark", "create", "tracked"])
        pair.op(jj=["git", "push", "-b", "tracked"])
        pair.op(jj=["new", "-m", "more"])
        pair.op(files={"more.txt": b"more\n"}, jj=["status"])
        pair.op(jj=["bookmark", "set", "tracked", "-r", "@"])
        pair.op(jj=["bookmark", "create", "fresh"])
        pair.op(jj=["git", "push", "--tracked"])
        pair.assert_parity()


@pytest.mark.covers("git push", "--deleted")
def test_git_push_deleted_bookmarks(pair: RepoPair) -> None:
    """A bookmark deleted locally is still on the remote until a push
    says so, and only `--deleted` (or naming it) says so."""
    with push_pair(pair):
        pair.op(jj=["bookmark", "create", "doomed"])
        pair.op(jj=["git", "push", "-b", "doomed"])
        pair.op(jj=["bookmark", "delete", "doomed"])
        pair.op(jj=["git", "push", "--deleted"])
        pair.assert_parity()


GIT_PUSH_REVISION_ARGV = [["-r", rev("work")], ["--revision", rev("work")]]


@pytest.mark.covers("git push", "-r", "--revision")
@pytest.mark.parametrize("argv", GIT_PUSH_REVISION_ARGV,
                         ids=lambda a: a[0].lstrip("-"))
def test_git_push_by_revision(pair: RepoPair, argv) -> None:
    """`-r` names commits, and the bookmarks pointing at them are what
    gets pushed. It never creates a remote bookmark, so the one here is
    pushed by name first."""
    with push_pair(pair):
        pair.op(jj=["bookmark", "create", "feature"])
        pair.op(jj=["git", "push", "-b", "feature"])
        pair.op(files={"work.txt": b"more work\n"}, jj=["status"])
        pair.op(jj=["bookmark", "set", "feature", "-r", "@"])
        pair.op(jj=["git", "push", *argv])
        pair.assert_parity()


GIT_PUSH_CHANGE_ARGV = [["-c", "@"], ["--change", "@"]]


@pytest.mark.covers("git push", "-c", "--change")
@pytest.mark.parametrize("argv", GIT_PUSH_CHANGE_ARGV,
                         ids=lambda a: a[0].lstrip("-"))
def test_git_push_creates_a_bookmark_for_a_change(pair: RepoPair, argv) -> None:
    """`--change` invents the bookmark name from the change id, so the
    two sides agree only because the harness pins the change ids."""
    with push_pair(pair):
        pair.op(jj=["git", "push", *argv])
        pair.assert_parity()


@pytest.mark.covers("git push", "--named")
def test_git_push_under_a_new_name(pair: RepoPair) -> None:
    with push_pair(pair):
        pair.op(jj=["git", "push", "--named", "mine=@"])
        pair.assert_parity()


@pytest.mark.covers("git push", "--named")
def test_git_push_named_refuses_an_existing_bookmark(pair: RepoPair) -> None:
    """`--named` creates, and never moves. jj refuses rather than guess
    which of the two the reader meant."""
    with push_pair(pair):
        pair.op(jj=["bookmark", "create", "mine"])
        assert pair.op(jj=["git", "push", "--named", "mine=@"],
                       may_fail=True) != 0
        pair.assert_parity()


@pytest.mark.covers("git push", "--dry-run")
def test_git_push_dry_run_changes_nothing(pair: RepoPair) -> None:
    """Not even the bookmark `--change` would have created: jj stops
    before it writes, so the repository is untouched."""
    with push_pair(pair):
        pair.op(jj=["bookmark", "create", "feature"])
        pair.op(jj=["git", "push", "--dry-run", "-c", "@"])
        pair.assert_parity()


@pytest.mark.covers("git push", "--allow-empty-description")
def test_git_push_refuses_an_empty_description(pair: RepoPair) -> None:
    """A commit with no description is one nobody can read later, so jj
    refuses to send it until the flag says otherwise."""
    with push_pair(pair):
        pair.op(jj=["new", "-m", ""])
        pair.op(files={"blank.txt": b"blank\n"}, jj=["status"])
        pair.op(jj=["bookmark", "create", "blank"])
        assert pair.op(jj=["git", "push", "-b", "blank"], may_fail=True) != 0
        pair.assert_parity()
        pair.op(jj=["git", "push", "-b", "blank",
                    "--allow-empty-description"])
        pair.assert_parity()


@pytest.mark.covers("git push", "--allow-private")
def test_git_push_refuses_a_private_commit(pair: RepoPair) -> None:
    """`git.private-commits` names work that must not leave the
    machine. `--allow-private` sends it anyway."""
    pair.add_config('[git]\nprivate-commits = "description(glob:\\"wip*\\")"')
    with push_pair(pair):
        pair.op(jj=["new", "-m", "wip secret"])
        pair.op(files={"secret.txt": b"secret\n"}, jj=["status"])
        pair.op(jj=["bookmark", "create", "secret"])
        assert pair.op(jj=["git", "push", "-b", "secret"], may_fail=True) != 0
        assert "Rejected commit: " in pair.stderr[1]
        pair.assert_parity()
        pair.op(jj=["git", "push", "-b", "secret", "--allow-private"])
        pair.assert_parity()


@pytest.mark.covers("git push")
def test_git_push_checks_immutable_commits(pair: RepoPair) -> None:
    """Since jj 0.48 an immutable commit the remote lacks is checked like
    any other: making the blank commit immutable no longer lets it out."""
    pair.add_config("[revset-aliases]\n'immutable_heads()' = "
                    "'builtin_immutable_heads() | bookmarks(blank)'")
    with push_pair(pair):
        pair.op(jj=["new", "-m", ""])
        pair.op(files={"blank.txt": b"blank\n"}, jj=["status"])
        pair.op(jj=["bookmark", "create", "blank"])
        assert pair.op(jj=["git", "push", "-b", "blank"], may_fail=True) != 0
        pair.assert_parity()


@pytest.mark.covers("git push", "--dry-run")
def test_git_push_dry_run_with_nothing_to_push(pair: RepoPair) -> None:
    with push_pair(pair):
        pair.op(jj=["git", "push", "--dry-run", "--all"])
        pair.assert_parity()


@pytest.mark.covers("git push")
def test_git_push_confirm_before_push_declines_without_a_terminal(pair: RepoPair) -> None:
    """`git.confirm-before-push = "always"` asks first. With no terminal
    the prompt takes its default, no, so nothing is pushed."""
    pair.add_config('[git]\nconfirm-before-push = "always"')
    with push_pair(pair):
        pair.op(jj=["bookmark", "create", "feature"])
        pair.op(jj=["git", "push", "-b", "feature"])
        pair.assert_parity()


GIT_PUSH_OPTION_ARGV = [["-o", "ci.skip"], ["--option", "ci.skip"]]


@pytest.mark.covers("git push", "-o", "--option")
@pytest.mark.parametrize("argv", GIT_PUSH_OPTION_ARGV,
                         ids=lambda a: a[0].lstrip("-"))
def test_git_push_sends_push_options(pair: RepoPair, argv) -> None:
    """A push option goes to the receiving side, which does nothing
    with it here. What this checks is that git accepts the push at all:
    a remote that does not advertise push options rejects one outright.
    """
    with push_pair(pair):
        pair.op(jj=["bookmark", "create", "feature"])
        pair.op(jj=["git", "push", "-b", "feature", *argv])
        pair.assert_parity()


@pytest.mark.covers("git push", "--all", "--tracked", "--deleted", "--tag")
def test_git_push_tags_in_bulk(pair: RepoPair) -> None:
    with push_pair(pair):
        pair.op(jj=["tag", "set", "v1", "v2"])
        pair.op(jj=["bookmark", "create", "feature", "-r", "@-"])
        pair.op(jj=["git", "push", "--all"])
        pair.assert_parity()
        pair.op(jj=["new", "@-", "-m", "more"])
        pair.op(jj=["tag", "set", "--allow-move", "v1"])
        pair.op(jj=["tag", "set", "v3", "-r", "@-"])
        pair.op(jj=["tag", "delete", "v2"])
        pair.op(jj=["git", "push", "--tracked"])
        pair.assert_parity()
        pair.op(jj=["git", "push", "--deleted"])
        pair.assert_parity()
        pair.op(jj=["tag", "delete", "v1"])
        pair.op(jj=["git", "push", "--tag", "v1", "--tag", "v3", "--tag", "nosuch"])
        pair.assert_parity()


@pytest.mark.covers("git push", "--remote")
def test_git_push_to_several_remotes(pair: RepoPair, tmp_path: Path) -> None:
    with push_pair(pair):
        others = {side: _make_bare_remote(tmp_path / f"other-{side}") for side in ("cli", "py")}
        pair.op(jj=["git", "remote", "add", "other", str(others["cli"])],
                py=["git", "remote", "add", "other", str(others["py"])])
        pair.op(jj=["bookmark", "create", "one"])
        pair.op(jj=["git", "push", "-b", "one"])
        pair.op(jj=["bookmark", "create", "two"])
        pair.op(jj=["git", "push", "--remote", "*", "-b", "two", "-b", "one"], may_fail=True)
        pair.op(jj=["git", "push", "--remote", "*", "-b", "two"])
        pair.assert_parity()
        pair.op(jj=["bookmark", "track", "one", "--remote", "other"])
        pair.op(jj=["git", "push", "--remote", "nosuch", "--remote", "other", "-b", "one"])
        pair.assert_parity()
        pair.op(jj=["git", "push", "--remote", "nosuch"], may_fail=True)
        pair.op(jj=["--config", "git.push=['origin', 'other']", "git", "push", "--named",
                    "three=@"])
        pair.assert_parity()
        pair.op(jj=["--config", "git.push='other'", "git", "push", "--named", "four=@"])
        pair.assert_parity()
        pair.op(jj=["--config", "git.fetch='other'", "git", "fetch"])
        pair.assert_parity()


@pytest.mark.covers("git push")
def test_git_push_picks_the_only_remote(pair: RepoPair) -> None:
    with push_pair(pair):
        pair.op(jj=["git", "remote", "rename", "origin", "upstream"])
        pair.op(jj=["git", "push", "--named", "mine=@"])
        pair.assert_parity()
        pair.op(jj=["git", "remote", "remove", "upstream"])
        pair.op(jj=["git", "push"], may_fail=True)
        pair.assert_parity()


@pytest.mark.covers("git push", "-r")
def test_git_push_reads_the_default_revset(pair: RepoPair) -> None:
    with push_pair(pair):
        pair.op(jj=["git", "push"])
        pair.op(jj=["bookmark", "create", "feature"])
        pair.op(jj=["tag", "set", "v1"])
        pair.op(jj=["git", "push"])
        pair.assert_parity()
        pair.op(jj=["bookmark", "track", "feature", "--remote", "origin"])
        pair.op(jj=["--config", "revsets.git-push='none()'", "git", "push"])
        pair.op(jj=["git", "push", "-r", "@", "-r", "main@origin", "-r", "@--"])
        pair.assert_parity()
        pair.op(jj=["bookmark", "set", "feature", "-r", "@-"])
        pair.op(jj=["--config", "revsets.git-push='remote_bookmarks(remote=exact:remote)'",
                    "git", "push"])
        pair.assert_parity()


@pytest.mark.covers("git push", "-c", "--named")
def test_git_push_change_names_and_refusals(pair: RepoPair) -> None:
    pair.add_config("[templates]\ngit_push_bookmark = "
                    "'\"me/push-\" ++ change_id.short(6) ++ \"-x\"'")
    with push_pair(pair):
        pair.op(jj=["git", "push", "-c", "@", "-c", "@"])
        pair.assert_parity()
        pair.op(jj=["git", "push", "-c", "@"])
        pair.assert_parity()
        pair.op(jj=["git", "push", "-c", "none()"], may_fail=True)
        for spec in ("mine", "=@", "mine=", "a b=@", "mine=none()", "mine=all()", '"a-b"=@'):
            pair.op(jj=["git", "push", "--named", spec], any_exit=True)
        pair.assert_parity()
        pair.op(jj=["bookmark", "delete", "a-b"])
        pair.op(jj=["git", "push", "--named", "a-b=@"], may_fail=True)
        pair.assert_parity()


@pytest.mark.covers("git push", "--tracked", "--all")
def test_git_push_says_what_it_skips(pair: RepoPair) -> None:
    """In bulk a commit jj will not publish costs its own ref only."""
    pair.add_config('[git]\nprivate-commits = "description(glob:\\"wip*\\")"')
    with push_pair(pair):
        pair.op(jj=["bookmark", "create", "good"])
        pair.op(jj=["new", "-m", "wip"])
        pair.op(jj=["bookmark", "create", "private"])
        pair.op(jj=["tag", "set", "private-tag"])
        pair.op(jj=["new", "main@origin"])
        pair.op(files={"x.txt": b"x\n"}, jj=["bookmark", "create", "blank"])
        pair.op(jj=["bookmark", "untrack", "main", "--remote", "origin"])
        pair.op(jj=["bookmark", "set", "main", "-r", "good"])
        pair.op(jj=["git", "push", "--all"])
        pair.assert_parity()
        pair.op(jj=["git", "push", "-b", "main"], may_fail=True)
        pair.op(jj=["bookmark", "delete", "good"])
        pair.op(jj=["git", "push", "--tracked"])
        pair.op(jj=["git", "push", "-b", "private", "-t", "private-tag"], may_fail=True)
        pair.assert_parity()


@pytest.mark.covers("git push")
def test_git_push_signs_first(pair: RepoPair, signing_keys: list[Path]) -> None:
    pair.add_config('[revsets]\ngit-sign-on-push = "mine()"')
    with push_pair(pair):
        pair.op(jj=["new", "-m", "second"])
        pair.op(jj=["bookmark", "create", "feature"])
        pair.op(jj=["tag", "set", "v1", "-r", "@-"])
        pair.op(jj=["new", "-m", "unpublished"])
        pair.op(jj=["git", "push", "--dry-run", "-b", "feature", "-c", "feature-"])
        pair.assert_parity()
        pair.op(jj=["tag", "delete", "v1"])
        pair.op(jj=["git", "push", "-b", "feature", "-c", "feature-"])
        pair.assert_parity()
        pair.op(jj=["new", "-m", "fixed"])
        pair.op(jj=["bookmark", "create", "fixed"])
        pair.op(jj=["--config", "revset-aliases.'immutable_heads()'='fixed'",
                    "git", "push", "-b", "fixed"])
        pair.assert_parity()


# -- restore and diffedit, in every spelling -----------------------------------
#
# The two commands are the same idea twice: restore moves whole files
# between revisions, diffedit edits the diff itself. They share
# `--from`, `--to` and `--restore-descendants`, and each has its own way
# of naming a single revision -- `--changes-in` for restore, `-r` for
# diffedit.


RESTORE_SPELLING_ARGV = [
    ["-f", rev("base"), "-t", rev("two")],
    ["--from", rev("base"), "--to", rev("two")],
]


@pytest.mark.covers("restore", "-f", "-t", "--from", "--to")
@pytest.mark.parametrize("argv", RESTORE_SPELLING_ARGV,
                         ids=lambda a: a[0].lstrip("-"))
def test_restore_by_each_spelling(pair: RepoPair, argv) -> None:
    chain(pair)
    pair.op(jj=["restore", *argv])
    pair.assert_parity()


@pytest.mark.covers("restore", "-t")
def test_restore_defaults_the_source_to_the_working_copy(pair: RepoPair) -> None:
    """Naming one side defaults the *other* to `@`. So `--into X` alone
    restores X from the working copy, not from X's own parent."""
    chain(pair)
    pair.op(jj=["new", rev("base"), "-m", "side"])
    pair.op(files={"one.txt": b"from the side\n"}, jj=["status"])
    pair.op(jj=["restore", "-t", rev("one")])
    pair.assert_parity()


RESTORE_CHANGES_IN_ARGV = [["-c", rev("one")], ["--changes-in", rev("one")]]


@pytest.mark.covers("restore", "-c", "--changes-in")
@pytest.mark.parametrize("argv", RESTORE_CHANGES_IN_ARGV,
                         ids=lambda a: a[0].lstrip("-"))
def test_restore_undoes_the_changes_in_a_revision(pair: RepoPair, argv) -> None:
    """`--changes-in X` empties X: it restores X from the merge of X's
    own parents, leaving the description and everything else in place."""
    chain(pair)
    pair.op(jj=["restore", *argv])
    pair.assert_parity()


@pytest.mark.covers("restore")
def test_restore_reads_the_merge_of_both_parents(pair: RepoPair) -> None:
    """A bare restore on a merge undoes only what the merge itself
    resolved. Reading the first parent alone would call everything the
    second parent contributed a change, and undo that too."""
    pair.init()
    pair.op(files={"base.txt": b"base\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "left"])
    pair.op(files={"left.txt": b"left\n"}, jj=["status"])
    pair.op(jj=["new", rev("base"), "-m", "right"])
    pair.op(files={"right.txt": b"right\n"}, jj=["status"])
    pair.op(jj=["new", rev("left"), rev("right"), "-m", "merge"])
    pair.op(files={"own.txt": b"resolved here\n"}, jj=["status"])
    pair.op(jj=["restore"])
    pair.assert_parity()


@pytest.mark.covers("restore", "--tool")
def test_restore_via_diff_tool(pair: RepoPair) -> None:
    """The editor opens with everything already restored -- the source
    on the right -- and the reader takes back what should stay. Dropping
    a path from the right side keeps the destination's own version."""
    chain(pair)
    pair.op(files={"two.txt": b"edited\n", "one.txt": b"also edited\n"},
            jj=["status"])
    pair.op(jj=["restore", "--tool", "parity-diff"],
            diff_spec={"op": "drop", "paths": ["one.txt"]})
    pair.assert_parity()


@pytest.mark.covers("restore", "--restore-descendants")
def test_restore_keeping_the_descendants_content(pair: RepoPair) -> None:
    """Without the flag a descendant keeps its diff, so it loses what
    the restore removed from its parent. With it a descendant keeps its
    content, and only its parent pointer moves."""
    chain(pair)
    pair.op(jj=["restore", "-c", rev("one"), "--restore-descendants"])
    pair.assert_parity()


DIFFEDIT_REVISION_ARGV = [["-r", rev("one")], ["--revision", rev("one")]]


@pytest.mark.covers("diffedit", "-r", "--revision")
@pytest.mark.parametrize("argv", DIFFEDIT_REVISION_ARGV,
                         ids=lambda a: a[0].lstrip("-"))
def test_diffedit_a_revisions_own_changes(pair: RepoPair, argv) -> None:
    """`-r` edits the diff between a revision and its parents, which is
    a different diff from `--from @- --to @` whenever the revision is
    not the working copy."""
    chain(pair)
    pair.op(jj=["diffedit", *argv, "--tool", "parity-diff"],
            diff_spec={"op": "edit",
                       "edits": [{"path": "one.txt",
                                  "find": "one", "replace": "ONE-edited"}]})
    pair.assert_parity()


def test_diffedit_with_an_unconfigured_tool_uses_default_edit_args(
        pair: RepoPair) -> None:
    """A tool with no merge-tools entry runs as `TOOL $left $right`, jj's
    default; `true` edits nothing."""
    chain(pair)
    pair.op(jj=["diffedit", "-r", rev("one"), "--tool", "true"])
    pair.assert_parity()


DIFFEDIT_SPELLING_ARGV = [
    ["-f", rev("base"), "-t", rev("two")],
    ["--from", rev("base"), "--to", rev("two")],
]


@pytest.mark.covers("diffedit", "-f", "-t", "--from", "--to")
@pytest.mark.parametrize("argv", DIFFEDIT_SPELLING_ARGV,
                         ids=lambda a: a[0].lstrip("-"))
def test_diffedit_between_two_revisions(pair: RepoPair, argv) -> None:
    chain(pair)
    pair.op(jj=["diffedit", *argv, "--tool", "parity-diff"],
            diff_spec={"op": "drop", "paths": ["one.txt"]})
    pair.assert_parity()


@pytest.mark.covers("diffedit", "--restore-descendants")
def test_diffedit_keeping_the_descendants_content(pair: RepoPair) -> None:
    """The same choice `restore` offers: move the descendants down with
    their content untouched rather than replaying their diffs."""
    chain(pair)
    pair.op(jj=["diffedit", "-r", rev("one"), "--tool", "parity-diff",
                "--restore-descendants"],
            diff_spec={"op": "drop", "paths": ["one.txt"]})
    pair.assert_parity()


RESTORE_REFUSED_ARGV = [
    ["restore", "-c", rev("one"), "--from", rev("base")],
    ["restore", "-c", rev("one"), "--into", rev("two")],
    ["diffedit", "-r", rev("one"), "--from", rev("base")],
    ["diffedit", "-r", rev("one"), "--to", rev("two")],
]


@pytest.mark.parametrize("argv", RESTORE_REFUSED_ARGV,
                         ids=lambda a: "_".join(a[:1] + a[3:4]))
def test_restore_and_diffedit_refuse_two_ways_of_naming(pair: RepoPair,
                                                        argv) -> None:
    """One revision or two, never both: `--changes-in` and `-r` each
    name the whole job, so a `--from` or `--to` beside one is a reader
    asking for two different things at once."""
    chain(pair)
    assert pair.op(jj=argv, may_fail=True) != 0
    pair.assert_parity()


# -- git clone -----------------------------------------------------------------
#
# A clone builds its own repository rather than acting on the pair's, so
# `pair.op` cannot drive it: each side needs its own destination on the
# command line. These run the same argv twice by hand and compare the
# two results, which is what `test_git_clone` above already does.


def clone_both(pair: RepoPair, source: str, name: str, *argv: str) -> None:
    """Clone `source` through both CLIs and compare the repositories."""
    env = pair._env(bump=True)
    cli_dest = pair.root / f"cli-{name}"
    py_dest = pair.root / f"py-{name}"
    subprocess.run(
        [pair.jj_bin, "git", "clone", *argv, source, str(cli_dest)],
        check=True, capture_output=True, env=env)
    pair._run([sys.executable, str(DRIVER), str(py_dest), "git", "clone",
               *argv, source, str(py_dest)], env, cwd=pair.root)
    got_cli = pair._extract_repo(cli_dest)
    got_py = pair._extract_repo(py_dest)
    if got_cli != got_py:
        import difflib
        import json
        a = json.dumps(got_cli, indent=1, sort_keys=True).splitlines()
        b = json.dumps(got_py, indent=1, sort_keys=True).splitlines()
        diff = "\n".join(difflib.unified_diff(a, b, "cli", "py", lineterm=""))
        raise AssertionError(f"clones diverged on {argv}:\n{diff}")


def make_deep_remote(base: Path) -> Path:
    """A bare remote with two commits on `main` and a second branch.

    `--depth` needs history to cut off and `-b` needs a branch that is not
    the default one. The seed is pinned
    the same way `make_bare_remote`'s is, so both sides clone the same
    bytes.
    """
    remote = base / "remote.git"
    seed = base / "seed"
    env = {**os.environ, "GIT_AUTHOR_DATE": PIN_TIME,
           "GIT_COMMITTER_DATE": PIN_TIME, "GIT_EDITOR": "true"}
    identity = ["-c", "user.email=a@b.c", "-c", "user.name=A",
                "-c", "tag.gpgsign=false", "-c", "commit.gpgsign=false"]

    def git(*args, cwd=None):
        subprocess.run(["git", *identity, *args], cwd=cwd, check=True,
                       capture_output=True, env=env)

    git("init", "--bare", "-b", "main", str(remote))
    git("init", "-b", "main", str(seed))
    (seed / "file.txt").write_text("hello\n")
    git("add", "file.txt", cwd=str(seed))
    git("commit", "-m", "seed", cwd=str(seed))
    git("tag", "v1", cwd=str(seed))
    (seed / "file.txt").write_text("hello again\n")
    git("commit", "-am", "second", cwd=str(seed))
    git("branch", "side", cwd=str(seed))
    git("push", str(remote), "main", "side", "v1", cwd=str(seed))
    return remote


@pytest.fixture
def deep_remote(tmp_path_factory):
    base = Path(tempfile.mkdtemp())
    try:
        yield make_deep_remote(base)
    finally:
        shutil.rmtree(str(base), ignore_errors=True)


@pytest.mark.covers("git clone")
def test_git_clone_names_the_remote(pair: RepoPair, deep_remote) -> None:
    """`--remote` names the remote the clone creates, which shows up in
    every remote-tracking bookmark the clone imports."""
    pair.init()
    clone_both(pair, str(deep_remote), "named", "--remote", "upstream")


@pytest.mark.covers("git clone", "--remote")
def test_git_clone_default_remote_is_origin(pair: RepoPair, deep_remote) -> None:
    pair.init()
    clone_both(pair, str(deep_remote), "origin", "--remote", "origin")


GIT_CLONE_COLOCATE_ARGV = [["--colocate"], ["--no-colocate"]]


@pytest.mark.covers("git clone", "--colocate", "--no-colocate")
@pytest.mark.parametrize("argv", GIT_CLONE_COLOCATE_ARGV,
                         ids=lambda a: a[0].lstrip("-"))
def test_git_clone_colocation(pair: RepoPair, deep_remote, argv) -> None:
    """`--colocate` puts a `.git` beside `.jj` so Git tools work in the
    same directory; `--no-colocate` hides it inside `.jj`. The commits
    are the same either way -- what differs is where they live."""
    pair.init()
    clone_both(pair, str(deep_remote), "colo", *argv)


GIT_CLONE_BRANCH_ARGV = [["-b", "side"], ["--branch", "side"]]


@pytest.mark.covers("git clone", "-b", "--branch")
@pytest.mark.parametrize("argv", GIT_CLONE_BRANCH_ARGV,
                         ids=lambda a: a[0].lstrip("-"))
def test_git_clone_one_branch(pair: RepoPair, deep_remote, argv) -> None:
    """`-b` fetches only the branches it names and starts the working
    copy on the first of them. It is not the remote's default branch, so
    no local bookmark is created for it."""
    pair.init()
    clone_both(pair, str(deep_remote), "branch", *argv)


@pytest.mark.covers("git clone", "--depth")
def test_git_clone_shallow(pair: RepoPair, deep_remote) -> None:
    """A shallow clone stops after the given number of commits. git
    ignores `--depth` on a plain path, so the source is a `file://` URL
    -- which is the shape a reader would use for a real shallow clone
    anyway."""
    pair.init()
    clone_both(pair, f"file://{deep_remote}", "shallow", "--depth", "1")


def _sha256_remote(base: Path) -> Path:
    """A bare SHA-256 remote with one commit on `main`."""
    remote = base / "remote.git"
    seed = base / "seed"
    env = {**os.environ, "GIT_AUTHOR_DATE": PIN_TIME,
           "GIT_COMMITTER_DATE": PIN_TIME, "GIT_EDITOR": "true"}
    identity = ["-c", "user.email=a@b.c", "-c", "user.name=A",
                "-c", "tag.gpgsign=false", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "--object-format=sha256",
                    "--bare", "-b", "main", str(remote)],
                   check=True, capture_output=True, env=env)
    subprocess.run(["git", "init", "--object-format=sha256",
                    "-b", "main", str(seed)],
                   check=True, capture_output=True, env=env)
    (seed / "file.txt").write_text("hello\n")
    subprocess.run(["git", *identity, "add", "file.txt"],
                   cwd=str(seed), check=True, capture_output=True,
                   env=env)
    subprocess.run(["git", *identity, "commit", "-m", "seed"],
                   cwd=str(seed), check=True, capture_output=True,
                   env=env)
    subprocess.run(["git", "push", str(remote), "main"],
                   cwd=str(seed), check=True, capture_output=True,
                   env=env)
    return remote


@pytest.mark.covers("git clone", "--object-hash")
def test_git_clone_object_hash_sha256(pair: RepoPair, tmp_path) -> None:
    """`--object-hash sha256` clones a SHA-256 remote into a SHA-256
    repo on both sides; the file contents are the same either way."""
    pair.init()
    clone_both(pair, f"file://{_sha256_remote(tmp_path)}", "sha256",
               "--object-hash", "sha256")


@pytest.mark.covers("git clone")
def test_git_clone_takes_the_remotes_object_format(pair: RepoPair, tmp_path) -> None:
    """Since jj 0.48 a clone with no `--object-hash` retries in the
    remote's object format when the configured one does not match."""
    pair.init()
    clone_both(pair, f"file://{_sha256_remote(tmp_path)}", "sha256")


GIT_CLONE_TAG_ARGV = [["--tag", "v1"], ["-t", "v1"]]


@pytest.mark.covers("git clone", "--tag", "-t")
@pytest.mark.parametrize("argv", GIT_CLONE_TAG_ARGV,
                         ids=lambda a: a[0].lstrip("-"))
def test_git_clone_one_tag(pair: RepoPair, deep_remote, argv) -> None:
    """`--tag` fetches only the tags it names: the remote's other refs
    stay home, the way `-b` narrows branches."""
    pair.init()
    clone_both(pair, str(deep_remote), f"tag-{argv[0].lstrip('-')}",
               *argv)


# -- bookmark set and move -----------------------------------------------------
#
# The two are close enough to confuse: `set` names bookmarks and creates
# what is missing, `move` selects bookmarks -- by name pattern, by where
# they point, or both -- and only ever moves what is already there.
# Neither will move a bookmark anywhere but forward without `-B`.


BOOKMARK_SET_ARGV = [
    ["-r", rev("two")],
    ["--revision", rev("two")],
    ["--to", rev("two")],
]


@pytest.mark.covers("bookmark set", "-r", "--revision", "--to")
@pytest.mark.parametrize("argv", BOOKMARK_SET_ARGV,
                         ids=lambda a: a[0].lstrip("-"))
def test_bookmark_set_by_each_spelling(pair: RepoPair, argv) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "set", "main", *argv])
    pair.assert_parity()


@pytest.mark.covers("bookmark set")
def test_bookmark_set_creates_what_is_missing(pair: RepoPair) -> None:
    """`set` is the one that creates. It takes several names at once,
    and defaults the revision to `@`."""
    chain(pair)
    pair.op(jj=["bookmark", "set", "fresh", "other"])
    pair.assert_parity()


@pytest.mark.covers("bookmark set")
def test_bookmark_set_moves_backwards(pair: RepoPair) -> None:
    """`main` sits on 'one'. Since jj 0.48 a move to 'base' goes ahead
    with a warning, and `--allow-backwards` is a hidden no-op."""
    chain(pair)
    pair.op(jj=["bookmark", "set", "main", "-r", rev("base")])
    pair.assert_parity()
    pair.op(jj=["bookmark", "set", "main", "-r", rev("two"), "--allow-backwards"])
    pair.op(jj=["bookmark", "set", "main", "-r", rev("one"), "-B"])
    pair.assert_parity()


@pytest.mark.covers("bookmark move")
def test_bookmark_move_by_name(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "move", "main", "--to", rev("two")])
    pair.assert_parity()


@pytest.mark.covers("bookmark move", "-t", "--to")
def test_bookmark_move_matches_a_name_pattern(pair: RepoPair) -> None:
    """A name is a pattern, so one argument moves a set of bookmarks --
    and leaves the ones it does not match where they are."""
    chain(pair)
    pair.op(jj=["bookmark", "create", "feature-one", "-r", rev("base")])
    pair.op(jj=["bookmark", "create", "feature-two", "-r", rev("base")])
    pair.op(jj=["bookmark", "create", "other", "-r", rev("base")])
    pair.op(jj=["bookmark", "move", "feature-*", "-t", rev("two")])
    pair.assert_parity()


BOOKMARK_MOVE_FROM_ARGV = [["-f"], ["--from"]]


@pytest.mark.covers("bookmark move", "-f", "--from")
@pytest.mark.parametrize("argv", BOOKMARK_MOVE_FROM_ARGV,
                         ids=lambda a: a[0].lstrip("-"))
def test_bookmark_move_from_a_revision(pair: RepoPair, argv) -> None:
    """`--from` selects by where a bookmark points rather than by name,
    so it moves every bookmark sitting on that revision."""
    chain(pair)
    pair.op(jj=["bookmark", "create", "also-here", "-r", rev("one")])
    pair.op(jj=["bookmark", "create", "elsewhere", "-r", rev("base")])
    pair.op(jj=["bookmark", "move", *argv, rev("one"), "--to", rev("two")])
    pair.assert_parity()


@pytest.mark.covers("bookmark move")
def test_bookmark_move_goes_backwards(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["bookmark", "move", "main", "--to", rev("base")])
    pair.assert_parity()
    pair.op(jj=["bookmark", "move", "main", "--to", rev("two"), "-B"])
    pair.op(jj=["bookmark", "move", "main", "--to", rev("one"),
                "--allow-backwards"])
    pair.assert_parity()


@pytest.mark.covers("bookmark move")
def test_bookmark_move_to_where_it_already_is(pair: RepoPair) -> None:
    """A bookmark already on the target is not a move and not an error:
    jj says there is nothing to update and writes nothing."""
    chain(pair)
    pair.op(jj=["bookmark", "move", "main", "--to", rev("one")])
    pair.assert_parity()


# -- metaedit ------------------------------------------------------------------


@pytest.mark.covers("metaedit", "-m", "--message")
@pytest.mark.parametrize("flag", ["-m", "--message"])
def test_metaedit_sets_the_description(pair: RepoPair, flag) -> None:
    """`metaedit -m` is `describe -m` without the editor, and it takes
    several revisions at once."""
    chain(pair)
    pair.op(jj=["metaedit", rev("one"), rev("two"), flag, "renamed"])
    pair.assert_parity()


@pytest.mark.covers("metaedit", "--update-change-id")
def test_metaedit_generates_a_new_change_id(pair: RepoPair) -> None:
    """The commit keeps its content and its description, and stops
    being the same change."""
    chain(pair)
    pair.op(jj=["metaedit", "-r", rev("one"), "--update-change-id"])
    pair.assert_parity()


@pytest.mark.covers("metaedit", "--author-timestamp")
def test_metaedit_sets_the_author_date(pair: RepoPair) -> None:
    chain(pair)
    pair.op(jj=["metaedit", "-r", rev("one"),
                "--author-timestamp", "2000-01-23T01:23:45+00:00"])
    pair.assert_parity()


@pytest.mark.covers("metaedit", "--update-author-timestamp")
def test_metaedit_updates_the_author_date(pair: RepoPair) -> None:
    """The author date becomes now, and the author name and email stay.
    The harness pins the clock, so both sides stamp the same instant."""
    chain(pair)
    pair.op(jj=["metaedit", "-r", rev("one"), "--update-author-timestamp"])
    pair.assert_parity()


@pytest.mark.covers("metaedit", "--update-author")
def test_metaedit_updates_the_author(pair: RepoPair) -> None:
    """The author becomes the configured user and the author date stays
    where it was, which is what separates this from the timestamp flag."""
    chain(pair)
    pair.op(jj=["metaedit", "-r", rev("one"), "--author",
                "Someone Else <else@example.com>"])
    pair.op(jj=["metaedit", "-r", rev("one"), "--update-author"])
    pair.assert_parity()


@pytest.mark.covers("metaedit", "--force-rewrite")
def test_metaedit_force_rewrite(pair: RepoPair) -> None:
    """Asking for metadata a commit already has changes nothing.
    `--force-rewrite` rewrites it anyway, which restamps the committer
    and so moves the commit id."""
    chain(pair)
    pair.op(jj=["metaedit", "-r", rev("one"), "-m", "one"])
    pair.assert_parity()
    pair.op(jj=["metaedit", "-r", rev("one"), "--force-rewrite"])
    pair.assert_parity()


# -- git fetch -----------------------------------------------------------------
#
# One set of remotes serves both sides here. A fetch reads a remote and
# never writes it, so the two sides cannot decide anything for each
# other -- which is what forced `push_pair` to give each side its own.


def make_fetch_remotes(base: Path) -> dict:
    """Two bare remotes and the seed that fills the first one.

    `origin` carries four branches and a tag, so a pattern has something
    to select and something to leave behind. `upstream` carries its own
    history, which makes `--all-remotes` visibly different from fetching
    one. The seed comes back so a scenario can move `origin` on and
    fetch again.
    """
    env = {**os.environ, "GIT_AUTHOR_DATE": PIN_TIME,
           "GIT_COMMITTER_DATE": PIN_TIME, "GIT_EDITOR": "true"}
    identity = ["-c", "user.email=a@b.c", "-c", "user.name=A",
                "-c", "tag.gpgsign=false", "-c", "commit.gpgsign=false"]

    def git(*args, cwd=None):
        subprocess.run(["git", *identity, *args], cwd=cwd, check=True,
                       capture_output=True, env=env)

    origin = base / "origin.git"
    seed = base / "seed"
    git("init", "--bare", "-b", "main", str(origin))
    git("init", "-b", "main", str(seed))
    (seed / "file.txt").write_text("hello\n")
    git("add", "file.txt", cwd=str(seed))
    git("commit", "-m", "seed", cwd=str(seed))
    git("tag", "v1", cwd=str(seed))
    for name in ("feature-one", "feature-two", "side"):
        git("branch", name, cwd=str(seed))
    git("push", str(origin), "main", "feature-one", "feature-two", "side",
        "v1", cwd=str(seed))

    upstream = base / "upstream.git"
    other = base / "other"
    git("init", "--bare", "-b", "main", str(upstream))
    git("init", "-b", "main", str(other))
    (other / "other.txt").write_text("other\n")
    git("add", "other.txt", cwd=str(other))
    git("commit", "-m", "other seed", cwd=str(other))
    git("push", str(upstream), "main", cwd=str(other))

    def advance() -> None:
        """A second commit on `origin`'s `main` and `feature-one`."""
        (seed / "file.txt").write_text("hello again\n")
        git("commit", "-am", "second", cwd=str(seed))
        git("branch", "-f", "feature-one", "main", cwd=str(seed))
        git("push", "--force", str(origin), "main", "feature-one", cwd=str(seed))

    return {"origin": origin, "upstream": upstream, "advance": advance}


@contextlib.contextmanager
def fetch_pair(pair: RepoPair):
    """A pair of repositories that both know the same two remotes."""
    base = Path(tempfile.mkdtemp())
    try:
        remotes = make_fetch_remotes(base)
        pair.init()
        pair.op(jj=["git", "remote", "add", "origin", str(remotes["origin"])])
        pair.op(jj=["git", "remote", "add", "upstream", str(remotes["upstream"])])
        yield remotes
    finally:
        shutil.rmtree(str(base), ignore_errors=True)


@pytest.mark.covers("git fetch", "--branch")
def test_git_fetch_names_one_branch(pair: RepoPair) -> None:
    """Naming a branch fetches that one and no other -- and no tag
    either, which a plain fetch would have brought along."""
    with fetch_pair(pair):
        pair.op(jj=["git", "fetch", "--remote", "origin",
                    "--branch", "feature-one"])
        pair.assert_parity()


@pytest.mark.covers("git fetch", "-b")
def test_git_fetch_matches_a_branch_pattern(pair: RepoPair) -> None:
    """`-b` takes a glob, so one flag fetches a set. `side` and `main`
    match nothing here and stay away."""
    with fetch_pair(pair):
        pair.op(jj=["git", "fetch", "--remote", "origin", "-b", "feature-*"])
        pair.assert_parity()


@pytest.mark.covers("git fetch", "--remote")
def test_git_fetch_names_one_remote(pair: RepoPair) -> None:
    """The two remotes share no history, so fetching one and not the
    other is visible in the commits alone."""
    with fetch_pair(pair):
        pair.op(jj=["git", "fetch", "--remote", "upstream"])
        pair.assert_parity()


@pytest.mark.covers("git fetch", "--remote")
def test_git_fetch_matches_a_remote_pattern(pair: RepoPair) -> None:
    """A remote is named by a pattern too, and the flag repeats."""
    with fetch_pair(pair):
        pair.op(jj=["git", "fetch", "--remote", "up*"])
        pair.assert_parity()


@pytest.mark.covers("git fetch", "--all-remotes")
def test_git_fetch_all_remotes(pair: RepoPair) -> None:
    with fetch_pair(pair):
        pair.op(jj=["git", "fetch", "--all-remotes"])
        pair.assert_parity()


@pytest.mark.covers("git fetch", "--tracked")
def test_git_fetch_only_tracked_branches(pair: RepoPair) -> None:
    """A fetch imports a remote bookmark untracked. `--tracked` then
    asks only for the ones this repository tracks, so the remote can
    move both branches on and only the tracked one follows."""
    with fetch_pair(pair) as remotes:
        pair.op(jj=["git", "fetch", "--remote", "origin"])
        pair.op(jj=["bookmark", "track", "feature-one@origin"])
        remotes["advance"]()
        pair.op(jj=["git", "fetch", "--remote", "origin", "--tracked"])
        pair.assert_parity()


# Path arguments are filesets (#44, #39, #74): a pattern or an operator
# selects what jj selects, rather than naming a literal path.
_FILESET_ARGS = ["glob:*.txt", "~two.txt", "one.txt | two.txt", 'glob:"o*"']


@pytest.mark.parametrize("pattern", _FILESET_ARGS)
def test_read_commands_take_filesets(pair: RepoPair, pattern: str) -> None:
    chain(pair)
    pair.assert_output(["diff", "--summary", "--from", "root()", pattern])
    pair.assert_output(["file", "list", pattern])
    pair.assert_output(["file", "show", pattern])
    cli, py = pair.outputs_asymmetric(
        ["log", "--no-graph", "-T", 'commit_id ++ "\\n"', pattern],
        ["log", "--no-graph", "-T", "{{ commit_id }}\n", pattern])
    assert cli
    assert py == cli


def _md_and_py(pair: RepoPair) -> None:
    chain(pair)
    for side in ("cli", "py"):
        for name in ("a.md", "b.md", "c.py"):
            pair.write_wc_file(side, name, name.encode() + b"\n")


@pytest.mark.parametrize("pattern", ['glob:"*.md"', "~c.py", "a.md | c.py"])
def test_commit_takes_filesets(pair: RepoPair, pattern: str) -> None:
    _md_and_py(pair)
    pair.op(jj=["commit", "-m", "some", pattern])
    pair.assert_parity()


@pytest.mark.parametrize("pattern", ['glob:"*.md"', "~c.py"])
def test_split_takes_filesets(pair: RepoPair, pattern: str) -> None:
    _md_and_py(pair)
    pair.op(jj=["split", "-m", "some", pattern])
    pair.assert_parity()


def test_squash_takes_filesets(pair: RepoPair) -> None:
    _md_and_py(pair)
    pair.op(jj=["squash", "--into", "@-", "a.md | c.py"])
    pair.assert_parity()


def test_restore_takes_filesets(pair: RepoPair) -> None:
    _md_and_py(pair)
    pair.op(jj=["restore", "glob:*.md"])
    pair.assert_parity()


def _clean_merge(pair: RepoPair) -> None:
    """base <- one (adds one.txt), base <- two (adds two.txt), and an
    empty merge of the two on top: it resolves nothing itself."""
    pair.init()
    pair.op(files={"base.txt": b"base\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "one"])
    pair.op(files={"one.txt": b"one\n"}, jj=["status"])
    pair.op(jj=["new", rev("base"), "-m", "two"])
    pair.op(files={"two.txt": b"two\n"}, jj=["status"])
    pair.op(jj=["new", rev("one"), rev("two"), "-m", "merge"])


@pytest.mark.parametrize("fmt", ["--summary", "--stat", "--git", "--name-only", "--types"])
def test_diff_of_a_merge_is_against_its_merged_parents(pair: RepoPair, fmt: str) -> None:
    """A merge that resolves nothing shows no change (#40)."""
    _clean_merge(pair)
    pair.assert_output(["diff", fmt, "-r", "@"])
    pair.assert_output(["show", fmt, "-r", "@"])
    pair.assert_output(["log", "--no-graph", "-r", "@", "-T", "builtin_log_compact", fmt])


@pytest.mark.parametrize("revset", [f"{rev('one')} | {rev('two')}", f"({rev('base')})::",
                                    f"({rev('one')} | {rev('two')})::@"])
def test_diff_of_a_revision_range(pair: RepoPair, revset: str) -> None:
    """The roots' parents merged, to the heads merged."""
    _clean_merge(pair)
    pair.assert_output(["diff", "--summary", "-r", revset])


def test_diff_of_a_revision_set_with_a_gap_fails(pair: RepoPair) -> None:
    """one::@ leaves two out, a hole between root and head."""
    _clean_merge(pair)
    assert pair.op(jj=["diff", "-r", f"({rev('one')})::@"], may_fail=True) != 0


def test_an_unresolvable_trunk_alias_falls_back_to_root(pair: RepoPair) -> None:
    """A trunk() alias naming a gone remote bookmark warns and runs with
    trunk() as root(), on both sides (#38)."""
    chain(pair)
    pair.add_config("[revset-aliases]\n'trunk()' = 'master@origin'")
    pair.assert_output(["log", "-T", "builtin_log_compact"])
    pair.assert_output(["log", "-r", "trunk()", "-T", "builtin_log_compact"])
    pair.assert_output(["bookmark", "list"])
    pair.op(jj=["new", "-m", "after"])
    pair.assert_parity()


def _conflicting_siblings(pair: RepoPair) -> None:
    """base <- left, base <- right <- top: left and right both rewrite
    f.txt, so moving right onto left conflicts it and top."""
    pair.init()
    pair.op(files={"f.txt": b"base\n"}, jj=["describe", "-m", "base"])
    pair.op(jj=["new", "-m", "left"])
    pair.op(files={"f.txt": b"left\n"}, jj=["status"])
    pair.op(jj=["new", rev("base"), "-m", "right"])
    pair.op(files={"f.txt": b"right\n"}, jj=["status"])
    pair.op(jj=["new", "-m", "top"])


@pytest.mark.parametrize("argv", [
    ["rebase", "-s", rev("right"), "-d", rev("left")],
    ["describe", "-r", rev("right"), "-m", "right, renamed"],
    ["new", rev("left")],
    ["edit", rev("left")],
])
def test_a_write_reports_what_it_changed(pair: RepoPair, argv: list[str]) -> None:
    """Every write ends with jj's report: rebased descendants, where `@`
    went and which conflicts appeared (#41)."""
    _conflicting_siblings(pair)
    pair.op(jj=argv)
    pair.assert_parity()
    jj_err, py_err = pair.stderr
    for line in jj_err.splitlines():
        if line.startswith(("Rebased", "Working copy", "Parent commit", "Added",
                            "New conflicts", "Existing conflicts", "  ", "Hint:",
                            "Warning: There are unresolved", "Then ", "Once ",
                            "the ", "one of", "To resolve")):
            assert line.replace("jj ", "pyjj ").replace("`jj", "`pyjj") in py_err.splitlines(), (
                f"missing {line!r}\njj:\n{jj_err}\npyjj:\n{py_err}")


def test_a_conflicting_rebase_reports_like_jj(pair: RepoPair) -> None:
    """Verbatim, but for the program name in the hint. The empty `top`
    is conflicted too, and jj leaves it out of the count."""
    _conflicting_siblings(pair)
    pair.op(jj=["rebase", "-s", rev("right"), "-d", rev("left")])
    jj_err, py_err = pair.stderr
    assert "New conflicts appeared in 1 commits:" in jj_err
    assert jj_err.replace("  jj ", "  pyjj ").replace("`jj ", "`pyjj ") == py_err


def test_push_and_track_warn_as_jj_does(pair: RepoPair) -> None:
    """Names that match nothing, an empty push and a no-op track or
    untrack each say so on stderr, in jj's words (#56)."""
    with push_pair(pair):
        steps = [
            ["git", "push"],
            ["git", "push", "--bookmark", "nosuch"],
            ["bookmark", "create", "feature"],
            ["git", "push", "--bookmark", "feature"],
            ["bookmark", "track", "feature@origin"],
            ["bookmark", "untrack", "feature@origin"],
            ["bookmark", "untrack", "feature@origin"],
            ["bookmark", "track", "feature@origin"],
        ]
        for argv in steps:
            pair.op(jj=argv)
            jj_err, py_err = pair.stderr
            assert jj_err == py_err, f"{argv}\njj:\n{jj_err}\npyjj:\n{py_err}"
        pair.assert_parity()


def _assert_same_refusal(pair: RepoPair, argv: list[str]) -> None:
    """Both refuse `argv` with the same error and hints, but for the
    program name in a hint's command."""
    pair.op(jj=argv, may_fail=True)
    jj_err, py_err = pair.stderr
    assert jj_err.startswith("Error: "), jj_err
    expected = jj_err.replace("`jj ", "`pyjj ")
    assert _sorted_targets(expected) == _sorted_targets(py_err), (
        f"{argv}\njj:\n{jj_err}\npyjj:\n{py_err}")


def _sorted_targets(stderr: str) -> str:
    """A conflicted ref's targets, sorted. Concurrent operations merge in
    end-time order; the two sides pin one time, so the tie falls to the
    operation ids, which differ because each records its own command."""
    return re.sub(r"(select single revision from: )(.*)",
                  lambda m: m.group(1) + ", ".join(sorted(m.group(2).split(", "))), stderr)


def test_merging_concurrent_operations_reports_as_jj_does(pair: RepoPair) -> None:
    """The next command after two concurrent operations says it merged
    them, and how many commits the merge rebased."""
    chain(pair)
    pair.op(jj=["describe", "-r", rev("one"), "-m", "one, renamed"])
    pair.op(jj=["describe", "-r", rev("two"), "-m", "two, renamed", "--at-op", "@-"])
    pair.op(jj=["status"])
    jj_err, py_err = pair.stderr
    assert jj_err.startswith("Concurrent modification detected"), jj_err
    assert jj_err == py_err
    pair.assert_parity()


def test_at_op_leaves_concurrent_operations_unmerged(pair: RepoPair) -> None:
    """`--at-op @` with two operation heads refuses as jj does, and a
    read at a past operation merges nothing (#82)."""
    chain(pair)
    pair.op(jj=["describe", "-r", rev("one"), "-m", "one, renamed"])
    pair.op(jj=["describe", "-r", rev("two"), "-m", "two, renamed", "--at-op", "@-"])
    pair.op(jj=["log", "--at-op", "@"], may_fail=True)
    jj_err, py_err = pair.stderr
    assert jj_err.startswith('Error: The "@" expression resolved to more than one operation')
    def masked(err: str) -> list[str]:
        return [re.sub(r"\b[0-9a-f]{12}\b", "<op>", line) for line in err.splitlines()]
    assert masked(jj_err) == masked(py_err)
    pair.op(jj=["log", "--at-op", "@-"], may_fail=True)
    for repo in (pair.cli_repo, pair.py_repo):
        assert len(list((repo / ".jj/repo/op_heads/heads").iterdir())) == 2


def test_a_command_exports_refs_a_concurrent_merge_moved(pair: RepoPair) -> None:
    """After a merge of concurrent operations, the next command exports
    the merged bookmarks to Git, as jj's `import_export_git_refs` does
    after every snapshot."""
    chain(pair)
    pair.op(jj=["describe", "-r", rev("one"), "-m", "one, renamed"])
    pair.op(jj=["bookmark", "create", "c", "-r", rev("base"), "--at-op", "@-"])
    pair.op(jj=["status"])
    pair.assert_parity()


def test_a_command_imports_what_git_did(pair: RepoPair) -> None:
    """A branch made with plain git is a bookmark at the next command."""
    chain(pair)
    for repo in (pair.cli_repo, pair.py_repo):
        subprocess.run(["git", "branch", "from-git", "HEAD~1"], cwd=repo, check=True,
                       capture_output=True, env={**os.environ, "HOME": str(pair.home)})
    pair.op(jj=["status"])
    jj_err, py_err = pair.stderr
    assert "Done importing changes from the underlying Git repo." in jj_err
    assert jj_err == py_err
    pair.assert_parity()


def test_status_marks_conflicted_and_unsynced_bookmarks(pair: RepoPair) -> None:
    """`c??` for a conflicted bookmark, with jj's closing warning, and
    `d*` for one its Git ref has not caught up with (#57)."""
    chain(pair)
    pair.op(jj=["bookmark", "create", "c", "-r", rev("one")])
    pair.op(jj=["bookmark", "set", "c", "-r", "@"])
    pair.op(jj=["bookmark", "set", "c", "-r", rev("base"), "--allow-backwards",
                "--at-op", "@-"])
    pair.op(jj=["bookmark", "create", "d", "-r", "@-"])
    pair.op(jj=["bookmark", "set", "d", "-r", "@", "--ignore-working-copy"])
    out, py_out = pair.outputs(["status"])
    assert "c??" in out and "d*" in out and "These bookmarks have conflicts" in out, out
    assert out.replace("`jj ", "`pyjj ") == py_out
    pair.assert_output(["log", "-r", "all()", "-T", "builtin_log_compact"])
    _, default = pair.outputs(["log", "-r", "all()"])
    assert "c??" in default and "d*" in default and "d@git" in default, default


def test_log_marks_a_divergent_change(pair: RepoPair) -> None:
    """Each version of a divergent change shows its offset and
    `(divergent)`, in the default row as in jj's (#57)."""
    chain(pair)
    pair.op(jj=["describe", "-r", rev("two"), "-m", "two again"])
    pair.op(jj=["describe", "-r", rev("two"), "-m", "two, once more", "--at-op", "@-"])
    pair.op(jj=["status"])
    # Which version is `@` follows the tied operation merge (see
    # `_sorted_targets`), so the rows compare as a set.
    # The offsets follow that merge too, so their digits are masked.
    jj_rows, py_rows = (sorted(re.sub(r"/\d+ ", "/N ", out).splitlines()) for out in pair.outputs(
        ["log", "-r", "all()", "-T", "builtin_log_compact", "--no-graph"]))
    assert jj_rows == py_rows
    for graph in pair.outputs(["log", "-r", "all()", "-T", "builtin_log_compact"]):
        assert graph.startswith("@  "), graph
    _, default = pair.outputs(["log", "-r", "all()"])
    assert default.count("(divergent)") == 2 and "/0" in default and "/1" in default, default


def test_a_refused_file_is_warned_about_and_listed(pair: RepoPair) -> None:
    """A new file over `snapshot.max-new-file-size` stays untracked, as
    in jj, and pyjj says so: the warning and hint on every command, and
    `status` lists it, a new directory collapsed to its name (#76)."""
    chain(pair)
    big = b"x" * 2_000_000
    pair.op(files={"big.bin": big, "assets/a.bin": big, "assets/b.bin": big},
            jj=["status"])
    jj_err, py_err = pair.stderr
    assert "Refused to snapshot some files:" in jj_err
    assert jj_err.replace("`jj ", "`pyjj ") == py_err
    jj_out, py_out = pair.stdout
    assert "Untracked paths:\n? assets/\n? big.bin\n" in jj_out, jj_out
    assert jj_out == py_out
    pair.op(jj=["log", "-r", "@"])
    jj_err, py_err = pair.stderr
    assert "Refused to snapshot some files:" in jj_err
    assert jj_err.replace("`jj ", "`pyjj ") == py_err
    pair.assert_parity()


_IMMUTABLE_MAIN = ["--config", 'revset-aliases."immutable_heads()"="main"']


@pytest.mark.parametrize("argv", [
    [*_IMMUTABLE_MAIN, "describe", "-r", "main", "-m", "x"],
    [*_IMMUTABLE_MAIN, "abandon", rev("base")],
    [*_IMMUTABLE_MAIN, "absorb", "--into", "main"],
    ["describe", "-r", "root()", "-m", "x"],
])
def test_an_immutable_refusal_hints_as_jj_does(pair: RepoPair, argv: list[str]) -> None:
    """The commit's summary, why immutability exists, where to read
    more and how many immutable commits the rewrite reaches (#57)."""
    chain(pair)
    pair.op(files={"one.txt": b"one\nmore\n"}, jj=["status"])
    _assert_same_refusal(pair, argv)


def test_an_unresolved_revision_hints_as_jj_does(pair: RepoPair) -> None:
    """A misspelt name, a remote-only bookmark, a divergent change and
    a conflicted bookmark each get jj's hints, wherever the revset is
    read (#57)."""
    chain(pair)
    pair.op(jj=["bookmark", "create", "c", "-r", rev("one")])
    pair.op(jj=["bookmark", "set", "c", "-r", rev("two")])
    pair.op(jj=["bookmark", "set", "c", "-r", rev("base"), "--allow-backwards",
                "--at-op", "@-"])
    pair.op(jj=["describe", "-r", rev("two"), "-m", "two again"])
    pair.op(jj=["describe", "-r", rev("two"), "-m", "two, once more", "--at-op", "@-"])
    pair.op(jj=["status"])
    for argv in (["log", "-r", "mian"], ["new", "mian"], ["log", "-r", "c"],
                 ["log", "-r", "c-"], ["show", "c"]):
        _assert_same_refusal(pair, argv)
    # Only jj's side is read; pyjj's request is a stand-in.
    change, _ = pair.outputs_asymmetric(
        ["log", "--no-graph", "-r", rev("two again"), "-T", "change_id.short()"],
        ["log", "--no-graph", "-r", "root()", "-T", "{{ '' }}"])
    _assert_same_refusal(pair, ["log", "-r", change.strip()])


def test_a_commit_summary_lists_remote_bookmarks_as_jj_does(pair: RepoPair) -> None:
    """An untracked `main@origin` shows beside the commit, as jj's
    `bookmarks` keyword lists it; a tracked, synced one does not."""
    with push_pair(pair):
        pair.assert_output(["status"])
        pair.op(jj=["bookmark", "track", "main@origin"])
        pair.assert_output(["status"])
        pair.assert_output(["workspace", "list"])
