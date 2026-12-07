# fixture: topics
"""Put this workspace's work on top of trunk, then move trunk to it.

A port of croshome's `pyjj wf land` (plain mode) to `pyjj.next`.
"""

import sys

from pyjj import next as jj


def land(repo: jj.Repo, onto: str = "main") -> int:
    trunk = jj.bookmark(onto)
    if onto not in repo.bookmarks:
        return fail(f"No such bookmark: {onto}")
    if not repo.working_copy.is_empty:
        return fail("The working copy has changes. Commit them first, then land.")
    if repo.revs(trunk & "conflicts()"):
        return fail(f"{onto} itself is conflicted; resolve it first.")

    stack = repo.revs("@-").since(trunk).list()
    for commit in stack:
        if not commit.subject:
            return fail(f"Commit {commit} has no description; describe it first.")
    tip = repo.bookmarks[onto].target
    roots = repo.revs("@").since(trunk).roots()
    moves = any(root.parents != (tip,) for root in roots)
    shared = repo.revs("@-").since(trunk) & jj.Revset("working_copies() ~ @").ancestors()
    if moves and shared:
        return fail(f"Commit {shared.first()} is under another workspace's working copy.")

    try:
        with repo.transaction(f"land onto {onto}") as tx:
            if moves:
                tx.rebase(branch="@", onto=trunk)
            if stack:
                tx.bookmarks[onto] = "@-"
    except jj.ConflictError as e:
        return fail(f"Your work conflicts with {onto}: {', '.join(e.change_ids)}.")

    print(f"Landed {len(stack)} commit(s); {onto} is now at {repo.bookmarks[onto].target}.")
    return 0


def fail(message: str) -> int:
    print(f"Error: {message}", file=sys.stderr)
    return 1


repo = jj.open()
status = land(repo)
for commit in repo.revs("::main ~ root()"):
    print(commit.subject)
sys.exit(status)
