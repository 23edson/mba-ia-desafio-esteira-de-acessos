# Esteira de Acessos da Nimbus

## 1. Resumo Executivo

A **Esteira de Acessos da Nimbus** é uma API HTTP em Python 3.12+ (`FastAPI` + `Uvicorn` em `http://localhost:8000`) construída com **Google ADK série 2 (`google-adk==2.2.0`)**, modelos **Gemini** ativos e persistência local em **SQLite** (`var/`). Ela transforma pedidos em linguagem natural enviados pelo RH (admissão ou desligamento) em provisionamento ou revogação exata nos quatro sistemas corporativos simulados da Nimbus (`email`, `github`, `chat` e `nuvem` em `http://localhost:8100`), consultando times, gestores, cargos, níveis e colaboradores exclusivamente pelo servidor MCP do diretório (`http://localhost:8765/mcp`).

A solução segue a filosofia central do desafio: **o modelo lê o pedido, a política decide o acesso e o código garante que ele aconteça uma vez só**. Fluxos incompletos ou com dados inexistentes geram perguntas de clarificação ao RH (`dado_faltante`) sem nenhuma escrita prematura; acessos previstos em `dados/politica.json` são calculados em código (`G1`) e aplicados em paralelo nos quatro sistemas (`G4`); itens marcados como sensíveis aguardam aprovação humana do gestor do time sobrevivendo a reinício da API (`G2`); falhas `503`/`504`/`lento` são absorvidas sem duplicar nenhum registro (`G3`); desligamentos revogam 100% dos acessos sem afetar terceiros (`G5`); e cada pedido mantém trilha de auditoria consultável após reinício (`R08`).

## 2. Problema e Oportunidade

No processo manual da Nimbus, admissões e desligamentos são lentos, sujeitos a erro humano e arriscados para a segurança. Uma automação ingênua baseada apenas em LLM criaria seis modos de falha concretos que este produto elimina por desenho:

| Modo de falha | Impacto | Como a esteira previne |
| --- | --- | --- |
| LLM escolhe ou inventa acessos (ou preenche `nivel` omitido) | Excesso ou falta de privilégios; concessão indevida de `deploy-producao` | Política determinística em código (`dados/politica.json`, `G1`, `ADR-001`) + conferência MCP + checagem textual explícita de `nivel` no texto do RH (`R01`, `ADR-004`). |
| Acessos sensíveis criados sem aprovação do gestor | Risco crítico de produção e infraestrutura | Pausa parcial em ramo irmão `RequestInput` mantendo `situacao = "aguardando_resposta"` e liberando acessos não sensíveis imediatamente (`G2`, `ADR-001`). |
| Falhas `503`, `504 grava_e_falha` e atrasos `lento` | Acessos faltantes ou entradas `efeito == "duplicado"` em `/admin/registro` | Protocolo idempotente por recurso em ponto único (`esteira/sistemas.py`, sem `RetryConfig` nos nós), `Idempotency-Key` no chat, `GET` obrigatório antes de `POST` na nuvem, timeout de leitura de `120s` e prazo de `180s` por operação (`G3`, `ADR-002`). |
| Provisionamento sequencial nos 4 sistemas | Escritas de `800 ms` enfileiradas, violando paralelismo | Fan-out em tuplas no grafo `Workflow` do ADK 2.2.0 com `JoinNode`, gerando intervalos `[inicio, fim]` sobrepostos (`G4`, `ADR-001`). |
| Desligamento incompleto ou que afeta terceiros | Ex-colaborador com acesso ativo ou colega afetado | Varredura de todos os blocos de `dados/politica.json` (`todos`, `por_time`, `por_nivel`, `sensiveis`) e revogação por `id` do próprio e-mail na nuvem sob retry persistente (`G5`, `ADR-002`). |
| Perda de estado/pendência/trilha em reinício da API ou resposta duplicada | Pedido travado, aprovação perdida ou execução repetida | Persistência dual em SQLite (`var/esteira.db` como fonte de verdade + `var/adk_sessions.db` para retomada do grafo), validação estrita `404 → 409 → 422 → UPDATE` atômico e índice único parcial (`R04`, `R08`, `ADR-003`). |

## 3. Público-Alvo

- **Analista de RH**: abre pedidos de admissão ou desligamento em texto livre (`POST /pedidos`) e responde perguntas de clarificação (`dado_faltante`) em `POST /pedidos/{pedido_id}/respostas`.
- **Gestor de Time**: aprova ou recusa (`{"aprovado": true|false}`) pendências `aprovacao` geradas para acessos sensíveis (`github: infraestrutura` e `nuvem: deploy-producao`) do próprio time.
- **Auditoria e Segurança**: consulta `GET /pedidos/{pedido_id}/trilha` e `var/diretorio-consultas.log` para explicar exatamente o que foi extraído, perguntado, decidido e executado nos quatro sistemas (inclusive após reinício).
- **Avaliador Automatizado / Corretor**: executa os 12 passos do Fluxo do Avaliador em clone limpo contra o contrato HTTP fixo em `http://localhost:8000`, `uv run nimbus-verificar`, `GET /admin/registro` e `GET /admin/estado`.

## 4. Objetivos

1. **Conformidade integral com a política (`G1`, `R02`, `R03`)**: `uv run nimbus-verificar` sai com código `0` ao final de todas as admissões (Passos 2, 4, 7 e 8) e `--sem-sensiveis` na recusa (Passo 6), com 100% do cálculo feito em código sobre `dados/politica.json` sem `import nimbus`.
2. **Controle humano resiliente para sensíveis (`G2`, `R04`)**: em `100%` dos perfis com acesso sensível, acessos não sensíveis existem imediatamente enquanto os sensíveis aguardam o gestor identificado via MCP; pendência sobrevive a reinício (`Ctrl+C`), recusa conclui sem erro e resposta repetida retorna HTTP `409`.
3. **Execução exatamente uma vez sob falha (`G3`, `R05`)**: zero entradas com `efeito == "duplicado"` em `GET /admin/registro` mesmo sob `503 indisponivel`, `504 grava_e_falha` (nos 4 sistemas) e atrasos `lento` `< 120s`, concluindo sem faltas.
4. **Paralelismo real nos quatro sistemas (`G4`, `R06`)**: chamadas a sistemas distintos em `GET /admin/registro` exibem intervalos `[inicio, fim]` sobrepostos tanto na admissão (Passo 2) quanto no desligamento.
5. **Desligamento completo sem efeito colateral e auditoria durável (`G5`, `R07`, `R08`)**: `nimbus-verificar --desligado` sai com código `0` mesmo sob falha (Passos 9 e 10) preservando acessos de terceiros intactos; `GET /pedidos/{id}/trilha` e `var/diretorio-consultas.log` permanecem completos após reinício (Passo 11).

## 5. Histórias de Usuário

