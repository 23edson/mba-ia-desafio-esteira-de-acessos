# Especificação Técnica: F00 — Harness, Pin ADK 2.2.0, SQLite Completo e Guards Mecânicos

**Feature ID:** `F00`
**Wave:** `0 (Fundação)`
**Complexidade:** `medium`
**ADRs Vinculantes:** `ADR-003`, `ADR-005`

---

## 1. Visão Técnica Geral

### O que será construído
A feature `F00` estabelece a fundação técnica e operacional da **Esteira de Acessos da Nimbus** dentro de `mba-ia-desafio-esteira-de-acessos/`: o empacotamento em `pyproject.toml` com `google-adk==2.2.0` fixado, os módulos centrais de configuração (`esteira/config.py`), modelos de contrato HTTP (`esteira/modelos.py`), persistência SQLite completa (`esteira/db.py`), o skeleton FastAPI (`esteira/api.py`) e a suíte de scripts de harness e fiscalização mecânica (`scripts/up.sh`, `scripts/down.sh`, `scripts/gates.sh`, `scripts/check_guards.py`, `scripts/e2e-evaluator-flow.sh` e `scripts/e2e/steps/00-health.sh`).

### Motivação técnica
Todas as waves seguintes (`F01` a `F06`) — inclusive a execução paralela em dois worktrees distintos na Wave 4 (`F04 ∥ F05`) — dependem de um esquema SQLite único e imutável em `var/esteira.db`, de contratos Pydantic compartilhados e de variáveis de ambiente parametrizáveis (`API_PORT`, `ESTEIRA_DB_PATH`, `ADK_SESSION_DB_PATH`). Além disso, a `ADR-005` exige que as fronteiras eliminatórias do desafio (intocabilidade de `dados/`, `nimbus/` e `testes/`, proibição de `import nimbus` inclusive em `tests/` e `scripts/`, proibição de leitura direta de `dados/diretorio.json`, ausência de segredos versionados e imutabilidade dos relatórios `eval-*.md`) sejam validadas mecanicamente a cada execução de gate.

### Escopo

**Incluído (`Included`):**
- Atualização de `pyproject.toml` (e `uv.lock` via `uv sync`) com `google-adk==2.2.0`, `python-dotenv>=1.0,<2`, `pytest-asyncio`, `ruff`, script `esteira-api = "esteira.api:main"` e `module-name = ["nimbus", "esteira"]`.
- `esteira/config.py` com leitura de `.env` (sem sobrescrever variáveis já exportadas no processo) e defaults para portas, URLs, modelo Gemini, timeouts HTTP e caminhos de banco em `var/`.
- `esteira/modelos.py` com envelope de 5 campos (`pedido_id`, `situacao`, `pendencia`, `pedido`, `acessos`), submodelos tipados, validação estrita (`StrictBool` para `aprovado`, string não vazia para `texto`) e `ItemTrilha`.
- `esteira/db.py` com schema completo (`pedidos`, `pendencias`, `trilha`), `WAL`, `busy_timeout = 5000`, índice único parcial `ux_pendencias_aberta_por_pedido`, protocolo atômico `404 → 409 → 422 → UPDATE`, política pós-consumo (`reabrir_pendencia` e `marcar_pedido_falhou` cancelando pendências abertas) e leitura de trilha ordenada por `id ASC`.
- `esteira/api.py` (skeleton) expondo `GET /health`, `GET /pedidos/{pedido_id}` e `GET /pedidos/{pedido_id}/trilha` (lendo de `var/esteira.db` e devolvendo `404` quando inexistente).
- Scripts operacionais e de verificação em `scripts/` (`up.sh`, `down.sh`, `gates.sh`, `check_guards.py`, `e2e-evaluator-flow.sh`, `e2e/steps/00-health.sh`) e suíte de testes unitários/integração em `tests/test_f00_*.py`.

