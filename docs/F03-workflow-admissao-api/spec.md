# Especificação Técnica: F03 — Workflow ADK de Admissão Paralela, Falha Não Abortante e Rotas de Pedidos

**Feature ID:** `F03`
**Wave:** `3`
**Complexidade:** `medium`
**ADRs Vinculantes:** `ADR-001`, `ADR-002`, `ADR-003`, `ADR-004`, `ADR-005`

---

## 1. Visão Técnica Geral

### O que será construído
A feature `F03` conecta o intake conversacional (`F02`) ao motor determinístico de política e clientes HTTP idempotentes (`F01`) e à persistência dual em SQLite (`F00`), entregando:
1. **`esteira/workflow.py`**: grafo `Workflow` nativo do `google-adk==2.2.0` com `SqliteSessionService` (`ADK_SESSION_DB_PATH`), nó roteador `calcular_plano_acessos`, rota `admissao_sem_sensiveis` executando os quatro sistemas em fan-out paralelo `(prov_email_direto, prov_github_direto, prov_chat_direto, prov_nuvem_direto)` → `JoinNode("join_admissao")` → `concluir_pedido`, pontos de conexão estruturais para as rotas `admissao_com_sensiveis` (`F04`) e `desligamento` (`F05`), captura não abortante de erros terminais (`{"ok": false, ...}`) para que irmãos concluam e registrem tudo na `trilha`, e fechamento transacional em `falhou` cancelando eventuais pendências abertas.
2. **`esteira/aprovacao.py` e `esteira/desligamento.py` (stubs/interfaces de fronteira para a Wave 4)**: nós ADK e handlers de retomada com assinaturas estáveis para `admissao_com_sensiveis` (`RequestInput`, `join_base`, `decidir_pos_gestor`, `desfecho_gestor`, `join_final`) e `desligamento` (`revogar_email`, `revogar_github`, `revogar_chat`, `revogar_nuvem`), permitindo que `F04` e `F05` implementem suas trilhas em worktrees paralelos sem conflito em `esteira/workflow.py` ou `esteira/api.py`.
3. **`esteira/api.py` (completo)**: evolução do skeleton FastAPI de `F00` com `POST /pedidos` (`201`), `POST /pedidos/{pedido_id}/respostas` (`200` | `404` | `409` | `422` | `503`), `GET /pedidos/{pedido_id}` (`200` | `404`), `GET /pedidos/{pedido_id}/trilha` (`200` | `404`) e `GET /health` (`200`), devolvendo o envelope padronizado de 5 campos (`pedido_id`, `situacao`, `pendencia`, `pedido`, `acessos`) e respeitando estritamente a ordem `404 → 409 → 422 → UPDATE` atômico.

### Motivação técnica
O desafio exige provisionamento paralelo real dos quatro sistemas (`G4`), zero duplicidade sob falhas `503`/`504` (`G3`), clarificação multi-turno durável para dados faltantes (`R01`) e persistência do estado entre reinícios da API (`ADR-003`). Além disso, como a Wave 4 executará `F04` e `F05` em dois worktrees simultâneos, `F03` precisa travar antecipadamente na `main` tanto as interfaces de fronteira quanto a validação empírica da mecânica de pausa `RequestInput`, reinício do `Runner`/`SqliteSessionService` e convergência de `join_final` único (`ADR-001`).

### Escopo

