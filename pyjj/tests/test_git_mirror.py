"""`pyjj.mirrors`: a push to a remote also reaches its mirrors."""

from __future__ import annotations

import json
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest
from helpers import pinned_env, run_pyjj

import pyjj
from pyjj.mirror import redact

if TYPE_CHECKING:
    from pathlib import Path


class Lab:
    """A repository with a remote `origin` and a bare `mirror` beside it."""

    def __init__(self, base: Path) -> None:
        self.base = base
        (base / "home").mkdir()
        self.env = pinned_env(base / "home", GIT_CONFIG_NOSYSTEM="1")
        self.origin, self.mirror = base / "origin.git", base / "mirror.git"
        for bare in (self.origin, self.mirror):
            self.git(base, "init", "-q", "--bare", "-b", "main", str(bare))
        self.root = self.client("work")
        self.commit(self.root, "one")
        self.ok("bookmark", "create", "main", "-r", "@-")
        self.ok("config", "set", "--repo", "pyjj.mirrors.origin", str(self.mirror))

    def client(self, name: str) -> Path:
        root = self.base / name
        root.mkdir()
        self.ok("git", "init", at=root)
        self.ok("git", "remote", "add", "origin", str(self.origin), at=root)
        return root

    def git(self, cwd: Path, *args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=ci", "-c", "user.email=ci@example.com", *args],
            cwd=cwd, env=self.env, check=True, capture_output=True, text=True).stdout

    def run(self, *args: str, at: Path | None = None) -> subprocess.CompletedProcess[str]:
        return run_pyjj(*args, cwd=at or self.root, env=self.env)

    def ok(self, *args: str, at: Path | None = None) -> str:
        done = self.run(*args, at=at)
        assert done.returncode == 0, done.stderr
        return done.stdout + done.stderr

    def commit(self, root: Path, text: str) -> None:
        (root / "f").write_text(f"{text}\n")
        self.ok("commit", "-m", text, at=root)

    def advance(self, text: str) -> None:
        self.commit(self.root, text)
        self.ok("bookmark", "set", "main", "-r", "@-")

    def refs(self, bare: Path) -> dict[str, str]:
        out = self.git(bare, "for-each-ref", "--format=%(refname) %(objectname)")
        return dict(line.split() for line in out.splitlines())

    def ci_commit(self, branch: str, start: str) -> str:
        """What the mirror's own CI does: commit and push to it."""
        oid = self.git(self.mirror, "commit-tree", f"{start}^{{tree}}", "-p", start,
                       "-m", "by CI").strip()
        self.git(self.mirror, "update-ref", f"refs/heads/{branch}", oid)
        return oid

    def assert_same(self) -> None:
        assert self.refs(self.mirror) == self.refs(self.origin) != {}


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    return Lab(tmp_path)


def test_a_push_reaches_the_mirror(lab: Lab) -> None:
    said = lab.ok("git", "push", "-b", "main")
    lab.assert_same()
    assert f"Moved 1 ref on {lab.mirror}" in said
    lab.advance("two")
    lab.ok("git", "push", "--remote", "origin", "-b", "main")
    lab.assert_same()


def test_the_repository_does_not_see_the_mirror(lab: Lab) -> None:
    lab.ok("git", "push", "-b", "main")
    lab.git(lab.origin, "branch", "theirs", "main")
    lab.ok("git", "fetch")
    before = lab.ok("bookmark", "list", "-a")
    operations = lab.ok("op", "log", "--no-graph", "-T", "{{ id }}\n")
    lab.ok("git", "mirror")
    lab.assert_same()
    assert lab.ok("bookmark", "list", "-a") == before
    assert lab.ok("op", "log", "--no-graph", "-T", "{{ id }}\n") == operations
    assert "mirror" not in before


