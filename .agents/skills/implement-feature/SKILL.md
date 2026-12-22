---
name: implement-feature
description: Implements a feature phase-by-phase from spec.md, plan.md, and contract.md using RTK + Ponytail, commits one commit per phase, produces contract Prerequisites, and updates docs/prd_progress.json.
---

# Implement Feature (Nimbus — Esteira de Acessos)

Autonomously implement a single feature from its `spec.md`, `plan.md`, and `contract.md` triple on the **current branch** (never create or switch branches). This skill **does not** issue canonical contract verdicts — that belongs exclusively to an isolated `evaluator` run.

## Mandatory Customizations & Invariants
- **RTK**: use `rtk` first for terminal and git commands whenever an RTK equivalent exists.
- **Ponytail**: write the smallest complete implementation that satisfies every contract item and spec requirement. No speculative abstractions, no unused code, no over-engineering. Never cut input validation, deterministic policy calculation (`G1`), manager approval isolation & durability (`G2`), strict idempotency under `503`/`504` (`G3`), 4-way parallel execution (`G4`), complete offboarding (`G5`), or error handling.
- **Base Repo Constraints**: NEVER edit `dados/`, `nimbus/`, or `testes/`; NEVER `import nimbus`; NEVER read `dados/diretorio.json` directly (always go through the MCP server). Put automated tests in `tests/`.

## Execution Steps

### Step 1: Resolve Input & Pre-flight
1. Resolve the feature folder (`docs/F<ID>-<slug>/`) and verify `spec.md`, `plan.md`, and `contract.md` exist. Abort if any is missing.
2. Locate `docs/PRD.md` and verify every upstream dependency of this feature (PRD Section 8) is already implemented in the current branch.
3. Verify `contract.md` has non-empty `## Prerequisites` and `## Coverage Manifest`.
4. Read `AGENTS.md` and all accepted ADRs in `docs/decisions/ADR-*.md` (`Status: Aceito`).

### Step 2: Load Context & Update Progress (Write 1)
1. Read `spec.md`, `plan.md`, and `contract.md` in full.
2. **Tie-break rule**:
   - `contract.md` items win on **externally observable behavior** (HTTP codes, JSON shapes, `nimbus-verificar` exit codes, `/admin/registro` effects, SQLite/audit state).
   - `spec.md` wins on **internal structure** (file paths, modules, SQLite schema naming).
   - Log any tie-break under `Deviations`.
3. Update `docs/prd_progress.json` atomically (`.tmp` + rename), touching **only** this feature's entry:
   - `status: "implementing"`, `started_at: now` (if null), `updated_at: now`, `failure_reason: null`, `report_path: null`, `completed_at: null`.

### Step 3: Execute Plan Phases
For each stage/phase in `plan.md`:
1. **Skip if already committed**: check recent `rtk git log -n 20 --oneline`; skip phases whose commit already exists on this branch.
2. **Implement**: write code + tests under `tests/` + author-time contract prerequisites naturally in the phase that owns them.
3. **Validate** (hard-fail retry limit: 3): run `./scripts/gates.sh` (or `uv run pytest` + guards when implementing `F00` itself) and verify `git diff -- dados/ nimbus/ testes/` is completely empty. Exercise runtime surfaces directly.
4. **Commit**: stage **only** files touched by this phase (never `git add -A` or `git add .`, and never `.env` or `var/`) and commit with `feat(F<ID>): <phase name>`.

### Step 4: Final Verification (Mandatory)
1. Run the **full** `./scripts/gates.sh` command to catch regressions and guard violations.
2. Walk `spec.md` Component Overview: confirm every listed file/export exists.
3. Walk `contract.md` Prerequisites: verify author-time artifacts exist; remediate missing ones in a separate `chore(F<ID>): produce contract prerequisite — <handle>` commit if needed.
4. Project preliminary readiness (`~ ready` or `✗ blocked` — **never** `✓`) over `contract.md`'s Coverage Manifest.

### Step 5: Update Progress (Write 3) & Report
1. Update `docs/prd_progress.json` atomically (this feature only):
   - If aborted at a phase: `status: "fail"`, `failure_reason: "<≤200 chars>"`, `updated_at: now`.
   - Otherwise: `status: "implemented"`, `updated_at: now` (never `"done"` — only `evaluator` sets `"done"`).
2. Output a concise report listing: Status, Phases committed, Branch, Preliminary AC Readiness (`~` / `✗`), Deviations, and Ponytail note (what was not checked / residual risks).
