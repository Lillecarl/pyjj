"""The Pythonic layer: the edges the documentation examples do not
reach."""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "docs" / "examples"))

import fixtures

import pyjj


@pytest.fixture
def repo(tmp_path, monkeypatch) -> pyjj.Repo:
    root = tmp_path / "repo"
    builder = fixtures.build("stack", root, tmp_path / "home")
    for key, value in builder.env().items():
        monkeypatch.setenv(key, value)
    return pyjj.open(root)


def subjects(revs: pyjj.Revset) -> list[str]:
    return [c.subject for c in revs]


# ---- revsets, without a repository --------------------------------------

def test_symbol_quotes_what_would_be_syntax() -> None:
    assert str(pyjj.symbol('main"|all()')) == '"main\\"|all()"'


def test_operators_compose_in_jj_syntax() -> None:
    a, b = pyjj.Revset("a"), pyjj.Revset("b")
    assert str((a | b) - "c") == "((a)|(b))~(c)"
    assert str(b.since(a).roots()) == "roots((a)..(b))"
    assert str("x" & a) == "(x)&(a)"


def test_an_unbound_revset_says_how_to_bind_it() -> None:
    with pytest.raises(TypeError, match=r"repo\.revs"):
        list(pyjj.Revset("@"))


def test_change_id_round_trips_through_the_binding(repo) -> None:
    commit = repo["@-"]
    assert pyjj.ChangeId(commit.change_id).raw == commit.raw.change_id


# ---- reading --------------------------------------------------------------

def test_one_names_the_count(repo) -> None:
    with pytest.raises(pyjj.RevisionError, match="names 3 commits"):
        repo.revs("main..@-").one()


@pytest.mark.parametrize("ask", [
    lambda repo: repo["main..@-"],
    lambda repo: repo["nosuch"],
    lambda repo: repo.revs("none()").one(),
    lambda repo: repo.get("main..@-"),
    lambda repo: repo["root()"].parent,
])
def test_not_exactly_one_commit_is_one_error(repo, ask) -> None:
    with pytest.raises(pyjj.RevisionError) as raised:
        ask(repo)
    assert isinstance(raised.value, LookupError)


def test_a_verb_names_the_count_with_the_same_error(repo) -> None:
    with (pytest.raises(pyjj.RevisionError, match="names 3 commits"),
          repo.transaction("t") as tx):
        tx.describe("main..@-", "x")


def test_open_finds_the_workspace_from_a_subdirectory(repo, monkeypatch) -> None:
    monkeypatch.chdir(repo.root / "src")
    assert pyjj.open().root == repo.root
    assert pyjj.open(repo.root / "src").root == repo.root


def test_refs_and_string_lists_are_revisions(repo) -> None:
    main = repo.bookmarks["main"]
    assert repo[main] == main.target
    assert repo.revs(["main", "@-"]).count() == 2
    with repo.transaction("t") as tx:
        tx.bookmarks["copy"] = main
        moved = tx.new(main, "on main")
        tx.bookmarks["main"] = moved
        # A held Bookmark names the ref, so it sees the move.
        assert tx[main] == moved
    with pytest.raises(TypeError, match="a Bookmark, a Tag"):
        repo.revs([1]).count()


def test_refs_and_operations_are_values(repo) -> None:
    assert repo.bookmarks["main"] == repo.bookmarks["main"]
    assert len({repo.bookmarks["main"], repo.bookmarks["main"]}) == 1
    assert len({repo.operation, repo.operation}) == 1
    assert "raw" not in repr(repo.bookmarks["main"])


def test_commits_are_values(repo) -> None:
    assert repo["@-"] == repo["@-"]
    assert len({repo["@-"], repo["@-"], repo["@--"]}) == 2
    assert repo["@-"].id == repo["@-"].raw.id.hex()


def test_wrap_is_the_inverse_of_raw(repo) -> None:
    commit = repo["@-"]
    assert repo.wrap(commit.raw) == commit
    assert repo.wrap(commit.raw.id) == commit
    assert repo.wrap(repo.raw.operation).id == repo.operation.id


def test_tree_is_a_mapping(repo) -> None:
    tree = repo["@-"].tree
    assert "README.md" in tree
    assert "nope" not in tree
    with pytest.raises(KeyError):
        tree["nope"]
    assert set(tree) == {"README.md", "src/lexer.py", "src/main.py", "src/parser.py"}


def test_tree_kinds_and_the_executable_bit(repo) -> None:
    (repo.root / "run.sh").write_text("#!/bin/sh\n")
    (repo.root / "run.sh").chmod(0o755)
    (repo.root / "link").symlink_to("README.md")
    repo.snapshot()
    tree = repo["@"].tree
    kinds = {path: tree.kind(path) for path in ("run.sh", "link", "src", "nope")}
    assert kinds == {"run.sh": pyjj.FileKind.FILE, "link": pyjj.FileKind.SYMLINK,
                     "src": pyjj.FileKind.DIRECTORY, "nope": pyjj.FileKind.ABSENT}
    assert tree.is_executable("run.sh")
    assert not tree.is_executable("README.md")
    assert not tree.is_executable("link")
    with pytest.raises(KeyError):
        tree.is_executable("nope")


def test_a_missing_bookmark_is_a_key_error(repo) -> None:
    assert "main" in repo.bookmarks
    with pytest.raises(KeyError):
        repo.bookmarks["nope"]


# ---- transactions -------------------------------------------------------

def test_a_stale_commit_follows_its_change(repo) -> None:
    parser = repo["subject('add parser')"]
    with repo.transaction("t") as tx:
        tx.describe(parser, "first")
        again = tx.describe(parser, "second")
    assert again.change_id == parser.change_id
    assert subjects(repo.revs("main..@-")) == ["wire them up", "add lexer", "second"]
    assert not repo.revs("conflicts() | divergent()")


def test_an_abandoned_commit_does_not_follow(repo) -> None:
    lexer = repo["subject('add lexer')"]
    with pytest.raises(pyjj.PyjjError, match="abandoned"), repo.transaction("t") as tx:
        tx.abandon(lexer)
        tx.describe(lexer, "gone")


def test_reads_inside_a_block_see_the_block(repo) -> None:
    with repo.transaction("t") as tx:
        tx.describe("@-", "renamed")
        assert tx["@-"].subject == "renamed"
        assert repo["@-"].subject == "wire them up"
        made = tx.new("@", "fresh", edit=False)
        assert made.is_empty
        assert made.parent == tx["@"]


def test_rebase_revision_leaves_descendants(repo) -> None:
    with repo.transaction("t") as tx:
        tx.rebase(revisions="subject('add lexer')", onto="main")
    assert subjects(repo.revs("main..@-")) == ["wire them up", "add parser"]
    assert repo["subject('add lexer')"].parent == repo.bookmarks["main"].target


def test_rebase_source_brings_descendants(repo) -> None:
    with repo.transaction("t") as tx:
        tx.rebase(source="subject('add lexer')", onto="main")
    assert repo["subject('wire them up')"].parent.subject == "add lexer"
    assert repo["subject('add lexer')"].parent.subject == "Initial commit"


def test_fix_with_a_function_reaches_the_descendants(repo) -> None:
    def shout(path: str, content: bytes) -> bytes | None:
        return content.upper() if path.endswith("parser.py") else None

    with repo.transaction("t") as tx:
        fixed = tx.fix("subject('add parser')", fixer=shout)
    assert "add parser" in {c.subject for c in fixed.fixed}
    assert repo["subject('add parser')"].tree["src/parser.py"].startswith(b"DEF PARSE")
    assert repo["@"].tree["src/parser.py"].startswith(b"DEF PARSE")
    assert repo["subject('add lexer')"].tree["src/lexer.py"].startswith(b"def lex")


def _with_config(repo: pyjj.Repo, toml: str) -> pyjj.Repo:
    config = repo.root.parent / "home" / ".config" / "jj" / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(toml)
    return pyjj.open(repo.root)


def test_fix_runs_the_configured_tools_and_skips_a_failing_one(repo) -> None:
    repo = _with_config(repo, f"""
[fix.tools.a-broken]
command = ["{sys.executable}", "-c", "import sys; sys.exit('broken')"]
patterns = ["src"]
[fix.tools.b-upper]
command = ["tr", "a-z", "A-Z"]
patterns = ["glob:**/lexer.py"]
""")
    with repo.transaction("t") as tx:
        fixed = tx.fix("subject('add lexer')")
    assert repo["subject('add lexer')"].tree["src/lexer.py"].startswith(b"DEF LEX")
    assert repo["@"].tree["src/main.py"].startswith(b"from parser")
    failed = {(r.tool.name, r.path) for r in fixed.runs if r.failed}
    assert failed == {("a-broken", "src/lexer.py"), ("a-broken", "src/main.py")}
    # Every commit visited counts, the empty `@` too, as in jj's summary.
    assert fixed.checked == 3


