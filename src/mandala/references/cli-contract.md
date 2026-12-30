# Mandala CLI contract

Tested baseline: Mandala CLI v0.5.2
CLI check: `mandala --version`

This reference describes the production code and tests at tag `v0.5.2`, release commit `e87eee376834c70627b20724a23073ad1311c5af`. The Skill does not bundle the CLI.

## Invocation

```text
mandala [--project DIR] <command> [flags] [arguments]
mandala --version
mandala --project /path/to/project show --json
mandala --project /path/to/project status --json
```

`--project` is a global option **before** the command. It takes a project root, not `<root>/.mandala`. On Linux and macOS the path may be absolute or relative to the invocation directory. On Windows, all project operations require an explicit fully qualified local drive path (for example, `C:\path\to\project`); implicit discovery from the current directory and relative `--project` paths are refused with `E_STATE_INVALID` (exit `2`), while standalone `--version` and `--help` are unaffected. Command flags precede positional arguments, for example `mandala add --optional security.audit`. `mandala --help` and `mandala <command> --help` provide command syntax discovery.

`mandala --version` checks CLI availability and the installed build version. Use it alone, without `--project`, a command, or other arguments. A parsed `--version` combined with other arguments returns `E_USAGE` and exit `2`; root `--help` can short-circuit parsing before later flags (for example, `mandala --help --version` returns help with exit `0`). The version check does not inspect or change project state. A release installed with `go install github.com/cottondesu/mandala/cmd/mandala@v0.5.2` (Go 1.26 or later; on macOS, `CGO_ENABLED=1` is required to verify extended ACLs) prints `mandala v0.5.2` followed by a newline, with exit `0`. The version comes from Go module build metadata; a local development build may report `mandala (devel)` instead and does not confirm the released baseline. A build installed with `@latest` is not the pinned baseline either.

| Command | Syntax and result |
| --- | --- |
| `init` | `init <goal>` creates one active state at the target directory. |
| `add` | `add [--optional] <id>` adds an open cell. |
| `mark` | `mark <id> <open\|done\|na>` changes a leaf status. |
| `done` | `done <id>` is shorthand for `mark <id> done`. |
| `status` | `status [--json]` prints counts and required gap count; exit `1` means required gaps remain. |
| `gaps` | `gaps [--required] [--json]` lists open leaves. |
| `show` | `show [--json]` shows the goal and complete sparse cell tree. |
| `batch` | `batch [--file <path>\|-] [--dry-run] [--json]` applies validated multi-operation documents; see below. |
| `clean` | `clean` removes valid, trusted `state.json` only on explicit request, keeping `.mandala/`. |

All commands are noninteractive. Successful mutations have no stdout. Errors go to stderr, except that a successful `init` inside an unverifiable Git layout prints one best-effort notice line to stderr.

## Project and state lifecycle

State lives at `<project>/.mandala/state.json` with `schema_version: 1`. `init` uses the explicit `--project` directory or (on Linux and macOS) the current directory, refuses to overwrite state, and refuses a nested project below an existing `.mandala` boundary. For `add`, `mark`, `done`, `status`, `gaps`, `show`, and `batch`, an explicit project directory is checked directly. Without `--project` (Linux and macOS only), the CLI resolves symlinks and searches the physical current directory and its parents via verified directory handles; the nearest `.mandala` boundary wins. A broken nearest boundary is an error, not a reason to fall back to an ancestor: it is refused with `E_STATE_INVALID` (exit `2`), and so is a search-only directory that cannot be opened and verified; neither is skipped.

`clean` does **not** search parents. It acts only on the current directory (Linux and macOS) or the explicit `--project` directory. It removes only a valid, trusted `state.json` (regular file, single hard link, owned by the effective/current user, not writable by other users), preserves unrelated files under `.mandala/`, and never removes `.mandala/` itself, even when empty (earlier versions removed an empty `.mandala/`). The empty `.mandala/` remains the nearest boundary: `show`, `status`, `gaps`, `add`, `mark`, `done`, and `batch` report `E_NO_PROJECT` (exit `2`) instead of falling through to an outer project, and `init` at the same location reuses that `.mandala/` (nested `init` below it remains refused). Repeating `clean` when `state.json` is absent succeeds with exit `0`; it does not create `.mandala/` where none exists. An invalid or corrupt state, a hard-linked `state.json`, or a `state.json` writable by others is retained with `E_STATE_INVALID` (exit `2`). Do not delete `.mandala/` or judge `clean` success by directory disappearance; verify through `show --json` returning `E_NO_PROJECT`. Completion or zero gaps never invokes `clean` automatically.

When `init` creates state within a Git working tree, the CLI ensures `.mandala/` is ignored via repository-local Git exclude when needed. Only after the project and ancestor trust checks pass does `init` update `.git/info/exclude`, and only for a verifiable ordinary Git working tree: the nearest `.git` is a plain directory, its gitdir equals its commondir, and `.git`, `.git/info`, and the single-link `exclude` file pass the protection checks. In unverifiable layouts (linked worktree, separate gitdir, gitfile submodule, symlinked `.git`), `init` leaves Git metadata untouched, publishes state with exit `0` and empty stdout, and prints one best-effort notice line to stderr. An unverified Git metadata protection or a hard-linked `exclude` fails with `E_IO` (exit `2`) and creates no state. The CLI does not modify `.gitignore` or global Git configuration. The Skill must not edit either Git exclude or `.gitignore` itself. State files and auxiliary files under `.mandala/` are CLI-owned; the Skill uses CLI commands for transitions and creates no auxiliary files there.

