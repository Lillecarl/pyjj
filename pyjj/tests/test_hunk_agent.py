"""Agent-oriented hunk specs (hunk- and line-level) via pyjj.hunk and the CLI."""

import json
import subprocess
import sys
from pathlib import Path

import pyjj.hunk as hunk_mod
import pyjj_bindings
import pytest


def _selected(before, after, file_spec, default="reset"):
    spec = hunk_mod.parse_spec(json.dumps({"files": {"f": file_spec}, "default": default}))
    return hunk_mod.select_content("f", before, after, spec.files["f"], spec.default)


def _select(before, after, file_spec, default="reset"):
    return _selected(before, after, file_spec, default).content


def test_indices_follow_jjs_line_diff():
    before = b"a\nb\nc\nd\ne\n"
    after = b"a\nB\nc\nX\nY\ne\n"
    ours = hunk_mod.get_hunks(before, after)
    jj = pyjj_bindings.diff_hunks(before, after)
    assert [(h.index, h.removed, h.added) for h in ours] == [
        (h.index, h.before, h.after) for h in jj]
    assert [(h.old.start, h.new.start) for h in ours] == [(2, 2), (4, 4)]


def test_new_splits_adjacent_added_lines():
    before, after = b"a\nb\n", b"a\nONE\nTWO\nb\n"
    assert _select(before, after, {"new": [2]}) == b"a\nONE\nb\n"
    assert _select(before, after, {"new": [3]}) == b"a\nTWO\nb\n"


def test_a_range_ignores_the_unchanged_lines_inside_it():
    before, after = b"a\nb\nc\n", b"a\nX\nb\nY\nc\n"
    assert _select(before, after, {"new": [[1, 3]]}) == b"a\nX\nb\nc\n"
    assert _select(before, after, {"new": [[1, 5]]}) == after


def test_a_range_without_a_changed_line_names_the_changed_ones():
    before, after = b"a\nb\nc\n", b"a\nX\nb\nY\nc\n"
    with pytest.raises(ValueError, match=r"new 3 holds no added line; its added lines are 2, 4"):
        _select(before, after, {"new": [3]})


def test_new_on_a_pure_deletion_points_at_old():
    before, after = b"a\nb\nc\n", b"a\nc\n"
    with pytest.raises(ValueError, match="no added lines; select with 'old'"):
        _select(before, after, {"new": [2]})
    assert _select(before, after, {"old": [2]}) == after


def test_old_numbers_removed_lines_as_in_the_parent():
    before, after = b"a\nb\nc\nd\n", b"a\nd\n"
    assert _select(before, after, {"old": [3]}) == b"a\nb\nd\n"


def test_a_replace_needs_both_sides():
    before, after = b"a\nold\nz\n", b"a\nnew\nz\n"
    half = _selected(before, after, {"new": [2]})
    assert half.content == b"a\nold\nnew\nz\n"
    assert any("keeps every old one" in note for note in half.notes)
    whole = _selected(before, after, {"new": [2], "old": [2]})
    assert whole.content == after and whole.notes == []


def test_every_line_of_a_hunk_equals_the_hunk():
    before, after = b"a\nb\nc\nz\n", b"a\nB\nC\nD\nz\n"
    by_lines = _select(before, after, {"new": [[2, 4]], "old": [[2, 3]]})
    assert by_lines == _select(before, after, {"hunks": [0]}) == after


def test_hunks_and_lines_add_up():
    before, after = b"a\nb\nc\nd\n", b"A\nb\nc\nX\nY\nd\n"
    assert _select(before, after, {"hunks": [0], "new": [5]}) == b"A\nb\nc\nY\nd\n"


def test_an_added_file_by_line():
    assert _select(None, b"a\nb\n", {"new": [2]}) == b"b\n"
    assert _select(None, b"a\nb\n", {"new": [[1, 2]]}) == b"a\nb\n"


def test_a_deleted_file_by_line():
    assert _select(b"a\nb\n", None, {"old": [1]}) == b"b\n"
    assert _select(b"a\nb\n", None, {"old": [[1, 2]]}) is None


def test_a_last_line_without_a_newline():
    before, after = b"a\nb", b"a\nb\nc"
    hunks = hunk_mod.get_hunks(before, after)
    assert [(h.old.start, h.old.lines, h.new.start, h.new.lines) for h in hunks] == [(2, 1, 2, 2)]
    assert _select(before, after, {"new": [2, 3], "old": [2]}) == after


