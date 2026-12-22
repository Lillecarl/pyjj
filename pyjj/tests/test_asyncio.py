"""Tests for pyjj's async surface.

`ReadonlyRepo`, `Commit` and `Workspace` get `anyio.to_thread` siblings
with genuine GIL release (defined in `pyjj_bindings._async`); `Transaction`
intentionally has no async API at all (see `pyjj-bindings/python/pyjj_bindings/_async.py`'s
docstring for why). Tests are plain `async def` -- `anyio_mode = "auto"`
in `pyproject.toml` runs them via anyio's own pytest plugin, no
`pytest-asyncio` dependency and no manual `asyncio.run()` per test.
"""

import subprocess
from pathlib import Path

import anyio
import pytest
from pyjj_bindings._async import SYNC_ONLY

import pyjj


@pytest.fixture
def bare_remote(tmp_path_factory):
    """A minimal bare git repo with one commit on its default branch --
    just enough for `clone_git`/`clone_git_async` to have something to
    fetch. Same no-network approach as test_git_clone.py's fixture.
    """
    remote_dir = tmp_path_factory.mktemp("remote") / "remote.git"
    subprocess.run(
        ["git", "init", "--bare", "-b", "main", str(remote_dir)], check=True, capture_output=True
    )
    seed_dir = tmp_path_factory.mktemp("seed")
    subprocess.run(["git", "init", "-b", "main", str(seed_dir)], check=True, capture_output=True)
    (seed_dir / "README.md").write_text("hello\n")
    subprocess.run(
        ["git", "-c", "user.email=a@b.c", "-c", "user.name=A", "add", "README.md"],
        cwd=seed_dir,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-c", "user.email=a@b.c", "-c", "user.name=A", "commit", "-m", "seed"],
        cwd=seed_dir,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "push", str(remote_dir), "main"], cwd=seed_dir, check=True, capture_output=True
    )
    return remote_dir


def test_transaction_has_no_async_methods(repo, settings):
    tx = repo.start_transaction(settings)
    assert not hasattr(tx, "commit_async")
    assert not hasattr(tx, "rebase_descendants_async")


def test_commit_builder_has_no_async_methods(repo, settings, wc_commit):
    tx = repo.start_transaction(settings)
    builder = tx.new_commit(settings, [wc_commit.id])
    assert not hasattr(builder, "write_async")


async def test_readonly_repo_async_methods_match_sync(repo, settings, wc_commit):
    commit = await repo.get_commit_async(wc_commit.id)
    assert commit.id == wc_commit.id

    commits = await repo.revset_async(settings, "@")
    assert commits == repo.revset(settings, "@")

    resolved = await repo.resolve_single_async(settings, "@")
    assert resolved.id == wc_commit.id

    ops = await repo.operation_log_async()
    assert ops == repo.operation_log()

    op = repo.operation
    loaded = await repo.resolve_operation_async(op.id)
    assert loaded.id == op.id

    at_op = await repo.load_at_operation_async(op)
    assert at_op.operation.id == op.id


async def test_commit_async_methods_match_sync(workspace, repo, settings, wc_commit):
    Path(workspace.workspace_root, "a.txt").write_text("hello\n")
    new_repo, _stats = workspace.snapshot(settings)
    new_wc = new_repo.resolve_single(settings, "@")

    assert await new_wc.is_empty_async(new_repo) == new_wc.is_empty(new_repo)
    assert await new_wc.is_discardable_async(new_repo) == new_wc.is_discardable(new_repo)

    entries = await wc_commit.diff_async(new_wc)
    assert [e.path for e in entries] == [e.path for e in wc_commit.diff(new_wc)]

    entries_copies = await wc_commit.diff_with_copies_async(new_wc)
    assert [e.path for e in entries_copies] == [
        e.path for e in wc_commit.diff_with_copies(new_wc)
    ]

    content = await new_wc.read_file_async("a.txt")
    assert content == b"hello\n"

    assert await new_wc.file_exists_async("a.txt") is True
    assert await new_wc.file_exists_async("nonexistent.txt") is False

    assert await new_wc.is_executable_async("a.txt") == new_wc.is_executable("a.txt")
    assert await new_wc.list_files_async() == new_wc.list_files()

    lines = await new_wc.annotate_async(new_repo, "a.txt")
    assert [(l.commit_id, l.line) for l in lines] == [
        (l.commit_id, l.line) for l in new_wc.annotate(new_repo, "a.txt")
    ]


async def test_workspace_snapshot_async_matches_sync(workspace, settings):
    Path(workspace.workspace_root, "b.txt").write_text("world\n")
    new_repo, stats = await workspace.snapshot_async(settings)
    assert stats.untracked_paths == 0
    wc = new_repo.resolve_single(settings, "@")
    assert wc.read_file("b.txt") == b"world\n"