### F00. Harness, Pin ADK 2.2.0, SQLite Completo e Guards Mecânicos
- **Como** sistema e equipe de entrega, **quero** um ambiente reprodutível (`uv sync`, `./scripts/up.sh`, `./scripts/down.sh`, `./scripts/gates.sh`), o esquema SQLite definitivo em `var/esteira.db` (`pedidos`, `pendencias`, `trilha`) e guards mecânicos (`scripts/check_guards.py`), **para** subir a solução em clone limpo e impedir mecanicamente violações das fronteiras do desafio e do processo SDD.

### F01. Motor Determinístico de Política e Clientes HTTP Idempotentes
- **Como** sistema, **quero** calcular o plano de acessos e derivar o e-mail corporativo exclusivamente em código a partir de `dados/politica.json` e executar operações nos quatro sistemas com idempotência estrita, timeout de leitura de `120s` e retentativa por prazo de `180s` por operação, **para** assegurar `G1`, `R02` e `G3` sob `503`, `504` e `lento`.

### F02. Cliente MCP do Diretório, Agente Extrator e Clarificação do RH
- **Como** Analista de RH, **quero** abrir pedidos em português livre e receber perguntas claras sempre que faltar um dado (ou quando um time/cargo/nível não existir no diretório ou o `nivel` não estiver no meu texto), **para** que o sistema nunca invente valores nem crie acessos antes da minha resposta válida.

### F03. Workflow ADK de Admissão Paralela, Falha Não Abortante e Rotas de Pedidos
- **Como** Analista de RH, **quero** que um pedido completo de admissão execute os quatro sistemas em paralelo (`JoinNode`), registre cada etapa e me devolva o envelope padronizado de 5 campos (`pedido_id`, `situacao`, `pendencia`, `pedido`, `acessos`), encerrando de forma consistente como `falhou` caso algum ramo esgote as retentativas sem abortar os irmãos.

### F04. Aprovação Humana Sensível (`RequestInput`), Restart e Controle `409`/`422`
- **Como** Gestor de Time, **quero** ver pendências `aprovacao` identificando meu nome e os acessos sensíveis pendentes enquanto os acessos não sensíveis já estão ativos para o novo colaborador, **para** poder aprovar ou recusar mesmo após reinício da API, sem risco de resposta duplicada (`409`) ou formato inválido (`422`) consumir minha pendência.

### F05. Desligamento Paralelo sem Sobra
- **Como** Analista de RH, **quero** solicitar o desligamento de um colaborador ativo em texto livre e ter 100% dos acessos dele revogados em paralelo nos quatro sistemas (inclusive sob indisponibilidade e falhas `503`/`504`), **para** eliminar acessos residuais sem tocar em nenhum acesso de outro colaborador.

### F06. Plugin ADK de Auditoria, Rota `/trilha` Consolidada e Bateria E2E (Passos 1–12)
- **Como** Auditor de Segurança e Avaliador, **quero** consultar `GET /pedidos/{pedido_id}/trilha` (inclusive após reinício da API) com o pedido estruturado, interações com RH e gestor, consultas MCP e cada chamada aos sistemas com resultado, **para** comprovar ponta a ponta os 12 passos e os 27 critérios de aceite do desafio.

## 6. Funcionalidades

### F00. Harness, Pin ADK 2.2.0, SQLite Completo e Guards Mecânicos
- **Provides**:
  - `pyproject.toml` com `google-adk==2.2.0` (versão exata `==2.X.Y`, `X >= 2`), `python-dotenv`, `pytest-asyncio`, `ruff`, script `esteira-api` e `module-name = ["nimbus", "esteira"]` (usado por F01, F02, F03, F04, F05, F06).
  - `esteira/config.py` (URLs, portas, `GEMINI_MODEL`, `NIMBUS_HTTP_READ_TIMEOUT_S=120`, `NIMBUS_RETRY_DEADLINE_S=180`, caminhos SQLite em `var/`), `esteira/modelos.py` (contratos Pydantic dos 5 campos e validação estrita `StrictBool`) e `esteira/db.py` (`var/esteira.db` com `WAL`, `busy_timeout=5000`, tabelas `pedidos`, `pendencias` com status `aberta | respondida | cancelada` e índice único parcial `ux_pendencias_aberta_por_pedido`, tabela `trilha` ordenada por `id ASC`, ordem `404 → 409 → 422 → UPDATE` atômico, fechamento transacional em `falhou` e reabertura de `dado_faltante`) (usados por F01, F02, F03, F04, F05, F06).
  - Skeleton FastAPI `esteira/api.py` com `GET /health` (`200 {"status": "ok"}`) e `GET /pedidos/{pedido_id}` / `GET /pedidos/{pedido_id}/trilha` (`404` quando inexistente) (usado por F03, F06).
  - Scripts `scripts/up.sh`, `scripts/down.sh`, `scripts/gates.sh`, `scripts/check_guards.py`, `scripts/e2e-evaluator-flow.sh` e `scripts/e2e/steps/00-health.sh` (usados por todas as waves).
- **Capabilities**:
  - Fiscalizar mecanicamente as fronteiras de `ADR-005`: (1) `git diff 9acdff9` + `git status --porcelain` vazios em `dados/`, `nimbus/`, `testes/`; (2) análise AST em `.py` de `esteira/`, `tests/` e `scripts/` barrando `import`/`from`/`importlib.import_module`/`__import__` de `nimbus` e leitura literal de `diretorio.json` (fixtures de teste geradas em `tmp_path`); (3) regex `^google-adk==2\.(\d+)\.(\d+)$` com `X >= 2` em `pyproject.toml`, `.env` fora do Git e scan de chaves em **todo** `git ls-files` exigindo formato completo (ex.: `AIza[0-9A-Za-z_-]{35}`, conferindo se o prefixo real da chave usada difere), aceitando placeholders conhecidos (`sua_chave`, `your_api_key`, `<...>`, vazio, `placeholder`, `example`) e montando chaves falsas de teste por concatenação; (4) relatórios `docs/*/evals/eval-*.md` imutáveis (1 commit, sem modificação não commitada, SHA alcançável via merge commit, cabeçalhos e blocos `**Evidence**` do template `docs/_templates/eval-report.md`).
  - Persistência autoritativa em `var/esteira.db` (`ADR-003`), sem transações abertas durante `await`.
- **Experience**:
  - `./scripts/up.sh` executa `uv sync`, sobe `nimbus-sistemas` (`:8100`), `nimbus-diretorio` (`:8765/mcp`) e `esteira-api` (`:${API_PORT:-8000}`) e confirma health-check; `./scripts/down.sh` encerra de forma limpa via PIDs em `var/run/`.
