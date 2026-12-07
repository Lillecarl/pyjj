pyjj
====

pyjj is Jujutsu as a Python library. jj's own CLI is fixed at compile
time; pyjj lets a script, a workflow or a hook do what jj does, in
Python, without a rebuild.

.. warning::

   This layer is provisional. It is how the design on these pages is
   tested, and it can change without notice. It still writes through
   `pyjj.session`, the older layer, which goes away once this one has
   what it lacks (see :doc:`design`).

There are two layers:

- **`pyjj`**, the layer for scripts: repositories, revsets, commits
  and transactions as Python objects. Start here.
- **`pyjj.raw`**, the layer everything stands on: jj_lib's types, one
  to one. Every `pyjj` object leads down to it with ``.raw``.

.. toctree::
   :maxdepth: 2

   guide
   design
   api
