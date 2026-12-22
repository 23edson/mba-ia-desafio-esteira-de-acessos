# ADR-002: Protocolo de Idempotência Estrita, Timeout Amplo e Retentativa por Prazo nos Quatro Sistemas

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

Decidimos implementar em `esteira/sistemas.py` (proposto) um protocolo HTTP assíncrono idempotente específico por recurso combinado com timeout de leitura amplo (`NIMBUS_HTTP_READ_TIMEOUT_S=120` em `.env.example:15-16`) e laço de retentativa baseado em prazo total de minutos (`NIMBUS_RETRY_DEADLINE_S=180`, 3 minutos, com backoff exponencial e jitter limitado a `0.25s..2.5s`), mantendo `RetryConfig` nos nós do ADK apenas como rede de segurança externa (atendendo `R05`, `R07`, `G3` e `G5`). Se o prazo `NIMBUS_RETRY_DEADLINE_S` se esgotar sem sucesso, o cliente lança erro terminal de indisponibilidade que aborta o `Workflow` sem disparar `JoinNode`s subsequentes, levando a API a marcar o pedido como `situacao = "falhou"` com `pendencia = null` (conforme [ADR-001](./ADR-001-orquestracao-adk-intake-mcp-e-workflow-paralelo.md) e [ADR-003](./ADR-003-persistencia-sqlite-dual-e-controle-atomico-pendencias.md)).

Regras por sistema em `esteira/sistemas.py` (proposto):
- **E-mail (`nimbus/sistemas.py:170-190`)**: `POST /email/contas` trata `201` e `409` (`ja_existia`) como sucesso; `DELETE /email/contas/{email}` trata `204` e `404` como sucesso.
- **GitHub (`nimbus/sistemas.py:200-228`)**: `PUT /github/times/{time}/membros/{email}` (`200`) é naturalmente idempotente; no desligamento, consulta `GET /github/times/{time}/membros` (`0 ms`) antes de chamar `DELETE` apenas onde o e-mail consta (`204`).
- **Chat (`nimbus/sistemas.py:233-274`)**: `POST /chat/canais/{canal}/membros` envia sempre `Idempotency-Key: "{pedido_id}:chat:{canal}:{email}"` (tratando `201` e `200` `ja_existia` como sucesso); no desligamento, consulta `GET /chat/canais/{canal}/membros` e chama `DELETE` nos canais com registro do e-mail (`204`).
- **Nuvem (`nimbus/sistemas.py:279-306`)**: antes de todo `POST /nuvem/papeis` (inclusive antes de qualquer retentativa pós-`504` ou erro de transporte), executa `GET /nuvem/papeis?email={email}` (`0 ms`, imune a `/admin/falhas`) e omite o `POST` se o `papel` já estiver atribuído; no desligamento, lista `GET /nuvem/papeis?email={email}` e remove cada `id` com `DELETE /nuvem/papeis/{id}` (`204` ou `404`).

## Alternativas consideradas

### Alternativa 1: Usar apenas `RetryConfig` no `@node` do ADK com timeout padrão de 5s do `httpx`

- **Prós:** Menos código no cliente HTTP, delegando toda repetição ao executor de nós do ADK.
- **Contras:** Na Nuvem sob `grava_e_falha` (`504`), repetir o `POST` sem `GET` prévio gera `efeito == "duplicado"`; além disso, o timeout padrão de `5.0s` do `httpx` aborta escritas em modo `lento` acima de `4200 ms` enquanto o servidor ainda processa a mutação, abrindo corrida entre o `GET` da retentativa e o primeiro `POST`, e poucos retries curtos desistem cedo demais em desligamentos com indisponibilidade prolongada.
- **Motivo do descarte:** Quebra `G3` sob `grava_e_falha` e sob `lento`, além de violar a exigência de insistência robusta em `G5`.

### Alternativa 2: Disparar `POST` livremente sob falha e executar limpeza (`DELETE`) de duplicados ao final

- **Prós:** Simplifica o caminho de escrita durante falhas `504`.
- **Contras:** Deixa entradas com `efeito == "duplicado"` gravadas permanentemente em `GET /admin/registro` (`nimbus/sistemas.py:248` e `nimbus/sistemas.py:284`).
- **Motivo do descarte:** Explicitamente proibido pela garantia `G3` do desafio (*"nenhuma chamada no registro dos sistemas pode ter efeito duplicado; criar o repetido e limpar depois não vale"*).

## Consequências

**Positivas**

- Elimina `efeito == "duplicado"` nos quatro sistemas sob `503`, `504` (`grava_e_falha`) e `lento`.
- O timeout de leitura de `120s` evita `ReadTimeout` prematuro com requisição ainda em voo no simulador, preservando a consistência do `GET` prévio na Nuvem.
- O prazo de insistência de `180s` permite absorver dezenas de falhas consecutivas antes de recorrer a `situacao = "falhou"` como último recurso, registrando cada tentativa na trilha.

**Negativas**

- Cada atribuição de papel na Nuvem realiza ao menos um `GET /nuvem/papeis?email=...` adicional antes do `POST` (custo desprezível de `0 ms` no simulador, mas visível como leitura em `/admin/registro`).
- Sob indisponibilidade total permanente do simulador em produção real, uma requisição HTTP pode aguardar até `NIMBUS_RETRY_DEADLINE_S` antes de encerrar como `falhou` (parametrizável para milissegundos nos testes unitários).

**Trade-off aceito:** Aceitamos uma leitura `GET` prévia por papel na Nuvem e uma janela de retentativa configurável em minutos em troca de garantia estrita de zero duplicidade (`G3`) e conclusão resiliente em admissões e desligamentos (`G5`).

## Estratégia de prova

- Testes unitários com `httpx.MockTransport` em `tests/test_f01_sistemas.py` (proposto) cobrindo `503` repetido, `504 grava_e_falha`, `409`, `Idempotency-Key` e esgotamento controlado de deadline.
- Testes de integração caixa-preta subindo `uv run nimbus-sistemas` como subprocesso (sem `import nimbus`) e injetando falhas via `POST /admin/falhas` (`chat: indisponivel`, `nuvem: grava_e_falha`, `lento`), validando `uv run nimbus-verificar` e zero registros com `efeito == "duplicado"` em `GET /admin/registro`.

## Questões em aberto

- Nenhuma no momento.

## Referências

- Desafio: `R05`, `R07`, `G3`, `G5`
- Código base verificado: `nimbus/sistemas.py:50-106`, `nimbus/sistemas.py:170-306`, `.env.example:14-16`
- Documentos relacionados: [AGENTS](../../AGENTS.md)
