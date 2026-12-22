"""Testes das rotas skeleton da API FastAPI (F00)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from esteira.api import app
from esteira.db import abrir_pendencia, criar_pedido, init_db, registrar_trilha


@pytest.fixture
def cliente(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    db_path = tmp_path / "esteira_api.db"
    monkeypatch.setenv("ESTEIRA_DB_PATH", str(db_path))
    init_db(db_path)

    criar_pedido(
        db_path,
        "ped-aprov",
        "Admissão Tiago Prado",
        tipo="admissao",
        pessoa="Tiago Prado",
        email="tiago.prado@nimbus.dev",
        time="plataforma",
        cargo="engenheiro-de-software",
        nivel="senior",
        acessos_criados=["email: tiago.prado@nimbus.dev"],
    )
    abrir_pendencia(
        db_path,
        "ped-aprov",
        "pend-1",
        "aprovacao",
        "Aprovar acessos sensíveis",
        gestor={"nome": "Sofia Arantes", "email": "sofia.arantes@nimbus.dev"},
        acessos_sensiveis=["github: infraestrutura", "nuvem: deploy-producao"],
    )
    registrar_trilha(db_path, "ped-aprov", "pedido_recebido", {"texto": "Admissão Tiago Prado"})
    registrar_trilha(db_path, "ped-aprov", "pedido_extraido", {"pessoa": "Tiago Prado"})

    with TestClient(app) as client:
        yield client


def test_health_endpoint(cliente: TestClient) -> None:
    resp = cliente.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_get_pedido_existente_e_404(cliente: TestClient) -> None:
    resp_ok = cliente.get("/pedidos/ped-aprov")
    assert resp_ok.status_code == 200
    body = resp_ok.json()
    assert set(body.keys()) == {"pedido_id", "situacao", "pendencia", "pedido", "acessos"}
    assert body["pedido_id"] == "ped-aprov"
    assert body["situacao"] == "aguardando_resposta"
    assert body["pendencia"]["tipo"] == "aprovacao"
    assert body["pendencia"]["gestor"]["nome"] == "Sofia Arantes"
    assert body["acessos"] == {"criados": ["email: tiago.prado@nimbus.dev"], "revogados": []}

    resp_404 = cliente.get("/pedidos/ped-inexistente")
    assert resp_404.status_code == 404


def test_get_trilha_existente_e_404(cliente: TestClient) -> None:
    resp_ok = cliente.get("/pedidos/ped-aprov/trilha")
    assert resp_ok.status_code == 200
    itens = resp_ok.json()
    assert [i["etapa"] for i in itens] == ["pedido_recebido", "pedido_extraido"]
    assert all({"horario", "etapa", "detalhe"}.issubset(i.keys()) for i in itens)

    resp_404 = cliente.get("/pedidos/ped-inexistente/trilha")
    assert resp_404.status_code == 404
