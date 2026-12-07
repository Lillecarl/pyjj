"""`pyjj.next`, the provisional Pythonic layer: the edges the
documentation examples do not reach."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "docs" / "examples"))

import fixtures

from pyjj import next as jj


@pytest.fixture
def repo(tmp_path, monkeypatch) -> jj.Repo:
    root = tmp_path / "repo"
    builder = fixtures.build("stack", root, tmp_path / "home")
    for key, value in builder.env().items():
        monkeypatch.setenv(key, value)
    return jj.open(root)


def subjects(revs: jj.Revset) -> list[str]:
    return [c.subject for c in revs]


# ---- revsets, without a repository --------------------------------------

def test_symbol_quotes_what_would_be_syntax() -> None:
    assert str(jj.symbol('main"|all()')) == '"main\\"|all()"'


def test_operators_compose_in_jj_syntax() -> None:
    a, b = jj.Revset("a"), jj.Revset("b")
    assert str((a | b) - "c") == "((a)|(b))~(c)"
    assert str(b.since(a).roots()) == "roots((a)..(b))"
    assert str("x" & a) == "(x)&(a)"


def test_an_unbound_revset_says_how_to_bind_it() -> None:
    with pytest.raises(TypeError, match=r"repo\.revs"):
        list(jj.Revset("@"))


def test_change_id_round_trips_through_the_binding(repo) -> None:
    commit = repo["@-"]
    assert jj.ChangeId(commit.change_id).raw == commit.raw.change_id


# ---- reading --------------------------------------------------------------

def test_one_names_the_count(repo) -> None:
    with pytest.raises(LookupError, match="names 3 commits"):
        repo.revs("main..@-").one()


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
    with pytest.raises(jj.PyjjError, match="abandoned"), repo.transaction("t") as tx:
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


def test_rebase_before_inserts(repo) -> None:
    with repo.transaction("t") as tx:
        tx.rebase(revisions="subject('wire them up')", before="subject('add parser')")
    assert subjects(repo.revs("main..@-")) == ["add lexer", "add parser", "wire them up"]


def test_rebase_needs_exactly_one_of_each(repo) -> None:
    with (pytest.raises(jj.PyjjError, match="onto, after or before; got none"),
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
    with pytest.raises(jj.PyjjError, match="ended"):
        tx["@"]


@pytest.fixture
def topics(tmp_path, monkeypatch) -> jj.Repo:
    root = tmp_path / "repo"
    builder = fixtures.build("topics", root, tmp_path / "home")
    for key, value in builder.env().items():
        monkeypatch.setenv(key, value)
    return jj.open(root)


def test_list_evaluates_once(repo, monkeypatch) -> None:
    calls = []
    evaluate = jj.Repo._evaluate
    monkeypatch.setattr(jj.Repo, "_evaluate",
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
        tx.rebase(branch="@", onto=jj.bookmark("main"))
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
        hidden = tx.revs(jj.Revset("none()") | tip).one()
        assert hidden.id == tip.id
        assert hidden.subject == "wire them up"
