"""The repo config `git clone` writes: `trunk()` when the working branch
is the remote's default, and the fetch patterns `--branch`/`--tag`
narrow to. Each case runs real jj on the same source and compares."""

import os
import shutil
import subprocess
import sys

import pytest

JJ = os.environ.get("PYJJ_PARITY_JJ") or shutil.which("jj")

pytestmark = pytest.mark.skipif(JJ is None, reason="needs a jj binary to compare against")


@pytest.fixture
def source(tmp_path):
    env = {**os.environ, "GIT_AUTHOR_NAME": "A", "GIT_AUTHOR_EMAIL": "a@b.c",
           "GIT_COMMITTER_NAME": "A", "GIT_COMMITTER_EMAIL": "a@b.c"}
    seed = tmp_path / "seed"
    subprocess.run(["git", "init", "-q", "-b", "main", str(seed)], check=True)
    (seed / "f.txt").write_text("f\n")
    for args in (["add", "f.txt"], ["-c", "commit.gpgsign=false", "commit", "-q", "-m", "seed"],
                 ["branch", "other"]):
        subprocess.run(["git", "-C", str(seed), *args], check=True, env=env)
    return seed


def _presets(tmp_path, side, argv, source):
    home = tmp_path / f"home-{side}"
    (home / "jj").mkdir(parents=True)
    env = {**os.environ, "XDG_CONFIG_HOME": str(home), "JJ_CONFIG": str(home / "jj" / "config.toml"),
           "JJ_USER": "t", "JJ_EMAIL": "t@e.c", "NO_COLOR": "1"}
    dest = tmp_path / side
    cmd = [JJ] if side == "jj" else [sys.executable, "-m", "pyjj_cli"]
    done = subprocess.run([*cmd, "git", "clone", *argv, str(source), str(dest)],
                          capture_output=True, text=True, env=env, cwd=str(tmp_path))
    assert done.returncode == 0, done.stderr
    listed = subprocess.run([JJ, "-R", str(dest), "config", "list", "--repo"],
                            capture_output=True, text=True, env=env, check=True)
    return listed.stdout, done.stderr


@pytest.mark.parametrize("argv", [[], ["-b", "main"], ["-b", "other"], ["--tag", "v*"]],
                         ids=["default", "default-branch", "other-branch", "tag"])
def test_clone_presets_match_jj(tmp_path, source, argv):
    jj_repo_config, _ = _presets(tmp_path, "jj", argv, source)
    py_repo_config, py_err = _presets(tmp_path, "py", argv, source)
    assert py_repo_config == jj_repo_config
    sets_trunk = "trunk()" in jj_repo_config
    assert ("Setting the revset alias `trunk()` to `main@origin`." in py_err) == sets_trunk
    assert sets_trunk == (argv in ([], ["-b", "main"]))
