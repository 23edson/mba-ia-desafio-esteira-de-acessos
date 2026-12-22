# Nimbus Esteira de Acessos — AGENTS.md

Porta de entrada para agentes de código neste repositório (`GEMINI.md` aponta para este arquivo via symlink).

## Filosofia Central
> **O modelo lê o pedido, a política decide o acesso e o código garante que ele aconteça uma vez só.**

## Stack Obrigatória e Restrições do Desafio
- **Linguagem e Gerenciador**: Python 3.12+ gerenciado exclusivamente via `uv` (`pyproject.toml` + `uv.lock`).
- **Framework de Agentes/Workflow**: **Google ADK série 2 (`google-adk==2.2.0` ou superior na série 2, com versão exata fixada `==`)**.
- **Modelos LLM**: Modelos **Gemini** ativos via chave do Google AI Studio (`GOOGLE_API_KEY` no `.env`), com modelo parametrizado via `GEMINI_MODEL` (ex.: `gemini-3.5-flash-lite` no desenvolvimento e `gemini-3.8-flash` ou `gemini-4-hydrogen` na validação final, conferindo antes a cota no AI Studio; **não usar `gemini-2.5-*`**, pois está depreciado e redireciona para modelo `-lite`).
- **API HTTP**: FastAPI + Uvicorn respondendo em `http://localhost:8000`.
- **Persistência Local**: SQLite em `var/` (sessões duráveis do ADK via `SqliteSessionService` + estado/pendências/trilha da aplicação em SQLite), sobrevivendo a reinício da API (`Ctrl+C`).
- **Serviços Externos da Nimbus (sobem separados e não podem ser alterados)**:
  - Sistemas simulados (`uv run nimbus-sistemas`): `http://localhost:8100`
  - Diretório MCP (`uv run nimbus-diretorio`): `http://localhost:8765/mcp` (Streamable HTTP, somente leitura)
  - Verificador oficial (`uv run nimbus-verificar`): CLI de validação de conformidade com a política.

## Restrições Invioláveis do Repositório Base
1. **Intocabilidade do mundo externo**: as pastas `dados/`, `nimbus/` e `testes/` **não podem sofrer nenhuma alteração** (devem permanecer 100% idênticas ao repositório base). Testes próprios da solução devem ficar em `tests/` (separado de `testes/`).
2. **Proibição total de importar `nimbus` (inclusive em `tests/` e `scripts/`)**: nenhum arquivo fora de `nimbus/` e `testes/` pode fazer `import nimbus` ou `from nimbus import ...`. O cálculo da política deve ser implementado no pacote da solução lendo `dados/politica.json`, e testes de integração devem exercitar `nimbus-sistemas` e `nimbus-diretorio` apenas como **subprocessos caixa-preta via HTTP** (ou `httpx.MockTransport` em testes unitários).
3. **Diretório exclusivamente via MCP**: é terminantemente proibido ler `dados/diretorio.json` diretamente no código da solução. Toda consulta a times, gestores, cargos, níveis e colaboradores deve passar pelo servidor MCP (`http://localhost:8765/mcp`), gerando evidência em `var/diretorio-consultas.log`.
4. **Higiene de segredos e autossuficiência**: nenhuma chave versionada (`.env` fora do Git, `.env.example` versionado sem segredos) e zero caminhos absolutos locais ou dependências fora deste repositório.

## Decisões Arquiteturais (`docs/decisions/`)
Consulte sempre as ADRs aceitas antes de especificar (`/prd`, `/spec`) ou implementar (`/implement`):
- [ADR-001 — Orquestração ADK: Intake MCP e Workflow Paralelo com Pausa Parcial](./docs/decisions/ADR-001-orquestracao-adk-intake-mcp-e-workflow-paralelo.md) (`R01`, `G1`, `G2`, `G4`, `G5`)
- [ADR-002 — Idempotência Estrita, Timeout Amplo e Retentativa por Prazo nos 4 Sistemas](./docs/decisions/ADR-002-idempotencia-estrita-e-retentativa-quatro-sistemas.md) (`R05`, `R07`, `G3`, `G5`)
- [ADR-003 — Persistência Local Dual em SQLite e Controle Atômico de Pendências (409)](./docs/decisions/ADR-003-persistencia-sqlite-dual-e-controle-atomico-pendencias.md) (`R04`, `R08`, `G2`)
- [ADR-004 — Trilha de Auditoria Híbrida (`BasePlugin` ADK + SQLite) e Modelos Gemini Ativos](./docs/decisions/ADR-004-trilha-auditoria-hibrida-e-resiliencia-modelo.md) (`R01`, `R08`)
- [ADR-005 — Isolamento do Avaliador SDD, Relatórios Imutáveis e Guards Mecânicos](./docs/decisions/ADR-005-isolamento-avaliador-relatorios-imutaveis-e-guards.md) (`R01`, `R03`, `G1`, SDD)

