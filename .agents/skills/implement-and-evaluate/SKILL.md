---
name: implement-and-evaluate
description: Orchestrates implement-feature -> isolated evaluator -> fix-runner in a bounded retry loop with journal, lockfile, and PR creation, guaranteeing evaluator context isolation.
---

# Implement and Evaluate Orchestrator (Nimbus — Esteira de Acessos)

End-to-end orchestrator taking a feature from its `spec.md + plan.md + contract.md` triple to a clean independent evaluation and an open GitHub PR.

## Core Isolation Principle
The orchestrator **never edits application code itself** and **never runs `evaluator` in the implementer's context**. Every delegation runs in its own fresh, isolated context:
- In **Antigravity**: spawn a fresh subagent per step (`invoke_subagent` with `TypeName: "self"`).
- In **Gemini CLI**: spawn an isolated headless session (`gemini -p "..."`) or separate subagent for each step (`implement-feature`, `evaluator`, `fix-runner`).

## Execution Steps

### Step 1: Resolve Input & Pre-flight
1. Resolve `<feature-folder>` and confirm `spec.md`, `plan.md`, `contract.md` exist.
2. Parse overrides (`max <N> retries` [default 3], `no retries`, `pause between cycles`, `keep eval env`, `progress-path=<path>`); pass remaining tokens to `implement-feature`.
3. Generate filename-safe UTC `<run-id>` (e.g., `2026-12-22T19-00-00Z`).
4. Check `docs/prd_progress.json` (best-effort warning if already `done`/`pr-blocked`/`implementing`).

### Step 2: Acquire Lock & Initialize Journal
1. Acquire `<feature-folder>/.orchestrate.lock` (`<PID> <run-id>`), aborting if an alive PID holds it. Always release on exit/abort.
2. Create `<feature-folder>/orchestration-<run-id>.md` from `references/journal-template.md` and update it after every cycle.

### Step 3: Cycle 0 — Implement
Spawn a fresh isolated agent to run `implement-feature` on `<feature-folder>`.
- Record result in journal.
- If `aborted-pre-phase` (missing dependency/PRD/contract), finalize as `aborted`.

### Step 4: Verification Loop (Cycle 0..N)
1. **Clean-commit precondition**: ensure all implementation/fix changes are committed and `git status --porcelain` is empty so `evaluator` evaluates a real `HEAD` commit SHA.
2. **Spawn fresh isolated `evaluator`** (completely empty context — pass ONLY `docs/PRD.md`, `<feature-folder>/contract.md`, `AGENTS.md`, and the repo/worktree path; explicitly instruct it NOT to read `plan.md`, implementer history, or implementer notes, and to record that in the report's `**Isolation:**` header).
   - Require structured summary + path to `<feature-folder>/evals/eval-<ISO-ts>-<sha7>.md`.
   - Commit the new report (`evals/eval-<ISO-ts>-<sha7>.md` and `docs/prd_progress.json`) **in its own dedicated commit** immediately after evaluation, and **NEVER edit or amend that report commit again**.
3. **Decide**:
   - `clean` → `success` (go to Step 5).
   - `pending` with only `MANUAL` items → `manual-pending` (finalize).
   - **Circuit breaker**: if `cycle >= 1` and `failed_set == last_failed_set` with zero newly-passing items → `stuck` (finalize).
   - `cycle == retry_budget` → `exhausted` (finalize).
   - Otherwise → increment `cycle`, spawn fresh isolated `fix-runner` (Mode A) with `eval-report` + `failed_set ∪ blocked_set`, and loop back to 4.1.

### Step 5: Sync & Open PR (Only on `success`)
1. Verify current branch != default branch (`main`).
2. `rtk git fetch origin main && git merge origin/main`.
   - If conflicts arise → spawn `fix-runner` (Mode B). If unresolvable, set `status: "pr-blocked"`, `completed_at: null`, `failure_reason` in `docs/prd_progress.json` and finalize.
   - If merge changed code → run one final isolated `evaluator` pass (and commit the new immutable report) before pushing.
3. Push branch (`git push -u origin <branch>` — never force-push).
4. Check `gh pr list --head <branch>`; if none exists, open PR via `gh pr create` with title `feat(F<ID>): <Feature Name>`, verified ACs from latest eval-report, and links to spec/plan/contract/eval-report.

### Step 6: Finalize
1. Update `docs/prd_progress.json` on terminal failure (`exhausted`/`stuck`/`aborted`/`pr-blocked`) with concise `failure_reason`.
2. Finalize `orchestration-<run-id>.md`, remove `.orchestrate.lock`, and output the compact summary (Status, Cycle log, PR URL, Latest eval-report path, Journal path).
