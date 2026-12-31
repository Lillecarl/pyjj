"""`workspace list` shows how far behind trunk, how old and whose each
workspace is (#112)."""

from __future__ import annotations

import json
import os
import subprocess
from typing import TYPE_CHECKING

import pytest
from helpers import pinned_env, run_pyjj

from pyjj import workspace_owner

if TYPE_CHECKING:
    from pathlib import Path

SESSION = "11111111-2222-3333-4444-555555555555"


class Lab:
    def __init__(self, base: Path) -> None:
        self.base, self.root, self.side = base, base / "main", base / "side"
        self.claude = base / "claude"
        (self.claude / "sessions").mkdir(parents=True)
        (base / "home").mkdir()
        self.root.mkdir()
        self.env = pinned_env(base / "home", CLAUDE_CONFIG_DIR=str(self.claude))
        for name in ("PYJJ_OWNER", "CLAUDE_CODE_SESSION_ID"):
            self.env.pop(name, None)
        self.ok("git", "init")
        self.commit("one")
        self.ok("bookmark", "create", "main", "-r", "@-")

    def ok(self, *args: str, at: Path | None = None, **env: str) -> str:
        done = run_pyjj(*args, cwd=at or self.root, env={**self.env, **env})
        assert done.returncode == 0, done.stderr
        return done.stdout

    def commit(self, text: str) -> None:
        (self.root / "f").write_text(f"{text}\n")
        self.ok("commit", "-m", text)

    def publish(self) -> None:
        bare = self.base / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
        self.ok("git", "remote", "add", "origin", str(bare))
        self.ok("git", "push", "-b", "main")

    def row(self, name: str) -> str:
        (line,) = [line for line in self.ok("workspace", "list").splitlines()
                   if line.startswith(name)]
        return line

    def session(self, name: str, pid: int) -> None:
        (self.claude / "sessions" / f"{pid}.json").write_text(
            json.dumps({"pid": pid, "sessionId": SESSION, "name": name}))


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    return Lab(tmp_path)


def test_a_repository_without_a_trunk_lists_as_jj_does(lab: Lab) -> None:
    lab.ok("workspace", "add", "--name", "side", str(lab.side), PYJJ_OWNER="fp4")
    assert "[" not in lab.ok("workspace", "list")


def test_a_row_says_how_far_behind_trunk_it_is(lab: Lab) -> None:
    lab.publish()
    lab.ok("workspace", "add", "--name", "side", str(lab.side), "-r", "main")
    assert "behind" not in lab.row("side")
    lab.commit("two")
    lab.commit("three")
    lab.ok("bookmark", "set", "main", "-r", "@-")
    lab.ok("git", "push", "-b", "main")
    lab.ok("config", "set", "--repo", 'revset-aliases."trunk()"', "main@origin")
    assert "[2 behind main, changed " in lab.row("side")
    assert "behind" not in lab.row("default")


def test_the_session_that_adds_a_workspace_owns_it(lab: Lab) -> None:
    lab.publish()
    lab.session("fp4", os.getpid())
    lab.ok("workspace", "add", "--name", "side", str(lab.side), CLAUDE_CODE_SESSION_ID=SESSION)
    assert lab.row("side").endswith(", owner fp4]")
    assert "owner" not in lab.row("default")
    lab.session("fp4-renamed", os.getpid())
    assert lab.row("side").endswith(", owner fp4-renamed]")


def test_an_owner_that_ended_keeps_its_name(lab: Lab) -> None:
    lab.publish()
    lab.session("fp4", os.getpid())
    lab.ok("workspace", "add", "--name", "side", str(lab.side), CLAUDE_CODE_SESSION_ID=SESSION)
    (lab.claude / "sessions" / f"{os.getpid()}.json").unlink()
    assert lab.row("side").endswith(", owner fp4 (ended)]")


def test_the_last_writer_is_the_owner(lab: Lab) -> None:
    lab.publish()
    lab.ok("workspace", "add", "--name", "side", str(lab.side), PYJJ_OWNER="first")
    lab.ok("describe", "-m", "mine now", at=lab.side, PYJJ_OWNER="second")
    assert lab.row("side").endswith(", owner second]")
    lab.ok("log", at=lab.side, PYJJ_OWNER="reader")
    lab.ok("describe", "-m", "a person did this", at=lab.side)
    assert lab.row("side").endswith(", owner second]")


def test_the_record_is_not_in_the_repository(lab: Lab) -> None:
    lab.ok("workspace", "add", "--name", "side", str(lab.side), PYJJ_OWNER="fp4")
    assert (lab.side / ".jj" / workspace_owner.OWNER_FILE).exists()
    assert workspace_owner.OWNER_FILE not in lab.ok("status", at=lab.side)
    assert subprocess.run(["git", "status", "--short"], cwd=lab.side, check=True,
                          capture_output=True, text=True).stdout == ""


def test_a_record_that_cannot_be_written_fails_nothing(lab: Lab) -> None:
    (lab.root / ".jj" / workspace_owner.OWNER_FILE).mkdir()
    lab.ok("describe", "-m", "still works", PYJJ_OWNER="fp4")
    assert [p.name for p in (lab.root / ".jj").glob("pyjj-owner*")] == [workspace_owner.OWNER_FILE]


def test_a_broken_record_is_no_owner(tmp_path: Path) -> None:
    (tmp_path / ".jj").mkdir()
    record = tmp_path / ".jj" / workspace_owner.OWNER_FILE
    for text in ("", "[1]", '{"name": 3}'):
        record.write_text(text)
        assert workspace_owner.read(tmp_path) is None


def test_json_and_templates_have_the_same_facts(lab: Lab) -> None:
    lab.publish()
    lab.ok("workspace", "add", "--name", "side", str(lab.side), PYJJ_OWNER="fp4")
    rows = json.loads(lab.ok("--format", "json", "workspace", "list"))["workspaces"]
    side = next(row for row in rows if row["name"] == "side")
    assert side["behind"] == 0
    assert side["owner"] == {"name": "fp4", "session": None, "running": None}
    assert side["changed"]
    assert lab.ok("workspace", "list", "-T",
                  "{{ name }} {{ behind }} {{ owner.name if owner else '-' }}\n"
                  ).split("\n")[1] == "side 0 fp4"
