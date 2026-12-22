"""API HTTP FastAPI da Esteira de Acessos da Nimbus (skeleton F00)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from esteira.config import carregar_config
from esteira.db import init_db, listar_trilha, obter_pedido
from esteira.modelos import ItemTrilha, PedidoEnvelope


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    cfg = carregar_config()
    init_db(cfg.esteira_db_path)
    yield


app = FastAPI(
    title="Esteira de Acessos da Nimbus",
    description="API de admissão e desligamento automatizados da Nimbus.",
    lifespan=lifespan,
)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/pedidos/{pedido_id}", response_model=PedidoEnvelope)
async def consultar_pedido(pedido_id: str) -> PedidoEnvelope | JSONResponse:
    cfg = carregar_config()
    envelope = obter_pedido(cfg.esteira_db_path, pedido_id)
    if envelope is None:
        return JSONResponse(status_code=404, content={"erro": "pedido não encontrado"})
    return envelope


@app.get("/pedidos/{pedido_id}/trilha", response_model=list[ItemTrilha])
async def consultar_trilha(pedido_id: str) -> list[ItemTrilha] | JSONResponse:
    cfg = carregar_config()
    itens = listar_trilha(cfg.esteira_db_path, pedido_id)
    if itens is None:
        return JSONResponse(status_code=404, content={"erro": "pedido não encontrado"})
    return itens


def main() -> None:
    cfg = carregar_config()
    uvicorn.run(app, host=cfg.api_host, port=cfg.api_port)


if __name__ == "__main__":
    main()
