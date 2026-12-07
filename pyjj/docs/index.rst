pyjj
====

pyjj is Jujutsu as a Python library. jj's own CLI is fixed at compile
time; pyjj lets a script, a workflow or a hook do what jj does, in
Python, without a rebuild.

.. warning::

   `pyjj.next` is provisional. It is how the design on these pages is
   tested, and it can change without notice until it replaces
   `pyjj.Repo`.

There are two layers:

- **`pyjj.next`**, the layer for scripts: repositories, revsets,
  commits and transactions as Python objects. Start here.
- **`pyjj_bindings`**, the layer everything stands on: jj_lib's types,
  one to one. Every `pyjj.next` object leads down to it with ``.raw``.

.. toctree::
   :maxdepth: 2

   guide
   design
   api
