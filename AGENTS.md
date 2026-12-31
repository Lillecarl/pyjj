# pyjj workflow

Python bindings, CLI, and TUI for Jujutsu (jj), split into four projects.
This used to live inside the jj monorepo itself (`~/Code/jj`); it was moved
out to its own repo so each project's Nix build could be genuinely
self-contained (its own directory *is* its Nix `src`, full stop) instead of
filtering a shared monorepo tree — see "Reproducible builds" below.

- `pyjj-bindings/` — Rust/PyO3 crate producing the native `pyjj_bindings`
  module. Its own independent Cargo workspace (own `Cargo.lock`). Depends on
  `jj-lib` as a normal crates.io dependency (pinned to the jj release this
  was last synced against — see its `Cargo.toml`), not a path dependency
  into a jj checkout — this repo has no jj monorepo source in it at all.
- `pyjj/` — pure Python. `pyjj` itself is the Pythonic layer (`open`,
  `Repo`, `Commit`, `Revset`, ...; provisional, docs in `pyjj/docs`,
  `nix build --file . docs`); `pyjj.raw` re-exports `pyjj_bindings`
  unchanged, and code that needs a binding type spells it
  `pyjj.raw.X`. Binding exception classes are on `pyjj` too.
  `pyjj.session` is the older write layer; the new one writes through
  it until it has parity (absorb, hunks, log, async), then it goes.
- `pyjj-cli/` — CLI on top of `pyjj`.
- `pyjjui/` — Textual TUI on top of `pyjj`. See `pyjjui/AGENTS.md` for its
  own architecture/testing/packaging notes (kept separate since it's a
  different kind of project — a Textual app, not a binding layer).

Binding-surface coverage below (API coverage, async model, etc.) was written
against `jj_lib` 0.48.0 and describes `jj_lib`'s own behavior, not anything
monorepo-specific — it stays accurate regardless of where this repo lives.
When bumping the `jj-lib` crates.io version in `pyjj-bindings/Cargo.toml`,
re-check this section against that release's actual behavior/changelog.

## Dogfooding: pyjj only

Every VCS operation in this repo goes through `pyjj`, never `jj` or
`git` -- status, log, diff, split, describe, push, all of it. The gaps
are the point: each time `pyjj` cannot do what the task needs, that is
a bug report (or a CTF challenge), not a reason to reach for `jj`.
`jj` on PATH exists for the parity suite to compare against, not for
daily use.

## Fast local loop

For iterating on the Rust bindings, use `shells.default` (entered via
`nix develop --file .`; see "Reproducible builds" below for why not
`.#`-style flake installable syntax) — a bare cargo/rustc/maturin/python3
shell, deliberately not the `shells.pyjjui` editable-install one:

```
nix develop --file . shells.default --command bash
python3 -m venv .venv && source .venv/bin/activate
maturin develop -m pyjj-bindings/Cargo.toml   # incremental rebuild, installs into venv
pip install -e pyjj -e pyjj-cli
python pyjj-bindings/smoke_test.py
pyjj status   # from pyjj-cli
```

`maturin develop` only rebuilds what changed, so this loop is normal `cargo`
incremental compilation speed, not a full Nix rebuild each time.

## Tests

Two separate pytest suites, matching the project split:

```
pip install -e pyjj-bindings[test] -e pyjj[test]
(cd pyjj-bindings && pytest)   # unit-level: ids, errors, settings — no filesystem/workspace state
(cd pyjj && pytest)            # comprehensive: workspace/repo/transaction workflows, via tmp_path
```

Run each project's `pytest` from inside its own directory, as above. One
run over two projects reads only the first one's `pyproject.toml`, and
async tests need the `anyio_mode = "auto"` that `pyjj` and `pyjjui` set
there.

A third suite, `pyjj/tests/parity/`, is conformance testing against the real
`jj` binary: every scenario runs the *same argv* through `jj` and through
pyjj-cli in two separate fresh repos, then asserts the resulting repos
are **bit-identical** (down to change ids and commit ids — determinism comes
from pinned identity/timestamps via the same `JJ_*` env vars both tools
read, a scratch HOME suppressing machine config, and per-logical-step
`JJ_RANDOMNESS_SEED` seeds; the pyjj side runs one fresh interpreter per
operation to mirror jj's process-per-command RNG model). Both repos are
extracted through the same `jj` binary, so a mismatch means real semantic
divergence, never extractor disagreement. It skips if no `jj` is on PATH;
set `PYJJ_PARITY_JJ=/path/to/jj` to pin the version under test (the Nix
build pins it to the release matching `pyjj-bindings`' jj-lib, see
"Reproducible builds"). This suite is where CLI-parity bugs get found and
regression-proven. In Nix, `nix build --file . checks.pyjj-conformance`
runs the whole pyjj pytest suite store-built against that pinned binary
(`nix/checks.nix`), with gitMinimal/openssh present for the clone and
signing fixtures. For filtered runs without remembering the full pytest
invocation, use the impure passthrough:

```
# store-built (sandboxed) — needs --impure to read host env at eval time
PYTEST_ARGS="-k test_absorb -xvs" nix build --impure --file . checks.pyjj-conformance
PYTEST_ARGS="--collect-only -q" nix build --impure --file . checks.pyjj-conformance

# live run on the working tree — no sandbox copy, faster for iteration
PYTEST_ARGS="-k test_absorb -q" nix run --file . tests
PYTEST_ARGS="--collect-only -q" nix run --file . tests
nix run --file . tests -- -k test_absorb -xvs   # CLI args also forwarded
```

Pass a `-k` expression that contains spaces **after** `--`, not through
`PYTEST_ARGS`: the wrapper word-splits `PYTEST_ARGS` unquoted, so
`PYTEST_ARGS="-k 'a or b'"` reaches pytest as three arguments and fails with
"file or directory not found: or".

```
nix run --file . tests -- -k "test_tag or test_workspace" -q   # works
PYTEST_ARGS="-k 'test_tag or test_workspace'" nix run --file . tests  # does not
```

Pure `nix build --file . checks.pyjj-conformance` (no `PYTEST_ARGS`, no
`--impure`) stays hermetic — `builtins.getEnv` returns `""` and the default
`-q` is used. The `tests` app (`default.nix:tests`, `writeShellApplication`)
sets `PYJJ_PARITY_JJ` to the pinned `jj` and isolates `HOME`; `PYTEST_ARGS`
at runtime wins over any eval-time fallback, and `"$@"` is appended, so
both forms compose.

- `pyjj-bindings/tests/` tests the native module directly (`import pyjj_bindings`)
  and stays mechanical: type construction, exception hierarchy/constructibility,
  equality/hash semantics. It should stay fast and not need real jj repos.
- `pyjj/tests/` tests the pythonic wrapper (`import pyjj`) and owns the real
  workflow coverage: init/load, transactions, commit building, error paths.
  Fixtures in `pyjj/tests/conftest.py` build fresh workspaces per test via
  `tmp_path`.
- Exception taxonomy: specific subclasses (`WorkspaceInitError`,
  `WorkspaceLoadError`, `BackendError`, `TransactionError`, `RepoLoadError`)
  are raised where the call site clearly maps to one. Argument-validation
  errors with no dedicated category (bad hex in `CommitId`/etc., unknown
  `set_sign_behavior` string) raise the generic `JjError`.

## Skill labs: testing a skill on weaker agents

`pyjj-cli/skills/pyjj/` ships with the package (`pyjj skill path`):
`SKILL.md` is the entry point, `references/*.md` hold the topics it
links (read on demand, not preloaded), `scripts/` what they run. The
octopus workflow (`references/octopus.md`) has a lab,
`pyjj/tests/octopus/octolab.py`: throwaway forks, one per scenario,
each with a checker that reads the result.

- `test_octopus.py` solves every scenario with the skill's own recipes.
  A recipe that breaks is a skill that misleads agents; a new scenario
  needs a solution there, and `test_every_scenario_has_a_solution`
  enforces it.
- Agent runs, the real test of the prose:
  ```
  L=pyjj/tests/octopus/octolab.py
  pyjj python --no-repo $L build SCENARIO DEST    # fresh lab per run
  pyjj python --no-repo $L prompt SCENARIO DEST   # the exact subagent prompt
  pyjj python --no-repo $L check SCENARIO DEST    # grade: exit 0 or the broken expectations
  ```
  Hand the prompt to a Haiku and a Sonnet subagent, one lab each, in
  parallel. Grade with `check`, never with the agent's report: agents
  report "done" on states the checker rejects. Read their "unclear or
  wrong" lines; each recurring one is a skill edit or a check finding.
- The prompt names the installed `SKILL.md`, not the reference: finding
  `references/octopus.md` from it is part of what a run tests. Push and
  rebuild before a run, or pass the checkout's `SKILL.md` as the
  prompt's last argument.
  The agents' `pyjj` is the installed one either way.

## jj CLI parity coverage

Every command the pinned `jj` (0.48) offers has a scenario in
`pyjj/tests/parity/test_parity.py`. A command pyjj-cli does not implement
yet still has one, marked `UNIMPLEMENTED` (a **strict** xfail): the day
the command lands, its scenario stops being an expected failure and the
run goes red until the marker is removed. So the matrix is executable --
`nix run --file . tests -- -k parity` is the check, not this table.

What parity proves depends on the command:

- a command that **writes** is proved bit-identical: same change ids,
  commit ids, bookmarks, tags, working-copy names and file contents;
- a command that only **reads** is proved to exit 0 on both sides and to
  leave the repository untouched -- which still catches a renderer that
  crashes or snapshots differently on its way to printing. Stdout is
  not compared by default; the two tools format differently on purpose,
  and byte-identical output is not a goal. `RepoPair.assert_output()`
  compares stdout verbatim where the formats *are* meant to agree, and
  the strict `OUTPUT_UNIMPLEMENTED` xfails record where they do not yet.
- **every** `op()` compares exit code and stderr. `stderr_differs="why"`
  records a deliberate divergence, and fails once the two agree;
  `any_exit` accepts whatever jj exits with, still equal on both sides.
  `PYJJ_PARITY_STDERR_LOG=FILE` writes differences as JSON lines and
  asserts nothing: survey a change across the whole suite with it.
- `assert_parity()` also compares operation descriptions
  (`_compare_operations`) and the refs each local remote holds
  (`_remotes`): a push that sends nothing looks right from inside.

### The two ledgers

Parity says whether the two agree on argv both accept. It cannot say
what jj accepts and pyjj-cli does not, so two measured ledgers sit
beside it. Both read `jj util markdown-help`, which prints clap's whole
tree in one pass, so neither can drift from the pinned jj.

- **Surface** (`test_cli_surface`): which flags pyjj-cli *parses*. Cheap
  to satisfy, and easy to satisfy falsely -- `jj diff --git` parsed for a
  long time while being ignored outright, and only comparing what it
  printed caught that.
  Read-only commands are the half state comparison cannot reach, and
  which bar applies to one is a decision, not a default. A machine
  format has to match jj byte for byte. A human-readable one has to
  carry the same facts, and `log` deliberately does not match: it
  prints the author's name and a century-less timestamp on request. The
  note above the strict xfails in `test_parity.py` lists where each bar
  applies. Where parity was reachable it came from binding jj's own
  presentation code -- `unified_hunks`, `git_diff_part` -- rather than
  from imitating its output, which is why the bytes agree at all.
- **Coverage** (`test_cli_coverage`): which flags a test *exercises*. A
  test claims items with `@pytest.mark.covers("split", "-A")`, and the
  marks are gathered at collection time, so the ledger is built from real
  collection data rather than a list kept by hand. Each spelling is its
  own item: jj takes `-A`, `--insert-after` and `--after` for one option,
  and pyjj-cli accepted only two of the three until this caught it.

A third check, `test_cli_conflicts`, tries every pair of arguments of
every command on both CLIs and compares which pairs are refused. The
rules are one table, `pyjj_cli/cli/conflicts.py`, handed to argparse: a
command body never checks two flags against each other, unless the
answer depends on a value.

A third ledger counts config keys: `pyjj/tests/test_config_keys_ledger.py`
walks jj's `config-schema.json`, and each key is named in pyjj's source,
listed as read by the bindings or jj_lib, or listed as unread with a
reason. Behaviour of the keys is compared in `parity/test_config_keys.py`.

The two ledgers compare against a recorded baseline exactly, so they only shrink on
purpose. `cli_surface_excluded.py` holds what pyjj-cli will not accept,
with a reason on each entry; "not implemented yet" is never a reason,
and a test rejects an exclusion that stops naming something jj has.

A read-only command is **not** claimed just because a parity test runs
it. State comparison proves nothing about a command that writes nothing,
so those stay unclaimed until something checks what they print. That is
where the real gap is, and the ledger should say so.

One limitation of the source: jj's Options brackets list only long
aliases while its Arguments brackets list short ones, so `jj rebase -d`
does not appear. The list is a lower bound on jj's surface.

### The output corpus: working through the read-only surface

Roughly half the coverage ledger is read-only commands, and state
comparison proves nothing about any of them. `pyjj/tests/parity/corpus/`
holds a recorded corpus of what real jj prints, and `test_corpus.py`
holds pyjj-cli to it. This is the queue to work through; the loop is:

1. **Add entries to `corpus/catalogue.py`** for the invocations you are
   about to work on. Each entry declares a bar (below), the fixture it
   needs, and the ledger items it claims.
2. **Capture**: `nix run --file . tests -- -q -k test_capture_the_corpus
   --capture-corpus`. The goldens are committed; read the diff.
3. **Read the golden.** `<id>.txt` is what jj prints. `<id>.debug` is the
   same with jj's semantic labels, which is the specification for
   colouring pyjj-cli later. It carries the escape sequences as well as
   the labels, so the mapping from a label stack to a style is there to
   be read off rather than guessed. Across the current catalogue each
   stack resolves to exactly one style, so the goldens check a colour
   implementation; they do not specify one, since a new entry brings new
   stacks. The specification is jj's own: the palette in
   `cli/src/config/colors.toml` and the matching in
   `cli/src/formatter.rs`, where a rule's labels must appear in order in
   the stack and every matching rule merges, lowest priority first.

   Read the *stack*, not the last label. Styles compose: a change id's
   prefix is `1;38;5;5`, and the same field under the working copy is
   `1;38;5;13` -- the outer `working_copy` label changes the colour of
   the fields inside it and makes the whole row bold. A per-field
   palette cannot express that, which is what pyjj-cli's hand-written
   escapes in `log.py` currently are.
4. **Implement**, then flip the entry from `todo` to `bytes`. A `todo`
   entry that starts matching fails the suite until you do -- the same
   strictness as the xfails. Colour is a second bar on the same entry,
   flipped the same way once the escape sequences match too.

**The bars.** Each entry carries two: one for the text and one for the
colour. The colour bar is `bytes` or `todo` only, and it needs a `bytes`
text bar under it -- where the text diverges the colour cannot agree
either.

For the text, `bytes` is the default: normalized output must match.
`facts` is for a deliberate divergence, and needs a reason; the `log`
family is the only one so far. `todo` means not implemented, and the
golden is the specification to build against. `skip` needs a reason
about the *output* -- it depends on a terminal, a server or the wall
clock, or it is each tool's own identity (`version`, `help`). "Not
implemented yet" is never a `skip` reason; that is what `todo` is for.

**Normalization** is declared per entry, and the goldens store
normalized text. `root` replaces the workspace path, `op_ids` the
operation ids, `ago` the relative times, `host` the machine's user and
hostname, `prog` the program name in a recorded command line. Without
these, output that is correct on both sides still differs -- and with
them, commands like `op log` become comparable instead of needing a
per-side test.

**Three things the corpus enforces that a live comparison cannot.**
jj is checked against its own golden too, so a failure says whether
pyjj-cli moved or whether jj, a fixture or the environment did. A golden
may not be empty unless its entry says so -- `tag list` kept a wrong
format for weeks behind a scenario where both sides printed nothing.
And every read-only command must have an entry or a reasoned refusal, so
a flag cannot be left out by not thinking about it.

**The corpus finds gaps that are not about rendering.** `op log` was
added expecting a formatting job. Two of the three fixes were not:
pyjj-cli recorded no workspace and no command line on its operations,
so the log had nothing to print, and its bookmark operations described
themselves in their own words rather than jj's. Neither is visible from
either ledger -- both read argument parsers -- and neither shows up in a
state comparison, because the operation log is not part of the state
those compare. Expect an entry to point past the command it names.

**A `facts` entry hides everything else about its output.** Nothing
compares pyjj-cli to a `facts` golden, so `evolog` drew its graph wrong
for as long as the entry existed: the rows diverge on purpose, and the
divergence covered the drawing. The way out is a template string both
engines resolve -- a builtin name such as `builtin_evolog_compact` --
which makes the rows agree and leaves the one thing you want to test as
the only thing that can differ. Add that entry beside the `facts` one
rather than in place of it. `log` gets its only compared row the same
way, through `log -T builtin_log_compact`; its three default entries
are `facts` and can never carry a colour bar.

**Colouring a command.** `pyjj_cli/formatter.py` is jj's formatter,
ported: the palette (`Palette`, the `colors` config table in order, from
`UserSettings.color_rules()`; the user's rules are in it), the subsequence
matching from `formatter.rs`, and an emitter that writes only what
changed. A command builds `(text, labels)` spans and hands them to it
rather than writing escape sequences.

- **`render_block(lines, base, palette, wrap)`** renders one row into a
  string. Graph commands need that: renderdag takes a finished row and
  never measures it, so escapes inside a row stay aligned -- which is
  also why the node glyph is its own tiny render, under `node`, while
  renderdag's gutter stays plain.
- **A line ends in two steps.** jj steps back to the row's own labels,
  then writes the newline under none at all, so a line ending in a
  coloured span costs two escape sequences. `Formatter.sync` is the
  first step. Skip it and every bold row is one sequence short.
- **A row is not always one label stack.** An evolution log writes its
  commit under `working_copy mutable` and its operation line under
  neither. `Line(spans, base)` carries the difference.
- **A builtin template name must bypass Jinja.** A Jinja render carries
  no labels, and a label is what decides a colour, so a builtin whose
  entry is compared -- `builtin_op_log_oneline`, `builtin_evolog_compact`,
  `builtin_log_compact` -- builds its spans directly. A user's own
  template keeps the Jinja path and prints plain.
- **The stack depends on how the template reached the commit.** jj
  labels a keyword access with the keyword's name. `evolog` reaches the
  commit through the entry's `commit` field, so every field carries
  `commit`; `log` labels its whole template `["log", "commit"]` and the
  fields carry no `commit` of their own. Same fields, different stacks,
  and `_commit_header_spans` takes `kw` for exactly that.

**Two facts about jj's output that cost time to find.**

- **Colour changes the shape, not just the codes.** With colour on,
  jj's diff puts a word-level change on one row -- `twoTWO` -- because
  colour is what tells the halves apart. With colour off it splits them
  into a removed row and an added row. So the plain rendering is
  captured, never derived by stripping ANSI, and a diff renderer takes
  `coloured` to pick the shape before it builds a single row.
- **The diff is two diffs.** jj splits a file into lines, then splits
  each changed region into *words*, and marks only the words that moved.
  `--git` keeps its rows and underlines the changed words inside them;
  the color-words format goes further and merges a replaced line into
  one row. `pyjj.raw.content_hunks(before, after, by)` gives both
  tokenizers, and `common.py` ports the three rules that turn word
  hunks into rows: `DiffLineIterator` groups them, `count_alternation`
  measures how busy a row would look, and
  `diff.color-words.max-inline-alternation` (3) decides whether it
  inlines at all. Read `show_color_words_diff_lines` in
  `cli/src/diff_util.rs` before changing any of it.
- **jj's debug format is ambiguous, so the capture checks it.** It wraps
  spans as `<<labels::text>>`, and a conflicted file contains `>>>>>>>`.
  Only the open is unambiguous, so `markers()` reads the close as the
  last `>>` before the next span opens. The capture asserts the round
  trip against `--color=always` and, where it fails, records the `.ansi`
  rendering instead and lists the entry under `unlabelled` in
  `manifest.json`. That list holds the five external-tool entries
  (`evolog-tool`, `log-tool`, `op-diff-tool`, `op-log-tool`,
  `op-show-tool`): a tool echoes marker-colliding bytes, so no `.debug`
  golden can exist for them.

`manifest.json` records which jj produced the goldens, so a recapture
under a different jj is a diff to read rather than a mystery.

### Templating

jj drives each listing from a named entry under `[templates]`, written in
jj's own template language. pyjj-cli does the same job with **Jinja2**,
under `pyjj.templates.<name>`. Use it wherever a command has output
worth shaping -- a hardcoded format is the exception, not the default.

`_resolve_template(settings, ws, args, name, builtins)` in `common.py`
is the one way in. It resolves `-T` against jj's builtin template names
(which the caller maps to Jinja equivalents), against
`pyjj.templates.<word>` for a bare word, or as a raw Jinja template, and
falls back to the configured `pyjj.templates.<name>` when there is no
`-T`. It compiles in a `SandboxedEnvironment` with `StrictUndefined`:
a context binds live `Commit` objects, so plain attribute traversal
would reach further than a template needs, and a misspelled variable
should fail rather than render blank.

A templated command cannot share one argv with jj, since the two
template languages differ. `RepoPair.outputs_asymmetric()` sends each
side the same request in its own language and compares the output. It is
the only place in the suite where the two argv differ on purpose.

### JSON output

Global `--format json` prints one object per command; `text` is the
default and untouched. `pyjj_cli/report.py` holds the run's `Report`,
and `report.current()` is `None` in a text run.

- A read command adds records with `rows(name)`/`update(...)` from the
  same context function its `-T` template gets, so one name means one
  thing in both. `plain()` drops live objects and display spellings.
- `_finish` calls `wrote(base, new)`; the object's `operation` comes from
  `operation_diff` over everything the command wrote. A write outside
  `_finish` (`workspace add`/`rename`/`remove`) calls it itself.
- Stdout is captured. A command that records nothing answers with its
  text under `text`, so no answer is lost. A child that inherits stdout
  gets `report.child_stdout()`.
- `test_format_json.py` holds a ledger: a new command goes in `READS`
  with its keys, `WRITES`, `TEXT` with a reason, or `OWN`.

### The graph

jj does not draw its graph. It hands each row to Sapling's `renderdag`,
which owns the column bookkeeping and the box glyphs, and pyjj-cli
binds the same crate at the version jj pins (`GraphRenderer`). Drawing
lanes by hand agreed with jj on a linear history and diverged on every
merge, because renderdag puts a fork on the line *below* its node:

    @    merge
    ├─╮
    │ ○  two

The renderer is stateful, rows arrive in order, and `next_row` takes
the whole row's text at once -- it decides how many lines a row takes
and where the message sits among them. So a command builds its lines
and emits one row, rather than prefixing each line itself.

`--reversed` walks the DAG the other way (`reverse_graph`): each
commit's parents become its children. Reversing the drawn rows instead
leaves a merge's fork pointing the wrong way.

`commands/graph_log.py` holds the drawing: `GraphLog(settings, labels)`
reads `ui.graph.style`, `log_edges` puts jj's `(elided revisions)` node
where a revset leaves commits out. Never build a `GraphRenderer` in a
command.

Four commands draw one: `log`, `op log`, `op diff` and `evolog`. `evolog`'s
graph is easy to miss, because a rewrite chain is a line and only a
squash forks it -- a commit with two predecessors. jj groups those rows
before drawing them (`TopoGroupedGraph`) and applies `--limit`
afterwards, so a line of evolution stays contiguous.

`pyjjui` keeps `graph_layout.layout`, which it renders itself in
Textual rather than as text.

`--dot` prints the same DAG as Graphviz DOT (`pyjj/pyjj/graph_dot.py`)
on `log`, `op log` and `evolog`. `render_dot` takes the same
`[(key, [(parent, edge_type)])]` items `GraphRenderer` takes, so `op
diff` can reach it too. Node labels are the row the text renderer would
have printed, uncoloured, so `-T` shapes them; `--no-graph`,
`--reversed` and the diff flags are refused. A template cannot replace
the flag: it sees `commit.parent_ids`, not the revset's edges, so it
cannot tell `direct` from `indirect`. jj has no such flag, and the
surface ledger measures only what jj has that pyjj-cli lacks, so it
does not move the baseline.

Each node also carries its fields as DOT attributes, so `dot -Tjson`,
pydot and networkx hand a reader a dict instead of a label to re-split.
`--dot-fields` picks them: a bare list replaces the default set,
`+name`/`-name` adjusts it, and mixing the two forms is an error
because `a,-b` reads as both. An unknown name fails and prints the
catalogue -- a typo that quietly emitted nothing is the failure worth
preventing. The names are the ones a `-T` template already has, so the
two flags share one vocabulary; `log`'s `files` and `diff` and
`evolog`'s `diff` are the exceptions, computed only when named because
each costs a tree comparison per row and a diff attribute can outweigh
the rest of the graph. That `diff` is git format, not jj's colour-words
default, which exists for a terminal rather than for a parser.

`graph plan` prints the rebases that would make the repository match a
DOT graph; `graph apply` runs them. `resolve_plan` in `graph_dot.py` is
the resolver and is pure, so `test_graph_plan.py` states each reshape
as a dict of current parents rather than building a repository.

**The order is the target graph's, not the file's.** A rebase reads its
destination as it stands now, so a child emitted before the parent it
is moving onto lands on that parent's old position. The resolver
topologically sorts the target and refuses a cycle, a self-parent and a
repeated parent outright -- jj would otherwise take the first few steps
before discovering the graph was impossible.

`apply` is all-or-nothing. It runs the whole reshape -- abandons
first, then one `move_commits` per step -- in a single transaction,
tracking each commit through the plan by change id (which survives
rewrites, where a commit id would go stale behind its hidden
predecessor), so a failure drops the transaction unwritten and there
is no half-applied state to roll back. The conflict refusal runs
before the commit as well, through `_finish`'s trial check (the
`--abort-on-conflict` every rewrite takes, on by default here), so
nothing is written and then restored. A node opts into abandonment with an
`abandon="true"` attribute; `resolve_abandons` in `graph_dot.py`
folds abandoned nodes out beforehand, re-pointing their children at
the abandoned commit's own parents (the static half of
`new_parents` -- `pyjjui`'s arrange port does the same thing
dynamically mid-transaction). Two refusals are the default -- an
immutable commit (`--ignore-immutable`) and a conflict the reshape
introduced (`--allow-conflicts`). Each test asserts the commit ids
are unchanged afterwards rather than trusting the message. A
successful apply prints the pre-apply operation id (`Restore with:
pyjj op restore <id>`, plus `before_op` in `--format json`), so the
way back is one paste away.

