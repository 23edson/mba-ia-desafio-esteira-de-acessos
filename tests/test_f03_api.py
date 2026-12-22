"""Testes contratuais das rotas HTTP em `esteira/api.py` (`F03`)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from esteira.agente import ExtracaoPedido
from esteira.api import app
from esteira.config import Config
from esteira.db import (
    abrir_pendencia,
    criar_pedido,
    init_db,
    listar_trilha,
)
from esteira.diretorio import ValidacaoDiretorio
from esteira.modelos import PedidoEstruturado
from esteira.plugins import ModeloIndisponivelError
from esteira.sistemas import ClienteSistemas


class _FakeDiretorio:
    async def validar_extracao(
        self,
        *,
        tipo: str | None,
        pessoa: str | None,
        time: str | None,
        cargo: str | None,
        nivel: str | None,
        mensagens_rh: list[str],
        pedido_id: str | None = None,
    ) -> ValidacaoDiretorio:
        _ = (mensagens_rh, pedido_id)
        if not time:
            return ValidacaoDiretorio(
                valido=False,
                pedido=PedidoEstruturado(
                    tipo="admissao",
                    pessoa=pessoa,
                    cargo="analista-de-produto",
                    nivel="pleno",
                ),
                faltantes=["time"],
                mensagem_rh="Informe os seguintes dados obrigatórios: time.",
            )
        return ValidacaoDiretorio(
            valido=True,
            pedido=PedidoEstruturado(
                tipo="admissao" if tipo != "desligamento" else "desligamento",
                pessoa=pessoa or "Carla Mendes",
                time=time.lower(),
                cargo=cargo or "engenheiro-de-software",
                nivel=nivel or "pleno",
            ),
            email=f"{(pessoa or 'carla mendes').lower().replace(' ', '.')}@nimbus.dev",
        )


def _mock_client_factory(cfg: Config) -> ClienteSistemas:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/nuvem/papeis":
            return httpx.Response(200, json={"atribuicoes": []})
        if request.url.path.startswith("/github/times/"):
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(201, json={"ok": True})

    return ClienteSistemas(
        cfg,
        db_path=cfg.esteira_db_path,
        transport=httpx.MockTransport(handler),
        backoff_base_s=0.01,
    )


@pytest.fixture
def api_cliente(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, Path]]:
    db_path = tmp_path / "esteira_api_f03.db"
    adk_path = tmp_path / "adk_api_f03.db"
    monkeypatch.setenv("ESTEIRA_DB_PATH", str(db_path))
    monkeypatch.setenv("ADK_SESSION_DB_PATH", str(adk_path))
    init_db(db_path)

    async def extrator_padrao(
        mensagens_rh: list[str], *, pedido_id: str | None = None, config: Config | None = None
    ) -> ExtracaoPedido:
        _ = (pedido_id, config)
        texto = " ".join(mensagens_rh).lower()
        if "rodrigo" in texto:
            return ExtracaoPedido(
                tipo="admissao",
                pessoa="Rodrigo Salles",
                time="dados" if "dados" in texto else None,
                cargo="analista-de-produto",
                nivel="pleno",
            )
        return ExtracaoPedido(
            tipo="admissao",
            pessoa="Carla Mendes",
            time="risco",
            cargo="engenheiro-de-software",
            nivel="pleno",
        )

    app.state.extrator = extrator_padrao
    app.state.diretorio = _FakeDiretorio()
    app.state.client_factory = _mock_client_factory

    try:
        with TestClient(app) as client:
            yield client, db_path
    finally:
        app.state.extrator = None
        app.state.diretorio = None
        app.state.client_factory = None


def test_post_pedidos_envelope_e_validacao(api_cliente: tuple[TestClient, Path]) -> None:
    client, _ = api_cliente

    resp_vazio = client.post("/pedidos", json={"texto": "   "})
    assert resp_vazio.status_code == 422

    resp_ok = client.post(
        "/pedidos",
        json={"texto": "Admissão da Carla Mendes, engenheira de software plena no time de Risco."},
    )
    assert resp_ok.status_code == 201
    body = resp_ok.json()
    assert set(body.keys()) == {"pedido_id", "situacao", "pendencia", "pedido", "acessos"}
    assert body["situacao"] == "concluido"
    assert body["pendencia"] is None
    assert body["pedido"]["time"] == "risco"
    assert "email: carla.mendes@nimbus.dev" in body["acessos"]["criados"]

    resp_get = client.get(f"/pedidos/{body['pedido_id']}")
    assert resp_get.status_code == 200
    assert resp_get.json() == body

    assert client.get("/pedidos/ped-nao-existe").status_code == 404


def test_post_respostas_ordem_404_409_422_e_503_reabertura(
    api_cliente: tuple[TestClient, Path],
) -> None:
    client, db_path = api_cliente

    # 1) 404 antes de qualquer validação do corpo da resposta
    resp_404 = client.post(
        "/pedidos/ped-inexistente/respostas",
        json={"pendencia_id": "pend-x", "resposta": {}},
    )
    assert resp_404.status_code == 404

    # 2) Pedido com pendência de aprovação para testar 422 estrito e 409
    criar_pedido(db_path, "ped-aprov-ordem", "Admissão Tiago Prado")
    abrir_pendencia(
        db_path,
        "ped-aprov-ordem",
        "pend-aprov-1",
        "aprovacao",
        "Aprovar sensíveis?",
        gestor={"nome": "Sofia Arantes"},
        acessos_sensiveis=["github: infraestrutura"],
    )
    assert (
        client.post(
            "/pedidos/ped-aprov-ordem/respostas",
            json={"pendencia_id": "pend-errada", "resposta": {}},
        ).status_code
        == 409
    )
    for invalido in ({"aprovado": "false"}, {"aprovado": "yes"}, {"texto": "sim"}):
        r422 = client.post(
            "/pedidos/ped-aprov-ordem/respostas",
            json={"pendencia_id": "pend-aprov-1", "resposta": invalido},
        )
        assert r422.status_code == 422

    conn = sqlite3.connect(db_path)
    try:
        status_aprov = conn.execute(
            "SELECT status FROM pendencias WHERE id = 'pend-aprov-1'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert status_aprov == "aberta"

    # 3) Pedido com dado_faltante -> 422 -> 503 com reabertura -> 200 -> 409
    resp_rodrigo = client.post(
        "/pedidos",
        json={"texto": "Admissão do Rodrigo Salles como analista de produto pleno."},
    )
    assert resp_rodrigo.status_code == 201
    env_r = resp_rodrigo.json()
    assert env_r["situacao"] == "aguardando_resposta"
    assert env_r["pendencia"]["tipo"] == "dado_faltante"
    assert env_r["acessos"] == {"criados": [], "revogados": []}

    pid = env_r["pedido_id"]
    pend_id = env_r["pendencia"]["id"]

    # 422 em dado_faltante mantém pendência aberta
    r422_rh = client.post(
        f"/pedidos/{pid}/respostas",
        json={"pendencia_id": pend_id, "resposta": {"texto": "   "}},
    )
    assert r422_rh.status_code == 422

    # Falha do modelo (503) reabre pendência e mantém aguardando_resposta
    extrator_anterior = app.state.extrator

    async def extrator_falha(
        mensagens_rh: list[str], *, pedido_id: str | None = None, config: Config | None = None
    ) -> ExtracaoPedido:
        _ = (mensagens_rh, pedido_id, config)
        raise ModeloIndisponivelError("Gemini 503 simulado")

    app.state.extrator = extrator_falha
    try:
        r503 = client.post(
            f"/pedidos/{pid}/respostas",
            json={"pendencia_id": pend_id, "resposta": {"texto": "É do time de Dados"}},
        )
        assert r503.status_code == 503
    finally:
        app.state.extrator = extrator_anterior

    get_pos_503 = client.get(f"/pedidos/{pid}")
    assert get_pos_503.status_code == 200
    assert get_pos_503.json()["situacao"] == "aguardando_resposta"
    assert get_pos_503.json()["pendencia"]["id"] == pend_id
    trilha = listar_trilha(db_path, pid) or []
    assert any(item.etapa == "pendencia_reaberta" for item in trilha)

    # Resposta válida -> 200 concluido
    r200 = client.post(
        f"/pedidos/{pid}/respostas",
        json={"pendencia_id": pend_id, "resposta": {"texto": "É do time de Dados"}},
    )
    assert r200.status_code == 200
    body200 = r200.json()
    assert set(body200.keys()) == {"pedido_id", "situacao", "pendencia", "pedido", "acessos"}
    assert body200["situacao"] == "concluido"
    assert body200["pendencia"] is None
    assert body200["pedido"]["time"] == "dados"

    # Reenvio após consumo -> 409
    r409 = client.post(
        f"/pedidos/{pid}/respostas",
        json={"pendencia_id": pend_id, "resposta": {"texto": "É do time de Dados"}},
    )
    assert r409.status_code == 409