- **Error Handling**:
  - Tentativa de inserir segunda pendência `aberta` no mesmo `pedido_id` falha no índice único parcial do SQLite.
  - Resposta `{"texto": "..."}` ou `{"aprovado": "false"}` / `{"aprovado": "yes"}` em pendência `aprovacao` retorna `422` sem consumir a pendência; `pedido_id` inexistente retorna `404`; `pendencia_id` repetida ou cancelada retorna `409`.
  - Arquivo novo não rastreado em `dados/`, `nimbus/` ou `testes/` faz `scripts/check_guards.py` sair com código `≠ 0`.
  - Chave falsa completa (montada por concatenação em `tests/`) em qualquer arquivo rastreado faz `scripts/check_guards.py` sair com código `≠ 0`, enquanto placeholders documentais (`GOOGLE_API_KEY=sua_chave`) passam sem falso positivo.

### F01. Motor Determinístico de Política e Clientes HTTP Idempotentes
- **Consumes**:
  - `F00: esteira/config.py, esteira/modelos.py, esteira/db.py (registro de trilha)`
- **Provides**:
  - `esteira/politica.py`: `gerar_email(nome_completo)`, `carregar_politica()`, `calcular_plano_acessos(time, nivel) -> PlanoAcessos` (separando `nao_sensiveis` e `sensiveis` de `dados/politica.json`) e `listar_universo_revogacao()` (união de todos os times GitHub e canais de chat de todos os blocos de `dados/politica.json`: `todos`, `por_time`, `por_nivel` e `sensiveis`) (usado por F02, F03, F05).
  - `esteira/sistemas.py`: cliente `httpx.AsyncClient` com `read=NIMBUS_HTTP_READ_TIMEOUT_S` (`120s`), prazo por operação `NIMBUS_RETRY_DEADLINE_S` (`180s`), sem `RetryConfig` nos `@node`, métodos idempotentes de provisionamento e revogação nos 4 sistemas (`email`, `github`, `chat`, `nuvem`) e gravação única da etapa `chamada_sistema` na tabela `trilha` (usado por F03, F04, F05).
- **Capabilities**:
  - `R02`: `<primeiro_nome>.<ultimo_sobrenome>@nimbus.dev`, minúsculas, ASCII sem acentos (`NFKD`).
  - `R03` / `G1`: soma determinística `todos` + `por_time[time]` + `por_nivel[nivel]` de `dados/politica.json`; separação de `sensiveis` (`github: infraestrutura`, `nuvem: deploy-producao`).
  - `R05` / `G3` (`ADR-002`): E-mail (`POST 201|409`, `DELETE 204|404`); GitHub (`PUT 200`, `GET` prévio antes de `DELETE 204`); Chat (`Idempotency-Key: "{pedido_id}:chat:{canal}:{email}"` em `POST 201|200`, `GET` prévio antes de `DELETE 204`); Nuvem (`GET /nuvem/papeis?email=...` obrigatório antes de todo `POST`, omitindo se já atribuído; se o `GET` falhar, repete **o `GET`** e nunca faz `POST` sem leitura bem-sucedida; no desligamento, remove cada `id` com `DELETE 204|404`).
  - Retentativa exclusivamente em `esteira/sistemas.py` em `503`, `504`, `429` e erros de transporte com backoff exponencial + jitter (`0.25s..2.5s`) dentro do prazo **por operação/recurso**. Outros `4xx` falham imediatamente. `NIMBUS_HTTP_READ_TIMEOUT_S=120` cobre atrasos totais `< 120s`.
- **Experience**:
  - Cada tentativa HTTP (sucesso ou erro) gera exatamente uma entrada `chamada_sistema` na tabela `trilha` contendo sistema, operação, alvo, status HTTP, tentativa e efeito/erro, devolvendo resultado estruturado (`ok: bool`) para o grafo sem lançar exceções não tratadas em falhas terminais.
- **Error Handling**:
  - `504 grava_e_falha` em qualquer um dos 4 sistemas (incluindo `chat` preservando `Idempotency-Key` e `nuvem` conferida por `GET` prévio): conclui com zero `efeito == "duplicado"`.
  - `ReadTimeout` ambíguo em `POST /nuvem/papeis` (`>= 120s`): **não** repete o `POST`, registra timeout ambíguo na trilha e retorna `ok: false`.
  - Erro `400`/`422` (não retentável): falha imediatamente na 1ª tentativa sem retentar.
  - Esgotamento de `NIMBUS_RETRY_DEADLINE_S` (testado com deadline curto): retorna `ok: false` sem lançar exceção.

### F02. Cliente MCP do Diretório, Agente Extrator e Clarificação do RH
- **Consumes**:
  - `F00: esteira/config.py, esteira/modelos.py, esteira/db.py, var/diretorio-consultas.log`
  - `F01: esteira/politica.py (gerar_email)`
- **Provides**:
  - `esteira/diretorio.py`: factory de `McpToolset` (Streamable HTTP em `:8765/mcp`), cliente MCP para guarda determinística (`listar_times`, `consultar_time`, `listar_cargos`, `consultar_colaborador`) gravando `mcp_validacao_codigo` na trilha, e validação textual explícita de `nivel` no texto do RH (`jr`/`júnior`/`junior`, `pl`/`plena`/`pleno`, `sr`/`sênior`/`senior`) (usado por F03, F04, F05, F06).
  - `esteira/plugins.py` (parte inicial): `ModelRetryPlugin` (máximo de 2 retentativas / 3 tentativas totais; no `429` por minuto aguarda o atraso indicado pela API e retenta; no `429` de cota diária esgotada ou `400`/`401`/`403` falha na hora com zero retry) + `AuditPlugin` mínimo capturando `mcp_tool_agente` (expandido/consolidado em `F06`) (usado por F03, F06).
  - `esteira/agente.py`: `Agent` ADK (`output_schema=ExtracaoPedido`, `McpToolset`, `GEMINI_MODEL`) + acumulador multi-turno `dado_faltante` (usado por F03).
- **Capabilities**:
  - `R01` (`ADR-001`, `ADR-004`): extrai `tipo` (`admissao` | `desligamento`), `pessoa` e, na admissão, `time`, `cargo` e `nivel`. Confere existência de `time`/`cargo`/`nivel` (admissão) e de colaborador ativo (desligamento, usando `gerar_email` de `F01`) via servidor MCP — jamais lendo `dados/diretorio.json`.
  - Grounding textual de `nivel`: usa correspondência de **palavra inteira** (`\b`) ignorando tratamentos honoríficos como `"Sr."` / `"Sr"` / `"Sra."` antes de nome próprio (evitando que `"Admissão do Sr. Rodrigo"` case `senior`). Se nenhuma menção válida de `nivel` restar no conjunto das mensagens do RH (texto inicial + respostas `dado_faltante`), trata o campo como ausente mesmo que o modelo tenha retornado valor válido no MCP.
  - Pré-requisito inicial de `F02`: gate precoce testando `google-adk==2.2.0` + `output_schema` + `McpToolset` com o modelo candidato (`gemini-3.8-flash` / `gemini-4-hydrogen`, medindo latência e avaliando `low` no Hydrogen) usando `GOOGLE_API_KEY`.
