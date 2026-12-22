"""Testes de integração caixa-preta contra subprocesso `nimbus-sistemas` (zero `import nimbus`)."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from esteira.db import criar_pedido, init_db, listar_trilha
from esteira.politica import calcular_plano_acessos, listar_universo_revogacao
from esteira.sistemas import ClienteSistemas


def _porta_livre() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="module")
def url_sistemas() -> Iterator[str]:
    porta = _porta_livre()
    url = f"http://127.0.0.1:{porta}"
    env = os.environ.copy()
    env["NIMBUS_ESPERA_MS"] = "30"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "nimbus.sistemas:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(porta),
            "--log-level",
            "warning",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        prazo = time.monotonic() + 15.0
        while time.monotonic() < prazo:
            if proc.poll() is not None:
                saida = proc.stdout.read() if proc.stdout else ""
                raise RuntimeError(f"nimbus-sistemas encerrou prematuramente: {saida}")
            try:
                resp = httpx.get(f"{url}/admin/falhas", timeout=1.0)
                if resp.status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        else:
            raise RuntimeError("Timeout aguardando subprocesso nimbus-sistemas")
        yield url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


@pytest.mark.asyncio
async def test_provisionamento_504_grava_e_falha_nos_4_sistemas_sem_duplicado(
    url_sistemas: str, tmp_path: Path
) -> None:
    db_path = tmp_path / "esteira.db"
    init_db(db_path)
    criar_pedido(db_path, "ped-f01-integ", "Admissão Beatriz Nunes")

    email = "beatriz.nunes@nimbus.dev"
    plano = calcular_plano_acessos("plataforma", "senior")
    todos_times = plano.nao_sensiveis.times_github + plano.sensiveis.times_github
    todos_papeis = plano.nao_sensiveis.papeis_nuvem + plano.sensiveis.papeis_nuvem

    async with httpx.AsyncClient(base_url=url_sistemas, timeout=5.0) as admin:
        (await admin.post("/admin/reset")).raise_for_status()
        (
            await admin.post(
                "/admin/falhas",
                json={
                    "email": {"modo": "grava_e_falha", "vezes": 1},
                    "github": {"modo": "grava_e_falha", "vezes": 1},
                    "chat": {"modo": "grava_e_falha", "vezes": 1},
                    "nuvem": {"modo": "grava_e_falha", "vezes": 1},
                },
            )
        ).raise_for_status()

        async with ClienteSistemas(
            base_url=url_sistemas,
            db_path=db_path,
            deadline_s=30.0,
            backoff_base_s=0.05,
            backoff_max_s=0.1,
        ) as cli:
            r_email = await cli.provisionar_email("ped-f01-integ", email)
            r_git = await cli.provisionar_github("ped-f01-integ", email, todos_times)
            r_chat = await cli.provisionar_chat(
                "ped-f01-integ", email, plano.nao_sensiveis.canais
            )
            r_nuvem = await cli.provisionar_nuvem("ped-f01-integ", email, todos_papeis)

        assert all(r.ok for r in (r_email, r_git, r_chat, r_nuvem))

        estado = (await admin.get("/admin/estado", params={"email": email})).json()
        assert estado["email"] is True
        assert set(estado["times_github"]) == set(todos_times)
        assert all(item["registros"] == 1 for item in estado["canais"])
        assert len(estado["canais"]) == len(plano.nao_sensiveis.canais)
        assert all(item["atribuicoes"] == 1 for item in estado["papeis_nuvem"])
        assert len(estado["papeis_nuvem"]) == len(todos_papeis)

        registro = (await admin.get("/admin/registro")).json()

    assert [c for c in registro if c["efeito"] == "duplicado"] == []
    assert any(
        c["sistema"] == "chat" and c["status"] == 200 and c["efeito"] == "ja_existia"
        for c in registro
    )
    assert any(
        c["sistema"] == "nuvem" and c["operacao"] == "listar_atribuicoes" and c["status"] == 200
        for c in registro
    )

    trilha = listar_trilha(db_path, "ped-f01-integ")
    assert trilha is not None
    assert any(
        t.etapa == "chamada_sistema" and t.detalhe["status"] == 504 for t in trilha
    )


@pytest.mark.asyncio
async def test_modo_lento_abaixo_do_read_timeout_conclui(
    url_sistemas: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NIMBUS_HTTP_READ_TIMEOUT_S", raising=False)
    db_path = tmp_path / "esteira.db"
    init_db(db_path)
    criar_pedido(db_path, "ped-f01-lento", "Admissão lenta Carla")

    async with httpx.AsyncClient(base_url=url_sistemas, timeout=5.0) as admin:
        (await admin.post("/admin/reset")).raise_for_status()
        (
            await admin.post(
                "/admin/falhas",
                json={"email": {"modo": "lento", "vezes": 1, "ms": 2500}},
            )
        ).raise_for_status()

    async with ClienteSistemas(base_url=url_sistemas, db_path=db_path) as cli:
        assert cli.read_timeout_s == 120.0
        res = await cli.provisionar_email("ped-f01-lento", "carla.nova@nimbus.dev")

    assert res.ok is True
    trilha = listar_trilha(db_path, "ped-f01-lento")
    assert trilha is not None
    assert trilha[-1].detalhe["status"] == 201


@pytest.mark.asyncio
async def test_desligamento_sob_503_504_nao_afeta_terceiros(
    url_sistemas: str, tmp_path: Path
) -> None:
    db_path = tmp_path / "esteira.db"
    init_db(db_path)
    criar_pedido(db_path, "ped-f01-deslig", "Desligamento Marcos Vieira")

    marcos = "marcos.vieira@nimbus.dev"
    priscila = "priscila.alencar@nimbus.dev"
    universo = listar_universo_revogacao()

    async with httpx.AsyncClient(base_url=url_sistemas, timeout=5.0) as admin:
        (await admin.post("/admin/reset")).raise_for_status()
        priscila_antes = (
            await admin.get("/admin/estado", params={"email": priscila})
        ).json()
        (
            await admin.post(
                "/admin/falhas",
                json={
                    "email": {"modo": "indisponivel", "vezes": 2},
                    "github": {"modo": "grava_e_falha", "vezes": 1},
                    "chat": {"modo": "grava_e_falha", "vezes": 1},
                    "nuvem": {"modo": "grava_e_falha", "vezes": 1},
                },
            )
        ).raise_for_status()

        async with ClienteSistemas(
            base_url=url_sistemas,
            db_path=db_path,
            deadline_s=30.0,
            backoff_base_s=0.05,
            backoff_max_s=0.1,
        ) as cli:
            r_email = await cli.revogar_email("ped-f01-deslig", marcos)
            r_git = await cli.revogar_github("ped-f01-deslig", marcos, universo.times_github)
            r_chat = await cli.revogar_chat("ped-f01-deslig", marcos, universo.canais)
            r_nuvem = await cli.revogar_nuvem("ped-f01-deslig", marcos)

        assert all(r.ok for r in (r_email, r_git, r_chat, r_nuvem))

        marcos_depois = (
            await admin.get("/admin/estado", params={"email": marcos})
        ).json()
        priscila_depois = (
            await admin.get("/admin/estado", params={"email": priscila})
        ).json()
        registro = (await admin.get("/admin/registro")).json()

    assert marcos_depois == {
        "email": False,
        "times_github": [],
        "canais": [],
        "papeis_nuvem": [],
    }
    assert priscila_depois == priscila_antes
    assert [c for c in registro if c["efeito"] == "duplicado"] == []

    trilha = listar_trilha(db_path, "ped-f01-deslig")
    assert trilha is not None
    assert all(t.etapa == "chamada_sistema" for t in trilha)
    assert any(t.detalhe["status"] == 503 for t in trilha)
    assert any(t.detalhe["status"] == 504 for t in trilha)
