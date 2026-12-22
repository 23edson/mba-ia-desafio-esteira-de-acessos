"""Configuração centralizada da Esteira de Acessos."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Config:
    """Parâmetros de execução da API, integrações Nimbus, LLM e bancos SQLite."""

    google_api_key: str
    gemini_model: str
    nimbus_sistemas_url: str
    nimbus_diretorio_mcp_url: str
    nimbus_http_read_timeout_s: float
    nimbus_retry_deadline_s: float
    api_host: str
    api_port: int
    esteira_db_path: Path
    adk_session_db_path: Path


def carregar_config(dotenv_path: str | Path | None = None) -> Config:
    """Carrega variáveis de `.env` (sem sobrescrever o ambiente) e retorna `Config`."""
    load_dotenv(dotenv_path=dotenv_path, override=False)
    return Config(
        google_api_key=os.environ.get("GOOGLE_API_KEY", ""),
        gemini_model=os.environ.get("GEMINI_MODEL") or "gemini-3.8-flash",
        nimbus_sistemas_url=os.environ.get(
            "NIMBUS_SISTEMAS_URL", "http://localhost:8100"
        ).rstrip("/"),
        nimbus_diretorio_mcp_url=os.environ.get(
            "NIMBUS_DIRETORIO_MCP_URL", "http://localhost:8765/mcp"
        ),
        nimbus_http_read_timeout_s=float(
            os.environ.get("NIMBUS_HTTP_READ_TIMEOUT_S", "120")
        ),
        nimbus_retry_deadline_s=float(
            os.environ.get("NIMBUS_RETRY_DEADLINE_S", "180")
        ),
        api_host=os.environ.get("API_HOST", "127.0.0.1"),
        api_port=int(os.environ.get("API_PORT", "8000")),
        esteira_db_path=Path(os.environ.get("ESTEIRA_DB_PATH", "var/esteira.db")),
        adk_session_db_path=Path(
            os.environ.get("ADK_SESSION_DB_PATH", "var/adk_sessions.db")
        ),
    )
