"""What `pyjj.session.open()` and `repo.atomic()` promise.

The promise under test is the one the wrapper exists for: a block is
all-or-nothing. Every failure case therefore compares the repository
before and after by commit id, rather than trusting a message.

In-process, because the API is a library; `pyjj python` gets one
subprocess test of its own, since carrying the interpreter is the
whole point of that subcommand.
"""

import os
import subprocess
import sys
import time
import traceback
from pathlib import Path

import anyio
import pytest

import pyjj

# A transaction freed off its own thread shows up only as an unraisable
# warning from pyo3, so make that a failure here.
pytestmark = pytest.mark.filterwarnings("error::pytest.PytestUnraisableExceptionWarning")


def _state(repo) -> dict:
    """Every commit, as `{change id: (commit id, description)}`."""
    return {c.change_id.reverse_hex(): (c.id.hex(), c.description.strip())
            for c in repo.reload().revset("all()")}


@pytest.fixture
def session(tmp_path, monkeypatch):
    """A repository with two described commits, opened through the API."""
    root = tmp_path / "repo"
    root.mkdir()
    home = tmp_path / "config"
    home.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    monkeypatch.setenv("JJ_USER", "tester")
    monkeypatch.setenv("JJ_EMAIL", "tester@example.com")

    env = os.environ.copy()
    subprocess.run([sys.executable, "-m", "pyjj_cli", "git", "init"],
                   cwd=str(root), env=env, capture_output=True, check=True)
    for name, text in (("first", "one\n"), ("second", "two\n")):
        (root / f"{name}.txt").write_text(text)
        subprocess.run(
            [sys.executable, "-m", "pyjj_cli", "-R", str(root),
             "commit", "-m", name],
            env=env, capture_output=True, check=True)
    return pyjj.session.open(str(root))


def test_open_names_the_repository(session):
    assert Path(session.root).name == "repo"
    assert "repo" in repr(session)


def test_open_outside_a_repository_says_so(tmp_path):
    with pytest.raises(pyjj.JjError, match="no jj repository"):
        pyjj.session.open(str(tmp_path))


def test_a_clean_block_is_applied(session):
    with session.atomic("retitle") as tx:
        tx.describe("@-", message="renamed")
    assert any(description == "renamed"
               for _id, description in _state(session).values())


def test_a_failed_block_writes_nothing(session):
    """The whole promise, stated as bytes rather than as a message."""
    before = _state(session)
    with pytest.raises(RuntimeError):
        with session.atomic("should write nothing") as tx:
            tx.describe("@-", message="CHANGED")
            raise RuntimeError("boom")
    assert _state(session) == before


def test_a_failed_block_leaves_no_operation_either(session):
    """Discarding a transaction is not the same as undoing it: there is
    no operation to show, because none was ever created."""
    before = session.reload().operation_id
    with pytest.raises(RuntimeError):
        with session.atomic("nothing") as tx:
            tx.describe("@-", message="CHANGED")
            raise RuntimeError("boom")
    assert session.reload().operation_id == before


def test_a_jj_error_inside_a_block_keeps_its_class(session):
    with pytest.raises(pyjj.JjError, match="nothing was written") as caught:
        with session.atomic("bad revision") as tx:
            tx.describe("nonexistent-revision", message="x")
    assert type(caught.value) is not pyjj.JjError
    assert "revision 'nonexistent-revision'" in caught.value.__notes__


def test_a_foreign_error_is_reraised_as_is(session):
    with pytest.raises(RuntimeError) as caught:
        with session.atomic("boom") as tx:
            raise RuntimeError("boom")
    assert caught.value.__cause__ is None
    assert tx.rolled_back


def test_a_failed_block_lets_go_of_its_transaction(session):
    """The traceback and the handle outlive the block, and may be freed
    by a collector on another thread; neither may hold the transaction."""
    with pytest.raises(pyjj.JjError) as caught:
        with session.atomic("bad revision") as tx:
            tx.describe("nonexistent-revision", message="x")
    held = [value
            for frame, _ in traceback.walk_tb(caught.value.__traceback__)
            for value in frame.f_locals.values()
            if isinstance(value, pyjj.raw.Transaction)]
    assert held == []
    with pytest.raises(pyjj.session.PyjjError, match="block has ended"):
        tx.transaction


def _wc(session):
    return session.reload().resolve("@")


