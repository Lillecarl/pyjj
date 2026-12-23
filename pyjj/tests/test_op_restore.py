"""`op restore` / `op show` accept a unique operation-id prefix.

jj resolves short ids everywhere an operation is named; pyjj's binding
takes full hex only, so the CLI matches a prefix against the reachable
log itself. Found by a blind CTF solver: `op show <12-char>` failed
with "operation not found".
"""


from helpers import pinned_env, run_pyjj


def _run(root, *args, home):
    return run_pyjj("-R", str(root), *args, env=pinned_env(home))


def _init(root, home):
    result = run_pyjj("git", "init", env=pinned_env(home), cwd=root)
    assert result.returncode == 0, result.stderr


def _op_ids(root, home):
    """Operation ids, newest first."""
    result = _run(root, "op", "log", "--no-graph", "-T", "{{ id }}",
                  home=home)
    assert result.returncode == 0, result.stderr
    return [line for line in result.stdout.splitlines() if line.strip()]


def _commits(root, home):
    result = _run(root, "log", "-r", "all() ~ root()", "--no-graph",
                  "-T", "{{ description }};", home=home)
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_restore_by_prefix_round_trips_state(tmp_path):
    root = tmp_path / "repo"
    home = tmp_path / "home"
    root.mkdir()
    home.mkdir()
    _init(root, home)
    (root / "a.txt").write_text("a\n")
    _run(root, "commit", "-m", "first", home=home)
    before = _op_ids(root, home)[0]
    (root / "b.txt").write_text("b\n")
    _run(root, "commit", "-m", "second", home=home)
    assert "second" in _commits(root, home)

    restored = _run(root, "op", "restore", before[:12], home=home)
    assert restored.returncode == 0, restored.stderr
    assert "second" not in _commits(root, home)


def test_show_by_prefix_names_the_operation(tmp_path):
    root = tmp_path / "repo"
    home = tmp_path / "home"
    root.mkdir()
    home.mkdir()
    _init(root, home)
    (root / "a.txt").write_text("a\n")
    _run(root, "commit", "-m", "first", home=home)
    head = _op_ids(root, home)[0]

    shown = _run(root, "op", "show", head[:12], home=home)
    assert shown.returncode == 0, shown.stderr


def test_an_unknown_operation_is_refused(tmp_path):
    root = tmp_path / "repo"
    home = tmp_path / "home"
    root.mkdir()
    home.mkdir()
    _init(root, home)

    # All zeros would be a prefix of the root operation, which jj restores.
    result = _run(root, "op", "restore", "f" * 64, home=home)
    assert result.returncode == 1


def _other_workspace_writes(tmp_path):
    """A repo whose `other` workspace committed after the returned
    operation."""
    root, home, other = tmp_path / "repo", tmp_path / "home", tmp_path / "other"
    root.mkdir()
    home.mkdir()
    _init(root, home)
    assert _run(root, "workspace", "add", str(other), home=home).returncode == 0
    # The first command in it records its own checkout.
    assert _run(other, "status", home=home).returncode == 0
    before = _op_ids(root, home)[0]
    (other / "b.txt").write_text("b\n")
    assert _run(other, "commit", "-m", "theirs", home=home).returncode == 0
    return root, home, before


def test_taking_back_another_workspaces_operations_is_refused(tmp_path):
    root, home, before = _other_workspace_writes(tmp_path)
    ops = _op_ids(root, home)
    result = _run(root, "op", "restore", before, home=home)
    assert result.returncode == 1
    assert (f"Refusing to restore operation {before[:12]} because it would take back "
            "2 operations of other workspaces: other (2)") in result.stderr
    assert "`pyjj op revert`" in result.stderr
    assert _op_ids(root, home) == ops

    allowed = _run(root, "op", "restore", before, "--allow-cross-workspace", home=home)
    assert allowed.returncode == 0, allowed.stderr
    assert "theirs" not in _commits(root, home)


def test_the_workspace_that_wrote_them_may_restore(tmp_path):
    _root, home, before = _other_workspace_writes(tmp_path)
    result = _run(tmp_path / "other", "op", "restore", before, home=home)
    assert result.returncode == 0, result.stderr


def test_restoring_only_the_remote_side_takes_nothing_back(tmp_path):
    root, home, before = _other_workspace_writes(tmp_path)
    result = _run(root, "op", "restore", "--what", "remote-tracking", before, home=home)
    assert result.returncode == 0, result.stderr
    assert "theirs" in _commits(root, home)


def test_a_script_is_refused_too(tmp_path):
    root, home, before = _other_workspace_writes(tmp_path)
    script = f"""
try:
    repo.restore_operation({before!r})
except pyjj.CrossWorkspaceError as e:
    print("refused")
repo.restore_operation({before!r}, allow_cross_workspace=True)
print("restored")
"""
    result = _run(root, "python", "-c", script, home=home)
    assert result.stdout == "refused\nrestored\n", result.stderr
