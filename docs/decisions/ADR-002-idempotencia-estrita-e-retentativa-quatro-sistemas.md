# ADR-002: Protocolo de Idempotência Estrita, Timeout Amplo e Retentativa por Operação nos Quatro Sistemas

| Campo | Valor |
| --- | --- |
| Status | Aceito |
| Data | 2026-12-22 |
| Regras relacionadas | R05, R07, G3, G5 |
| Decisores | Equipe do Projeto (aprovado na Fase 0) |

## Status

Aceito

## Contexto

Os quatro sistemas simulados em `nimbus/sistemas.py:170-306` tratam duplicidade de maneiras distintas e suportam injeção de falhas (`nimbus/sistemas.py:50-105`): `indisponivel` (`503` com `efeito="nenhum"`), `grava_e_falha` (aplica a mutação real em memória antes de dormir `800 ms` e devolver `504`) e `lento` (soma `ms` aos `800 ms` de escrita). A garantia `G3` (`R05`) exige concluir sem faltas e com zero entradas `efeito == "duplicado"` em `GET /admin/registro` (proibindo criar duplicado e remover depois), enquanto `G5` (`R07`) exige que o desligamento insista sob falha até remover 100% dos acessos da pessoa sem afetar terceiros.

## Decisão

Decidimos concentrar toda a lógica de retentativa e idempotência em **um único lugar** — o cliente HTTP assíncrono `esteira/sistemas.py` (proposto) — **sem usar `RetryConfig` nos `@node` do ADK**, com timeout de leitura amplo (`NIMBUS_HTTP_READ_TIMEOUT_S=120` em `.env.example:15-16`) e laço de retentativa baseado em prazo total (`NIMBUS_RETRY_DEADLINE_S=180`, 3 minutos, com backoff exponencial e jitter limitado a `0.25s..2.5s`) (atendendo `R05`, `R07`, `G3` e `G5`).

**Escopo do prazo (`NIMBUS_RETRY_DEADLINE_S=180`):** o prazo é contabilizado **por operação de um recurso individual** (ex.: criar uma conta de e-mail, adicionar um usuário a um canal, ou atribuir um papel na nuvem), abrangendo todas as leituras `GET` de verificação e tentativas de escrita (`POST`/`PUT`/`DELETE`) daquele recurso específico.

**Regras de retentativa e falha terminal:**
- **Códigos retentáveis:** `503`, `504`, `429` e erros de transporte (conexão recusada, reset, timeout de conexão) são repetidos até concluir ou esgotar o prazo da operação — com a exceção explícita de `ReadTimeout` no `POST /nuvem/papeis` abaixo.
- **Erros não retentáveis (falha imediata):** qualquer outro `4xx` (`400`, `401`, `403`, `404` quando não for sucesso idempotente, `422`) falha imediatamente sem retentativa.
- **Delimitação do modo `lento` e `ReadTimeout` ambíguo na Nuvem:** `NIMBUS_HTTP_READ_TIMEOUT_S=120` protege contra atrasos totais **menores que `120 s`** (somando os `800 ms` base de escrita em `nimbus/sistemas.py:83-94` ao `ms` injetado em `lento`), e **não** contra qualquer atraso arbitrário `>= 120 s`. Na Nuvem, um `ReadTimeout` durante `POST /nuvem/papeis` é ambíguo — um `GET /nuvem/papeis?email=...` vazio logo em seguida não prova que o primeiro `POST` ainda em voo não será aplicado segundos depois. Portanto, em `ReadTimeout` no `POST /nuvem/papeis`, **não repetimos o `POST`**: registramos o timeout ambíguo na trilha e retornamos falha terminal para evitar `efeito == "duplicado"`. (Já `504 grava_e_falha` é determinístico no simulador: `nimbus/sistemas.py:90-94` aplica a mutação antes de responder `504`.)
- **Propagação de falha sem abortar o `Workflow`:** cada ramo paralelo captura o erro terminal da operação e devolve resultado estruturado `{"ok": false, "erro": ..., ...}` em vez de lançar exceção. Assim, os ramos irmãos concluem normalmente (sem cancelamento no meio de um `POST` em voo que ficaria fora da trilha), o `JoinNode` dispara com o resultado real de todos os quatro sistemas e o nó de consolidação grava os acessos efetivamente confirmados, define `situacao = "falhou"` e `pendencia = null` **e garante que nenhuma linha em `pendencias` fique `aberta` no SQLite** (não inserindo pendência `aberta` no Turno 1 ou atualizando qualquer pendência aberta para `cancelada` na mesma transação — conforme [ADR-001](./ADR-001-orquestracao-adk-intake-mcp-e-workflow-paralelo.md) e [ADR-003](./ADR-003-persistencia-sqlite-dual-e-controle-atomico-pendencias.md)).

