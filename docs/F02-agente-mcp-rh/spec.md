# Especificação Técnica: F02 — Cliente MCP do Diretório, Agente Extrator e Clarificação do RH

**Feature ID:** `F02`
**Wave:** `2`
**Complexidade:** `medium`
**ADRs Vinculantes:** `ADR-001`, `ADR-003`, `ADR-004`, `ADR-005`

---

## 1. Visão Técnica Geral

### O que será construído
A feature `F02` implementa a camada de entendimento conversacional do RH e validação autoritativa no diretório corporativo via MCP:
1. **`esteira/diretorio.py`**: factory de `McpToolset` (`StreamableHTTPConnectionParams` em `NIMBUS_DIRETORIO_MCP_URL`), cliente MCP assíncrono em código (`mcp.client.streamable_http` + `ClientSession`) para conferência determinística de times, gestores, cargos, níveis e colaboradores, derivação de e-mail no desligamento reutilizando `gerar_email` (`F01`), e grounding textual explícito de `nivel` sobre o histórico acumulado do RH ignorando tratamentos honoríficos (`"Sr."`, `"Sra."`).
2. **`esteira/plugins.py` (parte inicial de `F02`)**: correlação por `ContextVar` de `pedido_id` pré-gerado, `ModelRetryPlugin(BasePlugin)` (teto de `2` retentativas / `3` chamadas totais para resposta vazia pós-tool e `429` por minuto aguardando o atraso indicado pela API; falha imediata com `0` retentativas para `429` de cota diária esgotada e `4xx` não retentáveis como `400`/`401`/`403`) e `AuditPlugin(BasePlugin)` mínimo gravando `mcp_tool_agente` na tabela `trilha`.
3. **`esteira/agente.py`** (+ helper de leitura em **`esteira/db.py`**): `Agent` do `google-adk==2.2.0` (`output_schema=ExtracaoPedido`, `McpToolset`, `GEMINI_MODEL`), orquestrador multi-turno de clarificação (`dado_faltante`) com reconstrução do histórico de mensagens do RH a partir de `var/esteira.db`, abertura/consumo/reabertura de pendências `dado_faltante` e encerramento seguro (`situacao = "falhou"`) em falhas terminais de modelo na abertura do pedido.

### Motivação técnica
O desafio proíbe ler `dados/diretorio.json` diretamente (`ADR-005`) e exige que o sistema nunca preencha campos omitidos pelo RH nem chute valores inexistentes como `"Jurídico"` (`R01`). Combinar `McpToolset` no `Agent` (exercitando tool calling e hooks `AuditPlugin`) com uma guarda determinística via MCP + grounding textual de `nivel` em código (`ADR-004`) fecha a brecha em que modelos menores alucinam um nível válido no diretório (ex.: `pleno` ou `senior` diante de `"Sr."`), enquanto o `ModelRetryPlugin` protege contra respostas vazias pós-tool e evita desperdício de cota diária do Google AI Studio.

### Escopo

**Incluído (`Included`):**
- Gate precoce de compatibilidade real `google-adk==2.2.0` + `output_schema` + `McpToolset` com o modelo candidato (`gemini-3.8-flash` e avaliação de `gemini-4-hydrogen`, inclusive `thinking_level="low"`).
- `esteira/diretorio.py`, `esteira/plugins.py` (escopo `F02`), `esteira/agente.py` e helper de leitura `listar_mensagens_rh` em `esteira/db.py` (sem alterar o DDL do banco).
- Gravação na tabela `trilha` (`var/esteira.db`) de `pedido_recebido`, `mcp_tool_agente`, `modelo_retry`, `modelo_erro`, `mcp_validacao_codigo`, `pedido_extraido`, `pendencia_rh_aberta`, `resposta_rh_recebida`, `pendencia_reaberta` e `pedido_falhou` sob dono único (`ADR-004`).
- Testes unitários (`tests/test_f02_diretorio_plugins.py`) e de integração caixa-preta com `uv run nimbus-diretorio` (`tests/test_f02_agente_integracao.py`), sem `import nimbus` nem leitura direta de `dados/diretorio.json`.

