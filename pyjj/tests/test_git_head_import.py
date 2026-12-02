"""A colocated repository whose git HEAD moved outside jj: the next
command imports the new HEAD before it snapshots, as jj's
`import_git_head` does, instead of failing to update HEAD later."""

import os
import subprocess
import sys

import pytest

JJ_ENV = dict(JJ_USER="tester", JJ_EMAIL="tester@example.com", NO_COLOR="1")


@pytest.fixture
def repo(tmp_path):
    home = tmp_path / "home"
    (home / "jj").mkdir(parents=True)
    root = tmp_path / "repo"
    root.mkdir()
    env = {**os.environ, **JJ_ENV, "XDG_CONFIG_HOME": str(home)}

    class Repo:
        path = root

        def run(self, *args, at=root):
            return subprocess.run(
                [sys.executable, "-m", "pyjj_cli", "-R", str(at), *args],
                capture_output=True, text=True, env=env, cwd=str(at),
            )

        def ok(self, *args):
            result = self.run(*args)
            assert result.returncode == 0, result.stderr
            return result

        def git(self, *args):
            return subprocess.run(["git", "-C", str(root), *args], check=True,
                                  capture_output=True, text=True, env=env).stdout.strip()

        def commit_id(self, rev):
            return self.ok("log", "-r", rev, "--no-graph", "-T", "{{ commit_id }}").stdout.strip()

    repo = Repo()
    repo.ok("git", "init")
    (root / "a.txt").write_text("one\n")
    repo.ok("commit", "-m", "one")
    (root / "a.txt").write_text("two\n")
    repo.ok("commit", "-m", "two")
    return repo


def test_a_moved_head_becomes_the_working_copy_parent(repo):
    one = repo.commit_id("@--")
    repo.git("checkout", "-q", "--detach", one)

    result = repo.ok("log", "-r", "@-", "--no-graph", "-T", "{{ commit_id }}")

    assert result.stdout.strip() == one
    assert "Reset the working copy parent to the new Git HEAD." in result.stderr
    assert (repo.path / "a.txt").read_text() == "one\n"


def test_new_succeeds_after_head_moved(repo):
    one = repo.commit_id("@--")
    two = repo.commit_id("@-")
    repo.git("checkout", "-q", "--detach", one)

    repo.ok("new", two)

    assert repo.commit_id("@-") == two
    assert repo.git("rev-parse", "HEAD") == two
    assert (repo.path / "a.txt").read_text() == "two\n"


def test_new_in_a_worktree_workspace_after_head_moved(repo, tmp_path):
    one = repo.commit_id("@--")
    two = repo.commit_id("@-")
    other = tmp_path / "other"
    repo.ok("workspace", "add", "-r", two, str(other))
    subprocess.run(["git", "-C", str(other), "checkout", "-q", "--detach", one], check=True)

    result = repo.run("new", two, at=other)

    assert result.returncode == 0, result.stderr
    head = subprocess.run(["git", "-C", str(other), "rev-parse", "HEAD"],
                          check=True, capture_output=True, text=True).stdout.strip()
    assert head == two


def test_an_unmoved_head_records_nothing(repo):
    before = repo.ok("op", "log", "--no-graph", "-T", "{{ id }}\n").stdout
    result = repo.ok("log", "-r", "@")
    after = repo.ok("op", "log", "--no-graph", "-T", "{{ id }}\n").stdout
    assert before == after
    assert "Git HEAD" not in result.stderr