**Excluído (`Excluded`):**
- Cálculo da política de acessos (`esteira/politica.py`) e clientes HTTP dos quatro sistemas (`esteira/sistemas.py`), pertencentes a `F01`.
- Cliente MCP do diretório, agente extrator Gemini e `ModelRetryPlugin`, pertencentes a `F02`.
- Rotas de mutação (`POST /pedidos`, `POST /pedidos/{pedido_id}/respostas`) e grafo `Workflow` ADK, pertencentes a `F03`–`F05`.
- `AuditPlugin` completo e bateria E2E dos Passos 1–12, pertencentes a `F06`.
- Qualquer alteração em `dados/`, `nimbus/` ou `testes/`.

---

## 2. Impacto na Arquitetura

### Componentes afetados
- **Build & Empacotamento:** `pyproject.toml`, `uv.lock`
- **Pacote da Solução (`esteira/`):** `esteira/__init__.py`, `esteira/config.py`, `esteira/modelos.py`, `esteira/db.py`, `esteira/api.py`
- **Harness & Guards (`scripts/`):** `scripts/up.sh`, `scripts/down.sh`, `scripts/gates.sh`, `scripts/check_guards.py`, `scripts/e2e-evaluator-flow.sh`, `scripts/e2e/steps/00-health.sh`
- **Testes (`tests/`):** `tests/test_f00_db.py`, `tests/test_f00_guards.py`, `tests/test_f00_api_skeleton.py`

### Diagrama de Componentes e Fluxo

```mermaid
graph TD
    ENV[".env / Env Vars"] --> CFG["esteira/config.py"]
    CFG --> API["esteira/api.py (FastAPI :8000)"]
    CFG --> DB["esteira/db.py (SQLite WAL)"]
    MOD["esteira/modelos.py (Pydantic)"] --> API
    MOD --> DB
    DB --> SQLITE["var/esteira.db (pedidos, pendencias, trilha)"]

    UP["scripts/up.sh"] --> NS["nimbus-sistemas (:8100)"]
    UP --> ND["nimbus-diretorio (:8765/mcp)"]
    UP --> API
    DOWN["scripts/down.sh"] --> PID["var/run/*.pid"]

    GATES["scripts/gates.sh"] --> RUFF["ruff check"]
    GATES --> PT1["pytest testes/"]
    GATES --> PT2["pytest tests/"]
    GATES --> GUARD["scripts/check_guards.py (ADR-005)"]
```

---

## 3. Decisões Técnicas

| Decisão | Abordagem Escolhida | Alternativa Considerada | Trade-off | Referência |
| --- | --- | --- | --- | --- |
| Fonte de verdade e protocolo de pendências | `var/esteira.db` (`sqlite3` stdlib, `WAL`, `busy_timeout=5000`) com schema completo criado já em `F00` e validação `404 → 409 → 422 → UPDATE` antes do consumo | Evoluir schema incrementalmente por wave ou validar payload de resposta diretamente no parâmetro FastAPI (que dispararia `422` antes de `404`/`409`) | Exige validar `resposta` como `dict[str, Any]` no envelope inicial e despachar para `RespostaAprovacao`/`RespostaDadoFaltante` após checar `404`/`409`, garantindo zero consumo indevido e estabilidade para `F04 ∥ F05` | `ADR-003` |
| Isolamento de variáveis de ambiente | `load_dotenv(override=False)` em `esteira/config.py` combinada com função `carregar_config()` lendo `os.environ` sob demanda | Constantes carregadas apenas uma vez no import com `override=True` | Permite que worktrees paralelos e testes sobrescrevam `API_PORT`, `ESTEIRA_DB_PATH` e `ADK_SESSION_DB_PATH` via ambiente sem editar `.env` | `ADR-003`, `AGENTS.md` |
| Análise anti-import e anti-bypass | Parseamento AST (`ast.parse`) restrito aos `.py` de `esteira/`, `tests/` e `scripts/` + scan de segredos em `git ls-files` | Regex global em todo o repositório | Exige parser AST dedicado em `scripts/check_guards.py`, mas elimina falsos positivos em documentação (`README.md`, ADRs) e comentários, mantendo verificação exata de `import nimbus`, `importlib` e `diretorio.json` | `ADR-005` |
| Subida isolada por ambiente no `up.sh` | `up.sh` verifica health-check das portas configuradas (`NIMBUS_SISTEMAS_URL`, `NIMBUS_DIRETORIO_MCP_URL`, `API_HOST:API_PORT`) e salva PIDs apenas dos processos que iniciou em `var/run/` | Matar quaisquer processos na porta ou falhar se Nimbus já estiver rodando | Evita derrubar serviços compartilhados no host ao usar `down.sh` em testes/worktrees, exigindo gravação cuidadosa de PIDs por serviço | `ADR-005`, `AGENTS.md` |

