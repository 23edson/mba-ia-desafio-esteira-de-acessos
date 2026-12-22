#!/usr/bin/env python3
"""Protótipo executável da ADR-001 no google-adk==2.2.0.

Comprova empiricamente os cinco comportamentos estruturais do grafo Workflow:
1. admissao_sem_sensiveis:
   4 ramos paralelos -> join_admissao -> concluir_pedido.
2. admissao_com_sensiveis + aprovado=True pós-restart (SqliteSessionService):
   4 ramos base paralelos -> join_base -> registrar_base_parcial em paralelo com
   aguardar_aprovacao_gestor (RequestInput); novo Runner/SqliteSessionService
   (simulando Ctrl+C); zero reexecução dos nós do Turno 1; fan-out sensível
   paralelo -> join_sensiveis -> desfecho_gestor -> join_final único -> concluir_pedido.
3. admissao_com_sensiveis + aprovado=False pós-restart:
   convergência por decidir_pos_gestor (rota 'recusado') -> desfecho_gestor ->
   join_final único -> concluir_pedido, sem executar nós sensíveis e sem JoinNode órfão.
4. desligamento:
   4 revogações paralelas -> join_desligamento -> concluir_pedido, sem aprovação de gestor.
5. falha_ramo_base (esgotamento do deadline da ADR-002 sem abortar irmãos):
   ramo base captura erro terminal e devolve ok=False em vez de lançar exceção;
   os demais ramos irmãos concluem normalmente, join_base dispara e
   registrar_base_parcial sinaliza situacao_parcial='falhou' (com interrupt residual
   na sessão ADK, que a aplicação ignora e nunca mantém aberta em SQLite).
"""
from __future__ import annotations

import asyncio
import importlib.metadata
import logging
import tempfile
from pathlib import Path

from google.adk import Context, Event, Runner, Workflow
from google.adk.apps import App
from google.adk.events import EventActions, RequestInput
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.adk.workflow import JoinNode, START, node
from google.genai import types

logging.disable(logging.CRITICAL)

EXEC_LOG: list[str] = []
MODO_ROTA: str = "admissao_com_sensiveis"
FALHAR_CHAT_BASE: bool = False


@node
async def calcular_plano_acessos(ctx: Context):
    EXEC_LOG.append(f"calcular_plano:{MODO_ROTA}")
    return Event(
        actions=EventActions(route=MODO_ROTA),
        output={"rota": MODO_ROTA, "email": "tiago.prado@nimbus.dev"},
    )


@node
async def prov_email_direto(ctx: Context):
    EXEC_LOG.append("prov_email_direto_start")
    await asyncio.sleep(0.08)
    EXEC_LOG.append("prov_email_direto_end")
    return {"criados": ["email:carla.mendes@nimbus.dev"]}


@node
async def prov_github_direto(ctx: Context):
    EXEC_LOG.append("prov_github_direto_start")
    await asyncio.sleep(0.08)
    EXEC_LOG.append("prov_github_direto_end")
    return {"criados": ["github:risco"]}


@node
async def prov_chat_direto(ctx: Context):
    EXEC_LOG.append("prov_chat_direto_start")
    await asyncio.sleep(0.08)
    EXEC_LOG.append("prov_chat_direto_end")
    return {"criados": ["chat:geral", "chat:avisos", "chat:risco"]}


@node
async def prov_nuvem_direto(ctx: Context):
    EXEC_LOG.append("prov_nuvem_direto_start")
    await asyncio.sleep(0.08)
    EXEC_LOG.append("prov_nuvem_direto_end")
    return {"criados": ["nuvem:leitura-basica", "nuvem:risco-leitura", "nuvem:deploy-homolog"]}


join_admissao = JoinNode(name="join_admissao")


@node
async def prov_email(ctx: Context):
    EXEC_LOG.append("prov_email_start")
    await asyncio.sleep(0.10)
    EXEC_LOG.append("prov_email_end")
    return {"ok": True, "criados": ["email:tiago.prado@nimbus.dev"]}


