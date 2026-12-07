"""Mutating actions, one function per action.

Each function has the shape `(workspace, repo, settings, ...) -> ReadonlyRepo`
expected by `AppState.run_mutation()` (see `state.py`): it creates a
`Transaction`, mutates it, and commits it, all synchronously and all on the
one thread `run_mutation()` runs it on. `Transaction`/`CommitBuilder` are
`unsendable` on the Rust side, so none of this may be split across an
`await` boundary or handed to another thread mid-transaction -- see
`AGENTS.md`'s "the one load-bearing async rule".
"""

import pyjj

from .arrange_plan import ArrangeState, PlanEntry, resolve_parents


def _sync_working_copy(
    workspace: pyjj.raw.Workspace, repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings
) -> None:
    """`Transaction.edit()`/`set_wc_commit()` only update the repo's *view*
    of which commit is checked out; the on-disk files need a separate
    `Workspace.check_out()` call to actually catch up.
    """
    workspace.check_out(repo, repo.resolve_single(settings, "@"))


def new_child(
    workspace: pyjj.raw.Workspace,
    repo: pyjj.raw.ReadonlyRepo,
    settings: pyjj.raw.UserSettings,
    parents: list[pyjj.raw.Commit],
) -> pyjj.raw.ReadonlyRepo:
    """`jj new <parent>...` equivalent: create and check out a new child
    commit. Two or more parents makes it a merge commit -- LogView.selection
    is how the UI feeds multiple marked commits in here at once.
    """
    tx = repo.start_transaction(settings)
    builder = tx.new_commit(settings, [p.id for p in parents])
    child = builder.write(repo)
    tx.edit(workspace.workspace_name, child)
    tx.rebase_descendants()
    message = "new merge commit" if len(parents) > 1 else "new empty commit"
    new_repo = tx.commit(message)
    _sync_working_copy(workspace, new_repo, settings)
    return new_repo


def edit(
    workspace: pyjj.raw.Workspace,
    repo: pyjj.raw.ReadonlyRepo,
    settings: pyjj.raw.UserSettings,
    commit: pyjj.raw.Commit,
) -> pyjj.raw.ReadonlyRepo:
    """`jj edit <commit>` equivalent: check out an existing commit directly."""
    tx = repo.start_transaction(settings)
    tx.edit(workspace.workspace_name, commit)
    tx.rebase_descendants()
    new_repo = tx.commit(f"edit commit {commit.change_id.hex()[:8]}")
    _sync_working_copy(workspace, new_repo, settings)
    return new_repo


def describe(
    workspace: pyjj.raw.Workspace,
    repo: pyjj.raw.ReadonlyRepo,
    settings: pyjj.raw.UserSettings,
    commit: pyjj.raw.Commit,
    text: str,
) -> pyjj.raw.ReadonlyRepo:
    """`jj describe <commit>` equivalent: rewrite a commit's description."""
    was_wc = commit.id == repo.resolve_single(settings, "@").id
    tx = repo.start_transaction(settings)
    builder = tx.rewrite_commit(settings, commit)
    builder.set_description(text)
    new_commit = builder.write(repo)
    if was_wc:
        tx.set_wc_commit(workspace.workspace_name, new_commit.id)
    tx.rebase_descendants()
    new_repo = tx.commit(f"describe commit {commit.change_id.hex()[:8]}")
    _sync_working_copy(workspace, new_repo, settings)
    return new_repo


def abandon(
    workspace: pyjj.raw.Workspace,
    repo: pyjj.raw.ReadonlyRepo,
    settings: pyjj.raw.UserSettings,
    commits: list[pyjj.raw.Commit],
) -> pyjj.raw.ReadonlyRepo:
    """`jj abandon <commit>...` equivalent -- one transaction for the whole
    batch, not one per commit, so it's a single undo-able operation.
    """
    tx = repo.start_transaction(settings)
    for commit in commits:
        tx.abandon_commit(commit)
    tx.rebase_descendants()
    if len(commits) > 1:
        message = f"abandon {len(commits)} commits"
    else:
        message = f"abandon commit {commits[0].change_id.hex()[:8]}"
    new_repo = tx.commit(message)
    _sync_working_copy(workspace, new_repo, settings)
    return new_repo


