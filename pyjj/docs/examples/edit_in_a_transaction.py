# fixture: stack
from pyjj import next as jj

repo = jj.open()
parser, lexer = repo["subject('add parser')"], repo["subject('add lexer')"]

with repo.transaction("fold the lexer into the parser") as tx:
    # `parser` was read before the block; after the squash rewrites it,
    # passing it again names its new version.
    tx.squash(lexer, into=parser)
    tx.describe(parser, "add parser and lexer")
    tx.bookmarks["main"] = parser

# The block is one operation, and `repo` reads after it.
print(repo.operation.description)
for commit in repo.revs("::@- ~ root()"):
    print(commit.subject, sorted(commit.tree.under("src")))
print(repo.bookmarks["main"].target.subject)