`immutable_heads()` set with `config set --repo` bites, so the
`graph apply` tests write it the way a user would.

`--dot-key change_id` names nodes by change id instead of commit id,
on `log`. **A commit id is a content hash, so a rewrite replaces it,
and the old one still resolves -- to the obsolete predecessor, not to
an error.** A graph meant to be read back after a rewrite, or fed to
anything that reshapes history, has to be keyed on the change id. The
default stays `commit_id`, which is right for a graph read once.
`evolog` has no such flag: its rows are versions of one change, so
change ids collide there by construction.

`remote_bookmarks` and `unpushed_bookmarks` come from `remote_state()`
in `common.py`, which `bookmark list -T` also exposes as `remotes` and
`unpushed`. **Whether a bookmark needs pushing is not a revset
question.** A commit is reachable from a remote ref whenever some
pushed integration branch contains it, so `heads(..) ~
::remote_bookmarks()` answers something else and answers it wrongly.
The comparison is per name against that name's own remote target, the
way `git push --dry-run` reports it. Only *tracked* remotes count: kr8s
carries `main@lilatomic` 31 commits behind its own `main`, and counting
an untracked fork made a synced bookmark read as needing a push.

### Repo and workspace config

jj keeps these outside the repository. `.jj/repo/config-id` holds a hex
id, and `<config>/jj/repos/<id>/` holds `config.toml` **and** a
`metadata.binpb` recording which repository the directory belongs to.
`.jj` is never part of a git clone, so a clone carries no config; the
metadata is what stops a copied or reused id from pointing elsewhere.

**Both directions go through `jj_lib::secure_config`**
(`secure_config_file`), never through a reimplementation of the layout.
Minting an id and writing a `config.toml` by hand leaves out the
metadata, and jj then treats the directory as absent -- which is what
pyjj used to do, so `jj` silently ignored everything `pyjj config set
--repo` wrote, in every repository. Reading never creates; writing
creates the way jj does.

`UserSettings()` loads the user layers alone, because repo and
workspace config need a repository to belong to.
`UserSettings.for_repo(repo_path, workspace_root)` adds them, and
`pyjj.lifecycle.settings_at` builds settings twice to get there: the id lives in the
workspace, and the workspace opens with the config that names it. jj
bootstraps the same way.

A read-only command takes `settings_for(args)` instead, which is the
same thing without the working-copy snapshot. Building
`pyjj.raw.UserSettings()` directly misses the repo layer -- that is how
`config get` came to report a key unset that `jj config get` printed,
and how `util snapshot` came to snapshot a file that
`snapshot.max-new-file-size` forbids -- jj refuses it, pyjj said
"Snapshot complete."

The sites still building `UserSettings()` directly are right to.
`git clone` and `git init` have no repository yet. `util backend`
prints the store's own name, which no config decides, and `util exec`
uses settings only to find the workspace root it exports.

An env override outranks the repo layer, in jj as here, so `JJ_USER`
hides a repo-level `user.name` in both. A test that wants to see the
repo layer has to pick a key no env var sets.

### The session API

`pyjj.session.open()` and `repo.atomic()` (`pyjj/pyjj/session.py`)
are the older wrapper; `pyjj.Repo.transaction()` writes through it,
and `pyjj python`'s `repo` and `Workflow.run` receive a `pyjj.Repo`
(`Repo.from_raw`). The vocabulary is jj's -- `revision`, `onto`, `into`, `after`, `before`,
`message`, `paths` -- so nobody learns a second set of names.

**A block is one transaction.** The operations accumulate and the
transaction becomes an operation only on a clean exit, so a failure
writes nothing: no half-applied change, and no rollback entry either.
`graph apply` works the same way: one transaction for abandons plus
every rebase step, tracked by change id, judged for conflicts before
it commits. Loading and a clean exit run the CLI's own steps
(`pyjj.lifecycle`, below); a block that changed nothing writes nothing.

`Atomic.revert(revisions, onto="@")` is `jj revert`'s chaining
in one block: each target becomes a child starting at `onto`
with jj's own revert description, purely additive, so there is
nothing existing to guard.

**Revisions resolve through the transaction, never the repository it
started from.** `ReadonlyRepo.revset` answers from the starting state,
so `squash` then `describe("@-")` addressed a commit the squash had
already replaced and left the change divergent. `Transaction.revset`
is the one that sees the block's own writes, and its docstring says
so; the wrapper exists partly to make that unmissable.

The `except BaseException` in `atomic` is deliberate: a rollback
covering only predicted errors is absent exactly when it is needed.

`pyjj python` carries the interpreter rather than the logic. pyjj is a
native extension with its own closure, so outside a Nix shell built
for it no `python3` can import it -- the CLI already has one, so it
lends it. `pyjj`, `pyjj_bindings` and `repo` are bound before the
script runs.

`-c` must not use `dest="command"`: that is the top-level subparser's
own dest, and a run without `-c` then overwrote the subcommand name
with None, so the CLI printed usage instead of dispatching.

### The command line

`cli/command_line.py` is the one reader of argv before argparse; `main`,
aliases, extension loading and completion all ask it. Never search argv
for a word or a flag elsewhere.

- `scan(parser, argv) -> CommandLine` walks the argparse tree, so it
  knows option values from operands. It lifts the globals out from
  either side of the command (`GLOBALS`, the only place one is
  declared), puts a command's options before its operands (argparse
  cannot intermix with subparsers), and stops at `--`. `path` holds
  command names, never argparse aliases.
- `run`, `util exec` and `bisect run` need `--` before a command that
  has flags of its own, as in jj.
- `commands/aliases.py` expands `[aliases]` and `ui.default-command`
  from the cwd workspace's config; jj warns when `-R`/`--config` would
  give another answer, and so does pyjj. `b`, `ci`, `desc`, `st` exist
  only as jj's default `[aliases]`.
