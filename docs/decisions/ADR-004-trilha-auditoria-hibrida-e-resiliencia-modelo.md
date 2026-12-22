# ADR-004: Trilha de Auditoria Híbrida com Dono Único por Evento e Resiliência de Modelo Gemini

| Campo | Valor |
| --- | --- |
| Status | Aceito |
| Data | 2026-12-22 |
| Regras relacionadas | R01, R08 |
| Decisores | Equipe do Projeto (aprovado na Fase 0) |

## Status

Aceito

## Contexto

O requisito de auditoria (`R08`) exige o uso de plugins/callbacks do ADK para registrar o que aconteceu no pedido e expor a linha do tempo ordenada em `GET /pedidos/{pedido_id}/trilha`, contendo pedido extraído, perguntas e respostas do RH, decisão do gestor e cada chamada aos sistemas com resultado. Entretanto, no `google-adk==2.2.0`, `BasePlugin` não possui callback de saída de `@node` determinístico e o `output` estruturado do `Agent` é populado fora dos callbacks internos do modelo. Adicionalmente, modelos menores ou em fim de ciclo (`gemini-2.5-flash` depreciado em Dez/2026 redirecionando para `gemini-3.5-flash-lite`) podem devolver resposta vazia após chamada de ferramenta MCP, inverter `cargo` e `nivel` ou preencher um `nivel` omitido pelo RH (`R01`), e a compatibilidade de modelos mais novos (como `gemini-3.8-flash` ou `gemini-4-hydrogen`) com `output_schema` + `McpToolset` no `google-adk==2.2.0` ainda precisa ser medida cedo.

## Decisão

Decidimos combinar plugins nativos `BasePlugin` do ADK em `esteira/plugins.py` (proposto) — `AuditPlugin` e `ModelRetryPlugin` — com gravação explícita nos módulos determinísticos e no cliente HTTP na mesma tabela `trilha` de `var/esteira.db`, gerando o `pedido_id` **antes** da primeira chamada ao `Agent` e atribuindo **um único responsável por tipo de evento** para evitar lacunas e duplicidades (**atendendo `R01` e `R08`**).

**Matriz de responsabilidade única na tabela `trilha` (zero duplicação):**
- **`AuditPlugin` (`esteira/plugins.py`, proposto)**: grava exclusivamente as invocações de ferramentas MCP disparadas pelo `Agent` via `McpToolset` (`mcp_tool_agente`), correlacionadas ao `pedido_id` pré-gerado por `ContextVar`.
- **`ModelRetryPlugin` (`esteira/plugins.py`, proposto)**: grava tentativas e falhas do modelo (`modelo_retry`, `modelo_erro`).
- **Guarda MCP em código (`esteira/diretorio.py`, proposto)**: grava explicitamente as consultas MCP diretas feitas pelo código (`mcp_validacao_codigo`), pois elas não passam pelo `AuditPlugin`.
- **Cliente HTTP (`esteira/sistemas.py`, proposto)**: grava cada tentativa individual aos quatro sistemas (`chamada_sistema`, com sistema, operação, alvo, status HTTP e efeito/erro).
- **Aplicação e nós determinísticos (`esteira/api.py`, `esteira/agente.py`, `esteira/workflow.py`, propostos)**: gravam os marcos de domínio (`pedido_recebido`, `pedido_extraido`, `pendencia_rh_aberta`, `resposta_rh_recebida`, `pendencia_reaberta`, `acessos_calculados`, `pendencia_aprovacao_aberta`, `decisao_gestor`, `pedido_concluido`, `pedido_falhou`).

**Limites explícitos da validação de `R01` (sem falsa "blindagem"):**
- Validar `time`, `cargo`, `nivel` e colaborador no servidor MCP prova apenas que o valor **existe** no diretório — **não** prova que o RH o mencionou no texto. Se o RH omitir o nível e o modelo preencher `pleno` por conta própria, o MCP aprovaria um dado inventado.
- Portanto, além da conferência de existência via MCP, `esteira/diretorio.py` (proposto) exige **evidência textual explícita com palavra inteira (`\b`)** no conjunto das mensagens do RH (texto inicial + respostas `dado_faltante`) para **`nivel`**, aceitando variações comuns sem acento e em minúsculas (`junior`/`júnior`/`jr`, `pleno`/`plena`/`pl`, `senior`/`sênior`/`sr`), mas **ignorando tratamentos honoríficos como `"Sr."` / `"Sr"` / `"Sra."` antes de nome próprio** (para que `"Admissão do Sr. Rodrigo"` não vire `senior`). Na ausência de menção válida, o campo é tratado como ausente e gera pendência `dado_faltante`.