**Excluído (`Excluded`):**
- Rotas HTTP `POST /pedidos` e `POST /pedidos/{id}/respostas` em `esteira/api.py`, grafo `Workflow`, `JoinNode` e execução dos 4 sistemas (`F03`–`F05`).
- Consolidação final do `AuditPlugin` e bateria E2E de 12 passos (`F06`).
- Qualquer alteração em `dados/`, `nimbus/` ou `testes/`.

---

## 2. Impacto na Arquitetura

### Componentes afetados
- **Diretório MCP e Grounding (`esteira/`):** `esteira/diretorio.py` (Novo)
- **Plugins ADK (`esteira/`):** `esteira/plugins.py` (Novo — parte `F02`, expandida em `F06`)
- **Agente Extrator e Intake (`esteira/`):** `esteira/agente.py` (Novo)
- **Persistência SQLite (`esteira/`):** `esteira/db.py` (Modificado — adição de helper de leitura do histórico de texto do RH)
- **Consumo de Fundação & Política (`F00`, `F01`):** `esteira/config.py`, `esteira/modelos.py`, `esteira/politica.py::gerar_email` (sem modificações)
- **Testes (`tests/`):** `tests/test_f02_diretorio_plugins.py`, `tests/test_f02_agente_integracao.py` (Novos)

### Diagrama de Componentes e Fluxo

```mermaid
graph TD
    CALLER["Chamador / F03 API"] --> AG["esteira/agente.py"]
    AG --> |"gera pedido_id + ContextVar"| PLG["esteira/plugins.py (ModelRetryPlugin + AuditPlugin)"]
    AG --> |"Agent (output_schema + McpToolset)"| ADK["ADK Runner + Gemini"]
    ADK --> |"MCP Streamable HTTP"| MCP["nimbus-diretorio (:8765/mcp)"]
    AG --> |"Guarda deterministica + grounding de nivel"| DIR["esteira/diretorio.py"]
    DIR --> |"ClientSession MCP"| MCP
    DIR --> |"gerar_email (F01)"| POL["esteira/politica.py"]
    MCP --> |"Registra consultas"| LOG["var/diretorio-consultas.log"]
    AG --> |"pedidos / pendencias / trilha"| DB["esteira/db.py :: var/esteira.db"]
    PLG --> |"mcp_tool_agente / modelo_retry / modelo_erro"| DB
    DIR --> |"mcp_validacao_codigo"| DB
```

---

## 3. Decisões Técnicas

