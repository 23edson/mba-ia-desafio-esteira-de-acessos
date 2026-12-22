"""Cliente MCP do diretório Nimbus e grounding determinístico de entrada (`R01`)."""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from google.adk.tools.mcp_tool import McpToolset, StreamableHTTPConnectionParams
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, Field

from esteira.config import Config, carregar_config
from esteira.db import registrar_trilha
from esteira.modelos import PedidoEstruturado
from esteira.politica import gerar_email

_RE_HONORIFICO_PONTO = re.compile(
    r"(?<![a-záéíóúâêôãõç])(?:sr|sra|Sr|Sra|SR|SRA)\.\s+(?=[A-ZÁÉÍÓÚÂÊÔÃÕÇ][a-záéíóúâêôãõç]+)"
)
_RE_HONORIFICO_TITULO = re.compile(
    r"(?<![a-záéíóúâêôãõç])(?:Sr|Sra)\s+(?=[A-ZÁÉÍÓÚÂÊÔÃÕÇ][a-záéíóúâêôãõç]+)"
)
_RE_MARCADOR_NIVEL_EXPLICITO = re.compile(r"\bn[ií]vel\s+(?:sr|sra)\.?\b", re.IGNORECASE)
_RE_TOKENS_NIVEL = re.compile(r"\b(junior|jr|pleno|plena|pl|senior|sr)\b")

_MAPA_NIVEIS: dict[str, str] = {
    "junior": "junior",
    "jr": "junior",
    "pleno": "pleno",
    "plena": "pleno",
    "pl": "pleno",
    "senior": "senior",
    "sr": "senior",
}


class ValidacaoDiretorio(BaseModel):
    """Resultado da validação determinística contra o diretório MCP."""

    valido: bool
    pedido: PedidoEstruturado
    email: str | None = None
    gestor: dict[str, Any] | str | None = None
    faltantes: list[str] = Field(default_factory=list)
    invalidos: list[str] = Field(default_factory=list)
    mensagem_rh: str | None = None


