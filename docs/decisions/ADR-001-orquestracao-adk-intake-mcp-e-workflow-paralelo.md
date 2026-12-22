# ADR-001: Orquestração ADK com Intake Validado via MCP e Workflow Paralelo com Pausa Parcial

| Campo | Valor |
| --- | --- |
| Status | Aceito |
| Data | 2026-12-22 |
| Regras relacionadas | R01, R03, R04, R06, R07, G1, G2, G4, G5 |
| Decisores | Equipe do Projeto (aprovado na Fase 0) |

## Status

Aceito

## Contexto

O desafio exige interpretar pedidos em linguagem natural vindos do RH (`R01`), validar times, cargos, níveis e colaboradores exclusivamente pelo servidor MCP do diretório (`nimbus/diretorio_mcp.py`, exposto em `http://localhost:8765/mcp`) e sustentar múltiplos turnos de clarificação (`dado_faltante`) sem inventar dados nem executar escritas nos sistemas antes de o pedido estar completo e válido. Em seguida, a esteira precisa calcular os acessos em código a partir de `dados/politica.json:1-22` (`R03` / `G1`), provisionar ou revogar os quatro sistemas em paralelo real (`R06` / `G4`, com escritas de `800 ms` sobrepostas em `nimbus/sistemas.py:83-95`) e, quando houver itens em `sensiveis` (`R04` / `G2`), liberar imediatamente os acessos não sensíveis enquanto pausa apenas o ramo sensível aguardando o gestor do time, sobrevivendo a reinício da API.

## Decisão

Decidimos separar o ciclo de clarificação conversacional do RH (`dado_faltante`) em um estágio prévio com `Agent` do `google-adk==2.2.0` (`output_schema` estruturado + `McpToolset` via Streamable HTTP + conferência determinística em código via MCP) e disparar um grafo `Workflow` nativo do ADK 2.2.0 (`esteira/workflow.py`, proposto) somente após o pedido estar completo e validado, usando fan-out em tuplas nos quatro sistemas com `JoinNode` e ramo irmão `RequestInput` para aprovação humana sensível (atendendo `R01`, `G1`, `G2`, `G4` e `G5`).

Na rota `admissao_com_sensiveis` de `esteira/workflow.py` (proposto), o nó determinístico de política abre cinco ramos irmãos simultâneos: quatro nós de provisionamento base não sensível convergindo em `JoinNode("join_base")` e em um nó `registrar_base_parcial` (que grava `acessos.criados` base mantendo `situacao = "aguardando_resposta"`), em paralelo com o quinto ramo `aguardar_aprovacao_gestor` (`RequestInput`), que pausa em `WAITING` e retoma via `FunctionResponse(name="adk_request_input")` em `SqliteSessionService` sem reexecutar os quatro ramos base já concluídos, convergindo em `JoinNode` final tanto para aprovação quanto para recusa.

## Alternativas consideradas

### Alternativa 1: Ciclo de `RequestInput` também para `dado_faltante` dentro de um único `Workflow` estático

- **Prós:** Mantém clarificação do RH e provisionamento dentro de uma única definição de grafo `Workflow`.
- **Contras:** Múltiplas respostas inválidas consecutivas do RH (ex.: time inexistente `"Jurídico"` seguido de correção) geram múltiplas reentradas cíclicas (`@1`, `@2`, `@3`) no mesmo nó estático, aumentando a superfície de falha na reidratação do replay interceptor após reinício do processo.
- **Motivo do descarte:** Maior fragilidade e complexidade no replay multi-turno pós-restart sem ganho funcional, já que nenhuma escrita em sistema externo pode ocorrer durante `dado_faltante`.

### Alternativa 2: `asyncio.gather` manual dentro de um único `@node` monolítico

- **Prós:** Menos nós declarados na definição de arestas do grafo.
- **Contras:** Descaracteriza o uso de ramos paralelos e `JoinNode` do grafo `Workflow` exigido em `R06` / `G4` e impede a pausa parcial nativa por ramo irmão com `RequestInput` para `G2`.
- **Motivo do descarte:** Viola diretamente o requisito arquitetural do desafio de modelar ramos paralelos, junção e pausa humana no grafo `Workflow` do ADK série 2.

## Consequências

**Positivas**

- Garante zero escrita prematura nos sistemas simulados durante quantos turnos de `dado_faltante` forem necessários (`R01`), com evidência auditável em `var/diretorio-consultas.log`.
- Cumpre `G4` e `G2` usando primitivas nativas do `google-adk==2.2.0` (tuplas de fan-out, `JoinNode`, `RequestInput` e fast-forward automático no replay de `SqliteSessionService`), já validadas em protótipo executável na versão `2.2.0`.
- Mantém `situacao = "aguardando_resposta"` após a conclusão dos quatro ramos não sensíveis até que o gestor aprove ou recuse os itens sensíveis.

**Negativas**

- Exige coordenar o vínculo entre o `pedido_id` da aplicação e o `adk_session_id` / `interrupt_id` do `Workflow` quando o fluxo entra no grafo de execução.
- A topologia de `admissao_com_sensiveis` requer dois nós de junção final (`join_final_aprovado` e `join_final_recusado`) para sincronizar o registro base com ambos os desfechos da decisão do gestor.

**Trade-off aceito:** Aceitamos uma topologia explícita com duas junções finais no grafo `Workflow` e um estágio prévio de intake MCP em troca de replay determinístico pós-restart sem reexecutar chamadas HTTP já concluídas e sem ciclos frágeis de clarificação no grafo.

## Estratégia de prova

- Teste automatizado de clarificação multi-turno (`tests/test_f02_agente_mcp.py`, proposto) enviando pedido sem nível e com time inválido (`"Jurídico"`), verificando zero chamadas de escrita em `GET /admin/registro` e presença das consultas MCP em `var/diretorio-consultas.log`.
- Teste de grafo e E2E (`tests/test_f03_workflow.py` e `tests/test_f04_aprovacao.py`, propostos) comprovando sobreposição temporal `[inicio, fim]` entre `email`, `github`, `chat` e `nuvem` em `GET /admin/registro` (`G4`), criação imediata dos acessos base com `nimbus-verificar --sem-sensiveis` enquanto `situacao == "aguardando_resposta"`, e retomada limpa após reinício do processo da API (`G2`).

## Questões em aberto

- Nenhuma no momento.

## Referências

- Desafio: `R01`, `R03`, `R04`, `R06`, `R07`, `G1`, `G2`, `G4`, `G5`
- Código base verificado: `dados/politica.json:1-22`, `nimbus/sistemas.py:71-106`, `nimbus/diretorio_mcp.py`
- Documentos relacionados: [AGENTS](../../AGENTS.md)
