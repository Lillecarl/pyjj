"""Every key of jj's config schema has a reader, or a reason for none.

A key pyjj leaves alone is worse than an unknown one: the user set it,
jj obeys it, and pyjj says nothing. So each key of the schema is named in
pyjj's own source, or it is listed here. A new jj release that adds a key
fails this test until someone decides which.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import pytest

import pyjj
import pyjj_cli

_PYTHON: Final = (Path(pyjj.__file__).parent, Path(pyjj_cli.__file__).parent)
_BINDINGS: Final = Path(__file__).parents[2] / "pyjj-bindings" / "src"

#: Read below Python: by `pyjj_bindings`, or by jj_lib itself.
BELOW: Final = frozenset({
    "--scope",
    "--when.commands",
    "--when.commit-backends",
    "--when.environments",
    "--when.hostnames",
    "--when.platforms",
    "--when.repositories",
    "--when.workspaces",
    "experimental-advance-branches.disabled-branches",
    "experimental-advance-branches.enabled-branches",
    "fileset-aliases",
    "fsmonitor.backend",
    "fsmonitor.watchman.register-snapshot-trigger",
    "git.abandon-unreachable-commits",
    "git.executable-path",
    "git.record-synthetic-predecessors",
    "git.track-default-bookmark-on-clone",
    "git.write-change-id-header",
    "merge-tools",
    "merge.hunk-level",
    "merge.same-change",
    "operation.hostname",
    "operation.username",
    "revset-aliases.immutable_heads()",
    "revsets.short-prefixes",
    "signing.backends.gpg.allow-expired-keys",
    "signing.backends.gpg.program",
    "signing.backends.gpgsm.allow-expired-keys",
    "signing.backends.gpgsm.program",
    "signing.backends.ssh.allowed-signers",
    "signing.backends.ssh.program",
    "signing.backends.ssh.revocation-list",
    "ui.conflict-marker-style",
    "ui.diff-instructions",
    "ui.merge-editor",
    "working-copy.eol-conversion",
    "working-copy.exec-bit-change",
})

_NO_PAGER: Final = "pyjj prints straight to stdout; pipe it to a pager"
_NO_TEMPLATE_LANGUAGE: Final = (
    "written in jj's template language; pyjj's templates are Jinja, under "
    "`pyjj.templates`")
_NO_GERRIT: Final = "configures `jj gerrit`, which needs a Gerrit server"

#: Read by jj and not by pyjj, with the reason. "Not implemented yet" is
#: no reason.
UNREAD: Final = {
    "diff.stat.context": "in jj's schema, and jj never reads it",
    "gerrit.default-remote": _NO_GERRIT,
    "gerrit.default-remote-branch": _NO_GERRIT,
    "gerrit.review-url": _NO_GERRIT,
    "template-aliases": _NO_TEMPLATE_LANGUAGE,
    "templates.arrange": _NO_TEMPLATE_LANGUAGE,
    "templates.commit_summary": _NO_TEMPLATE_LANGUAGE,
    "templates.commit_trailers": _NO_TEMPLATE_LANGUAGE,
    "templates.config_list": _NO_TEMPLATE_LANGUAGE,
    "templates.draft_commit_description": _NO_TEMPLATE_LANGUAGE,
    "templates.log": _NO_TEMPLATE_LANGUAGE,
    "templates.op_log": _NO_TEMPLATE_LANGUAGE,
    "templates.op_show": _NO_TEMPLATE_LANGUAGE,
    "templates.revert_description": _NO_TEMPLATE_LANGUAGE,
    "templates.tag_list": _NO_TEMPLATE_LANGUAGE,
    "templates.workspace_list": _NO_TEMPLATE_LANGUAGE,
    "ui.pager": _NO_PAGER,
    "ui.paginate": _NO_PAGER,
    "ui.streampager.interface": _NO_PAGER,
    "ui.streampager.show-ruler": _NO_PAGER,
    "ui.streampager.wrapping": _NO_PAGER,
}

#: Named by a pattern in the source, `ui.<kind>-list-sort-keys`.
BY_PATTERN: Final = {
    "ui.bookmark-list-sort-keys": 'f"ui.{kind}-list-sort-keys"',
    "ui.tag-list-sort-keys": 'f"ui.{kind}-list-sort-keys"',
}


def _leaves(schema: dict[str, Any], path: tuple[str, ...] = ()) -> Iterator[str]:
    # Any: a JSON schema nests freely.
    properties = schema.get("properties", {})
    if path and not properties:
        yield ".".join(path)
    for name, below in properties.items():
        yield from _leaves(below, (*path, name))


@pytest.fixture(scope="module")
def schema_keys() -> set[str]:
    data = Path(pyjj_cli.__file__).parent / "data" / "config-schema.json"
    return set(_leaves(json.loads(data.read_text())))


@pytest.fixture(scope="module")
def python_source() -> str:
    return "\n".join(path.read_text() for root in _PYTHON for path in sorted(root.rglob("*.py")))


def test_every_schema_key_is_read_or_accounted_for(schema_keys: set[str],
                                                   python_source: str) -> None:
    listed = BELOW | UNREAD.keys() | BY_PATTERN.keys()
    unread = {key for key in schema_keys - listed if key not in python_source}
    assert unread == set()


def test_the_lists_name_only_schema_keys(schema_keys: set[str]) -> None:
    assert (BELOW | UNREAD.keys() | BY_PATTERN.keys()) - schema_keys == set()


def test_no_unread_key_has_a_reader(python_source: str) -> None:
    quoted = {key for key in UNREAD if f'"{key}"' in python_source}
    assert quoted == set()


def test_the_patterns_are_in_the_source(python_source: str) -> None:
    assert [p for p in BY_PATTERN.values() if p not in python_source] == []


@pytest.mark.skipif(not _BINDINGS.is_dir(), reason="no bindings source beside these tests")
def test_no_unread_key_has_a_reader_in_the_bindings() -> None:
    source = "\n".join(path.read_text() for path in sorted(_BINDINGS.glob("*.rs")))
    read = {key for key in UNREAD if f'("{key}")' in source}
    assert read == set()
