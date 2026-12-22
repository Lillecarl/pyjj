# Scripting, graph reshapes and extensions (pyjj-only)

jj has none of these.

## Python API and `pyjj python`

`pyjj python [-c cmds | script.py | -]` runs Python with `pyjj`,
`pyjj_bindings` and `repo` bound. `repo` is a `pyjj.Repo` open on `-R`, not
snapshotted (`repo.snapshot()` does it); `--no-repo` leaves it `None`.
Arguments after the script name reach it as `sys.argv[1:]`, option-shaped
ones too. Outside `pyjj python`: `pyjj.open(path)` (snapshots).

- Reads: `repo["@-"]` one `Commit` (`RevisionError` if none or several),
  `repo.get(rev)` or `None`, `repo.revs("trunk()..@")` a lazy `Revset`
  (iterate, `.count()`, `.one()`, `.graph()`, `|`/`&`/`-`), `repo.bookmarks`,
  `repo.tags`, `repo.operations()`, `repo.at(op)`.
- `Commit`: `id`, `change_id`, `subject`, `description`, `author`,
  `parents`/`parent`, `is_empty`, `has_conflict`, `tree` (a mapping of path
  to bytes; `.text(path)`), `diff()`, `hunks()`, `conflicts()`.
- `repo.transaction("msg")`: one block is one transaction. A clean exit
  commits it as one operation and reloads `repo`; any exception discards
  it, nothing written. Verbs use jj's names: `squash(rev, into=)`,
  `describe`, `new`, `commit`, `split`, `rebase(..., onto|after|before)`,
  `abandon`, `duplicate`, `absorb`, `restore`, `revert`, `resolve`, `edit`,
  `track`/`untrack`; bookmarks: `tx.bookmarks["main"] = rev`, `del`.
- Revisions inside a block resolve through the transaction (`tx["@-"]`,
  `tx.revs(...)`), which sees the block's own writes.
- `transaction(..., allow_conflicts=, allow_immutable=, allow_nonff=)`:
  without them, a block that introduces a conflict, touches an immutable
  commit or moves a published trunk backwards is discarded.
- `tx.restore(...)` rewrites in place, `tx.revert(...)` appends.
- Details the API lacks: `.raw` on `Repo`, `Commit` and `Transaction` gives
  the binding object; `pyjj.Repo.from_raw(workspace, settings)` goes back up.
- Remotes: `repo.fetch("origin")` and `repo.push("main")` are their own
  operations. `push` takes jj's forms (`bookmarks`, `tags=`, `revisions=`,
  `changes=`, `named={name: rev}`, `tracked=`, `all=`, `deleted=`,
  `allow_*`, `dry_run=`) and returns `Pushed` (`updates`, `pushed`,
  `rejected` refs, `skipped` reasons). A named bookmark jj will not push
  raises `pyjj.PushRefused`, nothing sent. Push hooks run.
- Async: `pyjj.open_async()`; same names, awaited (`await commit.parent`),
  `async with repo.transaction(...)`.

Prefer one block over several CLI calls when several rewrites belong together,
and prefer scripting over templates for structural questions (walk
`repo.revs(...).graph()`, read `commit.tree`).

```
pyjj python - <<'EOF'
with repo.transaction("tidy the stack") as tx:
    tx.squash("@", into="@-")
    tx.describe("@-", message="the whole change")
EOF
```

## Reshape via DOT graph

`pyjj log -r '<revset>' --dot --dot-key change_id -T '{{ subject }}' > base.dot`
exports the shape. Edit edges, then:

- `pyjj graph plan base.dot`: prints the rebases, writes nothing. Read it.
- `pyjj graph apply base.dot`: all-or-nothing; a new conflict or an immutable
  commit drops the whole reshape unwritten (`--allow-conflicts`,
  `--ignore-immutable` override). `--dry-run` reports, exit 1 if it would
  conflict. On success prints `Restore with: pyjj op restore <id>`.

Every step is a rebase, plus abandonment: a node with `abandon="true"` is
dropped and its children re-pointed at its parents. A graph cannot create
commits, so merges and reverts come from commands or a script; `--dot`
export verifies the result.