def test_split_of_another_revision_leaves_the_working_copy(session):
    root = Path(session.root)
    (root / "a.txt").write_text("a\n")
    (root / "b.txt").write_text("b\n")
    session.snapshot()
    with session.atomic("finish") as tx:
        tx.commit(message="ab")
    wc_before = _wc(session).change_id
    with session.atomic("split @-") as tx:
        tx.split("@-", paths=["a.txt"], message="a")
    wc = _wc(session)
    assert wc.change_id == wc_before
    assert wc.is_empty(session._repo)
    assert session.resolve("@-").description.strip() == "ab"
    assert session.resolve("@--").description.strip() == "a"


def test_split_of_the_working_copy_moves_it_onto_the_remainder(session):
    root = Path(session.root)
    (root / "a.txt").write_text("a\n")
    (root / "b.txt").write_text("b\n")
    with session.atomic("split @") as tx:
        _first, second = tx.split("@", paths=["a.txt"], message="a")
    assert _wc(session).id == second.id


def test_rebase_after_sees_the_blocks_own_rewrites(session):
    with session.atomic("describe, then insert after it") as tx:
        tx.describe("@-", message="second, renamed")
        tx.new("@--", message="loose", edit=False)
        tx.rebase("description(exact:'loose')", after="@--")
    loose = session.reload().resolve("description(exact:'loose')")
    renamed = session.resolve("description(exact:'second, renamed')")
    assert [p.hex() for p in renamed.parent_ids] == [loose.id.hex()]


def test_new_abandons_an_empty_working_copy(session):
    before = len(session.revset("all()"))
    with session.atomic("new twice") as tx:
        tx.new("@-")
        tx.new("@-")
    assert len(session.reload().revset("all()")) == before


def test_squash_of_a_merge_needs_a_destination(session):
    with pytest.raises(pyjj.PyjjError, match="2 parents"):
        with session.atomic("merge, then squash it") as tx:
            tx.new(["@-", "@--"], message="merge")
            tx.squash("@")


def test_later_operations_see_the_earlier_ones(session):
    """The trap this wrapper exists to close.

    `ReadonlyRepo` answers from the state the transaction started in,
    so a second operation naming `@-` addressed a commit the first had
    already replaced -- and rewriting it left the change divergent.
    """
    with session.atomic("squash then retitle") as tx:
        tx.squash("@-", into="@--")
        tx.describe("@-", message="both, together")

    changes = [c.change_id.reverse_hex() for c in session.reload().revset("all()")]
    assert len(changes) == len(set(changes)), "the block left a divergent change"
    assert any(c.description.strip() == "both, together"
               for c in session.revset("all()"))


def test_rebase_wants_exactly_one_placement(session):
    with pytest.raises(pyjj.PyjjError, match="exactly one"):
        with session.atomic("bad rebase") as tx:
            tx.rebase("@", destination="@-", after="@--")
    with pytest.raises(pyjj.PyjjError, match="exactly one"):
        with session.atomic("bad rebase") as tx:
            tx.rebase("@")


def test_squash_with_nothing_to_move_says_so(session):
    before = _state(session)
    with pytest.raises(pyjj.PyjjError, match="nothing to move"):
        with session.atomic("empty squash") as tx:
            tx.squash("@-", into="@--", paths=["not-a-file.txt"])
    assert _state(session) == before


def test_new_and_describe_compose(session):
    with session.atomic("branch off") as tx:
        tx.new("@--", message="a third line")
    assert any(c.description.strip() == "a third line"
               for c in session.reload().revset("all()"))


def test_bookmark_is_set_inside_the_block(session):
    with session.atomic("name it") as tx:
        tx.bookmark("topic", "@-")
    names = [b.name for b in session.reload()._repo.bookmarks()]
    assert "topic" in names


@pytest.mark.parametrize("restore_descendants", [False, True])
def test_abandon_deletes_the_bookmarks_on_it_as_jj_does(session, restore_descendants):
    with session.atomic("name it") as tx:
        tx.bookmark("gone", "@-")
        tx.bookmark("kept", "@--")
    with session.atomic("abandon") as tx:
        tx.abandon("bookmarks(exact:gone)", restore_descendants=restore_descendants)
        tx.abandon("bookmarks(exact:kept)", retain_bookmarks=True,
                   restore_descendants=restore_descendants)
    names = [b.name for b in session.reload()._repo.bookmarks()]
    assert "gone" not in names
    assert "kept" in names


def test_a_bookmark_is_not_set_when_the_block_fails(session):
    with pytest.raises(RuntimeError):
        with session.atomic("name it") as tx:
            tx.bookmark("topic", "@-")
            raise RuntimeError("boom")
    names = [b.name for b in session.reload()._repo.bookmarks()]
    assert "topic" not in names