---

## 4. Visão Geral dos Componentes

### Build e Empacotamento

| Arquivo | Novo/Modificado | Propósito | Responsabilidades Chave |
| --- | --- | --- | --- |
| `pyproject.toml` | Modificado | Manifesto do projeto Python/`uv` | Fixar `google-adk==2.2.0` e `python-dotenv>=1.0,<2`; adicionar `pytest-asyncio` e `ruff` em `dev`; registrar `esteira-api = "esteira.api:main"`; configurar `module-name = ["nimbus", "esteira"]` em `[tool.uv.build-backend]` |
| `uv.lock` | Modificado | Lockfile determinístico `uv` | Fixar árvore exata de dependências após `uv sync` com `google-adk==2.2.0` |

### Backend (`esteira/`)

| Arquivo | Novo/Modificado | Propósito | Responsabilidades Chave |
| --- | --- | --- | --- |
| `esteira/__init__.py` | Novo | Marcador de pacote | Expor metadados básicos do pacote `esteira` |
| `esteira/config.py` | Novo | Configuração centralizada | Carregar `.env` (`override=False`); expor `Config` (`API_HOST`, `API_PORT`, `NIMBUS_SISTEMAS_URL`, `NIMBUS_DIRETORIO_MCP_URL`, `NIMBUS_HTTP_READ_TIMEOUT_S=120.0`, `NIMBUS_RETRY_DEADLINE_S=180.0`, `ESTEIRA_DB_PATH`, `ADK_SESSION_DB_PATH`, `GEMINI_MODEL`, `GOOGLE_API_KEY`) |
| `esteira/modelos.py` | Novo | Modelos Pydantic de domínio e contrato | Definir `SituacaoPedido`, `TipoPendencia`, `StatusPendencia`, `PedidoEstruturado`, `PendenciaPublica`, `AcessosPedido`, `PedidoEnvelope` (5 campos), `RespostaRequestEnvelope`, `RespostaDadoFaltante`, `RespostaAprovacao` (`StrictBool`), `ItemTrilha` |
| `esteira/db.py` | Novo | Repositório SQLite autoritativo | Inicializar DDL (`pedidos`, `pendencias`, `trilha`, `ux_pendencias_aberta_por_pedido`) com `WAL` e `busy_timeout=5000`; implementar CRUD de pedidos, abertura/consumo atômico (`404 → 409 → 422 → UPDATE`), reabertura, fechamento transacional em `falhou` (`status='cancelada'`) e trilha ordenada por `id ASC` |
| `esteira/api.py` | Novo | API HTTP FastAPI (skeleton) | Inicializar `var/esteira.db` no lifespan; expor `GET /health`, `GET /pedidos/{pedido_id}`, `GET /pedidos/{pedido_id}/trilha` e entrypoint `main()` com Uvicorn |

### Harness e Guards (`scripts/`)