- `cli/completion.py` runs argcomplete on the scanned line, so a flag
  after a global or an alias completes.
- A command group without a subcommand prints that parser's help to
  stderr and exits 2, from `main`. No per-group handler.
- `cli/conflicts.py` holds which flags refuse each other, from clap's
  `conflicts_with`; `test_cli_conflicts` compares it with jj.

### Loading a workspace and finishing a write

`pyjj/pyjj/lifecycle.py` holds jj's steps around every command, for the
CLI and `pyjj.session` alike: `workspace_dir`, `settings_at`, `snapshot`
(`workspace_helper`) and `write` (`finish_transaction_locked`), each
naming the jj function it ports. A new step goes there, never into a
command or a session method. Git's lock
(`Workspace.git_import_export_lock`) covers the import on load and the
export on finish.

Steps report through `lifecycle.Events`: the base logs problems on the
`pyjj` logger, `CliEvents` in `common.py` prints jj's words. A new step
adds an event, not a return value. `_open` and `_finish` in `common.py`
add what only a command line has: `--at-operation`, the trial flags,
hook errors, what the command reports.

`--no-integrate-operation` is the same two places: every operation this
run writes stays out of the op log and its id goes to stderr. A command
that cannot honour a global refuses it first: `refuse_no_integrate`,
`refuse_past_operation`, `refuse_ignored_working_copy`,
`check_working_copy_writable`. Which one: read jj's command.

