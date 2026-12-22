"""Testes unitários e de grafo ADK 2.2.0 para `esteira/workflow.py` (`F03`)."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from google.genai import types

from esteira.config import Config
from esteira.db import abrir_pendencia, criar_pedido, init_db, listar_trilha, obter_pedido
from esteira.diretorio import ValidacaoDiretorio
from esteira.modelos import PedidoEstruturado
from esteira.politica import calcular_plano_acessos
from esteira.sistemas import (
    ClienteSistemas,
    definir_cliente_sistemas_factory,
    resetar_cliente_sistemas_factory,
)
from esteira.workflow import (
    APP_NAME,
    construir_runner_workflow,
    encontrar_interrupt_pendente,
    executar_workflow_pedido,
)


def _config_teste(tmp_path: Path, *, deadline_s: float = 5.0) -> Config:
    return Config(
        google_api_key="",
        gemini_model="gemini-3.5-flash-lite",
        nimbus_sistemas_url="http://sistemas.test",
        nimbus_diretorio_mcp_url="http://localhost:8765/mcp",
        nimbus_http_read_timeout_s=10.0,
        nimbus_retry_deadline_s=deadline_s,
        api_host="127.0.0.1",
        api_port=8000,
        esteira_db_path=tmp_path / "esteira.db",
        adk_session_db_path=tmp_path / "adk_sessions.db",
    )


def _estado_inicial_workflow(
    cfg: Config,
    pedido_id: str,
    validacao: ValidacaoDiretorio,
) -> dict[str, Any]:
    return {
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


def _registrar_chamada_escrita(
    chamadas: list[dict[str, Any]],
    sistema: str,
    alvo: str,
    inicio: float,
    fim: float,
) -> None:
    chamadas.append({"sistema": sistema, "alvo": alvo, "inicio": inicio, "fim": fim})


def _criar_mock_transport(
    chamadas: list[dict[str, Any]],
    *,
    atraso_s: float = 0.08,
    status_chat: int = 201,
) -> httpx.MockTransport:
    nuvem_papeis: list[dict[str, str]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        metodo = request.method
        if metodo == "GET" and path == "/nuvem/papeis":
            email = request.url.params.get("email", "")
            atrib = [item for item in nuvem_papeis if item["email"] == email]
            return httpx.Response(200, json={"atribuicoes": atrib})

        inicio = time.monotonic()
        if atraso_s > 0:
            await asyncio.sleep(atraso_s)
        fim = time.monotonic()

        if path == "/email/contas":
            _registrar_chamada_escrita(chamadas, "email", path, inicio, fim)
            return httpx.Response(201, json={"ok": True})
        if path.startswith("/github/times/"):
            _registrar_chamada_escrita(chamadas, "github", path, inicio, fim)
            return httpx.Response(200, json={"ok": True})
        if path.startswith("/chat/canais/"):
            _registrar_chamada_escrita(chamadas, "chat", path, inicio, fim)
            return httpx.Response(status_chat, json={"ok": status_chat < 400})
        if path == "/nuvem/papeis" and metodo == "POST":
            _registrar_chamada_escrita(chamadas, "nuvem", path, inicio, fim)
            body = request.content.decode("utf-8")
            import json

            dados = json.loads(body)
            nuvem_papeis.append(
                {
                    "id": f"n-{len(nuvem_papeis) + 1}",
                    "email": dados["email"],
                    "papel": dados["papel"],
                }
            )
            return httpx.Response(201, json={"ok": True})
        return httpx.Response(404, json={"erro": "rota desconhecida"})

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_admissao_sem_sensiveis_paralela_e_sobreposicao(tmp_path: Path) -> None:
    cfg = _config_teste(tmp_path)
    init_db(cfg.esteira_db_path)
    criar_pedido(
        cfg.esteira_db_path,
        "ped-carla",
        "Admissão Carla Mendes",
        tipo="admissao",
        pessoa="Carla Mendes",
        email="carla.mendes@nimbus.dev",
        time="risco",
        cargo="engenheiro-de-software",
        nivel="pleno",
    )

    chamadas: list[dict[str, Any]] = []
    transport = _criar_mock_transport(chamadas, atraso_s=0.08)

    def factory(c: Config) -> ClienteSistemas:
        return ClienteSistemas(
            c,
            db_path=c.esteira_db_path,
            transport=transport,
            backoff_base_s=0.01,
            backoff_max_s=0.02,
        )

    validacao = ValidacaoDiretorio(
        valido=True,
        pedido=PedidoEstruturado(
            tipo="admissao",
            pessoa="Carla Mendes",
            time="risco",
            cargo="engenheiro-de-software",
            nivel="pleno",
        ),
        email="carla.mendes@nimbus.dev",
    )

    env = await executar_workflow_pedido(
        "ped-carla", validacao, config=cfg, client_factory=factory
    )
    assert env.situacao == "concluido"
    assert env.pendencia is None

    plano = calcular_plano_acessos("risco", "pleno")
    esperados = (
        ["email: carla.mendes@nimbus.dev"]
        + [f"github: {t}" for t in plano.nao_sensiveis.times_github]
        + [f"chat: {c}" for c in plano.nao_sensiveis.canais]
        + [f"nuvem: {p}" for p in plano.nao_sensiveis.papeis_nuvem]
    )
    assert set(env.acessos.criados) == set(esperados)

    # Primeiro disparo de cada um dos 4 sistemas ocorreu com janelas sobrepostas.
    primeiras: dict[str, dict[str, Any]] = {}
    for ch in chamadas:
        primeiras.setdefault(ch["sistema"], ch)
    assert set(primeiras.keys()) == {"email", "github", "chat", "nuvem"}
    assert max(c["inicio"] for c in primeiras.values()) < min(
        c["fim"] for c in primeiras.values()
    )

    trilha = listar_trilha(cfg.esteira_db_path, "ped-carla") or []
    etapas = [item.etapa for item in trilha]
    assert "acessos_calculados" in etapas
    assert "chamada_sistema" in etapas
    assert etapas[-1] == "pedido_concluido"
    assert cfg.adk_session_db_path.exists()


@pytest.mark.asyncio
async def test_falha_terminal_ramo_nao_aborta_irmaos_e_cancela_pendencia(
    tmp_path: Path,
) -> None:
    cfg = _config_teste(tmp_path, deadline_s=0.12)
    init_db(cfg.esteira_db_path)
    criar_pedido(
        cfg.esteira_db_path,
        "ped-fail-chat",
        "Admissão Carla Mendes",
        tipo="admissao",
        pessoa="Carla Mendes",
        email="carla.mendes@nimbus.dev",
        time="risco",
        cargo="engenheiro-de-software",
        nivel="pleno",
    )
    abrir_pendencia(
        cfg.esteira_db_path,
        "ped-fail-chat",
        "pend-aberta-pre",
        "dado_faltante",
        "Pendência prévia simulada",
    )

    chamadas: list[dict[str, Any]] = []
    transport = _criar_mock_transport(chamadas, atraso_s=0.05, status_chat=503)

    def factory(c: Config) -> ClienteSistemas:
        return ClienteSistemas(
            c,
            db_path=c.esteira_db_path,
            transport=transport,
            backoff_base_s=0.01,
            backoff_max_s=0.02,
        )

    validacao = ValidacaoDiretorio(
        valido=True,
        pedido=PedidoEstruturado(
            tipo="admissao",
            pessoa="Carla Mendes",
            time="risco",
            cargo="engenheiro-de-software",
            nivel="pleno",
        ),
        email="carla.mendes@nimbus.dev",
    )

    env = await executar_workflow_pedido(
        "ped-fail-chat", validacao, config=cfg, client_factory=factory
    )
    assert env.situacao == "falhou"
    assert env.pendencia is None
    assert "email: carla.mendes@nimbus.dev" in env.acessos.criados

    trilha = listar_trilha(cfg.esteira_db_path, "ped-fail-chat") or []
    sistemas_ok = {
        item.detalhe["sistema"]
        for item in trilha
        if item.etapa == "chamada_sistema" and item.detalhe.get("erro") is None
    }
    assert {"email", "github", "nuvem"}.issubset(sistemas_ok)
    assert any(item.etapa == "pedido_falhou" for item in trilha)

    conn = sqlite3.connect(cfg.esteira_db_path)
    try:
        rows = conn.execute(
            "SELECT status FROM pendencias WHERE pedido_id = ?", ("ped-fail-chat",)
        ).fetchall()
    finally:
        conn.close()
    assert [r[0] for r in rows] == ["cancelada"]


@pytest.mark.asyncio
async def test_antecipado_workflow_request_input_restart_aprovado_recusado_e_falha_base(
    tmp_path: Path,
) -> None:
    validacao = ValidacaoDiretorio(
        valido=True,
        pedido=PedidoEstruturado(
            tipo="admissao",
            pessoa="Tiago Prado",
            time="plataforma",
            cargo="engenheiro-de-software",
            nivel="senior",
        ),
        email="tiago.prado@nimbus.dev",
        gestor={"id": "sofia.arantes", "nome": "Sofia Arantes", "email": "sofia.arantes@nimbus.dev"},
    )

    # Cenário A: pausa RequestInput + restart SqliteSessionService + aprovado=True (0 reexecução base)
    cfg_a = _config_teste(tmp_path / "cenario_a")
    init_db(cfg_a.esteira_db_path)
    criar_pedido(
        cfg_a.esteira_db_path,
        "ped-tiago-a",
        "Admissão Tiago Prado",
        tipo="admissao",
        pessoa="Tiago Prado",
        email="tiago.prado@nimbus.dev",
        time="plataforma",
        cargo="engenheiro-de-software",
        nivel="senior",
    )

    chamadas_a: list[dict[str, Any]] = []
    transport_a = _criar_mock_transport(chamadas_a, atraso_s=0.02)

    def factory_a(c: Config) -> ClienteSistemas:
        return ClienteSistemas(
            c, db_path=c.esteira_db_path, transport=transport_a, backoff_base_s=0.01
        )

    runner1, ss1 = construir_runner_workflow(cfg_a)
    await ss1.create_session(
        app_name=APP_NAME,
        user_id="rh",
        session_id="sess-tiago-a",
        state=_estado_inicial_workflow(cfg_a, "ped-tiago-a", validacao),
    )
    tok_f = definir_cliente_sistemas_factory(factory_a)
    try:
        async for _ in runner1.run_async(
            session_id="sess-tiago-a",
            user_id="rh",
            new_message=types.Content(role="user", parts=[types.Part.from_text(text="iniciar")]),
        ):
            pass
    finally:
        resetar_cliente_sistemas_factory(tok_f)

    sess_pausada = await ss1.get_session(
        app_name=APP_NAME, user_id="rh", session_id="sess-tiago-a"
    )
    interrupt_id = encontrar_interrupt_pendente(sess_pausada)
    assert interrupt_id is not None
    qtd_base_turno1 = len(chamadas_a)
    assert qtd_base_turno1 >= 4
    env_pausa = obter_pedido(cfg_a.esteira_db_path, "ped-tiago-a")
    assert env_pausa is not None and env_pausa.situacao == "aguardando_resposta"
    assert "email: tiago.prado@nimbus.dev" in env_pausa.acessos.criados

    # Novo Runner/SqliteSessionService simulando restart do processo
    chamadas_a.clear()
    runner2, ss2 = construir_runner_workflow(cfg_a)
    msg_aprov = types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    id=interrupt_id,
                    name="adk_request_input",
                    response={"aprovado": True},
                )
            )
        ],
    )
    tok_f = definir_cliente_sistemas_factory(factory_a)
    try:
        async for _ in runner2.run_async(
            session_id="sess-tiago-a", user_id="rh", new_message=msg_aprov
        ):
            pass
    finally:
        resetar_cliente_sistemas_factory(tok_f)

    sess_fim_a = await ss2.get_session(
        app_name=APP_NAME, user_id="rh", session_id="sess-tiago-a"
    )
    assert encontrar_interrupt_pendente(sess_fim_a) is None
    # Apenas os 2 sensiveis (github infraestrutura + nuvem deploy-producao), zero email/chat base!
    assert {c["sistema"] for c in chamadas_a} == {"github", "nuvem"}
    assert all(
        "infraestrutura" in c["alvo"] or c["alvo"] == "/nuvem/papeis" for c in chamadas_a
    )
    env_fim_a = obter_pedido(cfg_a.esteira_db_path, "ped-tiago-a")
    assert env_fim_a is not None and env_fim_a.situacao == "concluido"
    assert "github: infraestrutura" in env_fim_a.acessos.criados
    assert "nuvem: deploy-producao" in env_fim_a.acessos.criados

    # Cenário B: aprovado=False após restart converge via desfecho_gestor + join_final sem nó órfão
    cfg_b = _config_teste(tmp_path / "cenario_b")
    init_db(cfg_b.esteira_db_path)
    criar_pedido(cfg_b.esteira_db_path, "ped-tiago-b", "Admissão Beatriz Nunes")
    chamadas_b: list[dict[str, Any]] = []
    transport_b = _criar_mock_transport(chamadas_b, atraso_s=0.01)

    def factory_b(c: Config) -> ClienteSistemas:
        return ClienteSistemas(
            c, db_path=c.esteira_db_path, transport=transport_b, backoff_base_s=0.01
        )

    runner_b1, ss_b1 = construir_runner_workflow(cfg_b)
    await ss_b1.create_session(
        app_name=APP_NAME,
        user_id="rh",
        session_id="sess-tiago-b",
        state=_estado_inicial_workflow(cfg_b, "ped-tiago-b", validacao),
    )
    tok_f = definir_cliente_sistemas_factory(factory_b)
    try:
        async for _ in runner_b1.run_async(
            session_id="sess-tiago-b",
            user_id="rh",
            new_message=types.Content(role="user", parts=[types.Part.from_text(text="iniciar")]),
        ):
            pass
    finally:
        resetar_cliente_sistemas_factory(tok_f)

    sess_b1 = await ss_b1.get_session(app_name=APP_NAME, user_id="rh", session_id="sess-tiago-b")
    int_b = encontrar_interrupt_pendente(sess_b1)
    assert int_b is not None
    chamadas_b.clear()

    runner_b2, _ss_b2 = construir_runner_workflow(cfg_b)
    msg_rec = types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    id=int_b,
                    name="adk_request_input",
                    response={"aprovado": False},
                )
            )
        ],
    )
    tok_f = definir_cliente_sistemas_factory(factory_b)
    try:
        async for _ in runner_b2.run_async(
            session_id="sess-tiago-b", user_id="rh", new_message=msg_rec
        ):
            pass
    finally:
        resetar_cliente_sistemas_factory(tok_f)

    assert chamadas_b == []
    env_fim_b = obter_pedido(cfg_b.esteira_db_path, "ped-tiago-b")
    assert env_fim_b is not None and env_fim_b.situacao == "concluido"
    assert "github: infraestrutura" not in env_fim_b.acessos.criados

    # Cenário C: falha em ramo base (ok=False) não cancela irmãos, marca falhou e ignora interrupt residual
    cfg_c = _config_teste(tmp_path / "cenario_c", deadline_s=0.1)
    init_db(cfg_c.esteira_db_path)
    criar_pedido(cfg_c.esteira_db_path, "ped-tiago-c", "Admissão Tiago Falha Base")
    chamadas_c: list[dict[str, Any]] = []
    transport_c = _criar_mock_transport(chamadas_c, atraso_s=0.02, status_chat=400)

    def factory_c(c: Config) -> ClienteSistemas:
        return ClienteSistemas(
            c, db_path=c.esteira_db_path, transport=transport_c, backoff_base_s=0.01
        )

    runner_c, ss_c = construir_runner_workflow(cfg_c)
    await ss_c.create_session(
        app_name=APP_NAME,
        user_id="rh",
        session_id="sess-tiago-c",
        state=_estado_inicial_workflow(cfg_c, "ped-tiago-c", validacao),
    )
    tok_f = definir_cliente_sistemas_factory(factory_c)
    try:
        async for _ in runner_c.run_async(
            session_id="sess-tiago-c",
            user_id="rh",
            new_message=types.Content(role="user", parts=[types.Part.from_text(text="iniciar")]),
        ):
            pass
    finally:
        resetar_cliente_sistemas_factory(tok_f)

    sess_c = await ss_c.get_session(app_name=APP_NAME, user_id="rh", session_id="sess-tiago-c")
    assert encontrar_interrupt_pendente(sess_c) is not None
    assert {"email", "github", "nuvem"}.issubset({c["sistema"] for c in chamadas_c})
    env_c = obter_pedido(cfg_c.esteira_db_path, "ped-tiago-c")
    assert env_c is not None and env_c.situacao == "falhou"
    assert env_c.pendencia is None
    conn_c = sqlite3.connect(cfg_c.esteira_db_path)
    try:
        abertas = conn_c.execute(
            "SELECT COUNT(*) FROM pendencias WHERE pedido_id = ? AND status = 'aberta'",
            ("ped-tiago-c",),
        ).fetchone()[0]
    finally:
        conn_c.close()
    assert abertas == 0