def test_backend_names_the_store(repo) -> None:
    assert repo.backend == "git"


def test_gc_sweeps_and_the_repository_still_reads(repo) -> None:
    """What gc deletes was unreachable, so only the sweep running and
    the history surviving can be checked."""
    with repo.transaction("t") as tx:
        tx.abandon("@-")
    repo.gc(keep=timedelta(0))
    assert subjects(repo.revs("main..@")) == ["", "add lexer", "add parser"]


def test_gc_is_refused_on_a_past_view(repo) -> None:
    with pytest.raises(pyjj.PyjjError, match="gc: this view is pinned"):
        repo.at("@-").gc()


def test_run_each_a_function_in_each_revision(repo) -> None:
    def stamp(path: Path, commit: pyjj.Commit) -> None:
        # One file per change: the same path in parent and child would
        # conflict when the child's kept tree merges with the rebase.
        (path / f"{commit.change_id}.stamp").write_text(commit.subject)

    with repo.transaction("t") as tx:
        ran = tx.run_each(stamp, "main..@-")
    assert ran.rewritten == 3
    assert all(r.changed and not r.failed for r in ran.results)
    lexer = repo["subject('add lexer')"]
    assert lexer.tree[f"{lexer.change_id}.stamp"] == b"add lexer"


def test_run_each_a_failing_command_writes_nothing(repo) -> None:
    before = repo.operation
    with pytest.raises(pyjj.RunFailed, match="exit status: 3") as failed, \
            repo.transaction("t") as tx:
        tx.run_each(["sh", "-c", "echo hi; touch new; exit 3"], "@-")
    assert failed.value.stdout == b"hi\n"
    assert repo.operation == before


def test_run_each_keep_changes_keeps_a_failed_run(repo) -> None:
    with repo.transaction("t") as tx:
        ran = tx.run_each(["sh", "-c", "touch new; exit 3"], "@-", keep_changes=True)
    (result,) = ran.results
    assert result.failed and result.changed
    assert "new" in repo["@-"].tree


def test_fix_without_tools_is_a_config_error(repo) -> None:
    with pytest.raises(pyjj.fix.ConfigError, match="No `fix.tools`"), \
            repo.transaction("t") as tx:
        tx.fix()


def test_parallelize_makes_the_chain_siblings(repo) -> None:
    with repo.transaction("t") as tx:
        siblings = tx.parallelize("main..@-")
    main = repo.bookmarks["main"].target
    assert all(c.parent == main for c in siblings)
    assert "src/parser.py" not in repo["subject('wire them up')"].tree
    assert [p.subject for p in repo["@"].parents] == [
        "add parser", "add lexer", "wire them up"]


def test_parallelize_part_of_a_chain_leaves_the_rest_in_place(repo) -> None:
    with repo.transaction("t") as tx:
        tx.parallelize([repo["subject('add lexer')"], repo["subject('add parser')"]])
    wire = repo["subject('wire them up')"]
    assert [p.subject for p in wire.parents] == ["add parser", "add lexer"]
    assert repo["@"].parent == wire


def test_parallelize_plan_follows_jj() -> None:
    # a <- b <- c, d on b, m a merge of c and x.
    moves = pyjj.parallelize.plan(
        [("m", ["c", "x"]), ("c", ["b"]), ("b", ["a"]), ("a", ["r"])],
        [("d", ["b"]), ("e", ["m"])])
    assert moves.parents == {
        "a": ("r",), "b": ("r",), "c": ("r",), "m": ("r", "x"),
        "d": ("a", "b"), "e": ("a", "b", "c", "m")}
    assert moves.needs_rewrite == ("b", "c", "m")


def test_parallelize_a_single_commit_changes_nothing(repo) -> None:
    before = repo["@-"]
    with repo.transaction("t") as tx:
        assert tx.parallelize("@-") == [before]
    assert repo["@-"] == before


def test_set_executable_flips_every_file_under_a_path_in_one_rewrite(repo) -> None:
    with repo.transaction("t") as tx, pytest.warns(UserWarning, match="nope"):
        tx.set_executable(["src", "nope"], revision="@-")
    tree = repo["@-"].tree
    assert tree.is_executable("src/main.py")
    assert tree.is_executable("src/parser.py")
    assert not tree.is_executable("README.md")
    assert not repo.revs("divergent()")
    with repo.transaction("t") as tx:
        tx.set_executable(["src/main.py"], False, revision="@-")
    assert not repo["@-"].tree.is_executable("src/main.py")


def test_write_files_sets_and_removes_in_one_rewrite(repo) -> None:
    before = repo["@-"]
    with repo.transaction("t") as tx:
        written = tx.write_files({"new.txt": "hello\n", "README.md": b"replaced\n",
                                  "src/main.py": None}, revision="@-")
    assert written.change_id == before.change_id
    tree = repo["@-"].tree
    assert tree["new.txt"] == b"hello\n"
    assert tree["README.md"] == b"replaced\n"
    assert "src/main.py" not in tree
    assert repo["@"].tree["new.txt"] == b"hello\n"
    assert repo["@-"].evolution()[1].commit == before


def test_write_files_restoring_descendants_keeps_their_files(repo) -> None:
    old = repo["@-"].tree["README.md"]
    with repo.transaction("t") as tx:
        tx.write_files({"README.md": "changed\n"}, revision="@-",
                       restore_descendants=True)
    assert repo["@-"].tree["README.md"] == b"changed\n"
    assert repo["@"].tree["README.md"] == old


def test_write_files_refuses_a_directory(repo) -> None:
    with pytest.raises(pyjj.PyjjError, match="directory"), repo.transaction("t") as tx:
        tx.write_files({"src": "x"}, revision="@-")


def test_delete_files_takes_filesets(repo) -> None:
    with repo.transaction("t") as tx, pytest.warns(UserWarning, match="nope"):
        tx.delete_files(["glob:src/*.py", "nope"], revision="@-")
    assert repo["@-"].tree.under("src") == []
    assert "README.md" in repo["@-"].tree


def test_untrack_keeps_an_ignored_file_on_disk(repo) -> None:
    (repo.root / "build.log").write_text("noise\n")
    repo.snapshot()
    assert "build.log" in repo.working_copy.tree
    (repo.root / ".gitignore").write_text("*.log\n")
    repo.untrack("build.log")
    assert "build.log" not in repo.working_copy.tree
    assert (repo.root / "build.log").read_text() == "noise\n"


def test_track_an_ignored_file(repo) -> None:
    (repo.root / ".gitignore").write_text("*.log\n")
    (repo.root / "build.log").write_text("noise\n")
    repo.snapshot()
    assert "build.log" not in repo.working_copy.tree
    repo.track("build.log", include_ignored=True)
    assert repo.working_copy.tree["build.log"] == b"noise\n"


def test_untrack_refuses_a_file_that_is_not_ignored(repo) -> None:
    before = repo.operation
    with pytest.raises(pyjj.PyjjError, match="not ignored"):
        repo.untrack("README.md")
    assert repo.reload().operation == before


def test_metaedit_sets_the_author_and_keeps_the_date(repo) -> None:
    old = repo["@-"]
    with repo.transaction("t") as tx:
        (edited,) = tx.metaedit("@-", author=("Bob", "bob@example.com"))
    assert (edited.author.name, edited.author.email) == ("Bob", "bob@example.com")
    assert edited.author.timestamp == old.author.timestamp
    assert edited.tree == old.tree
    assert edited.change_id == old.change_id


def test_metaedit_sets_the_date_from_a_datetime(repo) -> None:
    moment = datetime(2020, 5, 17, 12, 0, tzinfo=timezone(timedelta(hours=2)))
    with repo.transaction("t") as tx:
        (edited,) = tx.metaedit("@-", author_timestamp=moment)
    assert edited.author.timestamp == moment
    assert edited.author.timestamp.utcoffset() == timedelta(hours=2)


def test_metaedit_writes_a_target_under_a_target_once(repo) -> None:
    before = repo["subject('wire them up')"]
    targets = "subject('add parser') | subject('wire them up')"
    with repo.transaction("t") as tx:
        edited = tx.metaedit(targets, message="same\n")
    assert [c.description for c in edited] == ["same\n", "same\n"]
    top = repo["heads(subject('same'))"]
    assert top.evolution()[1].commit == before


def test_metaedit_leaves_a_commit_already_as_asked(repo) -> None:
    old = repo["@-"]
    with repo.transaction("t") as tx:
        (same,) = tx.metaedit("@-", message=old.description)
    assert same == old
    with repo.transaction("t") as tx:
        (forced,) = tx.metaedit("@-", force_rewrite=True)
    assert forced != old and forced.change_id == old.change_id


