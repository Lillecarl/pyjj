# fixture: stack
import pyjj

repo = pyjj.open()

# A revset is a query. Iterating it asks the repository.
for commit in repo.revs("main..@-"):
    print(commit.short_change_id, commit.subject)

# One commit, by any revset that names exactly one.
tip = repo["@-"]
print(tip.author.name, tip.author.timestamp.isoformat())
print(tip.parent.subject)

# What the commit changes, and what its files hold.
for change in tip.diff():
    print(change.kind, change.path)
for stat in tip.diff_stats():
    print(f"{stat.path} +{stat.added} -{stat.removed}")
print(tip.tree.text("src/main.py"), end="")
print(sorted(tip.tree.under("src")))
