"""history subcommand: show."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pyjj
from pyjj.ref_names import symbol

from ... import report
from ...formatter import render_block, separate
from ..common import (
    _bookmarks_by_commit,
    _commit_context,
    _detailed_signature,
    _diff_base,
    _indent,
    _print_diff,
    _resolve_all,
    _resolve_template,
    _signature_spans,
    _tags_by_commit,
    diff_record,
    read_repo,
    palette_for,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Iterable, Sequence


def show(args: argparse.Namespace) -> int:
    """`jj show` — a commit's metadata and its diff."""
    with read_repo(args) as (settings, ws, repo):
        # jj accepts a revision positionally or after `-r`, and takes
        # both together.
        revs = (list(args.revisions or [])
                + list(getattr(args, "revision_flags", None) or [])) or ["@"]
        commits = _resolve_all(repo, settings, revs)
        # A revset answers newest first, and `--reversed` asks for the
        # other end. jj reverses the revisions, not the blocks it
        # prints, so each one still carries its own diff.
        if getattr(args, "reversed", False):
            commits = list(reversed(commits))
        bookmarks = _bookmarks_by_commit(repo, remotes=True)
        locals_ = _bookmarks_by_commit(repo)
        # jj lists the local names first and the remote ones after, and
        # colours a remote name's three parts apart.
        remotes: dict[str, list[tuple[str, str]]] = {}
        for remote_bookmark in repo.remote_bookmarks():
            for target in remote_bookmark.target_ids:
                remotes.setdefault(target.hex(), []).append(
                    (remote_bookmark.name, remote_bookmark.remote))
        tags = _tags_by_commit(repo)
        remote_tags: dict[str, list[tuple[str, str]]] = {}
        for remote_tag in repo.remote_tags():
            for target in remote_tag.target_ids:
                remote_tags.setdefault(target.hex(), []).append(
                    (remote_tag.name, remote_tag.remote))
        # jj drives `show` from `templates.show`, whose default is
        # `builtin_log_detailed`. A template replaces the header block;
        # the diff below it still prints, as it does for jj.
        builtins = {
            "builtin_log_detailed":
                "Commit ID: {{ commit_id }}\nChange ID: {{ change_id }}\n"
                "Author   : {{ author_detailed }}\nCommitter: {{ committer_detailed }}\n"
                "\n{{ description_indented }}\n",
        }
        found = report.current()
        rows = None if found is None else found.rows("commits")
        template = _resolve_template(settings, ws, args, "show", builtins)
        for commit in commits:
            if rows is not None:
                rows.add({
                    **_commit_context(repo, settings, commit, bookmarks.get(commit.id.hex(), [])),
                    "tags": tags.get(commit.id.hex(), []),
                    **({} if getattr(args, "no_patch", False) else diff_record(
                        args, ws, settings, _diff_base(repo, settings, commit), commit, None)),
                })
                continue
            if template is not None:
                context = _commit_context(
                    repo, settings, commit, bookmarks.get(commit.id.hex(), [])
                )
                context["tags"] = tags.get(commit.id.hex(), [])
                context["author_detailed"] = _detailed_signature(commit.author)
                context["committer_detailed"] = _detailed_signature(commit.committer)
                context["description_indented"] = _indent(
                    commit.description.rstrip() or "(no description set)"
                )
                print(template.render(context))
                if not getattr(args, "no_patch", False):
                    _print_diff(args, ws, settings, _diff_base(repo, settings, commit),
                                commit, None)
                continue
            print(render_block(
                _detailed_lines(repo, settings, commit,
                                locals_.get(commit.id.hex(), []),
                                remotes.get(commit.id.hex(), []),
                                tags.get(commit.id.hex(), []),
                                remote_tags.get(commit.id.hex(), [])),
                "show commit", palette_for(settings)))
            if getattr(args, "no_patch", False):
                continue
            base = _diff_base(repo, settings, commit)
            _print_diff(args, ws, settings, base, commit, None)
        return 0


def _detailed_verification_spans(commit: pyjj.raw.Commit) -> Sequence[tuple[str, str | Iterable[str]]]:
    """jj's `format_detailed_cryptographic_signature`."""
    try:
        found = commit.verification
    except pyjj.JjError as e:
        return [(f"<Error: {e}>", "error")]
    if found is None:
        return [("(no signature)", "")]
    return separate([
        [(found.status, f"signature status {found.status}")],
        [("signature by", "")],
        [(found.display, "signature display") if found.display else ("(unknown)", "")],
        [(found.key or "", "signature key")],
    ])


def _detailed_lines(repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings, commit: pyjj.raw.Commit, names: Sequence[str], remote_names: Sequence[tuple[str, str]], tags: Sequence[str],
                    remote_tags: Sequence[tuple[str, str]]):
    """jj's `builtin_log_detailed`: the block `show` prints above a diff.

    Every label sits under `show commit`, which is what jj labels the
    whole template. A bookmark line lists the local names first and the
    remote ones after, and a remote name's three parts colour apart.
    """
    lines: list[Sequence[tuple[str, str | Iterable[str]]]] = [
        [("Commit ID: ", ""), (commit.id.hex(), "commit_id")],
        [("Change ID: ", ""),
         (commit.change_id.reverse_hex(), "change_id")],
    ]
    if names or remote_names:
        refs = [[(symbol(name), "local_bookmarks name")] for name in names]
        refs += [[(symbol(name), "remote_bookmarks name"),
                  ("@", "remote_bookmarks"),
                  (symbol(remote), "remote_bookmarks remote")]
                 for name, remote in remote_names]
        lines.append([("Bookmarks: ", "")] + separate(refs))
    if tags or remote_tags:
        refs = [[(symbol(name), "local_tags name")] for name in tags]
        refs += [[(symbol(name), "remote_tags name"),
                  ("@", "remote_tags"),
                  (symbol(remote), "remote_tags remote")]
                 for name, remote in remote_tags]
        lines.append([("Tags     : ", "")] + separate(refs))
    lines.append([("Author   : ", "")]
                 + _signature_spans(commit.author, "author"))
    lines.append([("Committer: ", "")]
                 + _signature_spans(commit.committer, "committer"))
    if settings.get_bool("ui.show-cryptographic-signatures"):
        lines.append([("Signature: ", ""), *_detailed_verification_spans(commit)])
    lines.append([])

    description = commit.description.rstrip()
    if description:
        body = [(text, "description trim_end")
                for text in _indent(description).split("\n")]
    else:
        empty = commit.is_empty(repo) if commit.parent_ids else True
        body = [("    (no description set)",
                 "empty description placeholder" if empty
                 else "description placeholder")]
    lines += [[span] for span in body]
    lines.append([])
    return lines