@node
async def prov_github_ns(ctx: Context):
    EXEC_LOG.append("prov_github_ns_start")
    await asyncio.sleep(0.10)
    EXEC_LOG.append("prov_github_ns_end")
    return {"ok": True, "criados": ["github:plataforma"]}


@node
async def prov_chat(ctx: Context):
    EXEC_LOG.append("prov_chat_start")
    await asyncio.sleep(0.04)
    if FALHAR_CHAT_BASE:
        EXEC_LOG.append("prov_chat_end_error")
        return {"ok": False, "criados": [], "erro": "chat indisponivel apos deadline de retentativa"}
    await asyncio.sleep(0.06)
    EXEC_LOG.append("prov_chat_end")
    return {"ok": True, "criados": ["chat:geral", "chat:avisos", "chat:plataforma"]}


@node
async def prov_nuvem_ns(ctx: Context):
    EXEC_LOG.append("prov_nuvem_ns_start")
    await asyncio.sleep(0.10)
    EXEC_LOG.append("prov_nuvem_ns_end")
    return {"ok": True, "criados": ["nuvem:leitura-basica", "nuvem:infra-leitura", "nuvem:deploy-homolog"]}


join_base = JoinNode(name="join_base")


@node
async def registrar_base_parcial(ctx: Context, node_input: dict):
    EXEC_LOG.append(f"registrar_base_parcial:{sorted(node_input.keys())}")
    criados: list[str] = []
    erros: list[str] = []
    for k in sorted(node_input.keys()):
        item = node_input[k]
        criados.extend(item.get("criados", []))
        if not item.get("ok", True):
            erros.append(f"{k}: {item.get('erro', 'erro')}")
    if erros:
        EXEC_LOG.append(f"registrar_base_parcial_falhou:{erros}")
        return {"ok": False, "situacao_parcial": "falhou", "criados_base": criados, "erros": erros}
    return {"ok": True, "situacao_parcial": "aguardando_resposta", "criados_base": criados, "erros": []}


@node
async def aguardar_aprovacao_gestor(ctx: Context):
    EXEC_LOG.append("aguardar_aprovacao_gestor")
    return RequestInput(
        message="Sofia Arantes, aprova acessos sensíveis?",
        response_schema={
            "type": "object",
            "properties": {"aprovado": {"type": "boolean"}},
            "required": ["aprovado"],
        },
    )


@node
async def decidir_pos_gestor(ctx: Context, node_input: dict):
    aprovado = bool(node_input.get("aprovado"))
    EXEC_LOG.append(f"decidir_pos_gestor:{aprovado}")
    rota = "aprovado" if aprovado else "recusado"
    return Event(actions=EventActions(route=rota), output={"aprovado": aprovado})


@node
async def prov_github_sensivel(ctx: Context):
    EXEC_LOG.append("prov_github_sens_start")
    await asyncio.sleep(0.08)
    EXEC_LOG.append("prov_github_sens_end")
    return {"criados": ["github:infraestrutura"]}


@node
async def prov_nuvem_sensivel(ctx: Context):
    EXEC_LOG.append("prov_nuvem_sens_start")
    await asyncio.sleep(0.08)
    EXEC_LOG.append("prov_nuvem_sens_end")
    return {"criados": ["nuvem:deploy-producao"]}


join_sensiveis = JoinNode(name="join_sensiveis")


@node
async def desfecho_gestor(ctx: Context, node_input: dict):
    if "prov_github_sensivel" in node_input or "prov_nuvem_sensivel" in node_input:
        criados: list[str] = []
        for k in sorted(node_input.keys()):
            criados.extend(node_input[k].get("criados", []))
        EXEC_LOG.append(f"desfecho_gestor:aprovado:{criados}")
        return {"aprovado": True, "criados_sensiveis": criados}
    EXEC_LOG.append("desfecho_gestor:recusado")
    return {"aprovado": False, "criados_sensiveis": []}


