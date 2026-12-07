API reference
=============

.. currentmodule:: pyjj.next

Opening
-------

.. autofunction:: open

.. autoclass:: Repo
   :members:

Revsets
-------

.. automodule:: pyjj.next.revset
   :no-members:

.. currentmodule:: pyjj.next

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

.. autoclass:: FileChange
   :members:

.. autoclass:: ChangeKind
   :members:
   :undoc-members:

.. autoclass:: Bookmark
   :members:

.. autoclass:: Operation
   :members:

Changing
--------

.. autoclass:: Transaction
   :members:

.. autoclass:: Bookmarks

.. autoclass:: MutableBookmarks

Errors
------

.. autoexception:: PyjjError
.. autoexception:: ConflictError
