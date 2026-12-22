"""Orquestração paralela ADK (`Workflow` + `JoinNode`) com sessões duráveis em SQLite."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from google.adk import Context, Event, Runner, Workflow
from google.adk.apps import App
from google.adk.events import EventActions
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.adk.workflow import START, JoinNode, node
from google.genai import types

from esteira.aprovacao import (
    aguardar_aprovacao_gestor,
    decidir_pos_gestor,
    desfecho_gestor,
    prov_chat_base,
    prov_email_base,
    prov_github_ns_base,
    prov_github_sensivel,
    prov_nuvem_ns_base,
    prov_nuvem_sensivel,
    registrar_base_parcial,
    registrar_pendencia_aprovacao_se_necessario,
)
from esteira.config import Config, carregar_config
from esteira.db import (
    atualizar_pedido,
    init_db,
    marcar_pedido_falhou,
    obter_pedido,
    registrar_trilha,
)
from esteira.desligamento import revogar_chat, revogar_email, revogar_github, revogar_nuvem
from esteira.diretorio import ValidacaoDiretorio
from esteira.modelos import PedidoEnvelope
from esteira.plugins import AuditPlugin, definir_pedido_atual, resetar_pedido_atual
from esteira.politica import calcular_plano_acessos, listar_universo_revogacao
from esteira.sistemas import (
    ClienteSistemasFactory,
    config_de_state,
    definir_cliente_sistemas_factory,
    executar_provisionamento_sistema,
    resetar_cliente_sistemas_factory,
)

APP_NAME = "esteira_acessos"


@node
async def calcular_plano_acessos_node(ctx: Context) -> Event:
    """Calcula acessos em código (`G1`) e roteia para o fluxo do pedido."""
    cfg = config_de_state(ctx.state)
    pedido_id = str(ctx.state["pedido_id"])
    tipo = str(ctx.state["tipo"])

    if tipo == "desligamento":
        universo = listar_universo_revogacao()
        universo_dict = universo.model_dump()
        ctx.state["universo_revogacao"] = universo_dict
        registrar_trilha(
            cfg.esteira_db_path,
            pedido_id,
            "acessos_calculados",
            {"tipo": "desligamento", "universo_revogacao": universo_dict},
        )
        return Event(
            actions=EventActions(route="desligamento"),
            output={"rota": "desligamento"},
        )

    time_id = str(ctx.state["time"])
    nivel = str(ctx.state["nivel"])
    plano = calcular_plano_acessos(time_id, nivel)
    plano_dict = plano.model_dump()
    ctx.state["plano"] = plano_dict

    rota = "admissao_com_sensiveis" if plano.sensiveis.descricoes else "admissao_sem_sensiveis"
    registrar_trilha(
        cfg.esteira_db_path,
        pedido_id,
        "acessos_calculados",
        {"tipo": "admissao", "rota": rota, "plano": plano_dict},
    )
    return Event(
        actions=EventActions(route=rota),
        output={"rota": rota, "plano": plano_dict},
    )


@node
async def prov_email_direto(ctx: Context) -> dict[str, Any]:
    """Provisiona conta de e-mail na rota de admissão sem itens sensíveis."""
    return await executar_provisionamento_sistema(ctx.state, "email", sensivel=False)


@node
async def prov_github_direto(ctx: Context) -> dict[str, Any]:
    """Provisiona times GitHub na rota de admissão sem itens sensíveis."""
    return await executar_provisionamento_sistema(ctx.state, "github", sensivel=False)


@node
async def prov_chat_direto(ctx: Context) -> dict[str, Any]:
    """Provisiona canais de chat na rota de admissão sem itens sensíveis."""
    return await executar_provisionamento_sistema(ctx.state, "chat", sensivel=False)


@node
async def prov_nuvem_direto(ctx: Context) -> dict[str, Any]:
    """Provisiona papéis na nuvem na rota de admissão sem itens sensíveis."""
    return await executar_provisionamento_sistema(ctx.state, "nuvem", sensivel=False)


@node
async def concluir_pedido_node(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
    """Consolida os ramos paralelos após o `JoinNode` e persiste conclusão ou falha."""
    cfg = config_de_state(ctx.state)
    pedido_id = str(ctx.state["pedido_id"])
    tipo = str(ctx.state.get("tipo") or "admissao")

    if "revogar_email" in node_input or tipo == "desligamento":
        revogados: list[str] = []
        erros: list[str] = []
        for key in sorted(node_input.keys()):
            item = node_input[key]
            revogados.extend(item.get("revogados", []))
            if not item.get("ok", True):
                erros.extend(item.get("erros") or [f"{key}: erro"])
        if erros:
            marcar_pedido_falhou(cfg.esteira_db_path, pedido_id, acessos_revogados=revogados)
            registrar_trilha(
                cfg.esteira_db_path,
                pedido_id,
                "pedido_falhou",
                {"erros": erros, "acessos_revogados": revogados},
            )
            return {"situacao": "falhou", "revogados": revogados, "erros": erros}
        atualizar_pedido(
            cfg.esteira_db_path,
            pedido_id,
            situacao="concluido",
            acessos_revogados=revogados,
        )
        registrar_trilha(
            cfg.esteira_db_path,
            pedido_id,
            "pedido_concluido",
            {"acessos_revogados": revogados},
        )
        return {"situacao": "concluido", "revogados": revogados}

    criados: list[str] = []
    erros = []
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
            {"erros": erros, "acessos_criados": criados},
        )
        return {"situacao": "falhou", "criados": criados, "erros": erros}

    atualizar_pedido(
        cfg.esteira_db_path,
        pedido_id,
        situacao="concluido",
        acessos_criados=criados,
    )
    registrar_trilha(
        cfg.esteira_db_path,
        pedido_id,
        "pedido_concluido",
        {"acessos_criados": criados},
    )
    return {"situacao": "concluido", "criados": criados}


def construir_workflow_esteira() -> Workflow:
    """Constrói o grafo `Workflow` completo sem `RetryConfig` nos nós (`ADR-001`, `ADR-002`)."""
    join_admissao = JoinNode(name="join_admissao")
    join_base = JoinNode(name="join_base")
    join_sensiveis = JoinNode(name="join_sensiveis")
    join_final = JoinNode(name="join_final")
    join_desligamento = JoinNode(name="join_desligamento")

    return Workflow(
        name=APP_NAME,
        edges=[
            (
                START,
                calcular_plano_acessos_node,
                {
                    "admissao_sem_sensiveis": (
                        prov_email_direto,
                        prov_github_direto,
                        prov_chat_direto,
                        prov_nuvem_direto,
                    ),
                    "admissao_com_sensiveis": (
                        prov_email_base,
                        prov_github_ns_base,
                        prov_chat_base,
                        prov_nuvem_ns_base,
                        aguardar_aprovacao_gestor,
                    ),
                    "desligamento": (
                        revogar_email,
                        revogar_github,
                        revogar_chat,
                        revogar_nuvem,
                    ),
                },
            ),
            (
                (prov_email_direto, prov_github_direto, prov_chat_direto, prov_nuvem_direto),
                join_admissao,
                concluir_pedido_node,
            ),
            (
                (prov_email_base, prov_github_ns_base, prov_chat_base, prov_nuvem_ns_base),
                join_base,
                registrar_base_parcial,
            ),
            (
                aguardar_aprovacao_gestor,
                decidir_pos_gestor,
                {
                    "aprovado": (prov_github_sensivel, prov_nuvem_sensivel),
                    "recusado": desfecho_gestor,
                },
            ),
            (
                (prov_github_sensivel, prov_nuvem_sensivel),
                join_sensiveis,
                desfecho_gestor,
            ),
            (
                (registrar_base_parcial, desfecho_gestor),
                join_final,
                concluir_pedido_node,
            ),
            (
                (revogar_email, revogar_github, revogar_chat, revogar_nuvem),
                join_desligamento,
                concluir_pedido_node,
            ),
        ],
    )


def construir_runner_workflow(config: Config | None = None) -> tuple[Runner, SqliteSessionService]:
    """Instancia `Runner` + `SqliteSessionService` para o `Workflow` da esteira."""
    cfg = config or carregar_config()
    cfg.adk_session_db_path.parent.mkdir(parents=True, exist_ok=True)
    session_service = SqliteSessionService(str(cfg.adk_session_db_path))
    app = App(
        name=APP_NAME,
        root_agent=construir_workflow_esteira(),
        plugins=[AuditPlugin(db_path=cfg.esteira_db_path)],
    )
    return Runner(app=app, session_service=session_service), session_service


def encontrar_interrupt_pendente(session: Any) -> str | None:
    """Retorna o `function_call.id` de `adk_request_input` ainda sem resposta na sessão."""
    pendentes: dict[str, Any] = {}
    for ev in getattr(session, "events", None) or []:
        conteudo = getattr(ev, "content", None)
        partes = getattr(conteudo, "parts", None) or []
        for part in partes:
            fc = getattr(part, "function_call", None)
            if fc and fc.name == "adk_request_input" and fc.id:
                pendentes[fc.id] = fc.args
            fr = getattr(part, "function_response", None)
            if fr and fr.name == "adk_request_input" and fr.id:
                pendentes.pop(fr.id, None)
    return list(pendentes.keys())[-1] if pendentes else None


async def executar_workflow_pedido(
    pedido_id: str,
    validacao: ValidacaoDiretorio,
    *,
    config: Config | None = None,
    client_factory: ClienteSistemasFactory | None = None,
) -> PedidoEnvelope:
    """Executa o `Workflow` ADK para um pedido validado e retorna o envelope atualizado."""
    cfg = config or carregar_config()
    init_db(cfg.esteira_db_path)

    runner, session_service = construir_runner_workflow(cfg)
    session_id = f"wf-{pedido_id}-{uuid4().hex[:8]}"
    atualizar_pedido(cfg.esteira_db_path, pedido_id, adk_session_id=session_id)

    initial_state: dict[str, Any] = {
        "pedido_id": pedido_id,
        "tipo": validacao.pedido.tipo,
        "pessoa": validacao.pedido.pessoa,
        "email": validacao.email,
        "time": validacao.pedido.time,
        "cargo": validacao.pedido.cargo,
        "nivel": validacao.pedido.nivel,
        "gestor": validacao.gestor,
        "config": {
            "esteira_db_path": str(cfg.esteira_db_path),
            "adk_session_db_path": str(cfg.adk_session_db_path),
            "nimbus_sistemas_url": cfg.nimbus_sistemas_url,
            "nimbus_http_read_timeout_s": cfg.nimbus_http_read_timeout_s,
            "nimbus_retry_deadline_s": cfg.nimbus_retry_deadline_s,
        },
    }
    await session_service.create_session(
        app_name=APP_NAME,
        user_id="rh",
        session_id=session_id,
        state=initial_state,
    )

    msg = types.Content(role="user", parts=[types.Part.from_text(text="executar")])
    tok_pedido = definir_pedido_atual(pedido_id)
    tok_factory = definir_cliente_sistemas_factory(client_factory)
    try:
        async for _ in runner.run_async(session_id=session_id, user_id="rh", new_message=msg):
            pass
    except Exception as exc:  # noqa: BLE001 - falha inesperada encerra pedido sem deixar pendência aberta
        registrar_trilha(
            cfg.esteira_db_path,
            pedido_id,
            "pedido_falhou",
            {"etapa_origem": "workflow", "erro": str(exc)},
        )
        return marcar_pedido_falhou(cfg.esteira_db_path, pedido_id)
    finally:
        resetar_cliente_sistemas_factory(tok_factory)
        resetar_pedido_atual(tok_pedido)

    envelope = obter_pedido(cfg.esteira_db_path, pedido_id)
    assert envelope is not None
    if envelope.situacao == "aguardando_resposta":
        sess = await session_service.get_session(
            app_name=APP_NAME, user_id="rh", session_id=session_id
        )
        interrupt_id = encontrar_interrupt_pendente(sess)
        if interrupt_id is not None:
            registrar_pendencia_aprovacao_se_necessario(pedido_id, interrupt_id, config=cfg)
            envelope = obter_pedido(cfg.esteira_db_path, pedido_id)
            assert envelope is not None
    return envelope