def test_cli_python_binds_pyjj_and_repo(tmp_path):
    """`pyjj python` exists to carry the interpreter, so this one goes
    through the real command."""
    root = tmp_path / "repo"
    root.mkdir()
    home = tmp_path / "config"
    home.mkdir()
    env = os.environ.copy()
    env.update(JJ_USER="tester", JJ_EMAIL="tester@example.com",
               XDG_CONFIG_HOME=str(home))
    subprocess.run([sys.executable, "-m", "pyjj_cli", "git", "init"],
                   cwd=str(root), env=env, capture_output=True, check=True)

    result = subprocess.run(
        [sys.executable, "-m", "pyjj_cli", "-R", str(root), "python", "-"],
        input="print(pyjj.__name__, repo.root, pyjj_bindings.__name__)\n",
        capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stderr
    assert "pyjj" in result.stdout
    assert str(root) in result.stdout


def test_cli_python_still_binds_pyjj_without_a_repo(tmp_path):
    """`--no-repo` drops the repository, never the modules."""
    env = os.environ.copy()
    env.update(JJ_USER="tester", JJ_EMAIL="tester@example.com",
               XDG_CONFIG_HOME=str(tmp_path))
    result = subprocess.run(
        [sys.executable, "-m", "pyjj_cli", "python", "--no-repo", "-c",
         "print(pyjj.__name__, repo)"],
        capture_output=True, text=True, env=env, cwd=str(tmp_path),
    )
    assert result.returncode == 0, result.stderr
    assert "pyjj None" in result.stdout


def test_cli_python_passes_option_arguments_to_the_script(tmp_path):
    """A script's own `--json` reaches it rather than pyjj's parser."""
    script = tmp_path / "s.py"
    script.write_text("import sys; print(sys.argv[1:])\n")
    env = os.environ.copy()
    env.update(XDG_CONFIG_HOME=str(tmp_path))
    result = subprocess.run(
        [sys.executable, "-m", "pyjj_cli", "python", "--no-repo", str(script),
         "check", "--json", "-x"],
        capture_output=True, text=True, env=env, cwd=str(tmp_path),
    )
    assert result.returncode == 0, result.stderr
    assert "['check', '--json', '-x']" in result.stdout


@pytest.fixture
def colliding(tmp_path, monkeypatch):
    """Two topics off `main` touching the same file, so stacking one on
    the other conflicts."""
    root = tmp_path / "collide"
    root.mkdir()
    home = tmp_path / "collide-config"
    home.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    monkeypatch.setenv("JJ_USER", "tester")
    monkeypatch.setenv("JJ_EMAIL", "tester@example.com")
    env = os.environ.copy()

    def run(*args, cwd=None):
        result = subprocess.run(
            [sys.executable, "-m", "pyjj_cli", *args],
            cwd=cwd or str(root), env=env, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        return result

    run("git", "init")
    (root / "base.txt").write_text("base\n")
    run("-R", str(root), "commit", "-m", "base")
    run("-R", str(root), "bookmark", "create", "main", "-r", "@-")
    for topic in ("a", "b"):
        run("-R", str(root), "new", "main", "-m", f"topic {topic}")
        (root / "shared.txt").write_text(topic + "\n")
        run("-R", str(root), "bookmark", "create", topic, "-r", "@")
    run("-R", str(root), "new", "b", "-m", "keepalive")
    return pyjj.session.open(str(root)), root, home


def test_a_conflict_discards_the_block(colliding):
    """A graph of topology cannot have asked for a conflict, so the
    default refuses one the block introduced."""
    session, _root, _home = colliding
    before = _state(session)
    with pytest.raises(pyjj.ConflictError, match="in conflict") as caught:
        with session.atomic("stack b on a") as tx:
            tx.rebase("b", destination="a")
    assert _state(session) == before
    topic_b = session.resolve("b").change_id.reverse_hex()[:12]
    assert topic_b in caught.value.change_ids


def test_allow_conflicts_keeps_the_result(colliding):
    session, _root, _home = colliding
    with session.atomic("stack b on a", allow_conflicts=True) as tx:
        tx.rebase("b", destination="a")
    assert session.reload().conflicts(), "nothing ended up conflicted"


def test_an_immutable_commit_is_refused(colliding):
    """jj's own guard, reachable because settings carry the repo layer."""
    session, root, _home = colliding
    env = os.environ.copy()
    subprocess.run(
        [sys.executable, "-m", "pyjj_cli", "-R", str(root), "config", "set",
         "--repo", 'revset-aliases."immutable_heads()"', "a"],
        env=env, capture_output=True, check=True)

    session = pyjj.session.open(str(root))
    before = _state(session)
    with pytest.raises(pyjj.JjError, match="immutable"):
        with session.atomic("rewrite a") as tx:
            tx.describe("a", message="should be refused")
    assert _state(session) == before


def test_allow_immutable_lets_it_through(colliding):
    session, root, _home = colliding
    env = os.environ.copy()
    subprocess.run(
        [sys.executable, "-m", "pyjj_cli", "-R", str(root), "config", "set",
         "--repo", 'revset-aliases."immutable_heads()"', "a"],
        env=env, capture_output=True, check=True)

    session = pyjj.session.open(str(root))
    with session.atomic("rewrite a", allow_immutable=True) as tx:
        tx.describe("a", message="allowed through")
    assert any(c.description.strip() == "allowed through"
               for c in session.reload().revset("all()"))


def test_restore_undoes_a_file_in_the_working_copy(session):
    """`jj restore <path>`: take the parent's version back."""
    root = Path(session.root)
    (root / "first.txt").write_text("edited\n")
    with session.atomic("undo that edit") as tx:
        tx.restore(["first.txt"])
    assert (root / "first.txt").read_text() == "one\n"


def test_verbs_take_the_commits_earlier_verbs_returned(session):
    """A Commit from one verb names a revision in the next, alone or in
    a list, without a round trip through its hex id."""
    with session.atomic("chain") as tx:
        made = tx.new(["@-"], message="made", edit=False)
        made = tx.restore(None, into=made, from_revision="@")
        made = tx.describe(made, message="made, restored")
        (copy,) = tx.duplicate(made)
        tx.abandon(copy)
    session.reload()
    found = [c for c in session.revset("all()")
             if c.description.strip() == "made, restored"]
    assert len(found) == 1
    assert found[0].read_file("first.txt") == b"one\n"


def test_absorb_moves_a_change_into_the_commit_that_owns_it(session):
    """`jj absorb`: the edit lands in the commit that last touched the
    line, without the caller naming which one that is."""
    root = Path(session.root)
    (root / "first.txt").write_text("one edited\n")

    with session.atomic("absorb") as tx:
        tx.absorb()

    session.reload()
    first = next(c for c in session.revset("all()")
                 if c.description.strip() == "first")
    assert first.read_file("first.txt") == b"one edited\n", (
        "the edit did not reach the commit that introduced the line")


async def test_an_async_block_is_applied(session):
    repo = await pyjj.session.open_async(session.root)
    async with repo.atomic_async("retitle twice") as tx:
        await tx.describe("@-", message="renamed")
        await tx.new("@-", message="on top")
    assert not tx.rolled_back
    descriptions = [c.description.strip() for c in await repo.revset_async("all()")]
    assert "renamed" in descriptions and "on top" in descriptions


async def test_a_failed_async_block_writes_nothing(session):
    before = _state(session)
    with pytest.raises(pyjj.JjError, match="nothing was written") as caught:
        async with session.atomic_async("bad") as tx:
            await tx.describe("@-", message="CHANGED")
            await tx.describe("nonexistent-revision", message="x")
    assert type(caught.value) is not pyjj.JjError
    assert tx.rolled_back
    assert _state(session) == before


async def test_a_foreign_error_leaves_an_async_block_as_is(session):
    before = _state(session)
    with pytest.raises(RuntimeError, match="boom"):
        async with session.atomic_async("boom") as tx:
            await tx.describe("@-", message="CHANGED")
            raise RuntimeError("boom")
    assert _state(session) == before


def test_async_names_carry_their_own_names():
    assert pyjj.session.Repo.revset_async.__name__ == "revset_async"
    assert pyjj.session.AsyncAtomic.squash.__qualname__ == "AsyncAtomic.squash"


async def test_an_async_block_leaves_the_event_loop_free(session):
    for i in range(500):
        (Path(session.root) / f"file{i}.txt").write_text("x" * 200)
    beats: list[float] = []

    async def heartbeat() -> None:
        for _ in range(15):
            beats.append(time.monotonic())
            await anyio.sleep(0.01)

    async def block() -> None:
        async with session.atomic_async("snapshot and retitle") as tx:
            await tx.describe("@", message="many files")

    async with anyio.create_task_group() as tg:
        tg.start_soon(heartbeat)
        tg.start_soon(block)
    gaps = [b - a for a, b in zip(beats, beats[1:])]
    assert max(gaps) < 0.2, f"the event loop was blocked for {max(gaps):.2f}s"