- **Experience**:
  - Pedido completo extrai objeto estruturado e libera entrada no `Workflow`; pedido incompleto ou com valor inválido (ex.: `"Jurídico"`) persiste pendência `dado_faltante` e mantém `situacao = "aguardando_resposta"` com zero escrita nos 4 sistemas.
  - `pedido_id` é gerado antes da primeira chamada ao `Agent` e propagado via `ContextVar` para `AuditPlugin` e `ModelRetryPlugin`.
- **Error Handling**:
  - Resposta vazia ou malformada após tool call MCP: `ModelRetryPlugin` realiza até 2 retentativas (3 chamadas totais) com nudge e registra `modelo_retry`.
  - `429` por minuto (RPM/TPM com `RetryInfo` / `retry-after`): aguarda o intervalo indicado pela API e tenta novamente (respeitando o teto de 2 retentativas e registrando `modelo_retry`).
  - `429` de cota diária esgotada (`PerDay` / daily quota) ou `400`/`401`/`403`: falha imediata sem retentativa (`modelo_erro`).
  - Falha permanente do modelo em `POST /pedidos`: grava `pedido_falhou`, persiste `situacao = "falhou"` e `pendencia = null`.
  - Falha permanente do modelo em `POST /pedidos/{id}/respostas` (`dado_faltante`): reabre a pendência (`status = 'aberta'`), grava `pendencia_reaberta` e responde HTTP `503`.

### F03. Workflow ADK de Admissão Paralela, Falha Não Abortante e Rotas de Pedidos
- **Consumes**:
  - `F00: esteira/config.py, esteira/modelos.py, esteira/db.py, esteira/api.py (skeleton)`
  - `F01: esteira/politica.py, esteira/sistemas.py`
  - `F02: esteira/agente.py, esteira/diretorio.py, esteira/plugins.py`
- **Provides**:
  - `esteira/workflow.py`: grafo `Workflow` ADK 2.2.0 com `SqliteSessionService` (`var/adk_sessions.db`), nó `calcular_plano_acessos`, rota `admissao_sem_sensiveis` (`(prov_email, prov_github, prov_chat, prov_nuvem)` → `JoinNode("join_admissao")` → `concluir_pedido`), pontos de conexão limpos para `admissao_com_sensiveis` (`F04`) e `desligamento` (`F05`), e teste antecipado de pausa parcial/restart no grafo real (usado por F04, F05, F06).
  - Stubs de interface em `esteira/aprovacao.py` (usado por F04) e `esteira/desligamento.py` (usado por F05) para destravar a Wave 4 paralela sem conflito de arquivos.
  - `esteira/api.py` completo: `POST /pedidos` (`201`), `POST /pedidos/{pedido_id}/respostas` (`200` | `409` | `404` | `422` | `503`), `GET /pedidos/{pedido_id}` (`200` | `404`) sempre devolvendo o objeto de 5 campos (`pedido_id`, `situacao`, `pendencia`, `pedido`, `acessos`) (usado por F04, F05, F06).
- **Capabilities**:
  - `R03` / `G1`, `R05` / `G3`, `R06` / `G4`, `R08`: os 4 sistemas rodam em ramos paralelos nativos (`Workflow` + `JoinNode`) sem `RetryConfig` nos `@node`; todos os ramos capturam erros terminais devolvendo `{"ok": false, ...}` (sem cancelar irmãos em voo).
  - `POST /pedidos` gera `pedido_id` antes do intake MCP, grava `pedido_recebido` e devolve `201` somente quando o pedido conclui (`concluido`), falha (`falhou`) ou pausa esperando resposta humana (`aguardando_resposta`).
- **Experience**:
  - Passo 2 (`Carla Mendes`, `risco`, `engenheiro-de-software`, `pleno`) conclui sem pendência com intervalos sobrepostos em `GET /admin/registro` e `nimbus-verificar` exit `0`.
  - Passos 3 e 4 (`Rodrigo Salles` sem time → `"Jurídico"` → `"Dados"`) percorrem `dado_faltante` até concluir sem criar nada antes da resposta válida.
  - Passo 8 (`Renata Duarte`, `pagamentos`, `analista-de-produto`, `junior`) conclui sob `chat: indisponivel (3)` e `nuvem: grava_e_falha (1)` sem nenhum `efeito == "duplicado"`.
- **Error Handling**:
  - Ramo base retorna `ok: false` após esgotar prazo ou erro não retentável: irmãos terminam e registram na trilha, `JoinNode` dispara, `pedidos.situacao = 'falhou'`, `pendencia = null` e nenhuma linha em `pendencias` fica `aberta` (`cancelada`).
  - `GET /pedidos/{id}` para ID inexistente retorna `404`.
  - `POST /pedidos/{id}/respostas` respeita rigorosamente a ordem `404 → 409 → 422 → UPDATE` atômico (`ADR-003`).
  - Reinício da API com `dado_faltante` aberta preserva a pendência em `var/esteira.db` e conclui normalmente ao responder.

### F04. Aprovação Humana Sensível (`RequestInput`), Restart e Controle `409`/`422`
- **Consumes**:
  - `F03: esteira/workflow.py, esteira/api.py, esteira/aprovacao.py (stub), esteira/db.py, esteira/politica.py, esteira/sistemas.py, esteira/diretorio.py`
- **Provides**:
  - Implementação completa de `esteira/aprovacao.py` (rota `admissao_com_sensiveis` no grafo: 5 ramos irmãos `(prov_email, prov_github_ns, prov_chat, prov_nuvem_ns, aguardar_aprovacao_gestor)` → `join_base` → `registrar_base_parcial`, retomada via `FunctionResponse(name="adk_request_input")`, `decidir_pos_gestor`, fan-out sensível `(prov_github_sensivel, prov_nuvem_sensivel)` → `join_sensiveis` → `desfecho_gestor` (onde `recusado` também converge), e **único** `JoinNode("join_final")` entre `(registrar_base_parcial, desfecho_gestor)` → `concluir_pedido`) (usado por F06).
- **Capabilities**:
  - `R04` / `G2` (`ADR-001`, `ADR-003`): identifica o gestor do time via MCP (`consultar_time`) na pendência `aprovacao` junto à lista de acessos sensíveis (`github: infraestrutura`, `nuvem: deploy-producao`); cria acessos não sensíveis imediatamente mantendo `situacao = "aguardando_resposta"`; sobrevive a `Ctrl+C` + restart; aprovação cria apenas os sensíveis (zero novas escritas base em `GET /admin/registro` após `seq_antes_restart`); recusa conclui sem erro e sem os sensíveis (`--sem-sensiveis` exit `0`); resposta repetida retorna HTTP `409`.