def test_a_new_mirror_gets_everything_the_remote_holds(lab: Lab) -> None:
    """Also what others pushed, which this repository never fetched."""
    lab.ok("config", "unset", "--repo", "pyjj.mirrors.origin")
    assert "Mirroring" not in lab.ok("git", "push", "-b", "main")
    lab.git(lab.origin, "branch", "theirs", "main")
    lab.git(lab.origin, "tag", "-a", "v1", "-m", "v1", "main")
    lab.git(lab.origin, "tag", "light", "main")
    unseen = lab.git(lab.origin, "commit-tree", "main^{tree}", "-p", "main",
                     "-m", "unseen").strip()
    lab.git(lab.origin, "update-ref", "refs/heads/unseen", unseen)
    assert lab.refs(lab.mirror) == {}
    lab.ok("config", "set", "--repo", "pyjj.mirrors.origin", str(lab.mirror))
    planned = lab.ok("git", "mirror", "--dry-run")
    assert "Would move 5 refs" in planned
    assert "refs/heads/unseen [add to" in planned
    assert lab.refs(lab.mirror) == {}
    lab.ok("git", "mirror")
    lab.assert_same()
    assert len(lab.refs(lab.mirror)) == 5
    assert "Already up to date" in lab.ok("git", "mirror")


def test_a_mirror_that_was_down_catches_up(lab: Lab) -> None:
    lab.ok("git", "push", "-b", "main")
    away = lab.mirror.rename(lab.base / "away")
    lab.advance("two")
    said = lab.ok("git", "push", "-b", "main")
    assert f"Warning: Could not mirror to {lab.mirror}" in said
    assert "main@origin" not in lab.ok("bookmark", "list", "-a")
    assert lab.run("git", "mirror").returncode == 1
    away.rename(lab.mirror)
    assert lab.refs(lab.mirror) != lab.refs(lab.origin)
    assert "Nothing changed" in lab.ok("git", "push", "-b", "main")
    lab.assert_same()


def test_rewrites_and_deletions_follow(lab: Lab) -> None:
    lab.ok("bookmark", "create", "topic", "-r", "@")
    lab.ok("describe", "-m", "topic")
    lab.ok("git", "push", "-b", "main", "-b", "topic")
    lab.ok("describe", "topic", "-m", "topic, reworded")
    lab.ok("git", "push", "-b", "topic")
    lab.assert_same()
    lab.ok("bookmark", "rename", "topic", "topic/two")
    lab.ok("git", "push", "--deleted")
    lab.ok("git", "push", "-b", "topic/two")
    lab.assert_same()
    assert "refs/heads/topic" not in lab.refs(lab.mirror)


def test_a_name_that_becomes_a_directory(lab: Lab) -> None:
    """`topic` goes and `topic/two` comes in one sync."""
    lab.ok("git", "push", "-b", "main")
    lab.git(lab.origin, "branch", "topic", "main")
    lab.ok("git", "mirror")
    lab.git(lab.origin, "branch", "-D", "topic")
    lab.git(lab.origin, "branch", "topic/two", "main")
    lab.ok("git", "mirror")
    lab.assert_same()
    lab.git(lab.origin, "branch", "-D", "topic/two")
    lab.git(lab.origin, "branch", "topic", "main")
    lab.ok("git", "mirror")
    lab.assert_same()


def test_what_ci_makes_on_the_mirror_stays(lab: Lab) -> None:
    lab.ok("git", "push", "-b", "main")
    lab.git(lab.origin, "branch", "job", "main")
    lab.ok("git", "mirror")
    new = lab.ci_commit("only-here", "main")
    moved = lab.ci_commit("job", "main")
    lab.advance("two")
    said = lab.ok("git", "push", "-b", "main")
    held = lab.refs(lab.mirror)
    assert held["refs/heads/main"] == lab.refs(lab.origin)["refs/heads/main"]
    assert held["refs/heads/only-here"] == new
    assert held["refs/heads/job"] == moved
    assert "left alone" in said
    assert "refs/heads/job" in said
    # Gone from the remote, but not at the commit this repository mirrored.
    lab.git(lab.origin, "branch", "-D", "job")
    lab.ok("git", "mirror")
    assert lab.refs(lab.mirror)["refs/heads/job"] == moved


