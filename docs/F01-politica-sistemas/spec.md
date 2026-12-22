# Especificação Técnica: F01 — Motor Determinístico de Política e Clientes HTTP Idempotentes

**Feature ID:** `F01`
**Wave:** `1`
**Complexidade:** `medium`
**ADRs Vinculantes:** `ADR-002`, `ADR-003`, `ADR-005`

---

## 1. Visão Técnica Geral

### O que será construído
A feature `F01` implementa os dois módulos de núcleo determinístico e integração externa da **Esteira de Acessos da Nimbus**:
1. **`esteira/politica.py`**: geração canônica de e-mail corporativo (`R02`), carregamento de `dados/politica.json`, cálculo puramente em código do plano de acessos separado em `nao_sensiveis` e `sensiveis` (`R03`/`G1`), e listagem completa do universo de times GitHub, canais de chat e papéis na nuvem para varredura integral no desligamento (`R07`/`G5`).
2. **`esteira/sistemas.py`**: clientes assíncronos (`httpx.AsyncClient`) idempotentes de provisionamento e revogação para os quatro sistemas simulados da Nimbus (`email`, `github`, `chat`, `nuvem`), com timeout amplo de leitura (`NIMBUS_HTTP_READ_TIMEOUT_S`), retentativa concentrada com prazo por operação (`NIMBUS_RETRY_DEADLINE_S`), captura não abortante de falha terminal (`ok: false`) e auditoria por tentativa na etapa `chamada_sistema` da tabela `trilha`.

### Motivação técnica
O modelo LLM não pode decidir acessos (`G1`) nem coordenar semânticas heterogêneas de duplicidade entre os quatro sistemas (`G3`). Concentrar a política em `esteira/politica.py` e toda a idempotência/retentativa em `esteira/sistemas.py` — **sem `RetryConfig` nos nós do ADK** (`ADR-002`) — permite que as features posteriores (`F02`, `F03`, `F04` e `F05`, inclusive em execução paralela) consumam primitivas testáveis, determinísticas e com zero entradas `efeito == "duplicado"` sob falhas `503`, `504` (`grava_e_falha`) e atrasos `lento`.

### Escopo

**Incluído (`Included`):**
- `esteira/politica.py` com `gerar_email`, `carregar_politica`, `calcular_plano_acessos` e `listar_universo_revogacao` lendo apenas `dados/politica.json`, sem importar `nimbus` nem acessar `dados/diretorio.json`.
- `esteira/sistemas.py` com cliente HTTP assíncrono (`ClienteSistemas`) e funções/métodos de provisionamento e revogação nos 4 sistemas (`email`, `github`, `chat`, `nuvem`).
- Política de timeout (`connect=10.0`, `read=NIMBUS_HTTP_READ_TIMEOUT_S`, `write=10.0`, `pool=10.0`), retentativa por prazo individual de recurso (`NIMBUS_RETRY_DEADLINE_S`) em `503`, `504`, `429` e erros de transporte (exceto `ReadTimeout` no `POST /nuvem/papeis`), backoff exponencial com jitter (`0.25s..2.5s`, configurável para testes) e falha imediata em `4xx` não retentáveis (`400`/`422`).
- Preservação de `Idempotency-Key: "{pedido_id}:chat:{canal}:{email}"` no `POST` do Chat e verificação obrigatória `GET /nuvem/papeis?email=...` antes de todo `POST` na Nuvem.
- Gravação de exatamente um evento `chamada_sistema` na tabela `trilha` (`esteira/db.py`) para cada tentativa HTTP (sucesso ou erro), retornando resultado estruturado (`ok: bool`, recursos confirmados e erros) sem lançar exceções não tratadas.
- Suíte de testes unitários com `httpx.MockTransport` e integração caixa-preta contra subprocesso `uv run nimbus-sistemas` em `tests/test_f01_*.py` (zero `import nimbus`).

**Excluído (`Excluded`):**
- Cliente MCP do diretório, agente extrator Gemini e `ModelRetryPlugin`, pertencentes a `F02`.
- Grafo `Workflow` do ADK, `JoinNode`, `RequestInput` e rotas HTTP de mutação em `esteira/api.py`, pertencentes a `F03`–`F05`.
- `AuditPlugin` do ADK e bateria E2E completa de 12 passos, pertencentes a `F06`.
- Qualquer alteração em `dados/`, `nimbus/` ou `testes/`.

