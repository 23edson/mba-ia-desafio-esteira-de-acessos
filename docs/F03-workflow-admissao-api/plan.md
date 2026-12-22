# Plano de Implementação: F03 — Workflow ADK de Admissão Paralela, Falha Não Abortante e Rotas de Pedidos

**Prerequisites:**
- `uv` (>=0.5), Python 3.12+, `google-adk==2.2.0`, `fastapi`, `uvicorn`, `httpx`, `pytest`, `pytest-asyncio`, `ruff`
- Variáveis de ambiente em `.env` / configuração de `F00`: `GOOGLE_API_KEY`, `GEMINI_MODEL`, `NIMBUS_SISTEMAS_URL`, `NIMBUS_DIRETORIO_MCP_URL`, `NIMBUS_HTTP_READ_TIMEOUT_S`, `NIMBUS_RETRY_DEADLINE_S`, `API_HOST`, `API_PORT`, `ESTEIRA_DB_PATH`, `ADK_SESSION_DB_PATH`
- Módulos de `F00`, `F01` e `F02` disponíveis na branch (`esteira/{config,modelos,db,politica,sistemas,diretorio,plugins,agente}.py` e `scripts/check_guards.py`)
- Serviços simulados da Nimbus (`uv run nimbus-sistemas` em `:8100`, `uv run nimbus-diretorio` em `:8765/mcp` e `uv run nimbus-verificar`) acessíveis como subprocessos caixa-preta

---

### Stage 1: Fronteiras da Wave 4 e Helpers de Pendência

**1. Stubs e Fronteiras em `esteira/aprovacao.py` e `esteira/desligamento.py`** - Criar os módulos de fronteira contendo os nós ADK de aprovação sensível e de desligamento com assinaturas estáveis para acoplamento imediato ao grafo principal. Isso permite que as features paralelas da Wave 4 implementem suas regras de negócio sem alterar o grafo nem a camada HTTP; consulte `spec.md` (Seção 4) para os componentes e responsabilidades.

**2. Helper de Inspeção Pré-Consumo em `esteira/db.py`** - Adicionar utilitário transacional para localizar uma pendência aberta aplicando a precedência de pedido ausente e conflito antes do despacho por tipo na camada HTTP. Consulte `spec.md` (Seções 3 e 4) para a ordem de validação e preservação do esquema existente.

### Stage 2: Grafo `Workflow` ADK e Sessões SQLite

**3. Grafo Paralelo e Consolidação em `esteira/workflow.py`** - Implementar o grafo `Workflow` com roteamento determinístico a partir do cálculo de acessos, fan-out paralelo nos quatro sistemas com junção explícita na rota de admissão sem itens sensíveis e conexões para as rotas de aprovação sensível e desligamento. Garantir captura não abortante de erros terminais em cada ramo, inicialização do `SqliteSessionService` com estado serializável, execução com `AuditPlugin` e persistência final de sucesso ou falha com cancelamento de pendências abertas; consulte `spec.md` (Seções 3, 5 e 6) para o desenho e eventos de auditoria.

### Stage 3: Camada HTTP Completa

**4. Rotas de Pedidos e Respostas em `esteira/api.py`** - Evoluir a aplicação FastAPI para expor a abertura de pedidos em texto livre, a recepção de respostas humanas respeitando a precedência estrita de erros e reabertura em indisponibilidade de modelo, e a consulta de estado mantendo sempre o envelope padronizado de cinco campos. Consulte `spec.md` (Seção 5) para os contratos de entrada, saída e códigos de status.

### Stage 4: Testes, E2E e Verificação de Gates

**5. Suíte Automatizada e Passo E2E** - Implementar os testes de unidade do grafo ADK (incluindo a verificação antecipada de pausa parcial, reinício de sessão e falha em ramo base), testes contratuais das rotas HTTP, integração caixa-preta contra os simuladores e o passo E2E correspondente, validando tudo com `./scripts/gates.sh`. Consulte `spec.md` (Seção 7) para a matriz de cenários cobertos.