| Decisão | Abordagem Escolhida | Alternativa Considerada | Trade-off | Referência |
| --- | --- | --- | --- | --- |
| Camada dupla MCP (`McpToolset` + guarda em código) | Manter `McpToolset` (`StreamableHTTPConnectionParams`) no `Agent` para normalização e hooks `AuditPlugin`, e revalidar todos os campos via `ClientSession` em `esteira/diretorio.py` | Confiar apenas no `Agent` com `McpToolset` ou apenas em consultas MCP no código | Consome ~2 chamadas de modelo por turno de extração (ferramenta + JSON final), mas garante integridade zero-trust sem alucinação silenciosa | `ADR-001`, `ADR-004` |
| Grounding textual de `nivel` com filtro de honoríficos | Exigir ocorrência em palavra inteira (`\b`) de token de nível nas mensagens acumuladas do RH (`jr`/`júnior`/`junior`, `pl`/`plena`/`pleno`, `sr`/`sênior`/`senior`), removendo antes ocorrências honoríficas de `"Sr."`/`"Sr"`/`"Sra."`/`"Sra"` associadas a nome próprio (ex.: `"Sr. Rodrigo Salles"`), salvo quando precedidas de marcador explícito de nível (`"nível Sr."`) | Aceitar qualquer `nivel` retornado pelo LLM se existir no MCP, ou aplicar regex simples sem filtro de honorífico | Uma abreviação rara fora do dicionário gera uma pergunta extra ao RH, porém elimina o risco de `"Sr."` ou alucinação silenciosa conceder perfil `senior` indevido (`deploy-producao`) | `ADR-004` |
| Retry unificado no `ModelRetryPlugin` (`after_model` + `on_model_error`) | Interceptar resposta vazia/`MALFORMED_RESPONSE` em `after_model_callback` e exceções de API em `on_model_error_callback`, limitando a `2` retentativas (`3` chamadas totais), aguardando o delay do `429` RPM/TPM e abortando com `0` retentativas em `429` de cota diária (`PerDay`) ou `400`/`401`/`403` | Repetir cegamente qualquer `429` ou usar `RetryConfig` genérico sem distinção de cota | Exige parsing explícito de códigos/atrasos (`RetryInfo`, `retry-after`, `PerDay`), mas evita esgotar cota diária em loops inúteis e cumpre exatamente o teto de 2 retentativas | `ADR-004` |
| Fonte de verdade do histórico multi-turno em `var/esteira.db` | Reconstruir `mensagens_rh` a partir de `pedidos.texto_original` + respostas `dado_faltante` gravadas em `pendencias` (além da sessão ADK), gerando `pedido_id` antes da 1ª execução do agente | Manter histórico apenas em memória de sessão ou apenas no banco do ADK | Pequena leitura adicional em `var/esteira.db`, porém torna a clarificação multi-turno 100% resiliente a reinício do processo (`Ctrl+C`) entre perguntas | `ADR-003` |
| Fail-safe transacional pré-workflow em `esteira/agente.py` | Em falha terminal de modelo na abertura (`iniciar_intake_pedido`), gravar `pedido_falhou` e `situacao="falhou"`; na resposta `dado_faltante` (`continuar_clarificacao_rh`), chamar `reabrir_pendencia`, gravar `pendencia_reaberta` e lançar `ModeloIndisponivelError` (mapeado para HTTP `503` em `F03`) | Deixar a coordenação de `falhou`/reabertura duplicada nos handlers HTTP de `F03` | `esteira/agente.py` recebe `db_path` explicitamente e coordena a fronteira de `var/esteira.db`, mantendo os handlers de `F03` finos e permitindo testar o ciclo completo já em `F02` | `ADR-003`, `ADR-004` |

---

## 4. Visão Geral dos Componentes

### Backend (`esteira/`)

| Arquivo | Novo/Modificado | Propósito | Responsabilidades Chave |
| --- | --- | --- | --- |
| `esteira/diretorio.py` | Novo | Integração exclusiva com diretório via MCP e grounding textual | Construir `McpToolset(StreamableHTTPConnectionParams)`; consultar `listar_times`, `consultar_time`, `listar_cargos`, `consultar_colaborador` via `mcp.client.streamable_http`; gravar `mcp_validacao_codigo` na `trilha`; derivar e-mail de desligamento com `gerar_email` (`F01`); validar presença textual explícita de `nivel` ignorando `"Sr."` honorífico |
| `esteira/plugins.py` | Novo | Plugins ADK de resiliência e captura inicial de auditoria | Manter `ContextVar` de `pedido_id`; implementar `ModelRetryPlugin(BasePlugin)` (teto `2` retentativas, espera `429` por minuto, `0` retries em cota diária/`400`, gravação de `modelo_retry`/`modelo_erro`); implementar `AuditPlugin(BasePlugin)` capturando `mcp_tool_agente` (evoluído em `F06`) |
| `esteira/agente.py` | Novo | Agente extrator ADK e máquina de clarificação `dado_faltante` | Configurar `Agent` com `output_schema=ExtracaoPedido`, `McpToolset` e `GEMINI_MODEL` (incluindo suporte opcional a `ThinkingConfig` para `gemini-4-hydrogen`); executar extração via `Runner` (`InMemorySessionService` ou `BaseSessionService` injetável); validar saída com `diretorio.py`; abrir `dado_faltante` ou devolver extração completa validada; tratar falha definitiva (`falhou` vs `reabrir_pendencia` + `ModeloIndisponivelError`) |
| `esteira/db.py` | Modificado | Helper de reconstrução de histórico do RH | Expor `listar_mensagens_rh(db_path, pedido_id)` lendo `pedidos.texto_original` e respostas `dado_faltante` ordenadas por `respondido_em`, sem alterar tabelas ou índices |

