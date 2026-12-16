"""`pyjj workspace forget` run from inside the workspace it forgets.

The parity harness always passes `-R` for the primary workspace, so it
cannot run a command from a second workspace's own directory. These
drive the CLI as a subprocess instead, as test_undo_cli.py does.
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
        return subprocess.run([sys.executable, "-m", "pyjj_cli", *args],
                              cwd=cwd, env=env, capture_output=True, text=True)

    assert run("git", "init", ".").returncode == 0
    (root / "base.txt").write_text("base\n")
    assert run("describe", "-m", "base").returncode == 0
    assert run("workspace", "add", "second").returncode == 0
    run.root = root
    run.second = root / "second"
    return run


def test_forget_with_no_name_forgets_the_current_workspace(run):
    assert run("workspace", "forget", cwd=run.second).returncode == 0
    listed = run("workspace", "list").stdout
    assert "second" not in listed
    assert "default" in listed


def test_status_in_a_forgotten_workspace_says_no_working_copy(run):
    assert run("workspace", "forget", "second").returncode == 0
    shown = run("status", cwd=run.second)
    assert shown.returncode == 0, shown.stderr
    assert "No working copy." in shown.stdout
    assert "Traceback" not in shown.stderr


def test_a_command_needing_at_in_a_forgotten_workspace_is_one_error(run):
    assert run("workspace", "forget", "second").returncode == 0
    shown = run("new", cwd=run.second)
    assert shown.returncode != 0
    assert "Traceback" not in shown.stderr