| Arquivo | Novo/Modificado | Propósito | Responsabilidades Chave |
| --- | --- | --- | --- |
| `scripts/up.sh` | Novo | Subida reprodutível local | Executar `uv sync`, criar `var/run/`, subir `nimbus-sistemas`, `nimbus-diretorio` e `esteira-api` em background salvando `.pid`, aguardar health-checks HTTP/TCP |
| `scripts/down.sh` | Novo | Encerramento limpo | Ler `var/run/*.pid`, enviar `SIGTERM` (com fallback `SIGKILL` após timeout) e remover arquivos `.pid` |
| `scripts/check_guards.py` | Novo | Fiscalização mecânica `ADR-005` | Implementar `--root` e `--check {all,base,imports,pin-secrets,evals}` cobrindo os 4 guards eliminatórios e retornando exit code `0` apenas se tudo passar |
| `scripts/gates.sh` | Novo | Portão único de qualidade | Executar em sequência `uv run ruff check esteira tests scripts`, `uv run pytest testes`, `uv run pytest tests` e `uv run python scripts/check_guards.py --root . --check all` |
| `scripts/e2e-evaluator-flow.sh` | Novo | Orquestrador E2E incremental | Executar em ordem lexicográfica todos os scripts executáveis `scripts/e2e/steps/[0-9][0-9]-*.sh` |
| `scripts/e2e/steps/00-health.sh` | Novo | Verificação E2E da Wave 0 | Verificar `GET /health` da `esteira-api`, reachability de `nimbus-sistemas` (`/admin/falhas`) e `nimbus-diretorio` (`:8765/mcp`) |

### Database (`var/esteira.db`)

| Artefato | Tabelas Afetadas | Operação | Notas |
| --- | --- | --- | --- |
| `esteira/db.py` (`SCHEMA_SQL`) | `pedidos`, `pendencias`, `trilha` | `CREATE TABLE IF NOT EXISTS` + `CREATE UNIQUE INDEX IF NOT EXISTS` | Executado automaticamente em `init_db(db_path)` com criação automática do diretório pai (`var/`) |

---

## 5. Contratos de API e Interfaces Programáticas

### Endpoints HTTP (`esteira/api.py` — Skeleton F00)

#### Endpoint: Health-check da API
- **Method:** `GET`
- **Path:** `/health`
- **Authentication:** Nenhuma (fora de escopo)

**Request:** Sem parâmetros nem corpo.

**Response (Success - 200):**

| Field | Type | Description |
| --- | --- | --- |
| `status` | `string` | Sempre `"ok"` quando a API está saudável |

**Response Example:**
```json
{
  "status": "ok"
}
```

---

#### Endpoint: Consultar Pedido
- **Method:** `GET`
- **Path:** `/pedidos/{pedido_id}`
- **Authentication:** Nenhuma

**Request (Path Params):**

| Field | Type | Required | Validation | Description |
| --- | --- | --- | --- | --- |
| `pedido_id` | `string` | Sim | Não vazio | Identificador único do pedido |

**Response (Success - 200):**

| Field | Type | Description |
| --- | --- | --- |
| `pedido_id` | `string` | Identificador do pedido |
| `situacao` | `string` | `"aguardando_resposta"`, `"concluido"` ou `"falhou"` |
| `pendencia` | `object \| null` | Objeto com `id`, `tipo`, `mensagem` (e opcionalmente `gestor` e `acessos_sensiveis` quando `tipo == "aprovacao"`), ou `null` |
| `pedido` | `object \| null` | Pedido estruturado (`tipo`, `pessoa`, `time`, `cargo`, `nivel`) ou campos parciais já extraídos |
| `acessos` | `object` | `{ "criados": string[], "revogados": string[] }` |

**Response Example (200):**
```json
{
  "pedido_id": "ped-001",
  "situacao": "aguardando_resposta",
  "pendencia": {
    "id": "pend-001",
    "tipo": "aprovacao",
    "mensagem": "Aprovação necessária para acessos sensíveis de Tiago Prado",
    "gestor": {
      "nome": "Sofia Arantes",
      "email": "sofia.arantes@nimbus.dev"
    },
    "acessos_sensiveis": [
      "github: infraestrutura",
      "nuvem: deploy-producao"
    ]
  },
  "pedido": {
    "tipo": "admissao",
    "pessoa": "Tiago Prado",
    "time": "plataforma",
    "cargo": "engenheiro-de-software",
    "nivel": "senior"
  },
  "acessos": {
    "criados": [
      "email: tiago.prado@nimbus.dev"
    ],
    "revogados": []
  }
}
```

