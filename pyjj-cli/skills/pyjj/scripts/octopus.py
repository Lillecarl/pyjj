"""Octopus fork health check, and the recipes that rewrite it.

    pyjj python <this file> check [--octopus NAME] [--json] [--fix]
    pyjj python <this file> init TOPIC TOPIC... [--dry-run]
    pyjj python <this file> export DIR [TOPIC...]
    pyjj python <this file> lane NAME [-r REV] [--onto TOPIC] [--dry-run]
    pyjj python <this file> move TOPIC [-r REV] [--dry-run]
    pyjj wf octopus check ...        # with this file in `pyjj.extensions`

`init`, `lane` and `move` are each one operation; each prints JSON on stdout and notes on stderr,
then updates the stale workspaces where nothing can be lost.

`check` reads the fork and prints one line per finding, problems first, each
with the command that fixes it. Exit 1 when there is a problem, 0 when
there are only notes. Without `--fix` it writes nothing to the operation log: the conflict
predictions rebase and merge inside a transaction that is never
committed. That transaction may leave unreferenced objects in the store,
as any trial rewrite does; `pyjj util gc` collects them.

Predictions use the trunk() the repository has now. Fetch first
(`pyjj git fetch`) to predict a sync against upstream's latest.
"""

from __future__ import annotations

import argparse
import fnmatch
import itertools
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import pyjj

if TYPE_CHECKING:
    from collections.abc import Callable

    from pyjj_bindings import Commit


@dataclass
class Finding:
    level: str  # "problem" | "note"
    what: str
    fix: str = ""


@dataclass
class Topic:
    tip: str
    commits: int
    stacked_on: list[str] = field(default_factory=list)
    merges: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)  # other bookmarks on the tip


@dataclass
class Report:
    trunk: str = ""
    octopus: str = ""
    topics: dict[str, Topic] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)

    def problem(self, what: str, fix: str = "") -> None:
        self.findings.append(Finding("problem", what, fix))

    def note(self, what: str, fix: str = "") -> None:
        self.findings.append(Finding("note", what, fix))

    @property
    def ok(self) -> bool:
        return not any(f.level == "problem" for f in self.findings)


# Seven-character openers of jj's conflict-marker lines, all three styles.
# Not `=======` or `-------`: Markdown underlines headings with them.
_MARKERS = {m * 7 for m in (b"<", b">", b"%", b"+", b"|", b"\\")}


def _short(c: Commit) -> str:
    return c.change_id.reverse_hex()[:8]


def _label(c: Commit) -> str:
    subject = (c.description.splitlines() or ["(no description set)"])[0]
    return f"{_short(c)} {subject}"


def _by_rank(names: list[str]) -> list[str]:
    """Bookmarks on one commit, the topic's own name first: a PR or
    backup bookmark on a lane tip is `pr/x`, the lane is `x`."""
    return sorted(names, key=lambda n: ("/" in n, len(n), n))


def _revset(repo: pyjj.Repo, revisions: str) -> list[Commit]:
    # The checks below work on binding commits: ids, parent ids and
    # trial transactions are what a prediction needs.
    return [c.raw for c in repo.revs(revisions)]


def _resolve(repo: pyjj.Repo, revision: str) -> Commit:
    return repo[revision].raw


def _collisions(
    repo: pyjj.Repo, tips: dict[str, Commit]
) -> list[tuple[str, str, list[str]]]:
    """Pairs of topics whose plain merge conflicts, with the files. Trial
    merges in a transaction that is dropped uncommitted."""
    raw, settings = repo.raw, repo.settings
    found = []
    pairs = raw.start_transaction(settings)
    for (a, ca), (b, cb) in itertools.combinations(tips.items(), 2):
        if ca.has_conflict or cb.has_conflict:
            continue  # inherited, not a collision between the two
        if _revset(repo,
            f"({ca.id.hex()} & ::{cb.id.hex()}) | ({cb.id.hex()} & ::{ca.id.hex()})"
        ):
            continue
        merged = pairs.new_commit(settings, [ca.id, cb.id]).write(raw)
        if merged.has_conflict:
            files = [
                f for f in merged.list_files() if merged.file_kind(f).endswith("conflict")
            ]
            found.append((a, b, files))
    del pairs
    return found


@dataclass
class OctopusChanges:
    """The octopus's own paths, against the plain merge of its parents."""

    collide: list[str]  # the plain merge conflicts: resolved, or to resolve
    stale: list[str]  # the octopus conflicts, the plain merge does not
    own: list[str]  # neither: work that belongs in a topic


def _octopus_changes(repo: pyjj.Repo, octo: Commit) -> OctopusChanges:
    """jj re-applies a merge's own diff on every rebase of it, so a
    resolution in the octopus survives rewrites. When its topics stop
    colliding (one landed, or was resolved against the other), the
    re-applied resolution conflicts with a clean merge: stale."""
    raw = repo.raw
    paths = [e.path for e in octo.diff_from_parents(raw)]
    trial = raw.start_transaction(repo.settings)
    merged = trial.new_commit(repo.settings, list(octo.parent_ids)).write(raw)
    collide = [p for p in paths if merged.file_kind(p).endswith("conflict")]
    del trial
    stale = [
        p for p in paths if p not in collide and octo.file_kind(p).endswith("conflict")
    ]
    own = [p for p in paths if p not in collide and p not in stale]
    return OctopusChanges(collide, stale, own)


# -- stale workspaces --------------------------------------------------------

_ERRORS = (pyjj.PyjjError, pyjj.JjError)


@dataclass
class StaleWorkspace:
    name: str
    root: str
    # @ is empty and its files match what it last recorded: update-stale
    # can lose nothing, so the tool runs it.
    safe: bool
    why: str = ""

    @property
    def fix(self) -> str:
        return f"cd {self.root} && pyjj workspace update-stale"


