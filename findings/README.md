# Findings ledger

The shared hand-off channel between **scouts** (read-only analysis) and
**fixers** (isolated, gated edits). It lives on disk, not in chat, so it
survives session restarts and lets agents work asynchronously.

## Layout

```
findings/
  README.md          <- this file (schema + workflow)
  INBOX.md           <- aggregated, triaged queue (one table row per finding)
  raw/<concern>.md   <- one file per scout: their findings, full detail
```

Scouts write **only** `raw/<concern>.md`. The orchestrator merges into
`INBOX.md`.

## Finding schema (strict)

Every finding in `raw/*.md` is a level-3 heading plus a field list:

```markdown
### PF-<concern>-<n> — <one-line title>
- **severity**: critical | high | medium | low
- **concern**: analysis | hardening | bug | deps | perf | ux | visual
- **location**: path/to/file.py:123
- **evidence**: <quote the code / state the observation>
- **why**: <concrete impact if left unfixed>
- **fix**: <a specific, scoped change — not "refactor this">
- **gate_risk**: none | low | medium   (does the fix risk breaking `make gate`?)
- **needs_runtime**: yes | no          (does verifying it need PipeWire/the app?)
- **status**: open
```

## Rules

- **No finding without `location` + `evidence`.** Vague findings are rejected.
- **Rank by severity.** Cap each scout at its 15 highest-value findings.
- **One concern per file.** A scout never writes another scout's file.
- **A finding is a proposed change, not a mandate** — the fixer may reject it
  with a reason (recorded by flipping `status` to `rejected: <why>`).

## Status values

`open` → `claimed:<agent>` → `fixed:<branch>` | `rejected:<why>` | `deferred:<why>`

Only `open` findings are picked up by fixers.
