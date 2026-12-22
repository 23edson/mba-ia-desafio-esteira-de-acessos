"""Testes unitários de persistência SQLite, configuração e protocolo de pendências (F00)."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from esteira.config import carregar_config
from esteira.db import (
    PedidoNaoEncontradoError,
    PendenciaConflitoError,
    RespostaInvalidaError,
    abrir_pendencia,
    consumir_pendencia,
    criar_pedido,
    init_db,
    listar_trilha,
    marcar_pedido_falhou,
    obter_pedido,
    reabrir_pendencia,
    registrar_trilha,
)


def test_init_db_configura_wal_busy_timeout_e_indice(tmp_path: Path) -> None:
    db_path = tmp_path / "nested" / "esteira.db"
    init_db(db_path)
    assert db_path.exists()

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA busy_timeout = 5000;")
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        timeout = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
        tabelas = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        indices = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
    finally:
        conn.close()

    assert mode.lower() == "wal"
    assert timeout == 5000
    assert {"pedidos", "pendencias", "trilha"}.issubset(tabelas)
    assert "ux_pendencias_aberta_por_pedido" in indices


def test_indice_unico_parcial_impede_segunda_pendencia_aberta(tmp_path: Path) -> None:
    db_path = tmp_path / "esteira.db"
    init_db(db_path)
    criar_pedido(db_path, "ped-1", "Admissão Tiago")
    abrir_pendencia(db_path, "ped-1", "pend-1", "aprovacao", "Aprovar sensíveis")

    with pytest.raises(sqlite3.IntegrityError):
        abrir_pendencia(db_path, "ped-1", "pend-2", "dado_faltante", "Qual o time?")

    consumir_pendencia(db_path, "ped-1", "pend-1", {"aprovado": True})
    abrir_pendencia(db_path, "ped-1", "pend-3", "dado_faltante", "Outra pergunta")
    envelope = obter_pedido(db_path, "ped-1")
    assert envelope is not None
    assert envelope.pendencia is not None
    assert envelope.pendencia.id == "pend-3"


def test_ordem_consumo_404_409_422_e_concorrencia(tmp_path: Path) -> None:
    db_path = tmp_path / "esteira.db"
    init_db(db_path)

    with pytest.raises(PedidoNaoEncontradoError):
        consumir_pendencia(db_path, "ped-inexistente", "pend-x", {"invalido": 1})

    criar_pedido(db_path, "ped-1", "Admissão Beatriz")
    abrir_pendencia(
        db_path,
        "ped-1",
        "pend-aprov",
        "aprovacao",
        "Aprovar?",
        gestor={"nome": "Sofia Arantes"},
        acessos_sensiveis=["github: infraestrutura"],
    )

    with pytest.raises(PendenciaConflitoError):
        consumir_pendencia(db_path, "ped-1", "pend-errada", {"invalido": 1})

    for invalido in (
        {"texto": "oi"},
        {"aprovado": "false"},
        {"aprovado": "yes"},
        {"aprovado": 1},
        {"aprovado": 0},
        {},
    ):
        with pytest.raises(RespostaInvalidaError):
            consumir_pendencia(db_path, "ped-1", "pend-aprov", invalido)

    still_open = obter_pedido(db_path, "ped-1")
    assert still_open is not None and still_open.pendencia is not None
    assert still_open.pendencia.id == "pend-aprov"

    def tentar() -> str:
        try:
            consumir_pendencia(db_path, "ped-1", "pend-aprov", {"aprovado": True})
            return "ok"
        except PendenciaConflitoError:
            return "409"

    with ThreadPoolExecutor(max_workers=2) as pool:
        resultados = sorted(pool.map(lambda _: tentar(), range(2)))

    assert resultados == ["409", "ok"]

    with pytest.raises(PendenciaConflitoError):
        consumir_pendencia(db_path, "ped-1", "pend-aprov", {"aprovado": False})


def test_politica_pos_consumo_reabertura_e_falhou(tmp_path: Path) -> None:
    db_path = tmp_path / "esteira.db"
    init_db(db_path)

    criar_pedido(db_path, "ped-rh", "Admissão Rodrigo")
    abrir_pendencia(db_path, "ped-rh", "pend-rh", "dado_faltante", "Qual o time?")
    with pytest.raises(RespostaInvalidaError):
        consumir_pendencia(db_path, "ped-rh", "pend-rh", {"texto": "   "})

    tipo, resp = consumir_pendencia(db_path, "ped-rh", "pend-rh", {"texto": "Dados"})
    assert tipo == "dado_faltante"
    assert resp == {"texto": "Dados"}

    reabrir_pendencia(db_path, "ped-rh", "pend-rh")
    env_rh = obter_pedido(db_path, "ped-rh")
    assert env_rh is not None and env_rh.pendencia is not None
    assert env_rh.pendencia.id == "pend-rh"
    assert env_rh.situacao == "aguardando_resposta"

    env_falho = marcar_pedido_falhou(
        db_path, "ped-rh", acessos_criados=["email: rodrigo.salles@nimbus.dev"]
    )
    assert env_falho.situacao == "falhou"
    assert env_falho.pendencia is None
    assert env_falho.acessos.criados == ["email: rodrigo.salles@nimbus.dev"]

    with pytest.raises(PendenciaConflitoError):
        consumir_pendencia(db_path, "ped-rh", "pend-rh", {"texto": "Dados"})


def test_trilha_concorrente_ordena_por_id_asc(tmp_path: Path) -> None:
    db_path = tmp_path / "esteira.db"
    init_db(db_path)
    criar_pedido(db_path, "ped-t", "Admissão Carla")

    def gravar(idx: int) -> int:
        return registrar_trilha(
            db_path,
            "ped-t",
            "chamada_sistema",
            {"idx": idx},
            horario="2026-12-22T20:00:00.000-03:00",
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = list(pool.map(gravar, range(24)))

    assert len(set(ids)) == 24
    trilha = listar_trilha(db_path, "ped-t")
    assert trilha is not None
    assert len(trilha) == 24
    assert [item.detalhe["idx"] for item in trilha] == [
        idx for _, idx in sorted(zip(ids, range(24), strict=True))
    ]


def test_config_respeita_env_sem_sobrescrever(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "API_PORT=9100\nGEMINI_MODEL=gemini-3.5-flash-lite\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("API_PORT", "8004")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    cfg = carregar_config(dotenv_path=env_file)
    assert cfg.api_port == 8004
    assert cfg.gemini_model == "gemini-3.5-flash-lite"
    assert cfg.nimbus_http_read_timeout_s == 120.0
    assert cfg.nimbus_retry_deadline_s == 180.0