def _varint(data: bytes, at: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, at
        shift += 7


def _checkout_operation(root: Path) -> str | None:
    """The operation a workspace's files were last updated at.

    pyjj has no API for it, so this reads jj's `.jj/working_copy/checkout`:
    protobuf `Checkout`, field 2 the operation id, field 3 the name.
    `None` when the file is missing or reads otherwise.
    """
    try:
        data = (root / ".jj" / "working_copy" / "checkout").read_bytes()
    except OSError:
        return None
    at = 0
    try:
        while at < len(data):
            key, at = _varint(data, at)
            if key & 7 == 2:
                size, at = _varint(data, at)
                if key >> 3 == 2:
                    return data[at : at + size].hex()
                at += size
            elif key & 7 == 0:
                _, at = _varint(data, at)
            else:
                return None
    except IndexError:
        return None
    return None


def stale_workspaces(repo: pyjj.Repo) -> list[StaleWorkspace]:
    """Other workspaces whose files lag behind their working-copy commit."""
    found: list[StaleWorkspace] = []
    head = repo.operation.id
    for name, ref in repo.workspaces.items():
        if name == repo.workspace_name or ref.root is None:
            continue
        op = _checkout_operation(ref.root)
        if op is None or op == head:
            continue
        now = ref.target
        try:
            was = repo.at(op).workspaces.get(name)
        except _ERRORS:
            was = None
        if was is not None and (
            was.target.id == now.id or not was.target.raw.diff(now.raw)
        ):
            continue
        safe, why = now.is_empty, "" if now.is_empty else "its @ holds changes"
        if safe:
            try:
                other = pyjj.open(ref.root, snapshot=False)
                if other.workspace.has_unrecorded_changes(other.settings):
                    safe, why = False, "it has edits on disk not yet snapshotted"
            except _ERRORS as e:
                safe, why = False, f"cannot read it: {e}"
        found.append(StaleWorkspace(name, str(ref.root), safe, why))
    return found


def update_safe_stale(repo: pyjj.Repo) -> tuple[list[str], list[StaleWorkspace]]:
    """Run update-stale for each stale workspace where nothing can be lost.
    Returns the names updated and the stale workspaces left alone."""
    updated: list[str] = []
    left: list[StaleWorkspace] = []
    for ws in stale_workspaces(repo):
        if not ws.safe:
            left.append(ws)
            continue
        pyjj.open(ws.root, snapshot=False).update_stale()
        updated.append(ws.name)
    return updated, left


_NUMBER = re.compile(r"^(\d+)")


def _numbers(files: list[str]) -> dict[int, set[str]]:
    found: dict[int, set[str]] = {}
    for f in files:
        if m := _NUMBER.match(f.rsplit("/", 1)[-1]):
            found.setdefault(int(m.group(1)), set()).add(f)
    return found


def _numbered(
    repo: pyjj.Repo, tips: dict[str, Commit], trunk: Commit, report: Report
) -> None:
    """Directories of numbered files (patch series, migrations), from
    `pyjj.octopus.numbered-dirs`. A build applies them in number order, so
    two sources taking one number interleave or clash: upstream took the
    numbers a lane used, or two lanes picked the same one."""
    for d in repo.config("pyjj.octopus.numbered-dirs", list) or []:
        d = d.rstrip("/")
        upstream = _numbers(trunk.list_files([d]))
        top = max(upstream, default=0)
        added: dict[str, dict[int, set[str]]] = {}
        for name, tip in tips.items():
            base = _revset(repo, f"heads(::{tip.id.hex()} & ::trunk())")
            before = set(base[0].list_files([d])) if len(base) == 1 else set()
            added[name] = _numbers([f for f in tip.list_files([d]) if f not in before])
        for name, nums in added.items():
            for n, files in sorted(nums.items()):
                if theirs := upstream.get(n, set()) - files:
                    report.problem(
                        f"topic {name} adds {', '.join(sorted(files))}; trunk() has number "
                        f"{n} as {', '.join(sorted(theirs))}",
                        f"renumber it above {top} in the lane (skill I)",
                    )
        for (a, na), (b, nb) in itertools.combinations(added.items(), 2):
            for n in sorted(set(na) & set(nb)):
                if na[n] != nb[n]:
                    report.problem(
                        f"topics {a} and {b} both add number {n} in {d}: "
                        f"{', '.join(sorted(na[n] | nb[n]))}",
                        f"renumber one of them above {max([top, *na, *nb])} (skill I)",
                    )


def _added_lines(c: Commit, raw: pyjj.raw.ReadonlyRepo) -> dict[str, set[bytes]]:
    paths = [e.path for e in c.diff_from_parents(raw)]
    before = c.parent_contents(raw, paths)
    added: dict[str, set[bytes]] = {}
    for p in paths:
        if c.file_kind(p) != "file":
            continue
        old = set((before.get(p) or b"").splitlines())
        new = {line for line in c.read_file(p).splitlines() if line.strip() and line not in old}
        if new:
            added[p] = new
    return added


def _lost_lines(repo: pyjj.Repo, c: Commit) -> tuple[Commit, dict[str, list[bytes]]] | None:
    """Lines a lane commit added before its last rebase and lacks now,
    when a conflict resolution came in between. A resolution that keeps
    one side drops the commit's own lines without a trace; a deliberate
    edit with no conflict is left alone."""
    raw = repo.raw
    entries = raw.evolution_log([c.id], limit=30)
    parents = list(c.parent_ids)
    conflicted = False
    for e in entries[1:]:
        v = e.commit
        if v.change_id != c.change_id:
            continue  # a squashed-in scratch commit, not a version of c
        if list(v.parent_ids) != parents:
            if not conflicted or v.has_conflict:
                return None
            lost: dict[str, list[bytes]] = {}
            for path, lines in _added_lines(v, raw).items():
                now = set(c.read_file(path).splitlines()) if c.file_kind(path) == "file" else set()
                if gone := sorted(lines - now):
                    lost[path] = gone
            return (v, lost) if lost else None
        conflicted = conflicted or v.has_conflict
    return None


def _conflicted(c: Commit) -> list[str]:
    return [path for path, *_ in c.conflicted_paths()]


def check(repo: pyjj.Repo, octopus: str = "octopus") -> Report:
    report = Report()
    raw = repo.raw
    settings = repo.settings

    trunk = _resolve(repo, "trunk()")
    report.trunk = _label(trunk)
    found = repo.get(f'bookmarks(exact:"{octopus}")')
    if found is None:
        report.problem(
            f"no bookmark {octopus!r}",
            f"pyjj bookmark create {octopus} -r <the merge of all topic tips>",
        )
        return report
    octo = found.raw
    report.octopus = _label(octo)

    names: dict[str, list[str]] = {}
    for b in raw.bookmarks():
        if b.target_ids and not b.has_conflict:
            names.setdefault(b.target_ids[0].hex(), []).append(b.name)

    parents = [raw.get_commit(p) for p in octo.parent_ids]
    changes = OctopusChanges([], [], [])
    try:
        resolvers = _resolvers(repo)
    except Refused as e:
        report.problem(str(e), "fix the entry: pyjj config edit --repo")
        resolvers = []
    if not octo.is_empty(raw):
        changes = _octopus_changes(repo, octo)
        resolved = [p for p in changes.collide if not octo.file_kind(p).endswith("conflict")]
        if resolved:
            report.note(
                f"the octopus resolves conflicts between its topics in "
                f"{', '.join(resolved)}; rewrites keep the resolution "
                f"(pyjj diff -r {octopus} shows it)"
            )
        if changes.stale:
            report.problem(
                f"the octopus's resolution in {', '.join(changes.stale)} is stale: "
                "its topics no longer collide there (one landed, or took the change)",
                f"drop it: pyjj restore --changes-in {octopus} " + " ".join(changes.stale),
            )
        # A generated file regenerated over the merged topics differs from
        # the plain merge without a conflict; its resolver accounts for it.
        generated = [p for p in changes.own if _resolver_for(resolvers, p)]
        own = [p for p in changes.own if p not in generated]
        if generated:
            report.note(
                f"the octopus regenerates {', '.join(generated)} (pyjj.octopus.resolvers)"
            )
        if own:
            report.problem(
                f"the octopus {_short(octo)} changes {', '.join(own)}, "
                "which no conflict between its topics explains",
                f"move them into a topic: pyjj squash --from {octopus} --into TOPIC "
                + " ".join(own),
            )

    trunk_hex = trunk.id.hex()
    tips: dict[str, Commit] = {}
    aliases: dict[str, list[str]] = {}
    for p in parents:
        own = [n for n in names.get(p.id.hex(), []) if n != octopus]
        if p.id.hex() == trunk_hex:
            report.problem(
                "trunk() itself is an octopus parent (a landed topic?)",
                f"pyjj simplify-parents -r {octopus}",
            )
            continue
        if not own:
            below = next(
                (
                    names[c.id.hex()]
                    for c in _revset(repo, f"::{p.id.hex()} ~ ::trunk()")
                    if c.id.hex() in names
                ),
                None,
            )
            fix = (
                f"pyjj bookmark set {below[0]} -r {_short(p)}"
                if below
                else f"pyjj bookmark create NAME -r {_short(p)}"
            )
            report.problem(
                f"octopus parent {_label(p)} has no bookmark"
                + (f"; {below[0]} sits below it in the same lane" if below else ""),
                fix,
            )
            tips[_short(p)] = p
        else:
            first, *rest = _by_rank(own)
            tips[first] = p
            aliases[first] = rest

    behind = []
    for name, tip in tips.items():
        lane = _revset(repo, f"::{tip.id.hex()} ~ ::trunk()")
        roots = _revset(repo, f"roots(::{tip.id.hex()} ~ ::trunk())")
        info = Topic(tip=_label(tip), commits=len(lane), aliases=aliases.get(name, []))
        if len(tip.parent_ids) > 1:
            info.merges = [
                names.get(p.hex(), [raw.get_commit(p).change_id.reverse_hex()[:8]])[0]
                for p in tip.parent_ids
            ]
        for root in roots:
            if (
                any(
                    p.hex() != trunk_hex and _revset(repo, f"{p.hex()} & ::trunk()")
                    for p in root.parent_ids
                )
                and name not in behind
            ):
                behind.append(name)
        # Another topic's bookmark inside this lane: stacked on it. A
        # merge tip's parents are what it integrates, not a stack.
        below = _revset(repo,
            f"(::{tip.id.hex()} ~ ::trunk()) ~ {tip.id.hex()}"
            + "".join(
                f" ~ {p.hex()}" for p in tip.parent_ids if len(tip.parent_ids) > 1
            )
        )
        marked = [c for c in below if names.get(c.id.hex())]
        if marked:
            # Only the nearest: a deep stack would list every lane under it.
            # A merge tip integrates its parents' lanes (info.merges): no stack.
            nearest = _revset(repo, f"heads({'|'.join(c.id.hex() for c in marked)})")
            if not info.merges:
                info.stacked_on = [_by_rank(names[c.id.hex()])[0] for c in nearest]
            own = _revset(repo,
                f"(::{tip.id.hex()} ~ ::trunk())"
                + "".join(f" ~ ::{c.id.hex()}" for c in marked)
            )
            info.commits = len(own)
        if not lane:
            report.problem(
                f"topic {name} has no commits above trunk (landed?)",
                f"pyjj simplify-parents -r {octopus}; pyjj bookmark delete {name}",
            )
        report.topics[name] = info
    if behind:
        report.note(
            f"behind trunk(): {', '.join(behind)}",
            f"sync: pyjj rebase -b {octopus} -d 'trunk()' --skip-emptied",
        )

    # Maybe a topic made but never merged, maybe an archive or WIP
    # bookmark: only the user knows, so a note.
    outside = _revset(repo, f"bookmarks() & mutable() ~ ::{octopus} ~ {octopus}::")
    good = _good(octopus)
    prs = {}
    for name in tips:
        branch = _pr_branch(repo, name)
        if branch in repo.bookmarks:
            prs[branch] = name
    out_names = sorted(
        n for c in outside for n in names.get(c.id.hex(), []) if n != good and n not in prs
    )
    copies = []
    for branch, name in prs.items():
        tail = _pr_tail(repo, name, branch)
        if not tail.built_on:
            copies.append(name)
        elif tail.fixes or tail.mixed:
            report.problem(
                f"{branch} has changes the lane and the octopus lack: "
                + "; ".join(f"{c.change_id[:8]} {c.subject}" for c in tail.fixes + tail.mixed),
                f"move them into the lane: octopus.py pr {name}",
            )
    if copies:
        report.note(
            "PR branches not built on its lane, older copies that drift: "
            + ", ".join(_pr_branch(repo, n) for n in copies),
            "per topic: octopus.py pr TOPIC --adopt",
        )
    state = _good_state(repo, octopus)
    if state == "behind":
        report.note(
            f"{good} holds an older octopus tree: what pins it builds that",
            "check --fix snapshots the octopus once the check is OK and nothing is conflicted",
        )
    elif state == "follows":
        report.note(
            f"{good} sits in the octopus and follows every rewrite into conflicts",
            "check --fix turns it into a snapshot of the octopus",
        )
    if out_names:
        # One line: PR copies and backups would otherwise bury every other note.
        shown = ", ".join(out_names[:6]) + (
            f" and {len(out_names) - 6} more" if len(out_names) > 6 else ""
        )
        many = len(out_names) > 1
        report.note(
            f"bookmark{'s' if many else ''} {shown} {'are' if many else 'is'} not in the octopus",
            f"if one is a topic: pyjj rebase -s {octopus} -d '{octopus}-' -d NAME",
        )

    conflicted = _revset(repo, f"conflicts() & ::{octopus}+")
    if conflicted:
        roots = _revset(repo, f"roots(conflicts() & ::{octopus}+)")
        for r in roots:
            paths = _conflicted(r)
            if resolvers and paths and all(_resolver_for(resolvers, p) for p in paths):
                report.problem(
                    f"conflict starts at {_label(r)}, in {', '.join(paths)}: "
                    "pyjj.octopus.resolvers cover every path",
                    "octopus.py resolve",
                )
                continue
            if r.id.hex() == octo.id.hex():
                files = [
                    f
                    for f in octo.list_files()
                    if octo.file_kind(f).endswith("conflict") and f not in changes.stale
                ]
                if not files:
                    continue  # all stale: reported above, with its own fix
                wc = _resolve(repo, "@")
                ready = [p.hex() for p in wc.parent_ids] == [octo.id.hex()] and wc.is_empty(raw)
                start = "" if ready else f"pyjj new {octopus}; "
                report.problem(
                    "the octopus is conflicted, its topics are not: two topics "
                    f"touch the same lines in {', '.join(files)}",
                    f"resolve it in the octopus: {start}edit the files in @; "
                    "pyjj squash (skill H). Stack instead only if one topic needs the other",
                )
            else:
                report.problem(
                    f"conflict starts at {_label(r)}",
                    f"pyjj new {_short(r)}; edit the files; pyjj squash; "
                    f"pyjj new {octopus}",
                )

    # A hand resolution that kept part of a marker block: jj no longer
    # parses it as a conflict, so conflicts() is empty and only the text
    # shows it.
    for c in _revset(repo, f"::{octopus}+ ~ ::trunk()"):
        entries = [e.path for e in c.diff_from_parents(raw)]
        if not entries:
            continue
        before = c.parent_contents(raw, entries)
        for path in entries:
            if c.file_kind(path) != "file":
                continue
            old = {
                line
                for line in (before.get(path) or b"").splitlines()
                if line[:7] in _MARKERS
            }
            stray = [
                line
                for line in c.read_file(path).splitlines()
                if line[:7] in _MARKERS and line not in old
            ]
            if stray:
                report.problem(
                    f"{_label(c)} leaves conflict-marker lines in {path}: "
                    f"{stray[0].decode(errors='replace')!r}",
                    f"pyjj new {_short(c)}; delete them; pyjj squash; pyjj new {octopus}",
                )

    # Trial merges and a trial sync, each in a transaction that is
    # dropped uncommitted.
    for a, b, files in _collisions(repo, tips):
        if any(octo.file_kind(f).endswith("conflict") for f in files):
            report.note(
                f"topics {a} and {b} conflict with each other in {', '.join(files)}",
                "resolve it in the octopus, or stack one on the other (skill H)",
            )
        else:
            report.note(
                f"topics {a} and {b} conflict with each other in "
                f"{', '.join(files)}; the octopus resolves it"
            )

    roots = _revset(repo, f"roots(::{octopus} ~ ::trunk())")
    movable = [r.id for r in roots if [p.hex() for p in r.parent_ids] != [trunk_hex]]
    if movable:
        sync = raw.start_transaction(settings)
        before = {c.hex() for c in sync.revset(settings, "conflicts()")}
        sync.move_commits(
            target_commit_ids=[],
            target_root_ids=movable,
            new_parent_ids=[trunk.id],
            new_child_ids=[],
            skip_emptied=True,
        )
        sync.rebase_descendants()
        new = {
            c.hex() for c in sync.revset(settings, f"roots(conflicts()) & ::{octopus}")
        } - before
        hit = sorted(_label(raw.get_commit(pyjj.raw.CommitId(h))) for h in new)
        if hit:
            report.note(
                "a sync would start conflicts at: " + "; ".join(hit),
                "sync anyway, then resolve each (skill F)",
            )
        landed = [
            name
            for name in tips
            if sync.revset(settings, f'bookmarks(exact:"{name}") & ::trunk()')
        ]
        if landed:
            report.note(
                f"upstream already has {', '.join(landed)}: a sync empties "
                "and drops those lanes",
                "after the sync: skill G",
            )
        del sync
    else:
        landed = []

    # Upstream took a lane as different commits (squashed, reworked, or
    # carried by the maintainer): the sync does not empty them, but trunk
    # already makes every change the lane makes.
    for name, tip in tips.items():
        info = report.topics[name]
        lane_roots = _revset(repo, f"roots(::{tip.id.hex()} ~ ::trunk())")
        if name in landed or info.stacked_on or len(lane_roots) != 1:
            continue
        root = lane_roots[0]
        if len(root.parent_ids) != 1:
            continue
        base = raw.get_commit(root.parent_ids[0])
        if base.id.hex() != trunk_hex and raw.contains_changes(trunk, base, tip):
            files = sorted({e.path for e in base.diff(tip)})[:5]
            report.note(
                f"trunk() already makes every change topic {name} makes "
                "(upstream took it as other commits?)",
                f"the upstream commits: pyjj log -r '{_short(base)}..trunk()' "
                + " ".join(files)
                + "; if it landed, drop the lane (skill G)",
            )

    _numbered(repo, tips, trunk, report)

    for c in _revset(repo, f"::{octopus} ~ ::trunk() ~ merges() ~ conflicts()"):
        if found := _lost_lines(repo, c):
            was, lost = found
            path, lines = next(iter(lost.items()))
            report.note(
                f"{_label(c)} lacks lines it added before its last rebase, dropped while "
                f"a conflict was resolved: {path}: {lines[0].decode(errors='replace')!r}"
                + (f" and {sum(map(len, lost.values())) - 1} more" if sum(map(len, lost.values())) > 1 else ""),
                f"compare: pyjj interdiff --from {was.id.hex()[:12]} --to {_short(c)}; "
                f"put back what belongs: pyedit -r {_short(c)} (skill I)",
            )

    # Work left on the octopus by no workspace: a recipe that ended with
    # `pyjj new octopus` while @ still held unfinished work.
    stranded = _revset(repo, f"{octopus}+ ~ working_copies() ~ empty()")
    wc = _resolve(repo, "@")
    if [p.hex() for p in wc.parent_ids] != [octo.id.hex()]:
        fix = (
            f"pyjj edit {_short(stranded[0])}"
            if len(stranded) == 1
            else f"pyjj new {octopus}"
        )
        if wc.is_empty(raw) and not wc.description.strip():
            fix = f"check --fix, or: {fix}"
        report.problem("@ is not a child of the octopus", fix)
    else:
        if not wc.is_empty(raw):
            files = [e.path for e in wc.diff_from_parents(raw)]
            report.note(f"@ holds unfinished work: {', '.join(files)}")
        for c in stranded:
            # A stale workspace's unsaved edits land in a divergent
            # sibling, whose change id no longer names one commit.
            ref = c.id.hex()[:12] if c.is_divergent(raw) else _short(c)
            report.problem(
                f"unfinished work left on the octopus, outside @: {_label(c)}",
                f"pyjj squash --from {ref} --into @",
            )
    for c in _revset(repo, f"{octopus}+ & working_copies() ~ @"):
        report.note(f"another workspace works on the octopus: {_label(c)}")

    # A rewrite here moved another workspace's @; its files lag behind.
    for ws in stale_workspaces(repo):
        if ws.safe:
            report.problem(
                f"workspace {ws.name} is stale; its @ is empty, so updating loses nothing",
                f"check --fix, or: {ws.fix}",
            )
        else:
            report.note(
                f"workspace {ws.name} is stale and {ws.why}: leave it to its owner, "
                "who runs the check after updating",
                ws.fix,
            )

    # A fork's own remote often has a stale main too; trunk() must be
    # the project's, not the fork's.
    if _revset(repo, 'remote_bookmarks(remote=exact:"upstream")') and not _revset(repo,
        'trunk() & remote_bookmarks(remote=exact:"upstream")'
    ):
        report.problem(
            "trunk() is not on the upstream remote",
            "pyjj config set --repo 'revset-aliases.\"trunk()\"' 'main@upstream'",
        )
    return report


# -- rewrites ---------------------------------------------------------------


class Refused(Exception):
    """The rewrite would not do what was asked. Nothing was written."""


class _Discard(Exception):
    """Leaves a transaction block, so it writes nothing."""


@dataclass
class Outcome:
    verb: str
    topic: str
    commit: str  # change id of the commit moved
    onto: str
    dry_run: bool
    restore: str  # operation before the rewrite: `pyjj op restore` it
    octopus_conflicts: list[str] = field(default_factory=list)
    operation: str = ""
    working_copy: str = ""
    stale_updated: list[str] = field(default_factory=list)
    stale_left: list[dict[str, str]] = field(default_factory=list)


def _bm(name: str) -> str:
    """A bookmark as revset text; `integ/A-B` would parse as an expression."""
    return f"bookmarks(exact:{json.dumps(name)})"


def _pick(repo: pyjj.Repo, octopus: str, revision: str | None) -> pyjj.Commit:
    """The finished commit to move: REVISION, else `@` when it holds
    changes, else `@-` when `@` is an empty child of it."""
    wc = repo.working_copy
    octo = repo[_bm(octopus)]
    if revision is not None:
        x = repo[revision]
    elif not wc.is_empty:
        x = wc
    elif len(wc.parents) == 1 and wc.parent.id != octo.id:
        x = wc.parent
    else:
        raise Refused(f"nothing to move: @ is empty and sits on the {octopus}; name it with -r")
    short = x.change_id[:8]
    if x.id == octo.id or repo.revs(f"{x.id} & ::{octo.id}").count():
        raise Refused(f"{short} is already in the {octopus}; pick a commit in {octopus}..@")
    if not repo.revs(f"{x.id} & ({octo.id}..@)").count():
        raise Refused(f"{short} is not work on top of the {octopus}: pick one in {octopus}..@")
    if len(x.parents) != 1:
        raise Refused(f"{short} is a merge; move single commits")
    if x.is_empty:
        raise Refused(f"{short} is empty: nothing to move")
    if not x.description.strip():
        raise Refused(f"{short} has no description: pyjj describe -r {short} -m 'topic: what'")
    return x


@dataclass
class Trial:
    conflicts: list[str] = field(default_factory=list)  # new conflict roots in lanes
    octopus: list[str] = field(default_factory=list)  # files the octopus newly conflicts in


def _rewrite(
    repo: pyjj.Repo,
    description: str,
    steps: Callable[[pyjj.Transaction], None],
    *,
    octopus: str,
    dry_run: bool,
) -> Trial:
    """Run `steps` as one operation. A new conflict inside a lane refuses
    it: nothing is written. A new conflict only in the octopus is two
    independent topics meeting, resolved in the octopus, so it is written."""
    before = {c.change_id for c in repo.revs("conflicts()")}
    trial = Trial()
    try:
        with repo.transaction(description, allow_conflicts=True) as tx:
            steps(tx)
            octo = tx[_bm(octopus)]
            fresh = [c.id for c in tx.revs("conflicts()") if c.change_id not in before]
            for c in tx.revs(f"roots({'|'.join(fresh)})") if fresh else []:
                if c.id == octo.id:
                    trial.octopus = [
                        p for p in octo.raw.list_files()
                        if octo.raw.file_kind(p).endswith("conflict")
                    ]
                else:
                    trial.conflicts.append(f"{c.change_id[:8]} {c.subject}")
            if trial.conflicts or dry_run:
                raise _Discard
    except _Discard:
        pass
    return trial


def _topics(repo: pyjj.Repo, octopus: str) -> list[str]:
    """One name per octopus parent, as the check names it."""
    octo = repo[_bm(octopus)]
    parents = {p.id for p in octo.parents}
    on: dict[object, list[str]] = {}
    for b in repo.bookmarks.values():
        if len(b.targets) == 1 and b.targets[0].id in parents and b.name != octopus:
            on.setdefault(b.targets[0].id, []).append(b.name)
    return sorted(_by_rank(names)[0] for names in on.values())


def _finish(repo: pyjj.Repo, outcome: Outcome, octopus: str) -> Outcome:
    if outcome.octopus_conflicts:
        files = ", ".join(outcome.octopus_conflicts)
        how = (
            "edit them in @, then pyjj squash"
            if not outcome.dry_run and repo.working_copy.is_empty
            else f"pyjj new {octopus}; edit them; pyjj squash; back to your work commit"
        )
        _note(
            f"the {octopus} {'would conflict' if outcome.dry_run else 'conflicts'} in "
            f"{files}: two topics meet there. Resolve it in the {octopus}: {how}"
        )
    if outcome.dry_run:
        return outcome
    outcome.operation = repo.operation.id[:12]
    outcome.working_copy = repo.working_copy.change_id
    updated, left = update_safe_stale(repo)
    outcome.stale_updated = updated
    outcome.stale_left = [
        {"workspace": ws.name, "root": ws.root, "why": ws.why, "fix": ws.fix} for ws in left
    ]
    for name in updated:
        _note(f"updated stale workspace {name} (its @ was empty)")
    for ws in left:
        _note(f"workspace {ws.name} is stale and {ws.why}; its owner runs: {ws.fix}")
    _note(f"undo: pyjj op restore {outcome.restore}")
    return outcome


def _note(text: str) -> None:
    print(text, file=sys.stderr)


def lane(
    repo: pyjj.Repo,
    name: str,
    revision: str | None = None,
    onto: str | None = None,
    octopus: str = "octopus",
    dry_run: bool = False,
) -> Outcome:
    """Recipe D: a finished commit becomes topic NAME, on the trunk
    commit the octopus is built on or stacked on topic ONTO, and a parent
    of the octopus. `@` ends on the octopus."""
    if name in repo.bookmarks:
        raise Refused(f"bookmark {name} exists; to add a commit to it: move {name}")
    if onto is not None and onto not in repo.bookmarks:
        raise Refused(f"no bookmark {onto} to stack on")
    x = _pick(repo, octopus, revision)
    was_wc = x.id == repo.working_copy.id
    # Not trunk() itself: when the octopus lags upstream, a lane on the
    # newer trunk drags upstream's changes into the octopus, and what
    # consumers build changes far beyond the lane.
    if onto is not None:
        base, where = _bm(onto), onto
    else:
        found = list(repo.revs(f"heads(::{_bm(octopus)} & ::trunk())"))
        base, where = "trunk()", "trunk()"
        if len(found) == 1 and found[0].id != repo["trunk()"].id:
            base, where = str(found[0].id), f"trunk() under the {octopus}"

    def steps_onto(where: str) -> Callable[[pyjj.Transaction], None]:
        def steps(tx: pyjj.Transaction) -> None:
            tx.rebase(revisions=x, onto=where)
            tx.bookmarks[name] = x
            octo = tx[_bm(octopus)]
            tx.rebase(source=octo, onto=[*octo.parents, x])
            if was_wc:
                tx.new(_bm(octopus))

        return steps

    restore = repo.operation.id[:12]
    trial = _rewrite(
        repo, f"octopus lane {name}", steps_onto(base), octopus=octopus, dry_run=dry_run
    )
    if conflicts := trial.conflicts:
        clean = [
            t
            for t in _topics(repo, octopus)
            if t != onto
            and not _rewrite(
                repo, "trial", steps_onto(_bm(t)), octopus=octopus, dry_run=True
            ).conflicts
        ]
        hint = (
            f"it applies cleanly stacked on: {', '.join(clean)}; rerun with --onto TOPIC"
            if clean
            else "it depends on more than one topic; if it belongs in one: move "
            "TOPIC, else stack the topics first (recipe H)"
        )
        raise Refused(
            f"{x.change_id[:8]} would conflict on {where} at "
            f"{'; '.join(conflicts)}: {hint}"
        )
    outcome = Outcome("lane", name, x.change_id, where, dry_run, restore, trial.octopus)
    return _finish(repo, outcome, octopus)


def move(
    repo: pyjj.Repo,
    topic: str,
    revision: str | None = None,
    octopus: str = "octopus",
    dry_run: bool = False,
) -> Outcome:
    """Recipe C: a finished commit becomes the new tip of TOPIC. What
    followed the old tip, the octopus and lanes stacked on TOPIC, now
    follows it. `@` ends on the octopus."""
    if topic not in repo.bookmarks:
        raise Refused(f"no bookmark {topic}; to start a topic: lane {topic}")
    if not repo.revs(f"{_bm(topic)} & ::{_bm(octopus)}").count():
        raise Refused(f"{topic} is not in the {octopus}; add it first")
    x = _pick(repo, octopus, revision)
    was_wc = x.id == repo.working_copy.id

    def steps(tx: pyjj.Transaction) -> None:
        tx.rebase(revisions=x, after=_bm(topic))
        tx.bookmarks[topic] = x
        if was_wc:
            tx.new(_bm(octopus))

    restore = repo.operation.id[:12]
    trial = _rewrite(
        repo, f"octopus move to {topic}", steps, octopus=octopus, dry_run=dry_run
    )
    if trial.conflicts:
        raise Refused(
            f"{x.change_id[:8]} would conflict on {topic} at {'; '.join(trial.conflicts)}: "
            f"it depends on another topic; stack {topic} on that one, then move "
            "(recipe H)"
        )
    outcome = Outcome("move", topic, x.change_id, topic, dry_run, restore, trial.octopus)
    return _finish(repo, outcome, octopus)


def init(
    repo: pyjj.Repo,
    topics: list[str],
    octopus: str = "octopus",
    dry_run: bool = False,
) -> Outcome:
    """Join TOPICS in a described merge bookmarked OCTOPUS, with `@` on
    it. Conflicts between topics stay in the merge, to be resolved there."""
    if octopus in repo.bookmarks:
        raise Refused(f"bookmark {octopus} exists; add a topic with: lane NAME")
    if repo.revs(f"remote_bookmarks(exact:{json.dumps(octopus)})").count():
        raise Refused(
            f"{octopus} exists only on a remote; track it instead: "
            f"pyjj bookmark track {octopus} --remote <remote>"
        )
    if len(topics) < 2:
        raise Refused("an octopus joins at least two topics")
    for t in topics:
        if t not in repo.bookmarks:
            raise Refused(f"no bookmark {t}")
        if repo.revs(f"{_bm(t)} & ::trunk()").count():
            raise Refused(f"{t} is already in trunk(): nothing to join")
    made: list[str] = []

    def steps(tx: pyjj.Transaction) -> None:
        merge = tx.new(
            [tx[_bm(t)] for t in topics], f"{octopus}: {' + '.join(topics)}"
        )
        tx.bookmarks[octopus] = merge
        tx.new(_bm(octopus))
        made.append(merge.change_id)

    restore = repo.operation.id[:12]
    trial = _rewrite(repo, f"octopus init {octopus}", steps, octopus=octopus, dry_run=dry_run)
    outcome = Outcome(
        "init", ", ".join(topics), made[0], "trunk()", dry_run, restore, trial.octopus
    )
    return _finish(repo, outcome, octopus)


@dataclass
class Folded(Outcome):
    folded: list[str] = field(default_factory=list)  # merges taken into the octopus
    parents: list[str] = field(default_factory=list)  # the octopus's parents now
    kept: dict[str, str] = field(default_factory=dict)  # merge -> why it stays
    deleted: list[str] = field(default_factory=list)  # bookmarks on folded merges


def fold(
    repo: pyjj.Repo,
    octopus: str = "octopus",
    include: list[str] | None = None,
    dry_run: bool = False,
) -> Folded:
    """Fold integration merges (merges under the octopus that no lane
    commit builds on) into the octopus: its parents become the lane tips
    they joined, its tree stays, so their resolutions become its own diff.

    A merge that changes paths no conflict between its parents explains
    is lane work, not integration: kept, unless named in INCLUDE."""
    octo = repo[_bm(octopus)]
    lanes = f"(::{octo.id} ~ ::trunk() ~ {octo.id})"
    candidates = list(repo.revs(f"(merges() & {lanes}) ~ ::({lanes} ~ merges())"))
    wanted = {repo[r].id for r in include or []}
    kept: dict[str, str] = {}
    work = []
    for m in candidates:
        own = _octopus_changes(repo, m.raw).own
        if own and m.id not in wanted:
            kept[m.change_id[:8]] = f"{m.subject}: changes {', '.join(own[:5])}"
            work.append(m)
    # A merge something else builds on (another workspace's @, a branch)
    # stays: abandoning it would rebase that onto the merge's parents.
    while True:
        keep = "|".join(str(m.id) for m in work) or "none()"
        folded = [m for m in candidates if not repo.revs(f"{m.id} & ::({keep})").count()]
        ids = "|".join(str(m.id) for m in folded) or "none()"
        used = [
            (m, list(repo.revs(f"children({m.id}) ~ ({ids}) ~ {octo.id}")))
            for m in folded
        ]
        used = [(m, on) for m, on in used if on]
        if not used:
            break
        for m, on in used:
            kept[m.change_id[:8]] = (
                f"{m.subject}: {', '.join(c.change_id[:8] for c in on)} builds on it"
            )
            work.append(m)
    if not folded:
        raise Refused(
            "no integration merges to fold"
            + (
                f"; kept: {'; '.join(f'{k} {why}' for k, why in kept.items())} "
                "(--include MERGE folds one that changes paths of its own)"
                if kept
                else ""
            )
        )
    for m in repo.revs(f"(merges() & {lanes}) ~ ({'|'.join(str(m.id) for m in folded)})"):
        kept.setdefault(m.change_id[:8], f"{m.subject}: a lane builds on it")
    ids = "|".join(str(m.id) for m in folded)
    parents = list(repo.revs(f"heads(parents({ids} | {octo.id}) ~ ({ids}) ~ ::trunk())"))
    deleted = sorted(
        b.name
        for b in repo.bookmarks.values()
        if any(t.id in {m.id for m in folded} for t in b.targets)
    )

    def steps(tx: pyjj.Transaction) -> None:
        current = tx[_bm(octopus)]
        tx.raw.rewrite_commit(tx.settings, current.raw).set_parents(
            [p.raw.id for p in parents]
        ).write(None)
        tx.raw.rebase_descendants()
        tx.abandon(ids)

    restore = repo.operation.id[:12]
    trial = _rewrite(repo, f"octopus fold {octopus}", steps, octopus=octopus, dry_run=dry_run)
    if trial.conflicts:
        raise Refused(f"folding would conflict at {'; '.join(trial.conflicts)}")
    outcome = Folded(
        "fold", octopus, octo.change_id, "", dry_run, restore, trial.octopus,
        folded=[f"{m.change_id[:8]} {m.subject}" for m in folded],
        parents=[f"{p.change_id[:8]} {p.subject}" for p in parents],
        kept=kept,
        deleted=deleted,
    )
    if deleted and not dry_run:
        _note(f"deleted bookmarks {', '.join(deleted)}; their remote copies stay until pushed")
    _finish(repo, outcome, octopus)
    return outcome


def _pr_branch(repo: pyjj.Repo, topic: str) -> str:
    return (repo.config("pyjj.octopus.pr-prefix") or "up/") + topic


def _pr_only(repo: pyjj.Repo, path: str) -> bool:
    """A path upstream wants in the PR but the fork does not carry (a
    changeset entry, a release note), from `pyjj.octopus.pr-only` globs."""
    globs = repo.config("pyjj.octopus.pr-only", list) or []
    return any(fnmatch.fnmatchcase(path, g) for g in globs)


@dataclass
class PrTail:
    built_on: bool  # the PR branch descends from the topic tip
    fixes: list[pyjj.Commit] = field(default_factory=list)  # tail commits the lane lacks
    mixed: list[pyjj.Commit] = field(default_factory=list)  # fix and PR-only paths in one


def _pr_tail(repo: pyjj.Repo, topic: str, branch: str) -> PrTail:
    if not repo.revs(f"{_bm(topic)} & ::{_bm(branch)}").count():
        return PrTail(built_on=False)
    tail = PrTail(built_on=True)
    for c in repo.revs(f"{_bm(topic)}..{_bm(branch)}"):
        kinds = {_pr_only(repo, e.path) for e in c.raw.diff_from_parents(repo.raw)}
        if kinds == {False}:
            tail.fixes.append(c)
        elif kinds == {True, False}:
            tail.mixed.append(c)
    return tail


@dataclass
class Pr(Outcome):
    branch: str = ""
    moved: list[str] = field(default_factory=list)  # review fixes moved into the lane
    adopted: list[str] = field(default_factory=list)  # PR-only files taken from an old copy
    differs: list[str] = field(default_factory=list)  # other files the old copy had otherwise


def pr(
    repo: pyjj.Repo,
    topic: str,
    octopus: str = "octopus",
    adopt: bool = False,
    dry_run: bool = False,
) -> Pr:
    """Keep TOPIC's PR branch (`up/TOPIC`) as the lane plus a tail of
    PR-only commits. Lane rewrites and syncs carry the tail along, so
    there is no second copy to drift. Review fixes made on the branch
    move into the lane, and with it into the octopus."""
    if topic not in repo.bookmarks:
        raise Refused(f"no bookmark {topic}")
    if not repo.revs(f"{_bm(topic)} & ::{_bm(octopus)}").count():
        raise Refused(f"{topic} is not in the {octopus}")
    branch = _pr_branch(repo, topic)
    out = Pr("pr", topic, repo[_bm(topic)].change_id, "", dry_run, repo.operation.id[:12],
             branch=branch)
    steps: Callable[[pyjj.Transaction], None]

    if branch not in repo.bookmarks:
        def steps(tx: pyjj.Transaction) -> None:
            tx.bookmarks[branch] = tx[_bm(topic)]
    elif not (tail := _pr_tail(repo, topic, branch)).built_on:
        if not adopt:
            raise Refused(
                f"{branch} is not built on {topic} (an older copy?): compare with "
                f"pyjj diff --from {topic} --to {branch}; rerun with --adopt to rebuild "
                f"{branch} on {topic}, taking its PR-only files"
            )
        old = repo[_bm(branch)]
        files = [e.path for e in repo[_bm(topic)].raw.diff(old.raw)]
        out.adopted = [f for f in files if _pr_only(repo, f)]
        out.differs = [f for f in files if not _pr_only(repo, f)]

        def steps(tx: pyjj.Transaction) -> None:
            on = tx[_bm(topic)]
            if out.adopted:
                tail_commit = tx.new(on, f"{topic}: files only upstream takes", edit=False)
                on = tx.restore(out.adopted, into=tail_commit, from_=old)
            tx.bookmarks[branch] = on
    else:
        if tail.mixed:
            c = tail.mixed[0]
            raise Refused(
                f"{c.change_id[:8]} on {branch} mixes PR-only paths with lane changes: "
                f"pyjj split -r {c.change_id[:8]} PR-ONLY-PATHS, then pr {topic} again"
            )
        if not tail.fixes:
            raise Refused(f"{branch} holds nothing the lane lacks: nothing to do")
        out.moved = [f"{c.change_id[:8]} {c.subject}" for c in tail.fixes]
        ids = [c.change_id for c in tail.fixes]
        rest = [c.change_id for c in repo.revs(f"{_bm(topic)}..{_bm(branch)}")
                if c.change_id not in ids]

        def steps(tx: pyjj.Transaction) -> None:
            tx.rebase(revisions="|".join(ids), after=_bm(topic))
            tx.bookmarks[topic] = tx[f"heads({'|'.join(ids)})"]
            # The branch may sit on a fix, which now ends the lane.
            tx.bookmarks[branch] = tx[f"heads({'|'.join(rest)})" if rest else _bm(topic)]

    trial = _rewrite(repo, f"octopus pr {topic}", steps, octopus=octopus, dry_run=dry_run)
    if trial.conflicts:
        raise Refused(f"moving the fixes into {topic} would conflict at {'; '.join(trial.conflicts)}")
    out.octopus_conflicts = trial.octopus
    if out.differs:
        _note(
            f"{branch} differed from {topic} outside PR-only paths in {', '.join(out.differs[:8])}: "
            f"review fixes the lane lacks, or upstream changes. The old copy stays at "
            f"{old.change_id[:8]}: move what the lane needs, then pyjj abandon it"
        )
    _finish(repo, out, octopus)
    return out


def _resolvers(repo: pyjj.Repo) -> list[tuple[str, str]]:
    """`pyjj.octopus.resolvers`: "GLOB = COMMAND" entries, first match wins."""
    out = []
    for entry in repo.config("pyjj.octopus.resolvers", list) or []:
        glob, sep, command = entry.partition("=")
        if not sep or not glob.strip() or not command.strip():
            raise Refused(f"pyjj.octopus.resolvers entry {entry!r} is not 'GLOB = COMMAND'")
        out.append((glob.strip(), command.strip()))
    return out


def _resolver_for(resolvers: list[tuple[str, str]], path: str) -> str | None:
    return next((cmd for g, cmd in resolvers if fnmatch.fnmatchcase(path, g)), None)


@dataclass
class Resolved(Outcome):
    resolved: list[str] = field(default_factory=list)  # "change path" per settled file
    stopped_at: str = ""  # the conflict root that needs a person
    needs_person: list[str] = field(default_factory=list)  # its paths no resolver settles


def _run_resolver(command: str, root: Path, path: str, sides: dict[str, bytes] | None) -> str:
    """Run COMMAND in the working copy at ROOT; "" on success, else why."""
    env = {**os.environ, "OCTOPUS_PATH": path}
    with tempfile.TemporaryDirectory(prefix="octopus-resolve-") as tmp:
        if sides is not None:
            for side in ("base", "left", "right"):
                (Path(tmp) / side).write_bytes(sides[side])
                env[f"OCTOPUS_{side.upper()}"] = str(Path(tmp) / side)
        done = subprocess.run(
            ["sh", "-c", command], cwd=root, env=env, capture_output=True, text=True, check=False
        )
    if done.returncode != 0:
        return f"{command!r} exited {done.returncode}: {(done.stderr or done.stdout).strip()[-300:]}"
    return ""


def resolve(repo: pyjj.Repo, octopus: str = "octopus", dry_run: bool = False) -> Resolved:
    """Settle conflicts with the configured resolvers, oldest root first,
    each root in its own operation. Stops at the first root with a path
    no resolver settles, and names it. `@` ends where it began."""
    resolvers = _resolvers(repo)
    if not resolvers:
        raise Refused("no pyjj.octopus.resolvers configured")
    wc = repo.working_copy
    work = wc.change_id if not wc.is_empty or wc.description.strip() else None
    out = Resolved("resolve", octopus, "", "", dry_run, repo.operation.id[:12])
    seen: set[str] = set()
    try:
        while True:
            roots = list(repo.revs(f"roots(conflicts() & ::{_bm(octopus)})"))
            if not roots:
                break
            root = roots[0]
            if root.change_id in seen:
                out.stopped_at = f"{root.change_id[:8]} {root.subject}"
                out.needs_person = _conflicted(root.raw)
                break
            seen.add(root.change_id)
            paths = _conflicted(root.raw)
            plan = {p: _resolver_for(resolvers, p) for p in paths}
            missing = [p for p, cmd in plan.items() if cmd is None]
            if missing or dry_run:
                out.stopped_at = f"{root.change_id[:8]} {root.subject}"
                out.needs_person = missing
                if dry_run and not missing:
                    out.resolved = [f"{root.change_id[:8]} {p} (would run)" for p in paths]
                break
            sides = {}
            for p in paths:
                try:
                    sides[p] = root.raw.conflict_sides(p)
                except _ERRORS:
                    sides[p] = None  # more than two sides: the command reads the markers
            with repo.transaction(f"octopus resolve: start on {root.change_id[:8]}",
                                  allow_conflicts=True) as tx:
                tx.new(root)
            failed = []
            for p, cmd in plan.items():
                if why := _run_resolver(cmd, repo.root, p, sides[p]):  # type: ignore[arg-type]
                    failed.append(f"{p}: {why}")
            repo = repo.snapshot()
            left = [p for p in _conflicted(repo.working_copy.raw) if p in plan]
            if failed or left:
                with repo.transaction("octopus resolve: drop the failed attempt",
                                      allow_conflicts=True) as tx:
                    tx.abandon("@")
                out.stopped_at = f"{root.change_id[:8]} {root.subject}"
                out.needs_person = failed or [f"{p}: still conflicted after its resolver" for p in left]
                break
            with repo.transaction(f"octopus resolve: settle {root.change_id[:8]}",
                                  allow_conflicts=True) as tx:
                tx.squash("@", into=root.change_id)
            out.resolved += [f"{root.change_id[:8]} {p}" for p in paths]
    finally:
        if not dry_run:
            with repo.transaction("octopus resolve: back to the work commit",
                                  allow_conflicts=True) as tx:
                if work is not None and tx.revs(f"present({work})").count():
                    tx.edit(work)
                elif tx.working_copy.parents and [p.id for p in tx.working_copy.parents] != [
                    tx[_bm(octopus)].id
                ]:
                    tx.new(_bm(octopus))
    out.working_copy = repo.working_copy.change_id
    if out.stopped_at:
        _note(
            f"needs a person: {out.stopped_at}: {'; '.join(out.needs_person) or 'its conflicts'} "
            "(skill F)"
        )
    if not dry_run:
        _note(f"undo: pyjj op restore {out.restore}")
    return out


def _git_dir(repo: pyjj.Repo) -> Path:
    store = Path(repo.workspace.repo_path) / "store"
    return (store / (store / "git_target").read_text().strip()).resolve()


@dataclass
class Lane:
    base: str  # commit the series applies to: trunk(), or the lane it stacks on
    on: str  # "trunk()" or that lane's topic
    patches: list[str] = field(default_factory=list)


@dataclass
class Export:
    ok: bool
    dir: str
    lanes: dict[str, Lane] = field(default_factory=dict)
    stale: dict[str, str] = field(default_factory=dict)  # topic -> why it cannot export
    collide: list[dict[str, object]] = field(default_factory=list)


def export(
    repo: pyjj.Repo,
    dest: Path,
    topics: list[str] | None = None,
    octopus: str = "octopus",
) -> Export:
    """Recipe J: each lane as a `git format-patch` series against today's
    trunk(), in DEST/<topic>/. Lanes are rebased onto trunk() in a dropped
    transaction first, so every series applies there; a lane that would
    conflict is stale and gets no series. Writes nothing to the op log."""
    raw, settings = repo.raw, repo.settings
    names = topics or _topics(repo, octopus)
    for t in names:
        if t not in repo.bookmarks:
            raise Refused(f"no bookmark {t}")
    trunk = _resolve(repo, "trunk()")
    tx = raw.start_transaction(settings)
    roots = _revset(repo, f"roots(::({' | '.join(_bm(t) for t in names)}) ~ ::trunk())")
    movable = [r.id for r in roots if [p.hex() for p in r.parent_ids] != [trunk.id.hex()]]
    if movable:
        tx.move_commits(
            target_commit_ids=[],
            target_root_ids=movable,
            new_parent_ids=[trunk.id],
            new_child_ids=[],
            skip_emptied=True,
        )
        tx.rebase_descendants()

    def revs(revset: str) -> list[Commit]:
        # The trial's commits are in the store already; the repo reads them.
        return [raw.get_commit(i) for i in tx.revset(settings, revset)]

    def one(revset: str) -> Commit | None:
        found = revs(revset)
        return found[0] if len(found) == 1 else None

    tips = {t: c for t in names if (c := one(_bm(t))) is not None}
    result = Export(ok=True, dir=str(dest))
    git_dir = _git_dir(repo)
    all_tips = {
        t: c for t in _topics(repo, octopus) + names if (c := one(_bm(t))) is not None
    }
    for t, tip in tips.items():
        lane = revs(f"::{tip.id.hex()} ~ ::trunk()")
        if not lane:
            result.stale[t] = "no commits above trunk() (landed?)"
            continue
        # Stacked: the nearest other topic tip inside this lane is the base.
        below = [
            (n, c) for n, c in all_tips.items()
            if n != t and c.id != tip.id and any(x.id == c.id for x in lane)
        ]
        on, base = "trunk()", trunk
        for n, c in below:
            if all(revs(f"{o.id.hex()} & ::{c.id.hex()}") for _, o in below):
                on, base = n, c
        own = revs(f"{base.id.hex()}..{tip.id.hex()}")
        if bad := [c for c in own if c.has_conflict]:
            result.stale[t] = (
                f"conflicts on today's {on} at {bad[-1].change_id.reverse_hex()[:8]}: "
                "sync and resolve (E, F) first"
            )
            continue
        if any(len(c.parent_ids) > 1 for c in own):
            result.stale[t] = "holds a merge commit, which a patch series cannot carry"
            continue
        out = dest / t
        out.mkdir(parents=True, exist_ok=True)
        for old in [*out.glob("*.patch"), out / "series"]:
            old.unlink(missing_ok=True)
        done = subprocess.run(
            ["git", "--git-dir", str(git_dir), "format-patch", "--zero-commit",
             "--no-signature", "-o", str(out), f"{base.id.hex()}..{tip.id.hex()}"],
            capture_output=True, text=True, check=False,
        )
        if done.returncode != 0:
            result.stale[t] = f"git format-patch failed: {done.stderr.strip()}"
            continue
        patches = [Path(p).name for p in done.stdout.split()]
        (out / "series").write_text("".join(f"{p}\n" for p in patches))
        result.lanes[t] = Lane(base.id.hex(), on, patches)
    del tx
    result.collide = [
        {"topics": [a, b], "files": files} for a, b, files in _collisions(repo, {
            t: repo[_bm(t)].raw for t in names
        })
    ]
    result.ok = not result.stale
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "export.json").write_text(json.dumps(asdict(result), indent=2) + "\n")
    return result


