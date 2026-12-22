# ADR-004: Trilha de Auditoria Híbrida com BasePlugin ADK e Estratégia de Modelos Gemini Ativos

| Campo | Valor |
| --- | --- |
| Status | Aceito |
| Data | 2026-12-22 |
| Regras relacionadas | R01, R08 |
| Decisores | Equipe do Projeto (aprovado na Fase 0) |

## Status

Aceito

## Contexto

O requisito de auditoria (`R08`) exige o uso de plugins/callbacks do ADK para registrar o que aconteceu no pedido e expor a linha do tempo ordenada em `GET /pedidos/{pedido_id}/trilha`, contendo pedido extraído, perguntas e respostas do RH, decisão do gestor e cada chamada aos sistemas com resultado. Entretanto, no `google-adk==2.2.0`, `BasePlugin` não possui callback de saída de `@node` determinístico e o `output` estruturado do `Agent` é populado fora dos callbacks internos do modelo. Adicionalmente, modelos menores ou em fim de ciclo (`gemini-2.5-flash` depreciado em Dez/2026 redirecionando para `gemini-3.5-flash-lite`) podem devolver resposta vazia após chamada de ferramenta MCP ou inverter `cargo` e `nivel` (`R01`).

## Decisão

Decidimos combinar plugins nativos `BasePlugin` do ADK em `esteira/plugins.py` (proposto) — `AuditPlugin` (capturando chamadas de ferramentas MCP e eventos de execução do agente/workflow) e `ModelRetryPlugin` (tratando respostas vazias ou malformadas pós-tool e erros transitórios do modelo) — com gravação explícita nos marcos determinísticos de domínio e no cliente HTTP na mesma tabela `trilha` de `var/esteira.db`, parametrizando o modelo via `GEMINI_MODEL` (`.env.example:4-8`: `gemini-3.5-flash-lite` no desenvolvimento iterativo e `gemini-3.8-flash` ou `gemini-4-hydrogen` na validação final, sem usar `gemini-2.5-*`) (atendendo `R01` e `R08`).

## Alternativas consideradas

### Alternativa 1: Construir a trilha exclusivamente pelos callbacks de `BasePlugin` do ADK

- **Prós:** Centraliza 100% das escritas de auditoria dentro de uma única subclasse de `BasePlugin`.
- **Contras:** No `google-adk==2.2.0`, `BasePlugin` não recebe eventos de tentativas HTTP internas (`503`/`504`) executadas dentro dos nós determinísticos nem recebe diretamente o objeto `output_schema` validado após `process_llm_agent_output`, deixando lacunas nos itens exigidos por `GET /pedidos/{pedido_id}/trilha`.
- **Motivo do descarte:** Produz trilha incompleta frente aos itens obrigatórios de `R08`.

### Alternativa 2: Gravar a trilha apenas manualmente nas rotas HTTP sem usar `BasePlugin` do ADK

- **Prós:** Implementação direta apenas na camada FastAPI/repositório.
- **Contras:** Não captura automaticamente as invocações de ferramentas MCP realizadas pelo `Agent` durante a extração e deixa de aplicar os conceitos de hooks e plugins do ADK exigidos pelo desafio, além de não proteger o runtime contra resposta vazia pós-tool do LLM.
- **Motivo do descarte:** Descumpre o requisito pedagógico e arquitetural de utilizar plugins/callbacks do ADK para observabilidade e resiliência do agente.

## Consequências

**Positivas**

- Garante visibilidade ponta a ponta na mesma linha do tempo ordenada: consultas MCP via `AuditPlugin`, retentativas de modelo via `ModelRetryPlugin`, pedido extraído, interações com RH/gestor e cada tentativa HTTP (`200`, `201`, `204`, `409`, `503`, `504`) nos quatro sistemas.
- Evita validação acidental em modelo `-lite` causada pelo redirecionamento de `gemini-2.5-flash`, preservando cota diária durante o desenvolvimento com `gemini-3.5-flash-lite` e alta precisão na validação final com `gemini-3.8-flash`.
- A validação determinística dos códigos de time, cargo e nível retornados pelo MCP blinda o fluxo mesmo se o LLM tentar inferir ou trocar campos (`R01`).

**Negativas**

- Requer propagação de contexto (`ContextVar` ou metadados de sessão) para correlacionar os callbacks de `BasePlugin` ao `pedido_id` correto na tabela `trilha`.
- Exige disciplinar o vocabulário de nomes de `etapa` entre o plugin e os módulos determinísticos para evitar entradas redundantes.

**Trade-off aceito:** Aceitamos propagar o `pedido_id` por `ContextVar`/sessão entre `BasePlugin` e o repositório SQLite em troca de uma trilha completa, persistente a restart e fiel tanto às ferramentas MCP do agente quanto às tentativas HTTP de cada sistema.

## Estratégia de prova

- Testes unitários em `tests/test_f02_plugins.py` e `tests/test_f06_auditoria.py` (propostos) simulando resposta vazia pós-tool no `ModelRetryPlugin` e verificando a gravação ordenada das etapas do `AuditPlugin` e dos clientes HTTP em `var/esteira.db`.
- Verificação E2E de `GET /pedidos/{pedido_id}/trilha` antes e depois de reiniciar a API (`scripts/e2e/steps/60-fluxo-avaliador.sh`, proposto), conferindo presença de extração, clarificação RH, consultas MCP, aprovação de gestor e chamadas aos sistemas com status e efeito.

## Questões em aberto

- Antes da rodada final de validação em clone limpo, conferir no painel de Rate Limits do Google AI Studio a disponibilidade e cota ativa de `gemini-3.8-flash` (ou `gemini-4-hydrogen` como alternativa da série ativa).

## Referências

- Desafio: `R01`, `R08`
- Código base verificado: `.env.example:4-8`, `nimbus/diretorio_mcp.py`
- Documentos relacionados: [AGENTS](../../AGENTS.md)