def test_a_hunk_by_id_prefix():
    before, after = b"base\n", b"base\na\n"
    hunk_id = hunk_mod.get_hunks(before, after)[0].id
    assert _select(before, after, {"hunks": [hunk_mod.short_hunk_id(hunk_id)]}) == after
    with pytest.raises(ValueError, match="no hunk 'hunk-00"):
        _select(before, after, {"hunks": ["hunk-00"]})


@pytest.mark.parametrize(("file_spec", "message"), [
    ({"ids": ["hunk-ab"]}, "put hunk ids in 'hunks'"),
    ({"lines": [[1, 2]]}, "with 'new'"),
    ({"hunks": [{"index": 0, "lines": [0]}]}, "select single lines with 'new' and 'old'"),
])
def test_retired_forms_say_what_replaced_them(file_spec, message):
    with pytest.raises(ValueError, match=message):
        hunk_mod.parse_spec(json.dumps({"files": {"f": file_spec}}))


@pytest.mark.parametrize("line", [0, [3, 2], [0, 1]])
def test_a_bad_line_range_is_refused(line):
    with pytest.raises(ValueError, match="1-based"):
        hunk_mod.parse_spec(json.dumps({"files": {"f": {"new": [line]}}}))


def test_a_bool_is_not_an_index():
    with pytest.raises(ValueError):
        hunk_mod.parse_spec(json.dumps({"files": {"f": {"hunks": [True]}}}))


def test_an_unknown_hunk_is_refused():
    with pytest.raises(ValueError, match="no hunk 3"):
        _select(b"a\n", b"b\n", {"hunks": [3]})


def test_a_hunk_selection_on_a_binary_file_is_refused():
    with pytest.raises(ValueError, match="binary"):
        _select(b"\xff\x00", b"\xfe\x00", {"hunks": [0]})


def test_a_kept_deletion_stays_a_deletion():
    assert _select(b"gone\n", None, {"action": "keep"}) is None
    assert _select(b"gone\n", None, {"hunks": [0]}) is None
    assert hunk_mod.select_content("f", b"gone\n", None, None, "keep").content is None


def test_action_with_hunks_is_refused():
    with pytest.raises(ValueError, match="action"):
        hunk_mod.parse_spec(json.dumps({"files": {"f": {"action": "keep", "hunks": [0]}}}))


def _cli(workspace, *args, stdin=None):
    return subprocess.run(
        [sys.executable, "-m", "pyjj_cli", "-R", str(workspace.workspace_root), *args],
        capture_output=True, text=True, input=stdin, cwd=workspace.workspace_root)


@pytest.fixture
def edited(workspace):
    """`a.txt` committed as four lines, then edited in the working copy:
    line 1 replaced, line 3 replaced, line 5 added."""
    root = Path(workspace.workspace_root)
    (root / "a.txt").write_text("line1\nline2\nline3\nline4\n")
    assert _cli(workspace, "commit", "-m", "base").returncode == 0
    (root / "a.txt").write_text("LINE1\nline2\nLINE3\nline4\nline5\n")
    return root


def test_cli_list_text_numbers_each_changed_line(workspace, edited):
    result = _cli(workspace, "hunk", "list", "--format", "text")
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == "M a.txt (3 hunks)"
    assert lines[1].startswith("  hunk 0 replace hunk-") and len(lines[1].split()[-1]) == 17
    assert lines[2:4] == ["    -1 line1", "    +1 LINE1"]
    assert lines[-1] == "    +5 line5"


def test_cli_list_filters_by_path(workspace, edited):
    (edited / "b.txt").write_text("b\n")
    only_b = json.loads(_cli(workspace, "hunk", "list", "b.txt").stdout)
    assert [f["path"] for f in only_b["files"]] == ["b.txt"]
    missing = _cli(workspace, "hunk", "list", "nope")
    assert "no changes in: nope" in missing.stderr


def test_cli_commit_takes_lines_and_a_message(workspace, settings, edited):
    spec = json.dumps({"files": {"a.txt": {"new": [5]}}})
    result = _cli(workspace, "hunk", "commit", spec, "-m", "add line5")
    assert result.returncode == 0, result.stderr
    repo = workspace.load_at_head()
    committed = repo.resolve_single(settings, "@-")
    assert committed.description.strip() == "add line5"
    assert committed.read_file("a.txt") == b"line1\nline2\nline3\nline4\nline5\n"


