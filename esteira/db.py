"""Persistência SQLite autoritativa da Esteira de Acessos (`var/esteira.db`)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from esteira.modelos import (
    AcessosPedido,
    ItemTrilha,
    PedidoEnvelope,
    PendenciaPublica,
    RespostaAprovacao,
    RespostaDadoFaltante,
    SituacaoPedido,
    TipoPendencia,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS pedidos (
    id TEXT PRIMARY KEY,
    situacao TEXT NOT NULL CHECK (situacao IN ('aguardando_resposta', 'concluido', 'falhou')),
    tipo TEXT,
    pessoa TEXT,
    email TEXT,
    time TEXT,
    cargo TEXT,
    nivel TEXT,
    acessos_criados_json TEXT NOT NULL DEFAULT '[]',
    acessos_revogados_json TEXT NOT NULL DEFAULT '[]',
    adk_session_id TEXT,
    texto_original TEXT NOT NULL,
    criado_em TEXT NOT NULL,
    atualizado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pendencias (
    id TEXT PRIMARY KEY,
    pedido_id TEXT NOT NULL REFERENCES pedidos(id),
    tipo TEXT NOT NULL CHECK (tipo IN ('dado_faltante', 'aprovacao')),
    status TEXT NOT NULL CHECK (status IN ('aberta', 'respondida', 'cancelada')),
    interrupt_id TEXT,
    mensagem TEXT NOT NULL,
    gestor_json TEXT,
    acessos_sensiveis_json TEXT,
    resposta_json TEXT,
    criado_em TEXT NOT NULL,
    respondido_em TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_pendencias_aberta_por_pedido
    ON pendencias(pedido_id)
    WHERE status = 'aberta';

CREATE TABLE IF NOT EXISTS trilha (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pedido_id TEXT NOT NULL REFERENCES pedidos(id),
    horario TEXT NOT NULL,
    etapa TEXT NOT NULL,
    detalhe_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_trilha_pedido_id
    ON trilha(pedido_id, id);
"""

_UNSET = object()


class PedidoNaoEncontradoError(Exception):
    """Pedido inexistente em `pedidos` (HTTP 404)."""


class PendenciaConflitoError(Exception):
    """Pendência ausente, já respondida, cancelada ou de outro pedido (HTTP 409)."""


class RespostaInvalidaError(Exception):
    """Corpo de resposta incompatível com o tipo da pendência (HTTP 422)."""


def _agora_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


@contextmanager
def _transacao(db_path: str | Path, *, escrita: bool = False) -> Iterator[sqlite3.Connection]:
    caminho = Path(db_path)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(caminho), timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("BEGIN IMMEDIATE;" if escrita else "BEGIN;")
        yield conn
        conn.execute("COMMIT;")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    finally:
        conn.close()


def init_db(db_path: str | Path) -> Path:
    """Inicializa diretórios, WAL, busy_timeout e esquema completo em `db_path`."""
    caminho = Path(db_path)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(caminho), timeout=5.0)
    try:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.executescript(SCHEMA_SQL)
        conn.commit()
    finally:
        conn.close()
    return caminho


def _montar_envelope(
    pedido_row: sqlite3.Row, pendencia_row: sqlite3.Row | None
) -> PedidoEnvelope:
    campos_pedido = {
        k: pedido_row[k]
        for k in ("tipo", "pessoa", "time", "cargo", "nivel")
        if pedido_row[k] is not None
    }
    pendencia = None
    if pendencia_row is not None:
        pendencia = PendenciaPublica(
            id=pendencia_row["id"],
            tipo=pendencia_row["tipo"],
            mensagem=pendencia_row["mensagem"],
            gestor=json.loads(pendencia_row["gestor_json"])
            if pendencia_row["gestor_json"] is not None
            else None,
            acessos_sensiveis=json.loads(pendencia_row["acessos_sensiveis_json"])
            if pendencia_row["acessos_sensiveis_json"] is not None
            else None,
        )
    return PedidoEnvelope(
        pedido_id=pedido_row["id"],
        situacao=pedido_row["situacao"],
        pendencia=pendencia,
        pedido=campos_pedido or None,
        acessos=AcessosPedido(
            criados=json.loads(pedido_row["acessos_criados_json"]),
            revogados=json.loads(pedido_row["acessos_revogados_json"]),
        ),
    )


