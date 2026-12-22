# Plano de Implementação: F02 — Cliente MCP do Diretório, Agente Extrator e Clarificação do RH

**Prerequisites:**
- `uv` (>=0.5), Python 3.12+, `google-adk==2.2.0`, `mcp`, `pytest`, `pytest-asyncio`, `ruff`
- Variáveis de ambiente em `.env` / configuração de `F00`: `GOOGLE_API_KEY`, `GEMINI_MODEL`, `NIMBUS_DIRETORIO_MCP_URL`, `ESTEIRA_DB_PATH`
- Fundação de `F00` (`esteira/config.py`, `esteira/modelos.py`, `esteira/db.py`, `scripts/check_guards.py`) e `F01` (`esteira/politica.py::gerar_email`) disponíveis na branch
- Servidor MCP da Nimbus (`uv run nimbus-diretorio` em `http://localhost:8765/mcp`) acessível como subprocesso caixa-preta

---

### Stage 1: Gate Precoce de Modelo e Cliente MCP do Diretório

**1. Gate de Compatibilidade ADK + Modelo** - Validar empiricamente a combinação `google-adk==2.2.0` + `output_schema` + `McpToolset` contra os modelos Gemini candidatos (`gemini-3.8-flash` e `gemini-4-hydrogen`, avaliando `low` no Hydrogen) com `GOOGLE_API_KEY` real e registrar latência e comportamento observado. Consulte `spec.md` (Seção 3) para parâmetros e configuração de raciocínio.

**2. Cliente MCP e Grounding em `esteira/diretorio.py`** - Implementar a factory de `McpToolset`, o cliente MCP assíncrono para conferência determinística de times, gestores, cargos, níveis e colaboradores (com log de `mcp_validacao_codigo` na tabela `trilha` e uso de `gerar_email` de `F01` no desligamento), e a regra de grounding textual em palavra inteira para `nivel` ignorando tratamentos honoríficos. Consulte `spec.md` (Seção 5, Interface 1) para a definição completa das assinaturas.

### Stage 2: Plugins ADK de Resiliência e Auditoria

**3. Correlação e Resiliência em `esteira/plugins.py`** - Implementar o controle de contexto por pedido pré-gerado e o `ModelRetryPlugin` sobre `BasePlugin` aplicando o teto de 2 retentativas com espera em `429` por minuto, resposta vazia pós-tool e parada imediata em cota diária esgotada ou erros `4xx` não retentáveis. Consulte `spec.md` (Seção 5, Interface 2) para os eventos e exceções esperados.

**4. Captura Inicial de Ferramentas em `AuditPlugin`** - Implementar o hook inicial do `AuditPlugin` em `esteira/plugins.py` para gravar chamadas MCP realizadas pelo agente na etapa `mcp_tool_agente`, correlacionadas ao `pedido_id` desde a primeira invocação e sem duplicar eventos de `esteira/diretorio.py`. Consulte `spec.md` (Seção 6) para o mapeamento único por etapa.

### Stage 3: Agente Extrator ADK e Máquina Multi-Turno de Clarificação

**5. Suporte a Histórico do RH em `esteira/db.py`** - Adicionar função de leitura do histórico de texto inicial e respostas `dado_faltante` de um pedido em `var/esteira.db` sem alterar o esquema SQLite existente. Consulte `spec.md` (Seção 4) para a responsabilidade deste helper.

**6. Agente e Ciclo `dado_faltante` em `esteira/agente.py`** - Implementar a definição do `Agent` ADK com `output_schema` e `McpToolset`, além dos fluxos de abertura inicial e continuidade de clarificação do RH garantindo zero criação de acessos antes de validação completa e realizando fechamento em `falhou` ou reabertura de pendência diante de erro terminal de modelo. Consulte `spec.md` (Seção 5, Interface 3) para os contratos de entrada e saída.

### Stage 4: Verificação Unitária, Integração MCP e Gates

**7. Suíte Unitária e Caixa-Preta MCP em `tests/`** - Criar os testes cobrindo grounding de `nivel`, limites de `ModelRetryPlugin`, `AuditPlugin`, loop multi-turno (`sem time` → `"Jurídico"` → `"Dados"`), desligamento via `gerar_email`, `var/diretorio-consultas.log` e validação via `./scripts/gates.sh` assegurando zero `import nimbus` e zero leitura direta de `dados/diretorio.json`. Consulte `spec.md` (Seção 7) para a matriz completa de cenários.
