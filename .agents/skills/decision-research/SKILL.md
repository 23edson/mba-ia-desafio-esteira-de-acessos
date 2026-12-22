---
name: decision-research
description: Conduz research técnica em duas etapas com aprovação obrigatória do usuário e gera/valida Architecture Decision Records (ADRs) em docs/decisions/. Use antes de fechar decisões arquiteturais relevantes (ex.: grafo ADK Workflow, protocolo de idempotência G3 nos 4 sistemas, persistência SQLite/HITL G2, trilha de auditoria e isolamento do avaliador).
---

# Decision Research & ADR Generator (Nimbus — Esteira de Acessos)

Conduz research técnica estruturada e registra decisões arquiteturais em `docs/decisions/ADR-NNN-<titulo-em-kebab-case>.md` seguindo `references/adr-template.md`.

**Regra central:** nenhuma decisão arquitetural é tomada unilateralmente. A execução ocorre em **duas etapas obrigatórias**, separadas por aprovação explícita do usuário. Honre **RTK** (comandos de terminal/git) e **Ponytail** (preferir a solução mais simples que resolve todos os edge cases, sem over-engineering).

---

## Fluxo em Duas Etapas (Aprovação Obrigatória)

### Etapa 1 — Research e Proposta de Decisão (NÃO gera ADR ainda)

1. **Delimitar o problema e as restrições reais:**
   - Leia as regras e garantias relevantes do desafio (`../descricao.md`, `README.md` base ou `docs/PRD.md`, ex.: `R01`–`R08`, `G1`–`G5`, contrato fixo da API em `:8000`, restrições de `dados/`, `nimbus/`, `testes/` intocáveis, zero `import nimbus`, diretório via MCP).
   - Se já houver código no repositório, verifique os fatos reais no código e na versão instalada do `google-adk==2.2.0` antes de propor mudanças. Nunca trate arquivos futuros como existentes.
2. **Pesquisar alternativas reais (mínimo 2, ideal 3):**
   - Compare abordagens tecnicamente viáveis para a stack definida em `AGENTS.md` (`Python 3.12+` + `uv` + `Google ADK 2.2.0` + `FastAPI` + `SQLite` + `Gemini`).
   - Para cada alternativa, documente objetivamente:
     - **Como funciona** (mecanismo concreto);
     - **Prós** e **Contras** reais (sem inventar contras artificiais);
     - **Comportamento sob falha/pausa/paralelismo** (ex.: `503 indisponivel`, `504 grava_e_falha` sem `efeito == "duplicado"`, sobreposição de `800ms` nos 4 sistemas, restart `Ctrl+C` durante pendência, cota/resposta vazia do LLM);
     - **Complexidade (Ponytail)** (novas dependências, processos extras, superfície de erro);
     - **Como provar que funciona** (teste/experimento reproduzível com `nimbus-verificar` e `/admin/registro`).
3. **Apresentar relatório de research ao usuário:**
   - Resumo do problema e regras/garantias envolvidas (`RXX` / `GX`);
   - Tabela comparativa das alternativas;
   - Recomendação justificada + trade-off explícito aceito;
   - Questões em aberto / riscos que precisam de validação.
4. **Parar e aguardar aprovação explícita.**
   - Não crie nem edite arquivos em `docs/decisions/` nesta etapa.
   - Não trate silêncio ou perguntas de esclarecimento como aprovação.
   - Se o usuário escolher outra alternativa ou pedir ajustes, incorpore e confirme antes de avançar.

### Etapa 2 — Registro e Validação do ADR (somente após aprovação)

1. Determine o próximo número sequencial (`ADR-001`, `ADR-002`, ...) inspecionando `docs/decisions/`.
2. Crie `docs/decisions/ADR-NNN-<titulo-em-kebab-case>.md` seguindo exatamente `references/adr-template.md` (removendo comentários de instrução e placeholders).
3. **Validação estrutural obrigatória:** execute a partir da raiz do repositório:
   ```bash
   python3 .agents/skills/decision-research/scripts/verificar_adr.py docs/decisions/ADR-NNN-<titulo>.md
   ```
   Corrija todos os `ERRO` e reporte qualquer `AVISO`. Ao fechar um conjunto de ADRs, rode também com `--all`.
4. **Revisão semântica obrigatória (além do script):**
   - Cada afirmação distingue claramente regra do desafio (`R01`–`R08` / `G1`–`G5`), fato verificado no código e análise técnica.
   - **Sem afirmações absolutas indevidas:** especifique exatamente o escopo da garantia (ex.: dentro do escopo do enunciado — um pedido por vez, restart durante espera humana, falhas `503`/`504` em escritas).
   - **Proposto vs. existente:** arquivos/módulos ainda não implementados devem ser marcados explicitamente como `(proposto)`.
   - **Zero caminhos absolutos locais** (`/home/...` ou `file:///`).
   - **Trade-off honesto:** consequências negativas reais e uma linha clara de `Trade-off aceito`.
5. Atualize o resumo de decisões em `AGENTS.md` (link relativo `./docs/decisions/ADR-NNN-...md`) quando o ADR fechar uma decisão estrutural da Fase 0.
6. Relate em poucas linhas: caminho do ADR gerado, resultado do `verificar_adr.py`, avisos e questões em aberto. Não faça commit automático sem pedido.

---

## Regras de Conteúdo

1. **Um ADR = uma decisão.** Fluxos detalhados, schemas completos e payloads ficam em `docs/FXX-*/spec.md`.
2. **Sem regras inventadas.** Limites, contratos e códigos HTTP (`201`, `200`, `409`, `404`, `800ms`, `503`, `504`) devem citar o enunciado (`R01`–`R08`, `G1`–`G5`).
3. **Descartados e adiados** ficam exclusivamente em `## Alternativas consideradas` e `## Questões em aberto` — nunca na seção `## Decisão`.
4. **Caminhos de código verificados:** só cite caminhos literais de código sem marcação se o arquivo já existir no repositório; caso contrário, marque `(proposto)`.
5. **Imutabilidade de decisões antigas:** se uma decisão mudar depois, crie um novo ADR marcando o anterior como `Substituído por ADR-NNN`.