### Testes (`tests/`)

| Arquivo | Novo/Modificado | Propósito | Responsabilidades Chave |
| --- | --- | --- | --- |
| `tests/test_f02_diretorio_plugins.py` | Novo | Testes unitários de grounding, `ModelRetryPlugin`, `AuditPlugin` e regras de falha | Testar variações de `nivel` e `"Admissão do Sr. Rodrigo Salles"`, `ModelRetryPlugin` (resposta vazia, `429` RPM com delay, `429` cota diária, `400`), `AuditPlugin` com `pedido_id` via `ContextVar` e ciclo `falhou` / reabertura |
| `tests/test_f02_agente_integracao.py` | Novo | Integração caixa-preta contra `nimbus-diretorio` MCP e gate de modelo real | Subir `uv run nimbus-diretorio` (zero `import nimbus`), validar loop multi-turno (`sem time -> "Jurídico" -> "Dados"`), validação de desligamento com `gerar_email`, linhas em `var/diretorio-consultas.log`, ausência de `database is locked` na `trilha` e gate real de compatibilidade `google-adk==2.2.0` + `output_schema` + `McpToolset` quando `GOOGLE_API_KEY` estiver configurada |

---

## 5. Contratos de Interfaces Programáticas

`F02` ainda não expõe rotas HTTP novas em `esteira/api.py` (pertencentes a `F03`); suas interfaces públicas são consumidas por `F03`, `F04`, `F05` e `F06`.

### Interface 1: `esteira/diretorio.py`

- `criar_diretorio_mcp_toolset(config: Config | None = None, *, url: str | None = None) -> McpToolset`
- `extrair_nivel_explicito_texto(mensagens: Sequence[str]) -> str | None`:
  - Retorna `"junior"`, `"pleno"`, `"senior"` ou `None` (ignorando `"Sr."`/`"Sr"`/`"Sra."`/`"Sra"` honoríficos diante de nomes próprios).
- `class ValidacaoDiretorio(BaseModel)`:
  - `valido: bool`
  - `pedido: PedidoEstruturado` (normalizado com slugs canônicos do diretório)
  - `email: str | None = None`
  - `gestor: dict[str, Any] | None = None` (`{"id", "nome", "email"}` ou metadados do time)
  - `faltantes: list[str] = Field(default_factory=list)`
  - `invalidos: list[str] = Field(default_factory=list)`
  - `mensagem_rh: str | None = None`
- `class ClienteDiretorioMCP`:
  - `__init__(self, config: Config | None = None, *, mcp_url: str | None = None, db_path: Path | str | None = None)`
  - `async def listar_times(self, *, pedido_id: str | None = None) -> list[dict[str, Any]]`
  - `async def consultar_time(self, nome_ou_id: str, *, pedido_id: str | None = None) -> dict[str, Any]`
  - `async def listar_cargos(self, *, pedido_id: str | None = None) -> dict[str, Any]`
  - `async def consultar_colaborador(self, nome_ou_email: str, *, pedido_id: str | None = None) -> dict[str, Any]`
  - `async def validar_extracao(self, extracao: ExtracaoPedido, *, mensagens_rh: Sequence[str], pedido_id: str | None = None) -> ValidacaoDiretorio`
    - Em `admissao`: exige `pessoa`, `time`, `cargo` e `nivel`; confere `nivel` com `extrair_nivel_explicito_texto(mensagens_rh)` (se `None`, trata `nivel` como faltante mesmo que o modelo tenha sugerido valor); valida existência no MCP (`consultar_time`, `listar_cargos`) e extrai `gestor` do time + `email = gerar_email(pessoa)`.
    - Em `desligamento`: exige `pessoa`; deriva `email = gerar_email(pessoa)` usando `F01` (se houver >= 2 tokens) e consulta `consultar_colaborador(email)` (com fallback por `pessoa` se necessário) via MCP.

### Interface 2: `esteira/plugins.py`

