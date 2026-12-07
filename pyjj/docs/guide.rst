Guide
=====

Every example on this page runs in the test suite, from the repository
named on its first line, and the output shown is what it printed
there.

Reading a repository
--------------------

`open` finds the repository around the current directory and
snapshots the working copy, as every jj command does. A revset is a
query: `repo.revs(...)` builds one, and iterating it asks the
repository. `repo[...]` is the one commit a revset names.

.. literalinclude:: examples/read_a_stack.py
   :language: python
   :lines: 2-

.. literalinclude:: examples/read_a_stack.out
   :language: text

A change id prints as short as the repository allows, which in a
repository this small is one character, as `jj log` highlights it.

Changing it
-----------

A `with repo.transaction(...)` block is one jj operation. Verbs use
jj's names and jj's arguments. Revisions inside the block resolve
against the block, and a `Commit` read earlier follows its change to
the version the block has now.

.. literalinclude:: examples/edit_in_a_transaction.py
   :language: python
   :lines: 2-

.. literalinclude:: examples/edit_in_a_transaction.out
   :language: text

All or nothing
--------------

An exception inside the block discards it. There is nothing to undo
afterwards: no operation was written.

.. literalinclude:: examples/failed_block.py
   :language: python
   :lines: 2-

.. literalinclude:: examples/failed_block.out
   :language: text

From a coroutine
----------------

`pyjj.open_async` gives an `AsyncRepo`, with the same names awaited.
Methods are coroutines, and the properties that read the repository
are awaited too: ``await commit.parent``. jj's work runs in worker threads,
so the event loop keeps running, and reads can run side by side. A
transaction runs on a thread of its own, from its snapshot to its
commit.

.. literalinclude:: examples/async_stack.py
   :language: python
   :lines: 2-

.. literalinclude:: examples/async_stack.out
   :language: text

An awaitable property refuses ``if`` without ``await``, so
``if commit.is_empty:`` raises `TypeError` instead of always passing.

A workflow: land
----------------

A port of a real workflow, which rebases the work under `@` onto trunk
and moves trunk to it. Names that come from data go through
`bookmark()`, so a bookmark called `a|b` stays one name.

.. literalinclude:: examples/land.py
   :language: python
   :lines: 2-

.. literalinclude:: examples/land.out
   :language: text

Reshaping: reverse a stack
--------------------------

Each rebase in the block names a commit read before the block began,
and each one follows to that change's current version.

.. literalinclude:: examples/reverse_a_stack.py
   :language: python
   :lines: 2-

.. literalinclude:: examples/reverse_a_stack.out
   :language: text

A report
--------

Ids are strings and bookmarks are a mapping, so data goes to JSON as
it is.

.. literalinclude:: examples/bookmark_report.py
   :language: python
   :lines: 2-

.. literalinclude:: examples/bookmark_report.out
   :language: text

Moving hunks
------------

`Commit.hunks` lists a commit's changed regions, file by file, as
`Hunk` values: the path, the kind of change, the lines on each side
and the text. Choosing some is a list comprehension. `split` and
`squash` take the chosen ones as ``hunks=``, beside or instead of
``paths=``.

.. literalinclude:: examples/split_by_hunk.py
   :language: python
   :lines: 2-

.. literalinclude:: examples/split_by_hunk.out
   :language: text

A hunk's `id` hashes its lines and their context, so a hunk read
before a verb rewrote the commit still selects the same region.
`absorb` does the choosing itself: each change goes to the ancestor
that last touched those lines.

Going down a layer
------------------

Each object's ``.raw`` is the binding object it wraps, from
`pyjj.raw`, and `Repo.wrap` turns a binding object back into a `pyjj`
one. A
transaction's ``.raw`` is the binding `Transaction`, and what is done
through it is written or discarded with the block.
