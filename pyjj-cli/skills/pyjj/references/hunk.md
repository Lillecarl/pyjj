# `pyjj hunk`: select changes inside a file

For one file holding two concerns, down to adjacent lines. Whole files: `pyjj split` ([splitting.md](splitting.md)).

## Workflow

1. `pyjj hunk list --format text [PATHS]` — every changed line with its number:

   ```
   M src/foo.py (2 hunks)
     hunk 0 replace hunk-9f03d89aeea6
       -12 old_name = 1
       +12 new_name = 1
     hunk 1 insert hunk-41c07a2b9e10
       +30 def helper():
       +31     return 2
   ```

   `-N`: removed line, numbered as in the parent. `+N`: added line, numbered as in the revision (the working-copy file for `@`, same as `Read`/`grep -n`).
2. Write a spec naming what goes in the new commit.
3. `pyjj hunk commit SPEC -m MSG` (add `--dry-run` first if unsure). Repeat; the rest stays in `@`.

## Spec

JSON or YAML. Paths repo-relative.

```json
{"files": {"src/foo.py": {"new": [12, [30, 31]], "old": [12]},
           "src/bar.py": {"action": "keep"}},
 "default": "reset"}
```

| Key | Selects |
|---|---|
| `"new": [LINE, ...]` | added lines, by `+N` number |
| `"old": [LINE, ...]` | removed lines, by `-N` number |
| `"hunks": [0, "hunk-9f03d89aeea6"]` | whole hunks: index, or id / unique id prefix |
| `"action": "keep"` / `"reset"` | whole file in / out; alone in its entry |
| top-level `"default"` | changed files the spec does not name: `reset` (default) out, `keep` in |

- LINE: `12` or `[12, 14]`, 1-based, both ends included. The list holds LINEs: `"new": [7, 13]` is lines 7 and 13; `"new": [[7, 13]]` is lines 7 to 13. Unchanged lines inside a range are ignored; a range with no changed line fails and lists the changed ones.
- `new`, `old` and `hunks` add up.
- **A modified line is `-N` plus `+N`.** Take both (`"new": [12], "old": [12]`) to move the change. `new` alone adds the new line and keeps the old one beside it; the command prints a `Note:` when it sees that.
- A spec path the revision does not change fails and lists the paths it does change.
- Binary files: `action` only.
- `default: keep` also takes files you did not mean to touch (e.g. a spec file written into the repo). Prefer naming files.

## Commands

| Command | Result |
|---|---|
| `pyjj hunk commit SPEC -m MSG` | Selection becomes a commit before `@` (description MSG, keeps `@`'s change id); the rest stays in a new `@`. |
| `pyjj hunk split [-r REV] SPEC -m MSG` | Same for any revision: selection first (with MSG, keeps the change id), rest second (keeps the description). |
| `pyjj hunk squash [-r REV] SPEC` | Selection moves from REV (default `@`) into its parent. |
| `pyjj hunk squash [--from REV] --into REV SPEC` | Selection moves into any revision; `-r` and `--from`/`--into` exclude each other, as in `pyjj squash`. |
| `pyjj hunk schema` | JSON Schema of the spec. |

- SPEC: inline, `-` for stdin, or `--spec-file PATH` instead. Message: `-m MSG` or `--stdin`.
- `--dry-run` writes nothing and reports; `--abort-on-conflict` writes nothing and exits 1 on a new conflict.
- Line numbers in `new` stay valid between successive `hunk commit`s on `@` (the file does not change); `old` numbers and hunk indices shift. Re-list after each step when using them.
- `hunk list` JSON (default format) carries `removed`/`added` text and `old`/`new` `{start, lines}` per hunk.