def criar_pedido(
    db_path: str | Path,
    pedido_id: str,
    texto_original: str,
    *,
    situacao: SituacaoPedido = "aguardando_resposta",
    adk_session_id: str | None = None,
    tipo: str | None = None,
    pessoa: str | None = None,
    email: str | None = None,
    time: str | None = None,
    cargo: str | None = None,
    nivel: str | None = None,
    acessos_criados: list[str] | None = None,
    acessos_revogados: list[str] | None = None,
) -> PedidoEnvelope:
    """Insere um novo pedido e retorna seu envelope de 5 campos."""
    agora = _agora_iso()
    with _transacao(db_path, escrita=True) as conn:
        conn.execute(
            """
            INSERT INTO pedidos (
                id, situacao, tipo, pessoa, email, time, cargo, nivel,
                acessos_criados_json, acessos_revogados_json, adk_session_id,
                texto_original, criado_em, atualizado_em
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pedido_id,
                situacao,
                tipo,
                pessoa,
                email,
                time,
                cargo,
                nivel,
                json.dumps(acessos_criados or [], ensure_ascii=False),
                json.dumps(acessos_revogados or [], ensure_ascii=False),
                adk_session_id,
                texto_original,
                agora,
                agora,
            ),
        )
        row = conn.execute("SELECT * FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
    assert row is not None
    return _montar_envelope(row, None)


def atualizar_pedido(
    db_path: str | Path,
    pedido_id: str,
    *,
    situacao: SituacaoPedido | Any = _UNSET,
    tipo: str | None | Any = _UNSET,
    pessoa: str | None | Any = _UNSET,
    email: str | None | Any = _UNSET,
    time: str | None | Any = _UNSET,
    cargo: str | None | Any = _UNSET,
    nivel: str | None | Any = _UNSET,
    acessos_criados: list[str] | Any = _UNSET,
    acessos_revogados: list[str] | Any = _UNSET,
    adk_session_id: str | None | Any = _UNSET,
) -> PedidoEnvelope:
    """Atualiza campos fornecidos do pedido e retorna o envelope atualizado."""
    pares: list[tuple[str, Any]] = []
    mapa = {
        "situacao": situacao,
        "tipo": tipo,
        "pessoa": pessoa,
        "email": email,
        "time": time,
        "cargo": cargo,
        "nivel": nivel,
        "adk_session_id": adk_session_id,
    }
    for col, val in mapa.items():
        if val is not _UNSET:
            pares.append((col, val))
    if acessos_criados is not _UNSET:
        pares.append(("acessos_criados_json", json.dumps(acessos_criados, ensure_ascii=False)))
    if acessos_revogados is not _UNSET:
        pares.append(("acessos_revogados_json", json.dumps(acessos_revogados, ensure_ascii=False)))
    pares.append(("atualizado_em", _agora_iso()))

    set_clause = ", ".join(f"{col} = ?" for col, _ in pares)
    valores = [val for _, val in pares] + [pedido_id]

    with _transacao(db_path, escrita=True) as conn:
        cur = conn.execute(f"UPDATE pedidos SET {set_clause} WHERE id = ?", valores)
        if cur.rowcount == 0:
            raise PedidoNaoEncontradoError(pedido_id)
        pedido_row = conn.execute("SELECT * FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
        pendencia_row = conn.execute(
            "SELECT * FROM pendencias WHERE pedido_id = ? AND status = 'aberta' LIMIT 1",
            (pedido_id,),
        ).fetchone()
    assert pedido_row is not None
    return _montar_envelope(pedido_row, pendencia_row)


def obter_pedido(db_path: str | Path, pedido_id: str) -> PedidoEnvelope | None:
    """Busca pedido e sua pendência aberta (se houver); retorna `None` se não existir."""
    with _transacao(db_path, escrita=False) as conn:
        pedido_row = conn.execute("SELECT * FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
        if pedido_row is None:
            return None
        pendencia_row = conn.execute(
            "SELECT * FROM pendencias WHERE pedido_id = ? AND status = 'aberta' LIMIT 1",
            (pedido_id,),
        ).fetchone()
    return _montar_envelope(pedido_row, pendencia_row)


def abrir_pendencia(
    db_path: str | Path,
    pedido_id: str,
    pendencia_id: str,
    tipo: TipoPendencia,
    mensagem: str,
    *,
    interrupt_id: str | None = None,
    gestor: dict[str, Any] | str | None = None,
    acessos_sensiveis: list[str] | None = None,
) -> PendenciaPublica:
    """Abre pendência para o pedido (falha via índice único parcial se já houver outra aberta)."""
    agora = _agora_iso()
    with _transacao(db_path, escrita=True) as conn:
        existe = conn.execute("SELECT 1 FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
        if existe is None:
            raise PedidoNaoEncontradoError(pedido_id)
        conn.execute(
            """
            INSERT INTO pendencias (
                id, pedido_id, tipo, status, interrupt_id, mensagem,
                gestor_json, acessos_sensiveis_json, criado_em
            ) VALUES (?, ?, ?, 'aberta', ?, ?, ?, ?, ?)
            """,
            (
                pendencia_id,
                pedido_id,
                tipo,
                interrupt_id,
                mensagem,
                json.dumps(gestor, ensure_ascii=False) if gestor is not None else None,
                json.dumps(acessos_sensiveis, ensure_ascii=False)
                if acessos_sensiveis is not None
                else None,
                agora,
            ),
        )
    return PendenciaPublica(
        id=pendencia_id,
        tipo=tipo,
        mensagem=mensagem,
        gestor=gestor,
        acessos_sensiveis=acessos_sensiveis,
    )


def _validar_resposta_por_tipo(tipo: str, resposta: dict[str, Any]) -> dict[str, Any]:
    try:
        if tipo == "aprovacao":
            return RespostaAprovacao.model_validate(resposta).model_dump()
        if tipo == "dado_faltante":
            return RespostaDadoFaltante.model_validate(resposta).model_dump()
    except ValidationError as exc:
        raise RespostaInvalidaError(str(exc)) from exc
    raise RespostaInvalidaError(f"tipo de pendência desconhecido: {tipo}")


def consumir_pendencia(
    db_path: str | Path,
    pedido_id: str,
    pendencia_id: str,
    resposta: dict[str, Any],
) -> tuple[TipoPendencia, dict[str, Any]]:
    """Executa ordem estrita `404 -> 409 -> 422 -> UPDATE` atômico na pendência."""
    agora = _agora_iso()
    with _transacao(db_path, escrita=True) as conn:
        if conn.execute("SELECT 1 FROM pedidos WHERE id = ?", (pedido_id,)).fetchone() is None:
            raise PedidoNaoEncontradoError(pedido_id)

        pend_row = conn.execute(
            "SELECT tipo, status FROM pendencias WHERE id = ? AND pedido_id = ?",
            (pendencia_id, pedido_id),
        ).fetchone()
        if pend_row is None or pend_row["status"] != "aberta":
            raise PendenciaConflitoError(pendencia_id)

        tipo: TipoPendencia = pend_row["tipo"]
        resposta_validada = _validar_resposta_por_tipo(tipo, resposta)

        cur = conn.execute(
            """
            UPDATE pendencias
               SET status = 'respondida', resposta_json = ?, respondido_em = ?
             WHERE id = ? AND pedido_id = ? AND status = 'aberta'
            """,
            (
                json.dumps(resposta_validada, ensure_ascii=False),
                agora,
                pendencia_id,
                pedido_id,
            ),
        )
        if cur.rowcount == 0:
            raise PendenciaConflitoError(pendencia_id)

    return tipo, resposta_validada


def obter_pendencia_para_resposta(
    db_path: str | Path, pedido_id: str, pendencia_id: str
) -> TipoPendencia:
    """Valida existência do pedido (`404`) e pendência aberta (`409`) retornando seu tipo."""
    with _transacao(db_path, escrita=False) as conn:
        if conn.execute("SELECT 1 FROM pedidos WHERE id = ?", (pedido_id,)).fetchone() is None:
            raise PedidoNaoEncontradoError(pedido_id)
        pend_row = conn.execute(
            "SELECT tipo, status FROM pendencias WHERE id = ? AND pedido_id = ?",
            (pendencia_id, pedido_id),
        ).fetchone()
        if pend_row is None or pend_row["status"] != "aberta":
            raise PendenciaConflitoError(pendencia_id)
        return pend_row["tipo"]


def reabrir_pendencia(db_path: str | Path, pedido_id: str, pendencia_id: str) -> None:
    """Reabre pendência consumida quando chamada pós-consumo de `dado_faltante` falha."""
    with _transacao(db_path, escrita=True) as conn:
        cur = conn.execute(
            """
            UPDATE pendencias
               SET status = 'aberta', resposta_json = NULL, respondido_em = NULL
             WHERE id = ? AND pedido_id = ?
            """,
            (pendencia_id, pedido_id),
        )
        if cur.rowcount == 0:
            raise PendenciaConflitoError(pendencia_id)


def marcar_pedido_falhou(
    db_path: str | Path,
    pedido_id: str,
    *,
    acessos_criados: list[str] | Any = _UNSET,
    acessos_revogados: list[str] | Any = _UNSET,
) -> PedidoEnvelope:
    """Define `situacao='falhou'` e cancela pendência aberta na mesma transação."""
    agora = _agora_iso()
    pares: list[tuple[str, Any]] = [("situacao", "falhou"), ("atualizado_em", agora)]
    if acessos_criados is not _UNSET:
        pares.append(("acessos_criados_json", json.dumps(acessos_criados, ensure_ascii=False)))
    if acessos_revogados is not _UNSET:
        pares.append(("acessos_revogados_json", json.dumps(acessos_revogados, ensure_ascii=False)))

    set_clause = ", ".join(f"{col} = ?" for col, _ in pares)
    valores = [val for _, val in pares] + [pedido_id]

    with _transacao(db_path, escrita=True) as conn:
        cur = conn.execute(f"UPDATE pedidos SET {set_clause} WHERE id = ?", valores)
        if cur.rowcount == 0:
            raise PedidoNaoEncontradoError(pedido_id)
        conn.execute(
            "UPDATE pendencias SET status = 'cancelada' WHERE pedido_id = ? AND status = 'aberta'",
            (pedido_id,),
        )
        pedido_row = conn.execute("SELECT * FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
    assert pedido_row is not None
    return _montar_envelope(pedido_row, None)


def registrar_trilha(
    db_path: str | Path,
    pedido_id: str,
    etapa: str,
    detalhe: Any,
    *,
    horario: str | None = None,
) -> int:
    """Grava evento na trilha em transação curta e retorna o `id` sequencial."""
    ts = horario or _agora_iso()
    payload = json.dumps(detalhe, ensure_ascii=False)
    with _transacao(db_path, escrita=True) as conn:
        cur = conn.execute(
            "INSERT INTO trilha (pedido_id, horario, etapa, detalhe_json) VALUES (?, ?, ?, ?)",
            (pedido_id, ts, etapa, payload),
        )
        assert cur.lastrowid is not None
        return int(cur.lastrowid)


def listar_trilha(db_path: str | Path, pedido_id: str) -> list[ItemTrilha] | None:
    """Lista eventos da trilha em ordem `id ASC`; retorna `None` se `pedido_id` não existir."""
    with _transacao(db_path, escrita=False) as conn:
        if conn.execute("SELECT 1 FROM pedidos WHERE id = ?", (pedido_id,)).fetchone() is None:
            return None
        rows = conn.execute(
            "SELECT horario, etapa, detalhe_json FROM trilha WHERE pedido_id = ? ORDER BY id ASC",
            (pedido_id,),
        ).fetchall()
    return [
        ItemTrilha(
            horario=row["horario"],
            etapa=row["etapa"],
            detalhe=json.loads(row["detalhe_json"]),
        )
        for row in rows
    ]


def listar_mensagens_rh(db_path: str | Path, pedido_id: str) -> list[str]:
    """Reconstrói o histórico cronológico de mensagens do RH para o pedido."""
    with _transacao(db_path, escrita=False) as conn:
        pedido_row = conn.execute(
            "SELECT texto_original FROM pedidos WHERE id = ?", (pedido_id,)
        ).fetchone()
        if pedido_row is None:
            raise PedidoNaoEncontradoError(pedido_id)
        resp_rows = conn.execute(
            """
            SELECT resposta_json
              FROM pendencias
             WHERE pedido_id = ?
               AND tipo = 'dado_faltante'
               AND status = 'respondida'
             ORDER BY respondido_em ASC, rowid ASC
            """,
            (pedido_id,),
        ).fetchall()

    mensagens = [str(pedido_row["texto_original"])]
    for row in resp_rows:
        if not row["resposta_json"]:
            continue
        dados = json.loads(row["resposta_json"])
        texto = dados.get("texto")
        if isinstance(texto, str) and texto.strip():
            mensagens.append(texto)
    return mensagens
