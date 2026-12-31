Design
======

This page records the decisions behind `pyjj`'s Pythonic layer, the alternatives
each one was weighed against, and the evidence for the choice. The
evidence is real scripts written against the existing layer and
ported to this one. They are croshome's ``land`` workflow (plain mode)
and two agent CTF scripts from ``pyjj-cli/challenges``: ``flip``,
solution and checker, and ``report``. The ports are in the
:doc:`guide`, and they run in the test suite.

Where we start
--------------

pyjj already had a high-level layer, `pyjj.session.open` with
`pyjj.session.Repo` and `pyjj.session.Atomic`. It covered writing well. A block
is one operation, policy is enforced, and failures discard. Reading was
where it stopped: every read returns a binding object, so a script
works with the bindings the moment it asks a question. In the ports,
that showed as:

- ``repo._repo.get_commit(commit.parent_ids[0])`` to walk to a parent
  (c_flip). The private attribute is the only way there.
- ``repo.revset(...)[0].id`` and ``root.parent_ids != [on_trunk]`` to
  compare commits through their binding ids (land).
- A hand-written ``_quote`` to put a bookmark name into a revset, and a
  ``_short`` to print a commit (land).
- ``block.transaction.revset(repo.settings, ...)``, which returns bare
  ids, to ask the block a question after it changed something (land,
  lines 197-198).
- ``mark.target_ids[0]`` and a ``callable(description)`` guard to read
  bookmarks (c_report).

**Decision: evolve, do not replace.** `pyjj` wraps
`pyjj.session` for everything with policy in it: the snapshot, the
immutability and conflict refusals, the fast-forward check, the
extension hooks, the git export and the checkout after a block. That
code holds most of the bugs the suite has found, and a second copy
would have to find them again. What `pyjj` adds is the reading side
and the argument handling. The policy code stays underneath, and
moves to a private module once `pyjj.session` has no other users.

The alternatives were to change `pyjj.session.Repo` in place, or to write a new
implementation. Changing it in place alters the return type of every
read, and the scripts that use it today would keep running against
objects with a different shape. A new implementation duplicates the
policy.

Namespace
---------

**Decided: `pyjj` is the Pythonic layer, and `pyjj.raw` is the
bindings.**

.. code-block:: text

   pyjj            open, Repo, Transaction, Commit, Revset, ids, errors,
                   Workflow and the hook decorators
   pyjj.raw        every name of pyjj_bindings, unchanged
   pyjj.hunk       hunk specs
   pyjj.graph      DOT export, graph plan and apply (target)
   pyjj._policy    private: the refusals, hooks, git export, checkout
                   (target)

The module name matches the attribute: ``commit.raw`` is a
``pyjj.raw.Commit``. `pyjj_bindings` stays importable, but nothing
needs that name.

`pyjj` does not star-import the bindings. Seven names exist in both
layers (`Commit`, `CommitId`, `ChangeId`, `Operation`, `Signature`,
`Transaction`, `Bookmark`), and a star import lets one layer's name
replace the other's without a word. `JjError` is the exception: both
layers raise it, so `pyjj.JjError` is the binding class itself.

`pyjj.session` does not survive as a third layer. Its policy code
moves to `pyjj._policy`, under the new `Repo` and `Transaction`.

The alternatives were a permanent subpackage for the Pythonic layer,
which breaks nothing but gives the default path the longer name and
two types called `Commit`; and different names in one namespace
(`pyjj.Change` beside `pyjj.Commit`), which say nothing about which
layer a type belongs to.

Done so far: `pyjj` and `pyjj.raw` as above, `pyjj.hunk`, and
`pyjj.session` spelled out at every call site. The graph modules keep
their names (`graph_dot`, `graph_layout`), and `pyjj.session` stays
public until the new layer has parity. `pyjj.open_async` and the
async classes live in `pyjj.aio` and are exported from `pyjj`.

Two layers, and moving between them
-----------------------------------

Every wrapper has ``.raw``, the binding object it wraps. That is the one
down-cast, and it is the same word everywhere. `Repo` also gives
`workspace` and `settings`, because a binding call often needs all
three. The up-cast is `Repo.wrap`, which accepts a binding `Commit`,
`CommitId` or `Operation`, and `Repo.from_raw`, which builds a
repository from a loaded `Workspace`.

Considered and rejected:

- Delegating unknown attributes to the raw object with
  ``__getattr__``. It makes the two layers look like one. A call
  then returns a binding object with no sign that it did, and the type
  checker cannot follow it.
- A ``from_raw`` class method on each type. A binding `Commit` cannot
  answer ``parents`` or ``is_empty`` alone: it needs the repository it
  came from. So the up-cast belongs on the repository, which supplies
  that context.