def test_colocation_round_trip(repo) -> None:
    assert repo.colocated
    assert repo.colocate(False)
    assert not repo.colocated
    assert not (repo.root / ".git").exists()
    assert not repo.colocate(False)
    with repo.transaction("t") as tx:
        tx.describe("@", "still works\n")
    assert repo.colocate()
    assert repo.colocated
    assert (repo.root / ".git").is_dir()
    assert repo["@"].description == "still works\n"


def test_bisect_with_a_function_writes_nothing(repo) -> None:
    before = repo.operation
    found = repo.bisect("main..@-", lambda c: "src/lexer.py" not in c.tree, check_out=False)
    assert found.outcome == pyjj.BisectOutcome.FOUND
    assert found.first.subject == "add lexer"
    assert repo.reload().operation == before


def test_bisect_with_a_command_checks_each_revision_out(repo) -> None:
    found = repo.bisect("main..@-", ["sh", "-c", "test ! -f src/lexer.py"])
    assert found.first.subject == "add lexer"
    assert repo.operation.description.startswith("Updated to revision ")


def test_bisect_checks_the_range_ends(repo) -> None:
    with pytest.raises(pyjj.bisect.PreconditionFailed) as caught:
        repo.bisect("main..@-", lambda c: True, check_out=False)
    assert caught.value.check.expected == "bad"
    found = repo.bisect("main..@-", lambda c: True, check_out=False, trust_endpoints=True)
    assert found.first.subject == "wire them up"


def test_bookmark_rename_moves_the_target(repo) -> None:
    main = repo.bookmarks["main"].target
    with repo.transaction("t") as tx:
        tx.bookmarks.rename("main", "trunk")
        with pytest.raises(pyjj.PyjjError, match="No such bookmark"):
            tx.bookmarks.rename("main", "x")
    assert "main" not in repo.bookmarks
    assert repo.bookmarks["trunk"].target == main


def test_bookmark_advance_takes_the_nearest_below(repo) -> None:
    with repo.transaction("t") as tx:
        assert tx.bookmarks.advance(to="@-") == ["main"]
    assert repo.bookmarks["main"].target.subject == "wire them up"


def test_bookmark_advance_refuses_backwards(repo) -> None:
    with pytest.raises(pyjj.PyjjError, match="backwards or sideways: side"), \
            repo.transaction("t") as tx:
        tx.bookmarks["side"] = "subject('add lexer')"
        tx.bookmarks.advance("side", to="subject('add parser')")


def test_prev_starts_a_new_commit_and_drops_the_empty_one(repo) -> None:
    empty = repo["@"]
    with repo.transaction("t") as tx:
        landed = tx.prev()
    assert repo["@"] == landed
    assert landed.parent.subject == "add lexer"
    assert repo[empty.id].is_hidden


def test_prev_with_edit_lands_on_the_commit(repo) -> None:
    with repo.transaction("t") as tx:
        landed = tx.prev(edit=True)
    assert landed.subject == "wire them up"
    assert repo["@"] == landed


def test_next_takes_the_other_line(repo) -> None:
    with repo.transaction("t") as tx:
        tx.new("subject('add parser')")
        landed = tx.next()
    assert landed.parent.subject == "add lexer"


def test_next_asks_choose_when_ambiguous(repo) -> None:
    with repo.transaction("t") as tx:
        tx.new("subject('add parser')", "side")
        tx.new("subject('add parser')")
        with pytest.raises(pyjj.RevisionError, match="ambiguous"):
            tx.next()
        landed = tx.next(choose=lambda found: next(c for c in found if c.subject == "side"))
    assert landed.parent.subject == "side"


def test_next_at_the_tip_says_so(repo) -> None:
    with pytest.raises(pyjj.RevisionError, match="No other descendant"), \
            repo.transaction("t") as tx:
        tx.next()


def test_simplify_parents_sees_a_merge_the_block_made(repo) -> None:
    with repo.transaction("t") as tx:
        merge = tx.new("subject('wire them up') | subject('add parser')", "merge")
        assert len(merge.parents) == 2
        (simple,) = tx.simplify_parents(merge)
        assert [p.subject for p in simple.parents] == ["wire them up"]
        assert simple.tree == merge.tree
    assert [p.subject for p in repo["@"].parents] == ["wire them up"]


def test_metaedit_new_change_id_follows_the_commit(repo) -> None:
    old = repo["@-"]
    with repo.transaction("t") as tx:
        (edited,) = tx.metaedit("@-", update_change_id=True)
    assert edited.change_id != old.change_id
    assert repo["@-"] == edited


def test_sign_needs_a_backend(repo) -> None:
    with pytest.raises(pyjj.PyjjError, match="signing backend"), \
            repo.transaction("t") as tx:
        tx.sign("@-")


def test_rebase_before_inserts(repo) -> None:
    with repo.transaction("t") as tx:
        tx.rebase(revisions="subject('wire them up')", before="subject('add parser')")
    assert subjects(repo.revs("main..@-")) == ["add lexer", "add parser", "wire them up"]


@pytest.mark.parametrize("where", [{"after": "main"}, {"before": "subject('add parser')"}])
def test_rebase_refuses_to_rewrite_an_immutable_follower(repo, where) -> None:
    """-A and -B rebase the commits after the insertion point, so a
    tagged one there refuses the block, as in jj."""
    with repo.transaction("tag") as tx:
        tx.tags["v1"] = "subject('add parser')"
    before = repo["v1"].id
    with (pytest.raises(pyjj.JjError, match="is immutable"),
          repo.transaction("t") as tx):
        tx.rebase(revisions="subject('wire them up')", **where)
    assert repo.reload()["v1"].id == before


def test_an_empty_path_list_selects_nothing(repo) -> None:
    """`[]` is a selection of no paths, never "every path"."""
    lexer = repo["subject('add lexer')"]
    with repo.transaction("t") as tx:
        assert tx.restore([], into=lexer).tree == lexer.tree
        with pytest.raises(pyjj.PyjjError, match="nothing to move"):
            tx.squash(lexer, paths=[])
        assert tx.absorb("subject('wire them up')", paths=[]).into == ()


def test_split_needs_a_selection(repo) -> None:
    with (pytest.raises(pyjj.PyjjError, match="needs paths or hunks"),
          repo.transaction("t") as tx):
        tx.split("@-")


def test_rebase_needs_exactly_one_of_each(repo) -> None:
    with (pytest.raises(pyjj.PyjjError, match="onto, after or before; got none"),
          repo.transaction("t") as tx):
        tx.rebase(revisions="@")


def test_bookmarks_assign_and_delete(repo) -> None:
    with repo.transaction("t") as tx:
        tx.bookmarks["topic"] = "@-"
        del tx.bookmarks["main"]
        assert "main" not in tx.bookmarks
        with pytest.raises(KeyError):
            del tx.bookmarks["main"]
    assert dict(repo.bookmarks).keys() == {"topic"}
    assert repo.bookmarks["topic"].target == repo["@-"]


def test_a_transaction_is_dead_after_its_block(repo) -> None:
    with repo.transaction("t") as tx:
        pass
    with pytest.raises(pyjj.PyjjError, match="ended"):
        tx["@"]
    with pytest.raises(pyjj.PyjjError, match="ended"):
        tx.raw  # noqa: B018 -- the read is the test


def test_a_discarded_block_still_says_so_after_it(repo) -> None:
    with pytest.raises(RuntimeError), repo.transaction("t") as tx:
        tx.describe("@-", "dropped")
        raise RuntimeError
    assert tx.rolled_back
    assert repo["@-"].subject == "wire them up"


def test_commits_a_block_returned_still_read_after_it(repo) -> None:
    with repo.transaction("t") as tx:
        described = tx.describe("@-", "wired")
    assert described.revs.parents().one().subject == "add lexer"
    assert [c.subject for c in described.revs] == ["wired"]


@pytest.mark.parametrize("verb", [
    lambda repo: repo.transaction("inner").__enter__(),
    lambda repo: repo.snapshot(),
    lambda repo: repo.reload(),
    lambda repo: repo.fetch(),
])
def test_an_open_block_refuses_what_would_move_the_repo(repo, verb) -> None:
    with repo.transaction("outer") as tx:
        tx.describe("@-", "kept")
        with pytest.raises(pyjj.PyjjError, match="still open"):
            verb(repo)
    assert repo["@-"].subject == "kept"


@pytest.fixture
def topics(tmp_path, monkeypatch) -> pyjj.Repo:
    root = tmp_path / "repo"
    builder = fixtures.build("topics", root, tmp_path / "home")
    for key, value in builder.env().items():
        monkeypatch.setenv(key, value)
    return pyjj.open(root)