def rebase(
    workspace: pyjj.raw.Workspace,
    repo: pyjj.raw.ReadonlyRepo,
    settings: pyjj.raw.UserSettings,
    sources: list[pyjj.raw.Commit],
    destination: pyjj.raw.Commit,
    mode: str,
    include_descendants: bool,
) -> pyjj.raw.ReadonlyRepo:
    """`jj rebase` equivalent covering every destination mode in one
    function: `mode="onto"` is `-d <destination>`, `"after"` is `-A
    <destination>` (splices in as a child of destination, taking over its
    current children), `"before"` is `-B <destination>` (splices in as a
    parent of destination, taking over its current parents).
    `include_descendants` selects `-s <sources[0]>` (source and everything
    below it) over the default `-r <sources...>` (just the named commits,
    reparenting their children onto the commits' own original parents) --
    only meaningful with exactly one source commit, same as `jj rebase -s`
    taking one source revision.

    Delegates the actual graph surgery to `Transaction.move_commits`
    (`jj_lib::rewrite::move_commits`), computing only which commits
    `-A`/`-B` implies as `new_child_ids` -- see `pyjj-bindings/src/rewrite.rs`'s
    `move_commits` docs for why that graph-surgery logic itself isn't
    reimplemented here.
    """
    tx = repo.start_transaction(settings)

    if include_descendants:
        target_commit_ids: list[pyjj.raw.CommitId] = []
        target_root_ids = [sources[0].id]
    else:
        target_commit_ids = [c.id for c in sources]
        target_root_ids: list[pyjj.raw.CommitId] = []

    if mode == "onto":
        new_parent_ids = [destination.id]
        new_child_ids: list[pyjj.raw.CommitId] = []
    elif mode == "after":
        children = repo.revset(settings, f"children({destination.id.hex()})")
        new_parent_ids, new_child_ids = [destination.id], [c.id for c in children]
    elif mode == "before":
        new_parent_ids, new_child_ids = list(destination.parent_ids), [destination.id]
    else:
        raise ValueError(f"unknown rebase mode: {mode!r}")

    tx.move_commits(target_commit_ids=target_commit_ids, target_root_ids=target_root_ids,
                    new_parent_ids=new_parent_ids, new_child_ids=new_child_ids)
    tx.rebase_descendants()

    if len(sources) > 1:
        subject = f"{len(sources)} commits"
    else:
        subject = f"commit {sources[0].change_id.hex()[:8]}"
        if include_descendants:
            subject += " and descendants"
    message = f"rebase {subject} {mode} {destination.change_id.hex()[:8]}"

    new_repo = tx.commit(message)
    _sync_working_copy(workspace, new_repo, settings)
    return new_repo


def squash(
    workspace: pyjj.raw.Workspace,
    repo: pyjj.raw.ReadonlyRepo,
    settings: pyjj.raw.UserSettings,
    source: pyjj.raw.Commit,
    use_destination_message: bool,
) -> pyjj.raw.ReadonlyRepo:
    """`jj squash` equivalent: moves `source` into its own single parent,
    always -- squash is inherently one source into one destination, so
    unlike `new_child`/`abandon`/`rebase` this never takes a list. Raises
    for a merge-commit source since plain `jj squash` does not infer a
    destination among several parents either.
    """
    if len(source.parent_ids) != 1:
        raise pyjj.JjError(
            "squash needs an explicit destination for a merge commit (not supported here yet)"
        )
    destination = repo.get_commit(source.parent_ids[0])
    tx = repo.start_transaction(settings)
    builder = tx.squash(source, destination)
    if builder is None:
        return repo
    if use_destination_message:
        message = destination.description
    else:
        message = destination.description or source.description
    builder.set_description(message)
    builder.write(repo)
    tx.rebase_descendants()
    commit_message = f"squash {source.change_id.hex()[:8]} into {destination.change_id.hex()[:8]}"
    new_repo = tx.commit(commit_message)
    _sync_working_copy(workspace, new_repo, settings)
    return new_repo


def duplicate(
    workspace: pyjj.raw.Workspace,
    repo: pyjj.raw.ReadonlyRepo,
    settings: pyjj.raw.UserSettings,
    commits: list[pyjj.raw.Commit],
) -> pyjj.raw.ReadonlyRepo:
    """`jj duplicate` equivalent: copies onto each commit's own original
    parents, leaving the originals (and the working copy) untouched --
    no `rebase_descendants()`/`_sync_working_copy()` needed.
    """
    tx = repo.start_transaction(settings)
    tx.duplicate(commits)
    if len(commits) > 1:
        message = f"duplicate {len(commits)} commits"
    else:
        message = f"duplicate commit {commits[0].change_id.hex()[:8]}"
    return tx.commit(message)


