"""Object writes while git maintenance cleans the same repository."""

from __future__ import annotations

import subprocess
import sys
from typing import TYPE_CHECKING

import pyjj

if TYPE_CHECKING:
    from pathlib import Path

#: Removes the empty object directories, as ``git prune-packed`` does. A
#: process, because a thread would share the writer's interpreter lock.
CLEANER = """
import os, sys
names = [os.path.join(sys.argv[1], f"{number:02x}") for number in range(256)]
print("ready", flush=True)
while True:
    for name in names:
        try:
            os.rmdir(name)
        except OSError:
            pass
"""


def test_a_write_survives_git_removing_object_directories(
        tmp_path: Path, settings: pyjj.raw.UserSettings) -> None:
    """The directory can also go between its creation and the write into it."""
    _workspace, repo = pyjj.raw.Workspace.init_internal_git(settings, str(tmp_path))
    objects = tmp_path / ".jj/repo/store/git/objects"
    assert objects.is_dir()
    root = repo.resolve_single(settings, "root()")
    with subprocess.Popen([sys.executable, "-c", CLEANER, str(objects)],
                          stdout=subprocess.PIPE) as cleaner:
        try:
            assert cleaner.stdout is not None
            assert cleaner.stdout.readline() == b"ready\n"
            for number in range(200):
                tx = repo.start_transaction(settings)
                commit = tx.new_commit(settings, [root.id]).set_description(
                    f"commit {number}\n").write(repo)
                # An object left behind keeps its directory from the cleaner.
                name = commit.id.hex()
                (objects / name[:2] / name[2:]).unlink()
        finally:
            cleaner.kill()
