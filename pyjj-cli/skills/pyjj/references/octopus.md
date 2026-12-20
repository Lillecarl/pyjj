# Octopus fork workflow

A fork kept as topic lanes joined by one octopus merge, with day-to-day work
on top of the merge. Read this when a repository has an `octopus` bookmark, or
when asked to move, squash or absorb work into a topic, start a topic, sync
topics with upstream, resolve conflicts between them, or export them as
patch series or PR branches.

## Shape

```
@          work commit: child of octopus. All new work starts here.
octopus    bookmark on an EMPTY merge whose parents are the topic tips
alpha beta gamma ...   topic bookmarks, one per lane
trunk()    the project's main (main@upstream), immutable
```

Setup, once per fork: pin `trunk()` to the project, because the fork's own
`main@origin` goes stale and jj's default `trunk()` may pick it:
```
pyjj config set --repo 'revset-aliases."trunk()"' 'main@upstream'
```
`upstream` here and below = the remote of the project itself. Some forks name
it `origin` and the fork remote something else: read `pyjj git remote list`
and use that name. The check reports a `trunk()` that is not on a remote
named `upstream`, when one exists.

**Build and test the octopus, never a lane alone.** The octopus with every
lane in it is what gets verified, also before a PR or a push. A lane alone is
never built, run on hardware, or given its own workspace for testing: in a
large project each lane build is a separate full rebuild. Two lanes where one
needs the other to work: stack them (H), and their PRs name each other.

- **Topic**: a bookmark on the last commit of its lane. A lane starts on
  `trunk()`, or on another topic when stacked (section H).
- **Octopus**: merge of every topic tip. Holds nothing but resolutions of
  conflicts between topics (H). Never squash, absorb or edit work into it.
- **Work commit**: `@`, a child of `octopus`. Finished work moves into a
  topic (recipes below), and `@` is empty again.

**Coming back to the work commit.** Before a recipe, note W:
`pyjj log -r @ --no-graph -T '{{ change_id_short }}'`. A recipe that leaves
`@` elsewhere ends with "back to W": `pyjj edit W` if W still exists and is
not the commit you moved, else `pyjj new octopus`. `pyjj new octopus` while W
holds unfinished work strands it; the check flags that.

Commands are `pyjj`, same flags as jj. `-T` takes Jinja (`{{ change_id_short }}
{{ subject }}`), not jj's template language. Copy revsets exactly.

## The check: run it first and last

```
pyjj python "$(dirname "$(pyjj skill path)")/scripts/octopus.py" check
```

Lists topics (and which are stacked), then PROBLEM and NOTE lines, each with
the command that fixes it. Ends `OK` (exit 0) or `NOT OK` (exit 1). It also
predicts: topics that conflict with each other, and the commits a sync would
conflict at (fetch first). Without `--fix` it writes nothing. `--json` for
machine output.
`check --fix` first applies the fixes that cannot lose work: an empty,
undescribed `@` off the octopus goes back on it, and stale workspaces with an
empty `@` are updated. Fixes marked `check --fix` are those.

Numbered files a build applies in order (`patches/0042-*.patch`, migrations):
`pyjj config set --repo pyjj.octopus.numbered-dirs '["patches"]'`. The check
then reports two lanes that add one number, and a lane number that trunk
already uses for another file (fetch first: upstream may have just taken it).

**What builds from the fork pins `octopus-good`, not `octopus`.** A sync
leaves the octopus conflicted for hours, and jj writes a conflict to git as
`.jjconflict-side-N/` trees. Opt in once: `pyjj bookmark create octopus-good
-r octopus`. Then each `check --fix` that ends `OK` with nothing conflicted
points it at a snapshot: a commit on the octopus's trunk base with the
octopus's tree, which no rewrite touches. Not a bookmark on the octopus
itself: jj moves every bookmark and tag on a rewritten commit. Push it with
the octopus.