**Error Codes:**

| Code | HTTP Status | Description |
| --- | --- | --- |
| `PEDIDO_NAO_ENCONTRADO` | `404` | `{"erro": "pedido não encontrado"}` quando `pedido_id` não existe em `pedidos` |

---

#### Endpoint: Consultar Trilha de Auditoria
- **Method:** `GET`
- **Path:** `/pedidos/{pedido_id}/trilha`
- **Authentication:** Nenhuma

**Request (Path Params):**

| Field | Type | Required | Validation | Description |
| --- | --- | --- | --- | --- |
| `pedido_id` | `string` | Sim | Não vazio | Identificador único do pedido |

**Response (Success - 200):** Lista ordenada (`id ASC`) de objetos `ItemTrilha`:

| Field | Type | Description |
| --- | --- | --- |
| `[].horario` | `string` | Timestamp ISO-8601 com fuso horário da gravação do evento |
| `[].etapa` | `string` | Nome da etapa (`pedido_recebido`, `chamada_sistema`, etc.) |
| `[].detalhe` | `object` | Payload JSON estruturado com dados da etapa |

**Response Example (200):**
```json
[
  {
    "horario": "2026-12-22T20:30:00.123-03:00",
    "etapa": "pedido_recebido",
    "detalhe": {
      "texto": "Admissão da Carla Mendes..."
    }
  }
]
```

**Error Codes:**

| Code | HTTP Status | Description |
| --- | --- | --- |
| `PEDIDO_NAO_ENCONTRADO` | `404` | `{"erro": "pedido não encontrado"}` quando `pedido_id` não existe em `pedidos` |

### Interface Programática de Persistência (`esteira/db.py` — consumida por `F01`–`F06`)
- `consumir_pendencia(db_path, pedido_id, pendencia_id, resposta)` executa obrigatoriamente a sequência:
  1. Se `pedido_id` não existe em `pedidos` → levanta `PedidoNaoEncontradoError` (mapeado para HTTP `404`).
  2. Se não existe pendência `(pendencia_id, pedido_id)` com `status = 'aberta'` → levanta `PendenciaConflitoError` (mapeado para HTTP `409`).
  3. Valida `resposta` segundo `pendencia.tipo`:
     - `aprovacao` → `RespostaAprovacao` exigindo `aprovado: StrictBool` (rejeitando `"false"`, `"yes"`, `1`, `0` ou `{"texto": "..."}`).
     - `dado_faltante` → `RespostaDadoFaltante` exigindo `texto: str` não vazia após `strip()`.
     Em caso de falha → levanta `RespostaInvalidaError` (mapeado para HTTP `422`) **sem alterar** `pendencias`.
  4. Executa `UPDATE pendencias SET status = 'respondida', resposta_json = ?, respondido_em = ? WHERE id = ? AND pedido_id = ? AND status = 'aberta'`; se `cursor.rowcount == 0` (corrida concorrente) → levanta `PendenciaConflitoError` (`409`).
- `reabrir_pendencia(db_path, pedido_id, pendencia_id)` restaura `status = 'aberta'`, `resposta_json = NULL`, `respondido_em = NULL` (usado por `F02`/`F03` quando modelo/MCP falha após consumo de `dado_faltante`).
- `marcar_pedido_falhou(db_path, pedido_id, acessos_criados=None, acessos_revogados=None)` atualiza `pedidos.situacao = 'falhou'` e executa `UPDATE pendencias SET status = 'cancelada' WHERE pedido_id = ? AND status = 'aberta'` na **mesma transação**.

### Interface CLI do Guard (`scripts/check_guards.py`)
- `uv run python scripts/check_guards.py --root <dir> --check <all|base|imports|pin-secrets|evals> [--base-ref <ref>]`
- `--base-ref` tem padrão `"9acdff9"` no repositório oficial e pode ser informado explícita e opcionalmente para repositórios temporários de teste.

