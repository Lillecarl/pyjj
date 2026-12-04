"""`git clone`'s default destination, against jj 0.48's own test cases
(`test_clone_destination_for_source` in `cli/src/commands/git/clone.rs`)."""

from __future__ import annotations

import pytest

from pyjj_cli.commands.git.clone import clone_destination_for_source

CASES = [
    ("https://github.com/user/repo", "repo"),
    ("https://github.com/user/repo/", "repo"),
    ("https://github.com/user/repo.git", "repo"),
    ("https://github.com/user/repo.git/", "repo"),
    ("https://github.com/user/repo.git///", "repo"),
    ("git@github.com:user/repo.git/", "repo"),
    ("git@github.com:user-repo.git", "user-repo"),
    ("git@github.com:user\\repo.git\\", "repo"),
    ("file:///path/to/repo/.git", "repo"),
    ("file:///path/to/repo/.git/", "repo"),
    ("C:\\path\\to\\repo.git\\", "repo"),
    ("repo", "repo"),
    ("repo.git", "repo"),
    ("/", None),
    ("/.git", None),
    ("/.git/", None),
    ("git@github.com:", None),
    ("abc/.git/.git", ".git"),
    ("abc\\.git\\.git", ".git"),
    ("abc\\.git\\.git\\", ".git"),
]


@pytest.mark.parametrize(("source", "expected"), CASES)
def test_clone_destination_for_source(source: str, expected: str | None) -> None:
    assert clone_destination_for_source(source) == expected