- `definir_pedido_atual(pedido_id: str | None) -> Token[str | None]` / `resetar_pedido_atual(token: Token[str | None]) -> None` / `obter_pedido_atual() -> str | None`
- `class ModelRetryPlugin(BasePlugin)`:
  - `__init__(self, *, db_path: Path | str | None = None, max_retries: int = 2, sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep, name: str = "model_retry_plugin")`
  - Regras:
    - Até `max_retries=2` retentativas (`3` chamadas totais) para resposta vazia pós-tool / `MALFORMED_RESPONSE`, `5xx`/transporte ou `429` por minuto (RPM/TPM, aguardando `retry_delay` indicado pela API).
    - `0` retentativas (falha imediata) para `429` de cota diária esgotada (`PerDay` / `daily` / `Quota exceeded for metric ... per day`) ou `400`/`401`/`403`.
    - Grava `modelo_retry` a cada nova tentativa e `modelo_erro` quando não retentável ou após esgotar retentativas.
- `class AuditPlugin(BasePlugin)`:
  - `__init__(self, *, db_path: Path | str | None = None, name: str = "audit_plugin")`
  - `after_tool_callback` / `on_tool_error_callback`: grava `mcp_tool_agente` na tabela `trilha` para chamadas `McpToolset` associadas ao `pedido_id` obtido do `ContextVar` (jamais duplicando `mcp_validacao_codigo`).

### Interface 3: `esteira/agente.py`

- `class ExtracaoPedido(BaseModel)`:
  - `tipo: Literal["admissao", "desligamento"] | None = None`
  - `pessoa: str | None = None`
  - `time: str | None = None`
  - `cargo: str | None = None`
  - `nivel: str | None = None`
  - `campos_mencionados_faltantes: list[str] = Field(default_factory=list)`
  - `observacao: str | None = None`
- `class ModeloIndisponivelError(RuntimeError)`: erro permanente do modelo/cota propagado em resposta `dado_faltante` após reabertura da pendência.
- `class ResultadoIntake(BaseModel)`:
  - `completo: bool`
  - `envelope: PedidoEnvelope`
  - `validacao: ValidacaoDiretorio | None = None`
- `async def iniciar_intake_pedido(texto: str, *, pedido_id: str | None = None, config: Config | None = None, extrator: Callable[..., Awaitable[ExtracaoPedido]] | None = None, diretorio: ClienteDiretorioMCP | None = None) -> ResultadoIntake`
- `async def continuar_clarificacao_rh(pedido_id: str, pendencia_id: str, texto_resposta: str, *, config: Config | None = None, extrator: Callable[..., Awaitable[ExtracaoPedido]] | None = None, diretorio: ClienteDiretorioMCP | None = None) -> ResultadoIntake`

---

## 6. Modelo de Dados e Eventos de Trilha (`var/esteira.db`)

`F02` reutiliza integralmente o esquema SQLite criado em `F00` (`pedidos`, `pendencias`, `trilha`), sem migrações DDL.

**Eventos gravados na tabela `trilha` sob dono único (`ADR-004`):**

| Etapa | Dono Único | Quando é gravado | Campos em `detalhe_json` |
| --- | --- | --- | --- |
| `pedido_recebido` | `esteira/agente.py` | Ao criar registro inicial em `pedidos` com `pedido_id` pré-gerado | `{"texto": "..."}` |
| `mcp_tool_agente` | `AuditPlugin` | Após cada invocação de ferramenta MCP via `McpToolset` do `Agent` | `{"ferramenta": "...", "argumentos": {...}, "sucesso": true/false}` |
| `modelo_retry` | `ModelRetryPlugin` | Antes de cada retentativa (`1..2`) por resposta vazia ou `429` RPM/TPM | `{"tentativa": 1, "motivo": "...", "espera_s": ...}` |
| `modelo_erro` | `ModelRetryPlugin` | Em erro não retentável (`429` diário/`400`) ou após esgotar 2 retentativas | `{"codigo": ..., "mensagem": "...", "retentavel": false}` |
| `mcp_validacao_codigo` | `esteira/diretorio.py` | Em cada chamada MCP direta da guarda determinística | `{"ferramenta": "...", "argumentos": {...}, "encontrado": ...}` |
| `pedido_extraido` | `esteira/agente.py` | Quando a guarda MCP + grounding textual aprova todos os campos obrigatórios | `{"tipo": "...", "pessoa": "...", "email": "...", "time": ..., "cargo": ..., "nivel": ...}` |
| `pendencia_rh_aberta` | `esteira/agente.py` | Quando falta campo ou valor não existe no diretório MCP | `{"pendencia_id": "...", "faltantes": [...], "invalidos": [...], "mensagem": "..."}` |
| `resposta_rh_recebida` | `esteira/agente.py` | Ao processar resposta de clarificação `dado_faltante` | `{"pendencia_id": "...", "texto": "..."}` |
| `pendencia_reaberta` | `esteira/agente.py` | Se o modelo falhar em definitivo após consumir pendência `dado_faltante` | `{"pendencia_id": "...", "motivo": "..."}` |
| `pedido_falhou` | `esteira/agente.py` | Se o modelo falhar em definitivo durante `iniciar_intake_pedido` | `{"etapa_origem": "intake", "erro": "..."}` |

