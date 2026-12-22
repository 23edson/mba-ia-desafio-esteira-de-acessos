---
name: evaluator
description: Independently verifies a feature against contract.md in a clean context, runs quality gates and direct surface checks (HTTP/CLI/MCP/SQLite/E2E), and persists an immutable timestamped eval-report with Date, Commit SHA, Tool, Model, and per-item Evidence.
---

# Evaluator (Nimbus — Esteira de Acessos)

Independently verify that a feature honors every item of its `contract.md`, following the evaluator isolation and immutability rules in `AGENTS.md` and `docs/decisions/`.

## Independence & Immutability Rules (Inviolable)
1. **Separate empty context**: NEVER run this skill in the same conversation/context that implemented the feature. Run in a fresh subagent or a fresh headless `gemini -p` session (fallback: a brand-new manual Gemini CLI window, noted in the header).
2. **Strict input boundary (anti-contamination)**: Read ONLY `docs/PRD.md`, `<feature-folder>/contract.md`, `AGENTS.md`, and the repository codebase. Even though `plan.md` exists in the repo, **DO NOT read `plan.md`**, implementer conversation history, or implementer notes/comments, and explicitly record that attestation in the report's `**Isolation:**` header.
3. **Clean-commit precondition**: Verify `git status --porcelain` is empty before evaluating. Abort if the working tree is dirty — the evaluated `HEAD` must be a real, reproducible commit.
4. **Own clean environment**: Reset `var/` state and bring up the stack (`nimbus-sistemas`, `nimbus-diretorio`, and the API) cleanly using `./scripts/up.sh` (plus `POST /admin/reset` when exercising Nimbus systems) so no dirty state is inherited from the implementer.
5. **Write-restricted & immutable**: NEVER edit code, tests, fixtures, configs, `spec.md`, `plan.md`, or `contract.md`. Only write:
   - The new report `<feature-folder>/evals/eval-<ISO-ts>-<sha7>.md`
   - This feature's single entry in `docs/prd_progress.json`
   NEVER overwrite or modify a previously created report. The report must be committed **afterwards in its own separate commit** (never bundled with code/fix edits) so `git log` shows exactly 1 commit per report.
6. **Mandatory audit metadata & real executed evidence**:
   - Every report MUST include: **Date** (ISO-8601 UTC), **Commit** (`git rev-parse HEAD`), **Tool**, **Model**, **Isolation**, **Overall**, and a verdict for **every item ID** declared in `contract.md`.
   - **No-evidence auto-fail rule**: Every item verdict MUST include real executed evidence (command output, HTTP status+body, `uv run nimbus-verificar` output, `GET /admin/registro` or `GET /admin/estado` JSON, `var/diretorio-consultas.log` lines, or SQLite query result — never "read the code and it looks right"). **Any item without executed evidence is automatically `FAIL`.**
7. Use **RTK** for shell/git commands where equivalent exists.

## Execution Steps

### Step 1: Resolve Input, Clean-Tree Check & Audit Metadata
1. Verify `git status --porcelain` is empty (abort if dirty).
2. Resolve `<feature-folder>` containing `contract.md`. Validate `## Prerequisites` and `## Coverage Manifest` exist and every manifest item ID exists under a surface section. Abort on malformed contract.
3. Capture `run_id` (filename-safe UTC timestamp), `date` (ISO-8601 UTC), `commit` (`git rev-parse HEAD`), `sha7` (`git rev-parse --short=7 HEAD`), `branch` (`git branch --show-current`), `tool`, and `model`.

### Step 2: Environment Discovery
Discover how to start, reset, gate-check, and stop the app in priority order (do NOT read `plan.md`):
1. `contract.md` `## Prerequisites` and `## Quality gates`
2. Project docs (`AGENTS.md`, `README.md`, `scripts/`)
3. `pyproject.toml` / `.env.example`

### Step 3: Bring-Up & Pre-Flight
1. Bring up the environment cleanly using `./scripts/up.sh`.
2. Verify every declared Prerequisite against the live system (`✓` or `✗`). A `✗` marks consuming items `BLOCKED` (does not skip Step 4).

### Step 4: Quality Gates (Immutable, Fail-Fast)
Execute each declared quality gate in order (`./scripts/gates.sh`):
- Capture exit code, stdout/stderr.
- On first non-zero exit: stop immediately, mark status `fail (gate <name>)`, mark all items `BLOCKED`, proceed to Tear-Down and Report.

### Step 5: Execute Contract Items (Pyramid Order)
Run items sequentially in pyramid order: `Service → MCP → HTTP API → CLI → Worker → Event → E2E`:
1. Use `references/assertion-patterns.md` for mechanical translation; flag LLM-interpreted bullets with `*`.
2. Exercise each surface **directly** (live HTTP requests against `:8000` and `:8100/admin/*`, `uv run nimbus-verificar`, API process restart for durability items). Do NOT substitute unit tests or code reading for direct execution.
3. Record exact `expected` and `observed` values plus raw trimmed executed evidence. Any item lacking executed evidence is automatically `FAIL`.
4. Mark each item `PASS`, `FAIL`, `BLOCKED`, `MANUAL`, or `SKIPPED`.

### Step 6: Tear-Down
Stop services started for evaluation cleanly using `./scripts/down.sh` (unless `keep env` override was passed). Verify no leftover processes started by the eval run remain.

### Step 7: Write Immutable Report & Update Progress
1. Project Coverage Manifest ACs (`✓ verified`, `✗ failed`, `⊘ undetermined`).
2. Compute overall verdict: `clean` (100% of contract items `PASS` and all quality gates passed) or `failed`.
3. Write `<feature-folder>/evals/eval-<run_id>-<sha7>.md` following **`docs/_templates/eval-report.md`** verbatim (verified mechanically by `scripts/check_guards.py`).
4. Update `docs/prd_progress.json` atomically (this feature's entry ONLY: `"done"` on `clean`, `"fail"` on `failed`).
5. Return a compact chat summary reminding that the report must be committed in its own separate commit.