def split(
    workspace: pyjj.raw.Workspace,
    repo: pyjj.raw.ReadonlyRepo,
    settings: pyjj.raw.UserSettings,
    target: pyjj.raw.Commit,
    paths: list[str],
) -> pyjj.raw.ReadonlyRepo:
    """`jj split <paths>...` equivalent: `paths` (and everything under any
    of them) goes into a first commit keeping `target`'s original change
    id; everything else becomes a second commit, a child of the first with
    a fresh change id. Both halves keep `target`'s own description --
    editing each one's message separately isn't exposed here yet, the same
    gap `mutations.squash()` has for merge-commit sources.
    """
    was_wc = target.id == repo.resolve_single(settings, "@").id
    tx = repo.start_transaction(settings)

    first_builder = tx.split_selected(target, paths)
    first_builder.set_description(target.description)
    first = first_builder.write(repo)

    second_builder = tx.split_remainder(target, first)
    second_builder.set_description(target.description)
    second = second_builder.write(repo)

    if was_wc:
        tx.set_wc_commit(workspace.workspace_name, second.id)
    tx.rebase_descendants()
    new_repo = tx.commit(f"split commit {target.change_id.hex()[:8]}")
    _sync_working_copy(workspace, new_repo, settings)
    return new_repo


def restore_files(
    workspace: pyjj.raw.Workspace,
    repo: pyjj.raw.ReadonlyRepo,
    settings: pyjj.raw.UserSettings,
    from_commit: pyjj.raw.Commit,
    paths: list[str],
) -> pyjj.raw.ReadonlyRepo:
    """`jj restore --from <from_commit> <paths>...` equivalent: overwrites
    `paths` in the working copy with their content from `from_commit`,
    leaving `from_commit` untouched -- one transaction for the whole
    batch, not one per path, so it's a single undo-able operation.
    `into_commit` is always the current `@` -- the file browser this
    backs only ever restores into the working copy, never an arbitrary
    destination.
    """
    into_commit = repo.resolve_single(settings, "@")
    tx = repo.start_transaction(settings)
    builder = tx.restore(from_commit, into_commit, paths=paths)
    new_commit = builder.write(repo)
    tx.set_wc_commit(workspace.workspace_name, new_commit.id)
    tx.rebase_descendants()
    if len(paths) > 1:
        message = f"restore {len(paths)} files from {from_commit.change_id.hex()[:8]}"
    else:
        message = f"restore {paths[0]} from {from_commit.change_id.hex()[:8]}"
    new_repo = tx.commit(message)
    _sync_working_copy(workspace, new_repo, settings)
    return new_repo


def restore_operation(
    workspace: pyjj.raw.Workspace,
    repo: pyjj.raw.ReadonlyRepo,
    settings: pyjj.raw.UserSettings,
    target_op: pyjj.raw.Operation,
) -> pyjj.raw.ReadonlyRepo:
    """`jj op restore <target_op>` equivalent: makes the repo's view
    (bookmarks, heads, working copy, remote-tracking state) exactly
    `target_op`'s -- both portions, unlike `Transaction.restore_operation`'s
    `what` parameter which the op-log screen doesn't expose a way to
    split.
    """
    tx = repo.start_transaction(settings)
    tx.restore_operation(target_op)
    new_repo = tx.commit(f"restore to operation {target_op.id[:8]}")
    _sync_working_copy(workspace, new_repo, settings)
    return new_repo


def set_bookmark(
    workspace: pyjj.raw.Workspace,
    repo: pyjj.raw.ReadonlyRepo,
    settings: pyjj.raw.UserSettings,
    commit: pyjj.raw.Commit,
    name: str,
) -> pyjj.raw.ReadonlyRepo:
    """`jj bookmark set <name> -r <commit>` equivalent: point a (possibly
    new) local bookmark at `commit`. No working-copy sync needed -- this
    never touches the wc commit or registers a rewrite.
    """
    tx = repo.start_transaction(settings)
    tx.set_bookmark(name, commit.id)
    return tx.commit(f"set bookmark {name} to {commit.change_id.hex()[:8]}")


def undo(
    workspace: pyjj.raw.Workspace, repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings
) -> pyjj.raw.ReadonlyRepo:
    """`jj undo` equivalent."""
    tx = repo.start_transaction(settings)
    _undone_op, _restored_op, description = tx.undo()
    new_repo = tx.commit(description)
    _sync_working_copy(workspace, new_repo, settings)
    return new_repo


def redo(
    workspace: pyjj.raw.Workspace, repo: pyjj.raw.ReadonlyRepo, settings: pyjj.raw.UserSettings
) -> pyjj.raw.ReadonlyRepo:
    """`jj redo` equivalent, the complement of `undo()`."""
    tx = repo.start_transaction(settings)
    _undone_op, _restored_op, description = tx.redo()
    new_repo = tx.commit(description)
    _sync_working_copy(workspace, new_repo, settings)
    return new_repo


