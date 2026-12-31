"""`pyjj.git-push-hooks`: `pyjj git push` runs the repository's git
pre-push hook, which jj skips (it pushes with --no-verify)."""

import subprocess

import pytest
from helpers import pinned_env, run_pyjj


HOOK = """#!/bin/sh
printf '%s %s\\n' "$1" "$2" > "$HOOK_LOG"
cat >> "$HOOK_LOG"
pwd >> "$HOOK_LOG"
exit "${HOOK_EXIT:-0}"
"""


@pytest.fixture
def repo(tmp_path):
    home = tmp_path / "home"
    (home / "jj").mkdir(parents=True)
    root = tmp_path / "repo"
    root.mkdir()
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    log = tmp_path / "hook.log"
    env = pinned_env(home, HOOK_LOG=str(log))

    class Repo:
        path = root
        hook_log = log

        def run(self, *args, extra_env=None):
            return run_pyjj("-R", str(root), *args, env={**env, **(extra_env or {})}, cwd=root)

        def ok(self, *args):
            result = self.run(*args)
            assert result.returncode == 0, result.stderr
            return result

        def hook(self, directory):
            directory.mkdir(parents=True, exist_ok=True)
            hook = directory / "pre-push"
            hook.write_text(HOOK)
            hook.chmod(0o755)

        def remote_main(self):
            done = subprocess.run(["git", "--git-dir", str(bare), "rev-parse", "--verify", "-q", "refs/heads/main"],
                                  capture_output=True, text=True)
            return done.stdout.strip() or None

        def commit_id(self, rev):
            return self.ok("log", "-r", rev, "--no-graph", "-T", "{{ commit_id }}").stdout.strip()

    repo = Repo()
    repo.ok("git", "init")
    repo.ok("git", "remote", "add", "origin", str(bare))
    (root / "a.txt").write_text("a\n")
    repo.ok("commit", "-m", "one")
    repo.ok("bookmark", "set", "main", "-r", "@-")
    repo.bare = str(bare)
    return repo


def test_the_hook_does_not_run_unless_enabled(repo):
    repo.hook(repo.path / ".git" / "hooks")
    repo.ok("git", "push", "--bookmark", "main")
    assert not repo.hook_log.exists()
    assert repo.remote_main() == repo.commit_id("main")


def test_the_hook_gets_git_arguments_and_stdin(repo):
    repo.hook(repo.path / ".git" / "hooks")
    repo.ok("config", "set", "--repo", "pyjj.git-push-hooks", "true")
    repo.ok("git", "push", "--bookmark", "main")
    main = repo.commit_id("main")
    assert repo.hook_log.read_text().splitlines() == [
        f"origin {repo.bare}",
        f"refs/heads/main {main} refs/heads/main {'0' * len(main)}",
        str(repo.path),
    ]
    assert repo.remote_main() == main


def test_a_failing_hook_refuses_the_push_and_writes_nothing(repo):
    repo.hook(repo.path / ".git" / "hooks")
    repo.ok("config", "set", "--repo", "pyjj.git-push-hooks", "true")
    ops = repo.ok("op", "log", "--no-graph", "-T", "{{ id }}\n").stdout
    result = repo.run("git", "push", "--bookmark", "main", extra_env={"HOOK_EXIT": "1"})
    assert result.returncode == 1
    assert "The git pre-push hook refused the push (exit 1)." in result.stderr
    assert repo.remote_main() is None
    assert repo.ok("op", "log", "--no-graph", "-T", "{{ id }}\n").stdout == ops


def test_dry_run_runs_the_hook(repo):
    repo.hook(repo.path / ".git" / "hooks")
    repo.ok("config", "set", "--repo", "pyjj.git-push-hooks", "true")
    result = repo.run("git", "push", "--bookmark", "main", "--dry-run", extra_env={"HOOK_EXIT": "1"})
    assert result.returncode == 1
    assert repo.hook_log.exists()


def test_core_hooks_path_is_honoured(repo):
    repo.hook(repo.path / "hooks")
    subprocess.run(["git", "-C", str(repo.path), "config", "core.hooksPath", "hooks"], check=True)
    repo.ok("config", "set", "--repo", "pyjj.git-push-hooks", "true")
    result = repo.run("git", "push", "--bookmark", "main", extra_env={"HOOK_EXIT": "1"})
    assert result.returncode == 1
    assert repo.remote_main() is None


def test_a_deleted_bookmark_reaches_the_hook_as_a_delete(repo):
    repo.ok("git", "push", "--bookmark", "main")
    repo.hook(repo.path / ".git" / "hooks")
    repo.ok("config", "set", "--repo", "pyjj.git-push-hooks", "true")
    main = repo.commit_id("main")
    repo.ok("--allow-nonff", "bookmark", "delete", "main")
    result = repo.run("--allow-nonff", "git", "push", "--bookmark", "main", extra_env={"HOOK_EXIT": "1"})
    assert result.returncode == 1, result.stderr
    assert repo.hook_log.read_text().splitlines()[1] == f"(delete) {'0' * len(main)} refs/heads/main {main}"
    assert repo.remote_main() == main


def test_a_workspace_without_colocation_finds_the_git_directory(repo, tmp_path):
    """Its own store is the colocated one, so Git is in neither the
    workspace nor `.jj/repo/store/git`."""
    repo.hook(repo.path / ".git" / "hooks")
    repo.ok("config", "set", "--repo", "pyjj.git-push-hooks", "true")
    side = tmp_path / "side"
    repo.ok("workspace", "add", "--no-colocate", str(side))
    assert repo.ok("-R", str(side), "git", "root").stdout.strip() == str(repo.path / ".git")
    repo.ok("-R", str(side), "git", "push", "--bookmark", "main")
    assert repo.hook_log.exists()