---

## 6. Modelo de Dados (`var/esteira.db`)

Toda conexão aberta em `esteira/db.py` aplica `PRAGMA journal_mode = WAL;`, `PRAGMA busy_timeout = 5000;` e `PRAGMA foreign_keys = ON;`. Nenhuma transação permanece aberta durante operações `await`.

### Tabela: `pedidos`

| Coluna | Tipo | Nulável | Padrão | Descrição |
| --- | --- | --- | --- | --- |
| `id` | `TEXT` | Não | - | Chave primária (`pedido_id`) |
| `situacao` | `TEXT` | Não | - | `aguardando_resposta`, `concluido` ou `falhou` |
| `tipo` | `TEXT` | Sim | `NULL` | `admissao` ou `desligamento` |
| `pessoa` | `TEXT` | Sim | `NULL` | Nome da pessoa |
| `email` | `TEXT` | Sim | `NULL` | E-mail derivado `<primeiro>.<ultimo>@nimbus.dev` |
| `time` | `TEXT` | Sim | `NULL` | Slug do time |
| `cargo` | `TEXT` | Sim | `NULL` | Slug do cargo |
| `nivel` | `TEXT` | Sim | `NULL` | Slug do nível |
| `acessos_criados_json` | `TEXT` | Não | `'[]'` | Lista JSON de acessos criados |
| `acessos_revogados_json` | `TEXT` | Não | `'[]'` | Lista JSON de acessos revogados |
| `adk_session_id` | `TEXT` | Sim | `NULL` | ID da sessão correspondente em `var/adk_sessions.db` |
| `texto_original` | `TEXT` | Não | - | Texto inicial enviado pelo RH |
| `criado_em` | `TEXT` | Não | - | Timestamp ISO-8601 |
| `atualizado_em` | `TEXT` | Não | - | Timestamp ISO-8601 |

### Tabela: `pendencias`

| Coluna | Tipo | Nulável | Padrão | Descrição |
| --- | --- | --- | --- | --- |
| `id` | `TEXT` | Não | - | Chave primária (`pendencia_id`) |
| `pedido_id` | `TEXT` | Não | - | FK para `pedidos(id)` |
| `tipo` | `TEXT` | Não | - | `dado_faltante` ou `aprovacao` |
| `status` | `TEXT` | Não | - | `aberta`, `respondida` ou `cancelada` |
| `interrupt_id` | `TEXT` | Sim | `NULL` | ID do `RequestInput` ADK (quando `aprovacao`) |
| `mensagem` | `TEXT` | Não | - | Pergunta ao RH ou descrição da aprovação |
| `gestor_json` | `TEXT` | Sim | `NULL` | JSON com dados do gestor (quando `aprovacao`) |
| `acessos_sensiveis_json` | `TEXT` | Sim | `NULL` | JSON com lista de sensíveis (quando `aprovacao`) |
| `resposta_json` | `TEXT` | Sim | `NULL` | JSON da resposta consumida |
| `criado_em` | `TEXT` | Não | - | Timestamp ISO-8601 |
| `respondido_em` | `TEXT` | Sim | `NULL` | Timestamp ISO-8601 do consumo |

### Tabela: `trilha`

| Coluna | Tipo | Nulável | Padrão | Descrição |
| --- | --- | --- | --- | --- |
| `id` | `INTEGER` | Não | `AUTOINCREMENT` | Chave primária sequencial usada para ordenação `id ASC` |
| `pedido_id` | `TEXT` | Não | - | FK para `pedidos(id)` |
| `horario` | `TEXT` | Não | - | Timestamp ISO-8601 |
| `etapa` | `TEXT` | Não | - | Identificador da etapa |
| `detalhe_json` | `TEXT` | Não | - | Payload JSON do evento |

### Índices e Restrições

