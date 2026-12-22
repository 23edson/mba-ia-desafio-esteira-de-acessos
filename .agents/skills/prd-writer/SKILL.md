---
name: prd-writer
description: Generate a complete 9-section PRD with Feature IDs (F00/F01+), Consumes/Provides, topological Dependency Graph, Execution Waves, R01-R08 and G1-G5 traceability, Cross-Feature Integration criteria, and atomic docs/prd_progress.json.
---

# PRD Writer (Nimbus — Esteira de Acessos)

Generate a complete, unambiguous PRD and its machine-readable tracking file (`prd_progress.json`) from the challenge brief (`../descricao.md` or base `README.md`) and user clarifications. Honor **Ponytail** (no speculative scope or bloat) and **RTK** for terminal commands.

## Output Targets
- Default PRD path: `docs/PRD.md` (or path provided by caller).
- Default progress path: `docs/prd_progress.json`.

## Process (5 Phases)

### Phase 1: Initial Understanding
1. Read the brief (`../descricao.md` or user-supplied input), `AGENTS.md`, and **all accepted ADRs in `docs/decisions/ADR-*.md`** (`Status: Aceito`) as **binding constraints** (they dictate the ADK `Workflow` graph architecture, system idempotency protocol `G3`, SQLite + `SqliteSessionService` persistence, hybrid audit trail, and evaluator isolation/guard rules that MUST be respected when slicing features, `Consumes`/`Provides`, waves, and acceptance criteria).
2. Summarize the product, actors (RH, Gestor do Time, Sistemas Simulados Nimbus, Diretório MCP), rules (`R01`–`R08`) and guarantees (`G1`–`G5`), fixed API contract (`POST /pedidos`, `POST /pedidos/{pedido_id}/respostas`, `GET /pedidos/{pedido_id}`, `GET /pedidos/{pedido_id}/trilha`), binding ADR constraints, and immutable repository folders (`dados/`, `nimbus/`, `testes/`) in one short paragraph.

### Phase 2: Clarification Interview
Clarify open product/decomposition decisions **one question at a time** (feature boundaries, parallel wave split, out-of-scope boundaries). Skip questions already answered by the brief or accepted ADRs. Confirm the proposed feature breakdown and waves before writing.

### Phase 3: PRD Construction (Exactly 9 Sections)
Start directly with `# <Product Name>` (no metadata/date/version header). Use sequential zero-padded IDs (`F00`..`FNN` or `F01`..`FNN`) in Sections 5, 6, 8, and 9 only.

1. **Executive Summary** — what, for whom, core value, high-level flow.
2. **Problem and Opportunity** — key failure modes (LLM hallucinating accesses instead of policy, sensitive accesses granted without manager approval, duplicate records on `504 grava_e_falha`, sequential bottleneck on `800ms` writes, leftover accesses on offboarding, state lost on API restart) mapped to how the product prevents them.
3. **Target Audience** — distinct actors/consumers (Analista de RH, Gestor de Time, Auditoria/Segurança, Avaliador Automatizado via Contrato HTTP).
4. **Objectives** — 3–5 concrete product objectives paired with measurable success metrics (`nimbus-verificar` exit `0`, zero `efeito == "duplicado"` in `/admin/registro`, overlapping timestamps across the 4 systems, survival across API restart).
5. **User Stories** — grouped by Feature ID (`### FXX. <Name>`). Use actor stories for RH/Gestor flows and system stories (`As the system...`) for ADK workflow/retry/idempotency/audit mechanics.
6. **Functionalities** — for each feature (**minimum 5 features**), include in order (omitting inapplicable optional blocks):
   - **Consumes** (omit if none): functional data/interfaces consumed from upstream features (`FXX: <objects & interfaces>`).
   - **Provides** (omit if none): functional data/interfaces exposed to downstream features (`<objects> (used by FYY, FZZ)`).
   - **Capabilities**: concrete rules, exact HTTP status codes (`201`, `200`, `409`, `404`), exact `situacao`/`pendencia.tipo` values (`aguardando_resposta`, `concluido`, `falhou`, `dado_faltante`, `aprovacao`), and explicit IDs (`R01`–`R08`, `G1`–`G5`).
   - **Experience**: concrete API request/response flows and state transitions.
   - **Error Handling**: 3–5 failure scenarios (`503 indisponivel`, `504 grava_e_falha`, invalid team/role in MCP, repeated `pendencia_id` response `409`, empty LLM response after tool call) with exact expected behavior.
7. **Out of Scope** — grouped negative constraints matching the brief (no UI, no authentication, no role/team change for active employees, no rehiring/admitting already-active employees, no API restart mid-provisioning, no real notifications, no concurrent multi-order execution, no modification of `dados/`, `nimbus/`, `testes/`).
8. **Dependency Graph**:
   - **Part 1: Dependency Table** (`| # | Feature | Priority | Dependencies |`), strictly **topological order** (no forward references; `Dependencies` is a superset of `Consumes`; AND semantics).
   - **Part 2: Foundation Features** (e.g., `F00` Harness & Guards — listed in topological order).
   - **Part 3: Execution Waves** — computed mechanically. **Must include at least one wave with ≥2 parallelizable non-foundation features.**
   - **Part 4: Priority levels** (`1 = Essential`, `2 = Important`, `3 = Desirable`).
   - **Part 5: Mermaid Diagram** (`graph TD`, edges `Provider --> Consumer` matching the table 1:1; quote labels containing special chars).
9. **Acceptance Criteria**:
   - Per-feature verifiable criteria (success + failure) citing `R01`–`R08` and `G1`–`G5` so **every rule `R01`–`R08` and every guarantee `G1`–`G5` appears in at least one criterion**, covering all 12 evaluator steps and all 27 brief acceptance criteria checkboxes.
   - **Cross-Feature Integration** block at the end: **every dependency edge in Section 8's graph has at least one cross-feature criterion**.

### Phase 4: Internal Validation (up to 3 self-correction loops)
Before saving, verify every item:
- [ ] At least 5 features, each present in Sections 5, 6, 8, and 9.
- [ ] Every rule `R01`–`R08` and every guarantee `G1`–`G5` is explicitly cited in Section 9.
- [ ] Every dependency edge in Section 8 has at least one Cross-Feature Integration criterion in Section 9.
- [ ] Every `Consumes` reference is in `Dependencies` and matched by a corresponding `Provides` entry.
- [ ] Dependency table is a topological DAG matching Mermaid edges 1:1.
- [ ] At least one non-foundation wave has ≥2 features for parallel delivery without file/schema conflicts.
- [ ] Section 7 (Out of Scope) has no contradiction with Section 6.
- [ ] All accepted ADRs in `docs/decisions/ADR-*.md` were read and respected.
- [ ] Exactly 9 sections, starting with H1 title.

### Phase 5: Save PRD & Atomic `prd_progress.json`
1. Write `{PRD_PATH}` and read it back to confirm Section 1..9 integrity.
2. Build `{PROGRESS_PATH}` using schema version `1` (preserving runtime fields if already present) via atomic `.tmp` + rename and verify valid JSON. Report both paths.