### Project trust and platform scope

Before any read or write (including `init`, before touching Git exclude or creating `.mandala/`), Mandala holds the project root, `.mandala/`, every ancestor up to the filesystem anchor, and `state.json` through verified handles, checking filesystem type, owner, permission bits, and ACLs through those handles; on Unix, `state.json` opens are non-blocking so that non-regular files are refused without waiting. Two error codes share exit `2`. `E_STATE_INVALID` covers corrupt or invalid JSON or schema, existing state or a nested boundary on `init`, directory identity changes during an operation, a search-only directory that cannot be opened for verification, and every project-trust or platform-scope refusal: unsupported filesystem, sticky or group/other-writable ancestor such as `/tmp`, owner mismatch, excessive `.mandala/` mode or other-user ACL entries, macOS `CGO_ENABLED=0` builds, Windows omitted, relative, or non-drive project paths or reparse points, and non-regular, multi-link, or other-writable `state.json`. `E_IO` covers pure I/O failures (stdout write errors, a missing or non-regular `batch --file` such as a FIFO, exclusive publish primitive failures, leftover `.state-*` removal failures) and Git exclude binding or protection checks. Mandala never rewrites owners, modes, or ACLs; agents and Skills must never run `chmod`, `chown`, ACL edits, or unapproved directory moves to bypass a refusal: report the error and stop.

