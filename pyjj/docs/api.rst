API reference
=============

.. currentmodule:: pyjj

Opening
-------

.. autofunction:: open

.. autofunction:: init

.. autofunction:: clone

.. autoexception:: CreateRefused

.. autoclass:: Repo
   :members:

.. autoexception:: ConvergeRefused

Revsets
-------

.. automodule:: pyjj.revset
   :no-members:

.. currentmodule:: pyjj

.. autoclass:: Revset
   :members:
   :special-members: __iter__, __len__, __bool__

.. autofunction:: symbol
.. autofunction:: bookmark
.. autofunction:: quote

Values
------

.. autoclass:: Commit
   :members:

.. autoclass:: Tree
   :members: text, under

.. autoclass:: CommitId
   :members:

.. autoclass:: ChangeId
   :members:

.. autoclass:: Signature
   :members:

.. autoclass:: Version
   :members:

.. autoclass:: AnnotatedLine
   :members:

.. autoclass:: Verification
   :members:

.. autoclass:: SignatureStatus
   :members:
   :undoc-members:

.. autoclass:: FileChange
   :members:

.. autoclass:: ChangeKind
   :members:
   :undoc-members:

.. autoclass:: FileKind
   :members:
   :undoc-members:

.. autoclass:: FileStat
   :members:

.. autoclass:: Whitespace
   :members:
   :undoc-members:

.. autoclass:: Hunk
   :members:

.. autoclass:: Conflict
   :members:

.. autoclass:: HunkKind
   :members:
   :undoc-members:

.. autoclass:: GraphRow
   :members:

.. autoclass:: Edge
   :members:

.. autoclass:: EdgeKind
   :members:
   :undoc-members:

.. autoclass:: Bookmark
   :members:
   :inherited-members:

.. autoclass:: Tag
   :members:
   :inherited-members:

.. autoclass:: RemoteBookmark
   :members:
   :inherited-members:

.. autoclass:: RemoteTag
   :members:
   :inherited-members:

.. autoclass:: WorkspaceRef
   :members:

.. autoclass:: Operation
   :members:

.. autoclass:: AbandonedOperations
   :members:

.. autoclass:: OperationDiff
   :members:

.. autoclass:: ChangeEdit
   :members:

.. autoclass:: RefMove
   :members:

.. autoclass:: RefState
   :members:

Changing
--------

.. autoclass:: Transaction
   :members:

.. autoclass:: Bookmarks

.. autoclass:: Tags

.. autoclass:: RemoteBookmarks
   :members: on

.. autoclass:: RemoteTags
   :members: on

.. autoclass:: Remote
   :members:

.. autoclass:: Fetched
   :members:

.. autoclass:: Imported
   :members:

.. autoclass:: Exported
   :members:

.. autoclass:: Pushed
   :members:

.. autoclass:: PushUpdate
   :members:

.. autoclass:: Mirrored
   :members:

.. autoclass:: MirrorUpdate
   :members:

.. autoexception:: PushRefused

.. autoexception:: RemoveRefused

.. autofunction:: pyjj.workspace_status.read

.. autoclass:: pyjj.workspace_status.Status
   :members:

.. autoclass:: pyjj.workspace_owner.Owner
   :members:

.. autoexception:: pyjj.workspace_clean.SettingError

.. autoclass:: pyjj.workspace_clean.Decision
   :members:

.. autoclass:: pyjj.workspace_clean.Action
   :members:
   :undoc-members:

.. autoclass:: pyjj.workspace_clean.Reason
   :members:
   :undoc-members:

.. autoclass:: MutableBookmarks
   :members: rename, advance

.. autoclass:: MutableTags

.. autoclass:: Absorbed
   :members:

.. autoclass:: Fixed
   :members:

`Transaction.fix` runs the configured tools through `pyjj.fix`, which
also works on its own: read the tools, match a file, run the chain.

.. autoclass:: pyjj.fix.Tool
   :members:

.. autoclass:: pyjj.fix.ToolRun
   :members:

.. autoexception:: pyjj.fix.ConfigError

.. autofunction:: pyjj.fix.configured

.. autofunction:: pyjj.fix.matched_paths

.. autofunction:: pyjj.fix.run

.. autoclass:: Ran
   :members:

.. autoclass:: RunResult
   :members:

.. autoexception:: RunFailed

`Transaction.run_each` is ``jj run``. It is not called ``run`` because
`AsyncTransaction.run` already names the way down to the synchronous
transaction. Its loop is `pyjj.run.execute`, which yields each
revision's outcome as it finishes:

.. autofunction:: pyjj.run.execute

.. autoclass:: pyjj.run.Outcome
   :members:

`Transaction.parallelize` moves commits by `pyjj.parallelize.plan`, which
reads ids only and can be called on its own:

.. autofunction:: pyjj.parallelize.plan

.. autoclass:: pyjj.parallelize.Plan
   :members:

`Transaction.next` and `Transaction.prev` land on what
`pyjj.movement.target` names, a revset in jj's own language:

.. autofunction:: pyjj.movement.target

`Repo.bisect` is ``jj bisect run``. It ends with a `Bisected`, and
`pyjj.bisect.search` is its loop, which the CLI drives too:

.. autoclass:: Bisected
   :members:

.. autoclass:: BisectOutcome
   :members:

.. autofunction:: pyjj.bisect.search

.. autoexception:: pyjj.bisect.PreconditionFailed

`Transaction.metaedit` and `Transaction.simplify_parents` write through
one walk each; the CLI calls the same functions:

.. autoclass:: pyjj.metaedit.Edit

.. autofunction:: pyjj.metaedit.rewrite

.. autofunction:: pyjj.simplify.plan

.. autofunction:: pyjj.simplify.reparent

.. autoclass:: PendingRepo
   :members:

Async
-----

.. automodule:: pyjj.aio
   :no-members:

.. currentmodule:: pyjj

.. autofunction:: open_async

.. autofunction:: init_async

.. autofunction:: clone_async

.. autoclass:: AsyncRepo
   :members:
   :undoc-members:
   :special-members: __getitem__

.. autoclass:: AsyncTransaction
   :members:
   :undoc-members:
   :special-members: __getitem__

.. autoclass:: AsyncCommit
   :members:
   :undoc-members:

.. autoclass:: AsyncRevset
   :members:
   :undoc-members:
   :special-members: __aiter__

.. autoclass:: AsyncTree
   :members:
   :undoc-members:
   :special-members: __getitem__

Errors
------

.. autoexception:: PyjjError
.. autoexception:: ConflictError