A task is done when the check says `OK` and `@` holds only unfinished work.
NOTE lines never block `OK`; read them, act on the ones your task covers. Do
not filter them out (`grep -v NOTE`): a sync prediction or a landed lane is a
NOTE. Several bookmarks on one lane tip are one topic (`also pr/x`); bookmarks
outside the octopus share one NOTE.

## Commands: prefer them to the recipes

`octopus.py VERB` below = `pyjj python "$(dirname "$(pyjj skill path)")/scripts/octopus.py" VERB`.

| Task | Command | Recipe it replaces |
|---|---|---|
| Join existing topics in a new octopus | `octopus.py init A B ...` | `pyjj new A B ...; pyjj bookmark create octopus` |
| Finished commit becomes a new topic | `octopus.py lane NAME [-r X] [--onto TOPIC]` | D (H with `--onto`) |
| Finished commit goes on top of a topic | `octopus.py move TOPIC [-r X]` | C |
| Lanes as patch series for upstream or a build | `octopus.py export DIR [TOPIC...]` | J |
| Pairwise `integ/A-B` merges into the octopus | `octopus.py fold [--include MERGE]` | K |
| PR branch with upstream-only files; review fixes back into the lane | `octopus.py pr TOPIC [--adopt]` | J |
| Conflicts in generated files or counters, after a sync | `octopus.py resolve` | F |

Both:
- X defaults to `@` when it holds changes, else `@-` when `@` is empty
  (after `pyjj commit`). X must sit in `octopus..@`, be described, non-empty,
  not a merge.
- One operation. A rewrite that would newly conflict inside a lane is
  refused, nothing written. `lane` names the topics X applies cleanly onto:
  rerun with `--onto TOPIC`. `move` refused: X depends on another topic;
  stack TOPIC on it (H), then `move` again.
- A new conflict only in the octopus is written: two topics meet there.
  `octopus_conflicts` lists the files; resolve them in the octopus (H).
  `init` reports the same.
- Ends with `@` on the octopus. Stale workspaces with an empty `@` and no
  unsnapshotted edits are updated; others are listed with their fix.
- stdout: JSON (`ok`, `commit`, `octopus_conflicts`, `operation`, `restore`,
  `stale_updated`, `stale_left`, or `refused`). stderr: notes, including
  `undo: pyjj op restore ID`. Exit 1 on refusal. `--dry-run` writes nothing.

The recipes below stay as the manual fallback.

Before a rewrite, note `pyjj op log --no-graph --limit 1`; on any mess,
`pyjj op restore <id>` and start over. Most rewrites take `--dry-run`, which
reports `Would write N commits` and any new conflicts. A successful rewrite
prints nothing: run the check or `pyjj log -r 'trunk()::'` to see the result.

`pyjj diff -r octopus` shows what the octopus itself changes against the
merge of its topics: its resolutions, nothing else.

`init` describes the merge `octopus: A + B` (a push refuses an undescribed
commit) and leaves `@` on it. A bookmark only on a remote
(`octopus@origin`): `pyjj bookmark track octopus --remote origin`, not `init`.

## Recipes

X is the change id of the commit being moved; for the work commit it is `@`.

### A. Fixups to lines a topic already owns: absorb

```
pyjj absorb --into 'trunk()..octopus-'
```
Each hunk moves into the topic commit that last touched those lines. Hunks no
topic owns (new files, far-away lines) stay in `@`. The `--into` keeps
absorb out of the octopus. Without it, a line the octopus resolves would land
in the octopus.

### B. Squash changes into a topic's last commit

```
pyjj squash --from @ --into TOPIC PATH...     # only those paths
pyjj squash --from @ --into TOPIC             # everything in @
```
The octopus and `@` follow. `@` keeps what was not named.

### C. Move a finished commit onto a topic as its own commit

