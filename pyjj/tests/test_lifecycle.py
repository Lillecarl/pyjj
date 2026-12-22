"""`pyjj.lifecycle`: a script leaves a repository as a command does.

The command line and `pyjj.session` run the same steps around a write.
What the command line prints for them is the parity suite's to check;
these check what the steps do for a caller without one.
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

import pyjj

if TYPE_CHECKING:
    from pyjj.session import Repo


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repo:
    """A colocated repository with one described commit under `@`."""
    home = tmp_path / "config"
    home.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    monkeypatch.setenv("JJ_USER", "tester")
    monkeypatch.setenv("JJ_EMAIL", "tester@example.com")
    root = tmp_path / "repo"
    pyjj.init(root)
    opened = pyjj.session.open(str(root))
    (root / "a.txt").write_text("a\n")
    with opened.atomic("start") as tx:
        tx.commit(message="first")
    return opened


def _git(repo: Repo, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo.root, capture_output=True,
                          text=True, check=True)
    return done.stdout.strip()


def test_a_block_sees_the_branch_git_made(repo: Repo) -> None:
    """Without the import the block cannot name the branch, and its own
    export then refuses to move it."""
    _git(repo, "branch", "from-git")
    with repo.atomic("use it") as tx:
        tx.describe("from-git", message="renamed")
    assert repo.resolve("from-git").description.strip() == "renamed"
    assert _git(repo, "rev-parse", "from-git") == repo.resolve("from-git").id.hex()


def test_a_block_that_changes_nothing_writes_no_operation(repo: Repo) -> None:
    before = repo.snapshot().operation_id
    with repo.atomic("nothing") as tx:
        pass
    assert repo.reload().operation_id == before
    assert not tx.rolled_back


def test_the_working_copy_stays_mutable(repo: Repo, caplog: pytest.LogCaptureFixture) -> None:
    """A tag on `@` makes it immutable; the write puts a new `@` on it."""
    tagged = repo.resolve("@").id
    with caplog.at_level(logging.WARNING, logger="pyjj"), repo.atomic("tag") as tx:
        tx.transaction.set_tag("v1", tagged)
    assert repo.resolve("@-").id == tagged
    assert "became immutable" in caplog.text


def test_an_export_git_refuses_is_logged(repo: Repo, caplog: pytest.LogCaptureFixture) -> None:
    """Git cannot hold `a` and `a/b`, and the caller must hear of it."""
    with caplog.at_level(logging.WARNING, logger="pyjj"), repo.atomic("bookmarks") as tx:
        tx.bookmark("a", "@-")
        tx.bookmark("a/b", "@-")
    assert "failed to export a" in caplog.text


def test_settings_at_a_directory_without_a_workspace(tmp_path: Path) -> None:
    with pytest.raises(pyjj.WorkspaceLoadError):
        pyjj.lifecycle.settings_at(str(tmp_path))


def test_the_workspace_around_a_directory(repo: Repo, tmp_path: Path) -> None:
    deep = Path(repo.root) / "sub" / "deep"
    deep.mkdir(parents=True)
    assert pyjj.lifecycle.workspace_dir(str(deep)) == str(Path(repo.root).resolve())
    assert pyjj.lifecycle.workspace_dir(str(tmp_path)) == str(tmp_path.resolve())
