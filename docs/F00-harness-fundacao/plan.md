# Implementation Plan: F00 — Harness, Pin ADK 2.2.0, SQLite Completo e Guards Mecânicos

**Prerequisites:**
- Python `>=3.12` e `uv` instalados no ambiente
- `google-adk==2.2.0`, `python-dotenv>=1.0,<2`, `pytest-asyncio` e `ruff`
- Variáveis de configuração conforme `.env.example` (`API_HOST`, `API_PORT`, `NIMBUS_SISTEMAS_URL`, `NIMBUS_DIRETORIO_MCP_URL`, `ESTEIRA_DB_PATH`, `ADK_SESSION_DB_PATH`, `NIMBUS_HTTP_READ_TIMEOUT_S`, `NIMBUS_RETRY_DEADLINE_S`, `GEMINI_MODEL`)
- Repositório Git com commit base `9acdff9` preservando `dados/`, `nimbus/` e `testes/` intocados

### Stage 1: Empacotamento, Configuração e Contratos Base

**1. Manifesto de Dependências e Pacotes** - Atualizar o manifesto do projeto para fixar a versão exata da série 2 do Google ADK, incluir as dependências de configuração, lint e testes assíncronos, expor o comando executável da API da esteira e declarar ambos os pacotes para empacotamento sem tocar em nenhum arquivo do simulador base. Sincronizar o ambiente virtual com o gerenciador de pacotes após a alteração, conforme especificado na Seção 4 da especificação.

**2. Pacote da Solução e Configuração Centralizada** - Criar o pacote da esteira e o módulo de configuração responsável por carregar variáveis locais sem sobrescrever parâmetros exportados pelo ambiente de execução ou por worktrees isolados. Garantir valores padrão alinhados ao arquivo de exemplo versionado, conforme Seção 4 da especificação.

**3. Modelos de Domínio e Envelope HTTP** - Definir os modelos Pydantic para o envelope padronizado de cinco campos, pedido estruturado, pendências de clarificação e aprovação, acessos e itens de trilha de auditoria. Incluir validações estritas para respostas humanas evitando coerção silenciosa de tipos, conforme Seções 4 e 5 da especificação.

### Stage 2: Persistência SQLite Completa e Skeleton HTTP

**4. Repositório e Esquema SQLite** - Implementar a camada de persistência autoritativa com inicialização automática do diretório de dados, modo de concorrência seguro e esquema completo de pedidos, pendências e trilha de auditoria. Garantir unicidade de pendência aberta por pedido, fluxo transacional estrito de consumo de respostas humanas, políticas de recuperação pós-consumo e ordenação determinística da trilha, conforme Seções 5 e 6 da especificação.

**5. Skeleton da API FastAPI** - Construir a aplicação HTTP inicial com inicialização do banco no ciclo de vida, ponto de entrada de execução local e rotas de saúde e consulta somente leitura para pedidos e trilha. Assegurar retorno adequado de ausência quando o identificador não existir no banco, conforme Seção 5 da especificação.

### Stage 3: Guards Mecânicos e Scripts de Harness

**6. Verificador Mecânico de Fronteiras** - Implementar o script de verificação automática cobrindo integridade das pastas intocáveis do repositório base, análise sintática anti-importação e anti-leitura direta do diretório nos códigos da solução, fixação exata do ADK, higiene de segredos em arquivos rastreados e imutabilidade com evidência obrigatória nos relatórios de avaliação, conforme Seções 3 e 4 da especificação.

**7. Scripts de Subida, Encerramento, Gates e E2E Base** - Criar os scripts operacionais para subir e encerrar de forma limpa e repetível os dois serviços da Nimbus junto à API da esteira, consolidar todas as verificações de código e fronteira em um portão único de qualidade e disponibilizar o executor de passos E2E com o passo inicial de verificação de saúde, conforme Seções 2 e 4 da especificação.