Describe it first if needed (`pyjj describe -r X -m "topic: what"`). One
command: `octopus.py move TOPIC`. By hand:
```
pyjj rebase -r X -A TOPIC --dry-run   # 0. "New conflicts would appear" here = X depends on another topic: do H first
pyjj rebase -r X -A TOPIC        # 1. insert after the topic's tip; the octopus re-points to X
pyjj bookmark set TOPIC -r X     # 2. the bookmark does NOT follow by itself
pyjj new octopus                 # 3. only if X was @; otherwise @ never moved
```
Use the change id for X in every step, not `@`: after step 1, `@` is X only
by accident.

### D. Start a new topic from a finished commit

One command: `octopus.py lane NAME`. By hand:
```
pyjj rebase -r X -d 'heads(::octopus & ::trunk())' # 1. onto the trunk the octopus has, beside the others
pyjj bookmark create NAME -r X                      # 2. name the topic
pyjj rebase -s octopus -d 'octopus-' -d NAME        # 3. add it to the merge, keeping the others
pyjj new octopus                                    # 4. only if X was @
```
Step 1 is not `-d 'trunk()'`: after a fetch, trunk is ahead of the octopus,
and a lane on it pulls upstream's new commits into the octopus. Upstream
comes in with a sync (E), not with a new lane.
Not `rebase -r X -A 'trunk()' -B octopus`: that slides X under every topic.
Step 3 is `-s`, not `-r`: `-r` leaves the octopus's children, `@` of every
workspace on it, behind on the old parents.

### E. Sync with upstream

```
pyjj git fetch --remote upstream                    # the remote trunk() names
pyjj rebase -b octopus -d 'trunk()' --skip-emptied  # every lane, the octopus and @ move together
```
Run the check after the fetch: it predicts the conflicts and the topics
upstream already has. Run it again after the rebase. `--skip-emptied` drops
commits upstream already has. `@` rides along with its unfinished work; an
empty `@` is replaced by a new one, which is expected. Conflicts: F. A topic
that landed: G.

### F. Resolve conflicts

A conflict spreads to every descendant. Fix only the oldest conflicted commit
of a lane; its descendants heal. Repeat until the check says OK:

```
pyjj log -r 'roots(conflicts())' --no-graph   # the commits to fix (the check names them too)
pyjj new <change id of one root>              # 1. a scratch commit on top of it (note W just before: a sync replaces an empty @)
# 2. edit each conflicted file in the working directory (below)
pyjj resolve --list                           # 3. "No conflicts found at this revision" (exit 2) = done
pyjj diff --git                               # 4. read it: only your resolution, no marker lines left
pyjj squash                                   # 5. fold the resolution into the conflicted commit
                                              # 6. back to W (see "Coming back"); squash left @ inside the lane
```

Editing a file: replace each block from `<<<<<<<` to `>>>>>>>` with the text
that should be there, and keep every line outside the blocks. Write the whole
corrected file with the file-editing tool; do not delete line ranges with
`sed`, which easily leaves half a block behind. A block in the default style:

