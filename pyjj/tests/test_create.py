"""`pyjj.init` and `pyjj.clone`: new repositories, as `jj git init` and
`jj git clone` make them."""

from __future__ import annotations

import os
import subprocess

import pytest

import pyjj

GIT_ENV = {"GIT_AUTHOR_NAME": "A", "GIT_AUTHOR_EMAIL": "a@b.c",
           "GIT_COMMITTER_NAME": "A", "GIT_COMMITTER_EMAIL": "a@b.c"}


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "jj").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    monkeypatch.setenv("JJ_CONFIG", str(home / "jj" / "config.toml"))
    monkeypatch.setenv("JJ_USER", "t")
    monkeypatch.setenv("JJ_EMAIL", "t@e.c")
    monkeypatch.chdir(tmp_path)
    return home


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True,
                          env={**os.environ, **GIT_ENV}).stdout


@pytest.fixture
def source(tmp_path):
    """A Git repository on `main`, with a second branch `other`."""
    seed = tmp_path / "seed"
    git("init", "-q", "-b", "main", str(seed))
    (seed / "f.txt").write_text("f\n")
    git("-C", str(seed), "add", "f.txt")
    git("-C", str(seed), "-c", "commit.gpgsign=false", "commit", "-q", "-m", "seed")
    git("-C", str(seed), "branch", "other")
    return seed


def test_init_colocates_by_default(tmp_path) -> None:
    repo = pyjj.init(tmp_path / "new" / "repo")
    assert repo.root == tmp_path / "new" / "repo"
    assert (repo.root / ".git").is_dir()
    assert (repo.root / ".jj" / ".gitignore").read_text() == "/*\n"
    assert repo.working_copy.parents == (repo["root()"],)


def test_init_without_colocation_hides_git(tmp_path) -> None:
    repo = pyjj.init(tmp_path / "repo", colocate=False)
    assert not (repo.root / ".git").exists()


def test_init_refuses_a_git_repo_it_may_not_colocate_with(tmp_path, source) -> None:
    with pytest.raises(pyjj.CreateRefused) as refused:
        pyjj.init(source, colocate=False)
    assert refused.value.hint is not None
    assert not (source / ".jj").exists()
    with pytest.raises(ValueError, match="git_repo"):
        pyjj.init(tmp_path / "repo", git_repo=source, colocate=True)


def test_init_on_a_git_repo_imports_it_and_sets_trunk(tmp_path, source) -> None:
    checkout = tmp_path / "checkout"
    git("clone", "-q", str(source), str(checkout))
    repo = pyjj.init(tmp_path / "repo", git_repo=checkout)
    main = repo["main"]
    assert repo["main@origin"] == main
    assert repo.working_copy.parents == (main,)
    assert (repo.root / "f.txt").read_text() == "f\n"
    assert repo["trunk()"] == main


def test_clone_checks_out_the_default_branch(tmp_path, source, monkeypatch) -> None:
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    repo = pyjj.clone(f"{source}/.git")
    assert repo.root == tmp_path / "work" / "seed"
    main = repo["main@origin"]
    assert repo.working_copy.parents == (main,)
    assert repo["trunk()"] == main
    assert repo.bookmarks["main"].targets == (main,)


def test_clone_takes_only_the_named_branches(tmp_path, source) -> None:
    repo = pyjj.clone(str(source), tmp_path / "only", branches=["other"])
    assert repo.get("other@origin") is not None
    assert repo.get("main@origin") is None


def test_clone_refuses_a_directory_with_files(tmp_path, source) -> None:
    (tmp_path / "busy").mkdir()
    (tmp_path / "busy" / "x").write_text("")
    with pytest.raises(pyjj.CreateRefused, match="not an empty directory"):
        pyjj.clone(str(source), tmp_path / "busy")


async def test_clone_async_hands_back_an_async_repo(tmp_path, source) -> None:
    repo = await pyjj.clone_async(str(source), tmp_path / "c")
    assert isinstance(repo, pyjj.AsyncRepo)
    assert (tmp_path / "c" / ".git").is_dir()