| Nome | Tipo | Definição | Propósito |
| --- | --- | --- | --- |
| `pk_pedidos` | `PRIMARY KEY` | `pedidos(id)` | Identidade única do pedido |
| `pk_pendencias` | `PRIMARY KEY` | `pendencias(id)` | Identidade única da pendência |
| `fk_pendencias_pedido` | `FOREIGN KEY` | `pedido_id REFERENCES pedidos(id)` | Integridade referencial |
| `ux_pendencias_aberta_por_pedido` | `UNIQUE INDEX` (parcial) | `ON pendencias(pedido_id) WHERE status = 'aberta'` | Impede mais de uma pendência aberta por pedido |
| `ix_trilha_pedido_id` | `INDEX` | `ON trilha(pedido_id, id)` | Leitura ordenada `ORDER BY id ASC` |

### Exemplo de DDL (`SCHEMA_SQL`)

```sql
PRAGMA journal_mode = WAL;
PRAGMA busy_timeout = 5000;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS pedidos (
    id TEXT PRIMARY KEY,
    situacao TEXT NOT NULL CHECK (situacao IN ('aguardando_resposta', 'concluido', 'falhou')),
    tipo TEXT,
    pessoa TEXT,
    email TEXT,
    time TEXT,
    cargo TEXT,
    nivel TEXT,
    acessos_criados_json TEXT NOT NULL DEFAULT '[]',
    acessos_revogados_json TEXT NOT NULL DEFAULT '[]',
    adk_session_id TEXT,
    texto_original TEXT NOT NULL,
    criado_em TEXT NOT NULL,
    atualizado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pendencias (
    id TEXT PRIMARY KEY,
    pedido_id TEXT NOT NULL REFERENCES pedidos(id),
    tipo TEXT NOT NULL CHECK (tipo IN ('dado_faltante', 'aprovacao')),
    status TEXT NOT NULL CHECK (status IN ('aberta', 'respondida', 'cancelada')),
    interrupt_id TEXT,
    mensagem TEXT NOT NULL,
    gestor_json TEXT,
    acessos_sensiveis_json TEXT,
    resposta_json TEXT,
    criado_em TEXT NOT NULL,
    respondido_em TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_pendencias_aberta_por_pedido
    ON pendencias(pedido_id)
    WHERE status = 'aberta';

CREATE TABLE IF NOT EXISTS trilha (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pedido_id TEXT NOT NULL REFERENCES pedidos(id),
    horario TEXT NOT NULL,
    etapa TEXT NOT NULL,
    detalhe_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_trilha_pedido_id
    ON trilha(pedido_id, id);
```

---

## 7. Estratégia de Testes

Todos os testes próprios da solução vivem em `tests/`, sem jamais importar `nimbus` nem ler `dados/diretorio.json`.

### Estrutura de Arquivos de Teste

| Arquivo | Tipo | Alvo | Objetivo de Cobertura |
| --- | --- | --- | --- |
| `tests/test_f00_db.py` | Unitário | `esteira/db.py`, `esteira/modelos.py`, `esteira/config.py` | Invariantes SQLite (`WAL`, `busy_timeout`), índice parcial, protocolo `404→409→422→UPDATE`, reabertura/falha, concorrência e ordenação da trilha |
| `tests/test_f00_guards.py` | Unitário | `scripts/check_guards.py` | Todos os 4 guards `ADR-005` usando repositórios Git sintéticos em `tmp_path` e chaves falsas montadas por concatenação |
| `tests/test_f00_api_skeleton.py` | Integração leve (ASGI) | `esteira/api.py` | `GET /health`, `GET /pedidos/{id}` (`200` e `404`), `GET /pedidos/{id}/trilha` (`200` e `404`) sobre SQLite temporário |

### Funções de Teste Previstas

**`tests/test_f00_db.py`:**

