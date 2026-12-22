"""Testes de integração caixa-preta contra `nimbus-diretorio` MCP e gate real (`F02`)."""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from esteira.agente import (
    ExtracaoPedido,
    continuar_clarificacao_rh,
    iniciar_intake_pedido,
    verificar_compatibilidade_modelo,
)
from esteira.config import Config, carregar_config
from esteira.db import listar_trilha
from esteira.diretorio import ClienteDiretorioMCP
from esteira.politica import gerar_email

RAIZ = Path(__file__).resolve().parent.parent
LOG_MCP = RAIZ / "var" / "diretorio-consultas.log"


def _porta_aberta(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((host, port)) == 0


@pytest.fixture(scope="module")
def servidor_mcp() -> Iterator[str]:
    url = "http://localhost:8765/mcp"
    proc: subprocess.Popen[str] | None = None
    if not _porta_aberta("127.0.0.1", 8765):
        proc = subprocess.Popen(
            ["uv", "run", "nimbus-diretorio"],
            cwd=str(RAIZ),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        prazo = time.monotonic() + 15.0
        while time.monotonic() < prazo:
            if _porta_aberta("127.0.0.1", 8765):
                break
            if proc.poll() is not None:
                out, err = proc.communicate()
                raise RuntimeError(f"nimbus-diretorio falhou: {out}\n{err}")
            time.sleep(0.2)
        else:
            proc.terminate()
            raise TimeoutError("nimbus-diretorio não subiu a tempo em :8765")
    try:
        yield url
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def _config_integ(tmp_path: Path, mcp_url: str) -> Config:
    base = carregar_config()
    return Config(
        google_api_key=base.google_api_key,
        gemini_model=base.gemini_model,
        nimbus_sistemas_url=base.nimbus_sistemas_url,
        nimbus_diretorio_mcp_url=mcp_url,
        nimbus_http_read_timeout_s=base.nimbus_http_read_timeout_s,
        nimbus_retry_deadline_s=base.nimbus_retry_deadline_s,
        api_host=base.api_host,
        api_port=base.api_port,
        esteira_db_path=tmp_path / "esteira_integ.db",
        adk_session_db_path=tmp_path / "adk_integ.db",
    )


@pytest.mark.asyncio
async def test_integracao_mcp_admissao_completa_e_loop_rh(
    servidor_mcp: str, tmp_path: Path
) -> None:
    cfg = _config_integ(tmp_path, servidor_mcp)
    tamanho_log_antes = LOG_MCP.stat().st_size if LOG_MCP.exists() else 0

    # 1) Admissao completa: Carla Mendes
    async def extrator_carla(
        mensagens_rh: list[str], *, pedido_id: str | None = None, config: Config | None = None
    ) -> ExtracaoPedido:
        return ExtracaoPedido(
            tipo="admissao",
            pessoa="Carla Mendes",
            time="Risco",
            cargo="Engenheiro de Software",
            nivel="pleno",
        )

    res_carla = await iniciar_intake_pedido(
        "Admissão da Carla Mendes para o time de Risco, engenheiro de software pleno.",
        pedido_id="ped-integ-carla",
        config=cfg,
        extrator=extrator_carla,
    )
    assert res_carla.completo
    assert res_carla.envelope.pendencia is None
    assert res_carla.envelope.pedido == {
        "tipo": "admissao",
        "pessoa": "Carla Mendes",
        "time": "risco",
        "cargo": "engenheiro-de-software",
        "nivel": "pleno",
    }

    # 2) Loop RH Rodrigo Salles: sem time -> "Juridico" -> "Dados"
    async def extrator_rodrigo(
        mensagens_rh: list[str], *, pedido_id: str | None = None, config: Config | None = None
    ) -> ExtracaoPedido:
        junto = " ".join(mensagens_rh).lower()
        time_val = None
        if "jurídico" in junto or "juridico" in junto:
            time_val = "Jurídico"
        if "dados" in junto:
            time_val = "Dados"
        return ExtracaoPedido(
            tipo="admissao",
            pessoa="Rodrigo Salles",
            time=time_val,
            cargo="Analista de Produto",
            nivel="pleno",
        )

    r1 = await iniciar_intake_pedido(
        "Admissão do Rodrigo Salles, cargo analista de produto pleno.",
        pedido_id="ped-integ-rodrigo",
        config=cfg,
        extrator=extrator_rodrigo,
    )
    assert not r1.completo and r1.envelope.pendencia is not None

    r2 = await continuar_clarificacao_rh(
        "ped-integ-rodrigo",
        r1.envelope.pendencia.id,
        "É do time Jurídico",
        config=cfg,
        extrator=extrator_rodrigo,
    )
    assert not r2.completo and r2.envelope.pendencia is not None

    r3 = await continuar_clarificacao_rh(
        "ped-integ-rodrigo",
        r2.envelope.pendencia.id,
        "É do time de Dados",
        config=cfg,
        extrator=extrator_rodrigo,
    )
    assert r3.completo
    assert r3.envelope.pendencia is None
    assert r3.envelope.pedido == {
        "tipo": "admissao",
        "pessoa": "Rodrigo Salles",
        "time": "dados",
        "cargo": "analista-de-produto",
        "nivel": "pleno",
    }

    assert LOG_MCP.exists()
    novas_linhas = LOG_MCP.read_text(encoding="utf-8")[tamanho_log_antes:]
    assert "consultar_time" in novas_linhas
    assert "listar_cargos" in novas_linhas

    trilha = listar_trilha(cfg.esteira_db_path, "ped-integ-rodrigo") or []
    assert any(item.etapa == "mcp_validacao_codigo" for item in trilha)


@pytest.mark.asyncio
async def test_integracao_mcp_desligamento_usa_gerar_email_e_concorrencia(
    servidor_mcp: str, tmp_path: Path
) -> None:
    cfg = _config_integ(tmp_path, servidor_mcp)

    async def extrator_marcos(
        mensagens_rh: list[str], *, pedido_id: str | None = None, config: Config | None = None
    ) -> ExtracaoPedido:
        return ExtracaoPedido(tipo="desligamento", pessoa="Marcos Vieira")

    res = await iniciar_intake_pedido(
        "Desligamento do Marcos Vieira.",
        pedido_id="ped-integ-desl",
        config=cfg,
        extrator=extrator_marcos,
    )
    assert res.completo
    assert res.validacao is not None
    assert res.validacao.email == gerar_email("Marcos Vieira")
    assert res.validacao.email == "marcos.vieira@nimbus.dev"

    # Colaborador inexistente abre dado_faltante sem erro
    async def extrator_inexistente(
        mensagens_rh: list[str], *, pedido_id: str | None = None, config: Config | None = None
    ) -> ExtracaoPedido:
        return ExtracaoPedido(tipo="desligamento", pessoa="Pessoa Inexistente Teste")

    res_inv = await iniciar_intake_pedido(
        "Desligar Pessoa Inexistente Teste.",
        pedido_id="ped-integ-desl-inv",
        config=cfg,
        extrator=extrator_inexistente,
    )
    assert not res_inv.completo
    assert res_inv.envelope.pendencia is not None
    assert res_inv.envelope.pendencia.tipo == "dado_faltante"

    # Consultas concorrentes na mesma trilha sem database is locked
    diretorio = ClienteDiretorioMCP(cfg)
    await asyncio.gather(
        diretorio.consultar_time("plataforma", pedido_id="ped-integ-desl"),
        diretorio.listar_cargos(pedido_id="ped-integ-desl"),
        diretorio.consultar_colaborador("marcos.vieira@nimbus.dev", pedido_id="ped-integ-desl"),
    )
    trilha = listar_trilha(cfg.esteira_db_path, "ped-integ-desl") or []
    assert sum(1 for item in trilha if item.etapa == "mcp_validacao_codigo") >= 4


def _chave_api_real_configurada() -> bool:
    cfg = carregar_config(RAIZ / ".env")
    chave = cfg.google_api_key or os.environ.get("GOOGLE_API_KEY", "")
    return bool(chave and "sua_chave" not in chave and "<" not in chave)


@pytest.mark.skipif(
    not _chave_api_real_configurada(),
    reason="GOOGLE_API_KEY real não configurada em .env para o gate Gemini ao vivo",
)
@pytest.mark.asyncio
async def test_gate_precoce_adk_output_schema_mcp_real(servidor_mcp: str) -> None:
    cfg = carregar_config(RAIZ / ".env")
    extracao, latencia = await verificar_compatibilidade_modelo(config=cfg)
    assert extracao.tipo == "admissao"
    assert extracao.pessoa and "carla" in extracao.pessoa.lower()
    assert extracao.time == "risco"
    assert extracao.nivel == "pleno"
    assert latencia > 0
