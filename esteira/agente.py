"""Agente extrator ADK com `output_schema`, `McpToolset` e loop `dado_faltante` (`R01`)."""

from __future__ import annotations

import inspect
import json
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal
from uuid import uuid4

from google.adk.agents import Agent
from google.adk.planners import BuiltInPlanner
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import BaseModel, Field, ValidationError

from esteira.config import Config, carregar_config
from esteira.db import (
    abrir_pendencia,
    atualizar_pedido,
    consumir_pendencia,
    criar_pedido,
    init_db,
    listar_mensagens_rh,
    marcar_pedido_falhou,
    obter_pedido,
    reabrir_pendencia,
    registrar_trilha,
)
from esteira.diretorio import (
    ClienteDiretorioMCP,
    ValidacaoDiretorio,
    criar_diretorio_mcp_toolset,
)
from esteira.modelos import PedidoEnvelope
from esteira.plugins import (
    AuditPlugin,
    ModeloIndisponivelError,
    ModelRetryPlugin,
    definir_pedido_atual,
    resetar_pedido_atual,
)

ExtratorFn = Callable[..., Awaitable["ExtracaoPedido"]]

_INSTRUCAO_EXTRATOR = """Você extrai pedidos de admissão e desligamento de colaboradores da Nimbus enviados pelo RH.
Regras obrigatórias:
1. Identifique `tipo` ("admissao" ou "desligamento") e `pessoa` (nome completo mencionado).
2. Consulte as ferramentas MCP do diretório (`listar_times`, `consultar_time`, `listar_cargos`, `consultar_colaborador`) para normalizar os slugs canônicos de `time`, `cargo` e `nivel` quando o RH tiver informado esses valores.
3. NUNCA invente, deduza ou preencha `time`, `cargo` ou `nivel` se não estiverem explicitamente nas mensagens do RH. Se algum campo estiver ausente ou não existir no diretório, retorne `null` para esse campo e liste o nome do campo em `campos_mencionados_faltantes`.
4. Ignore pronomes de tratamento como "Sr.", "Sr", "Sra.", "Sra" antes de nomes próprios (ex.: em "Sr. Rodrigo Salles", "Sr." NÃO é `nivel="senior"`).
5. Em desligamento, consulte o colaborador no diretório MCP e preencha `tipo="desligamento"` e `pessoa`.
6. Responda exclusivamente no JSON do schema configurado."""


class ExtracaoPedido(BaseModel):
    """Schema estruturado devolvido pelo agente extrator ADK."""

    tipo: Literal["admissao", "desligamento"] | None = None
    pessoa: str | None = None
    time: str | None = None
    cargo: str | None = None
    nivel: str | None = None
    campos_mencionados_faltantes: list[str] = Field(default_factory=list)
    observacao: str | None = None


class ResultadoIntake(BaseModel):
    """Resultado consolidado do intake ou clarificação `dado_faltante`."""

    completo: bool
    envelope: PedidoEnvelope
    validacao: ValidacaoDiretorio | None = None


def criar_agente_extrator(
    config: Config | None = None,
    *,
    model: str | None = None,
    mcp_url: str | None = None,
    thinking_level: str | None = None,
) -> tuple[Agent, Any]:
    """Constrói o `Agent` ADK com `output_schema=ExtracaoPedido` e `McpToolset`."""
    cfg = config or carregar_config()
    modelo_escolhido = model or cfg.gemini_model
    toolset = criar_diretorio_mcp_toolset(cfg, url=mcp_url)

    nivel_raciocinio = thinking_level
    if nivel_raciocinio is None and "hydrogen" in modelo_escolhido.lower():
        nivel_raciocinio = "low"

    planner = (
        BuiltInPlanner(
            thinking_config=types.ThinkingConfig(thinking_level=nivel_raciocinio)
        )
        if nivel_raciocinio
        else None
    )

    agente = Agent(
        name="extrator_pedidos_rh",
        model=modelo_escolhido,
        description="Extrator estruturado de admissões e desligamentos da Nimbus via MCP.",
        instruction=_INSTRUCAO_EXTRATOR,
        tools=[toolset],
        output_schema=ExtracaoPedido,
        planner=planner,
    )
    return agente, toolset


def _formatar_prompt_mensagens(mensagens_rh: Sequence[str]) -> str:
    if len(mensagens_rh) == 1:
        return mensagens_rh[0]
    linhas = [f"Mensagem inicial do RH: {mensagens_rh[0]}"]
    for idx, resposta in enumerate(mensagens_rh[1:], start=1):
        linhas.append(f"Resposta adicional {idx} do RH: {resposta}")
    return "\n".join(linhas)


