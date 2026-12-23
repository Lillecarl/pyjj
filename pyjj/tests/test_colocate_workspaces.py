"""`pyjj.colocate-workspaces`: whether a new workspace gets a Git worktree
by default, whatever the workspace it is added from is."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import pyjj
from pyjj import workspaces

CLI = [sys.executable, "-m", "pyjj_cli"]


def _pyjj(root: Path, *args: str) -> str:
    done = subprocess.run([*CLI, "--no-pager", *args], cwd=root, env=os.environ.copy(),
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    return done.stderr


@pytest.fixture(autouse=True)
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "config"
    home.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    monkeypatch.setenv("JJ_USER", "tester")
    monkeypatch.setenv("JJ_EMAIL", "tester@example.com")


@pytest.mark.parametrize(("base", "key", "git_colocate", "flags", "expected"), [
    (False, None, None, [], False),
    (False, "true", None, [], True),
    (False, "true", "false", [], True),
    (False, "true", None, ["--no-colocate"], False),
    (True, None, None, [], True),
    (True, None, "false", [], False),
    (True, "false", None, [], False),
    (True, "false", None, ["--colocate"], True),
])
def test_the_key_sets_the_default(tmp_path: Path, base: bool, key: str | None,
                                  git_colocate: str | None, flags: list[str],
                                  expected: bool) -> None:
    root = tmp_path / "base"
    pyjj.init(root, colocate=base)
    if key is not None:
        _pyjj(root, "config", "set", "--user", "pyjj.colocate-workspaces", key)
    if git_colocate is not None:
        _pyjj(root, "config", "set", "--user", "git.colocate", git_colocate)
    said = _pyjj(root, "workspace", "add", *flags, "../lane")
    assert ("Created Git worktree" in said) is expected
    assert pyjj.open(tmp_path / "lane").colocated is expected
    assert pyjj.open(root).colocated is base


def test_a_worktree_of_a_non_colocated_repository_works(tmp_path: Path) -> None:
    root = tmp_path / "base"
    repo = pyjj.init(root, colocate=False)
    _pyjj(root, "config", "set", "--repo", "pyjj.colocate-workspaces", "true")
    lane = pyjj.open(root).add_workspace(tmp_path / "lane")
    assert lane.colocated
    (lane.root / "a.txt").write_text("a\n")
    _pyjj(lane.root, "commit", "-m", "first")
    head = subprocess.run(["git", "log", "-1", "--format=%s"], cwd=lane.root,
                          capture_output=True, text=True, check=True)
    assert head.stdout == "first\n"
    _pyjj(root, "workspace", "remove", "lane")
    assert not lane.root.exists()
    assert not list((Path(repo.workspace.repo_path) / "store/git/worktrees").glob("*"))


class _Unbacked:
    """A repository Git does not back. The CLI cannot create one."""

    backend_name = "Simple"


def test_the_key_leaves_a_repository_without_git_alone(tmp_path: Path) -> None:
    root = tmp_path / "base"
    pyjj.init(root, colocate=False)
    _pyjj(root, "config", "set", "--repo", "pyjj.colocate-workspaces", "true")
    repo = pyjj.open(root)
    assert workspaces.should_colocate(repo.workspace, repo.raw, repo.settings, None)
    assert not workspaces.should_colocate(repo.workspace, _Unbacked(), repo.settings, None)
