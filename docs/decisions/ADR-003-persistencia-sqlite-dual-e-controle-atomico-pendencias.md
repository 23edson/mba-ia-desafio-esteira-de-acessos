# ADR-003: Persistência Local Dual em SQLite e Controle Atômico de Pendências

| Campo | Valor |
| --- | --- |
| Status | Aceito |
| Data | 2026-12-22 |
| Regras relacionadas | R04, R08, G2 |
| Decisores | Equipe do Projeto (aprovado na Fase 0) |

## Status

Aceito

## Contexto

O contrato HTTP (`R08`) e a garantia `G2` (`R04`) exigem que pedidos, pendências (`dado_faltante` e `aprovacao`) e a trilha de auditoria (`GET /pedidos/{pedido_id}/trilha`) sobrevivam ao encerramento e reinício do processo da API (`Ctrl+C`), permitindo retomar um pedido pausado e consultar sua trilha completa após o restart. Além disso, responder duas vezes à mesma pendência deve retornar HTTP `409` sem reexecutar o fluxo, e o Passo 1 de avaliação sobe apenas comandos Python locais via `uv` sem Docker ou banco externo.

## Decisão

Decidimos adotar persistência local em dois arquivos SQLite em `var/` (parametrizados em `.env.example:21-22`), com fronteira clara de autoridade (**atendendo `R04`, `R08` e `G2`**):
- **`var/esteira.db` (fonte de verdade da API)**: gerenciado por `esteira/db.py` (proposto, usando `sqlite3` da biblioteca padrão) com as tabelas `pedidos`, `pendencias` (`status` em `aberta | respondida | cancelada`) e `trilha` (`id INTEGER PRIMARY KEY AUTOINCREMENT`). Tudo o que a API devolve em `GET /pedidos/{pedido_id}`, `POST /pedidos`, `POST /pedidos/{pedido_id}/respostas` e `GET /pedidos/{pedido_id}/trilha` sai exclusivamente deste banco.
- **`var/adk_sessions.db` (checkpoint de execução)**: gerenciado pelo `SqliteSessionService` nativo do `google-adk==2.2.0`, usado exclusivamente para reconstruir e retomar o grafo `Workflow` após pausa ou reinício.

**Invariantes de esquema, concorrência e ordenação em `esteira/db.py` (proposto):**
- `PRAGMA journal_mode = WAL;` e `PRAGMA busy_timeout = 5000;` em toda conexão.
- Transações curtas e síncronas: nenhuma conexão ou transação SQLite permanece aberta durante um `await` (chamadas HTTP ou LLM).
- **No máximo uma pendência aberta por pedido**, imposto pelo próprio banco via índice único parcial:
  `CREATE UNIQUE INDEX IF NOT EXISTS ux_pendencias_aberta_por_pedido ON pendencias(pedido_id) WHERE status = 'aberta';`
- **Ordenação determinística da trilha**: `GET /pedidos/{pedido_id}/trilha` ordena sempre por `id ASC` (autoincremental), evitando inversões quando os quatro ramos paralelos gravam no mesmo milissegundo.

**Protocolo exato em `POST /pedidos/{pedido_id}/respostas` (ordem `404` → `409` → `422` → consumo atômico):**
1. Verificar existência de `pedido_id` em `pedidos`; se não existir, responder HTTP **`404`**.
2. Buscar a pendência `(pendencia_id, pedido_id)` com `status = 'aberta'`; se não existir, já estiver `respondida`/`cancelada` ou pertencer a outro pedido, responder HTTP **`409`**.
3. **Validar `resposta` pelo `tipo` da pendência antes de consumir**:
   - Se `tipo == 'aprovacao'`: exigir campo `aprovado` como **booleano estrito** (`StrictBool` no Pydantic, rejeitando `"false"`, `"yes"`, `1`, `0` e payloads como `{"texto": "..."}`) — inválido retorna HTTP **`422`** sem alterar a pendência.
   - Se `tipo == 'dado_faltante'`: exigir campo `texto` como string não vazia — inválido retorna HTTP **`422`** sem alterar a pendência.
4. Executar consumo atômico: `UPDATE pendencias SET status = 'respondida', resposta_json = ?, respondido_em = ? WHERE id = ? AND pedido_id = ? AND status = 'aberta'`; se `rowcount == 0` (corrida concorrente), responder HTTP **`409`**.

**Tratamento de falha após o consumo da pendência e fechamento em `falhou`:**
- Se a retomada do `Workflow` falhar após consumir uma pendência de **`aprovacao`**, a aplicação **não** deixa o pedido preso em `aguardando_resposta`: grava o erro na trilha, marca `pedidos.situacao = 'falhou'` e devolve `pendencia = null`.
- Se a nova chamada ao modelo/MCP falhar após consumir uma pendência de **`dado_faltante`**, como nenhum sistema externo recebeu escrita ainda, a aplicação registra a falha na trilha, **reabre a pendência** (`status = 'aberta'`, limpando `resposta_json` e `respondido_em`), mantém `situacao = 'aguardando_resposta'` e devolve HTTP `503` para nova tentativa do RH (conforme [ADR-004](./ADR-004-trilha-auditoria-hibrida-e-resiliencia-modelo.md)).
- Sempre que um pedido transiciona para `situacao = 'falhou'` (conforme [ADR-002](./ADR-002-idempotencia-estrita-e-retentativa-quatro-sistemas.md)), a mesma transação SQLite encerra qualquer pendência aberta daquele pedido (`status = 'cancelada'`), impedindo que uma resposta tardia do gestor seja aceita.

