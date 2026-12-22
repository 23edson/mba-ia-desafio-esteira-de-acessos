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

O desafio exige interpretar pedidos em linguagem natural vindos do RH (`R01`), validar times, cargos, níveis e colaboradores exclusivamente pelo servidor MCP do diretório (`nimbus/diretorio_mcp.py`, exposto em `http://localhost:8765/mcp`) e sustentar múltiplos turnos de clarificação (`dado_faltante`) sem inventar dados nem executar escritas nos sistemas antes de o pedido estar completo e válido. Em seguida, a esteira precisa calcular os acessos em código a partir de `dados/politica.json:1-22` (`R03` / `G1`), provisionar ou revogar os quatro sistemas em paralelo real (`R06` / `G4`, com escritas de `800 ms` sobrepostas em `nimbus/sistemas.py:83-95`), pausar apenas os itens em `sensiveis` aguardando o gestor com sobrevivência a reinício da API (`R04` / `G2`) e revogar 100% dos acessos no desligamento (`R07` / `G5`).

## Decisão

Decidimos separar o ciclo de clarificação conversacional do RH (`dado_faltante`) em um estágio prévio com `Agent` do `google-adk==2.2.0` (`output_schema` estruturado + `McpToolset` via Streamable HTTP + guarda determinística em código via cliente MCP) e acionar um grafo `Workflow` nativo do ADK 2.2.0 (`esteira/workflow.py`, proposto) somente após o pedido estar completo e validado no diretório (atendendo `R01`, `G1`, `G2`, `G4` e `G5`). Manter `McpToolset` no `Agent` junto à guarda em código exercita a integração nativa de ferramentas MCP do ADK exigida no Requisito 1 (permitindo ao agente consultar slugs canônicos como `engenheiro-de-software` diante de flexões em texto livre e alimentando os callbacks de ferramenta da [ADR-004](./ADR-004-trilha-auditoria-hibrida-e-resiliencia-modelo.md)), enquanto a conferência determinística em código impede que alucinações ou omissões de tool call de modelos menores atravessem a fronteira de confiança.

No grafo `Workflow` (`esteira/workflow.py`, proposto — validado empiricamente no `google-adk==2.2.0` pelo protótipo [adr001_workflow_spike.py](./spikes/adr001_workflow_spike.py)), o nó determinístico `calcular_plano_acessos` abre três rotas mutuamente exclusivas que convergem em `concluir_pedido`:
- **`admissao_sem_sensiveis`**: fan-out em tupla para os quatro ramos `(prov_email, prov_github, prov_chat, prov_nuvem)` → `JoinNode("join_admissao")` → `concluir_pedido`.
- **`admissao_com_sensiveis`**: fan-out em cinco ramos irmãos simultâneos: os quatro nós de provisionamento base não sensível convergem em `JoinNode("join_base")` → `registrar_base_parcial` (que grava `acessos.criados` base mantendo `situacao = "aguardando_resposta"`), em paralelo com o quinto ramo `aguardar_aprovacao_gestor` (`RequestInput`), que pausa em `WAITING`. Na retomada via `FunctionResponse(name="adk_request_input")` em `SqliteSessionService`, `decidir_pos_gestor` encaminha `"aprovado"` para `(prov_github_sensivel, prov_nuvem_sensivel)` → `JoinNode("join_sensiveis")` → `desfecho_gestor`, e encaminha `"recusado"` diretamente para o mesmo nó comum `desfecho_gestor`; um **único** `JoinNode("join_final")` une `(registrar_base_parcial, desfecho_gestor)` → `concluir_pedido`, sem deixar `JoinNode` órfão em nenhum desfecho.
- **`desligamento` (`R07` / `G5`)**: fan-out em tupla para quatro revogações paralelas `(revogar_email, revogar_github, revogar_chat, revogar_nuvem)` → `JoinNode("join_desligamento")` → `concluir_pedido`, sem etapa de aprovação do gestor.

**Caminho de falha esgotada (integração com [ADR-002](./ADR-002-idempotencia-estrita-e-retentativa-quatro-sistemas.md) e [ADR-003](./ADR-003-persistencia-sqlite-dual-e-controle-atomico-pendencias.md)):** os `@node` do grafo **não** usam `RetryConfig`; toda retentativa fica centralizada em `esteira/sistemas.py` (proposto). Se qualquer ramo esgotar o prazo por operação de `ADR-002` (`NIMBUS_RETRY_DEADLINE_S=180`) ou sofrer erro não retentável / `ReadTimeout` ambíguo na Nuvem, o ramo **captura o erro e devolve `{"ok": false, ...}`** em vez de lançar exceção. Assim, os ramos irmãos terminam normalmente sem cancelamento no meio de um `POST` em voo, o `JoinNode` dispara e o nó de consolidação sinaliza a falha. Como `aguardar_aprovacao_gestor` pode ainda assim gravar um `adk_request_input` residual na sessão ADK (`interrupt_residual_sessao=True` no protótipo), a camada de aplicação só cria linha `aberta` em `pendencias` (`var/esteira.db`, `ADR-003`) quando `registrar_base_parcial` concluir com `ok: true`; em caso de `ok: false`, ignora o interrupt residual, fecha qualquer linha `aberta` daquele pedido em `pendencias` (`status = 'cancelada'`), grava os acessos efetivamente confirmados e o erro na trilha e responde `situacao = "falhou"` com `pendencia = null`.

