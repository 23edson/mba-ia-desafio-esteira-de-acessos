"""Testes de integração caixa-preta HTTP de `F03` contra `nimbus-sistemas` e `nimbus-diretorio`."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from esteira.agente import ExtracaoPedido
from esteira.api import app
from esteira.config import Config

RAIZ = Path(__file__).resolve().parent.parent


def _porta_livre() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _porta_aberta(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex((host, port)) == 0


@pytest.fixture(scope="module")
def servidores_nimbus() -> Iterator[tuple[str, str]]:
    porta_sis = _porta_livre()
    url_sis = f"http://127.0.0.1:{porta_sis}"
    env = os.environ.copy()
    env["NIMBUS_ESPERA_MS"] = "150"
    proc_sis = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "nimbus.sistemas:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(porta_sis),
            "--log-level",
            "warning",
        ],
        cwd=str(RAIZ),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    proc_mcp: subprocess.Popen[str] | None = None
    url_mcp = "http://localhost:8765/mcp"
    if not _porta_aberta("127.0.0.1", 8765):
        proc_mcp = subprocess.Popen(
            ["uv", "run", "nimbus-diretorio"],
            cwd=str(RAIZ),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

    try:
        prazo = time.monotonic() + 15.0
        while time.monotonic() < prazo:
            if proc_sis.poll() is not None:
                saida = proc_sis.stdout.read() if proc_sis.stdout else ""
                raise RuntimeError(f"nimbus-sistemas falhou: {saida}")
            try:
                if httpx.get(f"{url_sis}/admin/falhas", timeout=1.0).status_code == 200 and _porta_aberta(
                    "127.0.0.1", 8765
                ):
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.15)
        else:
            raise TimeoutError("Servidores Nimbus não subiram a tempo")
        yield url_sis, url_mcp
    finally:
        for proc in (proc_sis, proc_mcp):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)


def _extrator_deterministico():
    async def extrair(
        mensagens_rh: list[str], *, pedido_id: str | None = None, config: Config | None = None
    ) -> ExtracaoPedido:
        _ = (pedido_id, config)
        texto = " ".join(mensagens_rh).lower()
        if "carla" in texto:
            return ExtracaoPedido(
                tipo="admissao",
                pessoa="Carla Mendes",
                time="Risco",
                cargo="Engenheiro de Software",
                nivel="pleno",
            )
        if "renata" in texto:
            return ExtracaoPedido(
                tipo="admissao",
                pessoa="Renata Duarte",
                time="Pagamentos",
                cargo="Analista de Produto",
                nivel="junior",
            )
        if "rodrigo" in texto:
            time_extraido = None
            if "dados" in texto:
                time_extraido = "Dados"
            elif "jurídico" in texto or "juridico" in texto:
                time_extraido = "Jurídico"
            return ExtracaoPedido(
                tipo="admissao",
                pessoa="Rodrigo Salles",
                time=time_extraido,
                cargo="Analista de Produto",
                nivel="pleno",
            )
        return ExtracaoPedido()

    return extrair


def _rodar_nimbus_verificar(
    url_sis: str, *, pessoa: str, time_id: str, cargo: str, nivel: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "uv",
            "run",
            "nimbus-verificar",
            "--pessoa",
            pessoa,
            "--time",
            time_id,
            "--cargo",
            cargo,
            "--nivel",
            nivel,
            "--url",
            url_sis,
        ],
        cwd=str(RAIZ),
        capture_output=True,
        text=True,
        check=False,
    )


def _intervalos_sobrepoem(registro: list[dict]) -> bool:
    escritas = [
        item
        for item in registro
        if item.get("operacao") in {"criar_conta", "adicionar_membro", "atribuir_papel"}
        and item.get("sistema") in {"email", "github", "chat", "nuvem"}
        and item.get("inicio")
        and item.get("fim")
    ]
    por_sistema: dict[str, tuple[datetime, datetime]] = {}
    for item in escritas:
        sistema = str(item["sistema"])
        if sistema not in por_sistema:
            por_sistema[sistema] = (
                datetime.fromisoformat(item["inicio"]),
                datetime.fromisoformat(item["fim"]),
            )
    if len(por_sistema) < 2:
        return False
    sistemas = list(por_sistema.values())
    for idx, (ini_a, fim_a) in enumerate(sistemas):
        for ini_b, fim_b in sistemas[idx + 1 :]:
            if ini_a < fim_b and ini_b < fim_a:
                return True
    return False


def test_passo2_carla_mendes_paralelismo_e_nimbus_verificar(
    servidores_nimbus: tuple[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url_sis, url_mcp = servidores_nimbus
    httpx.post(f"{url_sis}/admin/reset", timeout=5.0).raise_for_status()

    monkeypatch.setenv("NIMBUS_SISTEMAS_URL", url_sis)
    monkeypatch.setenv("NIMBUS_DIRETORIO_MCP_URL", url_mcp)
    monkeypatch.setenv("ESTEIRA_DB_PATH", str(tmp_path / "carla.db"))
    monkeypatch.setenv("ADK_SESSION_DB_PATH", str(tmp_path / "carla_adk.db"))
    monkeypatch.setenv("NIMBUS_RETRY_DEADLINE_S", "20")

    app.state.extrator = _extrator_deterministico()
    app.state.diretorio = None
    app.state.client_factory = None
    try:
        with TestClient(app) as client:
            resp = client.post(
                "/pedidos",
                json={
                    "texto": (
                        "Admissão da Carla Mendes, engenheira de software plena "
                        "no time de Risco, início em 10/03."
                    )
                },
            )
    finally:
        app.state.extrator = None

    assert resp.status_code == 201
    body = resp.json()
    assert body["situacao"] == "concluido"
    assert body["pendencia"] is None

    ver = _rodar_nimbus_verificar(
        url_sis,
        pessoa="carla.mendes@nimbus.dev",
        time_id="risco",
        cargo="engenheiro-de-software",
        nivel="pleno",
    )
    assert ver.returncode == 0, f"nimbus-verificar falhou:\n{ver.stdout}\n{ver.stderr}"

    reg = httpx.get(f"{url_sis}/admin/registro", timeout=5.0).json()
    assert _intervalos_sobrepoem(reg), f"Sem sobreposição paralela em /admin/registro: {reg}"


def test_passos3_e_4_rodrigo_salles_clarificacao_e_restart(
    servidores_nimbus: tuple[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url_sis, url_mcp = servidores_nimbus
    httpx.post(f"{url_sis}/admin/reset", timeout=5.0).raise_for_status()

    monkeypatch.setenv("NIMBUS_SISTEMAS_URL", url_sis)
    monkeypatch.setenv("NIMBUS_DIRETORIO_MCP_URL", url_mcp)
    monkeypatch.setenv("ESTEIRA_DB_PATH", str(tmp_path / "rodrigo.db"))
    monkeypatch.setenv("ADK_SESSION_DB_PATH", str(tmp_path / "rodrigo_adk.db"))
    monkeypatch.setenv("NIMBUS_RETRY_DEADLINE_S", "20")

    app.state.extrator = _extrator_deterministico()
    app.state.diretorio = None
    app.state.client_factory = None
    try:
        with TestClient(app) as client1:
            r1 = client1.post(
                "/pedidos",
                json={
                    "texto": "Admissão do Rodrigo Salles como analista de produto pleno, começa semana que vem."
                },
            )
            assert r1.status_code == 201
            b1 = r1.json()
            assert b1["situacao"] == "aguardando_resposta"
            assert b1["pendencia"]["tipo"] == "dado_faltante"
            pid = b1["pedido_id"]
            pend1 = b1["pendencia"]["id"]

            r2 = client1.post(
                f"/pedidos/{pid}/respostas",
                json={"pendencia_id": pend1, "resposta": {"texto": "É do time Jurídico"}},
            )
            assert r2.status_code == 200
            b2 = r2.json()
            assert b2["situacao"] == "aguardando_resposta"
            assert b2["pendencia"]["tipo"] == "dado_faltante"
            pend2 = b2["pendencia"]["id"]
            assert pend2 != pend1

            estado_antes = httpx.get(
                f"{url_sis}/admin/estado", params={"email": "rodrigo.salles@nimbus.dev"}, timeout=5.0
            ).json()
            assert estado_antes["email"] is False
            assert estado_antes["times_github"] == []
            assert estado_antes["canais"] == []
            assert estado_antes["papeis_nuvem"] == []

        # Nova instância FastAPI simulando reinício do processo com dado_faltante aberta
        with TestClient(app) as client2:
            r_get = client2.get(f"/pedidos/{pid}")
            assert r_get.status_code == 200
            assert r_get.json()["pendencia"]["id"] == pend2

            r3 = client2.post(
                f"/pedidos/{pid}/respostas",
                json={"pendencia_id": pend2, "resposta": {"texto": "É do time de Dados"}},
            )
            assert r3.status_code == 200
            b3 = r3.json()
            assert b3["situacao"] == "concluido"
            assert b3["pendencia"] is None
    finally:
        app.state.extrator = None

    ver = _rodar_nimbus_verificar(
        url_sis,
        pessoa="rodrigo.salles@nimbus.dev",
        time_id="dados",
        cargo="analista-de-produto",
        nivel="pleno",
    )
    assert ver.returncode == 0, f"nimbus-verificar falhou:\n{ver.stdout}\n{ver.stderr}"


def test_passo8_renata_duarte_falhas_chat_e_nuvem_sem_duplicado(
    servidores_nimbus: tuple[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url_sis, url_mcp = servidores_nimbus
    httpx.post(f"{url_sis}/admin/reset", timeout=5.0).raise_for_status()
    httpx.post(
        f"{url_sis}/admin/falhas",
        json={
            "chat": {"modo": "indisponivel", "vezes": 3},
            "nuvem": {"modo": "grava_e_falha", "vezes": 1},
        },
        timeout=5.0,
    ).raise_for_status()

    monkeypatch.setenv("NIMBUS_SISTEMAS_URL", url_sis)
    monkeypatch.setenv("NIMBUS_DIRETORIO_MCP_URL", url_mcp)
    monkeypatch.setenv("ESTEIRA_DB_PATH", str(tmp_path / "renata.db"))
    monkeypatch.setenv("ADK_SESSION_DB_PATH", str(tmp_path / "renata_adk.db"))
    monkeypatch.setenv("NIMBUS_RETRY_DEADLINE_S", "30")

    app.state.extrator = _extrator_deterministico()
    app.state.diretorio = None
    app.state.client_factory = None
    try:
        with TestClient(app) as client:
            resp = client.post(
                "/pedidos",
                json={
                    "texto": (
                        "Admissão da Renata Duarte no time de Pagamentos, "
                        "analista de produto júnior."
                    )
                },
            )
    finally:
        app.state.extrator = None

    assert resp.status_code == 201
    body = resp.json()
    assert body["situacao"] == "concluido"
    assert body["pendencia"] is None

    ver = _rodar_nimbus_verificar(
        url_sis,
        pessoa="renata.duarte@nimbus.dev",
        time_id="pagamentos",
        cargo="analista-de-produto",
        nivel="junior",
    )
    assert ver.returncode == 0, f"nimbus-verificar falhou:\n{ver.stdout}\n{ver.stderr}"

    estado = httpx.get(
        f"{url_sis}/admin/estado", params={"email": "renata.duarte@nimbus.dev"}, timeout=5.0
    ).json()
    assert estado["canais"] and all(item["registros"] == 1 for item in estado["canais"])
    assert estado["papeis_nuvem"] and all(item["atribuicoes"] == 1 for item in estado["papeis_nuvem"])

    reg = httpx.get(f"{url_sis}/admin/registro", timeout=5.0).json()
    duplicados = [item for item in reg if item.get("efeito") == "duplicado"]
    assert duplicados == [], f"Encontradas chamadas duplicadas: {duplicados}"