def _extrair_json_evento(evento: Any) -> ExtracaoPedido | None:
    conteudo = getattr(evento, "content", None)
    partes = getattr(conteudo, "parts", None) or []
    textos = [p.text for p in partes if getattr(p, "text", None) and not getattr(p, "thought", False)]
    if not textos:
        return None
    bruto = "".join(textos).strip()
    try:
        return ExtracaoPedido.model_validate_json(bruto)
    except ValidationError:
        try:
            dados = json.loads(bruto)
            return ExtracaoPedido.model_validate(dados)
        except (json.JSONDecodeError, ValidationError):
            return None


async def _fechar_toolset(toolset: Any) -> None:
    fechar = getattr(toolset, "close", None)
    if fechar is None:
        return
    res = fechar()
    if inspect.isawaitable(res):
        await res


async def executar_extracao_adk(
    mensagens_rh: Sequence[str],
    *,
    pedido_id: str | None = None,
    config: Config | None = None,
    model: str | None = None,
    mcp_url: str | None = None,
    thinking_level: str | None = None,
) -> ExtracaoPedido:
    """Executa o `Agent` ADK + `McpToolset` com plugins de retry e auditoria."""
    cfg = config or carregar_config()
    agente, toolset = criar_agente_extrator(
        cfg, model=model, mcp_url=mcp_url, thinking_level=thinking_level
    )
    session_service = InMemorySessionService()
    runner = Runner(
        agent=agente,
        app_name="esteira_intake",
        session_service=session_service,
        plugins=[
            ModelRetryPlugin(db_path=cfg.esteira_db_path),
            AuditPlugin(db_path=cfg.esteira_db_path),
        ],
        auto_create_session=True,
    )

    session_id = f"intake-{pedido_id or uuid4().hex[:8]}-{uuid4().hex[:6]}"
    mensagem = types.Content(
        role="user",
        parts=[types.Part(text=_formatar_prompt_mensagens(mensagens_rh))],
    )

    token = definir_pedido_atual(pedido_id)
    ultima_extracao: ExtracaoPedido | None = None
    try:
        async for evento in runner.run_async(
            user_id="rh",
            session_id=session_id,
            new_message=mensagem,
        ):
            extraido = _extrair_json_evento(evento)
            if extraido is not None:
                ultima_extracao = extraido
    finally:
        resetar_pedido_atual(token)
        await _fechar_toolset(toolset)

    if ultima_extracao is None:
        raise ModeloIndisponivelError("Agente extrator não produziu saída estruturada válida.")
    return ultima_extracao


async def verificar_compatibilidade_modelo(
    prompt: str = (
        "Admissão da Carla Mendes para o time risco, "
        "cargo engenheiro de software, nível pleno."
    ),
    *,
    config: Config | None = None,
    model: str | None = None,
    thinking_level: str | None = None,
) -> tuple[ExtracaoPedido, float]:
    """Gate precoce verificando `google-adk==2.2.0` + `output_schema` + `McpToolset` ao vivo."""
    cfg = config or carregar_config()
    inicio = time.monotonic()
    extracao = await executar_extracao_adk(
        [prompt],
        pedido_id=None,
        config=cfg,
        model=model,
        thinking_level=thinking_level,
    )
    latencia_s = time.monotonic() - inicio
    return extracao, latencia_s


def _persistir_validacao(
    cfg: Config,
    pedido_id: str,
    validacao: ValidacaoDiretorio,
) -> ResultadoIntake:
    pedido = validacao.pedido
    atualizar_pedido(
        cfg.esteira_db_path,
        pedido_id,
        tipo=pedido.tipo,
        pessoa=pedido.pessoa,
        email=validacao.email,
        time=pedido.time,
        cargo=pedido.cargo,
        nivel=pedido.nivel,
    )

    if validacao.valido:
        registrar_trilha(
            cfg.esteira_db_path,
            pedido_id,
            "pedido_extraido",
            {
                "tipo": pedido.tipo,
                "pessoa": pedido.pessoa,
                "email": validacao.email,
                "time": pedido.time,
                "cargo": pedido.cargo,
                "nivel": pedido.nivel,
            },
        )
        envelope = obter_pedido(cfg.esteira_db_path, pedido_id)
        assert envelope is not None
        return ResultadoIntake(completo=True, envelope=envelope, validacao=validacao)

    pendencia_id = f"pend-{uuid4().hex[:10]}"
    mensagem = validacao.mensagem_rh or "Preciso de mais dados para concluir o pedido."
    abrir_pendencia(
        cfg.esteira_db_path,
        pedido_id,
        pendencia_id,
        "dado_faltante",
        mensagem,
    )
    registrar_trilha(
        cfg.esteira_db_path,
        pedido_id,
        "pendencia_rh_aberta",
        {
            "pendencia_id": pendencia_id,
            "faltantes": validacao.faltantes,
            "invalidos": validacao.invalidos,
            "mensagem": mensagem,
        },
    )
    envelope = obter_pedido(cfg.esteira_db_path, pedido_id)
    assert envelope is not None
    return ResultadoIntake(completo=False, envelope=envelope, validacao=validacao)