def test_list_evaluates_once(repo, monkeypatch) -> None:
    calls = []
    evaluate = pyjj.Repo._evaluate
    monkeypatch.setattr(pyjj.Repo, "_evaluate",
                        lambda self, text: calls.append(text) or evaluate(self, text))
    revs = repo.revs("main..@-")
    assert len(list(revs)) == 3
    assert len(revs.list()) == 3
    assert len(calls) == 2


def test_branch_rebase_after_an_abandon_in_the_same_block(topics) -> None:
    """`land`'s generated mode: drop a commit, then rebase what is left.
    The branch's roots must be asked of the block, after the abandon."""
    with topics.transaction("t") as tx:
        tx.abandon("beta")
        tx.rebase(branch="@", onto=pyjj.bookmark("main"))
    assert topics["@"].parent == topics.bookmarks["main"].target
    assert "beta" not in topics.bookmarks
    assert not topics.revs("subject('beta: add beta')")


def test_rebase_after_inserts_and_reparents_the_children(repo) -> None:
    with repo.transaction("t") as tx:
        tx.rebase(revisions="subject('wire them up')", after="main")
    assert subjects(repo.revs("main..@-")) == ["add lexer", "add parser", "wire them up"]


def test_stale_commits_follow_in_revs_and_rebase(repo) -> None:
    lexer = repo["subject('add lexer')"]
    parser = repo["subject('add parser')"]
    with repo.transaction("t") as tx:
        tx.describe(parser, "parser!")
        assert [c.subject for c in tx.revs(parser)] == ["parser!"]
        tx.rebase(revisions=lexer, onto=parser)
    assert repo["subject('add lexer')"].parent.subject == "parser!"
    assert not repo.revs("divergent()")


def test_a_commit_read_before_the_block_answers_from_before(repo) -> None:
    """A `Commit` is bound to where it was read. Its own revset is the
    repository's, so inside a block ask the block: `tx.revs(commit)`."""
    tip = repo["@-"]
    with repo.transaction("t") as tx:
        tx.describe("@-", "renamed")
        assert tip.revs.one().subject == "wire them up"
        assert tx.revs(tip).one().subject == "renamed"


def test_abandon_retain_bookmarks_moves_them_to_the_parent(topics) -> None:
    base = topics["beta"].parent
    with topics.transaction("t") as tx:
        tx.abandon("beta", retain_bookmarks=True)
    assert topics.bookmarks["beta"].target == base


def test_a_commit_inside_an_expression_is_its_commit_id(repo) -> None:
    """Following applies where the transaction receives the commit, not
    to commit ids written into revset text."""
    tip = repo["@-"]
    with repo.transaction("t") as tx:
        tx.describe("@-", "renamed")
        hidden = tx.revs(pyjj.Revset("none()") | tip).one()
        assert hidden.id == tip.id
        assert hidden.subject == "wire them up"


# ---- hunks, absorb, restore-descendants, graph ----------------------------

PARSER_TWO_HUNKS = "def parse(text):\n    return text.split()\n# done\n"


def edit_parser(repo: pyjj.Repo) -> None:
    """Change line 1 and append a line after the unchanged line 2: two
    hunks in one file, in `@`."""
    (repo.root / "src/parser.py").write_text(
        "def parse(text: str):\n    return text.split()\n# done\n")
    repo.snapshot()


def test_hunks_list_each_changed_region(repo) -> None:
    hunks = list(repo["@-"].hunks())
    assert [(h.path, h.kind) for h in hunks] == [
        ("README.md", pyjj.HunkKind.INSERT), ("src/main.py", pyjj.HunkKind.INSERT)]
    readme = hunks[0]
    assert readme.added == "\nA calculator.\n"
    assert readme.new == range(2, 4)
    assert readme.short_id in readme.id
    assert [h.path for h in repo["@-"].hunks(["src"])] == ["src/main.py"]


def test_diff_stats_count_lines_and_bytes(repo) -> None:
    stats = {s.path: s for s in repo["@-"].diff_stats()}
    assert stats["README.md"] == pyjj.FileStat(
        "README.md", pyjj.ChangeKind.MODIFIED, added=2, removed=0, bytes_delta=15)
    assert (stats["src/main.py"].added, stats["src/main.py"].removed) == (2, 0)
    assert [s.path for s in repo["@-"].diff_stats(paths=["src"])] == ["src/main.py"]
    against = repo["main"]
    assert {s.path for s in repo["@-"].diff_stats(against)} == {
        "README.md", "src/lexer.py", "src/main.py", "src/parser.py"}


def test_diff_stats_of_a_merge_count_only_what_it_changes(topics) -> None:
    """Against the first parent alone, a merge would count everything
    its other parent brought in."""
    with topics.transaction("t") as tx:
        merge = tx.new(["alpha", "beta"], "merge")
    merge = topics[merge.id]
    assert merge.diff_stats() == []
    assert [s.path for s in merge.diff_stats(topics["alpha"])] == ["beta.txt"]


def test_interdiff_compares_changes_not_contents(topics) -> None:
    """`@` is an empty child of `beta`; `alpha` adds alpha.txt on `base`.
    A plain diff also sees beta.txt, which came in through `@`'s parent."""
    here, alpha = topics["@"], topics["alpha"]
    removed = pyjj.FileChange("alpha.txt", pyjj.ChangeKind.REMOVED)
    added = pyjj.FileChange("alpha.txt", pyjj.ChangeKind.ADDED)
    assert here.interdiff(alpha) == [removed]
    assert alpha.interdiff(here) == [added]
    assert {c.path for c in here.diff(alpha)} == {"alpha.txt", "beta.txt"}
    assert here.interdiff(alpha, paths=["beta.txt"]) == []


def test_a_rewritten_commit_is_hidden(repo) -> None:
    before = repo["@-"]
    assert not before.is_hidden
    with repo.transaction("t") as tx:
        tx.describe("@-", "wired")
        assert not before.is_hidden, "read before the block, it answers from before"
        assert tx.revs(pyjj.Revset("none()") | before).one().is_hidden
        assert not tx["@-"].is_hidden
    assert before.is_hidden
    wired = repo["@-"]
    assert not wired.is_hidden
    with repo.transaction("t") as tx:
        tx.abandon(wired)
    assert wired.is_hidden


def test_a_change_with_two_visible_versions_is_divergent(repo) -> None:
    """A second version that does not claim to rewrite the first leaves
    both visible, as two concurrent rewrites do."""
    tip = repo["@-"]
    assert not tip.is_divergent
    with repo.transaction("t") as tx:
        (tx.raw.rewrite_commit(tx.settings, tip.raw).set_description("elsewhere")
         .clear_rewrite_source().write())
        assert tx.revs(pyjj.Revset("none()") | tip).one().is_divergent
    versions = repo.revs(f"change_id({tip.change_id})").list()
    assert len(versions) == 2
    assert all(c.is_divergent for c in versions)


def test_a_signature_round_trips_through_the_binding(repo) -> None:
    author = repo["@-"].author
    assert pyjj.Signature.from_raw(author.raw) == author
    assert author.raw == repo["@-"].raw.author


def _diverge(repo: pyjj.Repo, *descriptions: str) -> pyjj.Commit:
    """`@-` plus one visible version of it per description."""
    tip = repo["@-"]
    with repo.transaction("t") as tx:
        for description in descriptions:
            (tx.raw.rewrite_commit(tx.settings, tip.raw).set_description(description)
             .clear_rewrite_source().write())
    return tip


def test_converge_settles_what_the_heuristics_can(repo) -> None:
    tip = _diverge(repo, "elsewhere\n")
    assert repo.converge("main") is None
    converged = repo.converge()
    assert converged is not None
    assert converged.description == "elsewhere\n"
    assert repo.revs(f"change_id({tip.change_id})").list() == [converged]
    assert repo["@"].parent == converged


def test_converge_takes_what_jj_would_ask_for(repo) -> None:
    tip = _diverge(repo, "one\n", "two\n")
    with pytest.raises(pyjj.ConvergeRefused) as refused:
        repo.converge()
    assert refused.value.missing == ("description",)
    converged = repo.converge(description="one and two\n")
    assert converged is not None
    assert converged.description == "one and two\n"
    assert repo.revs(f"change_id({tip.change_id})").list() == [converged]


def test_evolution_lists_each_version_newest_first(repo) -> None:
    first = repo["@-"]
    with repo.transaction("rename it") as tx:
        tx.describe("@-", "wired")
    now = repo["@-"]
    versions = now.evolution()
    assert [v.commit for v in versions[:2]] == [now, first]
    assert versions[0].predecessors == (first.id,)
    assert versions[0].operation is not None
    assert versions[0].operation.description == "rename it"
    assert versions[1].commit.is_hidden
    assert len(now.evolution(limit=1)) == 1


