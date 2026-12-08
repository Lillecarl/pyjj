"""`pyjj.aio`: the async facade.

Each test runs on asyncio and on trio. A binding transaction freed off
its own thread shows up only as an unraisable warning from pyo3, so
that is a failure here.
"""

from __future__ import annotations

import gc
import inspect
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import anyio
import anyio.lowlevel
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "docs" / "examples"))

import fixtures

import pyjj

pytestmark = pytest.mark.filterwarnings("error::pytest.PytestUnraisableExceptionWarning")


@pytest.fixture(params=["asyncio", "trio"])
def anyio_backend(request):
    return request.param


@pytest.fixture
def root(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "repo"
    builder = fixtures.build("stack", root, tmp_path / "home")
    for key, value in builder.env().items():
        monkeypatch.setenv(key, value)
    return root


@pytest.fixture
async def repo(root) -> pyjj.AsyncRepo:
    return await pyjj.open_async(root)


# ---- reading --------------------------------------------------------------

async def test_reads_match_the_sync_layer(repo) -> None:
    sync = repo.sync
    assert [c.subject async for c in repo.revs("main..@-")] == \
        [c.subject for c in sync.revs("main..@-")]
    tip = await repo["@-"]
    assert isinstance(tip, pyjj.AsyncCommit)
    assert tip.id == sync["@-"].id
    assert (await tip.parent).subject == "add lexer"
    assert [p.subject for p in await tip.parents] == ["add lexer"]
    assert not await tip.is_empty
    assert await (await repo.working_copy).is_empty
    assert tip.id.startswith(await tip.short_id)


async def test_history_reads_hand_out_async_commits(repo) -> None:
    async with repo.transaction("rename") as tx:
        await tx.describe("@-", "renamed")
    diff = await repo.operation_diff()
    assert all(isinstance(c, pyjj.AsyncCommit) for edit in diff.changes for c in edit.added)
    tip = await repo["@-"]
    versions = await tip.evolution()
    assert isinstance(versions[0].commit, pyjj.AsyncCommit)
    assert versions[1].commit.subject == "wire them up"
    assert await versions[1].commit.is_hidden


async def test_add_workspace_hands_back_an_async_repo(repo, tmp_path) -> None:
    second = await repo.add_workspace(tmp_path / "second", revisions="main")
    assert isinstance(second, pyjj.AsyncRepo)
    refs = await repo.workspaces
    assert isinstance(refs["second"].target, pyjj.AsyncCommit)
    assert (await repo.revs(refs["second"]).one()).id == refs["second"].target.id


async def test_revsets_build_as_the_sync_ones_do(repo) -> None:
    sync = repo.sync
    built = (repo.revs("main") | "@-").ancestors().since("root()") - repo.revs("@")
    expected = (sync.revs("main") | "@-").ancestors().since("root()") - sync.revs("@")
    assert str(built) == str(expected)
    assert str("x" & repo.revs("y")) == str("x" & sync.revs("y"))
    assert [c.id for c in await built.list()] == [c.id for c in expected]


@pytest.mark.parametrize("misuse", [
    lambda repo, commit: bool(commit.is_empty),
    lambda repo, commit: bool(commit.parent),
    lambda repo, commit: bool(repo.revs("@")),
    lambda repo, commit: list(repo.revs("@")),
    lambda repo, commit: commit in repo.revs("@"),
    lambda repo, commit: "README.md" in commit.tree,
])
async def test_an_unawaited_read_refuses_to_answer(repo, misuse) -> None:
    commit = await repo["@-"]
    with pytest.raises(TypeError, match="await|async for"):
        misuse(repo, commit)


async def test_revset_evaluations(repo) -> None:
    stack = repo.revs("main..@-")
    tip = await repo["@-"]
    assert await stack.count() == 3
    assert await stack.exists()
    assert not await repo.revs("none()").exists()
    assert await stack.contains(tip)
    assert await stack.first() == tip
    assert await repo.revs("none()").first() is None
    with pytest.raises(pyjj.RevisionError, match="names 3 commits"):
        await stack.one()
    assert await tip.revs.one() == tip


async def test_a_graph_carries_async_commits(repo) -> None:
    rows = [row async for row in repo.revs("main..@-").graph()]
    assert [row.commit.subject for row in rows] == ["wire them up", "add lexer", "add parser"]
    assert all(isinstance(row.commit, pyjj.AsyncCommit) for row in rows)


async def test_files_read_through_the_tree(repo) -> None:
    tip = await repo["@-"]
    assert (await tip.tree["src/main.py"]).startswith(b"from parser")
    assert await tip.tree.text("README.md") == "# calc\n\nA calculator.\n"
    assert await tip.tree.exists("src/lexer.py")
    assert not await tip.tree.exists("nope")
    assert await tip.tree.get("nope") is None
    assert await tip.tree.under("src") == ["src/lexer.py", "src/main.py", "src/parser.py"]
    assert "README.md" in await tip.tree.paths()
    with pytest.raises(KeyError):
        await tip.tree["nope"]
    assert {c.path for c in await tip.diff()} == {"README.md", "src/main.py"}
    assert {h.path for h in await tip.hunks()} == {"README.md", "src/main.py"}


async def test_bookmarks_point_at_async_commits(repo) -> None:
    bookmarks = await repo.bookmarks
    assert bookmarks.keys() == {"main"}
    assert isinstance(bookmarks["main"].target, pyjj.AsyncCommit)
    assert bookmarks["main"].target.subject == "Initial commit"
    assert await repo.tags == {}
    # The repository is colocated, so git's own refs show as a remote.
    assert (await repo.remote_bookmarks).keys() == {("main", "git")}


async def test_operations_and_the_view_at_one(repo) -> None:
    ops = [op async for op in repo.operations()]
    assert ops[0] == repo.operation
    before = await repo.at("@-")
    assert isinstance(before, pyjj.AsyncRepo)
    assert before.operation == ops[1]


async def test_down_and_up_casts(repo) -> None:
    tip = await repo["@-"]
    assert tip.sync == repo.sync["@-"]
    assert tip.raw.id == repo.raw.resolve_single(repo.settings, "@-").id
    assert await repo.wrap(tip.raw) == tip
    assert await repo.wrap(tip.raw.id) == tip
    assert pyjj.AsyncRepo(repo.sync).root == repo.root


# ---- writing ----------------------------------------------------------------

async def test_a_block_writes_one_operation(repo) -> None:
    before = repo.operation
    async with repo.transaction("retitle") as tx:
        described = await tx.describe("@-", "wired")
        assert (await tx["@-"]).subject == "wired"
        assert (await tx.working_copy).id == (await tx["@"]).id
    assert not tx.rolled_back
    assert repo.operation != before
    assert repo.operation.description == "retitle"
    assert (await repo["@-"]).subject == "wired"
    # Read after the block, through the block's own commit.
    assert (await described.parent).subject == "add lexer"
    del described, tx
    gc.collect()


async def test_commits_follow_their_change_through_the_block(repo) -> None:
    async with repo.transaction("twice") as tx:
        first = await tx.describe("@-", "one")
        await tx.describe(first, "two")
        assert (await tx.revs(first).one()).subject == "two"
        assert (await first.revs.one()).subject == "two"
        assert str(first.revs) == first.id


async def test_a_failed_block_writes_nothing(repo) -> None:
    before = repo.operation
    with pytest.raises(pyjj.RevisionError, match="nothing was written") as caught:
        async with repo.transaction("bad") as tx:
            await tx.describe("@-", "CHANGED")
            await tx.describe("nosuch", "x")
    assert tx.rolled_back
    assert (await repo.reload()).operation == before
    del caught, tx
    gc.collect()


async def test_a_foreign_error_discards_the_block(repo) -> None:
    before = repo.operation
    with pytest.raises(RuntimeError, match="boom"):
        async with repo.transaction("boom") as tx:
            await tx.describe("@-", "CHANGED")
            raise RuntimeError("boom")
    assert tx.rolled_back
    assert (await repo.reload()).operation == before


async def test_the_verbs(repo) -> None:
    async with repo.transaction("verbs") as tx:
        new = await tx.new("@-", "on top", edit=False)
        assert (await new.parent).subject == "wire them up"
        await tx.set_bookmark("topic", new)
        assert (await tx.bookmarks)["topic"].target == new
        await tx.delete_bookmark("topic")
        assert "topic" not in await tx.bookmarks
        squashed = await tx.squash("@-", into="@--")
        assert squashed.subject == "add lexer"
        # The squash rebased `new`; the verb follows it to its new version.
        abandoned = await tx.abandon(new)
        assert [c.change_id for c in abandoned] == [new.change_id]
        one, two = await tx.split("@-", paths=["src/lexer.py"], message="lexer")
        assert (await two.parent) == one
        moved = await tx.rebase(revisions=two, onto="main")
        assert (await moved[0].parent).subject == "Initial commit"
    assert not tx.rolled_back


async def test_run_reaches_the_sync_transaction(repo) -> None:
    async with repo.transaction("down") as tx:
        name = await tx.run(lambda sync: type(sync).__name__)
        ids = await tx.run(lambda sync: sync.raw.revset(sync.settings, "@-"))
    assert name == "Transaction"
    assert len(ids) == 1


async def test_a_verb_after_the_block_says_so(repo) -> None:
    async with repo.transaction("t") as tx:
        pass
    with pytest.raises(pyjj.PyjjError, match="ended"):
        await tx.describe("@-", "late")


async def test_an_open_block_refuses_what_would_move_the_repo(repo) -> None:
    async with repo.transaction("outer") as tx:
        await tx.describe("@-", "kept")
        with pytest.raises(pyjj.PyjjError, match="still open"):
            async with repo.transaction("inner"):
                pass
        with pytest.raises(pyjj.PyjjError, match="still open"):
            await repo.reload()
    assert (await repo["@-"]).subject == "kept"


async def test_a_block_revset_is_evaluated_by_the_block(repo) -> None:
    async with repo.transaction("t") as tx:
        described = await tx.describe("@-", "x")
        inside = tx.revs(described)
        with pytest.raises(pyjj.PyjjError, match="evaluated by that block"):
            await repo.revs(inside).list()
        assert (await inside.one()).subject == "x"


async def test_a_cancelled_block_discards(repo) -> None:
    before = repo.operation
    with anyio.CancelScope() as scope:
        async with repo.transaction("cancelled") as tx:
            await tx.describe("@-", "CHANGED")
            scope.cancel()
            await tx.describe("@-", "again")
    assert scope.cancelled_caught
    assert tx.rolled_back
    assert (await repo.reload()).operation == before


async def test_a_block_cancelled_after_its_last_verb_discards(repo) -> None:
    before = repo.operation
    with anyio.CancelScope() as scope:
        async with repo.transaction("cancelled") as tx:
            await tx.describe("@-", "CHANGED")
            scope.cancel()
    assert tx.rolled_back
    assert (await repo.reload()).operation == before


async def test_a_write_already_running_refuses_a_block(repo) -> None:
    refused: list[str] = []

    async def block() -> None:
        try:
            async with repo.transaction("t"):
                pass
        except pyjj.PyjjError as e:
            refused.append(str(e))

    async with anyio.create_task_group() as tg:
        tg.start_soon(repo.snapshot)
        await anyio.lowlevel.checkpoint()
        tg.start_soon(block)
    assert refused == ["transaction: snapshot on this repository is still running"]


async def test_a_generator_argument_is_read_once(repo) -> None:
    revset = repo.revs(name for name in ["@-", "@--"])
    assert str(revset) == str(revset) == "(@-)|(@--)"
    assert await revset.count() == 2


def test_a_raising_hook_frees_the_block_on_its_thread(root, tmp_path) -> None:
    """The hook's frames hold the binding transaction through the
    error's cause, which the block's thread must not hand the loop."""
    config = tmp_path / "home" / ".config" / "jj"
    config.mkdir(parents=True, exist_ok=True)
    hook = tmp_path / "hook.py"
    hook.write_text("import pyjj\npyjj.before_write(lambda ctx: 1 / 0)\n")
    (config / "config.toml").write_text(f'[pyjj]\nextensions = ["{hook}"]\n')
    script = textwrap.dedent("""
        import gc, sys
        import anyio, pyjj

        seen = []
        sys.unraisablehook = lambda u: seen.append(repr(u.exc_value))

        async def main():
            repo = await pyjj.open_async()
            try:
                async with repo.transaction("t") as tx:
                    await tx.describe("@-", "x")
            except pyjj.extensions.ExtensionError as e:
                print(type(e).__name__, type(e.__cause__).__name__)
            gc.collect()

        for backend in ("asyncio", "trio"):
            anyio.run(main, backend=backend)
        gc.collect()
        print("unraisable:", seen)
    """)
    done = subprocess.run([sys.executable, "-c", script], cwd=root, capture_output=True,
                          text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == [
        "ExtensionError ZeroDivisionError", "ExtensionError ZeroDivisionError",
        "unraisable: []"]


def test_a_kept_hook_context_frees_the_block_on_its_thread(root, tmp_path) -> None:
    """A hook that keeps its context and a commit read from the pending
    write must not keep the binding transaction for the loop to free."""
    config = tmp_path / "home" / ".config" / "jj"
    config.mkdir(parents=True, exist_ok=True)
    hook = tmp_path / "hook.py"
    hook.write_text(textwrap.dedent("""
        import pyjj

        KEPT = []

        @pyjj.before_write
        def keep(ctx):
            KEPT.append((ctx, ctx.after.working_copy, ctx.written))
    """))
    (config / "config.toml").write_text(f'[pyjj]\nextensions = ["{hook}"]\n')
    script = textwrap.dedent("""
        import gc, sys
        import anyio, pyjj

        seen = []
        sys.unraisablehook = lambda u: seen.append(repr(u.exc_value))

        async def main():
            repo = await pyjj.open_async()
            async with repo.transaction("t") as tx:
                await tx.describe("@", "kept")
            gc.collect()

        for backend in ("asyncio", "trio"):
            anyio.run(main, backend=backend)
        kept = sys.modules[[n for n in sys.modules if n.startswith("pyjj_extension")][0]].KEPT
        print([wc.description.strip() for _ctx, wc, _w in kept])
        kept.clear()
        gc.collect()
        print("unraisable:", seen)
    """)
    done = subprocess.run([sys.executable, "-c", script], cwd=root, capture_output=True,
                          text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == ["['kept', 'kept']", "unraisable: []"]


async def test_a_failed_fetch_frees_its_transaction_on_its_thread(repo) -> None:
    with pytest.raises(pyjj.JjError):
        await repo.fetch("nosuch")
    gc.collect()


async def test_undo_and_redo(repo) -> None:
    async with repo.transaction("retitle") as tx:
        await tx.describe("@-", "changed")
    await repo.undo()
    assert (await repo["@-"]).subject == "wire them up"
    await repo.redo()
    assert (await repo["@-"]).subject == "changed"


async def test_a_block_leaves_the_event_loop_free(repo, root) -> None:
    for i in range(500):
        (root / f"file{i}.txt").write_text("x" * 200)
    beats: list[float] = []

    async def heartbeat() -> None:
        for _ in range(15):
            beats.append(time.monotonic())
            await anyio.sleep(0.01)

    async def block() -> None:
        async with repo.transaction("snapshot and retitle") as tx:
            await tx.describe("@", "many files")

    async with anyio.create_task_group() as tg:
        tg.start_soon(heartbeat)
        tg.start_soon(block)
    gaps = [b - a for a, b in zip(beats, beats[1:], strict=False)]
    assert max(gaps) < 0.2, f"the event loop was blocked for {max(gaps):.2f}s"


# ---- parity with the sync layer ---------------------------------------------

def _public(cls: type) -> set[str]:
    return {name for name in dir(cls) if not name.startswith("_")}


# What the sync class has and the async one does not, and why.
_LEDGER = [
    (pyjj.Repo, pyjj.AsyncRepo, {}),
    (pyjj.Transaction, pyjj.AsyncTransaction, {
        "raw": "unsendable: reach it through run()",
    }),
    (pyjj.Commit, pyjj.AsyncCommit, {}),
    (pyjj.Revset, pyjj.AsyncRevset, {
        "bind": "an AsyncRevset is always bound to the view that made it",
    }),
    (pyjj.Tree, pyjj.AsyncTree, {
        "keys": "paths()", "items": "read each path", "values": "read each path",
    }),
]


_IDS = [pair[0].__name__ for pair in _LEDGER]


@pytest.mark.parametrize(("sync", "aio", "excluded"), _LEDGER, ids=_IDS)
def test_every_sync_name_has_an_async_counterpart(sync, aio, excluded) -> None:
    assert _public(sync) - _public(aio) == set(excluded)


def _parameters(member: object) -> list[tuple[str, object, object]] | None:
    if not callable(member) or isinstance(member, type):
        return None
    return [(p.name, p.kind, p.default) for p in inspect.signature(member).parameters.values()]


@pytest.mark.parametrize(("sync", "aio", "excluded"), _LEDGER, ids=_IDS)
def test_async_methods_take_the_sync_arguments(sync, aio, excluded) -> None:
    for name in _public(sync) - set(excluded):
        theirs = _parameters(getattr(sync, name))
        if theirs is not None:
            assert _parameters(getattr(aio, name)) == theirs, name


@pytest.mark.parametrize(("sync", "aio", "excluded"), _LEDGER, ids=_IDS)
def test_async_members_carry_the_sync_docs(sync, aio, excluded) -> None:
    for name in _public(sync) - set(excluded):
        if inspect.getattr_static(sync, name).__doc__:
            assert inspect.getattr_static(aio, name).__doc__, name