- **Linux**: `ext4`, `XFS`, and `Btrfs` only. Ancestors must be owned by `root` or the effective user with no group/other write permission (sticky world-writable directories such as `/tmp` are refused). Project root, `.mandala/`, and `state.json` must be owned by the effective user; `.mandala/` must deny group/other access (`0700`) and have no POSIX ACL entries for other users; `state.json` must be a regular file with 1 hard link that is not writable by others.
- **macOS**: local `APFS` with ownership enabled only, with the same owner and mode rules plus extended ACL verification through the open descriptor: no allow ACE may grant write or change rights or carry inheritance flags, `.mandala/` admits no allow ACE at all, and recognized deny ACEs are allowed. `CGO_ENABLED=0` builds refuse every project operation with `E_STATE_INVALID`.
- **Windows**: fixed local `NTFS` only. `--project` accepts only a fully qualified local drive path such as `C:\path\to\project`; cwd discovery, relative paths, reparse points, substituted, network, virtual, or removable drives, UNC paths, `\\?\` device paths, and non-NTFS filesystems are refused with `E_STATE_INVALID`. Project root, `.mandala/`, and `state.json` must be owned by the current user; ancestors may be owned by the current user, `SYSTEM`, `Administrators`, or `TrustedInstaller` as long as others cannot delete or replace them. `.mandala/` uses a protected DACL for the current user, `SYSTEM`, and `Administrators` only (an existing `.mandala/` that grants or inherits others is refused, never rewritten); `state.json` must be a regular file with 1 hard link.

Relative `batch --file` paths resolve against the invocation directory on every platform, Windows included.

## Cells and gaps

IDs are lowercase ASCII, one or two dot-separated segments (`root` or `root.child`). Each segment begins with `a`–`z`, followed by at most 63 lowercase letters, digits, or hyphens; each segment is at most 64 characters. There are at most eight root cells, eight children per root, 72 cells total, and two levels. The CLI cannot rename IDs.

`add <id>` creates a required cell. `add --optional <id>` creates an optional one. Children of an optional parent remain optional even without `--optional`; a required parent may have optional children. Adding the first child expands its parent, which then ceases to count as a leaf gap. A `done` or `na` parent must be reopened before a child can be added. Expanded parents cannot be marked `open`, `done`, or `na` while they have children.

Only open **leaf** cells are gaps. `gaps` includes optional open leaves by default, with `[optional]` in text. `gaps --required` filters optional leaves; optional gaps never cause exit `1`. `show --json` has `schema_version`, `goal`, and ID-sorted `cells` with `id`, `parent`, `status`, and `required`. `gaps --json` has `schema_version` and a `gaps` array of `id` and `required` entries. JSON is valid even when required gaps make `gaps` exit `1`; an empty result uses an empty array. JSON output schema versions (`show`, `gaps`, `status`) and the state schema version are distinct contracts, all `1` in this baseline.

| Exit | Meaning |
| --- | --- |
| `0` | Success; for `status` and `gaps`, no required gaps. |
| `1` | `status` or `gaps` found required gaps; this is a valid domain result. |
| `2` | Usage, project, state, or I/O error. |

Zero required gaps means only that the **currently declared required leaf cells are resolved**. It does not establish a comprehensive decomposition, task completion, or verified evidence. `done` and `na` are declarations, not evidence verification. An empty plan also has zero required gaps.

## Batch

`batch` applies several `add`/`mark` operations from one input document. It is an optional additional path for bulk work, never a requirement: single `add`/`mark` calls stay fully supported for any number of cells, and every mutation rule applies the same either way, including a fresh `show --json` before the first mutation of the turn; neither path replaces the fresh `gaps --required --json` gate. Use `batch` when atomic application or a validated preview helps and the host permits supplying the document. The input is compact JSON, for example `{"batch_version":1,"operations":[{"op":"add","id":"root.child","optional":false},{"op":"mark","id":"root.child","status":"done"}]}`. Input `batch_version: 1` and result `batch_result_version: 1` are schemas distinct from the state `schema_version: 1`, which batch does not change.

Strict input is rejected with exit `2` before any state read: `batch_version` must be the integer `1`; one to 128 operations; at most 65536 input bytes; no unknown or duplicate keys (raw or escaped); no trailing data, BOM, or invalid UTF-8; no nulls or wrong types. Operations use only `op`, `id`, and, when set, (`add`) `optional` or (`mark`) `status` (`open`, `done`, `na`). Operations follow the same structural rules as `add` and `mark`: ID syntax, at most eight roots, eight children per root, 72 cells, two levels; duplicate IDs and invalid statuses are rejected; an expanded parent cannot be marked.

`--file -` reads the document from stdin. `--file <path>` resolves against the current working directory, not `--project`; Unix FIFOs are rejected. Never create input files under `.mandala/`. How a document reaches `batch` (stdin, redirection, an existing file) is a host choice: a restricted host may deny some of these. A denied command did not run, so it changed no state and is never a success; do not report it as applied, do not circumvent the restriction, and say what was denied. Use only what the host permits: equivalent single `add`/`mark` calls, or report the change as not completed.

`--dry-run` (Go bool flag: `--dry-run=true|false`) validates and previews without writing: state bytes, mtime, and tree are unchanged and repeated runs are byte-identical. The text preview starts `batch dry-run: N operation(s), M changed cell(s)`; `--json` previews in the result schema. Apply is atomic: an invalid operation mid-batch rejects the whole batch with exit `2`, leaving state bytes and mtime unchanged. A successful apply has no stdout without `--json`, exits `0` even when required gaps remain, saves at most once, and reports `changed: false` with no save when nothing changes.

`--json` prints one compact line: `{"batch_result_version":1,"dry_run":false,"changed":true,"operations":2,"required_gaps_before":3,"required_gaps_after":2,"changes":[{"id":"a.b","before":"open","after":"done"}]}`. `changes` is ID-sorted and `after` is never null.

Batch output failure is not proof of non-application. State may already be saved when stdout fails (exit `2`, SIGPIPE, or interruption): first run a read-only `show --json` to reconcile, and never blindly re-run the batch. Batch takes no lock, guarantees no exactly-once semantics, and has no multi-writer protection; serialize writers and treat previews as potentially stale when state may have changed.

## Status JSON

`mandala --project <project-root> status --json` prints a read-only coverage summary. `--json` is a `status` command-local flag placed after the command; placed before `status`, it is an unknown global flag and returns `E_USAGE` with exit `2`. `--json=false` keeps the text output byte-for-byte identical to plain `status`. Output is compact single-line JSON with exactly one trailing newline, stable field names and field order, and zero-valued fields retained:

```json
{"schema_version":1,"goal":"Implement OAuth","cells":6,"groups":1,"required":{"open":2,"done":1,"na":0},"optional":{"open":1,"done":1,"na":0},"required_gaps":2}
```

| Field | Meaning |
| --- | --- |
| `schema_version` | Integer status output schema version, `1`; distinct from the state schema version. |
| `goal` | The state goal as a JSON string. Quotes, backslashes, and control characters are escaped, and `<`, `>`, `&` may appear as `\u003c`-style escapes; decode the JSON rather than matching raw bytes. |
| `cells` | All declared cells, including expanded parents. |
| `groups` | Expanded parents (cells with children). |
| `required`, `optional` | Objects with integer `open`, `done`, and `na` counts of **leaf** cells only. |
| `required_gaps` | Open required leaves; always equal to `required.open`. |

All counts are non-negative integers, and `cells` equals `groups` plus the six leaf counts. Exit codes match text `status`: `0` with no required gaps (an empty plan or optional-only gaps), `1` with required gaps remaining, `2` for usage, project, state, or I/O errors. Exit `1` still prints valid JSON; parse it as a domain result, not a crash. On usage, project, or state errors stdout is empty; a failing stdout writer can leave partial output, so do not assume every error has empty stdout. `status` never changes state; identical state yields byte-identical output.

Roles stay separate. `show --json` is the pre-mutation inspection of goal, cells, and per-cell status. `status --json` is an optional aggregate for progress reports. `gaps --required --json` lists open required leaf IDs and remains the completion gate. `status --json`, including `required_gaps: 0`, does not replace `show --json` before mutations or `gaps --required --json` before a completion claim, and it is not required in every turn.