def test_evolution_waits_for_the_block(repo) -> None:
    """The walk would find only the new version: its operation does not
    exist until the block ends."""
    first = repo["@-"]
    with repo.transaction("t") as tx:
        rewritten = tx.describe("@-", "wired")
        with pytest.raises(pyjj.PyjjError, match="after the block"):
            rewritten.evolution()
    assert [v.commit.id for v in rewritten.evolution()[:2]] == [rewritten.id, first.id]


def test_annotate_names_the_commit_behind_each_line(repo) -> None:
    tip, initial = repo["@-"], repo["main"]
    lines = tip.annotate("README.md")
    assert [line.text for line in lines] == ["# calc", "", "A calculator."]
    assert [line.commit_id for line in lines] == [initial.id, tip.id, tip.id]
    assert not any(line.is_boundary for line in lines)


def test_annotate_inside_a_block_reads_only_older_commits(repo) -> None:
    with repo.transaction("t") as tx:
        rewritten = tx.describe("@-", "wired")
        assert len(tx["main"].annotate("README.md")) == 1
        with pytest.raises(pyjj.PyjjError, match="after the block"):
            rewritten.annotate("README.md")
    lines = rewritten.annotate("README.md")
    assert [line.commit_id for line in lines][1:] == [rewritten.id, rewritten.id]


def test_diff_stats_whitespace_modes(repo) -> None:
    (repo.root / "src/parser.py").write_text("def parse(text):\n    return  text.split()\n")
    repo.snapshot()
    assert repo["@"].diff_stats()[0].added == 1
    assert repo["@"].diff_stats(whitespace=pyjj.Whitespace.IGNORE_CHANGE)[0].added == 0
    assert repo["@"].diff_stats(whitespace=pyjj.Whitespace.IGNORE_ALL)[0].added == 0


def test_split_by_hunk_inside_one_file(repo) -> None:
    edit_parser(repo)
    first_hunk = next(repo["@"].hunks())
    with repo.transaction("t") as tx:
        first, second = tx.split("@", hunks=[first_hunk], message="annotate")
    assert first.tree.text("src/parser.py") == (
        "def parse(text: str):\n    return text.split()\n")
    assert second.tree.text("src/parser.py") == (
        "def parse(text: str):\n    return text.split()\n# done\n")
    assert [c.path for c in second.diff()] == ["src/parser.py"]


def test_squash_hunks_read_before_a_rewrite_still_select(repo) -> None:
    """Hunk ids hash the hunk, so a hunk read from a commit the block
    then rewrote still names its region."""
    readme = next(h for h in repo["@-"].hunks() if h.path == "README.md")
    with repo.transaction("t") as tx:
        tx.describe("@-", "wire, renamed")
        into = tx.squash("@-", into="@--", hunks=[readme])
    assert into.subject == "add lexer"
    assert {c.path for c in into.diff()} == {"README.md", "src/lexer.py"}
    assert [c.path for c in repo["@-"].diff()] == ["src/main.py"]


def test_paths_and_hunks_select_together(repo) -> None:
    readme = next(h for h in repo["@-"].hunks() if h.path == "README.md")
    with repo.transaction("t") as tx:
        first, second = tx.split("@-", paths=["src/main.py"], hunks=[readme])
    assert {c.path for c in first.diff()} == {"README.md", "src/main.py"}
    assert second.is_empty


def test_a_hunk_selection_naming_nothing_is_refused(repo) -> None:
    with pytest.raises(pyjj.PyjjError, match="names no change"), \
            repo.transaction("t") as tx:
        tx.split("@-", hunks=[])
    assert repo["@-"].subject == "wire them up"


def test_absorb_moves_a_change_to_the_commit_that_wrote_the_lines(repo) -> None:
    edit_parser(repo)
    with repo.transaction("t") as tx:
        absorbed = tx.absorb()
    assert [c.subject for c in absorbed.into] == ["add parser"]
    assert repo["subject('add parser')"].tree.text("src/parser.py").startswith(
        "def parse(text: str):")


def test_absorb_into_a_stale_commit_follows_it(repo) -> None:
    edit_parser(repo)
    parser = repo["subject('add parser')"]
    with repo.transaction("t") as tx:
        tx.describe(parser, "add the parser")
        absorbed = tx.absorb(into=parser)
    assert [c.subject for c in absorbed.into] == ["add the parser"]
    assert absorbed.source is None  # `@` had no description, so jj abandoned it


def test_absorb_that_moves_nothing_returns_the_source(repo) -> None:
    with repo.transaction("t") as tx:
        absorbed = tx.absorb("subject('add parser')")
    assert absorbed.into == ()
    assert absorbed.source is not None
    assert absorbed.source.subject == "add parser"


def test_abandon_restoring_descendants_keeps_their_files(repo) -> None:
    with repo.transaction("t") as tx:
        tx.abandon("subject('add lexer')", restore_descendants=True)
    assert "src/lexer.py" in repo["@-"].tree
    assert {c.path for c in repo["@-"].diff()} >= {"src/lexer.py"}


def test_graph_rows_carry_edge_kinds(repo) -> None:
    rows = list(repo.revs("@ | main").graph())
    assert [r.commit.subject for r in rows] == ["", "Initial commit"]
    assert rows[0].edges == (pyjj.Edge(rows[1].commit.id, pyjj.EdgeKind.INDIRECT),)
    direct = next(repo.revs("@-").ancestors().graph(limit=1))
    assert direct.edges[0].kind is pyjj.EdgeKind.DIRECT


def test_a_graph_is_drawn_from_a_repo_not_a_block(repo) -> None:
    with pytest.raises(TypeError, match="after the block"), repo.transaction("t") as tx:
        list(tx.revs("@").graph())


# ---- refs, fetch, past operations -----------------------------------------

def test_tags_set_read_and_delete(repo) -> None:
    with repo.transaction("t") as tx:
        tx.tags["v1"] = "@-"
    assert repo.tags["v1"].target == repo["@-"]
    assert str(repo.tags["v1"]) == "v1"
    with repo.transaction("t") as tx:
        del tx.tags["v1"]
    assert "v1" not in repo.tags


def test_a_held_mapping_answers_after_reload(repo) -> None:
    marks = repo.bookmarks
    with repo.transaction("t") as tx:
        tx.bookmarks["topic"] = "@-"
    assert "topic" in marks


def test_remote_bookmarks_are_keyed_name_and_remote(repo) -> None:
    """A colocated repository mirrors exported bookmarks to `git`."""
    mirrored = repo.remote_bookmarks["main", "git"]
    assert mirrored.target == repo.bookmarks["main"].target
    assert str(mirrored) == "main@git"
    assert set(repo.remote_bookmarks.on("git")) == {"main"}
    assert ("main", "origin") not in repo.remote_bookmarks


def test_remote_tags_are_keyed_tracked_and_revisions(repo, tmp_path) -> None:
    with repo.transaction("tag") as tx:
        tx.tags["v1"] = "main"
    mirrored = repo.remote_tags["v1", "git"]
    assert str(mirrored) == "v1@git"
    assert repo.revs(mirrored).one() == repo["main"]
    add_origin(repo, tmp_path)
    repo.fetch("origin", tags=["v1"])
    assert repo.remote_tags.on("origin")["v1"].target == repo["main"]
    with repo.transaction("untrack") as tx:
        tx.untrack_tag("v1", "origin")
    assert not repo.remote_tags["v1", "origin"].tracked
    with repo.transaction("track") as tx:
        tx.track_tag("v1", "origin")
    assert repo.remote_tags["v1", "origin"].tracked


def test_remotes_are_added_renamed_and_removed(repo, tmp_path) -> None:
    assert repo.remotes == {}
    add_origin(repo, tmp_path)
    repo.fetch("origin")
    url = repo.remotes["origin"].url
    repo.rename_remote("origin", "upstream")
    assert repo.operation.description == "rename git remote origin to upstream"
    assert list(repo.remotes) == ["upstream"]
    assert ("main", "upstream") in repo.remote_bookmarks
    repo.add_remote("mirror", "file:///mirror.git")
    assert repo.operation.description == "add git remote mirror"
    assert sorted(repo.remotes) == ["mirror", "upstream"]
    repo.remove_remote("upstream")
    assert list(repo.remotes) == ["mirror"]
    assert not repo.remote_bookmarks.on("upstream")
    repo.set_remote_url("mirror", url, push_url="file:///elsewhere.git")
    assert repo.remotes["mirror"] == pyjj.Remote("mirror", url, "file:///elsewhere.git")
    with pytest.raises(TypeError):
        repo.set_remote_url("mirror")


