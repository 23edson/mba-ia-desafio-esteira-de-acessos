# Eval Report Template Reference

The canonical, guard-verified template lives at `docs/_templates/eval-report.md` (single source of truth parsed by `scripts/check_guards.py`).

Required literal header lines:
- `**Date:** <ISO-8601-UTC>`
- `**Commit:** <full-40-char-git-rev-parse-HEAD>`
- `**Tool:** <tool name and version>`
- `**Model:** <exact model name>`
- `**Isolation:** fresh empty context; plan.md and implementer history NOT read; clean env via up.sh`
- `**Overall:** clean` or `**Overall:** failed`

Required per-item verdict heading (one for every `<ITEM-ID>` in `contract.md`):
- `### <ITEM-ID> — PASS` | `### <ITEM-ID> — FAIL` | `### <ITEM-ID> — BLOCKED`

Rules:
- **Immutability:** commit once in its own separate commit; NEVER edit afterwards.
- **Executed evidence:** every item MUST include real executed evidence; an item without executed evidence is automatically `FAIL`.
