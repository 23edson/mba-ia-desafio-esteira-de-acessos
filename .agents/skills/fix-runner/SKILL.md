---
name: fix-runner
description: Targeted corrective pass for a single feature — Mode A fixes FAIL/BLOCKED items from an eval-report, Mode B resolves PR/branch merge conflicts — honoring RTK + Ponytail and incrementing cycles in docs/prd_progress.json.
---

# Fix Runner (Nimbus — Esteira de Acessos)

Perform a minimal, targeted corrective pass on the current branch. Honor **RTK** (first choice for terminal/git commands) and **Ponytail** (smallest complete fix, zero unrelated refactors).

## Modes
- **Mode A (Evaluation Failures)**: input specifies `feature`, `eval-report=<path>`, `failed-items=<IDs>`, and optional `cycle=<N>`.
- **Mode B (Merge Conflicts)**: input specifies `feature` and either `pr=<ref>` or `conflicted-files=<paths>`.

## Rules (Inviolable)
- **Read-only on specs, history & base repo**: NEVER modify `contract.md`, `spec.md`, `plan.md`, any existing `evals/eval-*.md` report, or `dados/`, `nimbus/`, `testes/`.
- **Single-feature scope**: only edit production code, `tests/`, or configs required to fix the targeted items/conflicts.
- **No branch switching / no push / no PR creation**: produce 0 or 1 commit on the current branch only.

## Mode A Flow
1. Validate inputs: `eval-report` must exist inside the resolved feature folder; abort if all targeted items are `MANUAL` or if fixing requires changing `contract.md`/`spec.md`.
2. **Progress tracking**: increment `cycles` (+1) and `updated_at` in `docs/prd_progress.json` for this feature only (leave `status` untouched).
3. Read the targeted items in `contract.md`, the failure evidence in `eval-report`, and relevant sections of `spec.md`.
4. Apply the smallest edit that fixes root causes (`contract.md` wins over `spec.md` on observable behavior).
5. Run project quality gates and tests (`./scripts/gates.sh`), up to 3 internal retries.
6. If green: stage specific touched files only and commit `fix(F<ID>): cycle <N> — address items <ID-1>, ...`.
7. If still red after 3 attempts: do NOT commit; leave tree dirty for inspection and report `gates-failed`.

## Mode B Flow (Merge Conflicts)
1. Increment `cycles` (+1) in `docs/prd_progress.json`.
2. If `pr=<ref>`, verify clean tree + matching branch, fetch base, and run `git merge origin/<base>`.
3. Inspect conflicted files (`git diff --name-only --diff-filter=U`). Resolve preserving both features' additive changes; follow `spec.md`/`contract.md` when semantics conflict. Abort cleanly if genuinely irreconcilable.
4. Stage resolved files, run `./scripts/gates.sh` (up to 3 retries), and commit `merge: resolve conflicts from <base> into <head> (cycle <N>)`.

## Output
Emit compact report: Status (`fixed` | `gates-failed` | `aborted`), Items/Conflicts targeted, Files touched, Commit SHA, Gates/Tests status, and Ponytail note (what was not re-checked / residual risks).