| Função | Descrição | Asserções |
| --- | --- | --- |
| `test_init_db_configura_wal_busy_timeout_e_indice` | Inicializa `var/esteira.db` em `tmp_path` | `journal_mode == "wal"`, `busy_timeout == 5000`, tabela e índice `ux_pendencias_aberta_por_pedido` criados |
| `test_indice_unico_parcial_impede_segunda_pendencia_aberta` | Tenta inserir 2ª pendência `aberta` para o mesmo `pedido_id`; permite após fechar a 1ª | `sqlite3.IntegrityError` na 2ª inserção aberta; sucesso quando a 1ª passa para `respondida`/`cancelada` |
| `test_ordem_consumo_404_409_422_e_concorrencia` | Exercita `pedido_id` inexistente, `pendencia_id` errada/já respondida/cancelada, payloads inválidos (`"false"`, `"yes"`, `1`, `{"texto": "..."}` em `aprovacao`; `""` em `dado_faltante`) e consumo concorrente por duas threads | `404`, `409`, `422` sem consumir a pendência (`status == 'aberta'`), e exatamente 1 thread vencendo (`UPDATE`) enquanto a outra recebe `409` |
| `test_politica_pos_consumo_reabertura_e_falhou` | Reabre `dado_faltante` após consumo; marca pedido como `falhou` com pendência `aberta` | `reabrir_pendencia` restaura `status='aberta'` e limpa resposta; `marcar_pedido_falhou` transiciona `situacao='falhou'` e `pendencias.status='cancelada'` atomicamente |
| `test_trilha_concorrente_ordena_por_id_asc` | Múltiplas threads gravam eventos `trilha` no mesmo instante | Zero `database is locked` e `listar_trilha` retorna ordem estrita de `id ASC` |
| `test_config_respeita_env_sem_sobrescrever` | Verifica precedência de variáveis de ambiente sobre `.env` | Variável exportada prevalece; defaults batem com `.env.example` |

**`tests/test_f00_guards.py`:**

| Função | Descrição | Asserções |
| --- | --- | --- |
| `test_guard_base_detecta_modificacao_e_nao_rastreado` | Repo sintético em `tmp_path` com alteração e arquivo não rastreado em `dados/`, `nimbus/` ou `testes/` | `check_guards.py` retorna exit `!= 0` em ambos os casos |
| `test_guard_ast_barra_import_nimbus_e_diretorio_json` | Testa `import nimbus`, `from nimbus import x`, `importlib.import_module("nimbus")`, `__import__("nimbus")` e `open("dados/diretorio.json")` em `.py` de `esteira/`/`tests/`/`scripts/`, além de comentários e `.md` | Falha apenas em código executável `.py`; comentários, docstrings e `.md` passam (`exit 0`) |
| `test_guard_adk_pin_exige_igualdade_serie_2_min_2_2` | Testa `google-adk==2.*`, `google-adk>=2.2.0`, `google-adk==2.1.0` vs `google-adk==2.2.0` | Apenas `==2.2.0` (ou `==2.X.Y` com `X >= 2`) passa |
| `test_guard_segredos_detecta_env_rastreado_e_chave_em_arquivo` | Cria `.env` rastreado e arquivo rastreado contendo chave montada por concatenação `"AIza" + "0"*35` vs placeholder `sua_chave` | Falha para `.env` rastreado e chave completa; placeholder passa |
| `test_guard_eval_reports_imutabilidade_e_evidencia` | Cria `docs/F00-x/evals/eval-*.md` válido (1 commit, SHA alcançável, `**Evidence**` preenchido) e variações inválidas (sujo no git, 2 commits, SHA inválido, `<details>` vazio) | Válido passa; todas as variações inválidas falham (`exit != 0`) |

**`tests/test_f00_api_skeleton.py`:**

| Função | Descrição | Asserções |
| --- | --- | --- |
| `test_health_endpoint` | `GET /health` | Status `200` e corpo `{"status": "ok"}` |
| `test_get_pedido_existente_e_404` | `GET /pedidos/{id}` para ID ausente e ID seedado em `var/esteira.db` | `404` no ausente; `200` com envelope exato de 5 campos no existente |
| `test_get_trilha_existente_e_404` | `GET /pedidos/{id}/trilha` para ID ausente e ID com eventos | `404` no ausente; `200` com lista `{horario, etapa, detalhe}` ordenada por `id ASC` |