def arrange(
    workspace: pyjj.raw.Workspace,
    repo: pyjj.raw.ReadonlyRepo,
    settings: pyjj.raw.UserSettings,
    plan: list[PlanEntry],
) -> pyjj.raw.ReadonlyRepo:
    """Execute an arrange plan (`jj arrange`'s confirm step): reorder
    and/or abandon the planned commits, then rebase everything below
    them onto the result -- one transaction, undo-able as one
    operation, described "arrange revisions" like jj's own.

    Mirrors `RewritePlan::execute` in `cli/src/commands/arrange.rs`:
    the plan already runs parents-before-children
    (`ArrangeState.to_plan()`), each entry is abandoned outright or
    rebased onto its parents mapped through the rewrites so far (plus
    abandoned parents resolving to *their* parents, via
    `arrange_plan.resolve_parents` -- `MutableRepo::new_parents`),
    entries whose mapped parents match their current ones are skipped
    (`parents_changed`), and `rebase_descendants()` settles whatever
    sat below the plan.
    """
    tx = repo.start_transaction(settings)
    apply_arrange_plan(tx, repo, settings, plan)
    tx.rebase_descendants()
    new_repo = tx.commit("arrange revisions")
    _sync_working_copy(workspace, new_repo, settings)
    return new_repo


class ArrangeRefused(Exception):
    """Why `jj arrange` will not open, with jj's hint when it has one."""

    def __init__(self, message: str, hint: str | None = None):
        super().__init__(message)
        self.hint = hint


def arrange_targets(
    repo: pyjj.raw.ReadonlyRepo,
    settings: pyjj.raw.UserSettings,
    revset: str,
) -> tuple[ArrangeState, dict[str, pyjj.raw.Commit], list[pyjj.raw.Commit]] | None:
    """`cmd_arrange`'s setup before the TUI opens: the target set, its
    external parents and children, and the heads. `None` when the set
    is empty. Raises `ArrangeRefused` for a set with gaps; a revset
    error passes through as `pyjj.JjError`.
    """
    targets = repo.revset(settings, revset)
    if not targets:
        return None
    union = "(" + "|".join(c.id.hex() for c in targets) + ")"
    gaps = repo.revset(settings, f"connected{union} ~ {union}")
    if gaps:
        raise ArrangeRefused(
            "Cannot arrange revset with gaps in.",
            f"Revision {gaps[0].id.hex()[:12]} would need to be in the set.")

    commits = {c.id.hex(): c for c in targets}
    parents = {hex: [p.hex() for p in c.parent_ids]
               for hex, c in commits.items()}
    external: set[str] = set()
    for ps in list(parents.values()):
        for parent in ps:
            if parent not in parents:
                external.add(parent)
    for child in repo.revset(settings, f"children{union}"):
        hex = child.id.hex()
        if hex in parents:
            continue
        commits[hex] = child
        parents[hex] = [p.hex() for p in child.parent_ids]
        external.add(hex)
    for hex in sorted(external):
        if hex not in commits:
            commits[hex] = repo.get_commit(pyjj.raw.CommitId(hex))
            parents[hex] = [p.hex() for p in commits[hex].parent_ids]
    child_of = set()
    for ps in parents.values():
        child_of.update(ps)
    heads = [c.id.hex() for c in targets if c.id.hex() not in child_of]
    return ArrangeState(parents, external=external, heads=heads), commits, targets


def apply_arrange_plan(
    tx: pyjj.raw.Transaction,
    repo: pyjj.raw.ReadonlyRepo,
    settings: pyjj.raw.UserSettings,
    plan: list[PlanEntry],
) -> None:
    """`RewritePlan::execute`: abandon or reparent each entry in plan
    order. The caller rebases descendants and commits."""
    originals = {
        entry.id: repo.get_commit(pyjj.raw.CommitId(entry.id)) for entry in plan
    }
    rewritten: dict[str, str] = {}
    abandoned: dict[str, list[str]] = {}
    for entry in plan:
        original = originals[entry.id]
        if entry.abandon:
            tx.abandon_commit(original)
            abandoned[entry.id] = [p.hex() for p in original.parent_ids]
            continue
        mapped = resolve_parents(rewritten, abandoned, entry.parents)
        current = [p.hex() for p in original.parent_ids]
        if mapped == current:
            continue
        new_commit = (
            tx.rewrite_commit(settings, original)
            .set_parents([pyjj.raw.CommitId(hex) for hex in mapped])
            .write(repo)
        )
        rewritten[entry.id] = new_commit.id.hex()