**Regras por sistema em `esteira/sistemas.py` (proposto):**
- **E-mail (`nimbus/sistemas.py:170-190`)**: `POST /email/contas` trata `201` e `409` (`ja_existia`) como sucesso; `DELETE /email/contas/{email}` trata `204` e `404` como sucesso.
- **GitHub (`nimbus/sistemas.py:200-228`)**: `PUT /github/times/{time}/membros/{email}` (`200`) é naturalmente idempotente; no desligamento, consulta `GET /github/times/{time}/membros` (`0 ms`) antes de chamar `DELETE` apenas onde o e-mail consta (`204`).
- **Chat (`nimbus/sistemas.py:233-274`)**: `POST /chat/canais/{canal}/membros` envia sempre `Idempotency-Key: "{pedido_id}:chat:{canal}:{email}"` (tratando `201` e `200` `ja_existia` como sucesso; no simulador em `nimbus/sistemas.py:240-248`, a chave é gravada em `chaves_chat` mesmo quando a resposta é sobrescrita para `504`); no desligamento, consulta `GET /chat/canais/{canal}/membros` e chama `DELETE` nos canais com registro do e-mail (`204`).
- **Nuvem (`nimbus/sistemas.py:279-306`)**: antes de todo `POST /nuvem/papeis` (inclusive antes de qualquer retentativa pós-`504`), executa `GET /nuvem/papeis?email={email}` (`0 ms`, imune a `/admin/falhas`) e omite o `POST` se o `papel` já estiver atribuído. Se o `GET` falhar, repete **o `GET`** dentro do prazo da operação e **nunca executa `POST` sem uma leitura `GET` bem-sucedida**. No desligamento, lista `GET /nuvem/papeis?email={email}` e remove cada `id` com `DELETE /nuvem/papeis/{id}` (`204` ou `404`).
- **Universo de varredura no desligamento (`G5`)**: a lista de times do GitHub e canais do chat verificados no desligamento vem da união de **todos os blocos de `dados/politica.json`** (`todos`, todos os times em `por_time`, todos os níveis em `por_nivel` e `sensiveis`), não apenas do time atual da pessoa.

## Alternativas consideradas

### Alternativa 1: Usar `RetryConfig` no `@node` do ADK (junto ou no lugar do retry em `esteira/sistemas.py`, proposto)

- **Prós:** Menos código de retentativa manual no cliente HTTP se usado isoladamente.
- **Contras:** Combinado com o prazo de `180 s` do cliente, repetiria o nó inteiro após um erro terminal, multiplicando a espera e contradizendo a semântica de falha terminal (além de repetir operações já concluídas do mesmo sistema); usado isoladamente com timeout padrão de `5 s` do `httpx`, geraria `efeito == "duplicado"` na Nuvem sob `grava_e_falha` (`504`) e abortaria escritas em modo `lento` acima de `4200 ms`.
- **Motivo do descarte:** Retentativa deve existir em um único lugar (`esteira/sistemas.py`, proposto), por recurso individual e com verificação `GET` prévia na Nuvem.

### Alternativa 2: Lançar exceção no ramo para abortar o `Workflow` em falha terminal

- **Prós:** Menos lógica de agregação `ok: false` nos nós `JoinNode` e consolidador.
- **Contras:** No `google-adk==2.2.0`, uma exceção em um ramo faz o `Workflow` cancelar as tarefas irmãs em voo (`ADR-001`), podendo deixar um `POST` já despachado ser aplicado no simulador sem registro correspondente na trilha nem no estado consolidado do pedido.
- **Motivo do descarte:** Compromete a consistência entre estado real dos sistemas e trilha de auditoria (`R08`).

### Alternativa 3: Disparar `POST` livremente sob falha e executar limpeza (`DELETE`) de duplicados ao final

- **Prós:** Simplifica o caminho de escrita durante falhas `504`.
- **Contras:** Deixa entradas com `efeito == "duplicado"` gravadas permanentemente em `GET /admin/registro` (`nimbus/sistemas.py:248` e `nimbus/sistemas.py:284`).
- **Motivo do descarte:** Explicitamente proibido pela garantia `G3` do desafio (*"nenhuma chamada no registro dos sistemas pode ter efeito duplicado; criar o repetido e limpar depois não vale"*).