- **Experience**:
  - Passos 5 e 6 (`Beatriz Nunes`, `plataforma`, `engenheiro-de-software`, `senior`): pendência aponta `Sofia Arantes`, não sensíveis já ativos; `{"aprovado": false}` conclui e `nimbus-verificar --sem-sensiveis` sai `0`.
  - Passo 7 (`Tiago Prado`): reinício da API no meio da espera, `GET /pedidos/{id}` ainda exibe a pendência, `{"aprovado": true}` cria os sensíveis sem repetir os base, `nimbus-verificar` sai `0` e segundo `POST` retorna `409`.
- **Error Handling**:
  - Falha em ramo base durante Turno 1 (`ok: false` em `registrar_base_parcial`): ignora eventual `adk_request_input` residual na sessão ADK (`interrupt_residual_sessao=True`), fecha/não abre pendência em `var/esteira.db`, grava `situacao = "falhou"` e `pendencia = null`.
  - Payload `{"texto": "..."}`, `{"aprovado": "false"}` ou `{"aprovado": "yes"}` em `aprovacao`: retorna `422` sem consumir a pendência.
  - Falha na retomada do `Workflow` após consumir pendência `aprovacao`: marca `situacao = "falhou"`, `pendencia = null` e registra erro na trilha (nunca fica preso em `aguardando_resposta`).
  - Falha em ramo sensível pós-aprovação: devolve `ok: false`, passa por `join_sensiveis → desfecho_gestor → join_final → concluir_pedido` gravando `situacao = "falhou"`.

### F05. Desligamento Paralelo sem Sobra
- **Consumes**:
  - `F03: esteira/workflow.py, esteira/api.py, esteira/desligamento.py (stub), esteira/db.py, esteira/politica.py, esteira/sistemas.py, esteira/diretorio.py`
- **Provides**:
  - Implementação completa de `esteira/desligamento.py` (rota `desligamento`: 4 ramos paralelos `(revogar_email, revogar_github, revogar_chat, revogar_nuvem)` → `JoinNode("join_desligamento")` → `concluir_pedido`, sem aprovação do gestor) (usado por F06).
- **Capabilities**:
  - `R05` / `G3`, `R06` / `G4`, `R07` / `G5` (`ADR-001`, `ADR-002`): varre todos os times GitHub e canais de chat de **todos os blocos** de `dados/politica.json` (`todos`, `por_time`, `por_nivel`, `sensiveis`), não apenas do time atual da pessoa; na nuvem, lista `GET /nuvem/papeis?email={email}` e remove somente os `id` daquela pessoa (`DELETE 204|404`); insiste sob `503`/`504` dentro do prazo por operação de `180s` até remover 100% dos acessos sem afetar terceiros.
- **Experience**:
  - Passo 9 (`Marcos Vieira`): conclui sem pendência, `nimbus-verificar --pessoa marcos.vieira@nimbus.dev --desligado` sai `0` e acessos de `Priscila Alencar` permanecem intactos.
  - Passo 10 (`Priscila Alencar` com `email: indisponivel (2)`): insiste até concluir e `nimbus-verificar --desligado` sai `0`.
- **Error Handling**:
  - `503` ou `504` em `DELETE` nos quatro sistemas: repete de forma idempotente (`404` em e-mail/nuvem e `204` em GitHub/chat tratados como sucesso).
  - Ramo de revogação esgota o prazo (`ok: false`): irmãos concluem e gravam tudo na trilha, `join_desligamento` dispara e `concluir_pedido` define `situacao = "falhou"`.
  - Pessoa não encontrada no diretório MCP durante desligamento: abre pendência `dado_faltante` ao RH sem revogar nada (`R01`).

### F06. Plugin ADK de Auditoria, Rota `/trilha` Consolidada e Bateria E2E (Passos 1–12)
- **Consumes**:
  - `F02: esteira/plugins.py, esteira/diretorio.py`
  - `F03: esteira/workflow.py, esteira/api.py`
  - `F04: esteira/aprovacao.py`
  - `F05: esteira/desligamento.py`
- **Provides**:
  - `AuditPlugin(BasePlugin)` consolidado em `esteira/plugins.py` + `GET /pedidos/{pedido_id}/trilha` (`200` | `404`) garantindo a matriz de dono único por etapa (`ADR-004`) e ordenação `id ASC` (`ADR-003`).
  - `scripts/e2e/steps/60-fluxo-avaliador.sh` automatizando os Passos 1 a 12 do Fluxo do Avaliador + validação de `var/diretorio-consultas.log` e do valor final de `GEMINI_MODEL` em `.env.example`.
- **Capabilities**:
  - `R08`: cada item devolvido por `GET /pedidos/{pedido_id}/trilha` contém `horario`, `etapa` e `detalhe`, cobrindo `pedido_recebido`, `mcp_tool_agente`, `mcp_validacao_codigo`, `modelo_retry`/`modelo_erro` (quando ocorrer), `pedido_extraido`, `pendencia_rh_aberta`/`resposta_rh_recebida`/`pendencia_reaberta`, `acessos_calculados`, `chamada_sistema` (com status e resultado de cada tentativa), `pendencia_aprovacao_aberta`, `decisao_gestor` e `pedido_concluido`/`pedido_falhou`.
  - Preserva 100% da trilha após reinício da API (Passo 11) sem entradas duplicadas entre plugin, guarda MCP e cliente HTTP.
- **Experience**:
  - Passo 11: consulta `GET /pedidos/{id}/trilha` do pedido do Tiago pós-restart e confere pedido estruturado, decisão do gestor e chamadas aos sistemas; confere `var/diretorio-consultas.log` com consultas MCP.
  - Passo 12: executa `./scripts/gates.sh` confirmando ADK fixado, `dados/`/`nimbus/`/`testes/` intactos, zero `import nimbus`, zero segredos e diretório exclusivamente via MCP.
- **Error Handling**:
  - `GET /pedidos/{id}/trilha` para `pedido_id` inexistente retorna `404`.
  - Escritas paralelas simultâneas dos 4 ramos na tabela `trilha` não sofrem `database is locked` nem inversão de ordem (`busy_timeout=5000`, `id ASC`).
  - Ausência de `pedido_id` em evento `mcp_tool_agente` é impedida pela geração prévia do ID antes de chamar o `Agent`.

## 7. Fora de Escopo

Conforme o enunciado oficial (`descricao.md`), não fazem parte desta entrega:
- Interface gráfica/visual (a entrega é exclusivamente a API HTTP).
- Autenticação ou autorização (quem chama a API é o RH, e a resposta do gestor chega pela mesma rota).
- Mudança de time, cargo ou nível de quem já está ativo na empresa.
- Readmissão de colaborador já desligado ou admissão de quem já está ativo no diretório.
- Reinício da API no meio da execução de escritas nos sistemas (o reinício é testado enquanto o pedido aguarda resposta humana — `dado_faltante` ou `aprovacao`).
- Envio real de notificações (e-mail/Slack) para RH ou gestores.
- Processamento concorrente de dois pedidos ao mesmo tempo (o avaliador abre um pedido por vez).
- Tom ou redação exata das mensagens textuais, fora os pontos funcionais exigidos no Fluxo do Avaliador.
- Deploy em nuvem ou infraestrutura externa (Docker/PostgreSQL).
- Qualquer modificação em `dados/`, `nimbus/` ou `testes/` dentro do repositório, ou qualquer `import nimbus` fora de `nimbus/` e `testes/`.