## Alternativas consideradas

### Alternativa 1: Reconstruir estado do pedido, pendências e trilha exclusivamente varrendo `SqliteSessionService`

- **Prós:** Um único arquivo SQLite em `var/`.
- **Contras:** Acopla o envelope público de 5 campos (`R08`) e o controle de concorrência/repetição (`409`) ao formato interno de `Event` do ADK 2.2.0, além de dificultar a gravação estruturada de tentativas HTTP individuais (`503`/`504`) e de turnos de clarificação anteriores à abertura do `Workflow`.
- **Motivo do descarte:** Alto acoplamento a detalhes internos do framework e ausência de trava transacional simples para garantir `409` atômico em respostas duplicadas.

### Alternativa 2: Banco relacional externo (PostgreSQL via Docker Compose)

- **Prós:** Concorrência multi-processo avançada para ambientes distribuídos.
- **Contras:** Exige daemon Docker em execução e etapa extra de provisionamento não prevista no fluxo de avaliação local (`uv sync` + subida dos processos Python).
- **Motivo do descarte:** Quebra a autossuficiência do ambiente de avaliação e adiciona complexidade e dependências desnecessárias (Ponytail) para um serviço local.

## Consequências

**Positivas**

- Zero dependências externas ou containers; funciona imediatamente após `uv sync` criando `var/` automaticamente.
- A validação estrita antes do consumo (`StrictBool` para `aprovado`), a ordem fixa `404` → `409` → `422` → `UPDATE` atômico e o índice único parcial evitam perda de pendência, coerção silenciosa e duplicidade de pendências abertas.
- A política pós-consumo impede pedidos presos em `aguardando_resposta` após falha de modelo/retomada.
- `busy_timeout = 5000`, transações curtas sem `await` e ordenação por `id ASC` suportam gravações paralelas dos quatro ramos sem `database is locked` nem inversão de trilha.
- Permite isolamento trivial entre execuções e worktrees paralelos sobrescrevendo `ESTEIRA_DB_PATH` e `ADK_SESSION_DB_PATH` (`.env.example:21-22`).

**Negativas**

- Exige manter sincronizados o checkpoint da sessão ADK (`var/adk_sessions.db`) e a fonte de verdade de domínio (`var/esteira.db`) nos pontos de transição do pedido.
- SQLite destina-se a instância local em nó único, não a múltiplos workers distribuídos em máquinas distintas.

**Trade-off aceito:** Aceitamos manter uma projeção SQLite explícita como fonte de verdade ao lado do `SqliteSessionService` do ADK em troca de contrato HTTP estável, `409` transacional simples, recuperação limpa pós-falha e zero infraestrutura externa.

## Estratégia de prova

- **Testes unitários de repositório e contrato (`tests/test_f00_db.py`, proposto)**:
  1. Persistência em disco e índice único parcial rejeitando segunda pendência `aberta` no mesmo `pedido_id`.
  2. Ordem `404` vs `409`: `pedido_id` inexistente retorna `404`; `pendencia_id` repetida, errada ou `cancelada` retorna `409` (incluindo chamadas concorrentes).
  3. Validação estrita antes do consumo: `{"texto": "..."}`, `{"aprovado": "false"}` e `{"aprovado": "yes"}` em pendência `aprovacao` retornam `422` e **mantêm** a pendência com `status = 'aberta'`.
  4. Falha após o consumo: em `aprovacao`, pedido vai para `situacao = 'falhou'` com `pendencia = null`; em `dado_faltante`, pendência volta para `status = 'aberta'`.
  5. Escritas concorrentes na tabela `trilha` com `busy_timeout`, validando ordenação por `id ASC`.
- **Testes E2E de reinício (`scripts/e2e/steps/40-aprovacao.sh` e `scripts/e2e/steps/60-fluxo-avaliador.sh`, propostos)**:
  1. Reinício da API com pendência **`dado_faltante`** aberta (`GET /pedidos/{id}` preserva a pendência após restart e o envio da resposta do RH conclui o pedido).
  2. Reinício da API com pendência **`aprovacao`** aberta, aprovação `{"aprovado": true}`, segunda resposta retornando `409` e consulta a `GET /pedidos/{id}/trilha` preservando todas as etapas anteriores e posteriores ao reinício.

## Questões em aberto

- Nenhuma no momento.

## Referências

- Desafio: `R04`, `R08`, `G2`
- Código base verificado: `.env.example:18-22`, `pyproject.toml:1-13`
- Documentos relacionados: [ADR-001](./ADR-001-orquestracao-adk-intake-mcp-e-workflow-paralelo.md) · [ADR-002](./ADR-002-idempotencia-estrita-e-retentativa-quatro-sistemas.md) · [AGENTS](../../AGENTS.md)