def test_git_refs_import_and_export(repo) -> None:
    main = repo["main"]
    subprocess.run(["git", "-C", str(repo.root), "branch", "side", main.id], check=True)
    imported = repo.import_git_refs()
    assert imported == pyjj.Imported(failed=(), abandoned=0, rewritten=0)
    assert repo.operation.description == "import git refs"
    assert repo.bookmarks["side"].target == main
    before = repo.operation
    assert repo.export_git_refs() == pyjj.Exported(failed_bookmarks=(), failed_tags=())
    assert repo.operation == before  # every write exported already


def add_origin(repo: pyjj.Repo, tmp_path: Path) -> None:
    """A bare clone of `repo`, added as its `origin`."""
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "clone", "--quiet", "--bare", str(repo.root), str(bare)], check=True)
    subprocess.run([sys.executable, "-m", "pyjj_cli", "-R", str(repo.root),
                    "git", "remote", "add", "origin", str(bare)], check=True)
    repo.reload()


def test_fetch_imports_a_remote_as_its_own_operation(repo, tmp_path) -> None:
    add_origin(repo, tmp_path)
    fetched = repo.fetch("origin")
    assert fetched.failed == ()
    assert repo.remote_bookmarks["main", "origin"].target == repo.bookmarks["main"].target
    assert repo.operation.description == "fetch from git remote(s) origin"


def _remote_ref(tmp_path: Path, name: str) -> str | None:
    done = subprocess.run(["git", "--git-dir", str(tmp_path / "origin.git"), "rev-parse",
                           "--verify", "-q", f"refs/heads/{name}"],
                          capture_output=True, text=True, check=False)
    return done.stdout.strip() or None


@pytest.fixture
def pushable(repo, tmp_path) -> pyjj.Repo:
    add_origin(repo, tmp_path)
    repo.fetch("origin")
    with repo.transaction("track") as tx:
        tx.track("main", "origin")
    return repo


def test_tracked_is_not_whether_the_remote_has_the_bookmark(pushable) -> None:
    """Both leave the remote one listed. A deleted bookmark still tracks
    it, for the next push to delete; a forgotten one does not."""
    repo = pushable
    key = ("main", "origin")
    with repo.transaction("delete", allow_nonff=True) as tx:
        del tx.bookmarks["main"]
    assert "main" not in repo.bookmarks
    assert repo.remote_bookmarks[key].tracked
    repo.undo()
    with repo.transaction("forget", allow_nonff=True) as tx:
        tx.forget_bookmark("main")
    assert key in repo.remote_bookmarks
    assert not repo.remote_bookmarks[key].tracked


def test_forget_bookmark_untracks_or_drops_the_remotes(pushable) -> None:
    with pushable.transaction("forget", allow_nonff=True) as tx:
        tx.forget_bookmark("main")
        with pytest.raises(KeyError):
            tx.forget_bookmark("nope")
    assert "main" not in pushable.bookmarks
    assert not pushable.remote_bookmarks["main", "origin"].tracked
    with pushable.transaction("track") as tx:
        tx.bookmarks["main"] = pushable.remote_bookmarks["main", "origin"]
        tx.track("main", "origin")
    with pushable.transaction("forget", allow_nonff=True) as tx:
        tx.forget_bookmark("main", include_remotes=True)
    assert not pushable.remote_bookmarks.on("origin")


def test_push_moves_a_bookmark_as_its_own_operation(pushable, tmp_path) -> None:
    old = pushable.bookmarks["main"].target
    with pushable.transaction("advance main") as tx:
        tx.bookmarks["main"] = "@-"
    new = pushable["@-"]
    pushed = pushable.push("main")
    assert pushed.updates == (pyjj.PushUpdate("main", old.id, new.id),)
    assert (pushed.remote, pushed.pushed, pushed.rejected) == (
        "origin", ("refs/heads/main",), ())
    assert _remote_ref(tmp_path, "main") == new.id
    assert pushable.operation.description == "push bookmark main to git remote origin"
    assert pushable.remote_bookmarks["main", "origin"].target == new


def test_push_with_nothing_to_send_or_dry_run_writes_nothing(pushable, tmp_path) -> None:
    before = pushable.operation
    assert pushable.push("main").updates == ()
    assert pushable.operation == before
    with pushable.transaction("advance main") as tx:
        tx.bookmarks["main"] = "@-"
    before = pushable.operation
    planned = pushable.push("main", dry_run=True)
    assert planned.dry_run and [u.name for u in planned.updates] == ["main"]
    assert planned.pushed == ()
    assert pushable.operation == before
    assert _remote_ref(tmp_path, "main") != pushable["@-"].id


def test_push_refuses_what_jj_will_not_publish(pushable, tmp_path) -> None:
    with pushable.transaction("topic") as tx:
        topic = tx.new("@-", "")
        tx.bookmarks["topic"] = topic
    before = pushable.operation
    with pytest.raises(pyjj.PushRefused, match="has no description"):
        pushable.push("topic")
    assert pushable.operation == before
    assert _remote_ref(tmp_path, "topic") is None
    pushed = pushable.push("topic", allow_empty_description=True)
    assert pushed.pushed == ("refs/heads/topic",)
    assert _remote_ref(tmp_path, "topic") == pushable.bookmarks["topic"].target.id


def test_push_changes_creates_a_push_bookmark(pushable, tmp_path) -> None:
    commit = pushable["@-"]
    pushed = pushable.push(changes=commit)
    name = f"push-{commit.change_id[:12]}"
    assert [u.name for u in pushed.updates] == [name]
    assert pushable.bookmarks[name].target == commit
    assert _remote_ref(tmp_path, name) == commit.id


def test_push_sends_tags(pushable, tmp_path) -> None:
    with pushable.transaction("tag") as tx:
        tx.tags["v1"] = "@-"
    target = pushable.tags["v1"].target
    pushed = pushable.push(tags="v*")
    assert pushed.updates == (pyjj.PushUpdate("v1", None, target.id, "tag"),)
    assert pushed.pushed == ("refs/tags/v1",)
    assert pushable.operation.description == "push tag v1 to git remote origin"


def test_push_takes_one_remote_at_a_time(pushable, tmp_path) -> None:
    other = tmp_path / "other.git"
    subprocess.run(["git", "init", "-q", "--bare", str(other)], check=True)
    pushable.add_remote("other", str(other))
    with pytest.raises(pyjj.PyjjError, match="several remotes"):
        pushable.push("main", remote="*")
    pushed = pushable.push(named={"mine": "main"}, remote="other")
    assert (pushed.remote, pushed.pushed) == ("other", ("refs/heads/mine",))


@pytest.mark.parametrize("template, name", [
    ('"push-" ++ change_id.short()', "push-{:.12}"),
    ("'me/' ++ change_id.short(4) ++ \"-x\"", "me/{:.4}-x"),
    ("change_id", "{}"),
])
def test_change_bookmark_names_follow_the_template(repo, template, name) -> None:
    commit = repo["@"]
    assert pyjj.push.change_bookmark_name(template, commit.raw) == name.format(commit.change_id)


@pytest.mark.parametrize("template", ["", '""', '"a" ++', "description.first_line()", '"a" "b"'])
def test_a_template_that_names_nothing_is_refused(repo, template) -> None:
    with pytest.raises(pyjj.PushRefused):
        pyjj.push.change_bookmark_name(template, repo["@"].raw)


def test_a_new_bookmark_is_tracked_as_the_config_says(pushable) -> None:
    pushable = _with_config(pushable, '[remotes.origin]\nauto-track-created-bookmarks = "f*"')
    with pushable.transaction("new") as tx:
        tx.bookmarks["feature"] = "@-"
        tx.bookmarks["other"] = "@-"
    assert pushable.push(tracked=True).pushed == ("refs/heads/feature",)


def test_at_reads_a_past_operation_and_refuses_to_write(repo) -> None:
    before = repo.operation
    with repo.transaction("t") as tx:
        tx.describe("@-", "renamed")
    old = repo.at(before)
    assert old["@-"].subject == "wire them up"
    assert repo["@-"].subject == "renamed"
    assert repo.at(before.id).operation == before
    assert repo.at(before.short()).operation == before
    assert repo.at("@-").operation == before
    with pytest.raises(pyjj.PyjjError, match="pinned"):
        old.transaction("t").__enter__()


def test_get_is_none_only_when_nothing_is_named(repo) -> None:
    assert repo.get("nosuchthing") is None
    assert repo.get(pyjj.bookmark("nosuchthing")) is None
    assert repo.get("main") == repo.bookmarks["main"].target
    with pytest.raises(pyjj.PyjjError, match="names 3"):
        repo.get("main..@-")


# ---- conflicts --------------------------------------------------------------