def test_cli_commit_without_a_message_is_refused(workspace, edited):
    result = _cli(workspace, "hunk", "commit", '{"files": {"a.txt": {"new": [5]}}}')
    assert result.returncode == 2
    assert "-m MESSAGE or --stdin" in result.stderr


def test_cli_commit_message_from_stdin_and_spec_from_file(workspace, settings, edited, tmp_path):
    spec_file = tmp_path / "spec.yaml"
    spec_file.write_text("files:\n  a.txt:\n    hunks: [0]\n")
    result = _cli(workspace, "hunk", "commit", "--spec-file", str(spec_file), "--stdin",
                  stdin="first line\n")
    assert result.returncode == 0, result.stderr
    repo = workspace.load_at_head()
    assert repo.resolve_single(settings, "@-").description == "first line\n"


def test_cli_notes_a_half_replace(workspace, edited):
    result = _cli(workspace, "hunk", "commit", '{"files": {"a.txt": {"new": [1]}}}',
                  "-m", "half", "--dry-run")
    assert result.returncode == 0, result.stderr
    assert "Note: a.txt: hunk 0 replaces old 1 with new 1" in result.stderr


def test_cli_an_unchanged_path_is_refused(workspace, edited):
    result = _cli(workspace, "hunk", "commit", '{"files": {"src/a.txt": {"hunks": [0]}}}',
                  "-m", "x")
    assert result.returncode != 0
    assert "src/a.txt: not changed in this revision" in result.stderr
    assert "it changes a.txt" in result.stderr


def test_cli_split_by_id_prefix(workspace, settings, edited):
    data = json.loads(_cli(workspace, "hunk", "list").stdout)
    short = hunk_mod.short_hunk_id(data["files"][0]["hunks"][1]["id"])
    spec = json.dumps({"files": {"a.txt": {"hunks": [short]}}})
    result = _cli(workspace, "hunk", "split", spec, "-m", "line3 only")
    assert result.returncode == 0, result.stderr
    repo = workspace.load_at_head()
    first = repo.resolve_single(settings, "@-")
    assert first.description.strip() == "line3 only"
    assert first.read_file("a.txt") == b"line1\nline2\nLINE3\nline4\n"


def test_cli_squash_moves_chosen_lines_into_the_parent(workspace, settings):
    root = Path(workspace.workspace_root)
    (root / "a.txt").write_text("base\n")
    assert _cli(workspace, "commit", "-m", "base").returncode == 0
    (root / "a.txt").write_text("base\none\ntwo\n")
    result = _cli(workspace, "hunk", "squash", '{"files": {"a.txt": {"new": [3]}}}')
    assert result.returncode == 0, result.stderr
    repo = workspace.load_at_head()
    assert repo.resolve_single(settings, "@-").read_file("a.txt") == b"base\ntwo\n"
    assert repo.resolve_single(settings, "@").read_file("a.txt") == b"base\none\ntwo\n"


def test_cli_squash_into_an_older_revision(workspace, settings):
    root = Path(workspace.workspace_root)
    (root / "a.txt").write_text("a\n")
    assert _cli(workspace, "commit", "-m", "first").returncode == 0
    (root / "b.txt").write_text("b\n")
    assert _cli(workspace, "commit", "-m", "second").returncode == 0
    (root / "a.txt").write_text("a\nfix\n")
    result = _cli(workspace, "hunk", "squash", "--into", "@--",
                  '{"files": {"a.txt": {"new": [2]}}}')
    assert result.returncode == 0, result.stderr
    repo = workspace.load_at_head()
    first = repo.resolve_single(settings, "@--")
    assert first.description.strip() == "first"
    assert first.read_file("a.txt") == b"a\nfix\n"
    assert repo.resolve_single(settings, "@").read_file("a.txt") == b"a\nfix\n"
    assert repo.resolve_single(settings, "@").diff_from_parents(repo) == []


def test_cli_squash_refuses_r_with_into(workspace, edited):
    result = _cli(workspace, "hunk", "squash", "-r", "@", "--into", "@-",
                  '{"files": {"a.txt": {"new": [5]}}}')
    assert result.returncode == 2
    assert "use --from with --into" in result.stderr