`pyjj.session` has three different down-casts (``Repo.workspace``,
``Repo.settings``, ``Atomic.transaction``) and no public route to the
`ReadonlyRepo`. One word for all of them is the change.

What a `Commit` is
------------------

**A snapshot: one commit id, and a value.** Two `Commit` objects with
the same id are equal and hash the same. Commits go in sets and serve as
dict keys. `str(commit)` is jj's one-line form. Rewriting makes a
new commit, as it does in jj: `describe` returns a new `Commit` with
the same change id and a new commit id.

The alternative was a handle on the *change*, which re-resolves on
every read. It reads well in a transaction. Everywhere else it means a
commit printed on one line can show different content on the next,
and a set of commits can change size by itself. jj itself
identifies commits by commit id in everything it prints.

The cost of the snapshot shows inside a transaction. A verb replaces
commits that the script still holds. Passing a stale commit back to
`describe` would rewrite the old version, and the change would become
divergent. This is the bug the current layer's notes record. So
**transaction verbs follow a `Commit` to its change's current
version** (`Transaction._follow`). The script gets what it reads as,
and refusals remain where guessing is unsafe: a change that was
abandoned, or that became divergent, raises `PyjjError` and asks for
the revision again. Revset *strings* resolve against the transaction
already, so ``"@-"`` after a squash names the squashed result.

Following applies where the transaction receives the commit: verb
arguments, `tx[...]`, `tx.revs(commit)` and bookmark assignment. It
does not apply in two places, and both are tested:

- A commit inside a composed expression, such as
  ``tx.revs(jj.Revset("x") | commit)``, is its commit id. An
  expression is text, and the text names one commit.
- `Commit.revs` belongs to the repository or block the commit was
  read from. A commit read before the block therefore answers from
  before it. Inside a block, ask the block: ``tx.revs(commit)``.

What a `Revset` is
------------------

**A query, evaluated on each use.** `repo.revs(...)` builds one, and
iterating it, `bool()`, `count()`, `one()` and `first()` evaluate it.
Inside a transaction that is what makes a revset built before a verb
answer correctly after it. The cost is that ``if revs: for c in revs:``
evaluates twice; `Revset.list` keeps one result.

A `Revset` has no ``__len__``. `list()` asks an iterable for its
length as a size hint before it iterates, so with ``__len__``,
``list(revs)`` evaluated the query twice. A test counts the
evaluations. `Revset.count` makes the cost visible at the call.
``__bool__`` stays, because ``if repo.revs(...):`` is the most common
question in the ported scripts and it costs one evaluation.

Considered and rejected:

- Eager lists, as today. Simple, but inside a block they are stale
  after the next verb, which is the stale-read bug in another form.
- A result cached on first use. It is stale in the same way, and
  harder to see.

Strings stay first class: every argument that takes a revision takes
jj's revset text, as the CLI does. The builder does not replace them.
It is for two things strings do badly. Quoting: `symbol` and `bookmark`
put a name from data into a revset as one name. Composition: `|`,
`&`, `-` and methods such as `Revset.since` and `Revset.roots`.
They write jj syntax, so `str(revset)` is always the jj expression.

**Not streaming.** The bindings return a whole list, so a `Revset` is
iterable, not lazy at the level of commits. Streaming needs a binding
iterator that holds a borrow of the repository across Python calls,
which is the same problem `Bisector` has. It is not done, and nothing
here pretends it is.

Names and arguments
-------------------

**jj's vocabulary, at the pinned release.** An agent that knows the CLI
reads `tx.squash("@", into="@-")` without a manual. jj 0.48's help for
``rebase``, ``squash``, ``split`` and ``revert`` documents
``-o/--onto``. ``-d`` and ``--destination`` still parse, as hidden
aliases (checked against the pinned binary). `pyjj.session` says
``destination``; this one uses the documented name.

Where a jj flag name is a Python keyword, the argument takes a
trailing underscore: `Transaction.restore` takes ``from_`` for
``--from``, as `ReadonlyRepo.interdiff` already does. It is not
``source``, which `Transaction.rebase` uses for ``-s``.

`Transaction.rebase` takes keyword-only arguments: one of
`revisions`, `source` or `branch` (``-r``/``-s``/``-b``) and one of
`onto`, `after` or `before` (``-o``/``-A``/``-B``). Today's
``whole_branch=True`` turned out to mean ``-s``, not ``-b``, and
``land`` worked around that by computing the roots itself. Naming
each mode as jj does removes the trap.

The message is positional where it is the point of the call:
`tx.describe("@-", "message")`, `tx.commit("message")`.