**Incluído (`Included`):**
- `esteira/workflow.py` completo para `admissao_sem_sensiveis`, roteamento para `admissao_com_sensiveis` e `desligamento`, captura não abortante de erros (`ok: false`), persistência em `var/adk_sessions.db` e `var/esteira.db`, e gravação de `acessos_calculados`, `pedido_concluido` e `pedido_falhou` na `trilha`.
- `esteira/aprovacao.py` (nós do grafo `admissao_com_sensiveis` compatíveis com `RequestInput`/restart + stub de resposta `aprovacao`) e `esteira/desligamento.py` (nós stub de `desligamento`).
- `esteira/api.py` completo (`POST /pedidos`, `POST /pedidos/{pedido_id}/respostas`, `GET /pedidos/{pedido_id}`, `GET /pedidos/{pedido_id}/trilha`, `GET /health`), incluindo mapeamento de `ModeloIndisponivelError` em `POST /pedidos/{id}/respostas` para HTTP `503` com reabertura da pendência `dado_faltante`.
- Suíte de testes unitários, de grafo ADK (teste antecipado de `RequestInput` + restart + `ok: false`) e integração caixa-preta HTTP contra `nimbus-sistemas`, `nimbus-diretorio` e `nimbus-verificar` em `tests/test_f03_*.py`, além de passo E2E `scripts/e2e/steps/30-admissao-api.sh`.

**Excluído (`Excluded`):**
- Lógica de negócio completa de aprovação humana (`gestor` via MCP, `acessos_criados` parciais com pausa e retomada HTTP real de `aprovacao` no Passo 5–7 — pertencentes a `F04`).
- Lógica real de revogação nos 4 sistemas em `esteira/desligamento.py` (Passos 9–10 — pertencente a `F05`).
- Consolidação final do `AuditPlugin` e bateria E2E completa dos 12 passos (`F06`).
- Qualquer alteração em `dados/`, `nimbus/` ou `testes/`.

---

## 2. Impacto na Arquitetura

### Componentes afetados
- **API HTTP (`esteira/`):** `esteira/api.py` (Modificado — rotas completas de pedidos e respostas)
- **Orquestração Workflow ADK (`esteira/`):** `esteira/workflow.py` (Novo)
- **Fronteira de Aprovação Sensível (`esteira/`):** `esteira/aprovacao.py` (Novo — nós do grafo + stub para `F04`)
- **Fronteira de Desligamento (`esteira/`):** `esteira/desligamento.py` (Novo — nós stub para `F05`)
- **Persistência SQLite (`esteira/`):** `esteira/db.py` (Modificado se necessário apenas para helper de leitura do tipo de pendência sem alterar DDL)
- **Consumo de `F00`, `F01`, `F02`:** `esteira/config.py`, `esteira/modelos.py`, `esteira/politica.py`, `esteira/sistemas.py`, `esteira/agente.py`, `esteira/diretorio.py`, `esteira/plugins.py`
- **Testes e E2E (`tests/`, `scripts/e2e/steps/`):** `tests/test_f03_workflow.py`, `tests/test_f03_api.py`, `tests/test_f03_integracao.py`, `scripts/e2e/steps/30-admissao-api.sh` (Novos)

### Diagrama de Componentes e Fluxo

```mermaid
graph TD
    RH["RH / Cliente HTTP"] --> |"POST /pedidos e /respostas"| API["esteira/api.py (FastAPI)"]
    API --> |"iniciar_intake_pedido / continuar_clarificacao_rh"| AG["esteira/agente.py (F02)"]
    AG --> |"McpToolset + guarda MCP"| MCP["nimbus-diretorio (:8765/mcp)"]
    API --> |"pedido completo -> executar_workflow_pedido"| WF["esteira/workflow.py (Workflow ADK 2.2.0)"]
    WF --> |"calcular_plano_acessos (G1)"| POL["esteira/politica.py (F01)"]
    WF --> |"rota admissao_sem_sensiveis (4 ramos paralelos)"| SIS["esteira/sistemas.py (F01)"]
    WF --> |"rota admissao_com_sensiveis (Wave 4A)"| APR["esteira/aprovacao.py (stub F04)"]
    WF --> |"rota desligamento (Wave 4B)"| DES["esteira/desligamento.py (stub F05)"]
    SIS --> |"HTTP idempotente + retry 180s"| EXT["nimbus-sistemas (:8100)"]
    WF --> |"sessoes duraveis"| SDB["var/adk_sessions.db (SqliteSessionService)"]
    API --> |"pedidos, pendencias, trilha"| EDB["esteira/db.py :: var/esteira.db"]
    WF --> |"acessos_calculados, concluido/falhou"| EDB
```