join_final = JoinNode(name="join_final")


@node
async def revogar_email(ctx: Context):
    EXEC_LOG.append("revogar_email_start")
    await asyncio.sleep(0.08)
    EXEC_LOG.append("revogar_email_end")
    return {"revogados": ["email:marcos.vieira@nimbus.dev"]}


@node
async def revogar_github(ctx: Context):
    EXEC_LOG.append("revogar_github_start")
    await asyncio.sleep(0.08)
    EXEC_LOG.append("revogar_github_end")
    return {"revogados": ["github:pagamentos"]}


@node
async def revogar_chat(ctx: Context):
    EXEC_LOG.append("revogar_chat_start")
    await asyncio.sleep(0.08)
    EXEC_LOG.append("revogar_chat_end")
    return {"revogados": ["chat:geral", "chat:avisos", "chat:pagamentos"]}


@node
async def revogar_nuvem(ctx: Context):
    EXEC_LOG.append("revogar_nuvem_start")
    await asyncio.sleep(0.08)
    EXEC_LOG.append("revogar_nuvem_end")
    return {"revogados": ["nuvem:leitura-basica", "nuvem:pagamentos-leitura", "nuvem:deploy-homolog", "nuvem:deploy-producao"]}


join_desligamento = JoinNode(name="join_desligamento")


@node
async def concluir_pedido(ctx: Context, node_input: dict):
    EXEC_LOG.append(f"concluir_pedido:{sorted(node_input.keys())}")
    return {"situacao": "concluido", "fontes": sorted(node_input.keys())}