## 8. Grafo de Dependências

### Parte 1: Tabela de Dependências (Ordem Topológica)

| # | Feature | Prioridade | Dependencies |
| --- | --- | --- | --- |
| 1 | `F00` — Harness, Pin ADK 2.2.0, SQLite Completo e Guards Mecânicos | 1 | `None` |
| 2 | `F01` — Motor Determinístico de Política e Clientes HTTP Idempotentes | 1 | `F00` |
| 3 | `F02` — Cliente MCP do Diretório, Agente Extrator e Clarificação do RH | 1 | `F00`, `F01` |
| 4 | `F03` — Workflow ADK de Admissão Paralela, Falha Não Abortante e Rotas de Pedidos | 1 | `F00`, `F01`, `F02` |
| 5 | `F04` — Aprovação Humana Sensível (`RequestInput`), Restart e Controle `409`/`422` | 1 | `F03` |
| 6 | `F05` — Desligamento Paralelo sem Sobra | 1 | `F03` |
| 7 | `F06` — Plugin ADK de Auditoria, Rota `/trilha` Consolidada e Bateria E2E (Passos 1–12) | 1 | `F02`, `F03`, `F04`, `F05` |

### Parte 2: Features de Fundação

- `F00` — Harness, Pin `google-adk==2.2.0`, SQLite Completo (`var/esteira.db`), Skeleton FastAPI e Guards Mecânicos (`scripts/check_guards.py`).

### Parte 3: Waves de Execução

- **Wave 0 (Fundação):** `F00`
- **Wave 1:** `F01`
- **Wave 2:** `F02`
- **Wave 3:** `F03`
- **Wave 4 (Paralela — 2 worktrees sem conflito de arquivos):** `F04` (`esteira/aprovacao.py`) ∥ `F05` (`esteira/desligamento.py`)
- **Wave 5 (Fechamento):** `F06`

### Parte 4: Níveis de Prioridade

- `1 = Essencial` (bloqueante para os 12 passos e os 27 critérios de aceite do desafio)
- `2 = Importante`
- `3 = Desejável`

### Parte 5: Diagrama Mermaid (1:1 com a Tabela)

```mermaid
graph TD
    F00["F00: Harness, SQLite e Guards"] --> F01["F01: Politica e Clientes HTTP"]
    F00 --> F02["F02: MCP, Agente e Clarificacao RH"]
    F00 --> F03["F03: Workflow Paralelo e API"]
    F01 --> F02
    F01 --> F03["F03: Workflow Paralelo e API"]
    F02 --> F03
    F03 --> F04["F04: Aprovacao Sensivel (Wave 4A)"]
    F03 --> F05["F05: Desligamento (Wave 4B)"]
    F02 --> F06["F06: AuditPlugin, /trilha e E2E"]
    F03 --> F06
    F04 --> F06
    F05 --> F06
```

## 9. Critérios de Aceite

Cobertura completa de **`R01`–`R08`**, **`G1`–`G5`**, **12 passos do Fluxo do Avaliador** e **todos os 27 critérios de aceite oficiais** de `descricao.md`.

### F00. Harness, Pin ADK 2.2.0, SQLite Completo e Guards Mecânicos
- [ ] `uv sync` instala o projeto sem erro com versão exata `==2.X.Y` (`X >= 2`) de `google-adk` fixada em `pyproject.toml` (recusando curinga `2.*` ou faixa `>=`) *(CA 1; Passos 1 e 12)*.
- [ ] `./scripts/up.sh` sobe a API em `http://localhost:8000` junto com `nimbus-sistemas` (`:8100`) e `nimbus-diretorio` (`:8765/mcp`), e `./scripts/down.sh` encerra de forma limpa e repetível (a validação oficial de subir tudo apenas pelos comandos escritos no `README.md` é fechada em `F06`) *(Passo 1)*.
- [ ] `scripts/check_guards.py` falha se houver modificação **ou arquivo novo não rastreado** em `dados/`, `nimbus/` ou `testes/` (`git diff 9acdff9` + `git status --porcelain`) *(CA 3; Passo 12; `ADR-005`)*.
- [ ] `scripts/check_guards.py` falha se `.env` estiver rastreado, se qualquer arquivo em `git ls-files` contiver chave no formato completo (ex.: `AIza[0-9A-Za-z_-]{35}`, com chaves falsas de teste montadas por concatenação e placeholders conhecidos como `sua_chave` permitidos), se qualquer `.py` em `esteira/`, `tests/` ou `scripts/` importar `nimbus` (via AST) ou ler `diretorio.json` diretamente, ou se relatório `eval-*.md` tiver alteração não commitada, mais de 1 commit, SHA ausente ou bloco `**Evidence**` vazio *(CA 4, CA 9, CA 11; Passo 12; `ADR-005`)*.
- [ ] `esteira/db.py` impõe índice único parcial `ux_pendencias_aberta_por_pedido`, `PRAGMA busy_timeout = 5000`, `WAL`, ordem fixa `404 → 409 → 422` (`StrictBool` em `aprovado`) `→ UPDATE` atômico e ordenação de `trilha` por `id ASC` *(`R04`, `R08`, `ADR-003`)*.

### F01. Motor Determinístico de Política e Clientes HTTP Idempotentes
- [ ] `calcular_plano_acessos` calcula acessos exclusivamente em código somando `todos` + `por_time[time]` + `por_nivel[nivel]` de `dados/politica.json`, sem importar `nimbus`, e `gerar_email` produz `<primeiro>.<ultimo>@nimbus.dev` minúsculo sem acentos *(CA 11; `R02`, `R03`, `G1`; Passo 12)*.
- [ ] `listar_universo_revogacao` retorna a união dos times GitHub e canais de chat de **todos** os blocos de `dados/politica.json` (`todos`, `por_time`, `por_nivel`, `sensiveis`), não apenas do time atual da pessoa *(`R07`, `G5`, `ADR-002`)*.
- [ ] Sob `503 indisponivel`, `504 grava_e_falha` (testado nos **4 sistemas**, confirmando preservação da `Idempotency-Key` no `chat` e `GET` prévio na `nuvem`) e `DELETE` com `503`/`504`, `esteira/sistemas.py` conclui com **zero** entradas `efeito == "duplicado"` em `GET /admin/registro` *(CA 17, CA 18, CA 19; `R05`, `G3`; Passo 8)*.
- [ ] Sob atraso `lento` menor que `NIMBUS_HTTP_READ_TIMEOUT_S` (`120s`), a requisição não sofre `ReadTimeout` prematuro; em `ReadTimeout` simulado no `POST /nuvem/papeis`, **não** é enviado segundo `POST` (`ok: false`); falha no `GET` da Nuvem repete apenas o `GET` (zero `POST` sem `GET` OK); erro `400`/`422` falha imediatamente sem retry; esgotamento de `NIMBUS_RETRY_DEADLINE_S` por operação devolve `ok: false` sem lançar exceção *(`R05`, `G3`, `ADR-002`)*.