def test_force_overwrites_what_moved_on_the_mirror(lab: Lab) -> None:
    lab.ok("git", "push", "-b", "main")
    only = lab.ci_commit("only-here", "main")
    lab.ci_commit("main", "main")
    lab.ok("git", "mirror")
    assert lab.refs(lab.mirror)["refs/heads/main"] != lab.refs(lab.origin)["refs/heads/main"]
    lab.ok("git", "mirror", "--force")
    assert lab.refs(lab.mirror) == {**lab.refs(lab.origin), "refs/heads/only-here": only}


def test_a_stale_clone_moves_nothing_back(lab: Lab) -> None:
    lab.ok("git", "push", "-b", "main")
    other = lab.client("other")
    lab.ok("config", "set", "--repo", "pyjj.mirrors.origin", str(lab.mirror), at=other)
    lab.ok("git", "fetch", at=other)
    lab.advance("two")
    lab.ok("git", "push", "-b", "main")
    lab.assert_same()
    said = lab.ok("git", "mirror", at=other)
    assert "left alone" not in said
    lab.assert_same()


def test_a_second_clone_moves_what_the_first_mirrored(lab: Lab) -> None:
    """It has no record of its own, but `before` is what the remote held."""
    lab.ok("bookmark", "create", "topic", "-r", "@")
    lab.ok("describe", "-m", "topic")
    lab.ok("git", "push", "-b", "main", "-b", "topic")
    other = lab.client("other")
    lab.ok("config", "set", "--repo", "pyjj.mirrors.origin", str(lab.mirror), at=other)
    lab.ok("git", "fetch", at=other)
    lab.ok("bookmark", "track", "topic", "--remote=origin", at=other)
    lab.ok("describe", "topic", "-m", "reworded elsewhere", at=other)
    assert "left alone" not in lab.ok("git", "push", "-b", "topic", at=other)
    lab.assert_same()


def test_what_the_remote_rejects_does_not_reach_the_mirror(lab: Lab) -> None:
    lab.ok("git", "push", "-b", "main")
    held = lab.refs(lab.mirror)
    hook = lab.origin / "hooks" / "pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    lab.advance("two")
    assert lab.run("git", "push", "-b", "main").returncode == 1
    lab.ok("git", "mirror")
    assert lab.refs(lab.mirror) == held


def test_what_the_mirror_rejects_is_reported(lab: Lab) -> None:
    hook = lab.mirror / "hooks" / "pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    said = lab.ok("git", "push", "-b", "main")
    assert f"Warning: {lab.mirror} rejected:" in said
    assert "pre-receive hook declined" in said
    assert lab.run("git", "mirror").returncode == 1
    hook.unlink()
    lab.ok("git", "mirror")
    lab.assert_same()


def test_several_mirrors_fail_on_their_own(lab: Lab) -> None:
    missing = lab.base / "missing.git"
    lab.ok("config", "set", "--repo", "pyjj.mirrors.origin",
           json.dumps([str(missing), str(lab.mirror)]))
    said = lab.ok("git", "push", "-b", "main")
    assert f"Could not mirror to {missing}" in said
    lab.assert_same()


@pytest.mark.parametrize("by_name", [True, False])
def test_a_mirror_that_is_a_remote_is_refused_before_the_push(lab: Lab, by_name: bool) -> None:
    lab.ok("git", "remote", "add", "copy", str(lab.mirror))
    if by_name:
        lab.ok("config", "set", "--repo", "pyjj.mirrors.origin", "copy")
    done = lab.run("git", "push", "--remote", "origin", "-b", "main")
    assert done.returncode == 1
    assert "names the Git remote copy" in done.stderr
    assert "pyjj git remote remove copy" in done.stderr
    assert lab.refs(lab.origin) == {}