---

## 7. Estratégia de Testes

### Estrutura de Arquivos

| Arquivo | Tipo | Alvo | Cobertura Alvo |
| --- | --- | --- | --- |
| `tests/test_f02_diretorio_plugins.py` | Unitário | `diretorio.py`, `plugins.py`, `agente.py` (com extrator stub e `var/esteira.db` em `tmp_path`) | Grounding textual (`"Sr."`, flexões), retry/backoff/cota, `AuditPlugin`, falhas e reabertura |
| `tests/test_f02_agente_integracao.py` | Integração + Gate Real | `nimbus-diretorio` subprocesso (`:8765/mcp`) + `Agent` Gemini real | MCP real, `var/diretorio-consultas.log`, loop multi-turno, desligamento com `gerar_email`, gate `google-adk==2.2.0` + `output_schema` + `McpToolset` |

### Casos de Teste Principais

| Função de Teste | Descrição | Asserções |
| --- | --- | --- |
| `test_grounding_nivel_aceita_variacoes_e_ignora_sr_honorifico` | Avalia `"sr"`, `"sênior"`, `"jr"`, `"plena"` e `"Admissão do Sr. Rodrigo Salles"` | Variações retornam nível canônico; `"Sr. Rodrigo Salles"` retorna `None`; `"nível Sr."` retorna `"senior"` |
| `test_model_retry_plugin_limites_e_cotas` | Simula resposta vazia pós-tool, `429` RPM com `RetryInfo`, `429` cota diária e `400` | Máx. `2` retries (`3` chamadas) em vazia/`429` RPM com espera respeitada; `0` retries em `429` diário e `400`; `modelo_retry`/`modelo_erro` na trilha |
| `test_audit_plugin_pedido_id_contextvar_sem_duplicar` | Executa callback MCP de ferramenta com `pedido_id` no `ContextVar` | Primeiro evento `mcp_tool_agente` já carrega `pedido_id`, sem duplicar `mcp_validacao_codigo` |
| `test_intake_alucinacao_nivel_e_falhas_terminais` | Stub retorna `nivel="pleno"` omitido pelo RH; falha terminal na abertura vs na resposta `dado_faltante` | Abertura incompleta cria `dado_faltante` sem escrever sistemas; falha na abertura grava `situacao="falhou"`; falha pós-consumo reabre `pendencia` (`status='aberta'`) e lança `ModeloIndisponivelError` |
| `test_integracao_mcp_loop_rh_e_desligamento` | Subprocesso real `uv run nimbus-diretorio`: admissão sem time → `"Jurídico"` → `"Dados"` e desligamento | `var/diretorio-consultas.log` atualizado; `gerar_email` usado no desligamento; `trilha` registra `mcp_validacao_codigo` sem `database is locked` |
| `test_gate_precoce_adk_output_schema_mcp_real` | Quando `GOOGLE_API_KEY` configurada: roda `Agent` real (`gemini-3.8-flash` / `gemini-4-hydrogen`) contra `nimbus-diretorio` | `output_schema=ExtracaoPedido` + `McpToolset` concluem no `google-adk==2.2.0` com latência registrada e extração válida |
