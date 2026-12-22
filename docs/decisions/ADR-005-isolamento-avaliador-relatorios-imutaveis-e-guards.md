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

O desafio estabelece fronteiras eliminatórias estritas para o repositório entregue: as pastas `dados/`, `nimbus/` e `testes/` devem permanecer 100% inalteradas; nenhum arquivo da nossa solução pode importar `nimbus` nem ler `dados/diretorio.json` diretamente (`R01`, `R03` / `G1`); `google-adk` deve ter versão exata fixada (`==`) na série 2 em `pyproject.toml`; e nenhuma chave de API (ou arquivo `.env`) pode ser versionada. Paralelamente, o fluxo SDD exige que cada feature seja avaliada sem viés de confirmação e que os relatórios em `docs/F<ID>-<slug>/evals/` formem uma trilha auditável imutável baseada no template `docs/_templates/eval-report.md`.

## Decisão

Decidimos impor avaliação de cada feature em sessão/subagente isolado de contexto limpo (sem acesso a `plan.md` nem ao histórico de implementação, sempre sobre working tree limpa), commitar cada relatório `docs/F<ID>-<slug>/evals/eval-<ISO-ts>-<sha7>.md` em commit próprio separado do código sem jamais reeditá-lo, adotar **somente merge commit** ao integrar branches/PRs na `main` (preservando os SHAs citados nos relatórios) e automatizar a fiscalização em `scripts/check_guards.py` (proposto), executado obrigatoriamente por `scripts/gates.sh` (proposto) (protegendo `R01`, `R03` / `G1` e a integridade da entrega).

Os quatro guards mecânicos em `scripts/check_guards.py` (proposto) bloqueiam qualquer build se:
1. **Integridade do repositório base (rastreados + não rastreados)**: `git diff 9acdff9 -- dados/ nimbus/ testes/` **ou** `git status --porcelain -- dados/ nimbus/ testes/` retornar qualquer linha (pegando modificações, remoções, alterações em stage e arquivos novos não rastreados).
2. **Fronteira anti-import / anti-bypass (AST em código executável)**: escaneando exclusivamente os arquivos `.py` dentro de `esteira/`, `tests/` e `scripts/` (propostos):
   - via **AST do Python** (`ast.Import`, `ast.ImportFrom` e chamadas dinâmicas literais `importlib.import_module("nimbus...")` / `__import__("nimbus...")`), houver qualquer importação do pacote `nimbus` (obrigando testes de integração a subirem `nimbus-sistemas` e `nimbus-diretorio` como subprocessos caixa-preta via HTTP);
   - houver referência literal à abertura/leitura de `diretorio.json` em `esteira/`, `tests/` ou `scripts/` (propostos), excetuando apenas a própria definição do padrão de busca dentro de `scripts/check_guards.py` (proposto). Documentação Markdown (`README.md`, ADRs, PRD) não entra neste scan, e fixtures sintéticas de `tests/test_f00_guards.py` (proposto) são geradas em tempo de execução em diretório temporário (`tmp_path`).
3. **Versão exata do ADK e varredura global de segredos**:
   - `[project].dependencies` em `pyproject.toml` não declarar `google-adk` com **versão exata `==2.X.Y`** (regex `^google-adk==2\.(\d+)\.(\d+)$` com `X >= 2`, recusando curingas como `2.*` ou faixas `>=`/`~=`);
   - `.env` (ou qualquer `.env.*` diferente de `.env.example`) estiver rastreado em `git ls-files`;
   - **qualquer arquivo rastreado pelo Git** (`git ls-files`, não apenas `.env.example`) contiver padrão completo de chave de API (ex.: `AIza[0-9A-Za-z_-]{35}` — conferindo antes se o prefixo real da chave usada difere) ou atribuição `GOOGLE_API_KEY=` com valor que não seja vazio nem placeholder conhecido (`sua_chave`, `your_api_key`, `<...>`, `placeholder`, `example`). Chaves falsas usadas em `tests/` são sempre montadas por concatenação.
4. **Imutabilidade e evidência verificável dos relatórios SDD**:
   - qualquer `docs/*/evals/eval-*.md` tiver alteração não commitada (`git status --porcelain -- docs/*/evals/`), mais de `1` commit no `git log` ou `**Commit:**` ausente/inalcançável via `git cat-file -e` (razão pela qual **apenas merge commits** são permitidos na `main`, proibindo squash e rebase merge);
   - faltar qualquer cabeçalho obrigatório de `docs/_templates/eval-report.md` (`**Date:**`, `**Commit:**`, `**Tool:**`, `**Model:**`, `**Isolation:**`, `**Overall:**`);
   - algum item do `contract.md` estiver ausente ou não possuir seção `### <ITEM-ID> — PASS|FAIL|BLOCKED` com bloco `**Evidence**` contendo `<details>` e bloco de código não vazio (nem placeholder) com saída executada.