def render(report: Report) -> str:
    lines = [f"trunk    {report.trunk}", f"octopus  {report.octopus}"]
    for name, info in report.topics.items():
        extra = f"  (also {', '.join(info.aliases)})" if info.aliases else ""
        if info.stacked_on:
            extra += f"  stacked on {', '.join(info.stacked_on)}"
        if info.merges:
            extra += f"  merges {', '.join(info.merges)}"
        lines.append(
            f"topic    {name}: {info.commits} commit(s), tip {info.tip}{extra}"
        )
    for f in sorted(report.findings, key=lambda f: f.level != "problem"):
        lines.append(f"{f.level.upper():8} {f.what}")
        if f.fix:
            lines.append(f"         fix: {f.fix}")
    lines.append("OK" if report.ok else "NOT OK")
    return "\n".join(lines)


def fix(repo: pyjj.Repo, octopus: str = "octopus") -> list[str]:
    """Apply the fixes that cannot lose work. Returns what was done."""
    done: list[str] = []
    octo = repo.get(_bm(octopus))
    wc = repo.working_copy
    if (
        octo is not None
        and [p.id for p in wc.parents] != [octo.id]
        and wc.is_empty
        and not wc.description.strip()
    ):
        stranded = list(repo.revs(f"{_bm(octopus)}+ ~ working_copies() ~ empty()"))
        with repo.transaction("octopus check --fix: back to the octopus") as tx:
            if len(stranded) == 1:
                tx.edit(stranded[0])
                done.append(f"pyjj edit {stranded[0].change_id[:8]}")
            else:
                tx.new(_bm(octopus))
                done.append(f"pyjj new {octopus}")
    updated, _ = update_safe_stale(repo)
    done += [f"updated stale workspace {name}" for name in updated]
    return done


