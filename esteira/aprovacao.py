"""Fronteira e nós de aprovação humana para acessos sensíveis (conectados em F03, implementados em F04)."""

from __future__ import annotations

from typing import Any

from google.adk import Context, Event
from google.adk.events import EventActions, RequestInput
from google.adk.workflow import node

from esteira.config import Config, carregar_config
from esteira.db import (
    atualizar_pedido,
    consumir_pendencia,
    marcar_pedido_falhou,
    obter_pedido,
    registrar_trilha,
)
from esteira.modelos import PedidoEnvelope
from esteira.sistemas import config_de_state, executar_provisionamento_sistema


@node
async def prov_email_base(ctx: Context) -> dict[str, Any]:
    """Provisiona e-mail não sensível em paralelo na rota com sensíveis."""
    return await executar_provisionamento_sistema(ctx.state, "email", sensivel=False)


@node
async def prov_github_ns_base(ctx: Context) -> dict[str, Any]:
    """Provisiona times GitHub não sensíveis em paralelo na rota com sensíveis."""
    return await executar_provisionamento_sistema(ctx.state, "github", sensivel=False)


@node
async def prov_chat_base(ctx: Context) -> dict[str, Any]:
    """Provisiona canais de chat não sensíveis em paralelo na rota com sensíveis."""
    return await executar_provisionamento_sistema(ctx.state, "chat", sensivel=False)


@node
async def prov_nuvem_ns_base(ctx: Context) -> dict[str, Any]:
    """Provisiona papéis de nuvem não sensíveis em paralelo na rota com sensíveis."""
    return await executar_provisionamento_sistema(ctx.state, "nuvem", sensivel=False)


@node
async def registrar_base_parcial(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    """Consolida os 4 ramos base após `join_base`; falha cancela qualquer pendência."""
    cfg = config_de_state(ctx.state)
    pedido_id = str(ctx.state["pedido_id"])

    criados: list[str] = []
    erros: list[str] = []
    for key in sorted(node_input.keys()):
        item = node_input[key]
        criados.extend(item.get("criados", []))
        if not item.get("ok", True):
            erros.extend(item.get("erros") or [f"{key}: erro"])

    if erros:
        marcar_pedido_falhou(cfg.esteira_db_path, pedido_id, acessos_criados=criados)
        registrar_trilha(
            cfg.esteira_db_path,
            pedido_id,
            "pedido_falhou",
            {"etapa_origem": "base_parcial", "erros": erros, "acessos_criados": criados},
        )
        return {"ok": False, "criados": criados, "erros": erros}

    atualizar_pedido(
        cfg.esteira_db_path,
        pedido_id,
        situacao="aguardando_resposta",
        acessos_criados=criados,
    )
    return {"ok": True, "criados": criados, "erros": []}


@node
async def aguardar_aprovacao_gestor(ctx: Context) -> RequestInput:
    """Emite `RequestInput` (`adk_request_input`) pausando o ramo sensível."""
    gestor = ctx.state.get("gestor") or {}
    nome_gestor = gestor.get("nome", "Gestor") if isinstance(gestor, dict) else str(gestor)
    sensiveis = (ctx.state.get("plano") or {}).get("sensiveis", {}).get("descricoes", [])
    return RequestInput(
        message=f"Aprovação necessária de {nome_gestor} para acessos sensíveis: {', '.join(sensiveis)}.",
        response_schema={
            "type": "object",
            "properties": {"aprovado": {"type": "boolean"}},
            "required": ["aprovado"],
        },
    )


@node
async def decidir_pos_gestor(ctx: Context, node_input: dict[str, Any]) -> Event:
    """Encaminha a decisão do gestor para provisionamento sensível ou recusa."""
    aprovado = bool(node_input.get("aprovado"))
    rota = "aprovado" if aprovado else "recusado"
    return Event(actions=EventActions(route=rota), output={"aprovado": aprovado})


@node
async def prov_github_sensivel(ctx: Context) -> dict[str, Any]:
    """Provisiona times GitHub sensíveis após aprovação do gestor."""
    return await executar_provisionamento_sistema(ctx.state, "github", sensivel=True)


@node
async def prov_nuvem_sensivel(ctx: Context) -> dict[str, Any]:
    """Provisiona papéis de nuvem sensíveis após aprovação do gestor."""
    return await executar_provisionamento_sistema(ctx.state, "nuvem", sensivel=True)


@node
async def desfecho_gestor(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    """Converge os desfechos de aprovação (`join_sensiveis`) e recusa antes de `join_final`."""
    if "prov_github_sensivel" in node_input or "prov_nuvem_sensivel" in node_input:
        criados: list[str] = []
        erros: list[str] = []
        for key in sorted(node_input.keys()):
            item = node_input[key]
            criados.extend(item.get("criados", []))
            if not item.get("ok", True):
                erros.extend(item.get("erros") or [f"{key}: erro"])
        return {"ok": not erros, "aprovado": True, "criados": criados, "erros": erros}
    return {"ok": True, "aprovado": False, "criados": [], "erros": []}


def registrar_pendencia_aprovacao_se_necessario(
    pedido_id: str,
    interrupt_id: str | None,
    *,
    config: Config | None = None,
) -> None:
    """Hook de abertura de pendência `aprovacao` (stub F03; implementação completa em F04)."""
    # shortcut: F04 implementará abertura de pendência `aprovacao` + gestor via MCP quando Turno 1 pausar
    _ = (pedido_id, interrupt_id, config)


async def processar_resposta_aprovacao(
    pedido_id: str,
    pendencia_id: str,
    aprovado: bool,
    *,
    config: Config | None = None,
) -> PedidoEnvelope:
    """Handler da resposta `aprovacao` (stub F03; retomada completa do ADK `Runner` em F04)."""
    cfg = config or carregar_config()
    consumir_pendencia(cfg.esteira_db_path, pedido_id, pendencia_id, {"aprovado": aprovado})
    envelope = obter_pedido(cfg.esteira_db_path, pedido_id)
    assert envelope is not None
    return envelope
