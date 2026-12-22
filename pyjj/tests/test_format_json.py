"""`--format json`: one object on stdout, whatever the command."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import TYPE_CHECKING, Any, Final

import pytest

from pyjj_cli import report
from pyjj_cli.__main__ import build_parser
from pyjj_cli.cli.command_line import subcommands

if TYPE_CHECKING:
    import argparse
    from collections.abc import Iterator
    from pathlib import Path

#: Each read command: a command line, and the keys of its object.
READS: Final = {
    "bookmark list": ([], {"bookmarks"}),
    "config get": (["user.name"], {"value"}),
    "config list": (["user.name"], {"values"}),
    "config path": (["--user"], {"path"}),
    "diff": ([], {"files", "diff"}),
    "evolog": ([], {"commits"}),
    "file annotate": (["a.txt"], {"lines"}),
    "file list": ([], {"files"}),
    "file search": (["--pattern", "one"], {"matches"}),
    "git colocation status": ([], {"workspace", "colocated", "git_head"}),
    "git remote list": ([], {"remotes"}),
    "git root": ([], {"path"}),
    "interdiff": (["--from", "@-", "--to", "@"], {"descriptions", "files", "diff"}),
    "log": ([], {"commits"}),
    "operation diff": ([], {"operation"}),
    "operation log": ([], {"operations"}),
    "operation show": ([], {"operation"}),
    "root": ([], {"path"}),
    "show": ([], {"commits"}),
    "sparse list": ([], {"patterns"}),
    "status": ([], {"workspace", "working_copy", "parents", "files", "untracked", "conflicts",
                    "conflicted_bookmarks"}),
    "tag list": ([], {"tags"}),
    "templates get": (["mine"], {"value"}),
    "templates list": ([], {"values"}),
    "util backend name": ([], {"backend"}),
    "version": ([], {"version", "revision", "bindings", "python"}),
    "workspace list": ([], {"workspaces"}),
    "workspace root": ([], {"path"}),
}

#: Commands that answer with the operation they wrote, or an empty object
#: when they write a file or a setting instead.
WRITES: Final = frozenset({
    "abandon", "absorb", "arrange", "bookmark advance", "bookmark create", "bookmark delete",
    "bookmark forget", "bookmark move", "bookmark rename", "bookmark set", "bookmark track",
    "bookmark untrack", "commit", "config edit", "config gc", "config set", "config unset",
    "converge", "describe", "diffedit", "duplicate", "edit", "file chmod", "file delete",
    "file edit", "file track", "file untrack", "fix", "gerrit", "git clone",
    "git colocation disable", "git colocation enable", "git export", "git fetch", "git import",
    "git init", "git pull", "git push", "git remote add", "git remote remove",
    "git remote rename", "git remote set-url", "hunk commit", "hunk split", "hunk squash",
    "metaedit", "new", "next", "operation abandon", "operation integrate", "operation restore",
    "operation revert", "parallelize", "prev", "rebase", "redo", "resolve", "restore", "revert",
    "sign", "simplify-parents", "sparse edit", "sparse reset", "sparse set", "split", "squash",
    "tag delete", "tag set", "tag track", "tag untrack", "templates edit", "undo", "unsign",
    "util gc", "util install-man-pages", "util snapshot", "workspace add", "workspace forget",
    "workspace remove", "workspace rename", "workspace update-stale",
})

#: Commands whose own text is the answer, under `text`.
TEXT: Final = {
    "bisect run": "the search's progress, and the revisions it names",
    "file show": "the file's content",
    "help": "a manual",
    "run": "what the command it runs printed",
    "skill path": "one path, for a person setting up an agent",
    "templates set": "a confirmation",
    "templates unset": "a confirmation",
    "util completion": "a shell script",
    "util config-schema": "the schema, which is JSON itself",
    "util diff": "a diff of two files outside any repository",
    "util exec": "what the command it runs printed",
    "util markdown-help": "a manual",
    "workflow": "what the user's workflow printed",
}

#: Commands with a `--format` of their own.
OWN: Final = frozenset({"graph plan", "graph apply", "hunk list", "hunk schema", "workspace clean"})


def commands(parser: argparse.ArgumentParser, path: tuple[str, ...] = ()) -> Iterator[str]:
    below = subcommands(parser)
    if below is None:
        yield " ".join(path)
        return
    # A command is listed under its aliases too, its own name first.
    names = {id(sub): name for name, sub in reversed(below.items())}
    for name in names.values():
        yield from commands(below[name], (*path, name))


def test_every_command_is_accounted_for() -> None:
    found = {name for name in commands(build_parser()) if not name.startswith("debug ")}
    ledger = [set(READS), WRITES, set(TEXT), OWN, report.NO_REPORT.keys()]
    assert found == set().union(*ledger)
    assert sum(map(len, ledger)) == len(found), "a command is in two lists"


class Cli:
    def __init__(self, root: Path, home: Path) -> None:
        self.root = root
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("JJ_")},
            "HOME": str(home), "XDG_CONFIG_HOME": str(home / "config"),
            "JJ_USER": "Test User", "JJ_EMAIL": "test@example.com",
        }

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-m", "pyjj_cli", *args], cwd=self.root,
                              env=self.env, capture_output=True, text=True, check=False)

    def ok(self, *args: str) -> str:
        done = self.run(*args)
        assert done.returncode == 0, done.stderr
        return done.stdout

    def json(self, *args: str) -> dict[str, Any]:
        return json.loads(self.ok("--format", "json", *args))


@pytest.fixture
def cli(tmp_path: Path) -> Cli:
    root, home = tmp_path / "repo", tmp_path / "home"
    root.mkdir()
    home.mkdir()
    cli = Cli(root, home)
    cli.ok("git", "init")
    (root / "a.txt").write_text("one\n")
    cli.ok("commit", "-m", "first\n\nbody")
    cli.ok("bookmark", "create", "main", "-r", "@-")
    (root / "a.txt").write_text("one\ntwo\n")
    cli.ok("describe", "-m", "second")
    return cli


@pytest.mark.parametrize("command", READS)
def test_a_read_command_prints_its_records(cli: Cli, command: str) -> None:
    if command == "templates get":
        cli.ok("templates", "set", "mine", "{{ change_id }}")
    args, keys = READS[command]
    assert set(cli.json(*command.split(), *args)) == keys


def test_a_log_record_has_the_names_a_template_has(cli: Cli) -> None:
    first = cli.json("log", "-r", "@-")["commits"][0]
    assert first["description"] == "first\n\nbody\n"
    assert first["bookmarks"] == ["main"]
    names = ("commit_id", "change_id", "subject", "author_email")
    template = "\n".join(f"{{{{ {name} }}}}" for name in names)
    assert cli.ok("log", "-r", "@-", "--no-graph", "-T", template).split("\n")[:4] == [
        first[name] for name in names]


def test_a_diff_flag_adds_the_diff(cli: Cli) -> None:
    assert "diff" not in cli.json("log", "-r", "@")["commits"][0]
    listed = cli.json("log", "-r", "@", "--summary")["commits"][0]
    assert listed["files"] == [{"path": "a.txt", "status": "modified", "source_path": None}]
    assert "diff" not in listed
    assert "+two" in cli.json("log", "-r", "@", "-p")["commits"][0]["diff"]
    assert set(cli.json("diff", "--stat")) == {"files"}


def test_a_write_reports_what_changed(cli: Cli) -> None:
    before_op = cli.json("operation", "log", "-n", "1")["operations"][0]["id"]
    before = cli.json("log", "-r", "main")["commits"][0]
    wrote = cli.json("describe", "main", "-m", "renamed")["operation"]
    after = cli.json("log", "-r", "main")["commits"][0]
    assert wrote["before_op"] == before_op
    assert wrote["id"] == cli.json("operation", "log", "-n", "1")["operations"][0]["id"]
    changes = {change["change_id"]: change for change in wrote["changes"]}
    assert changes[before["change_id"]] == {
        "change_id": before["change_id"],
        "before": [before["commit_id"]], "after": [after["commit_id"]]}
    assert len(changes) == 2, "the working copy was rebased"
    assert wrote["bookmarks"] == [
        {"name": "main", "before": [before["commit_id"]], "after": [after["commit_id"]]}]

    assert cli.json("abandon", "@")["operation"]["changes"]
    cli.json("operation", "restore", before_op)
    assert cli.json("log", "-r", "main")["commits"][0]["commit_id"] == before["commit_id"]


def test_a_write_that_changes_nothing_says_so(cli: Cli) -> None:
    assert cli.json("rebase", "-r", "@", "-d", "@-") == {"operation": None}


def test_a_dry_run_reports_what_it_would_write(cli: Cli) -> None:
    change = cli.json("log", "-r", "@")["commits"][0]["change_id"]
    assert cli.json("rebase", "-r", "@", "-d", "root()", "--dry-run") == {
        "would_write": [change], "would_abandon": [], "would_conflict": [change]}


def test_a_workspace_can_be_added_and_removed(cli: Cli) -> None:
    added = cli.json("workspace", "add", "../second")
    assert added["workspace"] == {
        "name": "second", "root": str(cli.root.parent / "second")}
    assert [ref["name"] for ref in added["operation"]["working_copies"]] == ["second"]
    rows = cli.json("workspace", "list")["workspaces"]
    assert [(row["name"], row["is_current"]) for row in rows] == [
        ("default", True), ("second", False)]
    removed = cli.json("workspace", "remove", "second")["operation"]
    assert [ref["after"] for ref in removed["working_copies"]] == [[]]


def test_a_push_and_a_deleted_bookmark_are_listed(cli: Cli, tmp_path: Path) -> None:
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True, env=cli.env)
    cli.ok("git", "remote", "add", "origin", str(remote))
    pushed = cli.json("git", "push", "-b", "main", "--dry-run")["updates"]
    assert [(u["remote"], u["name"], u["before"]) for u in pushed] == [("origin", "main", None)]
    cli.ok("git", "push", "-b", "main")
    row, = cli.json("bookmark", "list")["bookmarks"]
    assert row["conflict"] is False
    assert row["unpushed"] is False
    cli.ok("bookmark", "delete", "main", "--allow-nonff")
    row, = cli.json("bookmark", "list")["bookmarks"]
    assert row["target_ids"] == []
    assert "commit_id" not in row


def test_a_conflict_is_listed(cli: Cli) -> None:
    cli.ok("rebase", "-r", "@", "-d", "root()")
    assert cli.json("status")["conflicts"] == [{"path": "a.txt", "sides": 2}]
    assert cli.json("resolve", "--list") == {"conflicts": [{"path": "a.txt", "sides": 2}]}


def test_text_and_a_child_s_output_stay_inside_the_object(cli: Cli) -> None:
    assert cli.json("file", "show", "a.txt") == {"text": "one\ntwo\n"}
    assert cli.json("util", "exec", "--", "echo", "hi") == {"text": "hi\n"}


def test_undecodable_content_is_still_json(cli: Cli) -> None:
    (cli.root / "raw").write_bytes(b"caf\xe9\n")
    assert cli.json("file", "show", "raw") == {"text": "caf\ufffd\n"}


def test_a_command_s_own_format_follows_the_global_one(cli: Cli) -> None:
    assert isinstance(cli.json("workspace", "clean"), dict)
    assert json.loads(cli.ok("--format", "json", "hunk", "list"))
    # Behind the command it is the command's own, with its own choices.
    assert "a.txt" in cli.ok("hunk", "list", "--format", "text")


def test_an_error_prints_no_object(cli: Cli) -> None:
    done = cli.run("--format", "json", "log", "-r", "nothing")
    assert (done.returncode, done.stdout) == (1, "")
    assert "nothing" in done.stderr


@pytest.mark.parametrize("args", [
    ["log", "-T", "{{ change_id }}"], ["log", "--dot"], ["mcp"], ["python", "-c", "1"]])
def test_what_cannot_be_an_object_is_refused(cli: Cli, args: list[str]) -> None:
    done = cli.run("--format", "json", *args)
    assert (done.returncode, done.stdout) == (2, "")
    assert "--format json" in done.stderr


def test_an_unknown_format_is_refused(cli: Cli) -> None:
    done = cli.run("--format", "yaml", "log")
    assert done.returncode == 2
    assert "[possible values: text, json]" in done.stderr