@pytest.fixture
def conflicted(repo) -> pyjj.Repo:
    """`@` edits README's second paragraph, rebased onto "add lexer",
    where that paragraph does not exist yet: a two-sided conflict."""
    (repo.root / "README.md").write_text("# calc\n\nB\n")
    repo.snapshot()
    with repo.transaction("t", allow_conflicts=True) as tx:
        tx.rebase(revisions="@", onto="subject('add lexer')")
    assert repo["@"].has_conflict
    return repo


def test_conflicts_carry_jj_markers(conflicted) -> None:
    (conflict,) = conflicted["@"].conflicts()
    assert (conflict.path, conflict.sides) == ("README.md", 2)
    assert conflict.markers is not None
    assert conflict.markers.startswith("# calc\n<<<<<<<")


def test_a_conflicted_path_is_present_but_not_readable(conflicted) -> None:
    tree = conflicted["@"].tree
    assert "README.md" in tree
    assert "src" not in tree
    with pytest.raises(ValueError, match="conflicts"):
        tree["README.md"]


def test_resolve_with_edited_text(conflicted) -> None:
    with conflicted.transaction("t") as tx:
        settled = tx.resolve("@", {"README.md": "# calc\n\nB\n"})
    assert not settled.has_conflict
    assert settled.tree.text("README.md") == "# calc\n\nB\n"


def test_resolve_by_taking_a_side(conflicted) -> None:
    with conflicted.transaction("t") as tx:
        settled = tx.resolve("@", take="ours")
    assert not settled.has_conflict


def test_resolve_takes_exactly_one_mode(conflicted) -> None:
    with pytest.raises(pyjj.PyjjError, match="exactly one"), conflicted.transaction("t") as tx:
        tx.resolve("@")


def test_rewriting_an_already_conflicted_commit_is_not_a_new_conflict(conflicted) -> None:
    """The block refuses conflicts it introduced. Describing a commit
    that was conflicted before the block introduces none."""
    with conflicted.transaction("t") as tx:
        tx.describe("@", "still conflicted, now described")
    assert conflicted["@"].subject == "still conflicted, now described"


def test_a_merge_made_in_a_block_reads_after_it(repo) -> None:
    """Inside the block the binding reads through the base's index,
    which lacks the merge: a clear refusal, then a normal read after."""
    with repo.transaction("t") as tx:
        a = tx.new("@-", "a", edit=False)
        b = tx.new("@-", "b", edit=False)
        merge = tx.new([a, b], "merge", edit=False)
        with pytest.raises(pyjj.PyjjError, match="read it after the block"):
            merge.diff()
    assert [c.path for c in merge.diff()] == []


# ---- the rest of jj's verbs --------------------------------------------------

def test_rebase_source_returns_the_whole_subtree(repo) -> None:
    with repo.transaction("t") as tx:
        moved = tx.rebase(source="subject('add lexer')", onto="main")
    assert sorted(c.subject for c in moved) == ["", "add lexer", "wire them up"]


def test_edit_moves_the_working_copy_and_checks_it_out(repo) -> None:
    with repo.transaction("t") as tx:
        tx.edit("subject('add parser')")
        assert tx.working_copy.subject == "add parser"
    assert repo.working_copy.subject == "add parser"
    # The old `@` was empty and undescribed, so jj abandons it.
    assert repo.revs("subject('wire them up')+").count() == 0
    assert not (repo.root / "src/lexer.py").exists()


@pytest.mark.parametrize("where", [{"after": "subject('add parser')"},
                                   {"before": "subject('add lexer')"}])
def test_new_inserts_and_rebases_what_followed(repo, where) -> None:
    with repo.transaction("t") as tx:
        tx.new(message="between", edit=False, **where)
    assert subjects(repo.revs("main..@-")) == [
        "wire them up", "add lexer", "between", "add parser"]


def test_new_takes_one_placement(repo) -> None:
    with (pytest.raises(pyjj.PyjjError, match="at most one of parents, after, before"),
          repo.transaction("t") as tx):
        tx.new("@", after="@-")


def test_duplicate_onto_places_the_copies(repo) -> None:
    with repo.transaction("t") as tx:
        (copy,) = tx.duplicate("subject('add lexer')", onto="main")
    assert copy.parent.id == repo["main"].id
    assert copy.subject == "add lexer"


def test_revert_after_inserts_the_reversal(repo) -> None:
    with repo.transaction("t") as tx:
        tx.revert("subject('add lexer')", after="subject('wire them up')")
    assert repo["@-"].subject.startswith('Revert "add lexer"')
    assert "src/lexer.py" not in repo["@"].tree


def test_undo_and_redo_step_through_the_operation_log(repo) -> None:
    with repo.transaction("t") as tx:
        tx.describe("@-", "renamed")
    repo.undo()
    assert repo["@-"].subject == "wire them up"
    repo.redo()
    assert repo["@-"].subject == "renamed"


def test_restore_operation_takes_a_short_id(repo) -> None:
    before = repo.operation
    with repo.transaction("t") as tx:
        tx.describe("@-", "renamed")
    repo.restore_operation(before.short())
    assert repo["@-"].subject == "wire them up"
    assert repo.operation.description == f"restore operation {before.short()}"


def test_revert_operation_takes_back_one_and_keeps_the_rest(repo) -> None:
    with repo.transaction("rename") as tx:
        tx.describe("@-", "renamed")
    renamed = repo.operation
    with repo.transaction("bookmark") as tx:
        tx.bookmarks["later"] = "@-"
    repo.revert_operation(renamed)
    assert repo.operation.description.startswith("revert operation")
    assert repo["@-"].subject == "wire them up"
    assert repo.bookmarks["later"].target == repo["@-"]


def test_restore_what_names_jj_s_choices(repo) -> None:
    before = repo.operation
    with repo.transaction("t") as tx:
        tx.describe("@-", "renamed")
    with pytest.raises(ValueError, match="remote-tracking"):
        repo.restore_operation(before, what=["remote_tracking"])  # type: ignore[list-item]
    repo.restore_operation(before, what=["repo"])
    assert repo["@-"].subject == "wire them up"


def test_abandon_operations_drops_them_from_the_log(repo) -> None:
    with repo.transaction("first") as tx:
        tx.describe("@-", "first")
    first = repo.operation
    with repo.transaction("second") as tx:
        tx.describe("@-", "second")
    abandoned = repo.abandon_operations(first)
    assert abandoned == pyjj.AbandonedOperations(abandoned=1, rewritten=1)
    assert first.id not in [op.id for op in repo.operations()]
    assert repo["@-"].subject == "second"
    with pytest.raises(pyjj.JjError):
        repo.abandon_operations(repo.operation)


def test_operation_diff_names_rewrites_and_ref_moves(repo) -> None:
    old = repo["@-"]
    start = repo.operation
    with repo.transaction("rename") as tx:
        tx.describe("@-", "renamed")
    new = repo["@-"]
    diff = repo.operation_diff()
    assert pyjj.ChangeEdit(added=(new,), removed=(old,)) in diff.changes
    assert diff.bookmarks == ()
    with repo.transaction("bookmark") as tx:
        tx.bookmarks["later"] = "@-"
    (moved,) = repo.operation_diff().bookmarks
    assert (moved.name, moved.remote) == ("later", None)
    assert not moved.before.exists
    assert moved.after.targets == (new,)
    both = repo.operation_diff(since=start)
    assert [m.name for m in both.bookmarks] == ["later"]
    assert any(c.added == (new,) for c in both.changes)
    root = list(repo.operations())[-1]
    with pytest.raises(ValueError, match="root"):
        repo.operation_diff(root)


def test_config_reads_typed_values(repo) -> None:
    for key, value in [("test.flag", "true"), ("test.count", "7"),
                       ("test.names", '["a", "b"]'), ("test.word", '"w"')]:
        subprocess.run([sys.executable, "-m", "pyjj_cli", "-R", str(repo.root),
                        "config", "set", "--repo", key, value], check=True)
    repo = pyjj.open(repo.root)
    assert repo.config("test.flag", bool) is True
    assert repo.config("test.count", int) == 7
    assert repo.config("test.names", list) == ["a", "b"]
    assert repo.config("test.word") == "w"
    assert repo.config("no.such.key") is None
    with pytest.raises(TypeError, match="str, bool, int or list"):
        repo.config("git.colocate", float)  # type: ignore[call-overload]


def test_track_and_untrack_a_remote_bookmark(repo, tmp_path) -> None:
    add_origin(repo, tmp_path)
    repo.fetch("origin")
    with repo.transaction("t", allow_nonff=True) as tx:
        tx.untrack("main", "origin")
    assert not repo.remote_bookmarks["main", "origin"].tracked
    with repo.transaction("t", allow_nonff=True) as tx:
        tx.track("main", "origin")
    assert repo.remote_bookmarks["main", "origin"].tracked


