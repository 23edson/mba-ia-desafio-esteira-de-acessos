"""Modelos Pydantic do domínio e contrato HTTP da Esteira de Acessos."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_serializer

SituacaoPedido = Literal["aguardando_resposta", "concluido", "falhou"]
TipoPedido = Literal["admissao", "desligamento"]
TipoPendencia = Literal["dado_faltante", "aprovacao"]
StatusPendencia = Literal["aberta", "respondida", "cancelada"]


class PedidoEstruturado(BaseModel):
    """Representação estruturada do pedido de admissão ou desligamento."""

    tipo: TipoPedido | None = None
    pessoa: str | None = None
    time: str | None = None
    cargo: str | None = None
    nivel: str | None = None


class PendenciaPublica(BaseModel):
    """Pendência humana exposta no envelope HTTP de pedidos."""

    id: str
    tipo: TipoPendencia
    mensagem: str
    gestor: dict[str, Any] | str | None = None
    acessos_sensiveis: list[str] | None = None

    @model_serializer(mode="plain")
    def _serializar(self) -> dict[str, Any]:
        dados: dict[str, Any] = {
            "id": self.id,
            "tipo": self.tipo,
            "mensagem": self.mensagem,
        }
        if self.gestor is not None:
            dados["gestor"] = self.gestor
        if self.acessos_sensiveis is not None:
            dados["acessos_sensiveis"] = self.acessos_sensiveis
        return dados


class AcessosPedido(BaseModel):
    """Resumo de acessos criados e revogados para o pedido."""

    criados: list[str] = Field(default_factory=list)
    revogados: list[str] = Field(default_factory=list)


class PedidoEnvelope(BaseModel):
    """Contrato padronizado de 5 campos devolvido pelas rotas de pedido."""

    pedido_id: str
    situacao: SituacaoPedido
    pendencia: PendenciaPublica | None = None
    pedido: dict[str, Any] | None = None
    acessos: AcessosPedido = Field(default_factory=AcessosPedido)


class CriarPedidoRequest(BaseModel):
    """Corpo esperado por POST /pedidos."""

    texto: str

    @field_validator("texto")
    @classmethod
    def _exigir_texto_nao_vazio(cls, valor: str) -> str:
        if not valor.strip():
            raise ValueError("texto não pode ser vazio")
        return valor


class RespostaRequestEnvelope(BaseModel):
    """Envelope de entrada em POST /pedidos/{pedido_id}/respostas (validação pós-404/409)."""

    pendencia_id: str = Field(min_length=1)
    resposta: dict[str, Any]


class RespostaDadoFaltante(BaseModel):
    """Validação estrita de resposta para pendência `dado_faltante`."""

    model_config = ConfigDict(extra="forbid")

    texto: str

    @field_validator("texto")
    @classmethod
    def _exigir_texto_nao_vazio(cls, valor: str) -> str:
        if not valor.strip():
            raise ValueError("texto não pode ser vazio")
        return valor


class RespostaAprovacao(BaseModel):
    """Validação estrita (StrictBool) de resposta para pendência `aprovacao`."""

    model_config = ConfigDict(extra="forbid")

    aprovado: StrictBool


class ItemTrilha(BaseModel):
    """Item da trilha de auditoria retornado por GET /pedidos/{pedido_id}/trilha."""

    horario: str
    etapa: str
    detalhe: Any