### F02. Cliente MCP do Diretório, Agente Extrator e Clarificação do RH
- [ ] Gate precoce de compatibilidade `google-adk==2.2.0` + `output_schema` + `McpToolset` com o modelo candidato (`gemini-3.8-flash` / `gemini-4-hydrogen`, medindo latência e avaliando `low` no Hydrogen) executado com `GOOGLE_API_KEY` real *(`ADR-004`)*.
- [ ] Pedido completo vira pedido estruturado válido via MCP e conclui sem pendência; pedido sem time (ou com `nivel` omitido onde o modelo alucina `pleno`) gera pendência `dado_faltante` e cria **zero** acessos antes da resposta *(CA 5, CA 6; `R01`; Passos 2 e 3)*.
- [ ] Time/cargo/nível inexistente no diretório (ex.: `"Jurídico"`) gera nova pergunta `dado_faltante` em vez de chute e cria zero acessos *(CA 7; `R01`; Passo 4)*.
- [ ] Variações textuais de nível (`"sr"`, `"sênior"`, `"jr"`, `"plena"`) em **palavra inteira** são aceitas quando válidas no MCP, mas `"Admissão do Sr. Rodrigo Salles"` (sem nível explícito, mesmo se o stub do LLM retornar `senior`) **ignora o tratamento `"Sr."`** e gera pendência `dado_faltante`; toda consulta MCP aparece em `var/diretorio-consultas.log` sem leitura direta de `dados/diretorio.json` *(CA 8, CA 9; `R01`; Passos 11 e 12)*.
- [ ] `ModelRetryPlugin` faz no máximo 2 retentativas (3 chamadas totais) em resposta vazia pós-tool e no `429` por minuto (aguardando o atraso indicado pela API), e **zero** retentativas em `429` de cota diária esgotada / `400`; falha definitiva em `POST /pedidos` devolve `situacao = "falhou"` e em `POST /respostas` (`dado_faltante`) reabre a pendência (`status = 'aberta'`) e responde HTTP `503` *(`R01`, `R08`, `ADR-003`, `ADR-004`)*.

### F03. Workflow ADK de Admissão Paralela, Falha Não Abortante e Rotas de Pedidos
- [ ] `POST /pedidos` (`201`), `POST /pedidos/{id}/respostas` (`200` | `409` | `404` | `422` | `503`) e `GET /pedidos/{id}` (`200` | `404`) retornam sempre o envelope exato de 5 campos (`pedido_id`, `situacao`, `pendencia`, `pedido`, `acessos`) *(CA 26; `R08`; Passos 2 a 11)*.
- [ ] Na admissão da Carla Mendes (`risco`, `engenheiro-de-software`, `pleno`), `uv run nimbus-verificar` sai com código `0` e `GET /admin/registro` mostra intervalos `[inicio, fim]` **sobrepostos** entre sistemas diferentes *(CA 10, CA 20; `R03`/`G1`, `R06`/`G4`; Passo 2)*.
- [ ] No fluxo do Rodrigo Salles (sem time → `"Jurídico"` → `"Dados"`), `uv run nimbus-verificar --pessoa rodrigo.salles@nimbus.dev --time dados --cargo analista-de-produto --nivel pleno` sai com código `0` *(CA 6, CA 7, CA 10; `R01`, `G1`; Passos 3 e 4)*.
- [ ] Na admissão da Renata Duarte sob `chat: indisponivel (3)` e `nuvem: grava_e_falha (1)`, o pedido conclui, `nimbus-verificar` sai com código `0`, `GET /admin/estado` mostra 1 registro por canal e 1 atribuição por papel, e **zero** chamadas em `GET /admin/registro` têm `efeito == "duplicado"` *(CA 10, CA 17, CA 18, CA 19; `R05`/`G3`; Passo 8)*.
- [ ] Em falha terminal de ramo base (`ok: false`), os ramos irmãos concluem e gravam na trilha, o `JoinNode` dispara, `situacao == "falhou"`, `pendencia == null` e nenhuma linha em `pendencias` fica `aberta` (`status = 'cancelada'`); reinício da API com `dado_faltante` aberta preserva a pendência e conclui ao responder *(`ADR-002`, `ADR-003`)*.
- [ ] Teste antecipado do grafo `Workflow` em `esteira/workflow.py` comprova pausa parcial (`RequestInput`) + reinício do `Runner`/`SqliteSessionService` com aprovação (`aprovado=True`, zero reexecução dos nós base), recusa (`aprovado=False`, convergência em `desfecho_gestor` e `join_final` único sem nó órfão) e erro em ramo paralelo (`ok: false`) sem cancelar tarefas irmãs *(`ADR-001`, `ADR-002`)*.

### F04. Aprovação Humana Sensível (`RequestInput`), Restart e Controle `409`/`422`
- [ ] Na admissão da Beatriz Nunes (`plataforma`, `engenheiro-de-software`, `senior`), `situacao == "aguardando_resposta"`, `pendencia.tipo == "aprovacao"` identifica `Sofia Arantes` como gestora e os acessos sensíveis, os não sensíveis já existem e `github: infraestrutura` / `nuvem: deploy-producao` ainda não existem *(CA 12, CA 13; `R04`/`G2`; Passo 5)*.
- [ ] Responder `{"aprovado": false}` conclui o pedido (`situacao == "concluido"`, `pendencia == null`), sem executar ramos sensíveis, e `nimbus-verificar --sem-sensiveis` sai com código `0` *(CA 14; `R04`/`G2`; Passo 6)*.
- [ ] No pedido do Tiago Prado, após `Ctrl+C` e reinício da API, `GET /pedidos/{id}` ainda exibe a pendência; responder `{"aprovado": true}` cria apenas os sensíveis (**zero novas escritas base** em `GET /admin/registro` com `seq > seq_antes_restart`) e `nimbus-verificar` sem flag sai com código `0` *(CA 10, CA 15; `R04`/`G2`; Passo 7)*.
- [ ] Responder novamente a mesma `pendencia_id` retorna HTTP `409` sem novas entradas em `GET /admin/registro`; enviar `{"texto": "..."}`, `{"aprovado": "false"}` ou `{"aprovado": "yes"}` retorna HTTP `422` mantendo `status = 'aberta'` *(CA 16; `R04`/`G2`, `ADR-003`; Passo 7)*.
- [ ] Falha em ramo base no Turno 1 (`ok: false`) ignora interrupt residual da sessão ADK e grava `situacao = "falhou"` sem pendência aberta em `var/esteira.db`; falha pós-consumo de `aprovacao` grava `situacao = "falhou"` sem deixar o pedido preso em `aguardando_resposta` *(`ADR-001`, `ADR-002`, `ADR-003`)*.

