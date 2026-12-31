# Workspaces (jj's term for Git worktrees)

A workspace is a working copy with its own `@`, sharing the repository (commits,
operation log) with the other workspaces. Use one per parallel task so edits never
collide in one working copy.

## Creating

```bash
pyjj --no-pager workspace add --name ws1 /path/to/new/workspace
pyjj --no-pager workspace add --name ws1 ../ws1 --revision main
```

- `--name`: default is the directory's basename.
- Default `@` is a sibling of the current `@` (same parents, not the same commit).
  `-r/--revision` (repeatable, several make a merge) branches it off those revisions.
- `--sparse-patterns copy|full|empty`: default copies the current workspace's patterns.
- The destination must not exist or must be empty (error otherwise, also for a forgotten workspace's directory).
- A colocated repo gets a Git worktree for the new workspace (`--colocate` /
  `--no-colocate`). Config `pyjj.colocate-workspaces` (pyjj only) sets the default:
  `true` always makes one, also from a non-colocated repo; `false` never does.
- pyjj-only `.wscopy` (root of the current workspace, `.gitignore` syntax): after
  the checkout, matching paths the new checkout lacks are copied in
  (`CLAUDE.local.md`, local settings). Copy, not symlink; modes kept; symlinks copied
  as links; a matched directory copied whole. stderr `Copied from .wscopy: ...`.
  `--no-wscopy` skips it. Anchor patterns (`/CLAUDE.local.md`): one without a `/`
  walks the whole tree (25 s in a 1.2M-entry tree).

## Listing / locating

```bash
pyjj --no-pager workspace list                  # name: path, @ change id, commit id, description
pyjj --no-pager workspace root                  # current workspace
pyjj --no-pager workspace root --name ws1
```

- Where the repository has a `trunk()`, each row ends in pyjj's own note:
  `[316 behind develop, changed 4 days ago, owner fp4 (ended)]`. Behind: trunk commits
  the workspace lacks. Changed: commit time of `@` or its parents. Owner: the agent
  session that last wrote there (Claude Code session name, or `PYJJ_OWNER`); absent
  when no recorded session wrote there. `(ended)`: no longer running. JSON and `-T`
  have `behind`, `changed`, `owner`.
- Something wrong in another workspace: message its owner. Owner ended or absent:
  tell User; the workspace still is not yours to change or remove.
- `pyjj log` default and `builtin_log_compact` mark each `@` as `<name>@` (`default@`);
  `builtin_log_oneline` does not.
- Revsets reference another workspace's working copy as `<name>@`:
  `pyjj log -r 'ws1@'`, `pyjj diff -r 'ws1@'`.

## Working across workspaces from one place

All workspaces share the repo, so another workspace's `@` is readable from anywhere:

```bash
pyjj --no-pager log -r 'ws1@' --no-graph -T '{{ description }}'
pyjj --no-pager diff --git -r 'ws1@'
```

Read only. Never manipulate another workspace: no rewrite of its `@` or any mutable
ancestor of it (`describe`, `squash`, `rebase`, `abandon`, `absorb`), no `-R <other
path>`, `update-stale` or `forget` on it. That workspace belongs to whatever works in
it, and its files go **stale** (below). This holds from every workspace, `default`
included.

Exceptions: Agent is the sole agent owner of both workspaces (this session created or
took over both, and no other session works in either), or User asks for that exact
rewrite. Uncertain ownership is not ownership.

## Staleness and `pyjj workspace update-stale`

A workspace is stale when another workspace changed its `@` and its files on disk no
longer match. Measured on pyjj and jj 0.47:

| Rewrite from elsewhere | Effect here |
| --- | --- |
| Move a bookmark this workspace follows (`main`) | Nothing visible. `@` stays put, now off `main`. |
| Change only a description of `@` or an ancestor | Not stale. Unsnapshotted edits survive. |
| Change the tree of `@` or an ancestor (rebase onto other content, squash into) | Stale. Every command here, `pyjj status` included, fails until `pyjj workspace update-stale`. |
| Same, with unsnapshotted edits on disk | `update-stale` leaves `@` divergent: the edits sit in the older commit, `@` is a sibling without them. The files look lost. |
| `pyjj -R <this path> ...` | Runs as this workspace: snapshots first, so edits survive. Still a rewrite of someone else's `@`. |

Recovery:

```bash
pyjj --no-pager workspace update-stale
```

The stale error text says `jj workspace update-stale`; run it as `pyjj`.
`update-stale` on a fresh workspace prints "Attempted recovery, but the working copy is
not stale." Divergent `@` afterwards: `pyjj log -r 'change_id(<id>)'` shows both
commits; the older one holds the edits.

## Removing a workspace

```bash
pyjj --no-pager workspace forget ws1     # name required
pyjj --no-pager workspace remove ws1     # forget + delete the directory
```

- `forget` only drops the repo's record, and the colocated Git worktree link. The
  directory and its files stay. Commands run inside it then fail: jj prints `No working
  copy.`; pyjj prints a Python traceback ending in `KeyError: '<name>'` (pyjj differs
  from jj here; bug reported).
- The directory is orphaned. `workspace add` at that path refuses (non-empty). Delete
  it yourself if unwanted.
- `remove` snapshots the workspace's working copy into a commit first, then deletes the
  directory. It cannot remove the main workspace.
- Both are undoable with `pyjj undo`. Undoing a `forget` restores the record, undoing a
  `remove` does not restore the directory.
- `pyjj workspace forget` with no name is a usage error; jj forgets the current
  workspace (pyjj differs from jj here; bug reported). Name it, or run `forget` from
  another workspace. Before forgetting a workspace with unfinished undescribed work,
  check `pyjj status` there.

## Cleaning up finished workspaces (pyjj only)

```bash
pyjj --no-pager workspace clean            # list what would go, and why
pyjj --no-pager workspace clean --force    # remove it
```

- Removes workspaces whose work is in `trunk()`. Prefer it over `workspace remove`, which
  checks none of the following.
- Keeps: `@` or its parent newer than `--grace` (default 7d, config
  `pyjj.workspace-clean.grace`), unrecorded changes, a process using the directory,
  unmerged work, and files jj does not have (ignored, too large).
- `untracked files: ...` names those files. No commit holds them: read them, move out what
  matters, then `--untracked`. Never add `--untracked` to get past the message unread.
- Files that are rebuilt: `pyjj config set --repo pyjj.workspace-clean.rebuildable
  '["gen/"]'` (`.gitignore` syntax), added to the built-in caches.
- `--older-than 30d` also removes unmerged workspaces; their commits stay under an
  `archive/<name>` bookmark.
- An idle agent in another session is invisible to the process check. Do not lower
  `--grace` in a repository other agents use.

## Read-only workspaces (pyjj only)

`pyjj config set --workspace pyjj.read-only true`, run inside a workspace, makes it a
mirror nobody works in. There:

- Writes fail: `Error: This workspace is read-only (`pyjj.read-only`).` Fix: `pyjj
  workspace add <path>` and work there. Do not lift the setting to get past it.
- Reads work, record nothing, and warn when files on disk differ from `@`.
- `pyjj workspace update-stale` works while the files are unchanged.
- From another workspace, `repo.move_workspace("default", "main")` (Python API) puts it
  on a new empty `@` and checks the files out. Refuses when it has changes.

## Renaming

```bash
pyjj --no-pager workspace rename new-name    # renames the current workspace
```

## Landing a workspace

Landing = a workspace's finished commits enter `main`. Every workspace lands its
own work, `default` included, with one command:

```bash
pyjj commit -m '<message>'   # only commits land
pyjj wf land                 # onto the bookmark trunk() names, else main; --onto <bookmark>
```

**Landed = published.** Any workspace's next push of `main` carries these commits
to the remote. Before landing, make the content, comments and commit messages
final, private details included. After landing, change them only with a new commit
on top, pushed or not.

`croshome/home/pyjj/land.py`: fetch `main` from its remote (offline: a warning, and
it goes on), rebase every root of `main..@` onto `main`
(`pyjj rebase -b @ -d main`), then move `main` to `@-`. The move is forward, so
pyjj's fast-forward guard passes it. Only the local bookmark moves. Landings in
one repository take turns (a lock in the shared repo directory): a second one
prints `Waiting for another land...` and goes on after.

Generated commits (a lock naming its parent's hash): repo config
`pyjj.land.generated` (revset) and `pyjj.land.generate` (command). `land` then
drops those commits from `main..@-`, rebases, runs the command in the workspace
root, and moves `main` on top of what it committed. Never run the generator
before `land` by hand, and never resolve a conflict between two generated
commits: land regenerates them. `pyjj config get pyjj.land.generate` shows
whether a repository has one.

Refusals, each writing nothing:

- `@` has changes and no commit is there to land, or the repository generates
  commits: commit first. Otherwise changes in `@` stay uncommitted, move along, and
  are named in the output (`Not landed, still uncommitted in @: ...`).
- a commit in `main..@-` has no description, is conflicted or is divergent.
- the rebase would rewrite a commit under another workspace's `@` (it would go
  stale). Land the shared base from the workspace that owns it, or ask User.
- the rebase introduces a conflict (`Your work conflicts with main: <ids>`): the
  conflict is real. `pyjj rebase -b @ -d main`, resolve in this workspace's own
  commits until `pyjj log -r 'conflicts()'` is empty, land again.
- the generate command fails: the work stays rebased, `main` stays; fix, land
  again.

Nothing to land: it moves `@` onto `main` and stops. That is how a workspace,
`default` included, catches up after another one landed. Run it in the workspace
itself, never with `-R` on someone else's.

**Held = off limits.** `pyjj workspace list` gives each workspace's `@`. A bookmark on
another workspace's `@` or `@-` is held by that workspace. No workspace moves, sets,
deletes or rewrites a bookmark another workspace holds, nor another workspace's `@`
or its mutable ancestors (exceptions above). `main` moves only through
`pyjj wf land`: never `bookmark set main` by hand, also when a repository's
`AGENTS.md`/`CLAUDE.md` finish steps say so.

Then push `main` if the repository lands by pushing (its own `AGENTS.md` or
`CLAUDE.md` says).

Report position exactly: "landed, `main` at <change-id>", or "on top of `main`
(`main` not moved)", never "on `main`".

When the task is over, `pyjj workspace forget` the workspace.

## One workspace per parallel task

```bash
pyjj --no-pager workspace add --name task-a /tmp/proj-task-a --revision main
pyjj --no-pager workspace add --name task-b /tmp/proj-task-b --revision main
# work in each directory; when done in one:
cd /tmp/proj-task-a && pyjj --no-pager commit -m 'feat: task a'
```

Every workspace's commits are visible from every other (one repo). To combine two
workspaces' work without leaving either directory:

```bash
pyjj --no-pager new -m 'merge: combine task a and b' 'task-a@-' 'task-b@-'
```

Verified against pyjj v0.1.0-b02afea and jj 0.47.