def test_add_workspace_lists_it_and_names_it_as_a_revision(repo, tmp_path) -> None:
    assert list(repo.workspaces) == ["default"]
    default = repo.workspaces["default"]
    assert default.target == repo.working_copy
    assert default.root == repo.root
    second = repo.add_workspace(tmp_path / "second", revisions="main", message="side work")
    assert repo.operation.description == "create initial working-copy commit in workspace second"
    assert sorted(repo.workspaces) == ["default", "second"]
    ref = repo.workspaces["second"]
    assert str(ref) == "second"
    assert ref.root == tmp_path / "second"
    assert ref.target.parents == (repo["main"],)
    assert ref.target.description == "side work"
    assert repo.revs(ref).one() == ref.target
    assert second.workspace_name == "second"
    assert second.root == tmp_path / "second"
    assert second.working_copy == ref.target
    assert (tmp_path / "second" / "README.md").exists()
    with repo.transaction("on top of second") as tx:
        assert tx.new(ref).parents == (ref.target,)


def test_add_workspace_follows_the_colocation_choice(repo, tmp_path) -> None:
    colocated = repo.add_workspace(tmp_path / "worktree")
    assert colocated.workspace.is_colocated()
    assert (tmp_path / "worktree" / ".jj" / ".gitignore").read_text() == "/*\n"
    plain = repo.add_workspace(tmp_path / "plain", name="plain", colocate=False)
    assert not plain.workspace.is_colocated()
    assert not (tmp_path / "plain" / ".git").exists()


def test_add_workspace_copies_wscopy_and_runs_hooks(repo, tmp_path, monkeypatch) -> None:
    (repo.root / ".wscopy").write_text("/local.md\n")
    (repo.root / "local.md").write_text("mine\n")
    seen = []
    monkeypatch.setitem(pyjj.extensions._HOOKS, pyjj.HookPoint.WORKSPACE_ADDED,
                        [lambda ctx: seen.append((ctx.workspace_name, ctx.source_root))])
    repo.add_workspace(tmp_path / "copied", name="copied")
    assert (tmp_path / "copied" / "local.md").read_text() == "mine\n"
    assert seen == [("copied", repo.root)]
    repo.add_workspace(tmp_path / "bare", copy_files=False)
    assert not (tmp_path / "bare" / "local.md").exists()


def test_add_workspace_sparse_choices(repo, tmp_path) -> None:
    empty = repo.add_workspace(tmp_path / "empty", sparse="empty")
    assert not (tmp_path / "empty" / "README.md").exists()
    assert empty.workspace.sparse_patterns() == []
    with pytest.raises(ValueError, match="copy"):
        repo.add_workspace(tmp_path / "bad", sparse="some")


def test_add_workspace_refuses_no_parents_and_a_pinned_view(repo, tmp_path) -> None:
    with pytest.raises(pyjj.RevisionError):
        repo.add_workspace(tmp_path / "none", revisions="none()")
    with pytest.raises(pyjj.PyjjError, match="pinned"):
        repo.at("@-").add_workspace(tmp_path / "past")
    assert list(repo.workspaces) == ["default"]


def test_forget_workspaces_keeps_files_and_unlinks_worktrees(repo, tmp_path) -> None:
    second = repo.add_workspace(tmp_path / "second")
    repo.add_workspace(tmp_path / "third", colocate=False)
    assert second.workspace.is_colocated()
    repo.forget_workspaces([repo.workspaces["second"], "third"])
    assert repo.operation.description == "forget workspaces second, third"
    assert list(repo.workspaces) == ["default"]
    assert (tmp_path / "second" / ".jj").is_dir()
    assert not (tmp_path / "second" / ".git").exists()
    with pytest.raises(KeyError, match="nope"):
        repo.forget_workspaces("nope")
    with pytest.raises(ValueError):
        repo.forget_workspaces([])


def test_remove_workspaces_snapshots_then_deletes(repo, tmp_path) -> None:
    repo.add_workspace(tmp_path / "second")
    (tmp_path / "second" / "unsaved.txt").write_text("keep me\n")
    repo.remove_workspaces("second")
    assert repo.operation.description == "remove workspace second"
    assert not (tmp_path / "second").exists()
    assert list(repo.workspaces) == ["default"]
    kept = repo.revs("visible_heads()").list()
    assert any("unsaved.txt" in [c.path for c in commit.diff()] for commit in kept)
    with pytest.raises(pyjj.RemoveRefused, match="contains the repository"):
        repo.remove_workspaces("default")


def test_rename_workspace_moves_this_repo(repo) -> None:
    before = repo.working_copy
    repo.rename_workspace("main-ws")
    assert repo.workspace_name == "main-ws"
    assert list(repo.workspaces) == ["main-ws"]
    assert repo.working_copy == before
    with repo.transaction("after rename") as tx:
        tx.describe("@", "still mine")
    assert repo.working_copy.description == "still mine"


def test_forgetting_its_own_workspace_leaves_no_working_copy(repo) -> None:
    repo.forget_workspaces(repo.workspace_name)
    assert repo.workspaces == {}
    with pytest.raises(pyjj.RevisionError):
        repo.working_copy


def test_clean_workspaces_removes_merged_and_forgets_missing(pushable, tmp_path) -> None:
    from datetime import timedelta

    from pyjj.workspace_clean import Action, Reason

    repo = pushable
    repo.add_workspace(tmp_path / "done", revisions="main")
    repo.add_workspace(tmp_path / "gone", revisions="main")
    repo.add_workspace(tmp_path / "busy", revisions="@")
    (tmp_path / "gone").rename(tmp_path / "elsewhere")

    # The fixture pins commit times in the past, so `grace` never keeps one here.
    planned = {d.name: d for d in repo.clean_workspaces(grace=timedelta(0), dry_run=True)}
    assert (planned["default"].action, planned["default"].reason) == (Action.KEEP, Reason.CURRENT)
    assert (planned["done"].action, planned["done"].reason) == (Action.REMOVE, Reason.MERGED)
    assert (planned["gone"].action, planned["gone"].reason) == (
        Action.FORGET, Reason.DIRECTORY_MISSING)
    assert (planned["busy"].action, planned["busy"].reason) == (Action.KEEP, Reason.UNMERGED)
    assert set(repo.workspaces) == {"default", "done", "gone", "busy"}

    done = repo.clean_workspaces(grace=timedelta(0))
    assert [d.name for d in done] == sorted(planned)
    assert set(repo.workspaces) == {"default", "busy"}
    assert not (tmp_path / "done").exists()
    assert repo.operation.description == "remove workspaces done, gone"


def test_update_stale_recovers_a_working_copy_rewritten_elsewhere(repo, tmp_path) -> None:
    second = repo.add_workspace(tmp_path / "second", revisions="main")
    (tmp_path / "second" / "edit.txt").write_text("recorded\n")
    second.snapshot()
    with repo.transaction("drop second's edit") as tx:
        tx.restore(into=repo.workspaces["second"])
    with pytest.raises(pyjj.WorkingCopyError) as refused:
        pyjj.open(tmp_path / "second")
    assert "update_stale" in "\n".join(refused.value.__notes__)
    stale = pyjj.open(tmp_path / "second", snapshot=False)
    assert stale.freshness() == "stale"
    fresh = stale.update_stale()
    assert stale.freshness() == "fresh"
    assert fresh is not None
    assert stale.working_copy == fresh
    assert not (tmp_path / "second" / "edit.txt").exists()
    assert stale.update_stale() is None


def test_update_stale_keeps_unsaved_edits(repo, tmp_path) -> None:
    repo.add_workspace(tmp_path / "second", revisions="main")
    with repo.transaction("empty second's @") as tx:
        tx.restore(into=repo.workspaces["second"], from_="root()")
    (tmp_path / "second" / "unsaved.txt").write_text("mine\n")
    stale = pyjj.open(tmp_path / "second", snapshot=False)
    stale.update_stale()
    kept = [c for c in stale.revs("visible()").list()
            if "unsaved.txt" in [f.path for f in c.diff()]]
    # Which version of the divergent change jj keeps as `@` follows the
    # order of two concurrent operations, which tests do not pin.
    assert [c.change_id for c in kept] == [stale.working_copy.change_id]


def test_sparse_patterns_narrow_and_widen_the_working_copy(repo) -> None:
    assert repo.sparse_patterns is None
    repo.set_sparse_patterns(["src", "src", "docs"])
    assert repo.sparse_patterns == ("docs", "src")
    assert not (repo.root / "README.md").exists()
    repo.set_sparse_patterns(None)
    assert repo.sparse_patterns is None
    assert (repo.root / "README.md").exists()
    with pytest.raises(TypeError):
        repo.set_sparse_patterns("src")