## Harness (Ambiente, Gates e E2E — definidos em `F00`)
- **Subir serviços Nimbus + API da esteira**: `./scripts/up.sh`
- **Derrubar serviços do ambiente/worktree atual**: `./scripts/down.sh`
- **Rodar gates mecânicos e testes automatizados (`tests/`, lint, guards de ADRs e integridade de `dados/`, `nimbus/`, `testes/`)**: `./scripts/gates.sh`
- **Rodar regressão E2E (passos do Fluxo do Avaliador)**: `./scripts/e2e-evaluator-flow.sh`
- **Verificador mecânico dos ADRs e restrições do repo**: `uv run python scripts/check_guards.py --root . --check all`

### Isolamento entre Worktrees / Execuções Paralelas
Variáveis parametrizáveis por ambiente/worktree:
- `API_PORT` (padrão: `8000`)
- `NIMBUS_SISTEMAS_URL` (padrão: `http://localhost:8100`)
- `NIMBUS_DIRETORIO_MCP_URL` (padrão: `http://localhost:8765/mcp`)
- `ESTEIRA_DB_PATH` (padrão: `var/esteira.db`)
- `ADK_SESSION_DB_PATH` (padrão: `var/adk_sessions.db`)

## Regras e Garantias do Domínio (Rastreabilidade)
- **R01 (Interpretação & MCP)**: agente extrai pedido estruturado (`admissao` | `desligamento`, `pessoa`, e na admissão `time`, `cargo`, `nivel`), valida no diretório via MCP e gera pendência `dado_faltante` ao RH sem inventar valores nem provisionar nada antes da resposta válida.
- **R02 (Regra de E-mail)**: `<primeiro_nome>.<ultimo_sobrenome>@nimbus.dev`, minúsculas, sem acentos.
- **R03 / G1 (Política determinística em código)**: acessos calculados exclusivamente em código somando `todos` + `por_time[time]` + `por_nivel[nivel]` de `dados/politica.json`. O LLM nunca escolhe, adiciona ou remove acessos.
- **R04 / G2 (Aprovação humana para sensíveis)**: acessos em `sensiveis` (`github: infraestrutura`, `nuvem: deploy-producao`) aguardam decisão do gestor do time (`RequestInput` / pendência `aprovacao` identificando o gestor); acessos não sensíveis são criados imediatamente sem bloquear; recusa conclui sem erro e sem os sensíveis; pendência sobrevive a reinício da API; resposta repetida à mesma pendência retorna HTTP `409`.
- **R05 / G3 (Idempotência estrita — uma única vez e insistência sob falha)**: resiste a `indisponivel` (`503`), `grava_e_falha` (`504`) e `lento` (usando timeout HTTP de leitura amplo, ex.: `120s`, e política de retentativa com prazo total de minutos, ex.: `180s`, antes de declarar `falhou`), concluindo sem faltas e sem **nenhuma** chamada com `efeito == "duplicado"` em `GET /admin/registro` (proibido criar duplicado e limpar depois):
  - E-mail: `POST /email/contas` trata `201` e `409` como sucesso;
  - GitHub: `PUT /github/times/{time}/membros/{email}` é naturalmente idempotente (`200`);
  - Chat: `POST /chat/canais/{canal}/membros` envia `Idempotency-Key` determinística por `(pedido_id, canal, email)`;
  - Nuvem: `GET /nuvem/papeis?email=...` obrigatório antes de `POST /nuvem/papeis` (e antes de qualquer retry pós-`504`/erro) para jamais duplicar atribuição.
- **R06 / G4 (Provisionamento paralelo nos 4 sistemas)**: os 4 sistemas (`email`, `github`, `chat`, `nuvem`) são executados em ramos paralelos no grafo `Workflow` do ADK com junção (`JoinNode`), produzindo intervalos `[inicio, fim]` sobrepostos em `GET /admin/registro`.
- **R07 / G5 (Desligamento sem sobra)**: revoga 100% dos acessos da pessoa nos 4 sistemas (incluindo sensíveis, varrendo times/canais da política e atribuições da pessoa na nuvem), insistindo sob falha (`503`/`504`) sem tocar nos acessos de outros colaboradores.
- **R08 (Contrato da API & Trilha de Auditoria)**:
  - `POST /pedidos` (`201`), `POST /pedidos/{pedido_id}/respostas` (`200` | `409` | `404`), `GET /pedidos/{pedido_id}` (`200` | `404`) devolvem sempre o objeto de 5 campos (`pedido_id`, `situacao`, `pendencia`, `pedido`, `acessos`).
  - `GET /pedidos/{pedido_id}/trilha` (`200` | `404`) devolve lista ordenada (`horario`, `etapa`, `detalhe`) com pedido extraído, perguntas/respostas do RH, decisão do gestor e cada chamada aos sistemas com resultado, persistida após reinício da API.