---

## 3. Decisões Técnicas

| Decisão | Abordagem Escolhida | Alternativa Considerada | Trade-off | Referência |
| --- | --- | --- | --- | --- |
| Grafo único `Workflow` com stubs de fronteira para `F04` e `F05` | Declarar em `esteira/workflow.py` as 3 rotas (`admissao_sem_sensiveis`, `admissao_com_sensiveis`, `desligamento`) conectando nós importados de `esteira/aprovacao.py` e `esteira/desligamento.py` | Definir apenas `admissao_sem_sensiveis` agora e alterar `esteira/workflow.py` tanto em `F04` quanto em `F05` | Exige definir assinaturas estáveis antecipadamente em `F03`, porém elimina conflitos de merge entre `F04` e `F05` na Wave 4 e valida a topologia `RequestInput` + `join_final` único antes da bifurcação | `ADR-001` |
| Isolamento de estado por sessão ADK (`ctx.state`) + `Config` serializável | Inicializar `SqliteSessionService` com estado serializável contendo `pedido_id`, dados estruturados validados, `email`, `gestor` e overrides de `Config` (`esteira_db_path`, `nimbus_sistemas_url`, timeouts), lendo-os em cada `@node` | Usar variáveis globais em módulo ou passar objetos `Config` não serializáveis | Requer desserializar parâmetros simples em cada `@node`, mas garante reidratação limpa após reinício do processo e isolamento entre testes paralelos | `ADR-001`, `ADR-003` |
| Captura não abortante por ramo paralelo (`ok: false`) | Todo `@node` de provisionamento/revogação captura exceções e devolve `{"ok": bool, "sistema": ..., "criados": [...], "erros": [...]}` sem `RetryConfig` no nó, deixando `JoinNode` consolidar e chamar `marcar_pedido_falhou` | Deixar exceção propagar para o `Runner` abortar o grafo | Um erro terminal exige que os irmãos concluam antes do fechamento, mas evita `POST` em voo órfão fora da `trilha` e cancela pendências abertas atomicamente | `ADR-001`, `ADR-002`, `ADR-003` |
| Ordem de validação `404 → 409 → 422 → UPDATE` por tipo da pendência | Consultar `tipo` e `status` da pendência em `esteira/db.py` dentro da mesma fronteira transacional (`consumir_pendencia`), despachando `dado_faltante` para `continuar_clarificacao_rh` (HTTP `503` em `ModeloIndisponivelError`) e `aprovacao` para `esteira/aprovacao.py` | Validar `RespostaRequestEnvelope` apenas com schema único no FastAPI antes de checar o banco | Requer manter `resposta: dict[str, Any]` no modelo de entrada da rota, mas garante `404` e `409` antes de `422` e impede consumo indevido de pendências | `ADR-003`, `ADR-004` |

---

## 4. Visão Geral dos Componentes

### Backend (`esteira/`)

