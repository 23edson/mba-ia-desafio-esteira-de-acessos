"""Testes unitários do motor de política e regras de idempotência/retry em `F01`."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from esteira.config import carregar_config
from esteira.db import criar_pedido, init_db, listar_trilha
from esteira.politica import (
    calcular_plano_acessos,
    gerar_email,
    listar_universo_revogacao,
)
from esteira.sistemas import ClienteSistemas


def _setup_db(tmp_path: Path, pedido_id: str = "ped-f01-unit") -> Path:
    db_path = tmp_path / "esteira.db"
    init_db(db_path)
    criar_pedido(db_path, pedido_id, "Admissão teste")
    return db_path


def test_gerar_email_normaliza_acentos_e_rejeita_invalido() -> None:
    assert gerar_email("Tiago Prado") == "tiago.prado@nimbus.dev"
    assert gerar_email("José Antônio da Conceição") == "jose.conceicao@nimbus.dev"
    assert gerar_email("Ágata Araújo") == "agata.araujo@nimbus.dev"
    assert gerar_email("  Carla   Mendes  ") == "carla.mendes@nimbus.dev"

    for invalido in ("", "   ", "Beatriz"):
        with pytest.raises(ValueError):
            gerar_email(invalido)


def test_calcular_plano_acessos_todos_times_e_niveis() -> None:
    plano_sen = calcular_plano_acessos("plataforma", "senior")
    assert plano_sen.nao_sensiveis.email is True
    assert plano_sen.nao_sensiveis.times_github == ["plataforma"]
    assert plano_sen.nao_sensiveis.canais == ["geral", "avisos", "plataforma"]
    assert plano_sen.nao_sensiveis.papeis_nuvem == [
        "leitura-basica",
        "infra-leitura",
        "deploy-homolog",
    ]
    assert plano_sen.sensiveis.times_github == ["infraestrutura"]
    assert plano_sen.sensiveis.papeis_nuvem == ["deploy-producao"]
    assert plano_sen.sensiveis.descricoes == [
        "github: infraestrutura",
        "nuvem: deploy-producao",
    ]

    plano_jr = calcular_plano_acessos("pagamentos", "junior")
    assert plano_jr.nao_sensiveis.times_github == ["pagamentos"]
    assert plano_jr.sensiveis.times_github == []
    assert plano_jr.sensiveis.papeis_nuvem == []
    assert plano_jr.sensiveis.descricoes == []

    with pytest.raises(ValueError):
        calcular_plano_acessos("juridico", "pleno")
    with pytest.raises(ValueError):
        calcular_plano_acessos("risco", "diretor")


def test_listar_universo_revogacao_une_todos_blocos() -> None:
    universo = listar_universo_revogacao()
    assert universo.times_github == [
        "pagamentos",
        "risco",
        "plataforma",
        "infraestrutura",
        "dados",
    ]
    assert universo.canais == [
        "geral",
        "avisos",
        "pagamentos",
        "risco",
        "plataforma",
        "dados",
    ]
    assert universo.papeis_nuvem == [
        "leitura-basica",
        "pagamentos-leitura",
        "risco-leitura",
        "infra-leitura",
        "dados-leitura",
        "deploy-homolog",
        "deploy-producao",
    ]


@pytest.mark.asyncio
async def test_config_timeouts_e_trilha_caminho_feliz(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NIMBUS_HTTP_READ_TIMEOUT_S", raising=False)
    monkeypatch.delenv("NIMBUS_RETRY_DEADLINE_S", raising=False)
    cfg = carregar_config()
    db_path = _setup_db(tmp_path)

    chamadas: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        chamadas.append((request.method, request.url.path))
        if request.url.path == "/email/contas":
            return httpx.Response(409, json={"erro": "conta já existe"})
        if request.url.path.startswith("/github/times/"):
            return httpx.Response(
                200,
                json={"time": "plataforma", "email": "t@nimbus.dev", "ja_era_membro": False},
            )
        if request.url.path.startswith("/chat/canais/"):
            assert request.headers.get("Idempotency-Key") == (
                "ped-f01-unit:chat:geral:tiago.prado@nimbus.dev"
            )
            return httpx.Response(201, json={"id": "chat-1"})
        if request.method == "GET" and request.url.path == "/nuvem/papeis":
            return httpx.Response(200, json={"atribuicoes": []})
        if request.method == "POST" and request.url.path == "/nuvem/papeis":
            return httpx.Response(201, json={"id": "atr-1"})
        raise AssertionError(f"Rota inesperada: {request.method} {request.url.path}")

    async with ClienteSistemas(
        cfg, db_path=db_path, transport=httpx.MockTransport(handler)
    ) as cli:
        assert cli._client.timeout.read == cfg.nimbus_http_read_timeout_s == 120.0
        assert cli.deadline_s == cfg.nimbus_retry_deadline_s == 180.0
        assert 0.25 <= cli._calcular_backoff(1) <= 2.5

        r_email = await cli.provisionar_email("ped-f01-unit", "tiago.prado@nimbus.dev")
        r_git = await cli.provisionar_github(
            "ped-f01-unit", "tiago.prado@nimbus.dev", ["plataforma"]
        )
        r_chat = await cli.provisionar_chat(
            "ped-f01-unit", "tiago.prado@nimbus.dev", ["geral"]
        )
        r_nuvem = await cli.provisionar_nuvem(
            "ped-f01-unit", "tiago.prado@nimbus.dev", ["leitura-basica"]
        )

    assert all(r.ok for r in (r_email, r_git, r_chat, r_nuvem))
    trilha = listar_trilha(db_path, "ped-f01-unit")
    assert trilha is not None
    assert len(trilha) == len(chamadas) == 5
    assert all(item.etapa == "chamada_sistema" for item in trilha)
    assert trilha[0].detalhe["status"] == 409
    assert trilha[0].detalhe["efeito"] == "ja_existia"


@pytest.mark.asyncio
async def test_retry_503_429_e_erro_transporte_ate_sucesso(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)
    tentativa = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal tentativa
        tentativa += 1
        if tentativa == 1:
            return httpx.Response(503, json={"erro": "indisponível"})
        if tentativa == 2:
            return httpx.Response(429, json={"erro": "rate limit"})
        if tentativa == 3:
            raise httpx.ConnectError("falha de conexão", request=request)
        return httpx.Response(201, json={"email": "carla.mendes@nimbus.dev"})

    async with ClienteSistemas(
        db_path=db_path,
        deadline_s=5.0,
        backoff_base_s=0.005,
        backoff_max_s=0.01,
        transport=httpx.MockTransport(handler),
    ) as cli:
        res = await cli.provisionar_email("ped-f01-unit", "carla.mendes@nimbus.dev")

    assert res.ok is True
    assert res.confirmados == ["email: carla.mendes@nimbus.dev"]
    trilha = listar_trilha(db_path, "ped-f01-unit")
    assert trilha is not None
    assert [t.detalhe["status"] for t in trilha] == [503, 429, None, 201]


@pytest.mark.asyncio
async def test_4xx_nao_retentavel_falha_imediato_e_registra_trilha(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)
    statuses = iter([400, 422, 404])
    reqs = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal reqs
        reqs += 1
        return httpx.Response(next(statuses), json={"erro": "inválido"})

    async with ClienteSistemas(
        db_path=db_path,
        backoff_base_s=0.005,
        backoff_max_s=0.01,
        transport=httpx.MockTransport(handler),
    ) as cli:
        r_400 = await cli.provisionar_email("ped-f01-unit", "bad@nimbus.dev")
        r_422 = await cli.provisionar_chat("ped-f01-unit", "bad@nimbus.dev", ["geral"])
        r_del_404 = await cli.revogar_email("ped-f01-unit", "naoexiste@nimbus.dev")

    assert reqs == 3
    assert r_400.ok is False
    assert r_422.ok is False
    assert r_del_404.ok is True
    trilha = listar_trilha(db_path, "ped-f01-unit")
    assert trilha is not None
    assert [t.detalhe["status"] for t in trilha] == [400, 422, 404]


@pytest.mark.asyncio
async def test_nuvem_read_timeout_no_post_nao_repete_post(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)
    post_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_count
        if request.method == "GET":
            return httpx.Response(200, json={"atribuicoes": []})
        post_count += 1
        raise httpx.ReadTimeout("timeout leitura no POST", request=request)

    async with ClienteSistemas(
        db_path=db_path,
        deadline_s=5.0,
        backoff_base_s=0.005,
        backoff_max_s=0.01,
        transport=httpx.MockTransport(handler),
    ) as cli:
        res = await cli.provisionar_nuvem(
            "ped-f01-unit", "tiago.prado@nimbus.dev", ["deploy-producao"]
        )

    assert post_count == 1
    assert res.ok is False
    assert res.confirmados == []
    trilha = listar_trilha(db_path, "ped-f01-unit")
    assert trilha is not None
    assert any(
        t.detalhe["operacao"] == "atribuir_papel"
        and "read_timeout_ambiguo" in (t.detalhe["erro"] or "")
        for t in trilha
    )


@pytest.mark.asyncio
async def test_nuvem_falha_no_get_repete_apenas_get(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)
    metodos: list[str] = []
    get_tentativas = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal get_tentativas
        metodos.append(request.method)
        if request.method == "GET":
            get_tentativas += 1
            if get_tentativas < 3:
                return httpx.Response(503, json={"erro": "indisponível"})
            return httpx.Response(200, json={"atribuicoes": []})
        return httpx.Response(201, json={"id": "atr-10", "papel": "leitura-basica"})

    async with ClienteSistemas(
        db_path=db_path,
        deadline_s=5.0,
        backoff_base_s=0.005,
        backoff_max_s=0.01,
        transport=httpx.MockTransport(handler),
    ) as cli:
        res = await cli.provisionar_nuvem(
            "ped-f01-unit", "tiago.prado@nimbus.dev", ["leitura-basica"]
        )

    assert res.ok is True
    assert metodos == ["GET", "GET", "GET", "POST"]


@pytest.mark.asyncio
async def test_estouro_deadline_por_operacao_retorna_ok_false(tmp_path: Path) -> None:
    db_path = _setup_db(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if "/times/plataforma/" in request.url.path:
            return httpx.Response(
                200, json={"time": "plataforma", "email": "x", "ja_era_membro": False}
            )
        return httpx.Response(503, json={"erro": "sempre indisponivel"})

    async with ClienteSistemas(
        db_path=db_path,
        deadline_s=0.15,
        backoff_base_s=0.02,
        backoff_max_s=0.03,
        transport=httpx.MockTransport(handler),
    ) as cli:
        res = await cli.provisionar_github(
            "ped-f01-unit",
            "tiago.prado@nimbus.dev",
            ["plataforma", "infraestrutura"],
        )

    assert res.ok is False
    assert res.confirmados == ["github: plataforma"]
    assert res.erros
    trilha = listar_trilha(db_path, "ped-f01-unit")
    assert trilha is not None
    assert len(trilha) >= 3