def test_a_dry_run_push_sends_nothing(lab: Lab) -> None:
    said = lab.ok("git", "push", "-b", "main", "--dry-run")
    assert f"Would then mirror origin to {lab.mirror}" in said
    assert lab.refs(lab.origin) == lab.refs(lab.mirror) == {}


def test_syncs_at_the_same_time_wait_for_each_other(lab: Lab) -> None:
    lab.ok("config", "unset", "--repo", "pyjj.mirrors.origin")
    lab.ok("git", "push", "-b", "main")
    for number in range(20):
        lab.git(lab.origin, "branch", f"b{number}", "main")
    lab.ok("config", "set", "--repo", "pyjj.mirrors.origin", str(lab.mirror))
    running = [subprocess.Popen([sys.executable, "-m", "pyjj_cli", "git", "mirror"],
                                cwd=lab.root, env=lab.env, stderr=subprocess.PIPE, text=True)
               for _ in range(4)]
    said = [child.communicate()[1] for child in running]
    assert [child.returncode for child in running] == [0] * 4, said
    lab.assert_same()


def test_a_workspace_without_colocation(lab: Lab) -> None:
    lab.ok("git", "push", "-b", "main")
    side = lab.base / "side"
    lab.ok("workspace", "add", "--no-colocate", str(side))
    lab.git(lab.origin, "branch", "theirs", "main")
    lab.ok("git", "mirror", at=side)
    lab.assert_same()


def test_without_a_mirror_the_command_says_how(lab: Lab) -> None:
    lab.ok("config", "unset", "--repo", "pyjj.mirrors.origin")
    done = lab.run("git", "mirror")
    assert done.returncode == 1
    assert "pyjj config set --repo pyjj.mirrors.origin URL" in done.stderr
    lab.ok("config", "set", "--repo", "pyjj.mirrors.origin", str(lab.mirror))
    assert lab.run("git", "mirror", "--remote", "nosuch").returncode == 1


def test_a_remote_cannot_mirror_itself(lab: Lab) -> None:
    lab.ok("config", "set", "--repo", "pyjj.mirrors.origin", str(lab.origin))
    done = lab.run("git", "mirror")
    assert done.returncode == 1
    assert "names the Git remote origin" in done.stderr


def test_json_names_each_mirror(lab: Lab) -> None:
    pushed = json.loads(lab.run("--format", "json", "git", "push", "-b", "main").stdout)
    (row,) = pushed["mirrors"]
    target = lab.refs(lab.origin)["refs/heads/main"]
    assert row["url"] == str(lab.mirror)
    assert row["updates"] == [{"ref": "refs/heads/main", "before": None, "after": target}]
    assert row["error"] is None


def test_repo_push_and_mirror(lab: Lab, monkeypatch: pytest.MonkeyPatch,
                              caplog: pytest.LogCaptureFixture) -> None:
    for name, value in lab.env.items():
        monkeypatch.setenv(name, value)
    repo = pyjj.open(lab.root)
    (done,) = repo.push("main").mirrored
    assert done.ok
    assert [update.ref for update in done.updates] == ["refs/heads/main"]
    lab.assert_same()
    lab.git(lab.origin, "branch", "theirs", "main")
    (planned,) = repo.mirror(dry_run=True)
    assert [update.ref for update in planned.updates] == ["refs/heads/theirs"]
    assert repo.mirror()[0].ok
    lab.assert_same()
    lab.mirror.rename(lab.base / "away")
    (failed,) = repo.push("main").mirrored
    assert not failed.ok
    assert "could not mirror origin" in caplog.text


@pytest.mark.parametrize(("url", "shown"), [
    ("https://oauth2:glpat-x@host/a.git", "https://***@host/a.git"),
    ("fatal: https://glpat-x@host/a.git not found", "fatal: https://***@host/a.git not found"),
    ("git@host:a/b.git", "git@host:a/b.git"),
    ("ssh://git@host/a.git", "ssh://git@host/a.git"),
])
def test_credentials_are_not_printed(url: str, shown: str) -> None:
    assert redact(url) == shown