**`transaction`, not `atomic`.** jj_lib, databases and Python
programmers already use the word, and the result is one entry in the
operation log.

Context managers and lifetimes
------------------------------

`Repo.transaction` is a context manager because it owns something: the
open jj transaction, which the block's exit writes or discards. After
the block, the `Transaction` refuses further use.

`Repo` is not a context manager. It holds no lock and no handle that
needs closing. ``with pyjj.session.open() as repo:`` does nothing on
exit, and syntax that suggests cleanup where none happens misleads.

`open` snapshots the working copy by default, as every jj command does.
A script that reads before its first transaction otherwise sees `@` as
the last command left it. ``snapshot=False`` opts out.

Async
-----

**Decided: a separate `AsyncRepo` facade**, as httpx has ``Client``
and ``AsyncClient``. ``await pyjj.open_async()`` gives one. Each
object is then entirely one colour, so a script cannot mix the two by
accident, and its revsets offer ``async for``. A transaction runs on
its own pinned thread, as `pyjj.session.Repo.atomic_async` already
does, because a binding `Transaction` must stay on the thread that
created it.

Properties that do IO stay properties on the sync `Commit`:
`Commit.parents`, `Commit.parent`, `Commit.is_empty`,
`Commit.short_id` and `Commit.short_change_id` read the commit store
or the index. On `AsyncCommit` they stay properties whose value is
awaited: ``await commit.parent``. Field reads (`Commit.id`,
`Commit.description`, `Commit.author`) are free and stay attributes on
both.

**Built: awaitable properties, not methods.** The plan was
``await commit.parent()``. A property keeps the sync spelling, so
porting a script is adding ``await``. Its value refuses a truth test,
so ``if commit.is_empty:`` without ``await`` raises `TypeError`; as a
method, the bound method is always true and the mistake passes
silently. Methods stay coroutines, so they still work with
``create_task`` and ``start_soon``.

`AsyncRevset` refuses ``if``, ``for`` and ``in`` for the same reason,
and has `AsyncRevset.exists`, ``async for`` and `AsyncRevset.contains`.
Assigning a bookmark cannot be awaited, so the block has
`AsyncTransaction.set_bookmark` where `Transaction` has
``tx.bookmarks[name] = rev``.

Refs, graph rows and `Absorbed` are generic over the commit they
carry, so a value an `AsyncRepo` hands out holds `AsyncCommit`, never a
`Commit` whose properties would block.

The binding transaction may be freed only on its own thread, and
commits a block returned outlive that thread. A `Transaction` therefore
drops its binding transaction when the block ends, and a write outside
a block (`AsyncRepo.fetch`, `AsyncRepo.undo`) runs on a short-lived
thread of its own, which cuts its frames from an error before the error
reaches the event loop. `AsyncTransaction.run` is the way down: a
function gets the sync `Transaction` on the block's thread.

The alternatives were ``_async`` siblings on every method, as the
bindings and `pyjj.session` have, which puts both colours on one
object and turns the sync API's properties into methods; and no async
API at all, which leaves an async caller such as pyjjui on the
bindings' ``_async`` methods.

Hooks and workflows
-------------------

Hooks and workflows are where scripts meet pyjj most.

**Built: a workflow and ``pyjj python`` get a `Repo`.** `Workflow.run`
gets one snapshotted by the command, with ``--config`` and the
identity hooks applied. The ``repo`` in ``pyjj python`` is the same
`Repo` without the snapshot, so a script that only reads writes no
operation.

**Built: hook contexts carry repositories to read.**
`WriteContext.base`, ``after`` once written, and `PushContext.repo` are
read-only `Repo` views; ``written`` and ``hidden`` are `Commit` lists;
``.raw`` still reaches the bindings. Before the write, ``after`` is a
`PendingRepo`: the transaction's state with `Repo`'s read names and no
verbs, so one hook body serves both points, and a hook judges a write
without adding to it. It ends when the hooks return. A binding
transaction may be freed only on the thread that made it, and a hook
may keep its context, so the view must not keep the transaction alive.

Contexts are built from binding objects and wrap on first read, so a
hook that reads only ``description`` costs nothing, and the CLI's
``_finish``, `Repo.transaction` and `pyjj.aio` build them alike.

`IdentityContext` stays as it is: it runs while settings are still
being decided, before a repository is loaded with them.

One limit carries over from the bindings: a commit reads its diff from
the repository the write started from. Inside a block, or in
``before_write``, a read that walks commits the same write made raises
`PyjjError`: ``is_empty``, ``diff`` and ``diff_stats`` of a merge whose
parents it made, and ``annotate`` of any commit it made. ``evolution``
raises inside a block for every commit, since the block's rewrites
reach the operation log only when it ends. Each reads after the block,
and in ``after_write``.