## Alternativas consideradas

### Alternativa 1: Testar em `tests/` importando diretamente o objeto ASGI `nimbus.sistemas:app` em memória

- **Prós:** Dispensa subir `uv run nimbus-sistemas` como subprocesso nos testes de integração, reduzindo frações de segundo no setup da suíte.
- **Contras:** Introduz `from nimbus.sistemas import app` dentro de arquivos entregues no repositório (`tests/`), o que pode ser interpretado na correção automatizada ou humana como violação da proibição de importar `nimbus`.
- **Motivo do descarte:** Risco desnecessário de violação de fronteira eliminatória; `httpx.MockTransport` cobre testes unitários rápidos e subprocessos HTTP cobrem integração real caixa-preta com fidelidade total.

### Alternativa 2: Scan por regex em todos os arquivos do repositório (fora de `nimbus/` e `testes/`)

- **Prós:** Implementação de uma linha sem usar `ast`.
- **Contras:** Quebra o próprio build ao acusar falsos positivos em `scripts/check_guards.py` (proposto), em fixtures estáticas de teste, no `README.md` e nesta própria ADR que mencionam o nome do pacote proibido e `diretorio.json`.
- **Motivo do descarte:** Inviável operacionalmente; a análise AST restrita aos `.py` de `esteira/`, `tests/` e `scripts/` (propostos) com fixtures em `tmp_path` é precisa e elimina falsos positivos.

### Alternativa 3: Avaliação na mesma sessão do agente implementador e revisão manual ao final

- **Prós:** Menor número de commits e sem necessidade de script verificador dedicado.
- **Contras:** Sujeita a avaliação a viés de confirmação e permite que uma violação acidental só seja descoberta tarde demais.
- **Motivo do descarte:** Fragiliza a confiabilidade dos gates por wave, especialmente na Wave 4 paralela com múltiplos worktrees.

## Consequências

**Positivas**

- Impede mecanicamente regressões nas restrições eliminatórias (incluindo arquivos não rastreados em pastas intocáveis e chaves vazadas em qualquer arquivo rastreado) a cada execução de `scripts/gates.sh` (proposto).
- Evita falsos positivos no próprio harness ao usar AST nos `.py` executáveis e fixtures em `tmp_path`.
- Exige pin exato `==2.X.Y` (`X >= 2`) e mantém cada SHA de relatório permanentemente verificável na `main` via merge commit.

**Negativas**

- Testes de integração em `tests/` precisam gerenciar subida/encerramento de subprocessos locais (`uv run nimbus-sistemas` e `uv run nimbus-diretorio`) em portas livres em vez de chamadas ASGI in-process.
- Merge commits preservam mais commits na história da `main` do que squash merge, e cada rodada de `/fix` adiciona um novo `eval-*.md` em commit dedicado.

**Trade-off aceito:** Aceitamos o custo de subir subprocessos HTTP nos testes de integração e usar merge commits na `main` (em vez de squash/rebase) em troca de zero acoplamento a `nimbus` em todo o código entregue e trilha SDD verificável por máquina.

## Estratégia de prova

- Execução de `.agents/skills/decision-research/scripts/verificar_adr.py --all` na Fase 0 retornando `0 erro(s)`.
- Testes unitários do guard (`tests/test_f00_guards.py`, proposto) construindo repositórios Git temporários em `tmp_path` para comprovar falha (exit ≠ 0) em cada cenário:
  1. Arquivo modificado **e** arquivo novo não rastreado em `dados/`, `nimbus/` ou `testes/`.
  2. `import nimbus`, `from nimbus import ...` e `importlib.import_module("nimbus")` em `.py` de `esteira/`, `tests/` e `scripts/`, **sem** acusar falso positivo em comentário/docstring ou em `.md`.
  3. `google-adk==2.*` (curinga), `google-adk>=2.2.0` e `google-adk==2.1.0` falhando; `google-adk==2.2.0` passando.
  4. Chave falsa no formato completo (montada por concatenação em `tests/test_f00_guards.py`, proposto) gravada em repositório temporário fora de `.env.example` e `.env` rastreado falhando; `GOOGLE_API_KEY=sua_chave` em Markdown passando.
  5. Relatório `eval-*.md` editado sem commit, editado em 2º commit, citando SHA inexistente ou com item sem bloco `**Evidence**` preenchido falhando.

## Questões em aberto

- Nenhuma no momento.

## Referências

- Desafio: `R01`, `R03`, `G1`
- Código base verificado: `pyproject.toml:1-32`, `testes/test_sistemas.py`, `.env.example:1-22`, `docs/_templates/eval-report.md:1-79`
- Documentos relacionados: [AGENTS](../../AGENTS.md)