**Limites do `ModelRetryPlugin` e resposta da API em falha do modelo:**
- **Teto de tentativas:** no máximo **2 retentativas** (3 chamadas ao modelo no total) exclusivamente para resposta vazia/malformada pós-tool, erro transitório (`5xx`/timeout de rede) ou **`429` de limite por minuto (RPM/TPM)**, aguardando nesse caso o atraso indicado pela API (`RetryInfo`/`retry-after`) antes de tentar novamente.
- **Erros sem retentativa (falha imediata):** **`429` de cota diária esgotada** (`PerDay` / daily quota) e `4xx` não retentáveis (`400`, `401`, `403`) — cada repetição também consome cota.
- **Resposta da API quando o modelo falha de vez:**
  - Em **`POST /pedidos`** (nenhuma escrita externa realizada): registra `pedido_falhou` na trilha, persiste `pedidos.situacao = 'falhou'` com `pendencia = null` e devolve o envelope de 5 campos (`situacao = 'falhou'`).
  - Em **`POST /pedidos/{pedido_id}/respostas`** de **`dado_faltante`** (nenhuma escrita externa realizada): reabre a pendência conforme [ADR-003](./ADR-003-persistencia-sqlite-dual-e-controle-atomico-pendencias.md) (`status = 'aberta'`), registra `pendencia_reaberta` na trilha e responde HTTP `503` (permitindo reenvio pelo RH quando o modelo/cota normalizar, mantendo `GET /pedidos/{id}` em `aguardando_resposta`).

**Estratégia de `GEMINI_MODEL` e `.env.example`:**
- O valor de `GEMINI_MODEL` em `.env.example:4-8` **deve ser fixado no modelo exato com que os 12 passos completos do avaliador forem aprovados** (nunca um modelo apenas de desenvolvimento e nunca `gemini-2.5-*`, depreciado em Dez/2026 com redirecionamento para `gemini-3.5-flash-lite`), pois o avaliador copia `.env.example` para `.env` e preenche apenas a chave.
- Durante o desenvolvimento iterativo local podemos sobrescrever `GEMINI_MODEL` apenas no `.env` local (ex.: `gemini-3.5-flash-lite`), preservando a cota do modelo de validação.
- Antes de fechar `F02`, executar teste precoce do modelo candidato (`gemini-3.8-flash` ou `gemini-4-hydrogen`) junto ao `google-adk==2.2.0` com `output_schema` + `McpToolset`, medindo latência e confiabilidade. No `gemini-4-hydrogen`, como o raciocínio padrão é `high`, medir a latência e avaliar `low` antes de adotá-lo como padrão.

## Alternativas consideradas

### Alternativa 1: Construir a trilha exclusivamente pelos callbacks de `BasePlugin` do ADK

- **Prós:** Centraliza 100% das escritas de auditoria dentro de uma única subclasse de `BasePlugin`.
- **Contras:** No `google-adk==2.2.0`, `BasePlugin` não recebe eventos de tentativas HTTP internas (`503`/`504`), não enxerga consultas MCP feitas diretamente pelo código fora do `McpToolset` e não recebe diretamente o objeto `output_schema` validado após `process_llm_agent_output`, deixando lacunas nos itens obrigatórios de `R08`.
- **Motivo do descarte:** Produz trilha incompleta frente aos itens exigidos em `GET /pedidos/{pedido_id}/trilha`.

### Alternativa 2: Gravar a trilha apenas manualmente nas rotas HTTP sem usar `BasePlugin` do ADK

- **Prós:** Implementação direta apenas na camada FastAPI/repositório.
- **Contras:** Não captura automaticamente as invocações de ferramentas MCP realizadas pelo `Agent` durante a extração e deixa de aplicar os conceitos de hooks e plugins do ADK exigidos pelo desafio, além de não proteger o runtime contra resposta vazia pós-tool do LLM.
- **Motivo do descarte:** Descumpre o requisito arquitetural de utilizar plugins/callbacks do ADK para observabilidade e resiliência do agente.

### Alternativa 3: Confiar apenas na existência de `nivel` no diretório MCP (sem checagem no texto do RH)