def build_runner(db_path: str) -> tuple[Runner, SqliteSessionService]:
    wf = Workflow(
        name="esteira_acessos",
        edges=[
            (
                START,
                calcular_plano_acessos,
                {
                    "admissao_sem_sensiveis": (
                        prov_email_direto,
                        prov_github_direto,
                        prov_chat_direto,
                        prov_nuvem_direto,
                    ),
                    "admissao_com_sensiveis": (
                        prov_email,
                        prov_github_ns,
                        prov_chat,
                        prov_nuvem_ns,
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
            ((prov_email_direto, prov_github_direto, prov_chat_direto, prov_nuvem_direto), join_admissao, concluir_pedido),
            ((prov_email, prov_github_ns, prov_chat, prov_nuvem_ns), join_base, registrar_base_parcial),
            (
                aguardar_aprovacao_gestor,
                decidir_pos_gestor,
                {
                    "aprovado": (prov_github_sensivel, prov_nuvem_sensivel),
                    "recusado": desfecho_gestor,
                },
            ),
            ((prov_github_sensivel, prov_nuvem_sensivel), join_sensiveis, desfecho_gestor),
            ((registrar_base_parcial, desfecho_gestor), join_final, concluir_pedido),
            ((revogar_email, revogar_github, revogar_chat, revogar_nuvem), join_desligamento, concluir_pedido),
        ],
    )
    ss = SqliteSessionService(db_path)
    app = App(name="esteira_adr001_spike", root_agent=wf)
    return Runner(app=app, session_service=ss), ss


def find_pending_interrupt(session) -> str | None:
    pending: dict[str, dict] = {}
    for ev in session.events:
        if not ev.content or not ev.content.parts:
            continue
        for part in ev.content.parts:
            if part.function_call and part.function_call.name == "adk_request_input" and part.function_call.id:
                pending[part.function_call.id] = part.function_call.args
            if part.function_response and part.function_response.name == "adk_request_input" and part.function_response.id:
                pending.pop(part.function_response.id, None)
    return list(pending.keys())[-1] if pending else None


def assert_parallel_overlap(events: list[str], prefix: str, expected_count: int) -> None:
    starts = [i for i, x in enumerate(events) if x.startswith(prefix) and x.endswith("_start")]
    ends = [i for i, x in enumerate(events) if x.startswith(prefix) and x.endswith("_end")]
    assert len(starts) == expected_count and len(ends) == expected_count, (starts, ends, events)
    assert max(starts) < min(ends), f"Sem sobreposicao paralela para {prefix}: {events}"


async def scenario_admissao_sem_sensiveis() -> None:
    global MODO_ROTA, FALHAR_CHAT_BASE
    MODO_ROTA = "admissao_sem_sensiveis"
    FALHAR_CHAT_BASE = False

    with tempfile.TemporaryDirectory() as tmp:
        db_path = str(Path(tmp) / "adk_sessions.db")
        EXEC_LOG.clear()
        runner, ss = build_runner(db_path)
        sess = await ss.create_session(app_name=runner.app_name, user_id="rh", session_id="ped-ns")
        msg = types.Content(role="user", parts=[types.Part.from_text(text="admitir")])
        async for _ in runner.run_async(session_id=sess.id, user_id="rh", new_message=msg):
            pass

        sess_end = await ss.get_session(app_name=runner.app_name, user_id="rh", session_id="ped-ns")
        assert find_pending_interrupt(sess_end) is None
        assert_parallel_overlap(EXEC_LOG, "prov_", 4)
        assert "concluir_pedido:['prov_chat_direto', 'prov_email_direto', 'prov_github_direto', 'prov_nuvem_direto']" in EXEC_LOG
        print("OK [1/5] admissao_sem_sensiveis: 4 ramos paralelos -> join_admissao -> concluir_pedido")


async def scenario_admissao_sensivel(idx: int, aprovado: bool) -> None:
    global MODO_ROTA, FALHAR_CHAT_BASE
    MODO_ROTA = "admissao_com_sensiveis"
    FALHAR_CHAT_BASE = False

    with tempfile.TemporaryDirectory() as tmp:
        db_path = str(Path(tmp) / "adk_sessions.db")
        EXEC_LOG.clear()

        runner1, ss1 = build_runner(db_path)
        sess = await ss1.create_session(app_name=runner1.app_name, user_id="rh", session_id="ped-sens")
        msg1 = types.Content(role="user", parts=[types.Part.from_text(text="iniciar")])
        async for _ in runner1.run_async(session_id=sess.id, user_id="rh", new_message=msg1):
            pass

        sess1 = await ss1.get_session(app_name=runner1.app_name, user_id="rh", session_id="ped-sens")
        int_id = find_pending_interrupt(sess1)
        turn1 = list(EXEC_LOG)
        assert int_id is not None, "Esperava interrupt_id pendente no Turno 1"
        assert_parallel_overlap(turn1, "prov_", 4)
        assert any(x.startswith("registrar_base_parcial:") for x in turn1), turn1
        assert not any(x.startswith("concluir_pedido:") for x in turn1), turn1

        EXEC_LOG.clear()
        runner2, ss2 = build_runner(db_path)
        msg2 = types.Content(
            role="user",
            parts=[
                types.Part(
                    function_response=types.FunctionResponse(
                        id=int_id,
                        name="adk_request_input",
                        response={"aprovado": aprovado},
                    )
                )
            ],
        )
        async for _ in runner2.run_async(session_id="ped-sens", user_id="rh", new_message=msg2):
            pass

        sess2 = await ss2.get_session(app_name=runner2.app_name, user_id="rh", session_id="ped-sens")
        assert find_pending_interrupt(sess2) is None, "Interrupt deveria estar resolvido"
        turn2 = list(EXEC_LOG)

        for proibido in ("calcular_plano", "prov_email", "prov_github_ns", "prov_chat", "prov_nuvem_ns", "registrar_base_parcial"):
            assert not any(x.startswith(proibido) for x in turn2), f"Reexecucao indevida de {proibido}: {turn2}"

        if aprovado:
            assert_parallel_overlap(turn2, "prov_", 2)
            assert any(x.startswith("desfecho_gestor:aprovado:") for x in turn2), turn2
        else:
            assert not any("_sens_" in x for x in turn2), turn2
            assert "desfecho_gestor:recusado" in turn2, turn2

        assert "concluir_pedido:['desfecho_gestor', 'registrar_base_parcial']" in turn2, turn2
        print(f"OK [{idx}/5] admissao_com_sensiveis(aprovado={aprovado}) pos-restart -> {turn2}")


async def scenario_desligamento() -> None:
    global MODO_ROTA, FALHAR_CHAT_BASE
    MODO_ROTA = "desligamento"
    FALHAR_CHAT_BASE = False

    with tempfile.TemporaryDirectory() as tmp:
        db_path = str(Path(tmp) / "adk_sessions.db")
        EXEC_LOG.clear()

        runner, ss = build_runner(db_path)
        sess = await ss.create_session(app_name=runner.app_name, user_id="rh", session_id="ped-desl")
        msg = types.Content(role="user", parts=[types.Part.from_text(text="desligar")])
        async for _ in runner.run_async(session_id=sess.id, user_id="rh", new_message=msg):
            pass

        sess_end = await ss.get_session(app_name=runner.app_name, user_id="rh", session_id="ped-desl")
        assert find_pending_interrupt(sess_end) is None
        assert_parallel_overlap(EXEC_LOG, "revogar_", 4)
        assert not any(x.startswith("aguardar_aprovacao_gestor") for x in EXEC_LOG), EXEC_LOG
        assert "concluir_pedido:['revogar_chat', 'revogar_email', 'revogar_github', 'revogar_nuvem']" in EXEC_LOG
        print("OK [4/5] desligamento: 4 revogacoes paralelas -> join_desligamento -> concluir_pedido (sem gestor)")


async def scenario_falha_ramo_base() -> None:
    global MODO_ROTA, FALHAR_CHAT_BASE
    MODO_ROTA = "admissao_com_sensiveis"
    FALHAR_CHAT_BASE = True

    with tempfile.TemporaryDirectory() as tmp:
        db_path = str(Path(tmp) / "adk_sessions.db")
        EXEC_LOG.clear()

        runner, ss = build_runner(db_path)
        sess = await ss.create_session(app_name=runner.app_name, user_id="rh", session_id="ped-fail")
        msg = types.Content(role="user", parts=[types.Part.from_text(text="iniciar")])
        async for _ in runner.run_async(session_id=sess.id, user_id="rh", new_message=msg):
            pass

        sess_fail = await ss.get_session(app_name=runner.app_name, user_id="rh", session_id="ped-fail")
        int_residual = find_pending_interrupt(sess_fail)
        assert int_residual is not None
        # Todos os 3 irmaos saudaveis concluiram sem cancelamento no meio de escrita
        for irmao in ("prov_email_end", "prov_github_ns_end", "prov_nuvem_ns_end"):
            assert irmao in EXEC_LOG, f"Irmao {irmao} nao concluiu: {EXEC_LOG}"
        assert "prov_chat_end_error" in EXEC_LOG, EXEC_LOG
        assert any(x.startswith("registrar_base_parcial_falhou:") for x in EXEC_LOG), EXEC_LOG
        assert not any(x.startswith("concluir_pedido:") for x in EXEC_LOG), EXEC_LOG
        print(
            "OK [5/5] falha_ramo_base: irmaos concluiram, join_base disparou, "
            "registrar_base_parcial sinalizou falhou e "
            f"interrupt_residual_sessao={int_residual is not None}"
        )


async def main() -> None:
    adk_ver = importlib.metadata.version("google-adk")
    print(f"google-adk=={adk_ver}")
    await scenario_admissao_sem_sensiveis()
    await scenario_admissao_sensivel(2, aprovado=True)
    await scenario_admissao_sensivel(3, aprovado=False)
    await scenario_desligamento()
    await scenario_falha_ramo_base()
    print("ADR001_SPIKE_ALL_PASSED")


if __name__ == "__main__":
    asyncio.run(main())
