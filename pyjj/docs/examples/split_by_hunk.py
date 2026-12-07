# fixture: stack
import pyjj

repo = pyjj.open()

# "wire them up" mixes documentation with code. Each changed region
# is a Hunk; pick them with ordinary Python.
tip = repo["@-"]
for hunk in tip.hunks():
    print(hunk.path, hunk.kind, f"new lines {hunk.new.start}-{hunk.new.stop - 1}")

docs = [hunk for hunk in tip.hunks() if hunk.path.endswith(".md")]

with repo.transaction("separate the docs") as tx:
    first, second = tx.split(tip, hunks=docs, message="document the calculator")
    tx.describe(second, "wire the parser and lexer together")

for commit in repo.revs("main..@-"):
    print(commit.subject, [change.path for change in commit.diff()])