---

## 2. Impacto na Arquitetura

### Componentes afetados
- **Motor de Política (`esteira/`):** `esteira/politica.py` (Novo)
- **Clientes HTTP dos Sistemas (`esteira/`):** `esteira/sistemas.py` (Novo)
- **Consumo de Fundação (`F00`):** `esteira/config.py`, `esteira/db.py` (`registrar_trilha`), `esteira/modelos.py` (sem modificações)
- **Dados Estáticos (somente leitura):** `dados/politica.json` (intocado)
- **Testes (`tests/`):** `tests/test_f01_politica_sistemas.py`, `tests/test_f01_sistemas_integracao.py` (Novos)

### Diagrama de Componentes e Fluxo

```mermaid
graph TD
    POLJSON["dados/politica.json (somente leitura)"] --> POL["esteira/politica.py"]
    CFG["esteira/config.py (F00)"] --> SIS["esteira/sistemas.py"]
    DB["esteira/db.py :: registrar_trilha (F00)"] --> TRILHA["var/esteira.db :: trilha"]

    SIS --> |"POST /email/contas (201|409) / DELETE (204|404)"| NS["nimbus-sistemas (:8100)"]
    SIS --> |"PUT /github/times/... (200) / GET+DELETE"| NS
    SIS --> |"POST + Idempotency-Key / GET+DELETE"| NS
    SIS --> |"GET /nuvem/papeis -> POST (sem retry em ReadTimeout) / DELETE"| NS
    SIS --> |"1 linha chamada_sistema por tentativa HTTP"| DB

    POL -. "Consumido por F02, F03, F05" .-> CONSUMO1["F02 / F03 / F05"]
    SIS -. "Consumido por F03, F04, F05" .-> CONSUMO2["F03 / F04 / F05"]
```

---

## 3. Decisões Técnicas

| Decisão | Abordagem Escolhida | Alternativa Considerada | Trade-off | Referência |
| --- | --- | --- | --- | --- |
| Ponto único de retentativa e timeout | Concentrar retentativa exponencial com jitter (`0.25s..2.5s`) por **recurso individual** em `esteira/sistemas.py` com `read=NIMBUS_HTTP_READ_TIMEOUT_S` (`120s`) e prazo `NIMBUS_RETRY_DEADLINE_S` (`180s`), sem `RetryConfig` nos `@node` | Delegar retentativa ao `RetryConfig` do ADK ou usar timeout curto padrão (`5s`) do `httpx` | Exige laço explícito de retry e controle de relógio (`time.monotonic()`) no cliente HTTP, mas evita reexecução duplicada na Nuvem e falhas prematuras no modo `lento < 120s` | `ADR-002` |
| Proteção na Nuvem contra `504` e `ReadTimeout` | Exigir `GET /nuvem/papeis?email=...` bem-sucedido antes de **todo** `POST /nuvem/papeis` (repetindo apenas o `GET` se falhar), e abortar imediatamente com `ok: false` em caso de `ReadTimeout` no `POST` | Repetir `POST /nuvem/papeis` após `ReadTimeout` ou criar e remover duplicados depois com `DELETE` | Um `ReadTimeout` real (`>= 120s`) no `POST` da Nuvem encerra a operação como falha terminal em vez de tentar novamente, garantindo estritamente zero `efeito == "duplicado"` em `/admin/registro` | `ADR-002` |
| Captura não abortante de erros terminais | Métodos de sistema retornam objeto estruturado (`ResultadoSistema`) com `ok: bool`, itens confirmados e erros em vez de levantar exceção | Propagar `httpx.HTTPError` ou exceção de deadline para o grafo ADK | O caller (`Workflow` em `F03`–`F05`) deve inspecionar `resultado.ok`, mas irmãos paralelos terminam suas tentativas e registram 100% das chamadas na `trilha` antes do `JoinNode` | `ADR-002` |
| Injeção de transporte/cliente e caminho da política | Permitir injeção opcional de `httpx.AsyncClient`/`transport`, parâmetros de backoff/deadline e `politica_path`/`db_path` em `ClienteSistemas` e `politica.py` | Instanciar cliente HTTP global fixo com `time.sleep` rígido de `180s` | Adiciona poucos parâmetros com valores padrão derivados de `Config`, tornando testes com `httpx.MockTransport` determinísticos em milissegundos sem monkeypatching invasivo | `ADR-002`, `ADR-005` |