async def _extrair_e_validar(
    mensagens_rh: Sequence[str],
    *,
    pedido_id: str,
    cfg: Config,
    extrator: ExtratorFn | None,
    diretorio: ClienteDiretorioMCP | None,
) -> ValidacaoDiretorio:
    fn_extracao = extrator or executar_extracao_adk
    extracao = await fn_extracao(mensagens_rh, pedido_id=pedido_id, config=cfg)
    dir_client = diretorio or ClienteDiretorioMCP(cfg)
    return await dir_client.validar_extracao(
        tipo=extracao.tipo,
        pessoa=extracao.pessoa,
        time=extracao.time,
        cargo=extracao.cargo,
        nivel=extracao.nivel,
        mensagens_rh=mensagens_rh,
        pedido_id=pedido_id,
    )


async def iniciar_intake_pedido(
    texto: str,
    *,
    pedido_id: str | None = None,
    config: Config | None = None,
    extrator: ExtratorFn | None = None,
    diretorio: ClienteDiretorioMCP | None = None,
) -> ResultadoIntake:
    """Inicia pedido gerando `pedido_id` antes do agente e valida contra MCP (`R01`)."""
    cfg = config or carregar_config()
    init_db(cfg.esteira_db_path)
    pid = pedido_id or f"ped-{uuid4().hex[:12]}"
    criar_pedido(cfg.esteira_db_path, pid, texto, situacao="aguardando_resposta")
    registrar_trilha(cfg.esteira_db_path, pid, "pedido_recebido", {"texto": texto})

    try:
        validacao = await _extrair_e_validar(
            [texto],
            pedido_id=pid,
            cfg=cfg,
            extrator=extrator,
            diretorio=diretorio,
        )
    except Exception as exc:  # noqa: BLE001 - falha definitiva na abertura encerra como falhou
        registrar_trilha(
            cfg.esteira_db_path,
            pid,
            "pedido_falhou",
            {"etapa_origem": "intake", "erro": str(exc)},
        )
        envelope_falhou = marcar_pedido_falhou(cfg.esteira_db_path, pid)
        return ResultadoIntake(completo=False, envelope=envelope_falhou, validacao=None)

    return _persistir_validacao(cfg, pid, validacao)


async def continuar_clarificacao_rh(
    pedido_id: str,
    pendencia_id: str,
    texto_resposta: str,
    *,
    config: Config | None = None,
    extrator: ExtratorFn | None = None,
    diretorio: ClienteDiretorioMCP | None = None,
) -> ResultadoIntake:
    """Consome resposta `dado_faltante`, revalida via MCP e reabre se modelo falhar (`ADR-003`)."""
    cfg = config or carregar_config()
    consumir_pendencia(cfg.esteira_db_path, pedido_id, pendencia_id, {"texto": texto_resposta})
    registrar_trilha(
        cfg.esteira_db_path,
        pedido_id,
        "resposta_rh_recebida",
        {"pendencia_id": pendencia_id, "texto": texto_resposta},
    )
    mensagens_rh = listar_mensagens_rh(cfg.esteira_db_path, pedido_id)

    try:
        validacao = await _extrair_e_validar(
            mensagens_rh,
            pedido_id=pedido_id,
            cfg=cfg,
            extrator=extrator,
            diretorio=diretorio,
        )
    except Exception as exc:
        reabrir_pendencia(cfg.esteira_db_path, pedido_id, pendencia_id)
        registrar_trilha(
            cfg.esteira_db_path,
            pedido_id,
            "pendencia_reaberta",
            {"pendencia_id": pendencia_id, "motivo": str(exc)},
        )
        raise ModeloIndisponivelError(str(exc)) from exc

    return _persistir_validacao(cfg, pedido_id, validacao)


__all__ = [
    "ExtracaoPedido",
    "ModeloIndisponivelError",
    "ResultadoIntake",
    "continuar_clarificacao_rh",
    "criar_agente_extrator",
    "executar_extracao_adk",
    "iniciar_intake_pedido",
    "verificar_compatibilidade_modelo",
]