## Alternativas consideradas

### Alternativa 1: Ciclo de `RequestInput` também para `dado_faltante` dentro de um único `Workflow` estático

- **Prós:** Mantém clarificação do RH e provisionamento dentro de uma única definição de grafo `Workflow`.
- **Contras:** Múltiplas respostas inválidas consecutivas do RH (ex.: time inexistente `"Jurídico"` seguido de correção) geram reentradas cíclicas (`@1`, `@2`, `@3`) no mesmo nó estático, aumentando a complexidade de reidratação do replay interceptor após reinício do processo.
- **Motivo do descarte:** Maior fragilidade no replay multi-turno pós-restart sem ganho funcional, já que nenhuma escrita em sistema externo pode ocorrer durante `dado_faltante`.

### Alternativa 2: `asyncio.gather` manual dentro de um único `@node` monolítico

- **Prós:** Menos nós declarados na definição de arestas do grafo.
- **Contras:** Descaracteriza o uso de ramos paralelos e `JoinNode` do grafo `Workflow` exigido em `R06` / `G4` e impede a pausa parcial nativa por ramo irmão com `RequestInput` para `G2`.
- **Motivo do descarte:** Viola diretamente o requisito arquitetural do desafio de modelar ramos paralelos, junção e pausa humana no grafo `Workflow` do ADK série 2.

### Alternativa 3: Conferir o diretório apenas por código via cliente MCP, sem `McpToolset` no `Agent`

- **Prós:** Reduz o consumo de cota Gemini pela metade no intake (~1 chamada `generateContent` por turno em vez de ~2 com tool call) e elimina o risco de resposta vazia do LLM imediatamente após uma chamada de ferramenta.
- **Contras:** Deixa de usar `McpToolset` diretamente no `Agent` (um dos conceitos explícitos do Requisito 1: *agentes, output schema e MCP*), exigindo injetar previamente todo o catálogo do diretório no prompt a cada turno para normalizar flexões de linguagem natural e esvaziando a auditoria nativa de tool calls via `BasePlugin` (`ADR-004`).
- **Motivo do descarte:** O custo extra de ~1 chamada LLM por turno (~15 a 25 chamadas totais nos 12 passos do avaliador) cabe com folga na cota diária ao separar modelo de desenvolvimento e de validação (`ADR-004`), preservando a arquitetura idiomática do ADK com `McpToolset` + guarda determinística em código.

## Consequências

**Positivas**

- Garante zero escrita prematura nos sistemas simulados durante quantos turnos de `dado_faltante` forem necessários (`R01`), com evidência auditável em `var/diretorio-consultas.log`.
- Unifica aprovação e recusa no nó comum `desfecho_gestor` seguido de um único `JoinNode("join_final")`, eliminando junções órfãs no grafo `Workflow` do `google-adk==2.2.0` e mantendo `situacao = "aguardando_resposta"` até a decisão do gestor.
- Define tratamento determinístico para falha irrecuperável em ramo paralelo (`situacao = "falhou"`, `pendencia = null`), evitando pendências de aprovação zumbis.

**Negativas**

- O uso combinado de `McpToolset` no `Agent` e guarda MCP em código consome ~2 chamadas `generateContent` por turno de extração (mitigado por `ModelRetryPlugin` e pela separação de modelos de dev/validação na `ADR-004`).
- Exige coordenar explicitamente na camada de aplicação o vínculo entre `pedido_id`, `adk_session_id` e a abertura/fechamento de pendências em `var/esteira.db` quando o `Runner` pausa ou falha.

**Trade-off aceito:** Aceitamos ~1 chamada adicional ao modelo por turno de extração (via `McpToolset`) e a coordenação explícita entre sessão ADK e `var/esteira.db` em troca de aderência integral às primitivas do ADK 2.2.0 (`McpToolset`, fan-out, `JoinNode` único e `RequestInput`), fronteira zero-trust no diretório e ausência de pendências órfãs sob falha.

## Estratégia de prova