---

## 4. Visão Geral dos Componentes

### Backend (`esteira/`)

| Arquivo | Novo/Modificado | Propósito | Responsabilidades Chave |
| --- | --- | --- | --- |
| `esteira/politica.py` | Novo | Motor determinístico de identidade e política de acessos | Normalizar nomes (`NFKD` ASCII lowercase) para `<primeiro>.<ultimo>@nimbus.dev`; carregar `dados/politica.json` (sem tocar em `diretorio.json` nem importar `nimbus`); somar `todos + por_time[time] + por_nivel[nivel]` mantendo ordem e sem duplicatas; separar `nao_sensiveis` de `sensiveis`; calcular união completa (`todos`, `por_time`, `por_nivel`, `sensiveis`) para revogação no desligamento |
| `esteira/sistemas.py` | Novo | Cliente HTTP assíncrono idempotente e auditável dos 4 sistemas | Configurar `httpx.AsyncClient` (`read=120s` padrão); executar loop de retry por operação até `NIMBUS_RETRY_DEADLINE_S` em `503`/`504`/`429`/transporte; aplicar regras específicas de `email`, `github`, `chat` (`Idempotency-Key`) e `nuvem` (`GET` prévio e bloqueio de retry pós-`ReadTimeout` em `POST`); gravar exatamente 1 linha `chamada_sistema` por tentativa HTTP via `esteira/db.registrar_trilha`; retornar `ResultadoSistema` (`ok`, `sistema`, `confirmados`, `erros`) |

### Testes (`tests/`)

| Arquivo | Novo/Modificado | Propósito | Responsabilidades Chave |
| --- | --- | --- | --- |
| `tests/test_f01_politica_sistemas.py` | Novo | Testes unitários rápidos do motor de política e regras de retry/idempotência | Exercitar `gerar_email`, `calcular_plano_acessos`, `listar_universo_revogacao` e todos os ramos HTTP de `esteira/sistemas.py` via `httpx.MockTransport` e SQLite em `tmp_path` |
| `tests/test_f01_sistemas_integracao.py` | Novo | Integração caixa-preta contra `uv run nimbus-sistemas` | Subir `nimbus-sistemas` em subprocesso (zero `import nimbus`), injetar `grava_e_falha` (`504`), `indisponivel` (`503`) e `lento` via `POST /admin/falhas`, validar `/admin/estado`, zero `efeito == "duplicado"` em `/admin/registro` e trilha `chamada_sistema` no SQLite |

---

## 5. Contratos de Interfaces Programáticas

Como `F01` não adiciona rotas em `esteira/api.py`, seu contrato externo para `F02`–`F05` é exclusivamente programático (além do protocolo HTTP com o simulador `:8100`).

### Interface 1: `esteira/politica.py`

#### `gerar_email(nome_completo: str) -> str`
- Normaliza `nome_completo` com `unicodedata.normalize("NFKD", ...)` removendo marcas combinantes, quebra em tokens por espaço em branco, extrai o primeiro e o último token em ASCII alfanumérico/minúsculo (rejeitando string vazia ou com menos de 2 tokens válidos via `ValueError`) e retorna `f"{primeiro}.{ultimo}@nimbus.dev"`.

