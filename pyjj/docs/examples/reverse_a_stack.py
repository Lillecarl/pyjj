# fixture: stack
"""Reverse a three-commit stack in one operation, then check the result.

The CTF challenge `flip` (pyjj-cli/challenges/c_flip.py), solution and
checker both, ported to `pyjj.next`.
"""

from pyjj import next as jj

repo = jj.open()
bottom, middle, top = reversed(repo.revs("main..@-").list())

with repo.transaction("reverse the stack") as tx:
    # Each `-r` rebase leaves the moved commit's children behind on its
    # old parent, so three moves reverse the line; `@` goes last.
    tx.rebase(revisions=top, onto="main")
    tx.rebase(revisions=middle, onto=top)
    tx.rebase(revisions=bottom, onto=middle)
    tx.rebase(revisions="@", onto=bottom)

# The checker: walk down from `@-` and compare.
walked = [repo["@-"]]
while len(walked) < 3:
    walked.append(walked[-1].parent)
print([c.subject for c in walked])
print(walked[-1].parent == repo.bookmarks["main"].target)
print(sorted(walked[0].tree) == sorted(top.tree))
print(not repo.revs("conflicts()"))
print(sum(op.description == "reverse the stack" for op in repo.operations()))