## Consequências

**Positivas**

- Elimina `efeito == "duplicado"` nos quatro sistemas sob `503`, `504` (`grava_e_falha`), atrasos `lento` menores que `120 s` e até sob `ReadTimeout` ambíguo na Nuvem.
- Retentativa em ponto único (`esteira/sistemas.py`, proposto) sem `RetryConfig` evita multiplicação inesperada de esperas e reexecução de recursos já concluídos.
- Capturar erro terminal como `ok: false` garante que irmãos terminem e registrem tudo na trilha antes de encerrar o pedido como `situacao = "falhou"` sem pendência aberta no SQLite.

**Negativas**

- Cada atribuição de papel na Nuvem realiza ao menos um `GET /nuvem/papeis?email=...` adicional antes do `POST` (custo desprezível de `0 ms` no simulador, mas visível como leitura em `/admin/registro`).
- Sob indisponibilidade total permanente do simulador, uma operação individual pode aguardar até `NIMBUS_RETRY_DEADLINE_S` (`180 s`) antes de retornar `ok: false` (parametrizável para milissegundos nos testes unitários).
- Um `ReadTimeout` real (`>= 120 s`) durante `POST /nuvem/papeis` resulta deliberadamente em `situacao = "falhou"` em vez de tentar novo `POST`, priorizando zero duplicidade sobre conclusão automática.

**Trade-off aceito:** Aceitamos uma leitura `GET` prévia por papel na Nuvem e falhar de forma segura em um `ReadTimeout` ambíguo de `POST` na Nuvem (`>= 120 s`) em troca de garantia estrita de zero duplicidade (`G3`), consistência da trilha e conclusão resiliente sob `503`/`504` (`G5`).

## Estratégia de prova

- **Testes unitários com `httpx.MockTransport` em `tests/test_f01_sistemas.py` (proposto)**:
  1. `503` repetido, `429` e erro de conexão até sucesso e até esgotamento controlado do deadline **por operação**.
  2. Outros `4xx` (`400`, `422`) falhando imediatamente na 1ª tentativa (sem retry), preservando `409` como sucesso no `POST` de e-mail e `404` como sucesso nos `DELETE` de e-mail/nuvem.
  3. Na Nuvem: falha no `GET /nuvem/papeis?email=...` repetindo apenas o `GET` (zero `POST` enviado enquanto o `GET` falhar).
  4. Na Nuvem: `ReadTimeout` simulado no `POST /nuvem/papeis` **não** disparando segundo `POST` e retornando `ok: false`.
  5. `DELETE` com `503` e `504` nos quatro sistemas e varredura de desligamento cobrindo todos os blocos de `dados/politica.json`.
- **Testes de integração caixa-preta** subindo `uv run nimbus-sistemas` como subprocesso (sem `import nimbus`) e injetando falhas via `POST /admin/falhas`:
  1. `grava_e_falha` (`504`) em **cada um dos quatro sistemas** (`email`, `github`, `chat` e `nuvem`), comprovando especialmente no `chat` que a `Idempotency-Key` é preservada no simulador após `504` (segunda chamada retorna `200 ja_existia`, zero `duplicado`).
  2. `indisponivel` (`503`) e `grava_e_falha` (`504`) em `DELETE` durante desligamento nos quatro sistemas.
  3. Modo `lento` menor que o timeout de leitura (`ex.: ms=5500` com `read=120s`, provando ausência de `ReadTimeout` prematuro).
  4. Validação com `uv run nimbus-verificar` e zero entradas `efeito == "duplicado"` em `GET /admin/registro`.
- **Teste de falha de ramo no `Workflow` (`tests/test_f03_workflow.py`, proposto)**: confirmar que irmãos concluem e gravam trilha, `JoinNode` dispara, `situacao == "falhou"`, `pendencia == null` e nenhuma linha em `pendencias` permanece `aberta` no SQLite (um `POST /pedidos/{id}/respostas` posterior recebe `409`).

## Questões em aberto

- Nenhuma no momento.

## Referências

- Desafio: `R05`, `R07`, `G3`, `G5`
- Código base verificado: `nimbus/sistemas.py:50-106`, `nimbus/sistemas.py:170-306`, `dados/politica.json:1-22`, `.env.example:14-16`
- Documentos relacionados: [ADR-001](./ADR-001-orquestracao-adk-intake-mcp-e-workflow-paralelo.md) · [ADR-003](./ADR-003-persistencia-sqlite-dual-e-controle-atomico-pendencias.md) · [AGENTS](../../AGENTS.md)
