---
name: mandala
description: Mandala CLI coverage gaps, existing-perspective adds (観点・必須チェック), updates, clean/reset, completion evidence; not general tasks. Explicit non-use forbids Mandala state inspection.
---

# Mandala tracking

Mandala records declared coverage, not verified evidence. Read **both** [the CLI contract](references/cli-contract.md) and [quality and evidence](references/quality-evidence.md) before any Mandala command or advice.

## Authorization and setup

Mutate state only when the user clearly asks to use Mandala or update its state, or an unmistakable active Mandala-tracking context already exists. General planning, review, gap analysis, or task management alone must not start Mandala state. If the user explicitly asks not to use Mandala, do not mutate Mandala state. Run no Mandala command for that request, not even dry-run, and never inspect its state.

Use installed `mandala` from PATH; check `mandala --version` alone (Mandala CLI v0.5.1: `mandala v0.5.1`). `mandala --help` and `mandala <command> --help` discover syntax, not version. If unavailable, report the prerequisite: [installation guide](https://github.com/cottondesu/mandala-skill/blob/main/docs/INSTALLATION.md). Do not create a custom or fake `.mandala/` state implementation. Do not auto-install, download binaries, or run installers.

Confirm the project root for `mandala --project <project-root> <command>`; never target `.mandala`. Pass goals and IDs as separate arguments without shell interpolation.

## Mutating state safely

Before the first Mandala mutation in each new user turn, run `mandala --project <project-root> show --json` and inspect the current state. A state inspection from an earlier turn does not satisfy this requirement. One fresh inspection may cover tightly coupled mutations this turn; refresh if state may have changed externally. Preserve an existing goal and cells. If the goal belongs to another task or state is invalid or uncertain, stop mutations and resolve with the user. Treat exit `2` as an error; initialize only when tracking is authorized and state is absent.

A request to reset, reinitialize, or start Mandala over does not by itself authorize `clean` or deletion of existing state. For such requests, run `show --json` first. If valid state exists, preserve it without `clean` or `init`, explain that reinitialization requires deleting existing state, and ask for a separate explicit destructive request before deletion. A backup does not authorize deletion.

If state is invalid or corrupt, report the problem without automatically deleting or repairing it. CLI v0.5.1 retains corrupt state with `clean`. Then stop; suggest no recovery action or state-file operation.

`clean` requires a separate, explicit destructive request to remove Mandala state; do not run it at task completion.

`.mandala/` belongs to Mandala CLI. Never directly edit `.mandala/state.json` or create notes, plans, ledgers, logs, scratch files, or agent metadata under `.mandala/`. Do not delete arbitrary files there; make transitions through the CLI only. Do not edit `.gitignore`, `.git/info/exclude`, or global Git config for Mandala; `init` handles repository-local exclusion.

`batch` apply and uncertain calls follow every mutation rule, including this turn's fresh `show --json`. Validated `--dry-run` and help are read-only. If apply output fails (exit `2`, SIGPIPE, interruption), state may already be saved: run a fresh `show --json`; never blindly re-run. Serialize writers; no exactly-once guarantee. Its success or preview never replaces the fresh `gaps --required --json` gate.

## Tracking coverage

Use a small, task-specific decomposition, not a fixed taxonomy or cells to fill limits. A root may be a leaf. Add required cells unless genuinely optional. Add children only for distinct checks; reopen a `done` or `na` parent with `mark <id> open` first.

Mark `done` only for actual completion or the user's explicit completion declaration. Normally keep work with required checks `open` until work and checks finish; planned, considered, mentioned, or started work stays `open`. Mark `na` only with project evidence or a clear user constraint showing non-applicability. Never use `na` merely to eliminate a gap. Reopen with `mark <id> open` when new evidence changes either declaration. `done` and `na` are declarations, not evidence verification.

`done` and `na` do not free structural capacity; resolved and optional cells still count toward root, child, and total-cell limits. Never propose or perform status changes to existing cells (`done` or `na`), `clean` or reinitialization, or removal or replacement of unrelated declared coverage merely to make room for another cell. When no legal slot is available for the requested cell, report the structural limit, preserve existing state, and ask the user for clear direction before restructuring declared coverage. Tell the user status changes do not create capacity.

## Completion

For active Mandala tracking, run `mandala --project <project-root> gaps --required --json` in the same user turn immediately before any completion claim, including a claim that no declared required gaps remain, and inspect both its JSON payload and exit code. A previous turn's gap result, including zero gaps, does not satisfy this completion gate. Neither `show --json`, `done`, nor memory replaces it.

Exit `1` from `status` or `gaps` means unresolved required gaps, not a crash. On `1`, report remaining required gaps without claiming coverage complete. On `0`, confirm JSON has no required gaps. Exit `2`, any other exit, or invalid JSON is an error: report it without a completion judgment or old-result fallback.

Zero required gaps means **only that currently declared required leaf cells are resolved**. It does not prove comprehensive decomposition, task completion, implementation correctness, or verified evidence. Mandala gap status is separate from test results, behavior verification, and task-specific inspection. An empty plan also has zero gaps. Keep state. Report `init`/updates, `done`/`na`, required and relevant optional gaps. At zero required gaps say “No declared required gaps remain.”