| Arquivo | Novo/Modificado | Propósito | Responsabilidades Chave |
| --- | --- | --- | --- |
| `esteira/workflow.py` | Novo | Orquestração paralela ADK e persistência de execução | Construir `Workflow` (`START -> calcular_plano_acessos_node -> 3 rotas`), executar 4 nós paralelos em `admissao_sem_sensiveis` até `JoinNode("join_admissao")` e `concluir_pedido_node`, gerenciar `SqliteSessionService(ADK_SESSION_DB_PATH)` + `App(plugins=[AuditPlugin(...)])`, gravar `acessos_calculados`/`pedido_concluido`/`pedido_falhou` e expor `executar_workflow_pedido` |
| `esteira/aprovacao.py` | Novo | Fronteira Wave 4A (`F04`) no grafo e retomada | Expor nós `prov_email_base`, `prov_github_ns_base`, `prov_chat_base`, `prov_nuvem_ns_base`, `registrar_base_parcial`, `aguardar_aprovacao_gestor` (`RequestInput`), `decidir_pos_gestor`, `prov_github_sensivel`, `prov_nuvem_sensivel`, `desfecho_gestor` e stub `processar_resposta_aprovacao` para `F04` |
| `esteira/desligamento.py` | Novo | Fronteira Wave 4B (`F05`) no grafo | Expor nós stub `revogar_email`, `revogar_github`, `revogar_chat`, `revogar_nuvem` retornando `ResultadoSistema` compatível com `JoinNode("join_desligamento")` para `F05` |
| `esteira/api.py` | Modificado | Contrato HTTP completo da esteira | Implementar `POST /pedidos` (`201`), `POST /pedidos/{pedido_id}/respostas` (`200`/`404`/`409`/`422`/`503`), preservando `GET /pedidos/{pedido_id}`, `GET /pedidos/{pedido_id}/trilha` e `GET /health` com injeção opcional de `extrator`/`diretorio` em `app.state` para testes determinísticos |
| `esteira/db.py` | Modificado | Helper de inspeção de pendência por tipo | Expor `obter_pendencia_para_resposta(db_path, pedido_id, pendencia_id)` aplicando `404 -> 409` antes do despacho sem alterar o schema SQLite de `F00` |

### Testes e Scripts (`tests/`, `scripts/e2e/steps/`)

| Arquivo | Novo/Modificado | Propósito | Responsabilidades Chave |
| --- | --- | --- | --- |
| `tests/test_f03_workflow.py` | Novo | Testes unitários de `Workflow` ADK 2.2.0 e falha não abortante | Testar `admissao_sem_sensiveis`, falha terminal em ramo paralelo (`ok: false` sem abortar irmãos + `situacao="falhou"` + `pendencias` cancelada) e teste antecipado de pausa `RequestInput` + novo `Runner`/`SqliteSessionService` (`aprovado=True` sem reexecutar base, `aprovado=False` via `desfecho_gestor` + `join_final`, e `interrupt_residual` ignorado em falha base) |
| `tests/test_f03_api.py` | Novo | Testes de contrato HTTP das rotas de `esteira/api.py` | Validar `POST /pedidos` (`201`), `POST /pedidos/{id}/respostas` (`404 → 409 → 422 → 200` e `503` em `ModeloIndisponivelError` com pendência reaberta) e `GET /pedidos/{id}` mantendo sempre o envelope de 5 campos |
| `tests/test_f03_integracao.py` | Novo | Integração caixa-preta HTTP end-to-end de `F03` | Subir `nimbus-sistemas`, `nimbus-diretorio` e API/ASGI via HTTP real cobrindo Passos 2 (Carla Mendes + `nimbus-verificar` + sobreposição em `/admin/registro`), 3 e 4 (Rodrigo Salles + restart com `dado_faltante` aberta + `nimbus-verificar`) e 8 (Renata Duarte com `chat: indisponivel (3)` + `nuvem: grava_e_falha (1)` + zero `efeito == "duplicado"`) |
| `scripts/e2e/steps/30-admissao-api.sh` | Novo | Passo E2E automatizado de `F03` | Executar via `curl` contra API ativa os cenários de admissão paralela, `dado_faltante` e `nimbus-verificar` |

---

## 5. Contratos de API e Interfaces

### Endpoint 1: Criar Pedido
- **Método:** `POST`
- **Caminho:** `/pedidos`
- **Autenticação:** Nenhuma (escopo do desafio)

**Request:**

| Campo | Tipo | Obrigatório | Validação | Descrição |
| --- | --- | --- | --- | --- |
| `texto` | `string` | Sim | Não vazio (`strip()`) | Pedido em linguagem natural enviado pelo RH |

**Request Example:**
```json
{
  "texto": "Admissão da Carla Mendes, engenheira de software plena no time de Risco, início em 10/03."
}
```

**Response (Success - 201):**