#### `ConjuntoAcessos` & `PlanoAcessos` (modelos Pydantic ou dataclasses imutáveis)
| Campo | Tipo | Descrição |
| --- | --- | --- |
| `nao_sensiveis.email` | `bool` | Indica se conta de e-mail corporativo deve ser criada |
| `nao_sensiveis.times_github` | `list[str]` | Times GitHub fora de `sensiveis.times_github`, em ordem determinística |
| `nao_sensiveis.canais` | `list[str]` | Canais de chat a provisionar (`todos + por_time + por_nivel`, sem repetição) |
| `nao_sensiveis.papeis_nuvem` | `list[str]` | Papéis na nuvem fora de `sensiveis.papeis_nuvem` |
| `sensiveis.times_github` | `list[str]` | Times GitHub pertencentes a `politica["sensiveis"]["times_github"]` (ex.: `["infraestrutura"]`) |
| `sensiveis.papeis_nuvem` | `list[str]` | Papéis pertencentes a `politica["sensiveis"]["papeis_nuvem"]` (ex.: `["deploy-producao"]`) |
| `sensiveis.descricoes` | `list[str]` | Lista formatada para exposição em pendência de aprovação (ex.: `["github: infraestrutura", "nuvem: deploy-producao"]`) |

**Exemplo de saída para `calcular_plano_acessos(time="plataforma", nivel="senior")`:**
```json
{
  "nao_sensiveis": {
    "email": true,
    "times_github": ["plataforma"],
    "canais": ["geral", "avisos", "plataforma"],
    "papeis_nuvem": ["leitura-basica", "infra-leitura", "deploy-homolog"]
  },
  "sensiveis": {
    "times_github": ["infraestrutura"],
    "papeis_nuvem": ["deploy-producao"],
    "descricoes": ["github: infraestrutura", "nuvem: deploy-producao"]
  }
}
```
- **Erros:** `ValueError` se `time` não existir em `por_time` ou `nivel` não existir em `por_nivel` de `dados/politica.json`.

#### `listar_universo_revogacao(politica_path=None) -> UniversoRevogacao`
| Campo | Tipo | Descrição |
| --- | --- | --- |
| `times_github` | `list[str]` | União sem repetições de `times_github` em `todos`, todos os itens de `por_time`, `por_nivel` e `sensiveis` (`["pagamentos", "risco", "plataforma", "infraestrutura", "dados"]` para `dados/politica.json`) |
| `canais` | `list[str]` | União sem repetições de `canais` em `todos`, `por_time`, `por_nivel` e `sensiveis` (`["geral", "avisos", "pagamentos", "risco", "plataforma", "dados"]`) |
| `papeis_nuvem` | `list[str]` | União sem repetições de `papeis_nuvem` em `todos`, `por_time`, `por_nivel` e `sensiveis` |

### Interface 2: `esteira/sistemas.py`

#### `ResultadoSistema`
| Campo | Tipo | Descrição |
| --- | --- | --- |
| `ok` | `bool` | `True` somente quando 100% dos recursos solicitados naquele sistema foram confirmados; `False` em falha terminal ou estouro de deadline |
| `sistema` | `Literal["email", "github", "chat", "nuvem"]` | Identificador do sistema |
| `confirmados` | `list[str]` | Recursos efetivamente criados ou revogados no formato `"<sistema>: <alvo>"` (ex.: `"chat: geral"`, `"nuvem: deploy-homolog"`), mesmo quando `ok=False` em item subsequente |
| `erros` | `list[str]` | Descrições das falhas terminais encontradas (vazia quando `ok=True`) |

#### Regras de Operação por Sistema (`ClienteSistemas`)

