# ADR-005: Isolamento do Avaliador SDD, Imutabilidade dos Relatórios e Guards Mecânicos de Fronteira

| Campo | Valor |
| --- | --- |
| Status | Aceito |
| Data | 2026-12-22 |
| Regras relacionadas | R01, R03, G1 (e Infra/Harness SDD) |
| Decisores | Equipe do Projeto (aprovado na Fase 0) |

## Status

Aceito

## Contexto

O desafio estabelece fronteiras eliminatórias estritas para o repositório entregue: as pastas `dados/`, `nimbus/` e `testes/` devem permanecer 100% inalteradas; nenhum arquivo da nossa solução pode importar `nimbus` nem ler `dados/diretorio.json` diretamente (`R01`, `R03` / `G1`); `google-adk` deve ter versão exata fixada (`==`) na série 2 em `pyproject.toml`; e `.env` jamais pode ser versionado. Paralelamente, o fluxo SDD exige que cada feature seja avaliada sem viés de confirmação e que os relatórios de avaliação em `docs/F<ID>-<slug>/evals/` formem uma trilha auditável imutável.

## Decisão

Decidimos impor avaliação de cada feature em sessão/subagente isolado de contexto limpo (sem acesso a `plan.md` nem ao histórico de implementação, sempre sobre working tree limpa), commitar cada relatório `docs/F<ID>-<slug>/evals/eval-<ISO-ts>-<sha7>.md` em commit próprio separado do código sem jamais reeditá-lo, e automatizar a fiscalização das fronteiras do desafio e do processo SDD em `scripts/check_guards.py` (proposto), executado obrigatoriamente por `scripts/gates.sh` (proposto) (protegendo `R01`, `R03` / `G1` e a integridade da entrega).

Os guards mecânicos em `scripts/check_guards.py` (proposto) bloqueiam qualquer build se:
1. Houver modificação ou arquivo novo em `dados/`, `nimbus/` ou `testes/` em relação ao commit base `9acdff9`.
2. Qualquer arquivo fora de `nimbus/` e `testes/` — incluindo explicitamente `esteira/`, `tests/` e `scripts/` (propostos) — contiver `import nimbus`, `from nimbus` ou leitura/referência direta a `diretorio.json` (obrigando testes de integração a subirem `nimbus-sistemas` e `nimbus-diretorio` como subprocessos caixa-preta via HTTP).
3. `pyproject.toml` não fixar `google-adk==2.*` (`>=2.2.0`), `.env` estiver rastreado no Git ou `.env.example` contiver chaves reais.
4. Qualquer relatório `docs/*/evals/eval-*.md` tiver mais de 1 commit no `git log`, referenciar commit inexistente ou omitir evidência executada para itens do `contract.md`.

## Alternativas consideradas

### Alternativa 1: Testar em `tests/` importando diretamente o objeto ASGI `nimbus.sistemas:app` em memória

- **Prós:** Dispensa subir `uv run nimbus-sistemas` como subprocesso nos testes de integração, reduzindo frações de segundo no setup da suíte.
- **Contras:** Introduz `from nimbus.sistemas import app` dentro de arquivos entregues no repositório (`tests/`), o que pode ser interpretado na correção automatizada ou humana como violação da proibição de importar `nimbus`.
- **Motivo do descarte:** Risco desnecessário de violação de fronteira eliminatória; `httpx.MockTransport` cobre testes unitários rápidos e subprocessos HTTP cobrem integração real caixa-preta com fidelidade total.

### Alternativa 2: Avaliação na mesma sessão do agente implementador e revisão manual das restrições ao final

- **Prós:** Menor número de commits e sem necessidade de script verificador dedicado.
- **Contras:** Sujeita a avaliação a viés de confirmação (repetindo atalhos do implementador) e permite que uma violação acidental (como editar `testes/`, importar `nimbus` num helper ou reeditar um relatório `eval-*.md`) só seja descoberta tarde demais.
- **Motivo do descarte:** Fragiliza a confiabilidade dos gates por wave, especialmente na Wave 4 paralela com múltiplos worktrees.

## Consequências

**Positivas**

- Impede mecanicamente regressões nas restrições eliminatórias do repositório a cada execução de `scripts/gates.sh` (proposto).
- Preserva separação total entre mundo externo simulado (`nimbus/`, `testes/`, `dados/`) e nossa entrega (`esteira/`, `tests/`, `scripts/`).
- Garante trilha SDD verificável no histórico Git (1 commit por relatório `eval-*.md`, avaliado em contexto limpo com evidências reais executadas).

**Negativas**

- Testes de integração em `tests/` precisam gerenciar subida/encerramento de subprocessos locais (`uv run nimbus-sistemas` e `uv run nimbus-diretorio`) em portas livres em vez de chamadas ASGI in-process.
- Cada rodada de `/fix` gera um novo arquivo `eval-*.md` em commit dedicado, aumentando em 1 a 2 commits o histórico de cada branch de feature.

**Trade-off aceito:** Aceitamos o custo de subir subprocessos HTTP nos testes de integração e commits dedicados para relatórios `eval-*.md` em troca de zero acoplamento a `nimbus` em todo o código entregue e auditoria SDD à prova de adulteração.

## Estratégia de prova

- Execução de `.agents/skills/decision-research/scripts/verificar_adr.py --all` na Fase 0 retornando `0 erro(s)`.
- Testes unitários do próprio guard (`tests/test_f00_guards.py`, proposto) alimentando diretórios/fixtures sintéticos com `import nimbus`, leitura de `diretorio.json` e relatório modificado para provar que `scripts/check_guards.py` (proposto) detecta e falha com código diferente de zero.

## Questões em aberto

- Nenhuma no momento.

## Referências

- Desafio: `R01`, `R03`, `G1`
- Código base verificado: `pyproject.toml:1-32`, `testes/test_sistemas.py`, `.env.example:1-22`
- Documentos relacionados: [AGENTS](../../AGENTS.md)