`pyjj.read-only` (workspace config, pyjj's own) marks a workspace that
mirrors a revision. `lifecycle.refuse_read_only` refuses every write:
`_start_transaction` and `check_working_copy_writable` ask it for the
CLI, `Repo._check_writable` and `Repo.atomic` for scripts. A command that
writes without either (`op abandon`) calls it itself. Reads take no
snapshot there and warn about changes on disk. Only
`Repo.move_workspace`, from another workspace, moves its `@` and files.

A command says what it did in `_finish(report=)`, never before: the
write can still be refused. `test_a_refused_write_does_not_claim_to_have_worked`
runs the write commands under a hook that refuses.

A command fails by raising `CommandError(message, hints=, exit_code=)`;
`main` prints `Error:` and each `Hint:`.

### Extensions

`pyjj/pyjj/extensions.py`: files listed in config `pyjj.extensions`,
imported once per process. Three registries:

- **Identity hooks** (`pyjj.identity`). jj_lib reads author, committer
  and signer from the settings a repo was *loaded* with, so the hooks
  run between `for_repo` and the final load: `apply_config_args(...,
  workspace)` in `common.py` and `session.open`. Their answer becomes
  `--config` pairs placed *before* the command line's, in one
  `with_command_args` call; no answer means no rebuild (RNG reseed).
  The hooks see settings with `--config` applied, so `--config
  pyjj.extensions=...` works. A raising hook is
  `ExtensionError`, exit 1.
- **Workflows** (`pyjj.Workflow` subclasses). `cli/workflow.py` adds
  `workflow`/`wf` and loads extensions only when the scanned command
  line (or the line being completed) names the command; every other run
  and Tab pays nothing. Handler builds `pyjj.Repo.from_raw(ws, settings)` from `_load`.

- **Hook points** (`HookPoint`; decorators `before_write`,
  `after_write`, `pre_push`, `post_push`, `workspace_added`).
  `extensions.run_hooks(point, ctx)` is the one dispatcher; call sites
  guard with `has_hooks` (loads extensions; false on an empty registry
  or inside a hook) so hookless runs build no context.
  - `before_write`: `_finish` after the fast-forward check, before
    `_trial` (so `--dry-run` reports a refusal), and `Repo.atomic`
    inside its discard `try`. `WriteContext`: `base` (read-only
    `pyjj.Repo`), `after` (`pyjj.PendingRepo` over the transaction,
    released when dispatch returns -- binding transactions die on their
    own thread), `description`, `command` (`None` in a session),
    `bookmark_changes`, `written`/`hidden` (`pyjj.Commit`; from
    `pyjj.view_diff`, shared with `_trial`). Built from binding objects,
    wrapped lazily; `extensions` imports `repo`/`session` as modules
    (cycle: `session` imports `extensions` before defining its errors). Not refusable (string becomes a warning) where the
    write records a remote's state: `fast_forward_only=False` sites and
    push's own `_finish` (`refusable=False`).
  - `after_write`: after commit and checkout; `after` is a read-only
    `pyjj.Repo` at the new operation.
  - `pre_push`: after `pyjj.push.plan`, before `--dry-run` returns and
    before `--change`/`--named` bookmarks are set. `PushContext.repo` is a
    read-only `pyjj.Repo`; `.updates` holds
    `PushUpdate(name, old, new, kind)`, `kind` `"bookmark"` or `"tag"`.
    Runs once per remote. `post_push` adds `pushed`/
    `rejected`. `pyjj.Repo.push` runs the same hooks (`command`
    `None`); both paths go through `pyjj.push`: `remotes_to_push`,
    `plan(repo, settings, remotes, Request) -> Plan` (selection,
    refusals, notices), `to_sign`/`after_signing`
    (`revsets.git-sign-on-push`), `run_git_pre_push`, `send`. The CLI only
    parses, reports and prompts. `change_bookmark_name` reads the subset
    of `templates.git_push_bookmark` that needs no template engine and
    refuses the rest.
  - `workspace_added`: after checkout, `.jj/.gitignore` and the
    `.wscopy` copy (core, `pyjj/pyjj/wscopy.py`: pathspec
    matching, walk pruned to directories an anchored pattern can
    reach); context is the new workspace plus `source_root`.
  Contract: refusing points refuse on a returned string (`HookRefusal`);
  a raise is `ExtensionError`; CLI turns both into `CommandError`. Post
  hooks failing exit 1 saying the operation was written. Nested
  dispatch is skipped (`_RUNNING`): an `after_write` hook that runs a
  pyjj command does not re-trigger hooks.
  Git's own `pre-push` hook: jj_lib pushes with `--no-verify`, so
  `pyjj.git-push-hooks = true` makes `git push` run it
  (`push.run_git_pre_push`, before the extension `pre_push`): path from
  `git rev-parse --git-path hooks/pre-push`, git's argv and stdin
  lines, cwd the workspace root.
  Not covered (no `_finish`): the load snapshot, `workspace add/rename`
  transactions in the binding, `op abandon`, `op integrate`, `sparse`,
  `git init`.

`git init`/`git clone` build settings with no workspace, so no
identity hook runs there.

### Fast-forward-only trunk

`pyjj/pyjj/fast_forward.py`, checked in `_finish` (after the
descendant rebase, before `_trial`) and in `Repo.atomic`. Reads the
transaction's final view against the base repo, so it covers every
command and script that moves a protected bookmark, not one verb.
Protected = a `pyjj.fast-forward-bookmarks` name with a remote
bookmark on a remote other than `git` (colocation mirrors every
bookmark to `@git`; scratch and parity repos have no other remote, so
they stay unconstrained). `--allow-nonff` is a hoisted global flag.
The refusal's hints name the commits lost and the other workspaces on
them. `pyjj/neighbours.py` answers "whose work does this write reach":
`building_on` here, `check_restore` for `op restore` (refused when it takes
back another workspace's operations; `--allow-cross-workspace`). A new
refusal of that kind asks there.
Remote-driven finishes pass `fast_forward_only=False`: fetch, import,
pull, track/untrack. A trunk a fetch left conflicted may move to a
descendant of its remote target (`_follows_remote`): rebasing unpushed
work onto the remote is forward (#66). pyjjui's own transactions are not covered.
Since jj 0.48 `bookmark set`/`move` move backwards with a warning
(`--allow-backwards` is a hidden no-op), so this check is the only
refusal left.

### Mirrors

`pyjj/pyjj/mirror.py`: `pyjj.mirrors.<remote>` (URL or list), synced by
`git push`/`Repo.push` last and by `git mirror`/`Repo.mirror`. Compares
states, replays nothing. Runs git by URL with explicit refspecs: by
remote name, git also moves the `refs/remotes` jj imports. Its records
are `refs/pyjj/mirror-source/<remote>/` and `refs/pyjj/mirror/<id>/`,
which jj does not import. Only refs this repository put on the mirror
are deleted or force-moved; `test_git_mirror.py` states each case.

### Path arguments

jj reads `<FILESETS>` as fileset expressions (`glob:"*.md"`, `a | b`,
`~x`), a bare path relative to the current directory, never relative
to the workspace root. `_cli_fileset(settings, ws, patterns)` in
`common.py` parses them once into a `pyjj.raw.Fileset`, and every
binding with a `paths` parameter takes one in place of a list (`log`
passes it as `files=` to `revset`/`log_graph`, which filters the revset
the way jj does). A list stays a list of repo-relative names matched
by prefix, so a library caller's file named `a|b` never parses as an
expression. `_warn_unmatched_paths(ws, fileset, commits)` prints jj's
`No matching entries for paths:` for the fileset's explicit paths only
-- never for a glob -- against the trees jj's own
`print_unmatched_explicit_paths` call site checks (per command, read
`cli/src/commands/*.rs`). A command taking one `<PATH>` (`file
annotate`, `file edit`) uses `_cli_paths` (binding `parse_file_paths`).
Not converted: `debug` (passes cwd itself), `util diff` (disk paths),
hunk specs (repo-relative by design). `fix` converts but does not warn:
its trees are chosen in the binding.

### Errors

A command raises; `run_command` in `common.py` prints and picks the exit
code. Never `print("Error: ...")` in a command (`test_command_errors`).

- `CommandError(message, causes=, hints=, exit_code=)`: exit 2 for a
  command line jj's `cli_error` refuses. `ConfigFailure`: jj's `Config
  error:` form with its footer.
- Library refusals are `pyjj.PyjjError` (`pyjj/errors.py`): `message`,
  `causes`, `hints`. A hint names `jj`; `print_error` writes `pyjj`.
- To add a hint to a caught error, set `e.hints` and re-raise.

No command may run the `jj` program: users need not have it.

### Operation metadata

Every write goes through `_start_transaction(repo, settings)` in
`common.py`, never `repo.start_transaction` directly. It records this
run's command line on the transaction, which `jj op log` prints under
the description; the binding stamps the workspace name on its own. A
command that opens a transaction any other way produces an operation
with no provenance, and nothing else will notice.

The recorded program name is a constant, `pyjj`, the same way jj's own
is `jj` regardless of `argv[0]`. The corpus normalizes it away with the
`prog` normalizer, so the arguments still have to agree.

Operation descriptions are output too. They are read by people in
`jj op log`, so they follow jj's wording rather than pyjj-cli's own --
see `cli/src/commands/**` for the exact strings.

### Running the suite

The suite is almost entirely subprocess wait, so `pytest-xdist` is
available: `nix run --file . tests -- -n 4`. On an idle 4-core box the
830 tests take 6:15 serially and 2:50 under `-n 4`, for 12% more CPU.
Fixtures are safe for it: `pair` is function-scoped on `tmp_path`, and
`HOME`/`XDG_CONFIG_HOME` live inside that directory, so each test has its
own repos, config root and scripted editor.

Measure on an idle machine. A timing run taken while anything else builds
reads 2x slow, and two figures taken under different load do not compare.

Parallelism paid only after startup stopped dominating. Two changes did
that, and both are worth keeping in mind before adding a scenario:

- **The shared starting state is built once per session, then copied.**
  `chain_template` builds the standard commit chain in a session-scoped
  directory; `pair.load_template()` clones it with `cp -a
  --reflink=auto`, which is copy-on-write on btrfs and xfs. Restoring
  costs about 34ms against 3.7s to rebuild. Only the repositories are
  templatable: the scratch `home/` holds a jj config with absolute tool
  paths, so it is rebuilt per test. The step counter travels with the
  template, or the two sides draw different `JJ_RANDOMNESS_SEED` values
  and every comparison fails.
- **`assert_parity()` compares in one `jj log` per side.** A jj commit id
  hashes the commit's root tree, so equal commit ids already prove equal
  file contents. The detailed per-file extraction still runs, but only
  after a mismatch, to name the file that differs.

Three kinds of state sit outside a commit id and are compared explicitly:
bookmarks and tags (extracted per commit by the harness), workspace names
(likewise), and git refs (`git_refs()` reads both sides with read-only
git against the path `jj git root` reports -- `git export`/`import` move
nothing else).

Deliberately excluded, with the reason:

| Excluded | Why |
| --- | --- |
| `gerrit` | needs a Gerrit server |
| `config edit` | opens the editor on both sides |
| `debug` | hidden developer command, not part of the CLI surface |
| `hunk`, `templates` | pyjj-cli's own commands; `jj` has no such subcommand, so there is no other side to compare against. Covered by unit tests instead |
| `workspace update-stale` | has to run inside the stale workspace, and `op()` runs with the primary repo as cwd and prepends its own `-R`, which jj rejects a second one of |

When adding a command or a flag, add its scenario in the same commit.
Two traps the suite has already caught, worth knowing before you write
one:

- **The same argv runs on both sides.** A flag missing from pyjj-cli's
  parser fails the scenario outright, which is the point -- pyjj-cli has
  to speak jj's argument dialect, not a dialect of its own.
- **Anything that names an operation names it per side.** Operation ids
  differ between the two repos, so use `RepoPair.op_id(side, depth)` and
  pass a different value to `jj=` and `py=`.
- **A merge's parent order is part of its commit id.** The extracted
  state sorts parents, so a scenario that builds a merge the wrong way
  round shows up only as a differing commit id, with every other field
  identical. That shape of diff -- one changed hash and nothing else --
  almost always means parent order, not content.

## API coverage

Goal is to eventually expose "practically everything" the `jj` CLI can do.
Current state:

- **Revsets**: `ReadonlyRepo.revset(settings, "expr")` and `.resolve_single(...)`
  parse and evaluate the full built-in revset language (`@`, `ancestors()`,
  id prefixes, etc.) against the repo's default workspace, plus
  `revset-aliases`/`fileset-aliases` from `settings`'s config -- including
  jj's bundled `trunk()`/`immutable_heads()`/`mutable()`/`visible()`/
  `hidden()`/etc. when `settings` was built with `load_config=True` (the
  default; see **Config** below). `files=` filters by fileset, `within=`
  keeps only those commits, `variables={name: string}` binds names the
  expression may use (`revsets.git-push` uses `remote`).
- **Ref names are jj symbols**: a CLI argument that names a bookmark, tag
  or workspace parses through `parse_ref_symbol(text, kind)` (argparse
  type `ref_name(kind)` in `cli/flags.py`), so `'"a b"'` is `a b`;
  output quotes through `pyjj.ref_names.symbol`. Never print a raw name.
- **Log graph**: `ReadonlyRepo.log_graph(settings, "expr", limit=None) ->
  list[GraphNode]` is like `revset()` but structured for rendering a graph
  (e.g. `jj log`'s) instead of a flat list — each `GraphNode` has `.commit`
  and `.edges` (`list[GraphEdge]`, each with `.target: CommitId` and
  `.edge_type`: `"direct"` (an actual parent present in the revset's
  result), `"indirect"` (nearest *visible* ancestor, when one or more
  intermediate commits were filtered out of the revset — the line-skips-
  past-elided-commits behavior `jj log` itself draws), or `"missing"` (an
  ancestor entirely outside the revset's domain, e.g. a range boundary or
  shallow-history edge). Rows come out topologically grouped
  (`jj_lib::graph::TopoGroupedGraph` wrapping `Revset::stream_graph()`, the
  same primitives `cli/src/commands/log.rs` itself is built on — children
  before parents, with a branch's commits kept contiguous rather than
  interleaving with unrelated branches). The drawing is bound too:
  `GraphRenderer` wraps the same `renderdag` crate jj uses, at the version
  jj pins. It never measures the glyph -- it writes the string and follows
  it with a space, and the lane width comes from the lane count -- so a
  glyph carrying escape sequences stays aligned, which is how jj colours
  its own `@` and `◆`.
- **Evolution**: `ReadonlyRepo.evolution_log(start_commits, limit=None) ->
  list[EvolutionEntry]` is `jj evolog`'s history
  (`jj_lib::evolution::walk_predecessors`): every earlier version of a
  change, newest first. Each `EvolutionEntry` has `.commit`, `.operation`
  (the operation that created or rewrote it, `None` once that operation
  has left the op log) and `.predecessor_ids` (empty for the first
  version, several where versions were squashed together).
  `evolution_graph()` is the same walk topologically grouped and carrying
  `.edges`, which is what `jj evolog` draws; the plain `evolution_log()`
  keeps the raw order, which is what `--no-graph` prints.

  It walks the *operation* log rather than the commit graph, so it finds
  versions that are hidden and no longer reachable in any revset. Unlike
  the graph and bisect wrappers there is no lifetime to work around --
  `walk_predecessors` streams owned entries, drained inside the call.
- **Bisect**: `Bisector(repo, settings, ["v1.0..main", ...])` is
  `jj bisect`'s binary search (`jj_lib::bisect`). Call `next_step()` for a
  `BisectStep` -- `kind` `"evaluate"` (test `.commit`) or `"done"`
  (`.result` is `"found"` with `.commits`, `"found-despite-skips"`
  (the frontier is blurred by skips: `.commits` is the bad commits
  followed by the possibly-bad ones, the way `jj bisect` prints both
  lists), `"indeterminate"`, or
  `"abort"`) -- then report the outcome with `mark(id, "good"|"bad"|
  "skip"|"abort")`. `remaining_count()` gives the `(lower, upper)`
  estimate `jj` turns into its "N revisions left to test" line, and the
  static `Bisector.invert(evaluation)` is what `--find-good` applies.
  The range's heads are assumed bad and seeded at construction; only an
  empty bad set yields `"indeterminate"`, so skipping every candidate
  still reports the seeded head.

  Since jj 0.46 `Bisector::new` takes a third argument,
  `verify_preconditions` (the consistency checks behind `jj bisect run`'s
  endpoint verification, skippable there via `--trust-endpoints`). This
  binding passes `false`: the caller drives the search by hand, so there
  are no endpoints to trust and the protocol stays the 0.45 one. The two
  new shapes still have arms -- a `NextStep::Verify` reads as `"evaluate"`,
  `BisectionResult::VerificationFailed` as `"verification-failed"` -- but
  neither can occur with verification off. The pre-bisection endpoint
  checks `jj bisect run` performs live one level down: `verify_steps()`
  drains a fresh verify-enabled search's `Verify` queue (heads expected
  bad, parents-of-roots expected good) with no marks replayed, and the
  CLI evaluates each one before the main loop, failing with jj's
  `Cannot bisect: ...` / `Bisection preconditions failed` wording on a
  mismatch.

  `jj_lib`'s `Bisector<'repo>` borrows the repo, and a `#[pyclass]` cannot
  hold a borrow, so this wrapper stores the search *state* (the input
  range plus the three id sets) and rebuilds a real `Bisector` inside each
  call. The borrow never escapes the call and everything stored is
  `Send + Sync`, so a plain `#[pyclass]` suffices and `_async` siblings
  remain possible if a caller ever wants them. Replay order is bad, good,
  skipped: `Bisector::new` seeds `bad` from the range's heads, so the
  stored set is always a superset of the seed, and `mark_bad` asserts only
  against the two still-empty sets. `mark()` rejects a conflicting id
  before storing it, because jj_lib's `assert!`s stay live in release
  builds and would surface as `PanicException` rather than a catchable
  error.
- **Config**: `UserSettings()` loads jj's real config by default (system,
  user, `revset-aliases`, env var overrides -- see the module docs on
  `pyjj_bindings::config` in `pyjj-bindings/src/config.rs` for the exact
  precedence order and file locations, which mirror `jj`'s own). Pass
  `UserSettings(load_config=False)` to get only `jj_lib`'s bare built-in
  defaults instead (empty user name/email, no revset aliases) --
  `pyjj/tests/conftest.py`'s `settings` fixture does this, so tests stay
  hermetic regardless of the machine's real jj config. By
  `UserSettings()` alone, repo-level (`.jj/repo/`) and workspace-level
  (`.jj/<workspace>/`) config are **not** loaded -- deliberately: real
  jj gates those behind an ID-indirection scheme
  (`jj_lib::secure_config`) specifically so a cloned repo can't make
  its own config (merge-tool commands, aliases) take effect without the
  user opting in, and reimplementing that casually would be a real
  security regression, not just a missing feature. The `for_repo` path
  under "Repo and workspace config" below adds those layers back,
  through the same indirection jj uses.
  `UserSettings.get_string(key) -> str | None` reads an arbitrary dotted
  config key (`"revsets.log"`, `"ui.default-command"`, ...) as a string —
  `None` if unset anywhere in the loaded layers (including built-in
  defaults), raises `JjError` if it's set but not a string (e.g. a table).
  One generic accessor rather than per-key getters, matching how `jj`
  itself reads arbitrary config via `StackedConfig::get`.
- **Bookmarks**: `ReadonlyRepo.bookmarks()`/`.get_bookmark()` (read),
  `Transaction.set_bookmark()`/`.delete_bookmark()`/`.get_bookmark()`/
  `.bookmarks()` (mutate). Local bookmarks only — no remote-tracking-bookmark
  read/write surface yet. `Transaction.rebase_descendants()` automatically
  moves a bookmark pointing at a *rewritten* commit to its new successor.
  For *abandoned* commits, bookmarks move to the abandoned commit's parent
  by default — but that is jj_lib's default (`RewriteRefsOptions::
  delete_abandoned_bookmarks = false`), **not** what the real CLI's
  `jj abandon` does: it deletes such bookmarks unless `--retain-bookmarks`
  is passed. To match the CLI, call
  `rebase_descendants(delete_abandoned_bookmarks=True)`. Found by the
  parity suite (`pyjj/tests/parity`) — the old "same as real `jj abandon`"
  claim here was wrong.
- **Tags**: same shape as bookmarks — `ReadonlyRepo.tags()`/`.get_tag()`
  (read), `Transaction.set_tag()`/`.delete_tag()`/`.get_tag()`/`.tags()`
  (mutate) — a separate namespace from bookmarks, backed by the same
  `jj_lib::op_store::RefTarget`/`RefName` machinery
  (`MutableRepo::set_local_tag_target`/`get_local_tag`,
  `View::local_tags()`). jj 0.45 itself gained tag commands
  (`tag set`/`track`/`untrack`, previously read-only `tag list`), all
  bound here; the write side additionally stays available as a public
  `jj_lib` primitive even where no CLI command reaches it, matching the
  "expose practically everything `jj_lib` can do" goal.
- **Working copy**: `Workspace.snapshot(settings)` reads on-disk file state
  into the wc commit's tree and commits that as a new operation (a no-op,
  no new commit/operation, if nothing changed — matches `jj status`'s
  implicit snapshot). `Workspace.check_out(repo, commit)` writes a commit's
  tree out to the working-copy files. `Workspace.reset(repo, commit)` is
  the other, much rarer half of that pair: it re-syncs the working copy's
  tracked-file-state bookkeeping (recorded mtimes/hashes) to `commit`'s
  tree *without writing a single file to disk*, wrapping
  `LockedWorkingCopy::reset` — for when files on disk already match
  `commit` because something outside jj put them there (the CLI's own use
  case, `WorkspaceCommandHelper::import_git_head`: a colocated repo's `git`
  command moved Git HEAD and rewrote the files directly, so jj just needs
  to stop considering its recorded state stale). It doesn't touch the repo
  view's working-copy-commit pointer at all — pair it with
  `Transaction.edit()`/`.set_wc_commit()` yourself if that also needs to
  move. Per-directory `.gitignore` files on
  disk *are* consulted when deciding whether to track a new file (matches
  `jj status`/`jj diff`) — `checkout.rs`'s `snapshot()` passes
  `NothingMatcher` as `SnapshotOptions::force_tracking_matcher`; passing
  `EverythingMatcher` there (the previous, incorrect default) force-tracks
  every gitignored file regardless of `.gitignore`, since per jj_lib's own
  docs that matcher means "track anyway even if ignored." No
  `snapshot.auto-track` pattern support, and `.git/info/exclude`/global
  `core.excludesFile` still aren't consulted (only real per-directory
  `.gitignore` plus the working copy's own always-ignored paths like
  `.jj/`). A nested `.git` file or directory anywhere in the working copy
  is *always* skipped on snapshot, independent of `.gitignore` (guards
  against accidentally tracking a nested repo's own git metadata).
  `check_out()` also has real filesystem-safety limits worth knowing:
  writing a path is skipped (not an error, just `skipped_files` in the
  stats) rather than followed through an existing symlinked parent
  directory that would otherwise let a tracked path escape the workspace
  root, and it's likewise skipped (not failed) if the target path was
  externally replaced with a real directory on disk.
  `snapshot.max-new-file-size` *is* read from `settings` (via
  `jj_lib::settings::HumanByteSize`, same as the CLI's own
  `WorkspaceCommandHelper::snapshot_options`, including its `0` ->
  "unlimited" convention) — this used to be a hardcoded constant that
  happened to match jj's built-in default (`"1MiB"`), silently ignoring
  any user override. `working-copy.eol-conversion` (`"none"` (default) /
  `"input"` / `"input-output"`) is also honored transparently — it's read
  from whatever `UserSettings` the `Workspace` was `init`ed/`load`ed with
  (`TreeStateSettings::try_from_user_settings`, baked into the working
  copy at that point), not something `snapshot()`/`check_out()` need to
  pass separately. `"input"` normalizes CRLF/mixed line endings to LF
  going into the store but leaves the working copy alone on checkout;
  `"input-output"` additionally restores the original CRLF on checkout;
  `"none"` round-trips whatever bytes are on disk untouched. Binary files
  (a NUL byte anywhere) are never converted regardless of mode.
- **Diffing**: `Commit.diff(other, paths=None)` / `.diff_with_copies(other,
  paths=None)` return a list of `DiffEntry` (`path`, `status`, `executable`,
  plus copy info from the `_with_copies` variant). `paths`, if given, restricts
  results the same way `jj diff <path>...`/`jj squash <path>...` do — each
  string is either an exact file path or a directory prefix (everything
  under it matches too), via `jj_lib::matchers::PrefixMatcher` (shared with
  `squash`/`split`'s existing path-filter parameter through
  `rewrite.rs`'s `paths_matcher` helper — a real, previously-existing bug
  there, since it used `FilesMatcher`, exact-file-only, silently making any
  directory argument match nothing). `status` is `"executable"` (not
  `"modified"`) when a file's content is unchanged but its executable bit
  flipped.
- **Listing files**: `Commit.list_files(paths=None) -> list[str]` is `jj file
  list [paths]` — every path in the tree (files, symlinks, Git submodules;
  not directories, which aren't separate tree entries), via
  `MergedTree::entries_matching`, restricted by the same `paths_matcher`
  path-or-subtree rules as `diff()`/`squash()`. Conflicted paths are still
  listed (matching real `jj file list`) — check a specific path's
  resolution via `read_file()`/`is_executable()` if needed.
- **File edit/delete**: `jj file edit` opens the path's content in
  `$EDITOR` (materialized conflict markers for a file conflict, empty
  for a missing path) and writes back whatever was saved, fully
  resolved or partially; `jj file delete` removes every path a fileset
  matches. Both rewrite the revision and rebase (or, with
  `--restore-descendants`, reparent) its descendants, print `Nothing
  changed.` when the tree is identical, and finish with jj's own
  descriptions (`edit file {path} in commit {id}`, `delete paths in
  commit {id}`). Two probes back them: `Commit.file_kind(path)` tells
  the refusal cases apart (`"file"`, `"symlink"`, `"dir"`,
  `"submodule"`, `"absent"`, `"file-conflict"`, `"other-conflict"` --
  jj refuses all but file/absent/file-conflict with a different
  message each), and `Commit.match_filesets(settings, workspace_root,
  patterns)` parses real fileset expressions (`parse_maybe_bare` plus
  `fileset-aliases`, against a workspace-rooted converter) and returns
  `(matched, unmatched_explicit)` -- the second list is what jj warns
  `No matching entries for paths: ...` about. Writes go through the
  existing `edit_commit_tree` overlay (`None` removes) and
  `resolve_conflict` (which parses markers back, so partial resolution
  round-trips); the editor runs over raw bytes (`_run_editor_raw`,
  `surrogateescape` round-trip), never description-cleaned.
- **Symlinks and file/directory transitions**: handled transparently by the
  same `jj_lib` working-copy code every other operation here goes through —
  `read_file()` on a symlink returns its target as bytes (matching
  `TreeValue::Symlink`'s own representation), and `Workspace.check_out()`
  correctly replaces a file with a directory (or vice versa) on disk when
  the target commit's tree requires it. No pyjj-specific code was needed
  for either; they're tested (`test_file.py`, `test_checkout.py`) mainly to
  confirm the binding layer doesn't get in the way.
- **Executable bit**: `Commit.is_executable(path) -> bool | None` (`None` for
  a nonexistent path or a directory). `Transaction.set_executable(commit,
  path, executable) -> CommitBuilder` flips the bit without touching
  content, built on `jj_lib::merged_tree_builder::MergedTreeBuilder`; raises
  `JjError` if `path` isn't a resolvable regular file (doesn't exist, is a
  directory, or is genuinely conflicted). The bit round-trips through the
  real filesystem too, not just tree metadata: `Workspace.snapshot()` picks
  up a `chmod` done directly on disk (outside `set_executable()`), and
  `Workspace.check_out()` writes the tree's executable bit back out to the
  file's real Unix permissions.
- **Duplicate**: `Transaction.duplicate(commits) -> list[Commit]` is plain
  `jj duplicate` (no explicit destination) — wraps
  `jj_lib::rewrite::duplicate_commits_onto_parents`, duplicating each commit
  onto its own original parents.
- **Restore**: `Transaction.restore(from_commit, into_commit, paths=None) ->
  CommitBuilder` is `jj restore [paths] --from <src> --into <dest>` —
  overwrites `paths` (or everything) in `into_commit`'s tree with
  `from_commit`'s content at those paths, leaving `from_commit` itself
  untouched. Wraps `jj_lib::rewrite::restore_tree`, the same primitive
  `squash`/`split` use internally for path selection — but unlike `squash`,
  `into_commit` need not be a descendant of `from_commit` at all; there's no
  ancestry requirement.
- **Edit / advance the working copy**: `Transaction.edit(workspace_name,
  commit)` is `jj new <rev>`/`jj edit <rev>`'s core semantic — wraps
  `MutableRepo::edit` directly. Prefer it over the lower-level
  `set_wc_commit(workspace_name, commit_id)` (which just repoints the wc,
  full stop): `edit()` additionally abandons the commit the workspace was
  previously pointing at, but *only* if it's discardable (empty + no
  description), unreferenced by any bookmark/tag/other workspace, and
  *still a head* at the moment of the call. That head-check is exactly why
  the everyday "advance to a child of the current wc" `jj new` doesn't
  delete anything — writing the child already makes the old wc non-head
  (it now has a visible child) before the check runs. The abandon only
  actually fires for `jj new <unrelated-rev>`/`jj edit <sibling>`-style
  jumps that leave the old wc an orphaned empty head — mirrors
  `lib/tests/test_mut_repo.rs`'s `test_edit_previous_empty`/
  `test_edit_previous_not_empty`. When it does fire, `rebase_descendants()`
  is still required before `commit()`, same as any other operation that
  populates `parent_mapping`, even though the abandoned commit itself has
  no descendants to rebase.
- **Abandon**: `Transaction.abandon_commit(commit)` is `jj abandon <rev>` —
  wraps `MutableRepo::record_abandoned_commit` directly. Removes the commit
  from history; descendants (including a wc commit pointing at it) get
  rebased onto its own parents, but only once `rebase_descendants()` is
  called afterward, same convention as every other rewrite here. The
  commit's data isn't deleted from the backend and stays resolvable by
  direct id — it's just no longer an ancestor of any visible head, matching
  real jj's "hidden, not deleted" semantics.
- **Rebase**: two levels of primitive, matching the two things `jj rebase`
  itself can do.
  - `Transaction.rebase(commit, new_parents) -> Commit` wraps
    `jj_lib::rewrite::rebase_commit` directly for a *single* commit (no
    `CommitBuilder` step, unlike `set_executable`). Beware: this primitive
    + `rebase_descendants()` does **not** reproduce `jj rebase -r <rev>
    -d <dest>` — real `-r` treats the moved commit's old slot as
    abandoned, grafting its descendants onto its *original* parents, while
    rebase_descendants() drags them along into the new location (a real
    divergence the parity suite caught). For CLI-equivalent `-r`/`-s`
    semantics use `move_commits()` below, like the CLI itself does.
  - `Transaction.move_commits(target_commit_ids, target_root_ids,
    new_parent_ids, new_child_ids) -> MoveCommitsStats` wraps the full
    `jj_lib::rewrite::move_commits`/`compute_move_commits` machinery the
    CLI's own `jj rebase` composes every one of its modes from
    (`cli/src/commands/rebase.rs`) — covers `-r`/`-s` (via exactly one of
    `target_commit_ids`/`target_root_ids` being non-empty; the other must
    be empty, checked and rejected with `JjError` otherwise) and
    `-d`/`-A`/`-B` (via `new_parent_ids`/`new_child_ids` — empty
    `new_child_ids` is a plain `-d`; non-empty splices the moved commits in
    as parents of those children too, `-A`/`-B`). `skip_emptied`,
    `keep_divergent` and `simplify_parents` are jj's flags. The stats
    carry `rebased` (`(old, new | None)`) and `abandoned_divergent`.
    Computing which ids `-A`/`-B` imply
    (children-of-destination, or destination's-own-original-parents) is
    the caller's job (see `pyjjui/src/pyjjui/mutations.py`'s `rebase()`),
    not this binding's — same split as `cli_util::compute_commit_location`
    vs `move_commits` itself in the real CLI.
- **Annotate (blame)**: `Commit.annotate(repo, path) -> list[AnnotationLine]`
  is `jj file annotate <path>` — wraps `jj_lib::annotate::FileAnnotator`,
  searching the whole repo as the domain (matching the CLI's own current
  default; see its TODO in `cli/src/commands/file/annotate.rs` about
  narrowing it). Each `AnnotationLine` has `commit_id`, `line` (bytes,
  including the trailing newline), and `is_boundary` (`True` only if the
  search ran off the edge of history before finding a definite originator —
  in practice just shallow/truncated history, same as the CLI's own
  boundary marker).
- **Absorb**: `Transaction.absorb(settings, source_commit,
  destinations=None, paths=None) -> AbsorbStats` is `jj absorb` — splits
  `source_commit`'s changes and moves each hunk into the closest ancestor
  (among `destinations`, a revset expression defaulting to `"mutable()"`
  like the CLI — needs `UserSettings(load_config=True)`, the default, since
  that's one of jj's bundled `revsets.toml` aliases) where those lines were
  last modified, using the same file-annotation machinery
  `Commit.annotate()` is built on (`jj_lib::absorb::{AbsorbSource,
  split_hunks_to_trees, absorb_hunks}`). `source_commit` is abandoned if
  every hunk absorbed away and it has no description (`AbsorbStats.source`
  is then `None`); otherwise `.source` is the rewritten (now-diffless, if
  fully absorbed) source, and `.destinations` are the rewritten ancestors
  hunks moved into, in forward topological order. `rebase_descendants()`
  is still required afterward before `commit()`, same as every other
  rewrite here — verified empirically that omitting it panics, even though
  `MutableRepo::transform_descendants` (which this wraps) already rebases
  the specific commits it visits internally; it still leaves a
  pending-rewrite record `Transaction::commit()` asserts must be cleared.
- **Converge**: `jj converge`'s three `jj_lib::converge` steps, bound
  1:1 — `ReadonlyRepo.find_divergent_changes(settings, revset) ->
  list[DivergentChange]` (each with `.change_id`/`.commits`, change-id
  ordered; empty means no divergence), `TruncatedEvolutionGraph(repo,
  commits)` + `.converge(author=None, description=None, parents=None,
  tree=None) -> ConvergeResult` (each attribute a
  `ConvergedAuthor`/`ConvergedDescription`/`ConvergedParents` with
  `.solved`/`.value`/`.base_commit`/`.excluded`; `.tree` is an opaque
  `ConvergeTree` handle until the parents settle), and
  `Transaction.apply_converge_solution(author, description, parents,
  tree, change_id, divergent_ids) -> (Commit, num_rebased)`.
  `rebase_descendants()` is still required before `commit()`, same as
  every other rewrite here. pyjj-cli implements only the automatic
  path: where jj would prompt (several divergent changes, or an
  attribute the heuristics leave unsolved) it prints jj's own
  could-not message and exits 1, so `--no-interactive` matches jj
  exactly and the default matches wherever no prompt is needed. The
  vendored `pyjj-bindings/vendor/revsets.toml` is a verbatim copy of
  jj's `cli/src/config/revsets.toml` — re-copy it on every pin bump,
  or defaults added upstream (like `revsets.converge`) silently go
  missing here.
- **Fix**: `jj fix` (`jj_lib::fix`) is exposed as two `Transaction` calls
  instead of a Python-callback-into-Rust-trait bridge:
  `fix_enumerate(settings, revset=None, paths=None) -> list[FileToFix]`
  resolves `revset` (default `"reachable(@, mutable())"`, jj's own
  `revsets.fix` default) and its descendants and returns the deduplicated,
  descendant-propagated `(path, content)` pairs that might need fixing
  (`FileToFix.key`/`.path`/`.content`), changing nothing; then
  `fix_apply(settings, fixes, revset=None, paths=None) -> FixSummary` takes
  a `{FileToFix.key: new_content}` mapping (Python computes it however it
  wants — `subprocess`-ing a formatter, a pure-Python transform — same as
  the CLI's own `ParallelFileFixer` shells out to external tools in
  `cli/src/commands/fix.rs`, just done in Python instead of Rust) and does
  the actual multi-commit rewrite, propagating each fix to descendants that
  didn't touch that file so it isn't lost (`FixSummary.num_checked_commits`,
  `.num_fixed_commits`, `.rewrites` — old commit id -> new). A file whose
  key is missing from `fixes` is left unchanged. `rebase_descendants()` is
  still required before `commit()`, same as every other rewrite here. Two
  calls, data in and data out, instead of a callback from Rust into
  Python: `RecordingFixer`/`LookupFixer` in `pyjj-bindings/src/fix.rs`
  satisfy `FileFixer` over precomputed data.
- **Shortest unique id prefix**: `ReadonlyRepo.shortest_commit_id_prefix_len(
  commit_id, settings=None) -> int` /
  `.shortest_change_id_prefix_len(change_id, settings=None) -> int` are the
  "shortest unique prefix" `jj log` highlights, via
  `jj_lib::id_prefix::IdPrefixIndex`.

  With no `settings` they disambiguate against every commit in the repo.
  Pass `settings` and they narrow the way `jj` does: `revsets.short-prefixes`
  becomes the set ids are shortened within, falling back to `revsets.log`
  when it is unset, and an empty string for either turns narrowing off. A
  small working set therefore gets short ids even in a large repo -- in a
  60-commit repo with `short-prefixes = "@"`, the working copy needs one
  character instead of two. `pyjj log` passes its settings, so its
  highlighting matches `jj log`'s.

  Both paths go through `IdPrefixIndex`, which also widens a prefix past
  anything a bookmark or tag name would shadow -- an earlier version called
  the bare `Index::shortest_unique_*_prefix_len` and skipped that step, so
  it could return a prefix that no longer resolved to the commit.

  `IdPrefixIndex<'_>` borrows the context that produced it, so the context
  is built and populated inside each call rather than cached on the
  pyclass -- the same shape the `Bisect` entry above describes.
- **Signing**: `CommitBuilder.set_sign_behavior("drop" | "keep" | "own" |
  "force")` and `Commit.is_signed -> bool`/`Commit.verification ->
  Verification | None` wrap `jj_lib`'s signing directly
  — no bespoke pyjj plumbing, since `Signer::from_settings` (called once,
  internally, when a `Workspace`/`ReadonlyRepo` is loaded) already reads the
  real `signing.backend`/`signing.key`/`signing.backends.*` config the same
  way the `jj` CLI does. Real backends (`gpg`, `gpgsm`, `ssh`) all work
  as-is; `set_sign_behavior` signs with `signing.key`.
  `Transaction.rewrite_signatures(targets, behavior, key=None) ->
  RewrittenSignatures(targets, reparented)` is `jj sign`/`unsign`: one
  pass over the descendants, `key` as `--key`. Go through
  `pyjj.signing.rewrite`; a commit-by-commit loop with a rebase between
  signs again what `unsign` unsigned under `signing.behavior = "own"`.
  (`SignBehavior` itself moved from `jj_lib::signing` to
  `jj_lib::settings` in 0.46.) jj's own CLI integration tests use a fake `signing.backend =
  "test"` (`jj_lib::test_signing_backend::TestSigningBackend`) — that's
  gated behind jj-lib's `testing` Cargo feature (see `lib/Cargo.toml`'s
  `testing = ["git"]` and the `#[cfg(feature = "testing")]` arm in
  `lib/src/signing.rs`'s `Signer::from_settings`), which pyjj-bindings
  doesn't enable, so it's not reachable from a real pyjj build —
  `pyjj/tests/test_signing.py` tests against the real `ssh` backend instead
  (a throwaway `ssh-keygen`-generated key), which needs no GPG installed.
  `is_signed` is just "is a signature present" — `verification` actually
  invokes the backend to check it (cached after the first call) and
  returns `None` if unsigned, or a `Verification` with `.status` (`"good"`
  | `"unknown"` | `"bad"`) and backend-provided `.key`/`.display` (may be
  `None`) otherwise.
- **Commit author/committer timestamps on rewrite**: mirrors
  `jj_lib`'s own `CommitBuilder::for_rewrite_from` exactly —
  `Transaction.rewrite_commit()` always bumps the *committer* timestamp to
  "now" (from whichever settings the repo was loaded with), but only
  bumps the *author* timestamp too if the predecessor commit was
  "discardable" (empty diff from its parent, no description) *and*
  author == committer identity. This is `jj describe`'s real behavior:
  the first time you touch a still-blank commit (e.g. an untouched `@`),
  both timestamps advance together; once it has a description, further
  amends only move the committer timestamp forward, leaving the original
  author timestamp frozen. Gotcha: the `settings` argument accepted by
  `start_transaction()`/`new_commit()`/`rewrite_commit()` does **not**
  control this (or any other signature field) — `jj_lib`'s
  `MutableRepo::rewrite_commit` reads `self.base_repo.settings()`, fixed
  at whatever point the `ReadonlyRepo`/`Workspace` was loaded, and ignores
  whatever's passed to those calls. To change the effective
  author/committer identity or `debug.commit-timestamp` mid-session,
  reload with `Workspace.load(new_settings, path)` + `.load_at_head()`
  rather than just passing different settings into `start_transaction()`.
- **`Timestamp`/`Signature` equality**: both are `frozen` pyclasses with
  `__eq__`/`__hash__` (delegating to `jj_lib`'s own `PartialEq`/`Hash`
  derives), matching `CommitId`/`ChangeId`/`TreeId`/`FileId` — needed
  fixing; they were previously compared by Python object identity only,
  so two separately-constructed `Timestamp`s/`Signature`s with identical
  field values compared unequal.
- **Sparse patterns**: `Workspace.sparse_patterns() -> list[str]` (`jj
  sparse list`) and `.set_sparse_patterns(patterns) -> dict` (`jj sparse
  set --clear --add ...`, or `jj sparse reset` for `[""]`) wrap
  `LockedWorkingCopy::sparse_patterns`/`set_sparse_patterns` directly —
  purely workspace-local on-disk state, so unlike everything else in this
  section it doesn't touch the repo's view or create a new jj operation
  (matches real `jj sparse set`, which reuses the current operation id).
  `[""]` (a single empty-string pattern) means "the whole repo," the
  default; each other entry is a directory-prefix path string. No
  `--edit`-style interactive pattern editor (that's inherently a `cli`/TUI
  concern, like the interactive hunk-picker noted under **Squash/split**).
- **Multiple workspaces**: `Workspace.add_workspace(settings,
  destination_path, name=None, revision_ids=None) -> (Workspace, ReadonlyRepo, CheckoutStats)`
  is `jj workspace add` — creates an independent working-copy directory
  backed by the same repo storage, with its own initial wc commit (parented
  on `revision_ids` if given, else on the *invoking* workspace's own wc
  commit's parents, or the root without one). jj 0.48's default is
  `revsets.workspace-add` (`heads(::@ & immutable())`); the CLI resolves
  it and always passes `revision_ids`.
  `Workspace.forget_workspaces(settings, names) -> ReadonlyRepo` is `jj
  workspace forget` — stops tracking the named workspaces' wc commits
  (bundling all of them into one operation, so undo restores them
  together); doesn't touch anything on disk. `Workspace.rename_workspace(
  settings, new_name) -> ReadonlyRepo` is `jj workspace rename` — renames
  *this* `Workspace` object's own workspace (both the repo view and the
  on-disk working-copy state), a no-op if `new_name` already matches.
  `Workspace.workspace_path(name)` looks up any workspace's absolute
  on-disk location via the workspace store, or `None` if unrecorded.
  `ReadonlyRepo.view()`'s dict (workspace name ->
  wc commit hex) already doubles as `jj workspace list`'s core data — no
  separate listing call needed. `add_workspace` takes `sparse_patterns`
  (`None` for a full checkout, `[]` for empty, else explicit patterns --
  the CLI passes its `--sparse-patterns copy/full/empty` choice through)
  and always materializes the new working copy's files: the unrestricted
  case checks the new `@` out explicitly (without that the directory
  stays empty and the first snapshot there deletes everything from it),
  the restricted case via `set_sparse_patterns`.
  `forget_workspaces(settings, names, description=None,
  forget_store=True)` takes an operation-description override for `jj
  workspace remove`, which forgets through this same path after
  snapshotting each removed workspace (so uncommitted work there
  survives as a commit) and then deletes the directories itself --
  `remove workspace ...` instead of `forget workspace ...`. Undoing a
  removal restores the record but not the directory (jj warns as much;
  the CLI prints its warning). `forget_store=False` keeps the recorded
  path, which is what plain `forget` passes: jj intentionally leaves
  it behind so undoing the forget can point the workspace back at its
  directory. The CLI unlinks each forgotten workspace's Git worktree
  afterwards (`Workspace.unlink_git_worktree`, jj's `unlink_worktree`
  with its report-nothing-on-absence contract); `remove` unlinks
  before deleting the directories.

  Since jj 0.46 the workspace store lives in a `workspace_store`
  subdirectory of `.jj/repo` (with its own `index` file), and
  `SimpleWorkspaceStore` moved from `jj_lib::workspace_store` to
  `jj_lib::simple_workspace_store` with `load()` taking the store
  directory itself --   passing `.jj/repo` now opens the *commit* index
  as a workspace store. The mutating call sites go through
  `repo.loader().workspace_store()` instead of constructing the path
  at all (`workspace_path` still loads the store directly, which is
  fine -- it holds no repo, only a path). Colocation is CLI-side: `Workspace.is_colocated()` (the
  faithful `open_git_repo_at_workdir` check, not `.git`-exists) plus
  the `git.colocate` setting (default true) decide, unless
  `pyjj.colocate-workspaces` (pyjj's own) is set: `true` colocates every
  new workspace of a git-backed repo, `false` none
  (`workspaces.should_colocate`). Then
  `add_workspace(..., colocate=True)` runs jj_lib's own
  `git::create_worktree` (`git worktree add --orphan`) on the empty
  destination before the workspace exists, then resets HEAD and exports
  refs in its transaction. Creating the worktree after the add leaves
  HEAD unborn and names the worktree after a temporary directory.

  Building this required fixing the same class of gap the conflict-resolution
  feature hit: `add_workspace`/`forget_workspaces` both call `jj_lib`
  operations (`MutableRepo::edit`/`remove_workspace`) that can abandon a
  now-unreferenced wc commit — a rewrite — which needs
  `rebase_descendants()` called before `Transaction::commit` even when
  there's nothing to actually rebase (`Transaction::commit` asserts no
  pending rewrites remain; `checkout::snapshot` already had this same
  requirement).
- **Stale working-copy recovery**: `Workspace.update_stale(repo) ->
  dict | None` is `jj workspace update-stale` — pass a freshly-loaded
  `ReadonlyRepo` (e.g. from `load_at_head()`); wraps
  `WorkingCopyFreshness::check_stale` to detect whether this workspace's
  on-disk state is stale relative to `repo`'s view (recorded operation id
  is behind *and* the physical tree actually differs from the target —
  matching a target commit's tree by content, even with a stale operation
  id, correctly counts as "fresh," same as real jj) and, if so, resets the
  working copy to `repo`'s wc commit, returning `check_out()`-shaped stats;
  `None` if nothing needed doing. It does *not* snapshot the stale files
  first, so their unsaved edits are lost. `Workspace.recover_stale(settings,
  args)` is the full `recover_stale_working_copy` port the CLI uses: it
  snapshots at the working copy's own operation, loads the head (merging
  that snapshot in), resets git HEAD when colocated, and checks out the
  fresh commit. As in jj, an edit made under a rewritten `@` then sits in a
  divergent sibling of `@`, not on disk. The CLI loads the workspace
  without the usual snapshot, which refuses a stale working copy.
- **Git (colocated + remote)**: `Transaction.git_import_refs()` /
  `.git_export_refs()` wrap `jj_lib::git::{import_refs, export_refs}` with
  jj's own built-in defaults (`abandon_unreachable_commits`/
  `record_synthetic_predecessors` = true, matching
  `lib/src/config/misc.toml`). `Transaction.git_fetch(settings, remotes,
  branches=None, tags=None, tracked=False)` takes name patterns; naming
  none of the three fetches what the remote's refspec says.
  `.git_fetch_all(settings, remote)` fetches *every* branch and tag and
  additionally reports `default_branch` (`Optional[str]`, from `git remote
  show`) — the fetch step behind `clone_git()` below. All return
  `GitImportStats`, whose fields are the lists jj reports from
  (`abandoned_commits`, `changed_remote_bookmarks`/`_tags`,
  `failed_ref_names`, `ignored_refspecs`). They and
  `.git_push_updates(settings, remote, updates, push_options, tags=)`
  (`(name, before, after)` each) run real `git
  fetch`/`git push` **subprocesses** (not in-process gix transport), so
  they transparently reuse the system's normal Git authentication (SSH
  agent, credential helpers, `~/.netrc`, etc.) — no custom auth plumbing
  needed. `.git_add_remote()`/`.git_remove_remote()`/`.git_remotes()`
  manage remotes; `.git_rename_remote(old, new)` is `jj git remote rename`
  (also updates every remote-tracking bookmark/tag/Git ref that referred to
  the old name); `.git_set_remote_urls(name, url=None, push_url=None)` is
  `jj git remote set-url` — passing neither argument is a documented no-op,
  not an error, and there's no way to *unset* just one URL this way (same
  contract as `jj_lib::git::set_remote_urls` itself).
  `.git_track_remote_bookmark()`/
  `.git_untrack_remote_bookmark()` control whether a fetched remote
  bookmark merges into the local one of the same name (push uses the
  tracked target as the expected remote position — track before pushing to
  an already-populated remote, or the push may be rejected as
  non-fast-forward). `.git_track_remote_tag()`/`.git_untrack_remote_tag()`
  are the tag equivalents (`jj tag track`/`untrack`, new in jj 0.45 — these
  bindings previously stubbed those commands). `on_message(kind, text)`
  gets what git and the remote print, a line at a time; no progress
  meter. `.auto_track_new_bookmark(settings, name)` applies the
  `remotes.<name>.auto-track-*` settings to a bookmark just created;
  `pyjj.bookmark_moves.create` calls it, so create through that.

  `Workspace.clone_git(settings, url, destination_path, remote_name=
  "origin", colocate=True) -> GitClone` is `jj git clone`
  (`trunk`: the working branch when it is the remote's default, else
  `None`; the CLI writes it and any `--branch`/`--tag` fetch patterns as
  repo presets via `commands/git/presets.py`, shared with `git init`):
  initializes a workspace, adds the remote, fetches everything via
  `git_fetch_all`, and — if the remote reports a default branch — tracks
  it as a local bookmark and checks it out (via `MutableRepo::check_out`,
  which creates a fresh empty *child* commit on top of the branch, same as
  `jj new <branch>`, not a direct `edit` onto the branch's own commit —
  editing straight onto it would let working-copy edits silently move the
  bookmark). `--branch`/`--tag` narrow the fetch (an unnamed side
  fetches nothing when the other names something — jj's own
  `is_specific` rule); `--depth` makes it shallow; `--object-hash`
  picks the new repo's hash (`git.object-hash` config when absent).
  No URL-based destination-directory auto-detection here.

  **Caveat**: the Git backend's config (including remotes) is cached for
  the lifetime of a `Workspace` object — matches the real CLI, which is a
  fresh process per command, so this never comes up there. A **long-lived**
  process (like a Python script issuing several transactions) that calls
  `git_add_remote()`/`git_remove_remote()` won't see the change reflected
  in `git_remotes()` on the *same* `Workspace`, even after
  `Workspace.load_at_head()` — you need a fresh `Workspace.load(settings,
  path)` to pick it up. `clone_git()` hits this internally too (its own
  `add_remote` and `fetch_all` steps are two different `Workspace`
  objects, with an explicit reload between them, mirroring `cli`'s own
  `git clone` command) — found via a probe script actually failing with
  "No git remote named 'origin'" before the reload was added, not by
  inspection.
- **Operation log**: `ReadonlyRepo.operation` (current op), `.operation_log()`
  (full ancestor walk via `jj_lib::op_walk::walk_ancestors`, newest first --
  same order as `jj op log`), `.resolve_operation(name)` (jj's
  own resolver: `@`, `@-`, `@+`, a unique id prefix; every command and
  `pyjj.Repo` name operations through it). `ReadonlyRepo.load_at_operation(op) ->
  ReadonlyRepo` is `jj --at-op=<id>` -- loads a full, independent read-only
  repo view as it was at `op` (`jj_lib::repo::RepoLoader::load_at`), purely
  for historical inspection; doesn't affect the repo it was called on or
  touch any workspace's actual current operation. `Transaction.restore_operation(target_op,
  what=None)` is `jj op restore` -- makes the view match `target_op` (or a
  blend of it and the current view, via `what: ["repo", "remote_tracking"]`,
  default both); doesn't commit on its own.
  `Transaction.undo()`/`.redo()` are `jj undo`/`jj redo` -- built on the same
  view-restore primitive, but each walks jj's own undo/redo-stack-jumping
  rules (mirrors `cli/src/commands/undo.rs`/`redo.rs`) so repeated calls
  behave like repeated `jj undo`/`jj redo` (going further back/forward each
  time) instead of toggling between two states. Both return `(undone_op,
  restored_to_op, description)` -- pass `description` to `.commit()`
  unchanged, since it's not just a message: it embeds the target operation's
  id in the exact format future `undo()`/`redo()` calls look for to detect
  they're looking at a chained undo/redo, and a hand-written description
  would silently break that detection. `undo()` raises `JjError` on the
  root operation or a merge of concurrent operations (matching real jj,
  which also tells you to use `restore_operation`/`jj op restore` there) --
  note that the operation right after `Workspace.init_*` (`repo.operation`)
  is *not* the true 0-parent genesis operation, it's the "add workspace
  'default'" operation on top of it; `repo.operation_log()[-1]` (empty
  description) is the genuine root, and `load_at_operation()` is what makes
  it possible to actually construct and test that "undo at the very root"
  scenario at all. `undo(workspace_name=None,
  allow_cross_workspace=False)` / `redo(...)` take the workspace the
  command runs in plus the `--allow-cross-workspace` opt-out: since jj
  0.46 undoing/redoing an operation performed in another workspace is
  refused (with jj's message and hint), and `None` skips the check,
  preserving the old behavior for direct binding callers. Undoing an
  operation whose description starts with `remove workspace` prints
  jj's warning (the directory is not restored) -- that check lives in
  the CLI, which already holds the undone op, not in the binding.
- **Op abandon**: `Workspace.op_abandon(operation) -> OpAbandonStats` is `jj
  op abandon` -- prunes `operation` (or, with `"root..head"` syntax, either
  side omittable to mean the repo root / current head ops, a contiguous
  range) from the operation log, reparenting descendant operations onto the
  range's root (`jj_lib::op_walk::reparent_range`). Unlike
  `undo()`/`redo()`/`restore_operation()` (all `Transaction` methods that
  create a *new* operation), this edits the op log directly and takes no
  `Transaction`/`commit()` -- reload (`load_at_head()`) to see it.
  `OpAbandonStats` has `.abandoned_count`/`.rewritten_count`/`.changed`
  (`False` if the abandon was a no-op, matching the CLI's own "Nothing
  changed." case). Raises if `operation` resolves to (or its range
  includes) a current head operation, or (single-operation form) the root
  or a merge operation -- same restrictions the CLI enforces.
- **Op integrate**: `Workspace.op_integrate(operation, args)` is `jj op
  integrate`: merges an operation that is no ancestor of the head (one
  `--no-integrate-operation` wrote) into the operation log.
- **Diffs**: `Commit.diff(other)` returns path-level added/removed/modified
  entries; no copy/rename detection — a rename shows up as a "removed" +
  "added" pair at the two paths. `Commit.diff_with_copies(other)` is the
  copy/rename-aware equivalent: wraps `Store::get_copy_records` +
  `MergedTree::diff_stream_with_copies` (the same primitives `jj diff --git`
  and `jj log --summary` use) to report a single `"renamed"`/`"copied"`
  entry instead, with `DiffEntry.source_path` set to the old location.
  Detection is backend-dependent: the git backend does real
  content-similarity-based rewrite tracking via `gix` (50% similarity
  threshold, matching jj's own default), but only considers a path as a
  copy *source* if it was also modified in the same diff (`gix`'s
  `CopySource::FromSetOfModifiedFiles` — an unmodified copy source won't be
  detected); the in-memory/simple test backend never detects anything (its
  `get_copy_records` is a stub that always returns empty). No separate
  copy-aware hunk-selection primitive is needed on top of this — squash/split's
  `hunks={path: [...]}` selection already operates on whichever path you
  name directly, rename or not, same as real jj. `Commit.read_file(path)`
  reads a file's (or symlink's target's) content as `bytes`;
  `Commit.file_exists(path)` checks presence. Both raise `JjError` on
  unresolved conflicts -- use `materialize_conflict()` (below) for those.
- **Conflicts**: `Commit.materialize_conflict(settings, path) -> bytes`
  renders a conflicted file as conflict-marker text, exactly like a real jj
  working copy would show it (`ui.conflict-marker-style` from `settings`'s
  config controls the marker style, `"diff"` by default -- same as jj; all
  three styles jj supports, `"diff"`/`"snapshot"`/`"git"`, are honored and
  produce genuinely different marker text -- e.g. only `"git"` includes a
  `|||||||` base-content section).
  `Transaction.resolve_conflict(commit, path, content) -> CommitBuilder`
  applies edited text back: pass back fully-resolved content (no markers
  left) to resolve the path outright, or content with some markers still
  intact to partially resolve (any of jj's marker styles are accepted for
  parsing, not just whichever one was used to materialize) -- the marker
  length is re-derived from the conflict itself each time
  (`choose_materialized_conflict_marker_len`), so it's always consistent
  between a `materialize_conflict()` call and the `resolve_conflict()` call
  that follows it, with nothing to track on the Python side. Passing back
  the untouched output of `materialize_conflict()` is a no-op (still
  conflicted). Both raise `JjError` for paths that aren't file conflicts
  (not conflicted at all, or a non-file conflict like a file/directory
  conflict, which can't be materialized as text).
  `Commit.conflict_sides(path)` gives the raw contents of a two-sided
  conflict, and `Transaction.resolve_conflicts(commit, {path: text})`
  resolves every path in one tree rewrite.

  The real `jj st`/`jj diff` editing workflow works transparently too, with
  no extra binding: `Workspace.check_out()` on a conflicted commit writes
  conflict-marker text straight to the working-copy file (same rendering
  `materialize_conflict()` produces), and `Workspace.snapshot()` parses
  hand-edited marker text back on the way in — fully resolving the path if
  the markers are gone, leaving it conflicted if the file is untouched or
  still has markers in it. This is `LocalWorkingCopy`'s own
  snapshot/checkout logic (`update_from_content`/materialize, the same
  primitives `resolve_conflict()`/`materialize_conflict()` wrap); no
  separate call is needed to keep disk and the tree in sync for
  conflicts, same as a real jj working copy.

  Building on this required fixing a real bug: `Transaction.new_commit()`
  with more than one parent was only using the *first* parent's tree,
  silently ignoring the rest, instead of actually merging them --
  `jj new a b` in real jj auto-merges and conflicts where the parents
  differ; this binding wasn't doing that at all. Fixed to use
  `jj_lib::rewrite::merge_commit_trees`, the same function real multi-
  parent commit creation uses (a no-op for the single-parent case, so this
  was a pure fix, not a behavior change for existing single-parent
  callers).
- **Squash/split**, both whole-file and hunk (line) granularity:
  `Transaction.squash(source, destination, paths=None, hunks=None,
  keep_emptied=False)` moves the named `paths` (whole files), the specific
  `hunks` (a `{path: [hunk_index, ...]}` map, indices from
  `pyjj.raw.diff_hunks(before, after)`), or — if both are `None` — the source's
  entire change, into the destination. Returns a `CommitBuilder` for the
  rewritten destination, or `None` if the selection matches nothing to move
  (mirrors `jj squash` reporting "nothing to squash").
  `Transaction.split_selected(commit, paths=None, hunks=None)` builds the
  first half of a split the same way (original parents/change_id, tree
  restricted to the selection); `Transaction.split_remainder(commit,
  first)` builds the second half (child of `first`, full original tree,
  `generate_new_change_id()`'d — always whole-tree regardless of how
  `first` was selected, since it's defined as "everything not in `first`").
  As with every other mutation here, the caller is responsible for
  `rebase_descendants()` and `set_wc_commit()` afterward; nothing happens
  implicitly.

  `pyjj.raw.diff_hunks(before, after) -> list[Hunk]` is a pure function (no
  repo access) that runs `jj_lib::diff::ContentDiff::by_line` on two byte
  buffers and returns each *changed* line-level region as a `Hunk(index,
  before, after)` — matching text is omitted, since it's not a selectable
  unit. To hunk-split/squash a path, read its content on both sides (e.g.
  `Commit.read_file(path)` on the commit and on its parent), call
  `diff_hunks(before, after)` to see what's selectable, then pass the
  indices you want back in as `hunks={path: [indices]}`. Internally, the
  hunks not selected are reconstructed from `before` and the ones selected
  from `after`, the result is written as a new file blob
  (`Store::write_file`), and it's set into the selected tree via
  `MergedTreeBuilder` before being handed to the same `jj_lib::rewrite`
   primitives the whole-file path uses.

   `pyjj.hunk` provides an AI-agent-friendly layer on top: `Spec`
   (`{"files": {path: {"hunks": [0, "hunk-<prefix>"], "new": [12, [30, 31]], "old": [12]}}, "default": "reset"}`),
   validated via **pydantic** (`Spec`, `FileSpec`). `new`/`old` select
   single added/removed lines by the 1-based, inclusive line numbers an
   agent already sees (`Read`, `grep -n`): added lines as numbered in the
   revision, removed lines as in its parent. That is the whole line-level
   model on purpose -- hunk-relative offsets and hunk-overlap ranges were
   three numbering schemes, and agents picked the wrong one. A modified
   line is a removed plus an added line, so taking only its `new` side
   keeps the old line too; `select_changes()` returns a note for that
   case, which the CLI prints. `get_hunks()`, `parse_spec()`,
   `select_content()`, `select_changes()` expose the data-in/data-out
   split; `pyjj hunk list/split/commit/squash` are the CLI wrappers
   (spec inline, `-` stdin or `--spec-file`, JSON or YAML; message `-m`
   or `--stdin`; `squash --into`).

   This whole feature — including hunk-level selection — is built entirely
   on public, CLI-independent `jj_lib` primitives (`jj_lib::rewrite::{
   restore_tree, CommitWithSelection, squash_commits}`,
   `jj_lib::diff::ContentDiff`, `MergedTreeBuilder`, `Store::write_file`).
   It does **not** reuse jj's own interactive hunk-picker UI
   (`edit_diff_builtin` in `cli/src/merge_tools/builtin.rs`, built on the
   `scm_record` TUI crate) — that lives entirely in the `cli` crate and is
   inherently an interactive-editor concern, not something `lib` exposes or
   something this library depends on. `pyjj.hunk` adds *line-level*
   filtering on top: `lines` ranges are resolved against `after` line
   numbers, per-hunk `lines` are filtered from the hunk's `added`/`removed`
   blocks before reconstruction. (A different, complementary approach
   exists too: `jj-hunk` (github.com/laulauland/jj-hunk) drives the real
   `jj` CLI as a subprocess and registers itself as jj's external
   `merge-tools` diff-editor to answer `jj split -i`/`squash -i`'s callback
   programmatically — reusing jj's actual interactive-split code paths at
  the cost of shelling out per operation. What's implemented here instead
  stays fully in-process against `jj_lib`, with no subprocess or temp-file
  round trip.)
- **External tools**: `pyjj-bindings/src/merge_tools.rs` ports jj's
  `cli/src/merge_tools/` (all but the built-in TUI), and nothing else
  runs a tool. `DiffEditor`, `DiffTool` and `MergeEditor` read the config
  (`ui.diff-editor`, `ui.diff-formatter`, `ui.merge-editor`,
  `[merge-tools.*]`) or take a `--tool` name; `editor_command` is
  `ui.editor`. Diff its jj sources on every bump.
  The currency is a tree, `pyjj.raw.MergedTree`: an editor takes two and
  returns one, `restored()` takes paths from another, `overlaid()` writes
  file contents over one, and `CommitBuilder.set_tree`,
  `Transaction.squash_selected` and `absorb(selected=)` take the result.
  So modes, symlinks and conflicts survive an edit. A command calls
  `select_changes` in `common.py` (jj's `DiffSelector::select`).
  `tests/parity/test_tools.py` compares each of them with jj.
- **Split descriptions**: since jj 0.46 `split` edits both halves in one
  editor session, not one per half. `_run_bulk_editor(settings,
  sections)` in `commands/common.py` is `edit_multiple_descriptions`,
  ported: each `(key, intro, description)` becomes one `JJ: describe
  <key> -------` section, parsed back with jj's rules (headers trim
  trailing whitespace/dashes only, first duplicate wins, missing /
  duplicate / unexpected / headerless lines fail with jj's messages)
  and cleaned with the same `cleanup_description_lines`. Keys only
  need to be unique in the buffer (jj uses temp-commit hashes; there
  are no temp commits here, so halves are `"1"`/`"2"`).
- **Revert (backout)**: `Transaction.revert_commit(commit, new_parent_ids) ->
  CommitBuilder` is `jj revert -r <commit> -d <new_parent_ids>` — computes
  the reverse of `commit`'s own change (relative to its parents) and
  applies it as a 3-way merge (`jj_lib::rewrite::merge_commit_trees` +
  `MergedTree::merge`, the same primitives `cli/src/commands/revert.rs`
  uses) on top of `new_parent_ids`. Like `new_commit`, conflicting when the
  reverse doesn't cleanly apply — e.g. reverting onto a destination that
  diverged from `commit`'s own history — rather than failing outright.
  Reverting several commits in sequence (`jj revert -r a -r b -r c`'s
  chaining) is composed in Python: call `revert_commit` repeatedly, each
  time passing the previous result's id as `new_parent_ids`. Does not
  rebase any existing descendants of `new_parent_ids` onto the new commit
  (the CLI's `--insert-after`/`--insert-before`) — compose that yourself
  with `rewrite_commit(child).set_parents([...])` + `rebase_descendants()`,
  same as arbitrary-destination rebase below.
- **Rebase to an arbitrary destination**: no single dedicated call, but
  fully achievable by composing existing primitives —
  `tx.rewrite_commit(commit).set_parents([dest_id, ...]).write()` then
  `tx.rebase_descendants()` to propagate to `commit`'s own descendants —
  matching what `jj rebase -r <commit> -d <dest>` does under the hood.
- **Not applicable**: sub-repos/submodules — `jj_lib`'s `SubmoduleStore`
  trait (`lib/src/submodule_store.rs`) is a stub (just a `name()` method);
  `DefaultSubmoduleStore` does nothing beyond that. The tree model
  recognizes `TreeValue::GitSubmodule(CommitId)` as a value, but there's no
  actual submodule checkout/update/clone machinery in `jj_lib` to bind to
  yet, experimental or otherwise — nothing for pyjj to expose here until
  upstream builds it.
- **Interdiff**: `ReadonlyRepo.interdiff(from, to, paths=None)` is
  `jj interdiff` -- how the changes `from` makes differ from the changes
  `to` makes. It rebases `from`'s tree onto `to`'s parents
  (`jj_lib::rewrite::rebase_to_dest_parent`) and diffs that against `to`'s
  tree, so unlike a plain diff it leaves out whatever changed between the
  two commits' *parents*.
- **Parallel split**: `Transaction.split_remainder_parallel(target, first)`
  is `jj split --parallel`'s second half. The chained
  `split_remainder()` can keep `target`'s tree, because a child of `first`
  shows the rest as a diff against it; a *sibling* hangs from `target`'s
  own parents, so its tree is `target`'s with the selected changes undone.
- **Placing a split**: `jj split --onto/-A/-B` extracts the selected
  changes into a commit somewhere else and leaves the rest where the
  revision was. jj gives `target`'s change id to whichever half stays
  put, so `split_remainder(target, first, new_change_id=False)` is the
  placement form -- the opposite of a plain split -- and
  `CommitBuilder.clear_rewrite_source()` on the moving half keeps one
  commit claiming to rewrite `target`, so descendants and bookmarks
  follow the right one. The order is jj's and does not commute: settle
  the descendants onto the remainder first, then move the selected half,
  which pulls the remainder back onto the revision's old parents. A
  placement revision can itself be a descendant of the split target, so
  its commit id changes in between -- `Transaction.revset()` re-resolves
  it by change id, which a rebase preserves.
- **Inserting between two revisions**: `-A` and `-B` together name both
  sides of an insertion point, and jj then keeps the child's other
  parents rather than replacing them, so the child becomes a merge.
  `_insert_between` in pyjj-cli's `commands/common.py` holds the rule for
  `new` and `revert`; `rebase` and `duplicate` get it from `jj_lib`'s
  `move_commits`, which they already hand the children to. The children
  are rebased, not re-parented: their trees have to be re-merged against
  the parents they now have.
- **Colocation is the default**: `jj git init` puts the git repo at the
  workspace root, so git tools see it too; `git.colocate = false` or
  `--no-colocate` hides it inside `.jj`. pyjj-cli follows that default.
  It matters beyond tidiness: jj only exports refs and resets HEAD for a
  colocated repo, so getting this wrong silently turns both off.
- **Git refs on every transaction**: for a colocated repo jj resets
  `HEAD` to `@`'s first parent and then exports bookmarks and tags, once
  per transaction it finishes -- `working_copy_shared_with_git` in
  `cli/src/cli_util.rs`. `pyjj.lifecycle` does the same, through `Transaction.git_reset_head()` and
  `Transaction.git_export_refs()`. Skipping it leaves `<name>@git` on
  the commit a bookmark came from, and `HEAD` wherever `git init` left
  it.
  The parity harness reads remote-tracking refs for this reason. It did
  not until 2026-09-04, and in that time pyjj-cli exported nothing and
  created non-colocated repos, with a green suite throughout. A
  dimension nothing reads is a dimension nothing is tested on.
- **Reverting one operation**: `Transaction.revert_operation(op, what=None)`
  is `jj op revert`, and it is not `restore_operation` with an older
  target. Restoring makes the view *be* a past view and drops everything
  after it; reverting merges the target operation back out, so only its
  own changes disappear. It records rewrites, so the caller must
  `rebase_descendants()` before `commit()` -- restoring records none.
- **Abandoning without touching descendants**:
  `Transaction.abandon_restoring_descendants(targets, delete_abandoned_bookmarks=False)`
  is `jj abandon --restore-descendants`. A plain abandon rebases the
  descendants and their content can change; this reparents them, keeping
  each tree verbatim. The choice is made per commit inside the rewrite
  callback, so there is no `RebaseOptions` equivalent and this drives
  `transform_descendants` directly.
- **Diffing two operations**: `ReadonlyRepo.operation_diff(other, settings,
  changes_in=None)` is `jj op diff`, with `other` the "from" side. Both
  repos come from `load_at_operation()`. Two things make it more than a
  view comparison. The indexes must merge first, or a commit visible on
  only one side cannot be looked up; the binding does that in a
  transaction it drops and never commits, so the call still only reads.
  And `changes_in` is parsed once but resolved *twice*, against each repo
  separately -- a symbol can name different commits, or none at all, on
  the two sides. `ReadonlyRepo.merge_operations(ops)` comes with it: the
  "from" side of a merge operation is its several parents, and they must
  fold into one operation before a repo view can be loaded from them
  (the binding follows `cli`'s own wrapper: merge with no workspace name,
  description or attributes, and return the merged operation).
  The result names its two sides `before`/`after`, not jj's `from`/`to`,
  because `from` is a Python keyword and an attribute called that would
  be unreachable.
- **Garbage collection**: `ReadonlyRepo.gc(max_age_secs=0.0)` is
  `jj util gc`. Two stores hold garbage and both are swept -- the
  operation store drops operations unreachable from the current head,
  the commit store drops objects no commit in the index refers to -- and
  what "drop" means is the backend's business, so the Git backend runs
  `git gc`. Like `cli`'s own `cmd_util_gc`, the binding calls
  `op_store().gc()`, then `store().backend().gc()` with the heads
  `index().all_heads_for_gc()` lists.
  Anything newer than the cutoff survives whether reachable or
  not, because a concurrent process may not have referenced its new
  objects yet. Two traps. The sweep starts from the repo's *own*
  operation, so collecting from a repo loaded at a past operation would
  delete everything the newer operations added; `jj` refuses that, and
  the caller must make the same check because the binding cannot tell.
  And its effect is invisible through the repo's own API -- what it
  removes was unreachable by definition -- so no test can assert an
  object went, only that the sweep ran and the repo still works.
- **Backend name**: `ReadonlyRepo.backend_name` is `jj util backend
  name` -- the string written to `.jj/repo/store/type` when the repo was
  created. It names the storage format, not the remote or the working
  copy.
- **Disk diff**: `jj util diff <path1> <path2>` compares two files on
  disk through the same `--git`/`--color-words`/`--tool`/`--context`/
  `-w`/`-b` machinery every other diff uses: `--git` prints the
  `diff --git` header with the paths as given and unified hunks (no
  index/mode lines, which need a repository behind them),
  color-words prints `Modified <after> (<before> => <after>):`, and
  anything else (a short listing format, an external `--tool`) prints
  nothing, exactly like jj's `show_diff_bytes` omitting the block.
  Identical files print nothing at all. It never touches the
  repository -- no snapshot, no workspace needed -- so it builds
  settings with `settings_for`, not `_load`. Two facts worth knowing:
  `-w`/`-b` only thin the `--git` hunks (color-words renders the words
  regardless, on both sides), and a missing path fails with jj's
  `Cannot access {path}` / `Caused by: ... (os error N)` shape.
- **Whether a snapshot did anything**: `Workspace.snapshot()`'s stats
  dict carries `changed`. The binding already returned early without
  writing when the walk found the same tree; the flag just says which
  path it took. `jj util snapshot` reports exactly this, as the
  difference between "Snapshot complete." and "No snapshot needed."
- **Read-only probes for `workspace clean`**:
  `Workspace.has_unrecorded_changes(settings)` runs the snapshot walk and
  releases the lock unfinished, so it records no operation. It compares
  disk to the working copy's *own* recorded tree, not the view's commit,
  so it answers for a stale working copy, which `snapshot()` refuses.
  `ReadonlyRepo.contains_changes(onto, base, tip)` three-way merges
  `base -> tip` onto `onto` and reports whether the tree stays the same:
  work that reached trunk as other commits (a squash or rebase merge).
  An empty `base -> tip` answers false, since every tree contains it.
  Both may write unreferenced objects to the store, never to the op log.
  `Workspace.tracked_files()` lists the working copy's own recorded tree
  inside its sparse patterns, right for a stale one too: a file on disk
  outside it is one jj does not have, and no commit keeps it.
- **`workspace clean`'s rules** live in `pyjj/pyjj/workspace_clean.py`
  (`policy`, `decide`), for the CLI and `Repo.clean_workspaces` alike.
  Age is `head_time`: the newer of `@` and its parents. Config:
  `pyjj.workspace-clean.grace` and `.rebuildable`. `/proc` cannot show an
  idle agent, whose process stays where its session started; the grace
  is what protects that one.
- **`workspace list`'s note** (`[N behind main, changed ..., owner ...]`)
  is pyjj's own: `workspace_status.read`, printed only where `trunk()` is
  not root, so the row stays jj's in the corpus. The owner is the session
  that last wrote there: `workspace_owner.record`, called by
  `lifecycle.write` and `workspaces.add`, in `.jj/pyjj-owner.json`. Not
  an operation attribute: `op log` prints those.
- **Diff stats**: `Commit.diff_stats(other, settings, paths=None)` is what
  `--stat` needs, mirroring `DiffStats::calculate`. Each side is
  materialized first, so a conflict counts its marker lines the way jj
  counts them, and every differing hunk gives its left lines to `removed`
  and its right lines to `added` -- a replaced line counts once on each
  side. Binary is jj's (and git's) heuristic, a NUL byte in the first 8000
  bytes, and such a file reports `None` for both counts with only
  `bytes_delta` meaning anything. Kept separate from `diff()` rather than
  added as fields on `DiffEntry`, because it reads file content and
  `diff()` does not.
- **Scratch checkouts**: `RunPool(repo_path, size, clean=False)` and the
  `RunSlot` it hands back are what `jj run` executes commands in. A slot
  is a bare `TreeState` under `.jj/run/default/<n>/`, so it has no
  workspace and no entry in the repository view -- a real workspace would
  show up in `working_copies` and change what every reader sees. Slots
  persist between invocations so a build tree survives, and the file
  `state/tree_state` doubles as a dirty marker: it is deleted before the
  checkout and only written back by `finish()`/`discard()`, so a crashed
  job leaves a slot the next acquisition wipes instead of trusting.
  `finish(success)` snapshots and returns `(dirty, tree_id)`, with no
  tree when `success` is false. The tree-state settings and the 64 kB
  `max_new_file_size` are hardcoded, copied from
  `cli/src/commands/run.rs`, not read from the user's config.
  `RunPool(..., sparsity=None)` narrows what each acquisition checks
  out: `None` (the default, and what `--sparse-patterns full` passes)
  materializes the whole tree, `[]` (`empty`) nothing, and anything
  else (`copy` resolves to the invoking workspace's own patterns in
  the CLI) those patterns -- re-applied on every acquisition, so a
  reused slot narrows again instead of keeping the last run's files.
  `pyjj/run.py` drives them, for `run` and for `bisect run --isolated`
  (`discard=True`). `--sandbox` wraps the command in bubblewrap with the
  slot bound over the workspace root. The bind hides `.jj` and `.git`:
  bind `.jj` back in and a `jj` inside snapshots the slot's files into
  the user's `@`. bwrap's own failures exit 1, a "bad" revision to a
  bisect, so `_check_sandbox` and `_check_program` rule them out first.
- **Writing a run's results back**: `Transaction.run_rewrite(targets,
  new_trees, restore_descendants=False)` takes `{commit_id_hex: TreeId}`
  and drives `transform_descendants` with jj's four cases. By default a
  target gets the *merge* of command result, original tree and rebased
  tree, so an ancestor's rewrite and the command's own edit both land,
  and outside descendants rebase normally. With `restore_descendants` a
  target gets the command result verbatim and outside descendants are
  reparented, so their trees do not move. Returns
  `(rewritten, reparented)`.
- **The root commit is immutable**: every rewrite entry point refuses it
  (`rewrite::reject_root`, and the parent check in `CommitBuilder.write`).
  This is not a policy choice -- jj_lib *asserts* on the root commit in
  `Store::write_commit`, `MutableRepo::record_abandoned_commit`,
  `CommitBuilder::set_parents` and `MutableRepo::new_parents`, and an
  assertion inside a native extension aborts the interpreter instead of
  raising something Python can catch. `jj` never reaches them because
  its CLI runs `check_rewritable` first, but the bindings are a library:
  a caller can skip that check, so the guard sits here too and uses jj's
  own wording.
- **The wider immutability check**: `Transaction.check_rewritable(settings,
  commits)` is jj's own guard -- it intersects `commits` with whatever
  `immutable()` resolves to and raises on the first hit, naming it the
  way jj does. Policy, not safety, so it lives beside `reject_root`
  rather than replacing it: a caller who skips this check must still not
  be able to crash the interpreter. It needs the `immutable()` alias
  from jj's bundled `revsets.toml`, so `UserSettings(load_config=False)`
  cannot run it, and the error says so.
  pyjj-cli calls it from every rewrite command, through
  `_check_rewritable` in `commands/common.py`, with the target set jj's
  own call site uses. Two commands compute their targets in Rust, so the
  check happens there instead: `Transaction.absorb()` checks the
  destinations a hunk actually lands in, and `Transaction.fix_enumerate()`
  checks its source roots. Both take `check_immutable`, off by default:
  the check needs loaded config, and a primitive must not impose policy
  the caller did not ask for. pyjj-cli passes `True`. The target sets
  are not all obvious -- `parallelize` checks only the commits whose
  parent list changes, `rebase` checks targets under `-r` and roots
  under `-s`/`-b`, `squash` checks source and destination, and
  `simplify-parents` and `unsign` check the whole target set rather than
  the subset they would go on to rewrite. Read jj's call site before
  changing one.
  `-A`/`-B` add a second check: those flags rebase whatever followed the
  insertion point, so `new`, `duplicate`, `revert` and `rebase` check
  the followers as well. The commit being inserted is new, and needs no
  check of its own.
- **Deliberately deferred**: `jj_lib::rewrite::{find_recursive_merge_commits,
  find_duplicate_divergent_commits}` are internal helpers for the CLI's
  fuller `move_commits`-based multi-revision rebase (divergence detection),
  consistent with that machinery already being out of scope for `rebase()`
  above.

## Reproducible builds

`nix build .#foo` / `nix develop .#foo` (flake installable syntax) are
**banned** in this repo — never use them, including for quick one-off
checks. Flakes copy the *entire* source tree into the Nix store as one unit
before evaluating anything, on every single invocation, which is needless
overhead for a fast local loop. This repo evaluates through `default.nix`
(this repo's real outputs — packages, devShells — the single source of
truth) via [flake-compatish](https://github.com/lillecarl/flake-compatish)
(`nix/compat.nix`), which evaluates flake.nix without the flake CLI's
mandatory store-copy step. `overrides.self` in `nix/compat.nix` points
straight at the live repo directory:

```
nix develop --file . shells.default --command bash   # fast Rust loop for pyjj-bindings
nix develop --file . shells.pyjjui  --command bash   # editable-install dev loop (pyjj/pyjj-cli/pyjjui)
nix build --file . pyjj-bindings                     # native module only
nix build --file . pyjj                              # pythonic wrapper
nix build --file . pyjj-cli                          # CLI
```

**Use `--file .`, never bare `-A`.** On current Nix the legacy
`nix-shell`/`nix-build` front-ends are shims into the unified CLI, and in a
directory containing a `flake.nix` they resolve `-A` against *flake outputs*.
This repo's `flake.nix` deliberately declares none, so
`nix-shell -A shells.pyjjui` fails with "attribute 'shells' not found".
`--file .` bypasses flake resolution and evaluates `default.nix` directly —
no `flake.lock` consultation, no whole-tree store copy.

**Remote builders.** Big Rust builds (jj itself, fresh binding trees) go much
faster delegated to the nix-community build boxes:

```
--builders @/home/lillecarl/tmp/builders --max-jobs 0
```
Append to any `nix build`/`nix develop` invocation (`--max-jobs 0` forces
full delegation; drop it to build locally in parallel). The builders file is
machine-local — check it exists before relying on it (and substitute your
own path outside this machine; `$HOME/tmp/builders` is the same file).

The top-level `jj` attribute (`nix build --file . jj`) is the reference
CLI binary, pinned via the `jj-vcs` flake input to the same upstream
release as `pyjj-bindings`' jj-lib crate pin — keep that input tag in
sync when bumping the crate. The parity suite prefers whatever
`PYJJ_PARITY_JJ` names, else `jj` on PATH, so point it at this build
(`$(nix build --file . jj --no-link --print-out-paths)/bin/jj`) when you need the
version-matched comparison.

`flake.nix` still exists, but only to pin inputs and produce `flake.lock`
for `nix/compat.nix` (flake-compatish) to read directly — it declares no
packages/devShells outputs of its own, so there's nothing to fan out across
systems and nothing to drift from `default.nix`.

Each project directory (`pyjj-bindings/`, `pyjj/`, `pyjj-cli/`, `pyjjui/`)
*is* its own Nix `src`, full stop — no shared-tree exclude-filter to keep
in sync, unlike when this lived inside the jj monorepo. Editing one project
can never change another's derivation hash. `pyjj-bindings/package.nix`
still excludes `target/` (Rust build artifacts) from its own directory,
same idea, much smaller blast radius.

Both the classic path and the flake path build from the repo's dirty Git
tree, which only reflects files jj has synced into Git's index — and that
sync happens as a side effect of running a `jj` command (any of them; `jj
status` is the cheap one), not automatically the instant a file is
written. Run a `jj` command (so brand new files show up as `A` in `git
status --short`) before building after adding new files, or the build may
fail with a stale-looking "file not found" error for a module that very
much exists on disk.

## Async API

One mechanism backs every `_async` method: `pyjj-bindings/python/pyjj_bindings/_async.py` wraps
the sync method in `anyio.to_thread.run_sync`, so it works on asyncio and
trio alike. The lists there name which methods get one.

- The sync method must release the GIL (`py.detach`) for the whole of its
  jj_lib work, or the worker thread frees nothing. `ReadonlyRepo` and
  `Commit` methods detach directly; their state is `Send + Sync`.
- **`Workspace`** holds `Box<dyn WorkingCopy>` (`Send`, not `Sync`) in a
  `Mutex`. `PyWorkspace::with_ws` takes the mutex with the GIL released.
  Nothing may attach to Python while holding the mutex: a holder that
  waits for the GIL deadlocks against a GIL holder that waits for the
  mutex. Return Rust values from the locked section and convert after.
- A heartbeat test (`pyjj/tests/test_asyncio.py`) proves the event loop
  keeps running.
- **`Transaction`/`CommitBuilder` have no async API, on purpose.**
  `PyTransaction` is `#[pyclass(unsendable)]` because jj_lib's
  `MutableRepo`/`Transaction` isn't even `Send` (holds a `Box<dyn
  MutableIndex>`, and that trait doesn't declare `Send` — confirmed via a
  throwaway `assert_send::<T>()` compile check, since deleted). There's no
  safe way to move it to a worker thread at all: `to_thread.run_sync` would
  crash with a hard `unsendable` panic (`assertion left == right failed:
  ... is unsendable, but sent to another thread`) the instant it touched a
  Transaction from any thread but the one that created it — confirmed
  empirically, not just reasoned. Use `Transaction` synchronously; it's
  fine to call its methods inline inside an `async def`, they just won't
  yield to the event loop while running, same as any synchronous call.
  (A `Mutex`-based fix like `Workspace`'s doesn't apply here — `Mutex<T>`
  is only `Send`/`Sync` if `T: Send`, and `Transaction` isn't.)
- **`Repo.atomic_async`** is that pinned thread, at the session layer:
  `_PinnedThread` runs the whole sync `atomic()` block, snapshot to
  commit, on one OS thread, and each `AsyncAtomic` verb awaits it.
  Nothing on the event loop may keep the last reference to the
  transaction: pyo3 refuses to drop it there (an unraisable warning,
  and a leak). So the handle is released on the pinned thread, frames
  added there are cut from an error's traceback (kept as a note), and
  no loop-side frame keeps the call's function. `test_session.py`
  turns that warning into a failure.
- Typing: `fix_stub.py` adds every `*_async` sibling to the generated
  `_native.pyi`, typed like its sync method. The package build runs it.

## Notes

- `pyjj-bindings/Cargo.toml` pins `jj-lib` to a specific crates.io version
  (currently `0.48.0`) rather than a path dependency into a jj checkout.
  Bumping it can require source changes on this side too. Read the
  0.48.0 sources from `~/.cargo/registry/src/*/jj-*-0.48.0`, not a jj
  checkout at some other revision.
  jj 0.48 split out `jj-config`, `jj-working-copy`,
  `jj-local-working-copy`, `jj-simple-stores` (all re-exported from
  `jj_lib`) and: `MutableRepo::rewrite_commit`, `Store::root_commit`,
  `CommitRewriter::reparent`, `resolve_user_expression`,
  `IdPrefixContext::populate` and `IdPrefixIndex::shortest_commit_prefix_len`
  are async; `Transaction::new(&repo)` reads operation metadata
  (hostname, username, `debug.operation-timestamp`) from the settings the
  repo was loaded with, so `open_tx` takes no settings;
  `WorkingCopyFreshness` is in `jj_lib::workspace`, `StoreFactories` in
  `jj_lib::store_factories`; `to_file_merge` is `to_file_id_merge` (and
  ignores directory terms that cancel); jiff 1.0 renames `Zoned` to
  `ZonedDateTime`. Pin `sapling-renderdag` and `jiff` to the versions in
  jj's own `Cargo.lock` (`cargo update -p X --precise V`): graph bytes
  depend on renderdag. jj 0.47 split
  `jj-lib` again (`jj-default-index`, `jj-dsl`, `jj-git-backend`,
  `jj-local-util`; `Commit` now lives in `jj-core`), and: `parent_tree`,
  `is_empty`, `is_discardable` and `rebase_to_dest_parent` take
  `repo.index()` rather than the repo; `Commit::is_hidden` is gone
  (`resolve_change_id` + `has_visible`, as the templater does);
  `MergedTree::diff_stream*` became `diff*`, and `entries_matching`/
  `conflicts` are streams; `MergedTreeBuilder::set_or_remove` takes an
  `Option<TreeValue>`, with `set_or_remove_merge` (fallible) for merges;
  `count_estimate`, `TreeState::check_out`/`set_sparse_patterns` are
  async; `Workspace::load` became `DefaultWorkspaceLoaderFactory.create(
  path)?.load(...)`, and `init_*` take the workspace name (jj passes
  `WorkspaceName::DEFAULT`); `Workspace::load_at_head()` replaces
  `repo_loader().load_at_head()`, which now takes a workspace name;
  `git::reset_head` takes `(old_wc_commit, new_wc_commit)` -- the old one
  is how jj leaves the git index alone on `describe -r@`;
  `GitFetch::fetch` takes the `GitFetchRefExpression` itself;
  `GitPushStats::unexported_bookmarks` is gone (a push exports nothing);
  backend `gc` is a `Backend` trait method; `RevsetParseContext` takes
  `current_time: jiff::Zoned`; `remove_repo_config_dir` is
  `remove_config_dir`; and `revsets.git-sign-on-push` joined the defaults.
  These files are copies of jj's CLI and need re-copying on every bump,
  diffed first: `pyjj-bindings/vendor/*.toml` (`cli/src/config/*.toml`:
  every layer of jj's `default_config_layers`, loaded in its order, so
  `config get` and the CLI see jj's built-in values),
  `pyjj-bindings/src/source_symbol.rs`
  (`cli/src/source_symbol.rs`, the `@@ ... @@ fn name` hunk-header
  context and color-words `    ...    symbol` rows),
  `pyjj-cli/src/pyjj_cli/data/config-schema.json`,
  `pyjj-cli/src/pyjj_cli/data/help/*.md` (`docs/*.md`, with `KEYWORDS`
  in `commands/help.py`).
  Diff `cli/src/config/templates.toml` too: builtin templates are
  hand-ported, so a changed one (0.47: `(current)` in `workspace list`,
  `(absent)` sides of a conflicted ref; 0.48: `show`'s `Tags     :` line
  lists `local_tags` then `remote_tags`) only shows as a corpus failure.
  Diff `cli/src/commands/**` too (`git diff --stat vOLD vNEW --
  cli/src/commands cli/src/cli_util.rs`): CLI-only behaviour changes
  reach no binding and show only where a scenario exercises them.
  jj 0.46 moved
  `Merge::{added_ids, removed_ids, has_conflict}` to
  `{present_adds, present_removes, !is_resolved()}` (in `jj-core`),
  `SignBehavior` from `jj_lib::signing` to `jj_lib::settings`,
  `SimpleWorkspaceStore` from `jj_lib::workspace_store` to
  `jj_lib::simple_workspace_store`, replaced `UserSettings::from_config`
  with `from_config_and_home_dir` (pass the canonicalized
  `etcetera::home_dir`, the `~` config values expand against), removed
  `Store::gc` (call `op_store().gc()` plus `GitBackend::gc()` instead),
  added `Bisector::new`'s `verify_preconditions` third argument, made
  revset `parse` return `UserRevsetExpression` with `resolve_user_expression`
  yielding a borrowed `ResolvedRevset` (`into_inner().0` recovers the
  `Arc<ResolvedRevsetExpression>`), raised MSRV to 1.97.1, and added a
  `revsets.git-push` default (re-copied into `vendor/revsets.toml`); jj 0.45 split
  core types into a new `jj-core` crate (`MergedTreeValue` moved to
  `jj_lib::backend`, `RepoPathUiConverter` to `jj_lib::ui_path`),
  async-ified several primitives (`Commit::is_hidden`,
  `resolve_change_id`, `track_remote_bookmark`,
  `shortest_change_prefix_len`), removed `FetchTagsOverride` (tag
  selection is purely refspec-driven now) and `View::git_head` (now
  per-workspace `git_heads`), renamed `remove_wc_commit` to async
  `remove_workspace`, and changed `merge_operations` to commit the merge.
  `gix` must track jj's own gix line feature-for-feature (see the comment
  in `Cargo.toml`), and `Workspace::init_*_git`'s third
  `gix::hash::Kind` parameter (absent from crates.io's `0.43.0`) is now
  exposed as `--object-hash`. Check for similar API drift whenever
  bumping the pin.
- `gix-odb` comes from the `pyjj` branch of `Lillecarl/gitoxide`
  (`[patch.crates-io]` in `pyjj-bindings/Cargo.toml`): the released crate
  plus a retry in `finalize_object_at`, tested on its branch
  `loose-object-retry`. A gix bump needs both branches redone on the new
  release commit (`.cargo_vcs_info.json` in the crate names it), and the
  hash in `pyjj-bindings/package.nix`. cargo only warns when the patch
  matches no version: `test_object_writes.py` is what fails.
- Two live-verified 0.46 behaviors that look like bugs but are jj's
  own: revset `description()` no longer substring-matches a bare word
  (`description(left)` matches nothing; `description(substring:left)`
  does), and `jj util diff --tool=<external>` never invokes the tool,
  exiting 0 silently -- unlike in-repo `jj diff`, which runs it and
  reports `Failed to generate diff`. Both confirmed against the pinned
  binary, and pyjj-cli matches both.
- `pyjj-bindings/Cargo.lock` and `pyjj`/`pyjj-cli`/`pyjjui`'s own
  `pyproject.toml`-declared dependencies are independent of each other.
- `pyjj`/`pyjj-bindings` versions track the jj release (`0.48.0`);
  `pyjj-cli`/`pyjjui` version independently (`0.1.0`). A
  version-consistency audit that flags the split as drift is wrong.
- `pyjj/pyjj/raw.py` re-exports the bindings wholesale. A new binding
  exception class also goes into `pyjj/pyjj/__init__.py` by name.
- `shells.default`'s `shellHook` unsets `PYTHONPATH`: nixpkgs' `python3` wrapper
  sets it to its own site-packages, and if that leaks into a project venv
  built against a *different* python minor version, the venv's `sysconfig`
  can shadow-import the wrong version's `_sysconfigdata_*` module (the
  module name collides on ABI/platform, not version). This silently gives
  tools like `maturin`/`pyo3-build-config` the wrong lib name/dir/ABI tag —
  bit us directly as a `cp313`-built extension module getting saved to disk
  as `....cpython-314-....so`, which the venv's real 3.13 interpreter then
  refused to import.