Not covered yet
---------------

`pyjj` now has everything `pyjj.session` had: `Transaction.absorb`, ``hunks=`` on
`Transaction.squash` and `Transaction.split`,
``restore_descendants=`` on `Transaction.abandon`, and
`Revset.graph` for `jj log`'s rows. pyjjui does not use `pyjj.session`:
it works on `pyjj.raw` directly.

Every command the bindings reach has a verb here, and ``.raw`` is for
details, not for gaps.

Conflicts read as `Conflict` values with jj's marker text, and
`Transaction.resolve` takes that text back edited, or keeps one side
(``take=``). The marker text is the interface on purpose: it is what a
person or an agent already edits in a working copy, and a partial edit
leaves the rest conflicted, as there. Each will get the same treatment: a real
script first, then the shape it asks for.

The rarer rewrites
------------------

`Transaction.fix`, `Transaction.parallelize`, `Transaction.set_executable`,
`Transaction.sign`, `Transaction.unsign`, `Transaction.run_each`,
`Transaction.metaedit`, `Transaction.simplify_parents`,
`Transaction.next`, `Transaction.prev` and `Repo.converge` follow one
rule: the decision lives in a pyjj module the CLI calls too
(`pyjj.fix`, `pyjj.parallelize`, `pyjj.signing`, `pyjj.run`,
`pyjj.converge`, `pyjj.metaedit`, `pyjj.simplify`, `pyjj.movement`), so
the two cannot drift apart. Porting
each one from jj's source found the CLI wrong somewhere, and each
finding is a parity scenario.

**Where jj asks, the API takes an argument.** ``jj converge`` prompts
for an author, a description or parents when its heuristics cannot
decide; `Repo.converge` takes them as keywords, and `ConvergeRefused`
names the ones it needs. ``jj fix`` runs external tools; `Transaction.fix`
runs the configured ones by default, and ``fixer=`` replaces them with a
Python function. ``jj run`` runs a command; `Transaction.run_each` takes
an argv or a function. ``jj next`` asks which commit to take when
several qualify; `Transaction.next` takes ``choose=``, a function that
picks one. ``jj bisect run`` checks each revision out and runs a
command; `Repo.bisect` takes an argv or a function, and with
``check_out=False`` a function reads each commit itself and the search
writes no operation.

**A commit is written once.** jj rewrites the targets of ``metaedit``
and ``simplify-parents`` and everything after them in one walk, parents
first, so a target under another target gets one new version.
Rewriting each target and rebasing after it writes the lower one twice:
the commit ids agree, but evolog shows the extra version.
`pyjj.metaedit` and `pyjj.simplify` walk the way jj does.

`Transaction.run_each` is not called ``run``: `AsyncTransaction.run`
already names the way down to the synchronous transaction, and the async
facade keeps the sync names.

`Repo.converge` is a `Repo` verb, not a `Transaction` one. The
binding reads divergence from a `ReadonlyRepo`, and inside a block that
would be the state before the block's own writes.

**File content goes in as a mapping.** ``jj file edit`` opens an editor
on one path; `Transaction.write_files` takes what the editor would have
saved, for any number of paths, and writes them in one rewrite. A
mutable ``commit.tree[path] = ...`` was the other candidate. It reads
well, but each assignment would be its own rewrite, and evolog would
show one version per file. `Repo.untrack` is a `Repo` verb for the same
reason as `Repo.converge`: it changes the working copy, which a block
does not own until it exits.

Refs, remotes and the past
--------------------------

**Bookmarks and tags are mappings; remote bookmarks are keyed by a
pair.** ``repo.remote_bookmarks["main", "origin"]`` is jj's
``main@origin``. A pair keeps the two halves apart without parsing a
``name@remote`` string, which a name containing ``@`` would make
ambiguous; `RemoteBookmarks.on` gives one remote's bookmarks by name,
and `str()` of a remote bookmark is jj's spelling. A mapping read from
a `Repo` asks the repository on each use, so one held across
`Repo.reload` answers from the newer operation.

**Renaming moves the ref, not a commit id.** `MutableBookmarks.rename`
gives the new name the old one's target as it is, so a conflicted
bookmark stays conflicted under its new name, and each remote that
tracked the old name tracks the new one. Setting the new name to the
old one's commit cannot express either. `MutableBookmarks.advance` is
``jj bookmark advance``: it refuses to move a bookmark backwards or
sideways, where ``tx.bookmarks[name] = rev`` moves it anywhere.

