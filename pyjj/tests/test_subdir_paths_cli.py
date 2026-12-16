"""Paths read from a subdirectory of the workspace (#51).

jj reads a relative path from its current directory, in a path
argument and in a revset's `files()` alike. The parity harness always
runs at the workspace root, where both readings agree, so these drive
the CLI as a subprocess from `src/`.
"""

import os
import subprocess
import sys

import pytest


@pytest.fixture
def run(tmp_path_factory):
    home = tmp_path_factory.mktemp("home")
    (home / ".config").mkdir(parents=True)
    env = {**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
           "JJ_USER": "tester", "JJ_EMAIL": "tester@example.com", "NO_COLOR": "1"}
    root = tmp_path_factory.mktemp("repo")

    def run(*args, cwd=root):
        result = subprocess.run([sys.executable, "-m", "pyjj_cli", *args],
                                cwd=cwd, env=env, capture_output=True, text=True)
        assert "Traceback" not in result.stderr, result.stderr
        return result

    assert run("git", "init", ".").returncode == 0
    (root / "top.txt").write_text("top\n")
    assert run("commit", "-m", "top").returncode == 0
    (root / "src").mkdir()
    (root / "src" / "main.rs").write_text("fn main() {}\n")
    assert run("commit", "-m", "main").returncode == 0
    run.root = root
    run.src = root / "src"
    return run


def _subjects(run, revset: str) -> list[str]:
    shown = run("log", "--no-graph", "-r", revset, "-T", "{{ subject }}\n", cwd=run.src)
    assert shown.returncode == 0, shown.stderr
    return shown.stdout.split()


@pytest.mark.parametrize("revset", ['files("main.rs")', 'files(glob:"*.rs")', 'files(".")'])
def test_files_in_a_revset_reads_from_the_cwd(run, revset):
    assert _subjects(run, revset) == ["main"]


def test_files_in_a_revset_reaches_the_parent_directory(run):
    assert _subjects(run, 'files("../top.txt")') == ["top"]


def test_file_list_prints_paths_from_the_cwd(run):
    shown = run("file", "list", "-r", "@-", cwd=run.src)
    # Repo-path order, as jj sorts: src/main.rs before top.txt.
    assert shown.stdout.splitlines() == ["main.rs", "../top.txt"]
    shown = run("file", "list", "-r", "@-", ".", cwd=run.src)
    assert shown.stdout.splitlines() == ["main.rs"]


def test_file_search_prints_paths_from_the_cwd(run):
    shown = run("file", "search", "-r", "@-", "--pattern", "fn", cwd=run.src)
    assert shown.stdout.splitlines() == ["main.rs:fn main() {}"]
