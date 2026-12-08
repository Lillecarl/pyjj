"""`.wscopy`: untracked files a new workspace takes from the one it came from.

The file sits at the workspace root, in `.gitignore` syntax. `workspace
add` copies each matching path that the new checkout does not already
hold: `CLAUDE.local.md`, editor settings, an `.envrc` kept out of git.

- Copy, not symlink: each workspace may change its copy, and a symlink
  dies with the workspace it points into.
- A symlink is copied as a symlink, never followed.
- A matched directory is copied whole.
- The walk descends only into directories an anchored pattern (one with
  a `/` before its end) can reach. A pattern without one matches at any
  depth and makes the walk visit every directory: 1.2 million entries
  in nixidae's default workspace, so keep patterns anchored.
"""

from __future__ import annotations

import fnmatch
import os
import shutil
from pathlib import Path, PurePosixPath

import pathspec

FILE = ".wscopy"
_NEVER = frozenset({".jj", ".git"})


def _anchored_segments(lines: list[str]) -> list[list[str]] | None:
    """Each positive pattern's path segments, or `None` when one is
    unanchored and can match at any depth."""
    result = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith(("#", "!")):
            continue
        core = line.rstrip("/")
        if "/" not in core:
            return None
        result.append(core.lstrip("/").split("/"))
    return result


def _may_hold(segments: list[list[str]] | None, parts: tuple[str, ...]) -> bool:
    """Whether a pattern can match at or under the directory `parts`."""
    if segments is None:
        return True
    for pattern in segments:
        # Unequal lengths on purpose: a shorter side means a match so far.
        for name, segment in zip(parts, pattern, strict=False):
            if segment == "**":
                return True
            if not fnmatch.fnmatchcase(name, segment):
                break
        else:
            return True
    return False


def _copy(source: Path, target: Path, skip: Path) -> None:
    """Copy one matched path. `skip` is the new workspace, which a
    matched directory may contain."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir() and not source.is_symlink():
        def ignore(directory: str, names: list[str]) -> list[str]:
            return [name for name in names if (Path(directory) / name).resolve() == skip]

        shutil.copytree(source, target, symlinks=True, ignore=ignore)
    else:
        shutil.copy2(source, target, follow_symlinks=False)


def copy(source: Path, destination: Path) -> list[str]:
    """Copy what `source/.wscopy` names into `destination`; return the
    paths copied, relative, a directory with a trailing `/`."""
    rules = source / FILE
    if not rules.is_file():
        return []
    lines = rules.read_text().splitlines()
    spec = pathspec.GitIgnoreSpec.from_lines(lines)
    segments = _anchored_segments(lines)
    skip = destination.resolve()
    copied = []
    for top, dirs, files in os.walk(source):
        here = PurePosixPath(Path(top).relative_to(source).as_posix())
        parts = () if str(here) == "." else here.parts
        kept = []
        for name in sorted(dirs):
            path = Path(top) / name
            rel = here / name
            if (not parts and name in _NEVER) or path.resolve() == skip:
                continue
            if spec.match_file(f"{rel}/"):
                if not (destination / rel).exists():
                    _copy(path, destination / rel, skip)
                    copied.append(f"{rel}/")
            elif not path.is_symlink() and _may_hold(segments, (*parts, name)):
                kept.append(name)
        dirs[:] = kept
        for name in sorted(files):
            rel = here / name
            target = destination / rel
            if spec.match_file(str(rel)) and not (target.exists() or target.is_symlink()):
                _copy(Path(top) / name, target, skip)
                copied.append(str(rel))
    return copied