| Campo | Tipo | Descrição |
| --- | --- | --- |
| `pedido_id` | `string` | Identificador único gerado antes da extração |
| `situacao` | `string` | `"aguardando_resposta"`, `"concluido"` ou `"falhou"` |
| `pendencia` | `object \| null` | Objeto `{id, tipo, mensagem, gestor?, acessos_sensiveis?}` ou `null` |
| `pedido` | `object \| null` | Campos normalizados `{tipo, pessoa, time?, cargo?, nivel?}` ou `null` |
| `acessos` | `object` | `{criados: string[], revogados: string[]}` |

**Response Example:**
```json
{
  "pedido_id": "ped-1a2b3c4d5e6f",
  "situacao": "concluido",
  "pendencia": null,
  "pedido": {
    "tipo": "admissao",
    "pessoa": "Carla Mendes",
    "time": "risco",
    "cargo": "engenheiro-de-software",
    "nivel": "pleno"
  },
  "acessos": {
    "criados": [
      "email: carla.mendes@nimbus.dev",
      "github: engenheiros",
      "github: risco",
      "chat: geral",
      "chat: avisos",
      "chat: risco",
      "nuvem: leitura-basica",
      "nuvem: risco-leitura",
      "nuvem: deploy-homolog"
    ],
    "revogados": []
  }
}
```

**Error Codes:**

| Código HTTP | Descrição |
| --- | --- |
| `422` | Corpo ausente ou `texto` vazio/em branco |

### Endpoint 2: Responder Pendência
- **Método:** `POST`
- **Caminho:** `/pedidos/{pedido_id}/respostas`
- **Autenticação:** Nenhuma

**Request:**

| Campo | Tipo | Obrigatório | Validação | Descrição |
| --- | --- | --- | --- | --- |
| `pendencia_id` | `string` | Sim | `min_length=1` | ID da pendência aberta |
| `resposta` | `object` | Sim | `{"texto": str}` para `dado_faltante`; `{"aprovado": StrictBool}` para `aprovacao` | Resposta humana à pendência |

**Request Example:**
```json
{
  "pendencia_id": "pend-948f9c7505",
  "resposta": {
    "texto": "É do time de Dados"
  }
}
```

**Response (Success - 200):**
Mesmo envelope de 5 campos de `POST /pedidos`.

**Error Codes:**

| Código HTTP | Ordem de Checagem | Descrição |
| --- | --- | --- |
| `404` | 1º | `pedido_id` não existe em `pedidos` |
| `409` | 2º | `pendencia_id` inexistente no pedido, já `respondida` ou `cancelada` |
| `422` | 3º | Payload incompatível com `tipo` da pendência (pendência permanece `aberta`) |
| `503` | Pós-consumo `dado_faltante` | Falha permanente do modelo Gemini (`ModeloIndisponivelError`); pendência é reaberta (`status = 'aberta'`) |

### Endpoint 3: Consultar Pedido
- **Método:** `GET`
- **Caminho:** `/pedidos/{pedido_id}`
- **Response (200):** Envelope de 5 campos (`PedidoEnvelope`). **Error:** `404` se inexistente.

### Interface Programática: `esteira/workflow.py`
- `construir_workflow_esteira(config: Config | None = None) -> Workflow`: retorna o grafo `Workflow` com as 3 rotas e `JoinNode`s sem `RetryConfig` nos nós.
- `async def executar_workflow_pedido(pedido_id: str, validacao: ValidacaoDiretorio, *, config: Config | None = None, runner_factory: ... = None) -> PedidoEnvelope`: cria a sessão ADK em `SqliteSessionService(ADK_SESSION_DB_PATH)`, dispara o `Runner` com `AuditPlugin` e retorna o `PedidoEnvelope` atualizado de `var/esteira.db`.

---

## 6. Modelo de Dados

`F03` reutiliza integralmente o schema SQLite criado em `F00` (`var/esteira.db` — tabelas `pedidos`, `pendencias` com índice único parcial `ux_pendencias_aberta_por_pedido` e `trilha` ordenada por `id ASC`), além de `var/adk_sessions.db` gerenciado nativamente por `SqliteSessionService` do `google-adk==2.2.0`. Nenhuma alteração de DDL é necessária.

