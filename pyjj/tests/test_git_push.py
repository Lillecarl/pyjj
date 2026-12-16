"""What `git push` reports, and where.

A push whose expected remote position is stale must say so and exit 1.
jj writes its whole push report to stderr; pyjj wrote the
`Changes to push` lines to stdout, after any error, so a command piped
through `tail` looked like a successful push.
"""

import os
import subprocess
import sys

import pytest

JJ_ENV = dict(JJ_USER="tester", JJ_EMAIL="tester@example.com", NO_COLOR="1")


@pytest.fixture
def clones(tmp_path):
    """Two clones of one bare remote, both with `main` tracked."""
    home = tmp_path / "home"
    (home / "jj").mkdir(parents=True)
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    env = os.environ.copy()
    env.update(JJ_ENV)
    env["XDG_CONFIG_HOME"] = str(home)

    def run(cwd, *args):
        return subprocess.run([sys.executable, "-m", "pyjj_cli", *args],
                              capture_output=True, text=True, env=env, cwd=str(cwd))

    def ok(cwd, *args):
        result = run(cwd, *args)
        assert result.returncode == 0, result.stderr
        return result

    seed = tmp_path / "seed"
    seed.mkdir()
    ok(seed, "git", "init")
    (seed / "f.txt").write_text("zero\n")
    ok(seed, "commit", "-m", "zero")
    ok(seed, "bookmark", "create", "main", "-r", "@-")
    ok(seed, "git", "remote", "add", "origin", str(bare))
    ok(seed, "git", "push", "--bookmark", "main")
    for name in ("a", "b"):
        ok(tmp_path, "git", "clone", str(bare), name)
        # The bare remote's HEAD is not `main`, so the clone tracks nothing.
        ok(tmp_path / name, "bookmark", "track", "main@origin")
        ok(tmp_path / name, "new", "main")
    run.ok = ok
    run.a, run.b = tmp_path / "a", tmp_path / "b"
    return run


def _advance(run, repo, text):
    (repo / "f.txt").write_text(text)
    run.ok(repo, "commit", "-m", text.strip())
    run.ok(repo, "bookmark", "set", "main", "-r", "@-")


def _id(run, repo, revision):
    return run.ok(repo, "log", "-r", revision, "--no-graph", "-T", "{{ commit_id }}").stdout


def test_a_push_records_the_new_remote_position(clones):
    _advance(clones, clones.a, "one\n")
    old = _id(clones, clones.a, "main@origin")
    result = clones.ok(clones.a, "git", "push", "--bookmark", "main")
    assert result.stdout == ""
    new = _id(clones, clones.a, "main")
    assert result.stderr == (
        "Changes to push to origin:\n"
        f"  bookmark: main [move forward from {old[:12]} to {new[:12]}]\n")
    assert new == _id(clones, clones.a, "main@origin")
    op = clones.ok(clones.a, "op", "log", "-n", "1", "--no-graph", "-T", "{{ subject }}\n")
    assert op.stdout == "push bookmark main to git remote origin\n"


def test_a_stale_push_is_refused_loudly(clones):
    """`b` still expects the remote at `zero` after `a` pushed `one`."""
    _advance(clones, clones.a, "one\n")
    clones.ok(clones.a, "git", "push", "--bookmark", "main")
    _advance(clones, clones.b, "two\n")
    ops_before = clones.ok(clones.b, "op", "log", "--no-graph", "-T", "{{ id }}\n").stdout

    old, new = _id(clones, clones.b, "main@origin"), _id(clones, clones.b, "main")
    result = clones(clones.b, "git", "push", "--bookmark", "main")
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == (
        "Changes to push to origin:\n"
        f"  bookmark: main [move forward from {old[:12]} to {new[:12]}]\n"
        "Warning: The following references unexpectedly moved on the remote:\n"
        "  refs/heads/main (reason: stale info)\n"
        "Hint: Try fetching from the remote, then make the bookmark point to "
        "where you want it to be, and push again.\n"
        "Error: Failed to push some bookmarks\n"
    )
    assert clones.ok(clones.b, "op", "log", "--no-graph", "-T", "{{ id }}\n").stdout == ops_before


def _summary(result):
    return result.stderr.splitlines()[1]


def test_a_push_names_the_direction_of_each_move(clones):
    """A sideways or backward move drops commits from the remote, so the
    summary says which it is, in jj's words (#56)."""
    a, ok = clones.a, clones.ok
    _advance(clones, a, "one\n")
    ok(a, "git", "push", "--bookmark", "main")

    one = _id(clones, a, "main")
    ok(a, "--allow-nonff", "bookmark", "set", "main", "--allow-backwards", "-r", "main-")
    zero = _id(clones, a, "main")
    result = ok(a, "git", "push", "--bookmark", "main")
    assert _summary(result) == f"  bookmark: main [move backward from {one[:12]} to {zero[:12]}]"

    ok(a, "new", "main")
    (a / "f.txt").write_text("side\n")
    ok(a, "commit", "-m", "side")
    _advance(clones, a, "side two\n")
    ok(a, "git", "push", "--bookmark", "main")
    ok(a, "new", "main-")
    (a / "f.txt").write_text("other\n")
    ok(a, "commit", "-m", "other")
    ok(a, "--allow-nonff", "bookmark", "set", "main", "--allow-backwards", "-r", "@-")
    before, after = _id(clones, a, "main@origin"), _id(clones, a, "main")
    result = ok(a, "git", "push", "--bookmark", "main")
    assert _summary(result) == f"  bookmark: main [move sideways from {before[:12]} to {after[:12]}]"

    ok(a, "bookmark", "create", "feat", "-r", "main")
    result = ok(a, "git", "push", "--bookmark", "feat")
    assert _summary(result) == f"  bookmark: feat [add to {after[:12]}]"

    ok(a, "bookmark", "delete", "feat")
    result = ok(a, "git", "push", "--deleted")
    assert _summary(result) == f"  bookmark: feat [delete from {after[:12]}]"