Key on change ids (`--dot-key change_id`): a rewrite replaces a commit id, and
the old one still resolves, to the obsolete predecessor. File order is
topological, parents first; cycles are refused.

`--dot` also reads topology better than the ASCII graph, which can draw a
wrong edge almost identically to the right one:
`pyjj log -r 'all()' --dot -T '{{ subject }}'`.

## Extensions: identity hooks, workflows and command hooks

`pyjj.extensions` (config, list of `.py` paths, `~` expanded) names files
imported once per run. `--config 'pyjj.extensions=["x.py"]'` loads one for a
single run.

- `pyjj.identity(fn)`: `fn(ctx)` returns `pyjj.Identity(name, email,
  signing_key, signing_backend, sign_behavior)`, a `{config key: value}` dict,
  or `None` (next hook). `ctx`: `remotes` (name to fetch URL),
  `workspace_root`, `repo_path`, `settings`. Runs when a repository loads, as
  a layer under `--config`. A raising hook fails the command, nothing written.
  Rewrites keep a commit's author; new commits, committer and signature use
  the hook's answer. No hook on `git init`/`clone`.
- `class X(pyjj.Workflow)`: `name`, `help`, `add_arguments(parser)`,
  `run(repo, args) -> int | None` (`repo` a snapshotted `pyjj.Repo`); `self.pyjj(repo, *argv)` runs a pyjj
  command in-process. `pyjj wf` lists them, `pyjj wf NAME ...` runs one.
  Metavars `REVSET`/`BOOKMARK`/`REMOTE` complete like pyjj's own.

### Hooks

Decorators (or plain calls on a lambda). Each `fn(ctx)`; every `ctx` has
`settings`, `workspace`, `workspace_root`, `workspace_name`, `repo_path`,
`remotes`, `command` (argv list; `None` inside `repo.transaction()`).
`settings`/`workspace` are binding objects; repositories are read-only
`pyjj.Repo` views, commits `pyjj.Commit`, `.raw` for bindings.

| hook | runs | may refuse | ctx extras |
| --- | --- | --- | --- |
| `pyjj.before_write` | before every CLI write and `repo.transaction()` commit | yes | `description`, `base` (`Repo`), `after` (`PendingRepo`), `bookmark_changes`, `written`, `hidden` (`Commit` lists), `refusable` |
| `pyjj.after_write` | after the operation is written | no | same; `after` is a `Repo` at the new operation |
| `pyjj.pre_push` | `git push`, before sending (also under `--dry-run`) | yes | `repo` (`Repo`), `remote`, `updates` (`PushUpdate(name, old, new, kind)`: `CommitId` or `None`, kind `bookmark` or `tag`); runs once per remote, `dry_run` |
| `pyjj.post_push` | after the push | no | same, plus `pushed`, `rejected` (ref names) |
| `pyjj.workspace_added` | after `workspace add` checked out | no | new workspace's fields, `repo`, `source_root` |

```python
@pyjj.before_write
def no_wip_on_main(ctx):
    main = ctx.after.bookmarks.get("main")
    if main and main.target.subject.startswith("WIP"):
        return f"main would point at {main.target.short_change_id}, still WIP"
    return None
```

- `PendingRepo` reads like `Repo` (`revs`, `[...]`, `get`,
  `working_copy`, `bookmarks`, `tags`; no graph, no verbs). It ends when
  the hooks return: read inside the hook. Kept `Commit`s keep their fields.
- A written merge whose parents the same write made cannot answer
  `is_empty`/`diff` inside `before_write` (`PyjjError`); `after_write` can.

- Refuse: return a string. The command fails with `Refused by extension
  hook NAME: ...`, nothing written; `repo.transaction()` raises
  `pyjj.HookRefusal`. `None` passes.
- A raising hook fails the command. After a post hook, the operation
  stays written.
- `refusable` false (fetch, import, pull, track, push's own record): a
  refusal only warns, since the remote already moved.
- Hooks do not fire for pyjj commands a hook itself runs.
- Not hooked: the working-copy snapshot, `workspace add/rename`,
  `op abandon`, `op integrate`, `sparse`, `git init`/`clone`.
