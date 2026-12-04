"""`.wscopy`: `workspace add` copies the untracked paths it names."""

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

        def run(self, *args):
            return subprocess.run([sys.executable, "-m", "pyjj_cli", "-R", str(root), *args],
                                  capture_output=True, text=True, env=env, cwd=str(root))

        def ok(self, *args):
            result = self.run(*args)
            assert result.returncode == 0, result.stderr
            return result

        def add(self, name, *flags):
            dest = tmp_path / name
            return self.ok("workspace", "add", str(dest), *flags), dest

    repo = Repo()
    repo.ok("git", "init")
    (root / ".gitignore").write_text("/CLAUDE.local.md\n/.claude/\n/cache/\n/big/\n/link\n")
    (root / "tracked.txt").write_text("from the commit\n")
    repo.ok("commit", "-m", "base")
    return repo


def test_copies_named_untracked_files_with_their_mode(repo):
    (repo.path / ".wscopy").write_text("/CLAUDE.local.md\n/.claude/settings.local.json\n/run.sh\n")
    (repo.path / "CLAUDE.local.md").write_text("@me\n")
    (repo.path / ".claude").mkdir()
    (repo.path / ".claude" / "settings.local.json").write_text("{}\n")
    (repo.path / ".claude" / "other.json").write_text("no\n")
    (repo.path / "run.sh").write_text("#!/bin/sh\n")
    (repo.path / "run.sh").chmod(0o755)
    result, dest = repo.add("second")
    assert "Copied from .wscopy: " in result.stderr
    assert (dest / "CLAUDE.local.md").read_text() == "@me\n"
    assert (dest / ".claude" / "settings.local.json").read_text() == "{}\n"
    assert not (dest / ".claude" / "other.json").exists()
    assert os.access(dest / "run.sh", os.X_OK)


def test_a_tracked_file_comes_from_the_commit(repo):
    (repo.path / ".wscopy").write_text("/tracked.txt\n")
    (repo.path / "tracked.txt").write_text("edited in the source\n")
    # `-r @-`: jj 0.48's default parent is the root, which lacks the file.
    _result, dest = repo.add("second", "-r", "@-")
    assert (dest / "tracked.txt").read_text() == "from the commit\n"


def test_a_directory_and_a_symlink_copy_whole_and_unfollowed(repo, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_text("s\n")
    (repo.path / ".wscopy").write_text("/cache/\n/link\n")
    (repo.path / "cache" / "deep").mkdir(parents=True)
    (repo.path / "cache" / "deep" / "x").write_text("x\n")
    (repo.path / "link").symlink_to(outside)
    _result, dest = repo.add("second")
    assert (dest / "cache" / "deep" / "x").read_text() == "x\n"
    assert (dest / "link").is_symlink()
    assert os.readlink(dest / "link") == str(outside)


def test_negation_and_unanchored_patterns(repo):
    (repo.path / ".wscopy").write_text("*.local.md\n!/big/skip.local.md\n")
    (repo.path / "big").mkdir()
    (repo.path / "big" / "keep.local.md").write_text("k\n")
    (repo.path / "big" / "skip.local.md").write_text("s\n")
    _result, dest = repo.add("second")
    assert (dest / "big" / "keep.local.md").exists()
    assert not (dest / "big" / "skip.local.md").exists()


def test_no_wscopy_and_no_file_copy_nothing(repo):
    (repo.path / "CLAUDE.local.md").write_text("@me\n")
    result, dest = repo.add("second")
    assert "Copied" not in result.stderr
    assert not (dest / "CLAUDE.local.md").exists()
    (repo.path / ".wscopy").write_text("/CLAUDE.local.md\n")
    result, dest = repo.add("third", "--no-wscopy")
    assert not (dest / "CLAUDE.local.md").exists()


def test_a_workspace_inside_the_source_is_not_copied_into_itself(repo):
    (repo.path / ".wscopy").write_text("/big/\n")
    (repo.path / "big").mkdir()
    (repo.path / "big" / "f").write_text("f\n")
    result = repo.ok("workspace", "add", str(repo.path / "big" / "inner"))
    assert "Copied from .wscopy: big/" in result.stderr
    assert (repo.path / "big" / "inner" / "big" / "f").read_text() == "f\n"
    assert not (repo.path / "big" / "inner" / "big" / "inner").exists()
