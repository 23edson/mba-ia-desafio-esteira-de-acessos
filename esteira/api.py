"""API HTTP FastAPI da Esteira de Acessos da Nimbus (`R08`, `ADR-003`)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from esteira.agente import continuar_clarificacao_rh, iniciar_intake_pedido
from esteira.aprovacao import processar_resposta_aprovacao
from esteira.config import carregar_config
from esteira.db import (
    PedidoNaoEncontradoError,
    PendenciaConflitoError,
    RespostaInvalidaError,
    init_db,
    listar_trilha,
    obter_pedido,
    obter_pendencia_para_resposta,
)
from esteira.modelos import (
    CriarPedidoRequest,
    ItemTrilha,
    PedidoEnvelope,
    RespostaAprovacao,
    RespostaDadoFaltante,
    RespostaRequestEnvelope,
)
from esteira.plugins import ModeloIndisponivelError
from esteira.workflow import executar_workflow_pedido


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    cfg = carregar_config()
    init_db(cfg.esteira_db_path)
    cfg.adk_session_db_path.parent.mkdir(parents=True, exist_ok=True)
    yield


app = FastAPI(
    title="Esteira de Acessos da Nimbus",
    description="API de admissão e desligamento automatizados da Nimbus.",
    lifespan=lifespan,
)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/pedidos", status_code=201, response_model=PedidoEnvelope)
async def criar_novo_pedido(body: CriarPedidoRequest) -> PedidoEnvelope:
    cfg = carregar_config()
    extrator = getattr(app.state, "extrator", None)
    diretorio = getattr(app.state, "diretorio", None)
    client_factory = getattr(app.state, "client_factory", None)

    res = await iniciar_intake_pedido(
        body.texto,
        config=cfg,
        extrator=extrator,
        diretorio=diretorio,
    )
    if not res.completo or res.validacao is None:
        return res.envelope

    return await executar_workflow_pedido(
        res.envelope.pedido_id,
        res.validacao,
        config=cfg,
        client_factory=client_factory,
    )


@app.post("/pedidos/{pedido_id}/respostas", response_model=PedidoEnvelope)
async def responder_pendencia(
    pedido_id: str, body: RespostaRequestEnvelope
) -> PedidoEnvelope | JSONResponse:
    cfg = carregar_config()
    init_db(cfg.esteira_db_path)

    try:
        tipo_pendencia = obter_pendencia_para_resposta(
            cfg.esteira_db_path, pedido_id, body.pendencia_id
        )
    except PedidoNaoEncontradoError:
        return JSONResponse(status_code=404, content={"erro": "pedido não encontrado"})
    except PendenciaConflitoError:
        return JSONResponse(
            status_code=409, content={"erro": "pendência não encontrada ou já respondida"}
        )

    if tipo_pendencia == "aprovacao":
        try:
            resp_aprov = RespostaAprovacao.model_validate(body.resposta)
        except ValidationError as exc:
            return JSONResponse(
                status_code=422,
                content={"erro": "resposta inválida para aprovação", "detalhe": str(exc)},
            )
        try:
            return await processar_resposta_aprovacao(
                pedido_id,
                body.pendencia_id,
                resp_aprov.aprovado,
                config=cfg,
            )
        except PendenciaConflitoError:
            return JSONResponse(
                status_code=409, content={"erro": "pendência não encontrada ou já respondida"}
            )

    try:
        resp_rh = RespostaDadoFaltante.model_validate(body.resposta)
    except ValidationError as exc:
        return JSONResponse(
            status_code=422,
            content={"erro": "resposta inválida para dado_faltante", "detalhe": str(exc)},
        )

    extrator = getattr(app.state, "extrator", None)
    diretorio = getattr(app.state, "diretorio", None)
    client_factory = getattr(app.state, "client_factory", None)

    try:
        res = await continuar_clarificacao_rh(
            pedido_id,
            body.pendencia_id,
            resp_rh.texto,
            config=cfg,
            extrator=extrator,
            diretorio=diretorio,
        )
    except ModeloIndisponivelError as exc:
        return JSONResponse(status_code=503, content={"erro": str(exc)})
    except PendenciaConflitoError:
        return JSONResponse(
            status_code=409, content={"erro": "pendência não encontrada ou já respondida"}
        )
    except RespostaInvalidaError as exc:
        return JSONResponse(status_code=422, content={"erro": str(exc)})

    if not res.completo or res.validacao is None:
        return res.envelope

    return await executar_workflow_pedido(
        pedido_id,
        res.validacao,
        config=cfg,
        client_factory=client_factory,
    )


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