```
<<<<<<< conflict 1 of 1
+++++++ <commit> "<subject>" (rebase destination)
<one side's text, as is>
%%%%%%% diff from: <commit> ...
\\\\\\\        to: <commit> ...
-<line the other side removed>
+<line the other side added>
>>>>>>> conflict 1 of 1 ends
```
Apply the `%%%%%%%` diff to the `+++++++` text and keep the result. An
octopus conflict has one `%%%%%%%` block per further topic; apply each. Every one
of those lines, the `\\\\\\\` one too, goes. `pyjj file show` refuses a
conflicted file; read it from the working directory after step 1. The check
flags marker lines that a resolution left behind, and notes a lane commit
that lacks lines it added before the rebase: a resolution that kept one
side. Read the interdiff it names; put back what the lane still needs (I).

**Files a resolver settles: generated files, counters.** A generated file
is regenerated, never merged by hand. Declare a command per glob, once:
```
pyjj config set --repo pyjj.octopus.resolvers '["gen/*.json = make schemas", "tests/FLOOR = scripts/floor.py"]'
octopus.py resolve --dry-run      # the oldest root, and the paths no resolver covers
octopus.py resolve                # settle root after root; stops at the first that needs you
```
Each root is checked out as `@`; the command runs in the workspace root
with `$OCTOPUS_PATH` (the file; it may hold conflict markers), and for a
two-sided conflict `$OCTOPUS_BASE`, `$OCTOPUS_LEFT`, `$OCTOPUS_RIGHT` (files
with each side). It must leave the file resolved. One operation per root;
`@` ends where it began. The check says `pyjj.octopus.resolvers cover every
path` on roots it can settle, and an octopus that regenerates a covered
file gets a NOTE, not a PROBLEM.

**Never `pyjj resolve --tool :ours` or `:theirs` during a sync.** They take
one side's whole file and drop upstream's other changes to it.

If the only conflicted commit is the octopus, two topics touch the same
lines: H.

### G. A topic landed upstream

After E with `--skip-emptied`, the landed topic's commits are gone and its
bookmark sits on trunk. The check reports it. Then:
```
pyjj simplify-parents -r octopus     # drop the parent that is now part of trunk
pyjj bookmark delete TOPIC
```
If upstream changed it before landing, leftovers may remain: inspect
`pyjj log -r 'trunk()..TOPIC'`, `pyjj abandon` what upstream already has, then
run the two commands above.

A landed topic that collided with another (its resolution lived in the
octopus, H): the collision now sits in the other topic's lane, against trunk.
Read the old resolution first (`pyjj diff -r octopus` before the sync), resolve
the lane with it (F). The octopus's copy is then stale; the check says so:
```
pyjj restore --changes-in octopus PATH...   # drop the stale resolution
```

### H. Two topics touch the same lines

Signs: the octopus is the only conflicted commit (the check prints `the
octopus is conflicted, its topics are not`), or `init`, `lane` or `move`
report `octopus_conflicts`, or moving a commit onto a topic would conflict
on that topic alone (then only stacking helps).

**Independent topics only collide in text: resolve in the octopus.** The
default. Each topic stays as it is and goes upstream on its own. Do not
change a topic's content just to avoid the collision.
```
# 1. @ an empty child of the octopus: the conflicted files are on disk, go on.
#    @ holds work: note W, then pyjj new octopus
# 2. edit each conflicted file (F, steps 2-4)
pyjj squash          # 3. the resolution goes into the octopus; @ is empty on it again
# 4. only if you noted W: pyjj edit W
```
The resolution is made once. jj re-applies it on every later rewrite: move,
lane, squash into a topic, sync. Only a commit that changes the resolved
lines again brings the conflict back, small: the resolution against the new
text. Resolve it the same way. The check notes `the octopus resolves
conflicts ...`; `pyjj diff -r octopus` shows the resolution.

Only resolutions go in the octopus. The check flags any other path it
changes, and absorb keeps out of it through `--into 'trunk()..octopus-'`.

**The later topic needs the earlier one to work: stack it.**
```
pyjj rebase -s 'roots(trunk()..LATER)' -d EARLIER   # LATER's lane now starts on EARLIER's tip
```
Resolve any conflict this leaves in LATER's lane (F), then continue the recipe
(for example C onto LATER). The octopus may keep EARLIER as a parent too. The
check prints `stacked on EARLIER`. Cost: LATER can go upstream only after
EARLIER, and every LATER commit gets a new commit id (a pushed LATER must be
force-pushed; ask the user).

### I. Change a commit inside a lane, in place

With `pyedit` on PATH (its skill has the script API), edit X without
checking it out:
```
pyjj status                          # pyedit -r refuses a working copy with unrecorded edits
pyedit -r X -s edit.py               # dry run: prints the diff
pyedit -r X -s edit.py --apply       # amends X; descendants, the octopus and @ rebase
```
`@` stays where it is; the octopus keeps its resolutions. pyedit names each
commit left conflicted: resolve the oldest of those the edit caused (F).
It prints `restore with: pyjj op restore ID`.

### J. Export lanes: patch series and PR branches

```
octopus.py export DIR [TOPIC...]     # default: every octopus topic
```
Writes `DIR/<topic>/0001-*.patch ...` (`git format-patch`) and
`DIR/<topic>/series` (apply order), plus `DIR/export.json` (same as stdout).
Each lane is rebased onto today's `trunk()` first, in a trial that writes
nothing, so every series applies with `git am` on trunk alone. A stacked lane's
series applies after the series of the lane it stacks on (`on` in the JSON).
That is a text check, not a test: still build only the octopus.

- Exit 1 when a lane would conflict on trunk: it is listed in `stale` and gets
  no series. Fix: sync and resolve (E, F), export again.
- `collide` lists lanes that conflict with each other. Each series still
  applies alone; their resolution lives only in the octopus, so a consumer
  applying both needs it too. Upstream, the second to land resolves it.
- A lane is a branch: its PR branch is the topic bookmark itself, or
  `up/TOPIC` when upstream wants files the fork does not carry (a changeset
  entry, a release note). Then:
  ```
  pyjj config set --repo pyjj.octopus.pr-only '[".changeset/*"]'   # once: the PR-only globs
  octopus.py pr TOPIC                  # up/TOPIC on the lane tip
  pyjj new up/TOPIC -m "TOPIC: changeset"; write the files; pyjj bookmark set up/TOPIC -r @
  ```
  `up/TOPIC` is the lane plus that tail, never a copy: every rewrite and sync
  carries the tail along. A review fix committed on `up/TOPIC` (any path not
  PR-only): the check reports it, `octopus.py pr TOPIC` moves it into the
  lane and so into the octopus. An older `up/TOPIC` copy on trunk: `pr TOPIC
  --adopt` rebuilds it on the lane with its PR-only files and lists the other
  files the copy had otherwise; carry what the lane needs, then abandon the
  copy.
- Sync first, then push the PR branch (`pyjj git push --remote origin -b
  up/TOPIC`; ask the user before pushing). A stacked lane's PR targets the
  lane below it.

### K. Fold pairwise integration merges into the octopus

Older forks resolved collisions in pairwise merges (`integ/A-B`) under the
octopus. Resolutions belong in the octopus (H); `export` refuses a lane
holding a merge.
```
octopus.py fold --dry-run            # what folds, the new parents, what stays and why
octopus.py fold                      # one operation; deletes the folded merges' bookmarks
```
The octopus keeps its tree; its parents become the lane tips the merges
joined, and their resolutions become the octopus's own diff. A merge stays
when:
- a lane commit builds on it: that lane needs both sides; stack it on one
  (H) if it really needs only one;
- another commit builds on it (a workspace's `@`, an old branch): move or
  abandon that first, then fold again;
- it changes paths no conflict explains (lane work): move them into a topic,
  or `--include MERGE` and squash them out of the octopus afterwards (the
  check names them).

The deleted bookmarks stay on the remote until pushed.

## Several agents at once

Each agent gets its own workspace with `@` on the octopus:
`pyjj workspace add --name NAME -r octopus PATH`. Every recipe rewrites the
octopus, so the other workspaces go stale; any pyjj command there says so.
Measured in the lab:

- Work the stale workspace had already snapshotted (it ran any pyjj command
  after editing) comes through `pyjj workspace update-stale` intact.
- Work it had not snapshotted ends up in a divergent sibling of `@`, and
  the files leave the disk. Nothing is lost: run the check, which names the
  sibling and gives `pyjj squash --from <commit id> --into @`.

So: run `pyjj status` after editing files, before another agent may
rewrite, and run the check after every `update-stale`.

The check lists stale workspaces. One whose `@` is empty and whose files hold
no unsnapshotted edits is a PROBLEM: `check --fix` updates it, allowed from
any workspace since nothing can be lost. `lane` and `move` do this themselves. Any
other stale workspace is a NOTE: leave it to its owner.

## After rewriting

`pyjj bookmark list` shows rewritten topics as ahead and behind their
`@origin` copy. That is expected until they are pushed. Pushing rewrites the
fork's published branches: ask the user first.