**Eventos gravados na tabela `trilha` por `F03` (`ADR-004`):**
- `acessos_calculados`: gravado por `calcular_plano_acessos_node` com o resumo determinístico do plano calculado.
- `pedido_concluido`: gravado por `concluir_pedido_node` ao concluir com `situacao = "concluido"`.
- `pedido_falhou`: gravado por `concluir_pedido_node` / `registrar_base_parcial` ao encerrar com `situacao = "falhou"`.

---

## 7. Estratégia de Testes

| Arquivo de Teste | Tipo | Alvo | Meta de Cobertura |
| --- | --- | --- | --- |
| `tests/test_f03_workflow.py` | Unitário / Grafo ADK | `esteira/workflow.py`, `esteira/aprovacao.py`, `esteira/desligamento.py` | Cobertura completa de rotas, `JoinNode`s, `RequestInput` + restart e `ok: false` |
| `tests/test_f03_api.py` | Contrato HTTP (ASGI) | `esteira/api.py`, `esteira/db.py` | Todas as rotas e ordem `404 → 409 → 422 → 200 / 503` |
| `tests/test_f03_integracao.py` | Integração Caixa-Preta | Stack HTTP completa + `nimbus-sistemas` + `nimbus-diretorio` + `nimbus-verificar` | Passos 2, 3, 4 e 8, restart de `dado_faltante` e sobreposição em `/admin/registro` |

**Funções principais por arquivo:**
- `tests/test_f03_workflow.py`:
  - `test_admissao_sem_sensiveis_paralela_e_sobreposicao`: verifica execução paralela dos 4 nós e persistência de `acessos_calculados` + `pedido_concluido`.
  - `test_falha_terminal_ramo_nao_aborta_irmaos_e_cancela_pendencia`: força `ok: false` em um ramo (`httpx.MockTransport` com deadline curto) e verifica que os 3 irmãos concluem, `JoinNode` dispara, `situacao == "falhou"`, `pendencia is None` e zero linhas `aberta` em `pendencias`.
  - `test_antecipado_workflow_request_input_restart_aprovado_recusado_e_falha_base`: valida no grafo real com `SqliteSessionService` pausa parcial `RequestInput`, novo `Runner` com `aprovado=True` (zero reexecução base), `aprovado=False` (`desfecho_gestor` + `join_final` único) e `ok: false` em ramo base ignorando interrupt residual.
- `tests/test_f03_api.py`:
  - `test_post_pedidos_envelope_e_validacao`: verifica `201` com os 5 campos exatos e `422` para texto vazio.
  - `test_post_respostas_ordem_404_409_422_e_503_reabertura`: verifica `404` em pedido inexistente, `409` em pendência inexistente/respondida/cancelada, `422` antes do consumo sem alterar `status='aberta'`, `200` com envelope de 5 campos e `503` com pendência reaberta em `ModeloIndisponivelError`.
- `tests/test_f03_integracao.py`:
  - `test_passo2_carla_mendes_paralelismo_e_nimbus_verificar`: executa Passo 2 contra `nimbus-sistemas` e `nimbus-diretorio` reais, valida intervalos `[inicio, fim]` sobrepostos em `/admin/registro` e `nimbus-verificar` exit `0`.
  - `test_passos3_e_4_rodrigo_salles_clarificacao_e_restart`: executa `sem time -> "Jurídico" -> restart API -> "Dados"`, confirma zero escritas antes da resposta válida e `nimbus-verificar` exit `0`.
  - `test_passo8_renata_duarte_falhas_chat_e_nuvem_sem_duplicado`: injeta `chat: indisponivel (3)` e `nuvem: grava_e_falha (1)`, valida conclusão, `nimbus-verificar` exit `0`, 1 registro/atribuição por item em `/admin/estado` e zero `efeito == "duplicado"` em `/admin/registro`.
