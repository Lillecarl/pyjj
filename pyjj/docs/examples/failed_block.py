# fixture: stack
from pyjj import next as jj

repo = jj.open()
before = repo.operation.id

try:
    with repo.transaction("half a job") as tx:
        tx.describe("@-", "renamed")
        raise RuntimeError("something went wrong")
except RuntimeError as e:
    print(e)
    print(*e.__notes__, sep="\n")

# Nothing was written: same operation, same description.
print(repo.reload().operation.id == before)
print(repo["@-"].subject)
