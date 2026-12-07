# fixture: stack
import anyio

import pyjj


async def main() -> None:
    repo = await pyjj.open_async()

    # `async for` evaluates the revset; a read that asks the store is awaited.
    async for commit in repo.revs("main..@-"):
        parent = await commit.parent
        print(f"{commit.subject} (on {parent.subject})")

    # Reads run in worker threads, so several can run at once.
    stack = await repo.revs("main..@-").list()
    changed: dict[pyjj.AsyncCommit, list[str]] = {}

    async def files(commit: pyjj.AsyncCommit) -> None:
        changed[commit] = sorted(change.path for change in await commit.diff())

    async with anyio.create_task_group() as tg:
        for commit in stack:
            tg.start_soon(files, commit)
    for commit in stack:
        print(commit.subject, changed[commit])

    # A block's verbs are awaited. It is still one operation, or nothing.
    async with repo.transaction("retitle the tip") as tx:
        await tx.describe("@-", "wire the parser to the lexer")
    print(repo.operation.description, "->", (await repo["@-"]).subject)


anyio.run(main)
