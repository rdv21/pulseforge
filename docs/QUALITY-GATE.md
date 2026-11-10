# Quality gate

`make gate` is the single merge criterion for PulseForge. A change is mergeable
only when the gate is green — locally and in CI. Nothing else (not "it looks
right", not an agent's opinion) substitutes for it.

```bash
make dev-install     # one-time: create .venv + install eslint
make gate            # the blocking check
```

## Why it exists

Multi-agent and parallel work multiplies output but also multiplies breakage.
Without a machine-checkable definition of "not broken", volume is a liability.
The gate turns "did I break it?" into a deterministic yes/no so that agents can
be judged by a tool instead of by vibes.

The gate also encodes a real historical regression: a bulk edit deleted the
two-line `is_recording_enabled()` method from `soundboard.py`, and
`GET /api/soundboard/recording` started returning a 500 that *looked* like the
generic "Unknown endpoint" response. `tools/api_smoke.py` exists to catch that
exact class of bug.

## What it runs

| Step | Command | Catches |
|---|---|---|
| `ruff-gate` | `ruff check .` | real Python defects (see below) |
| `api-smoke-static` | `python tools/api_smoke.py --static-only` | bridge slots calling methods that no longer exist |
| `test` | `pytest -q` | the legacy soundboard suite + native tests |
| `web-lint` | `eslint "pulseforge/web/**/*.js"` | JS correctness mistakes |
| `qml-lint` | `qmllint` (skipped if absent) | QML syntax/type/scope errors |

The gate is deliberately **offline and hardware-free**: no PipeWire, no running
app, no network. `make api-smoke` (the live route sweep) needs a running app and
is *not* part of the gate.

## Rule policy: ratchet, not big-bang

The gate uses a **correctness-only** Ruff rule set:

```toml
select = ["E9", "F63", "F7", "F82", "F811"]
```

Every one of these has **zero pre-existing violations** in the codebase, so any
hit is unambiguously a regression introduced by the change under test. This is
what makes the gate trustworthy from day one: it never fails for reasons the
author did not cause.

Deliberately **not** enabled (they all have existing debt, see below):
`E501`, `F401`, `F841`, `I`, `UP`, `B`, `S`, `BLE`, `PLW`, `RUF`, `SIM`, `TRY`.

Run `make lint-broad` to see the full advisory report. Those violations are
triaged as **findings** and paid down in scoped waves — never as one giant
auto-format commit, which would bury reviewable changes in noise.

### Known debt (Wave 0 baseline)

| Family | Count | Notes |
|---|---|---|
| `E501` line-too-long | 183 | depends on final `line-length` choice |
| `S110` try-except-pass | 42 | often intentional; needs case-by-case review |
| `BLE001` blind-except | 92 | high-value hardening target |
| `PLW1510` subprocess-run-without-check | 33 | real robustness issue |
| `UP045` non-PEP-604 optional | 39 | mechanical, auto-fixable |
| `F401`/`F841`/`F541` | 35 | unused imports/vars — auto-fixable |
| `I001` unsorted imports | 13 | auto-fixable |

## Advisory targets (never block)

| Target | What |
|---|---|
| `make lint-broad` | full rule-set statistics for triage |
| `make typecheck` | mypy over `pulseforge/` (untyped codebase; high noise today) |
| `make format` | `ruff format` — not enforced yet, to avoid churning files under active development |
| `make api-smoke` | live GET sweep against a running app on `:8765` |

## Conventions for agents

- **Gate is the contract.** A fixer's job is "resolve one finding while keeping
  `make gate` green." Nothing more.
- **Never reformat and fix in the same change.** Separate commits, so review is
  possible.
- **Raising the ratchet is allowed and encouraged** once a rule family is clean:
  add the code to `select` in `pyproject.toml` in the same change that makes it
  pass. Lowering it requires a comment explaining why.
