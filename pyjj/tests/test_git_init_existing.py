"""`git init` in a directory that already holds a git repo, where jj
backs the new repo with it rather than refusing."""

import os
import subprocess
import sys

import pytest

JJ_ENV = dict(JJ_USER="tester", JJ_EMAIL="tester@example.com", NO_COLOR="1")


@pytest.fixture
def clone(tmp_path):
    home = tmp_path / "home"
    (home / "jj").mkdir(parents=True)
    env = {**os.environ, **JJ_ENV, "XDG_CONFIG_HOME": str(home),
           "GIT_AUTHOR_NAME": "A", "GIT_AUTHOR_EMAIL": "a@b.c",
           "GIT_COMMITTER_NAME": "A", "GIT_COMMITTER_EMAIL": "a@b.c"}
    seed = tmp_path / "seed"
    subprocess.run(["git", "init", "-q", "-b", "main", str(seed)], check=True)
    (seed / "f.txt").write_text("f\n")
    subprocess.run(["git", "-C", str(seed), "add", "f.txt"], check=True, env=env)
    subprocess.run(["git", "-C", str(seed), "-c", "commit.gpgsign=false", "commit", "-q", "-m", "seed"],
                   check=True, env=env)
    root = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(seed), str(root)], check=True, env=env)

    def run(*args, at=root):
        return subprocess.run([sys.executable, "-m", "pyjj_cli", *args],
                              capture_output=True, text=True, env=env, cwd=str(at))

    return root, run


def test_colocate_sets_trunk_from_origin_head(clone):
    root, run = clone
    result = run("git", "init", "--colocate")
    assert result.returncode == 0, result.stderr
    assert "Setting the revset alias `trunk()` to `main@origin`." in result.stderr
    got = run("config", "get", 'revset-aliases."trunk()"')
    assert got.stdout.strip() == "main@origin", got.stderr
    parent = run("log", "-r", "@-", "--no-graph", "-T", "{{ bookmarks }}")
    assert "main" in parent.stdout


def test_no_colocate_refuses_with_jj_words(clone):
    root, run = clone
    result = run("git", "init", "--no-colocate")
    assert result.returncode == 1
    assert "existing Git repo in this directory" in result.stderr
    assert "jj git init --colocate" in result.stderr
    assert not (root / ".jj").exists()
