"""An editor that fails is reported in jj's words, naming which editor.

The editor helpers own the message, so a description editor started by
`squash` is not reported as a diff editor.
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
           "JJ_USER": "tester", "JJ_EMAIL": "tester@example.com", "NO_COLOR": "1",
           "JJ_EDITOR": "false"}
    env.pop("VISUAL", None)
    env.pop("EDITOR", None)
    root = tmp_path_factory.mktemp("repo")

    def run(*args):
        return subprocess.run([sys.executable, "-m", "pyjj_cli", *args],
                              cwd=root, env=env, capture_output=True, text=True)

    assert run("git", "init", ".").returncode == 0
    (root / "a.txt").write_text("a\n")
    assert run("describe", "-m", "parent").returncode == 0
    assert run("new", "-m", "child").returncode == 0
    (root / "b.txt").write_text("b\n")
    assert run("status").returncode == 0
    return run


def test_a_failing_description_editor_is_named_as_one(run):
    # Moving everything empties the described source, so jj asks for
    # the combined description.
    shown = run("squash")
    assert shown.returncode == 1, shown.stderr
    assert "Error: Failed to edit description" in shown.stderr
    assert "Caused by: Editor 'false' exited with exit status: 1" in shown.stderr
    assert "Hint: Edited description is left in" in shown.stderr
    assert "diff editor" not in shown.stderr


def test_a_failing_diff_editor_is_named_as_one(run):
    shown = run("diffedit", "--tool", "false")
    assert shown.returncode == 1, shown.stderr
    assert "Error: Failed to edit diff" in shown.stderr
    assert "Caused by: Tool exited with exit status: 1" in shown.stderr
