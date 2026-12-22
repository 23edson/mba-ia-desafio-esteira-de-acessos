# Implementation Plan: F01 — Motor Determinístico de Política e Clientes HTTP Idempotentes

**Prerequisites:**
- Python `>=3.12`, `uv` e ambiente virtual sincronizado com `google-adk==2.2.0` (`F00` implementada no worktree `f00-harness-fundacao` / a integrar antes de implementar `F01`)
- Módulos de fundação de `F00`: `esteira/config.py`, `esteira/modelos.py`, `esteira/db.py` e `scripts/check_guards.py`
- Arquivo estático `dados/politica.json` (somente leitura) e serviço simulador executável `uv run nimbus-sistemas` (`:8100`)
- Variáveis de configuração `NIMBUS_SISTEMAS_URL`, `NIMBUS_HTTP_READ_TIMEOUT_S` (`120`), `NIMBUS_RETRY_DEADLINE_S` (`180`) e `ESTEIRA_DB_PATH`

### Stage 1: Motor Determinístico de Política

**1. Geração Canônica de E-mail e Carregamento da Política** - Criar `esteira/politica.py` com normalização Unicode para geração determinística do e-mail corporativo no padrão `<primeiro>.<ultimo>@nimbus.dev` e leitura segura de `dados/politica.json` sem dependência do pacote do simulador nem leitura direta de `dados/diretorio.json`, conforme Seções 4 e 5 da especificação.

**2. Cálculo de Plano de Acessos e Universo de Revogação** - Implementar no mesmo módulo a soma determinística das camadas de política com separação entre acessos não sensíveis e sensíveis para os quatro sistemas, além da derivação da união global de times GitHub, canais de chat e papéis de nuvem para varredura completa no desligamento, conforme Seção 5 da especificação.

### Stage 2: Clientes HTTP Idempotentes e Auditoria

**3. Infraestrutura de Timeout, Retry por Prazo e Trilha** - Criar a base de `esteira/sistemas.py` configurando o cliente assíncrono com timeout amplo de leitura, laço de retentativa exponencial com jitter limitado por prazo individual de operação para erros transitórios, falha imediata em erros de requisição não retentáveis, retorno estruturado não abortante e gravação unitária de cada tentativa HTTP na tabela de trilha, conforme Seções 3, 5 e 6 da especificação.

**4. Operações de Provisionamento e Revogação por Sistema** - Implementar as operações idempotentes de criação e remoção nos quatro sistemas aplicando recusa tolerada no e-mail, idempotência nativa no GitHub, chave determinística no chat e leitura obrigatória prévia com bloqueio de retentativa após timeout ambíguo na nuvem, conforme Seção 5 da especificação.

### Stage 3: Testes Unitários, Integração Caixa-Preta e Guards

**5. Suíte de Verificação Isolada e Contra Simulador** - Adicionar a cobertura automatizada exercitando regras de política, matriz de erros HTTP com transporte simulado, integração ponta a ponta contra o processo do simulador sob injeção de falhas e execução dos portões de qualidade do repositório para assegurar conformidade mecânica de fronteiras, conforme Seção 7 da especificação.
