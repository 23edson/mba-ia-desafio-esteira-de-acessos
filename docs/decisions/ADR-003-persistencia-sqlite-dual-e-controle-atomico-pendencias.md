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

Decidimos adotar persistência local em dois arquivos SQLite em `var/` (parametrizados em `.env.example:21-22`): `var/adk_sessions.db` gerenciado pelo `SqliteSessionService` nativo do `google-adk==2.2.0` para checkpoints e retomada de `Workflow`, e `var/esteira.db` em modo `WAL` gerenciado por `esteira/db.py` (proposto, usando `sqlite3` da biblioteca padrão) com as tabelas `pedidos`, `pendencias` (status `aberta` | `respondida` | `cancelada`) e `trilha`, e consumo atômico de pendência via `UPDATE ... WHERE id = ? AND pedido_id = ? AND status = 'aberta'` retornando HTTP `409` quando `rowcount == 0` (atendendo `R04`, `R08` e `G2`). Quando um pedido transiciona para `situacao = 'falhou'` (conforme [ADR-002](./ADR-002-idempotencia-estrita-e-retentativa-quatro-sistemas.md)), a mesma transação garante que nenhuma linha daquele pedido em `pendencias` permaneça `aberta` (marcando eventual pendência aberta como `cancelada`), impedindo que uma resposta tardia do gestor seja aceita.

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
- A atualização condicional única (`status = 'aberta'` → `'respondida'`) no SQLite garante semântica atômica para HTTP `409` contra respostas repetidas ou concorrentes à mesma `pendencia_id`.
- Permite isolamento trivial entre execuções e worktrees paralelos apenas sobrescrevendo `ESTEIRA_DB_PATH` e `ADK_SESSION_DB_PATH` (`.env.example:21-22`).

**Negativas**

- Exige manter sincronizados o checkpoint da sessão ADK (`var/adk_sessions.db`) e a projeção de domínio (`var/esteira.db`) nos pontos de transição do pedido.
- SQLite destina-se a instância local em nó único, não a múltiplos workers distribuídos em máquinas distintas.

**Trade-off aceito:** Aceitamos manter uma projeção SQLite explícita de domínio ao lado do `SqliteSessionService` do ADK em troca de contrato HTTP estável, `409` transacional simples e zero infraestrutura externa.

## Estratégia de prova

- Testes unitários de repositório (`tests/test_f00_db.py`, proposto) validando persistência em disco, resposta `409` na segunda tentativa de consumo da mesma `pendencia_id` (inclusive em chamadas concorrentes) e `404` para `pedido_id` inexistente.
- Teste E2E de resiliência a reinício (`scripts/e2e/steps/40-aprovacao.sh` e `scripts/e2e/steps/60-fluxo-avaliador.sh`, propostos): criar pedido com acessos sensíveis, encerrar o processo da API, subi-lo novamente, enviar aprovação em `POST /pedidos/{pedido_id}/respostas`, enviar segunda resposta conferindo `409` e consultar `GET /pedidos/{pedido_id}/trilha` conferindo todas as etapas anteriores e posteriores ao reinício.

## Questões em aberto

- Nenhuma no momento.

## Referências

- Desafio: `R04`, `R08`, `G2`
- Código base verificado: `.env.example:18-22`, `pyproject.toml:1-13`
- Documentos relacionados: [AGENTS](../../AGENTS.md)