- **Prós:** Menos código de validação textual em `esteira/diretorio.py` (proposto).
- **Contras:** Se o RH omitir o nível e o modelo inventar `pleno`, o MCP confirma que `pleno` existe e o sistema provisiona acessos indevidos sem perguntar ao RH (`R01`).
- **Motivo do descarte:** Não impede alucinação silenciosa de um campo crítico para o cálculo de acessos sensíveis (`deploy-producao` para `senior`).

## Consequências

**Positivas**

- Matriz de dono único elimina eventos duplicados e cobre também consultas MCP diretas do código e chamadas anteriores à extração (com `pedido_id` pré-gerado).
- A checagem textual explícita de `nivel` fecha a brecha mais perigosa de alucinação de campo válido no MCP (`R01`).
- Teto de 2 retentativas e parada imediata em cota diária esgotada protegem a cota do Google AI Studio e evitam loops silenciosos.
- Fixar em `.env.example` o modelo efetivamente aprovado nos 12 passos alinha o ambiente do avaliador com o que foi validado.

**Negativas**

- A checagem textual de `nivel` pode exigir ajuste fino se surgir uma gíria ou abreviação fora do mapa previsto (melhor perguntar uma vez a mais ao RH do que provisionar nível errado).
- A combinação de `output_schema` + `McpToolset` + modelo mais novo no `google-adk==2.2.0` adiciona um gate explícito de compatibilidade e latência no início de `F02`.
- Requer disciplina para que cada módulo grave apenas os tipos de etapa sob sua responsabilidade na tabela `trilha`.

**Trade-off aceito:** Aceitamos manter uma matriz explícita de responsabilidade por etapa na tabela `trilha` e exigir menção textual de `nivel` (mesmo que isso eventualmente pergunte ao RH diante de abreviação rara) em troca de trilha completa sem duplicações, proteção real contra `nivel` inventado e consumo previsível de cota.

## Estratégia de prova

- **Gate precoce de compatibilidade modelo × ADK 2.2.0 (início de `F02`)**: script/teste real com `GOOGLE_API_KEY` verificando `Agent` + `output_schema` + `McpToolset` no `google-adk==2.2.0` com o modelo candidato (`gemini-3.8-flash` ou `gemini-4-hydrogen`, comparando latência e raciocínio `low` se aplicável).
- **Testes unitários em `tests/test_f02_plugins.py`, `tests/test_f02_agente_mcp.py` e `tests/test_f06_auditoria.py` (propostos)**:
  1. `ModelRetryPlugin` realizando no máximo 2 retentativas em resposta vazia pós-tool e em `429` por minuto (aguardando o intervalo indicado pela API), e **zero** retentativas em `429` de cota diária esgotada / `400`.
  2. Pedido omitindo nível (incluindo `"Admissão do Sr. Rodrigo Salles"` para validar que o tratamento `"Sr."` é ignorado) onde o stub do LLM devolve `nivel="pleno"` ou `"senior"` sendo barrado pela checagem textual e gerando `dado_faltante`; variações `"sr"`, `"sênior"`, `"jr"` e `"plena"` em palavra inteira sendo aceitas.
  3. Falha permanente do modelo em `POST /pedidos` devolvendo envelope com `situacao == "falhou"` e em `POST /respostas` (`dado_faltante`) reabrindo a pendência e respondendo HTTP `503`.
  4. `pedido_id` presente desde o primeiro evento `mcp_tool_agente` e ausência de eventos duplicados entre `AuditPlugin`, `esteira/diretorio.py` (proposto) e `esteira/sistemas.py` (proposto).
- **Verificação E2E (`scripts/e2e/steps/60-fluxo-avaliador.sh`, proposto)**: executar os 12 passos com o exato valor de `GEMINI_MODEL` gravado em `.env.example` e conferir `GET /pedidos/{id}/trilha` antes e depois do reinício da API.

## Questões em aberto

- Com `GOOGLE_API_KEY` preenchida em `.env`, medir cota e latência de `gemini-3.8-flash` e `gemini-4-hydrogen` (avaliando `thinking_level=low`) com `google-adk==2.2.0` + `output_schema` + `McpToolset` no início de `F02`, e confirmar o valor final de `GEMINI_MODEL` em `.env.example` antes da validação dos 12 passos.

## Referências

- Desafio: `R01`, `R08`
- Código base verificado: `.env.example:4-8`, `nimbus/diretorio_mcp.py`
- Documentos relacionados: [ADR-003](./ADR-003-persistencia-sqlite-dual-e-controle-atomico-pendencias.md) · [AGENTS](../../AGENTS.md)