**`Repo.get` is `None` only when nothing is named.** A revision that
names several commits, an ambiguous id prefix and a revset that does
not parse still raise: those are mistakes, not absences. jj reports an
unknown symbol as an error rather than an empty set, and its message
is the only way to tell that case from an ambiguous prefix, so `get`
reads the message.

**A ref passed as a revision names the ref, not its old target.** A
`Bookmark`, `Tag` or `RemoteBookmark` becomes jj's exact-name lookup,
so one held across a block's verbs names where the ref points by then.
A `Commit` follows its change for the same reason. A list may mix
strings, commits and refs; anything else is a `TypeError` that lists
what a revision can be.

**"Not exactly one commit" is one error.** `Repo[...]`, `Repo.get`
with several, a verb's revision argument, `Revset.one`,
`Commit.parent` and a conflicted ref's `target` all raise
`RevisionError`, a `PyjjError` that is also a `LookupError`. jj's own
"doesn't exist" for an unknown symbol becomes one too where one commit
is needed, chained to jj's error so its wording survives. A revset
that does not parse, or an ambiguous id prefix, stays jj's error: those
are mistakes in the expression, not a count.

**`Repo.fetch` is its own operation, not a transaction verb.** `jj git
fetch` is one, and a fetch may move or rewrite what a remote holds, so
the conflict and fast-forward refusals that guard a block do not apply
to it. It loads a fresh workspace first: the binding caches a
workspace's Git remotes for its lifetime, so a remote added after
`open()` was invisible to the old one.

**`Repo.push` is one too, and shares the CLI's planner.** `pyjj.push`
holds jj's selection and refusals -- which bookmarks a request names,
what each moves on the remote, the commits jj will not publish -- and
both ``pyjj git push`` and `Repo.push` call it, so the two cannot
disagree. The plan and the ``pre_push`` hooks run before any
transaction opens; the block only sends and records. A bookmark named
outright that jj will not push raises `PushRefused`; one a bulk form
picked is skipped and named in `Pushed.skipped`, where jj warns. A
push Git rejects in full writes no operation, as in jj.

**A mirror is synced to a state, not sent the same push.**
`pyjj.mirror` reads what the remote and the mirror hold and moves the
difference, after every `Repo.push` to a remote that ``pyjj.mirrors``
names. A replayed push would leave a mirror behind for good once it
missed one, because the next push has nothing left to send. The remote
itself is read, not this repository's last fetch, so a stale clone
cannot move a mirror back. A mirror is a URL and no jj remote: a
``main@mirror`` would be either immutable or shown as deleted.

**`Repo.add_workspace` returns the new workspace's `Repo`.** It
shares `pyjj.workspaces` with ``pyjj workspace add``: the default
parents from ``revsets.workspace-add``, the Git worktree, the sparse
patterns and the ``.wscopy`` copy. The CLI words what that module
returns; `Repo` runs the ``workspace_added`` hooks itself. A
`WorkspaceRef` from `Repo.workspaces` passed as a revision is jj's
``NAME@``.

**`Repo.at` is a pinned view.** It reads the repository as an earlier
operation left it, jj's ``--at-op``, and refuses every verb that would
move it or write through it.

Hunks
-----

**A hunk is a value you choose with Python.** `Commit.hunks` yields
`Hunk` records, and ``hunks=`` takes any iterable of them, so a
selection is a comprehension over fields the record names: path,
kind, text, line ranges. The selection itself runs through
`pyjj.hunk`, the engine behind ``pyjj hunk``, so the CLI and a script
choose identically.

`Hunk.id` hashes the hunk's lines and three lines of context, not its
position. A hunk read before a verb rewrote the commit still selects
its region, which is the hunk-level form of a `Commit` following its
change.

Considered and rejected:

- The binding's ``{path: [index]}`` map. An index is a position in
  one diff, so a rewrite earlier in the block can make it name a
  different region without any error.
- A selection builder (``commit.select().path(...).hunk(...)``). It
  adds a vocabulary for what a list comprehension already says.

Not covered: line-level selection inside a hunk, which ``pyjj hunk``'s
``new``/``old`` specs do. A `Hunk` could grow it as ``hunk.lines(...)``
once a script asks for it.

Found on the way
----------------

`pyjj.session.Atomic.abandon` keeps the bookmarks on an abandoned commit and
moves them to its parent. That is jj_lib's default, and ``jj abandon``
does the opposite: it deletes them unless ``--retain-bookmarks`` is
given. `Transaction.abandon` follows jj, and takes
``retain_bookmarks``. `pyjj.session.Atomic` still has the bug, and so does
everything built on it.