### F05. Desligamento Paralelo sem Sobra
- [ ] Desligamento de Marcos Vieira revoga em paralelo nos 4 sistemas (com intervalos sobrepostos), `nimbus-verificar --pessoa marcos.vieira@nimbus.dev --desligado` sai com código `0` e os acessos de Priscila Alencar permanecem intactos *(CA 21, CA 22; `R06`/`G4`, `R07`/`G5`; Passo 9)*.
- [ ] Com `email: indisponivel (2)`, desligamento de Priscila Alencar insiste até concluir e `nimbus-verificar --desligado` sai com código `0` sem sobra *(CA 23; `R05`/`G3`, `R07`/`G5`; Passo 10)*.
- [ ] Desligamento de colaborador inexistente no diretório MCP abre pendência `dado_faltante` sem revogar nada; falha terminal em ramo de revogação (`ok: false`) conclui irmãos, grava trilha e encerra com `situacao = "falhou"` *(`R01`, `R07`, `ADR-002`)*.

### F06. Plugin ADK de Auditoria, Rota `/trilha` Consolidada e Bateria E2E (Passos 1–12)
- [ ] `GET /pedidos/{id}/trilha` do pedido do Tiago (pós-restart) retorna lista ordenada por `id ASC` com `horario`, `etapa` e `detalhe`, trazendo `pedido_id` desde a primeira chamada `mcp_tool_agente`, pedido estruturado, decisão do gestor e cada chamada aos sistemas com resultado, sem duplicação entre `AuditPlugin`, `diretorio.py` e `sistemas.py` *(CA 24, CA 25; `R08`, `ADR-004`; Passo 11)*.
- [ ] `var/diretorio-consultas.log` contém as consultas MCP realizadas durante o fluxo completo *(CA 8; `R01`; Passo 11)*.
- [ ] Todos os 12 passos do Fluxo do Avaliador passam em `scripts/e2e/steps/60-fluxo-avaliador.sh` usando o modelo exato de `.env.example`; os comandos documentados no **`README.md`** sobem sozinhos os serviços da Nimbus e a API em `http://localhost:8000` (sem depender de `up.sh`), e o `README.md` final contém as seções `Arquitetura`, `Garantias` e `Como rodar` apontando arquivos e trechos existentes *(CA 2, CA 27; Passos 1 e 12)*.

### Cross-Feature Integration (1+ critério por aresta do grafo na Seção 8)
- [ ] **`F00 → F01`**: `esteira/sistemas.py` usa `NIMBUS_HTTP_READ_TIMEOUT_S`/`NIMBUS_RETRY_DEADLINE_S` de `F00` (`esteira/config.py`) e grava cada tentativa `chamada_sistema` na tabela `trilha` de `F00` (`esteira/db.py`), com `scripts/check_guards.py` verde.
- [ ] **`F00 → F02`**: `esteira/diretorio.py` e `esteira/plugins.py` usam `NIMBUS_DIRETORIO_MCP_URL` e `GEMINI_MODEL` de `F00` e gravam `mcp_validacao_codigo`/`mcp_tool_agente`/`modelo_retry` na tabela `trilha` de `F00` sem `database is locked`.
- [ ] **`F00 → F03`**: `esteira/api.py` (completo) e `esteira/workflow.py` consomem `esteira/config.py` (`ADK_SESSION_DB_PATH`, `API_PORT`), `esteira/modelos.py` (envelope de 5 campos e `StrictBool`) e `esteira/db.py` (`404 → 409 → 422 → UPDATE` atômico, índice único parcial e `trilha` ordenada por `id ASC`), evoluindo o skeleton FastAPI de `F00`.
- [ ] **`F01 → F02`**: na validação de desligamento via MCP, `esteira/diretorio.py` deriva o e-mail usando `gerar_email` de `F01` (`esteira/politica.py`) mantendo a mesma regra `<primeiro>.<ultimo>@nimbus.dev` usada no provisionamento.
- [ ] **`F01 → F03`**: o nó `calcular_plano_acessos` e os 4 nós paralelos em `esteira/workflow.py` consomem `calcular_plano_acessos` e os clientes idempotentes de `F01`, produzindo intervalos sobrepostos (`G4`) e zero duplicidade (`G3`).
- [ ] **`F02 → F03`**: `POST /pedidos` gera `pedido_id` antes de chamar `esteira/agente.py`, só dispara `esteira/workflow.py` quando `F02` retorna pedido completo e válido no MCP (com grounding textual de `nivel`), e reabre pendência `dado_faltante` com HTTP `503` se `F02` falhar após o consumo.
- [ ] **`F03 → F04`**: `esteira/aprovacao.py` conecta-se à rota `admissao_com_sensiveis` e ao `SqliteSessionService` de `F03` usando `desfecho_gestor` + `join_final` único, gravando `acessos.criados` base em `F03`/`F00` sem transitar `situacao` para `concluido` antes da decisão e ignorando interrupt residual em caso de `ok: false`.
- [ ] **`F03 → F05`**: `esteira/desligamento.py` conecta-se à rota `desligamento` de `F03` (`join_desligamento` → `concluir_pedido`), consumindo o universo completo de `F01` (`listar_universo_revogacao`) e devolvendo os 5 campos padronizados em `esteira/api.py`.
- [ ] **`F02 → F06`**: `AuditPlugin` consolidado em `F06` reutiliza os hooks de `F02` (`mcp_tool_agente`, `modelo_retry`, `modelo_erro`) sem duplicar as chamadas `mcp_validacao_codigo` de `esteira/diretorio.py`.
- [ ] **`F03 → F06`**: `GET /pedidos/{id}/trilha` em `F06` exibe todos os eventos gravados durante `F03` (`pedido_recebido`, `pedido_extraido`, `acessos_calculados`, `chamada_sistema`, `pedido_concluido`/`pedido_falhou`) em ordem `id ASC` mesmo após reinício.
- [ ] **`F04 → F06`**: após aprovação ou recusa pós-restart em `F04`, `GET /pedidos/{id}/trilha` em `F06` contém `pendencia_aprovacao_aberta`, `decisao_gestor` e as chamadas sensíveis (zero se recusado) em sequência coerente com `seq_antes_restart`.
- [ ] **`F05 → F06`**: após desligamento com falha em `F05`, `GET /pedidos/{id}/trilha` em `F06` contém cada tentativa `DELETE` (`503`/`504` e retry bem-sucedido) e `pedido_concluido`, e a bateria `60-fluxo-avaliador.sh` valida Passos 9 e 10 fim a fim.