def _good(octopus: str) -> str:
    return f"{octopus}-good"


def _good_state(repo: pyjj.Repo, octopus: str) -> str:
    """"" when OCTOPUS-good is absent; else "current", "behind", or
    "follows" (it sits in the octopus and moves with every rewrite)."""
    target = repo.bookmarks.get(_good(octopus))
    octo = repo.get(_bm(octopus))
    if target is None or octo is None or len(target.targets) != 1:
        return ""
    at = target.targets[0]
    if repo.revs(f"{at.id} & ::{octo.id}").count():
        return "follows"
    return "behind" if at.raw.diff(octo.raw) else "current"


def promote_good(repo: pyjj.Repo, octopus: str = "octopus") -> str:
    """Point OCTOPUS-good at a snapshot of the octopus: a commit on the
    octopus's trunk base with the octopus's tree. Only if the bookmark
    exists and the octopus holds no conflict.

    Not the octopus itself: jj moves every bookmark and tag on a commit
    it rewrites, so a bookmark there follows a sync into its conflicts.
    Nothing rewrites the snapshot, so consumers that pin it keep the last
    clean tree while a sync takes hours."""
    good = _good(octopus)
    state = _good_state(repo, octopus)
    if state in ("", "current") or repo.revs(f"conflicts() & ::{_bm(octopus)}").count():
        return ""
    old = repo.bookmarks[good].targets[0]
    octo = repo[_bm(octopus)]
    base = list(repo.revs(f"heads(::{octo.id} & ::trunk())"))
    with repo.transaction(f"octopus check --fix: {good} snapshots the octopus") as tx:
        snap = tx.new(
            base[0] if len(base) == 1 else "trunk()",
            f"{good}: snapshot of {octopus} {octo.change_id[:8]}\n\n"
            f"The tree of {octo.id}. Written by octopus check --fix.",
            edit=False,
        )
        snap = tx.restore(into=snap, from_=_bm(octopus))
        if state == "behind" and old.description.startswith(f"{good}: snapshot"):
            tx.abandon(old)
        tx.bookmarks[good] = snap
    return f"{good} = snapshot of the octopus {octo.change_id[:8]}"