## Regras de Desenvolvimento (RTK + Ponytail + Docs MCP)
1. **RTK (Rust Token Killer)**: em comandos de terminal/git, use `rtk` como primeira escolha sempre que houver equivalente (`rtk git status`, `rtk ls`, `rtk find`, `rtk grep`).
2. **Ponytail (Lazy Senior Dev Mode)**: menor implementação completa que cumpre 100% do contrato e das 5 garantias. Zero abstrações especulativas ou dependências desnecessárias. Nunca corte validação em fronteiras, idempotência (`G3`), paralelismo (`G4`), persistência de pausa/trilha ou tratamento de erros.
3. **Documentação oficial**: consulte a documentação/código do `google-adk==2.2.0` e os MCPs `context7` / `gemini-api-docs` antes de assumir assinaturas do ADK v2 ou SDK Gemini.
4. **Sem arquivos temporários soltos**: mantenha a raiz limpa; estado de execução local fica exclusivamente em `var/` (ignorado pelo Git).

## Mapa de Artefatos SDD + Harness
- **Decisões arquiteturais (ADRs)**: `docs/decisions/ADR-NNN-<titulo>.md`
- **PRD e Progresso**: `docs/PRD.md` e `docs/prd_progress.json`
- **Features (spec, plano, contrato e relatórios)**: `docs/F<ID>-<slug>/{spec.md, plan.md, contract.md, evals/eval-<ISO-ts>-<sha7>.md}`
- **Template canônico de avaliação**: `docs/_templates/eval-report.md`
- **Skills SDD/Harness**: `.agents/skills/{decision-research,prd-writer,spec-writer,implement-feature,evaluator,fix-runner,implement-and-evaluate}/`
- **Comandos Gemini CLI**: `.gemini/commands/{decision,prd,spec,implement,evaluate,fix,orchestrate}.toml`

## Fluxo SDD + Harness
| Comando | Skill | Papel |
|---|---|---|
| `/decision` | `decision-research` | Research técnica em 2 etapas (com aprovação obrigatória) → gera e valida ADR em `docs/decisions/`. |
| `/prd` | `prd-writer` | Gera `docs/PRD.md` (9 seções, `R01`–`R08` / `G1`–`G5`, ≥5 features, DAG, waves, critérios cross-feature) + `docs/prd_progress.json`. |
| `/spec` | `spec-writer` | Gera `spec.md`, `plan.md` e `contract.md` por feature (ou wave em batch). |
| `/implement` | `implement-feature` | Implementa fase a fase (1 commit/fase) e atualiza `docs/prd_progress.json` para `implemented`. |
| `/evaluate` | `evaluator` | **Sempre em contexto isolado** (sem `plan.md`/histórico, contra commit limpo). Exercita o contrato e gera `evals/eval-<ISO-ts>-<sha7>.md` imutável. |
| `/fix` | `fix-runner` | Corrige `FAIL`/`BLOCKED` do último relatório (Modo A) ou resolve conflitos de merge (Modo B). |
| `/orchestrate` | `implement-and-evaluate` | Orquestra `implement-feature` → `evaluator` isolado → `fix-runner` + PR no GitHub. |

## Regras Invioláveis do Processo
1. **Avaliação independente**: quem implementou não avalia; `evaluator` roda em contexto novo/vazio (sem ler `plan.md` nem histórico do implementador) contra commit limpo (`git status --porcelain` vazio).
2. **Imutabilidade e commit separado de relatórios**: relatórios em `docs/F<ID>-<slug>/evals/eval-<ISO-ts>-<sha7>.md` são commitados em commit próprio separado do código e nunca mais editados (1 commit por relatório no `git log`).
3. **Evidência executada obrigatória**: todo item do relatório exige evidência real executada (HTTP, saída do `nimbus-verificar`, `GET /admin/registro`, `var/diretorio-consultas.log`, SQLite); item sem evidência é `FAIL` automático.