| Sistema | Provisionamento | Revogação | Regras de Idempotência e Retry |
| --- | --- | --- | --- |
| `email` | `POST /email/contas` `{"email": email}` (`201`, `409` → sucesso) | `DELETE /email/contas/{email}` (`204`, `404` → sucesso) | Repete `503`/`504`/`429`/transporte dentro de `deadline_s`; falha imediata em `400`/`422` |
| `github` | `PUT /github/times/{time}/membros/{email}` (`200` → sucesso) | `GET /github/times/{time}/membros` → se `email` presente, `DELETE .../membros/{email}` (`204` → sucesso) | Repete `GET` e `PUT`/`DELETE` em `503`/`504`/`429`/transporte dentro de `deadline_s` por time |
| `chat` | `POST /chat/canais/{canal}/membros` `{"email": email}` com `Idempotency-Key: "{pedido_id}:chat:{canal}:{email}"` (`201`, `200` → sucesso) | `GET /chat/canais/{canal}/membros` → se `email` em `registros`, `DELETE .../membros/{email}` (`204` → sucesso) | Mantém exatamente a mesma `Idempotency-Key` em toda retentativa pós-`503`/`504`/transporte do mesmo `(pedido_id, canal, email)` |
| `nuvem` | **Antes de todo `POST`**: `GET /nuvem/papeis?email={email}`. Se `papel` ausente, `POST /nuvem/papeis` `{"email": email, "papel": papel}` (`201` → sucesso). Se presente, omite `POST` (`ja_existia`) | `GET /nuvem/papeis?email={email}` → para cada item `atribuicao` da pessoa, `DELETE /nuvem/papeis/{id}` (`204`, `404` → sucesso) | Se `GET` falhar, repete **apenas `GET`**; nunca envia `POST` sem `GET` bem-sucedido; `ReadTimeout` no `POST` aborta sem segundo `POST` (`ok=False`) |

**Exemplo de JSON gravado em `trilha.detalhe_json` (`etapa = "chamada_sistema"`):**
```json
{
  "sistema": "chat",
  "operacao": "adicionar_membro",
  "alvo": "geral:renata.duarte@nimbus.dev",
  "tentativa": 2,
  "status": 200,
  "efeito": "ja_existia",
  "erro": null,
  "idempotency_key": "ped-123:chat:geral:renata.duarte@nimbus.dev"
}
```
Em caso de erro de transporte/timeout antes de receber status HTTP (ex.: `ReadTimeout` ambíguo em `POST /nuvem/papeis`):
```json
{
  "sistema": "nuvem",
  "operacao": "atribuir_papel",
  "alvo": "tiago.prado@nimbus.dev:deploy-homolog",
  "tentativa": 1,
  "status": null,
  "efeito": "nenhum",
  "erro": "read_timeout_ambiguo: POST /nuvem/papeis excedeu 120.0s; retentativa bloqueada"
}
```

---

## 6. Modelo de Dados

A feature `F01` não cria tabelas nem índices novos: consome integralmente a tabela `trilha` criada em `F00` (`esteira/db.py`), gravando via `registrar_trilha(db_path, pedido_id, etapa="chamada_sistema", detalhe=...)`.

**Tabela utilizada: `trilha` (definida em `F00`)**

| Coluna | Tipo SQLite | Uso em `F01` | Observações |
| --- | --- | --- | --- |
| `id` | `INTEGER PRIMARY KEY AUTOINCREMENT` | Ordem cronológica garantida nas consultas `/trilha` | Preenchido automaticamente pelo SQLite (`ADR-003`) |
| `pedido_id` | `TEXT NOT NULL REFERENCES pedidos(id)` | Identificador do pedido em processamento | Em produção existe previamente na tabela `pedidos` |
| `horario` | `TEXT NOT NULL` | Timestamp UTC ISO-8601 da tentativa | Gerado por `registrar_trilha` ao concluir cada tentativa |
| `etapa` | `TEXT NOT NULL` | Valor fixo `"chamada_sistema"` | Permite filtrar chamadas aos sistemas sem duplicação |
| `detalhe_json` | `TEXT NOT NULL` | JSON serializado com `sistema`, `operacao`, `alvo`, `tentativa`, `status`, `efeito`, `erro` | Exatamente 1 registro por tentativa HTTP (sucesso ou falha) |

---

## 7. Estratégia de Testes

Todos os testes vivem em `tests/`, sem jamais importar `nimbus` (`import nimbus`, `from nimbus ...`, `importlib`) nem ler `dados/diretorio.json`.

### Estrutura de Arquivos de Teste

| Arquivo | Tipo | Alvo | Objetivo de Cobertura |
| --- | --- | --- | --- |
| `tests/test_f01_politica_sistemas.py` | Unitário | `esteira/politica.py`, `esteira/sistemas.py` | Regras `R02`/`R03`/`G1`/`G5`, erros em `4xx` não retentáveis, `ReadTimeout` ambíguo na Nuvem, falha no `GET` prévio da Nuvem, deadline curto por operação, backoff, e auditoria `chamada_sistema` em SQLite |
| `tests/test_f01_sistemas_integracao.py` | Integração caixa-preta (HTTP) | `esteira/sistemas.py` contra `uv run nimbus-sistemas` | Fluxo completo de provisionamento e revogação sob `503 indisponivel`, `504 grava_e_falha` nos **4 sistemas** e modo `lento`, validando `/admin/estado` e ausência de `efeito == "duplicado"` em `/admin/registro` |