def run(repo: pyjj.Repo, args: argparse.Namespace) -> int:
    repo = repo.snapshot()
    if args.verb == "check":
        fixed = fix(repo, args.octopus) if args.fix else []
        report = check(repo, args.octopus)
        if args.fix and report.ok and (moved := promote_good(repo, args.octopus)):
            fixed.append(moved)
            report = check(repo, args.octopus)
        for line in fixed:
            _note(f"fixed: {line}")
        if args.json:
            print(json.dumps({**asdict(report), "ok": report.ok, "fixed": fixed}, indent=2))
        else:
            print(render(report))
        return 0 if report.ok else 1
    if args.verb == "export":
        try:
            result = export(repo, Path(args.dir), args.topics or None, args.octopus)
        except Refused as e:
            _note(f"refused: {e}")
            print(json.dumps({"ok": False, "refused": str(e)}, indent=2))
            return 1
        for topic, why in result.stale.items():
            _note(f"stale: {topic}: {why}")
        print(json.dumps(asdict(result), indent=2))
        return 0 if result.ok else 1
    try:
        if args.verb == "lane":
            outcome = lane(repo, args.name, args.revision, args.onto, args.octopus, args.dry_run)
        elif args.verb == "init":
            outcome = init(repo, args.topics, args.octopus, args.dry_run)
        elif args.verb == "fold":
            outcome = fold(repo, args.octopus, args.include, args.dry_run)
        elif args.verb == "resolve":
            outcome = resolve(repo, args.octopus, args.dry_run)
        elif args.verb == "pr":
            outcome = pr(repo, args.topic, args.octopus, args.adopt, args.dry_run)
        else:
            outcome = move(repo, args.topic, args.revision, args.octopus, args.dry_run)
    except (Refused, *_ERRORS) as e:
        _note(f"refused: {e}")
        print(json.dumps({"ok": False, "refused": str(e)}, indent=2))
        return 1
    print(json.dumps({"ok": True, **asdict(outcome)}, indent=2))
    return 0


