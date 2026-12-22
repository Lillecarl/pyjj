from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

# `JJ_CONFIG` replaces the user's config, as in jj. Without it the labs read
# the machine's: a `signing.backend = "gpg"` there made every lab commit fail
# where the test runner has no gpg.
CONFIG = """\
[user]
name = "Octolab"
email = "octolab@example.com"
"""


@pytest.fixture(autouse=True)
def _scratch_jj_config(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    path: Path = tmp_path_factory.mktemp("jj-config") / "config.toml"
    path.write_text(CONFIG)
    monkeypatch.setenv("JJ_CONFIG", str(path))