- **Protótipo executável já verificado na Fase 0 (`docs/decisions/spikes/adr001_workflow_spike.py`)**: executado sobre `google-adk==2.2.0` com saída comprovada:
  ```text
  google-adk==2.2.0
  OK [1/5] admissao_sem_sensiveis: 4 ramos paralelos -> join_admissao -> concluir_pedido
  OK [2/5] admissao_com_sensiveis(aprovado=True) pos-restart -> ['decidir_pos_gestor:True', 'prov_github_sens_start', 'prov_nuvem_sens_start', 'prov_github_sens_end', 'prov_nuvem_sens_end', "desfecho_gestor:aprovado:['github:infraestrutura', 'nuvem:deploy-producao']", "concluir_pedido:['desfecho_gestor', 'registrar_base_parcial']"]
  OK [3/5] admissao_com_sensiveis(aprovado=False) pos-restart -> ['decidir_pos_gestor:False', 'desfecho_gestor:recusado', "concluir_pedido:['desfecho_gestor', 'registrar_base_parcial']"]
  OK [4/5] desligamento: 4 revogacoes paralelas -> join_desligamento -> concluir_pedido (sem gestor)
  OK [5/5] falha_ramo_base: irmaos concluiram, join_base disparou, registrar_base_parcial sinalizou falhou e interrupt_residual_sessao=True
  ADR001_SPIKE_ALL_PASSED
  ```
  - **Coberto pelo spike (com `asyncio.sleep` em memória sobre `SqliteSessionService`)**: `admissao_sem_sensiveis`, pausa parcial com `RequestInput` em ramo irmão, reinício de instância `Runner`/`SqliteSessionService` sem reexecutar nós base (`aprovado=True`), recusa convergindo em `desfecho_gestor` + `join_final` único (`aprovado=False`), `desligamento` em paralelo sem gestor e erro em ramo paralelo base (`ok: false`) sem cancelar irmãos (`interrupt_residual_sessao=True`).
  - **Não coberto pelo spike (risco em aberto até `F02`/`F03`/`F04`)**: chamadas HTTP reais contra `nimbus-sistemas` (`503`/`504`/`lento`), `Agent` + `output_schema` + `McpToolset` com Gemini real (`F02`), encerramento real de processo FastAPI via `Ctrl+C`, regras `409`/`422` em `var/esteira.db` e falha em ramo **sensível** pós-aprovação.
  - **Por que está em `docs/decisions/spikes/`**: mantém a evidência versionada e autossuficiente junto à ADR sem misturar protótipo descartável com o código de produção (`esteira/`), a suíte oficial (`tests/`) ou o harness (`scripts/`).
- **Clarificação multi-turno (`tests/test_f02_agente_mcp.py`, proposto)**: pedido sem time seguido de `"Jurídico"` e depois `"Dados"`, comprovando zero chamadas de escrita em `GET /admin/registro` durante as pendências `dado_faltante` e presença das consultas MCP em `var/diretorio-consultas.log`.
- **Paralelismo, reinício, `409` e recusa (`tests/test_f03_workflow.py` e `tests/test_f04_aprovacao.py`, propostos)**:
  1. Verificar sobreposição temporal `[inicio, fim]` entre `email`, `github`, `chat` e `nuvem` em `GET /admin/registro` (`G4`), tanto na admissão quanto nas quatro revogações do desligamento (`tests/test_f05_desligamento.py`, proposto).
  2. Em `admissao_com_sensiveis`, gravar `seq_antes_restart` em `GET /admin/registro` e validar `nimbus-verificar --sem-sensiveis` (`exit 0`) com `situacao == "aguardando_resposta"`; reiniciar o processo da API, enviar `{"aprovado": true}` e provar que em `GET /admin/registro` (`seq > seq_antes_restart`) **não surge nenhuma nova escrita para os recursos base não sensíveis** (apenas as escritas sensíveis) e `nimbus-verificar` sem flag sai com código `0`.
  3. Reenviar a mesma `pendencia_id` em `POST /pedidos/{pedido_id}/respostas` e comprovar HTTP `409` (`ADR-003`) sem novas entradas em `GET /admin/registro`.
  4. No cenário de recusa (`{"aprovado": false}`), comprovar transição para `situacao == "concluido"` com `pendencia == null`, zero escritas nos recursos sensíveis em `GET /admin/registro` e `nimbus-verificar --sem-sensiveis` saindo com código `0`.
  5. No cenário de falha esgotada em ramo base (com deadline curto em teste), comprovar `situacao == "falhou"` e `pendencia == null`.

## Questões em aberto

- Nenhuma no momento.

## Referências

- Desafio: `R01`, `R03`, `R04`, `R06`, `R07`, `G1`, `G2`, `G4`, `G5`
- Protótipo verificado no `google-adk==2.2.0`: [adr001_workflow_spike.py](./spikes/adr001_workflow_spike.py)
- Código base verificado: `dados/politica.json:1-22`, `nimbus/sistemas.py:71-106`, `nimbus/diretorio_mcp.py`
- Documentos relacionados: [ADR-002](./ADR-002-idempotencia-estrita-e-retentativa-quatro-sistemas.md) · [ADR-003](./ADR-003-persistencia-sqlite-dual-e-controle-atomico-pendencias.md) · [ADR-004](./ADR-004-trilha-auditoria-hibrida-e-resiliencia-modelo.md) · [AGENTS](../../AGENTS.md)