def add_arguments(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="verb", required=True)
    c = sub.add_parser("check", help="Verify the fork and predict conflicts")
    c.add_argument("--octopus", default="octopus", metavar="BOOKMARK")
    c.add_argument("--json", action="store_true")
    c.add_argument(
        "--fix",
        action="store_true",
        help="first apply the fixes that cannot lose work: update stale workspaces "
        "whose @ is empty, put an empty @ back on the octopus; when the check is OK, "
        "point an existing OCTOPUS-good bookmark at a snapshot of the octopus",
    )
    it = sub.add_parser("init", help="Join topics in a new octopus, with @ on it")
    it.add_argument("topics", nargs="+", metavar="TOPIC", help="topic bookmarks, in order")
    it.add_argument("--octopus", default="octopus", metavar="BOOKMARK")
    it.add_argument("--dry-run", action="store_true", help="report, write nothing")
    fo = sub.add_parser("fold", help="Fold integration merges under the octopus into it")
    fo.add_argument(
        "--include", action="append", metavar="MERGE",
        help="fold this merge even though it changes paths of its own (repeatable)",
    )
    fo.add_argument("--octopus", default="octopus", metavar="BOOKMARK")
    fo.add_argument("--dry-run", action="store_true", help="report, write nothing")
    rs = sub.add_parser("resolve", help="Settle conflicts with pyjj.octopus.resolvers, oldest first")
    rs.add_argument("--octopus", default="octopus", metavar="BOOKMARK")
    rs.add_argument("--dry-run", action="store_true", help="name the first root and what it needs")
    pr_ = sub.add_parser("pr",help="Keep a topic's PR branch as the lane plus PR-only commits")
    pr_.add_argument("topic", metavar="TOPIC")
    pr_.add_argument(
        "--adopt", action="store_true",
        help="rebuild a PR branch that is an older copy on the lane, taking its PR-only files",
    )
    pr_.add_argument("--octopus", default="octopus", metavar="BOOKMARK")
    pr_.add_argument("--dry-run", action="store_true", help="report, write nothing")
    ex = sub.add_parser("export", help="Write each lane as a patch series against trunk()")
    ex.add_argument("dir", metavar="DIR", help="series go to DIR/<topic>/")
    ex.add_argument("topics", nargs="*", metavar="TOPIC", help="default: every octopus topic")
    ex.add_argument("--octopus", default="octopus", metavar="BOOKMARK")
    ln = sub.add_parser("lane", help="Make a finished commit a new topic in the octopus")
    ln.add_argument("name", metavar="NAME", help="the new topic's bookmark")
    ln.add_argument(
        "-r", dest="revision", metavar="REVSET", help="the commit (default: @, or @- if @ is empty)"
    )
    ln.add_argument("--onto", metavar="BOOKMARK", help="stack on this topic instead of trunk()")
    ln.add_argument("--octopus", default="octopus", metavar="BOOKMARK")
    ln.add_argument("--dry-run", action="store_true", help="report, write nothing")
    mv = sub.add_parser("move", help="Put a finished commit on top of a topic")
    mv.add_argument("topic", metavar="TOPIC", help="the topic's bookmark; it moves to the commit")
    mv.add_argument(
        "-r", dest="revision", metavar="REVSET", help="the commit (default: @, or @- if @ is empty)"
    )
    mv.add_argument("--octopus", default="octopus", metavar="BOOKMARK")
    mv.add_argument("--dry-run", action="store_true", help="report, write nothing")


class Octopus(pyjj.Workflow):
    name = "octopus"
    help = "Check an octopus fork: topics, conflicts, sync preview"

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        add_arguments(parser)

    def run(self, repo: pyjj.Repo, args: argparse.Namespace) -> int:
        return run(repo, args)


if __name__ == "__main__":
    _parser = argparse.ArgumentParser(prog="octopus.py")
    add_arguments(_parser)
    _args = _parser.parse_args()
    _repo = globals().get("repo")  # bound by `pyjj python`
    if not isinstance(_repo, pyjj.Repo):
        print("Error: run inside a repository, via `pyjj python`", file=sys.stderr)
        sys.exit(2)
    sys.exit(run(_repo, _args))
