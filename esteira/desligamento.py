"""Fronteira e nós de desligamento paralelo (conectados em F03, implementados em F05)."""

from __future__ import annotations

from typing import Any

from google.adk import Context
from google.adk.workflow import node


@node
async def revogar_email(ctx: Context) -> dict[str, Any]:
    """Stub F03 do nó paralelo de revogação de e-mail (implementado em F05)."""
    _ = ctx
    return {"ok": True, "sistema": "email", "revogados": [], "erros": []}


@node
async def revogar_github(ctx: Context) -> dict[str, Any]:
    """Stub F03 do nó paralelo de revogação no GitHub (implementado em F05)."""
    _ = ctx
    return {"ok": True, "sistema": "github", "revogados": [], "erros": []}


@node
async def revogar_chat(ctx: Context) -> dict[str, Any]:
    """Stub F03 do nó paralelo de revogação no chat (implementado em F05)."""
    _ = ctx
    return {"ok": True, "sistema": "chat", "revogados": [], "erros": []}


@node
async def revogar_nuvem(ctx: Context) -> dict[str, Any]:
    """Stub F03 do nó paralelo de revogação na nuvem (implementado em F05)."""
    _ = ctx
    return {"ok": True, "sistema": "nuvem", "revogados": [], "erros": []}
