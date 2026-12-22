"""`pyjj.read-only`: a workspace that mirrors a revision and that nobody
writes from. Only `Repo.move_workspace`, from another workspace, moves it."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import pyjj

CLI = [sys.executable, "-m", "pyjj_cli"]


def _pyjj(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([*CLI, "--no-pager", *args], cwd=root, env=os.environ.copy(),
                          capture_output=True, text=True, check=False)


@pytest.fixture
def mirror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The default workspace, read-only, with `@` on `main`."""
    home = tmp_path / "config"
    home.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    monkeypatch.setenv("JJ_USER", "tester")
    monkeypatch.setenv("JJ_EMAIL", "tester@example.com")
    root = tmp_path / "mirror"
    repo = pyjj.init(root)
    (root / "a.txt").write_text("a\n")
    repo.snapshot()
    with repo.transaction("start") as tx:
        tx.commit("first")
        tx.bookmarks["main"] = "@-"
    done = _pyjj(root, "config", "set", "--workspace", "pyjj.read-only", "true")
    assert done.returncode == 0, done.stderr
    return root


@pytest.fixture
def lane(mirror: Path, tmp_path: Path) -> pyjj.Repo:
    """A workspace beside it, where work happens."""
    return pyjj.open(mirror).add_workspace(tmp_path / "lane", revisions="main")


def _operation(root: Path) -> str:
    return pyjj.open(root, snapshot=False).operation.id


@pytest.mark.parametrize("argv", [
    ["describe", "-m", "x"],
    ["new"],
    ["bookmark", "set", "other", "-r", "@-"],
    ["undo"],
    ["op", "abandon", "@-"],
    ["sparse", "set", "--add", "b"],
    ["workspace", "rename", "other"],
    ["workspace", "forget"],
    ["workspace", "clean"],
    ["git", "colocation", "disable"],
], ids=" ".join)
def test_a_write_is_refused(mirror: Path, argv: list[str]) -> None:
    before = _operation(mirror)
    done = _pyjj(mirror, *argv)
    assert done.returncode == 1, done.stderr
    assert "This workspace is read-only" in done.stderr
    assert "pyjj workspace add" in done.stderr
    assert "Traceback" not in done.stderr
    assert _operation(mirror) == before


def test_a_read_records_nothing_and_warns(mirror: Path) -> None:
    before = _operation(mirror)
    clean = _pyjj(mirror, "status")
    assert (clean.returncode, clean.stderr) == (0, "")
    (mirror / "a.txt").write_text("edited\n")
    dirty = _pyjj(mirror, "log")
    assert dirty.returncode == 0
    assert "has changes on disk that are not in @" in dirty.stderr
    assert _operation(mirror) == before


def test_the_setting_can_be_lifted_for_one_command(mirror: Path) -> None:
    done = _pyjj(mirror, "--config", "pyjj.read-only=false", "describe", "-m", "x")
    assert done.returncode == 0, done.stderr


def test_a_script_is_refused_too(mirror: Path) -> None:
    repo = pyjj.open(mirror)
    with pytest.raises(pyjj.lifecycle.ReadOnlyWorkspace), repo.transaction("no") as tx:
        tx.describe("@", "no")
    with pytest.raises(pyjj.lifecycle.ReadOnlyWorkspace):
        repo.set_sparse_patterns(["b"])


def test_another_workspace_writes(lane: pyjj.Repo) -> None:
    """The setting belongs to one workspace, not to the repository."""
    with lane.transaction("work") as tx:
        tx.describe("@", "work")
    assert lane.working_copy.subject == "work"


def _land(lane: pyjj.Repo) -> None:
    (Path(lane.root) / "b.txt").write_text("b\n")
    lane.snapshot()
    with lane.transaction("land") as tx:
        tx.commit("second")
        tx.bookmarks["main"] = "@-"


def test_move_workspace_checks_the_files_out(mirror: Path, lane: pyjj.Repo) -> None:
    _land(lane)
    lane.move_workspace("default", "main")
    assert (mirror / "b.txt").read_text() == "b\n"
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=mirror, capture_output=True,
                          text=True, check=True).stdout.strip()
    assert head == lane["main"].id
    seen = pyjj.open(mirror)
    assert seen.freshness() == "fresh"
    assert seen["@-"].id == lane["main"].id


def test_moving_to_the_same_revision_writes_nothing(lane: pyjj.Repo) -> None:
    _land(lane)
    lane.move_workspace("default", "main")
    before = lane.operation.id
    lane.move_workspace("default", "main")
    assert lane.operation.id == before


def test_move_workspace_keeps_changes_on_disk(mirror: Path, lane: pyjj.Repo) -> None:
    _land(lane)
    (mirror / "a.txt").write_text("edited\n")
    before = lane.operation.id
    with pytest.raises(pyjj.workspaces.MoveRefused, match="changes on disk"):
        lane.move_workspace("default", "main")
    assert (mirror / "a.txt").read_text() == "edited\n"
    assert lane.reload().operation.id == before


def test_update_stale_follows_only_without_changes(mirror: Path, lane: pyjj.Repo) -> None:
    with lane.transaction("rewrite under the mirror", allow_immutable=True) as tx:
        tx.abandon("main")
    (mirror / "c.txt").write_text("mine\n")
    refused = _pyjj(mirror, "workspace", "update-stale")
    assert refused.returncode == 1
    assert "read-only" in refused.stderr
    (mirror / "c.txt").unlink()
    done = _pyjj(mirror, "workspace", "update-stale")
    assert done.returncode == 0, done.stderr
    assert not (mirror / "a.txt").exists()