def _normalizar_texto(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto.strip().casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def _normalizar_slug(texto: str) -> str:
    return re.sub(r"[\s_]+", "-", _normalizar_texto(texto))


def extrair_nivel_explicito_texto(mensagens: Sequence[str]) -> str | None:
    """Extrai menção explícita de nível em palavra inteira, ignorando honorífico `Sr.`/`Sra.`."""
    ultimo_nivel: str | None = None
    for mensagem in mensagens:
        if not mensagem or not mensagem.strip():
            continue
        # Preserva ocorrencia explicita como "nivel Sr." antes de remover honorificos.
        limpa = _RE_MARCADOR_NIVEL_EXPLICITO.sub(" nivel senior ", mensagem)
        limpa = _RE_HONORIFICO_PONTO.sub(" ", limpa)
        limpa = _RE_HONORIFICO_TITULO.sub(" ", limpa)
        normalizada = _normalizar_texto(limpa)
        matches = _RE_TOKENS_NIVEL.findall(normalizada)
        if matches:
            ultimo_nivel = _MAPA_NIVEIS[matches[-1]]
    return ultimo_nivel


def criar_diretorio_mcp_toolset(
    config: Config | None = None, *, url: str | None = None
) -> McpToolset:
    """Cria `McpToolset` somente leitura conectado ao `nimbus-diretorio` via Streamable HTTP."""
    cfg = config or carregar_config()
    endpoint = url or cfg.nimbus_diretorio_mcp_url
    return McpToolset(
        connection_params=StreamableHTTPConnectionParams(url=endpoint),
    )


def _decodificar_resultado_mcp(resultado: Any) -> dict[str, Any]:
    estruturado = getattr(resultado, "structuredContent", None)
    if isinstance(estruturado, dict):
        return estruturado
    for bloco in getattr(resultado, "content", None) or []:
        texto = getattr(bloco, "text", None)
        if isinstance(texto, str) and texto.strip():
            try:
                dados = json.loads(texto)
                if isinstance(dados, dict):
                    return dados
            except json.JSONDecodeError:
                continue
    return {}


def _resolver_item_catalogo(valor: str, catalogo: Sequence[Any]) -> str | None:
    alvo_texto = _normalizar_texto(valor)
    alvo_slug = _normalizar_slug(valor)
    for item in catalogo:
        if isinstance(item, str):
            if _normalizar_texto(item) == alvo_texto or _normalizar_slug(item) == alvo_slug:
                return item
        elif isinstance(item, dict):
            candidatos = [str(item.get("id", "")), str(item.get("nome", ""))]
            if any(
                _normalizar_texto(c) == alvo_texto or _normalizar_slug(c) == alvo_slug
                for c in candidatos
                if c
            ):
                return str(item.get("id") or item.get("nome"))
    return None


def _montar_mensagem_rh(
    faltantes: list[str],
    invalidos: list[str],
    *,
    valores_invalidos: dict[str, str],
) -> str:
    partes: list[str] = []
    if invalidos:
        detalhes = ", ".join(
            f"{campo} '{valores_invalidos[campo]}'" if campo in valores_invalidos else campo
            for campo in invalidos
        )
        partes.append(f"Não encontrei no diretório da Nimbus: {detalhes}.")
    if faltantes:
        partes.append(f"Informe os seguintes dados obrigatórios: {', '.join(faltantes)}.")
    return " ".join(partes) or "Preciso de mais informações para concluir o pedido."


class ClienteDiretorioMCP:
    """Cliente MCP direto em código para validação autoritativa e trilha `mcp_validacao_codigo`."""

    def __init__(
        self,
        config: Config | None = None,
        *,
        mcp_url: str | None = None,
        db_path: Path | str | None = None,
    ) -> None:
        cfg = config or carregar_config()
        self.mcp_url = mcp_url or cfg.nimbus_diretorio_mcp_url
        self.db_path = Path(db_path) if db_path is not None else cfg.esteira_db_path

    async def _chamar(
        self,
        ferramenta: str,
        argumentos: dict[str, Any],
        *,
        pedido_id: str | None = None,
    ) -> dict[str, Any]:
        async with (
            streamable_http_client(self.mcp_url) as (read_stream, write_stream, _),
            ClientSession(read_stream, write_stream) as session,
        ):
            await session.initialize()
            resultado = await session.call_tool(ferramenta, argumentos)
        dados = _decodificar_resultado_mcp(resultado)
        if pedido_id is not None:
            detalhe: dict[str, Any] = {
                "ferramenta": ferramenta,
                "argumentos": argumentos,
            }
            if "encontrado" in dados:
                detalhe["encontrado"] = bool(dados["encontrado"])
            registrar_trilha(self.db_path, pedido_id, "mcp_validacao_codigo", detalhe)
        return dados

    async def listar_times(self, *, pedido_id: str | None = None) -> list[dict[str, Any]]:
        dados = await self._chamar("listar_times", {}, pedido_id=pedido_id)
        return list(dados.get("times", []))

    async def consultar_time(
        self, nome_ou_id: str, *, pedido_id: str | None = None
    ) -> dict[str, Any]:
        return await self._chamar(
            "consultar_time", {"nome_ou_id": nome_ou_id}, pedido_id=pedido_id
        )

    async def listar_cargos(self, *, pedido_id: str | None = None) -> dict[str, Any]:
        return await self._chamar("listar_cargos", {}, pedido_id=pedido_id)

    async def consultar_colaborador(
        self, nome_ou_email: str, *, pedido_id: str | None = None
    ) -> dict[str, Any]:
        return await self._chamar(
            "consultar_colaborador", {"nome_ou_email": nome_ou_email}, pedido_id=pedido_id
        )

    async def validar_extracao(
        self,
        *,
        tipo: str | None,
        pessoa: str | None,
        time: str | None,
        cargo: str | None,
        nivel: str | None,
        mensagens_rh: Sequence[str],
        pedido_id: str | None = None,
    ) -> ValidacaoDiretorio:
        """Valida campos extraídos via MCP + grounding textual explícito de `nivel` (`R01`)."""
        faltantes: list[str] = []
        invalidos: list[str] = []
        valores_invalidos: dict[str, str] = {}

        tipo_norm = _normalizar_texto(tipo) if tipo else None
        if tipo_norm not in ("admissao", "desligamento"):
            if tipo:
                invalidos.append("tipo")
                valores_invalidos["tipo"] = tipo
            else:
                faltantes.append("tipo")
            return ValidacaoDiretorio(
                valido=False,
                pedido=PedidoEstruturado(pessoa=pessoa),
                faltantes=faltantes,
                invalidos=invalidos,
                mensagem_rh=_montar_mensagem_rh(
                    faltantes, invalidos, valores_invalidos=valores_invalidos
                ),
            )

        pessoa_limpa = pessoa.strip() if pessoa and pessoa.strip() else None
        if tipo_norm == "desligamento":
            if not pessoa_limpa:
                faltantes.append("pessoa")
                return ValidacaoDiretorio(
                    valido=False,
                    pedido=PedidoEstruturado(tipo="desligamento"),
                    faltantes=faltantes,
                    mensagem_rh=_montar_mensagem_rh(
                        faltantes, invalidos, valores_invalidos=valores_invalidos
                    ),
                )
            try:
                email_derivado = gerar_email(pessoa_limpa)
            except ValueError:
                email_derivado = None

            colab = await self.consultar_colaborador(
                email_derivado or pessoa_limpa, pedido_id=pedido_id
            )
            if not colab.get("encontrado") and email_derivado is not None:
                colab = await self.consultar_colaborador(pessoa_limpa, pedido_id=pedido_id)

            if not colab.get("encontrado"):
                invalidos.append("pessoa")
                valores_invalidos["pessoa"] = pessoa_limpa
                return ValidacaoDiretorio(
                    valido=False,
                    pedido=PedidoEstruturado(tipo="desligamento", pessoa=pessoa_limpa),
                    invalidos=invalidos,
                    mensagem_rh=_montar_mensagem_rh(
                        faltantes, invalidos, valores_invalidos=valores_invalidos
                    ),
                )

            nome_canonico = str(colab.get("nome") or pessoa_limpa)
            email_final = email_derivado or str(colab.get("email") or "")
            return ValidacaoDiretorio(
                valido=True,
                pedido=PedidoEstruturado(
                    tipo="desligamento",
                    pessoa=nome_canonico,
                    time=colab.get("time"),
                    cargo=colab.get("cargo"),
                    nivel=colab.get("nivel"),
                ),
                email=email_final,
            )

        # Fluxo de admissao
        if not pessoa_limpa:
            faltantes.append("pessoa")
        else:
            try:
                gerar_email(pessoa_limpa)
            except ValueError:
                invalidos.append("pessoa")
                valores_invalidos["pessoa"] = pessoa_limpa

        time_canonico: str | None = None
        gestor: dict[str, Any] | str | None = None
        if not time or not time.strip():
            faltantes.append("time")
        else:
            res_time = await self.consultar_time(time.strip(), pedido_id=pedido_id)
            if res_time.get("encontrado"):
                time_canonico = str(res_time.get("id") or res_time.get("nome"))
                gestor = res_time.get("gestor")
            else:
                invalidos.append("time")
                valores_invalidos["time"] = time.strip()

        catalogo_cargos = await self.listar_cargos(pedido_id=pedido_id)
        cargos_disponiveis = catalogo_cargos.get("cargos", [])
        niveis_disponiveis = catalogo_cargos.get("niveis", [])

        cargo_canonico: str | None = None
        if not cargo or not cargo.strip():
            faltantes.append("cargo")
        else:
            cargo_canonico = _resolver_item_catalogo(cargo.strip(), cargos_disponiveis)
            if cargo_canonico is None:
                invalidos.append("cargo")
                valores_invalidos["cargo"] = cargo.strip()

        nivel_explicitado = extrair_nivel_explicito_texto(mensagens_rh)
        nivel_canonico: str | None = None
        if nivel_explicitado is None:
            # Exige evidencia textual explicita mesmo que o modelo tenha sugerido um nivel.
            faltantes.append("nivel")
        else:
            nivel_canonico = _resolver_item_catalogo(nivel_explicitado, niveis_disponiveis)
            if nivel_canonico is None:
                invalidos.append("nivel")
                valores_invalidos["nivel"] = nivel_explicitado

        valido = not faltantes and not invalidos
        email_admissao = (
            gerar_email(pessoa_limpa) if valido and pessoa_limpa is not None else None
        )
        return ValidacaoDiretorio(
            valido=valido,
            pedido=PedidoEstruturado(
                tipo="admissao",
                pessoa=pessoa_limpa,
                time=time_canonico,
                cargo=cargo_canonico,
                nivel=nivel_canonico,
            ),
            email=email_admissao,
            gestor=gestor,
            faltantes=faltantes,
            invalidos=invalidos,
            mensagem_rh=None
            if valido
            else _montar_mensagem_rh(
                faltantes, invalidos, valores_invalidos=valores_invalidos
            ),
        )