### Funções de Teste Previstas

**`tests/test_f01_politica_sistemas.py`:**

| Função | Descrição | Asserções |
| --- | --- | --- |
| `test_gerar_email_normaliza_acentos_e_rejeita_invalido` | Testa `"Tiago Prado"`, `"José Antônio da Conceição"`, `"Ágata Araújo"` e string de 1 palavra | Produz `<primeiro>.<ultimo>@nimbus.dev` minúsculo sem acentos; levanta `ValueError` com menos de 2 tokens |
| `test_calcular_plano_acessos_todos_times_e_niveis` | Valida soma determinística e separação `nao_sensiveis`/`sensiveis` contra `dados/politica.json` | `plataforma` + `senior` separa `github: infraestrutura` e `nuvem: deploy-producao`; `pagamentos` + `junior` tem `sensiveis` vazio; time/nível inválido levanta `ValueError` |
| `test_listar_universo_revogacao_une_todos_blocos` | Compara saída com união manual de `todos`, `por_time`, `por_nivel` e `sensiveis` de `dados/politica.json` | Contém todos os 5 times GitHub e todos os 6 canais de chat sem duplicatas |
| `test_4xx_nao_retentavel_falha_imediato_e_registra_trilha` | Simula `400` e `422` via `httpx.MockTransport` com `trilha` em SQLite | Exatamente 1 tentativa HTTP por erro `400`/`422`, `ok is False`, 1 linha `chamada_sistema` gravada na `trilha` |
| `test_nuvem_read_timeout_no_post_nao_repete_post` | `GET /nuvem/papeis` retorna vazio; `POST /nuvem/papeis` lança `httpx.ReadTimeout` | Exatamente 1 `POST` enviado, zero segundo `POST`, `ok is False`, erro `read_timeout_ambiguo` na `trilha` |
| `test_nuvem_falha_no_get_repete_apenas_get` | `GET /nuvem/papeis` responde `503` duas vezes e `200` na 3ª | `POST` só ocorre após o `GET 200`; zero `POST` enquanto `GET` falha |
| `test_estouro_deadline_por_operacao_retorna_ok_false` | Injeta `503` contínuo com `deadline_s=0.15` e backoff curto | Retorna `ResultadoSistema(ok=False)` sem exceção após tentar dentro do prazo, preservando recursos anteriores confirmados |

**`tests/test_f01_sistemas_integracao.py`:**

| Função | Descrição | Asserções |
| --- | --- | --- |
| `test_provisionamento_504_grava_e_falha_nos_4_sistemas_sem_duplicado` | Sobe `nimbus-sistemas` em porta dedicada, configura `grava_e_falha (1)` nos 4 sistemas via `/admin/falhas` e provisiona usuário sênior de `plataforma` | `ok is True` nos 4 sistemas, `/admin/estado` confere exatamente 1 registro por canal e 1 atribuição por papel, zero entradas `efeito == "duplicado"` em `/admin/registro`, `chat` mostra `200 ja_existia` na retentativa |
| `test_modo_lento_abaixo_do_read_timeout_conclui` | Configura `lento` (`ms=2500`) com `NIMBUS_HTTP_READ_TIMEOUT_S=120` | Provisionamento conclui com `ok is True` e zero `ReadTimeout` |
| `test_desligamento_sob_503_504_nao_afeta_terceiros` | Configura `503`/`504` em `DELETE` e revoga `marcos.vieira@nimbus.dev` usando `listar_universo_revogacao()` | Todos os acessos de Marcos removidos, `priscila.alencar@nimbus.dev` intacta em `/admin/estado`, zero `efeito == "duplicado"` em `/admin/registro`, todas as tentativas na `trilha` |