async def test_workspace_check_out_and_update_stale_async(workspace, repo, settings, wc_commit):
    tx = repo.start_transaction(settings)
    builder = tx.new_commit(settings, [wc_commit.id])
    builder.set_description("child")
    child = builder.write(repo)
    tx.set_wc_commit("default", child.id)
    tx.rebase_descendants()
    new_repo = tx.commit("advance wc")

    stats = await workspace.check_out_async(new_repo, child)
    assert isinstance(stats, pyjj.raw.CheckoutStats)
    assert new_repo.resolve_single(settings, "@").id == child.id

    fresh = workspace.load_at_head()
    result = await workspace.update_stale_async(fresh)
    assert result is None  # already up to date


async def test_workspace_sparse_patterns_async(workspace, settings):
    Path(workspace.workspace_root, "dir").mkdir()
    Path(workspace.workspace_root, "dir", "b.txt").write_text("b\n")
    workspace.snapshot(settings)

    stats = await workspace.set_sparse_patterns_async(["dir"])
    assert isinstance(stats, pyjj.raw.CheckoutStats)
    assert workspace.sparse_patterns() == ["dir"]
    await workspace.set_sparse_patterns_async([""])
    assert workspace.sparse_patterns() == [""]


async def test_workspace_add_and_forget_and_rename_async(workspace, settings, tmp_path):
    second_dir = tmp_path.parent / (tmp_path.name + "-second")
    second_dir.mkdir()
    second_ws, second_repo, _checkout = await workspace.add_workspace_async(settings, str(second_dir))
    assert second_ws.workspace_name == second_dir.name
    assert second_dir.name in second_repo.view()

    forgotten_repo = await workspace.forget_workspaces_async(
        settings, [second_ws.workspace_name]
    )
    assert second_ws.workspace_name not in forgotten_repo.view()

    renamed_repo = await workspace.rename_workspace_async(settings, "renamed")
    assert workspace.workspace_name == "renamed"
    assert "renamed" in renamed_repo.view()


async def test_workspace_load_at_head_async(workspace):
    repo = await workspace.load_at_head_async()
    assert repo is not None


async def test_workspace_clone_git_async(bare_remote, settings, tmp_path):
    dest_dir = tmp_path / "clone"
    made = await pyjj.raw.Workspace.clone_git_async(settings, str(bare_remote), str(dest_dir))
    assert made.repo.git_remotes() == ["origin"]


async def test_workspace_async_concurrency_frees_event_loop(workspace, settings):
    """The whole point of Workspace's `_async` methods over calling the sync
    ones directly: the Rust side releases the GIL, so a slow snapshot
    shouldn't stall other coroutines. A tight heartbeat's max gap staying
    close to its sleep interval is the signal that actually happened.
    """
    import time

    for i in range(500):
        Path(workspace.workspace_root, f"file{i}.txt").write_text("x" * 200)

    heartbeats = []

    async def heartbeat():
        for _ in range(15):
            heartbeats.append(time.monotonic())
            await anyio.sleep(0.01)

    async with anyio.create_task_group() as tg:
        tg.start_soon(heartbeat)
        tg.start_soon(workspace.snapshot_async, settings)
    gaps = [b - a for a, b in zip(heartbeats, heartbeats[1:])]
    assert max(gaps) < 0.2, f"event loop was blocked: {max(gaps)}"


async def test_reading_the_workspace_during_a_snapshot_does_not_deadlock(workspace, settings):
    """A snapshot holds the workspace lock; a getter on the event loop
    thread holds the GIL. Neither may wait for the other."""
    Path(workspace.workspace_root, "f.txt").write_text("f\n")
    with anyio.fail_after(30):
        async with anyio.create_task_group() as tg:
            tg.start_soon(workspace.snapshot_async, settings)
            for _ in range(200):
                assert workspace.workspace_root
                await anyio.sleep(0)


def test_async_siblings_carry_their_own_names():
    assert pyjj.raw.ReadonlyRepo.revset_async.__name__ == "revset_async"
    assert pyjj.raw.Workspace.snapshot_async.__qualname__ == "Workspace.snapshot_async"


@pytest.mark.parametrize("cls", [pyjj.raw.ReadonlyRepo, pyjj.raw.Commit, pyjj.raw.Workspace],
                         ids=lambda cls: cls.__name__)
def test_what_has_no_sibling_is_named(cls):
    """A binding method is async too unless `SYNC_ONLY` says why not, and
    a name there that the class lost is stale."""
    methods = {name for name in vars(cls)
               if not name.startswith("_") and callable(getattr(cls, name))}
    alone = {name for name in methods
             if not name.endswith("_async") and f"{name}_async" not in methods}
    assert alone == set(SYNC_ONLY[cls.__name__])


async def test_a_workspace_is_made_and_loaded_off_the_loop(settings, tmp_path):
    (tmp_path / "repo").mkdir()
    made, repo = await pyjj.raw.Workspace.init_internal_git_async(settings, tmp_path / "repo")
    loaded = await pyjj.raw.Workspace.load_async(settings, tmp_path / "repo")
    assert loaded.workspace_root == made.workspace_root
    assert (await loaded.load_at_operation_async(repo.operation.id)).view() == repo.view()
