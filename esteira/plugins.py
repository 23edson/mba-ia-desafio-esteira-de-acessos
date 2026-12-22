"""Plugins ADK de resiliência de modelo e captura de auditoria (`R01`, `R08`, `ADR-004`)."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any

from google.adk.agents.base_agent import BaseAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from esteira.config import carregar_config
from esteira.db import registrar_trilha

logger = logging.getLogger(__name__)

_PEDIDO_ATUAL: ContextVar[str | None] = ContextVar("esteira_pedido_atual", default=None)

_NUDGE_RESPOSTA_VAZIA = types.Content(
    role="user",
    parts=[
        types.Part(
            text=(
                "Sua resposta anterior veio vazia ou malformada. "
                "Retorne apenas o JSON estruturado válido conforme o schema."
            )
        )
    ],
)

_RE_CODIGO_HTTP = re.compile(r"\b(400|401|403|404|422|429|500|502|503|504)\b")
_RE_RETRY_DELAY = re.compile(
    r"(?:retryDelay['\"]?\s*[:=]\s*['\"]?|retry[-_ ]?after['\"]?\s*[:=]\s*['\"]?|retry in\s+)(\d+(?:\.\d+)?)\s*s?",
    re.IGNORECASE,
)
_MARCADORES_COTA_DIARIA = (
    "perday",
    "per_day",
    "per day",
    "daily",
    "requestsperday",
    "generaterequestsperday",
    "cota diaria",
)


class ModeloIndisponivelError(RuntimeError):
    """Falha permanente do modelo Gemini ou esgotamento de retentativas."""


def definir_pedido_atual(pedido_id: str | None) -> Token[str | None]:
    """Associa o `pedido_id` pré-gerado ao contexto assíncrono atual."""
    return _PEDIDO_ATUAL.set(pedido_id)


def resetar_pedido_atual(token: Token[str | None]) -> None:
    """Restaura o `pedido_id` anterior do `ContextVar`."""
    _PEDIDO_ATUAL.reset(token)


def obter_pedido_atual() -> str | None:
    """Retorna o `pedido_id` ativo no contexto atual."""
    return _PEDIDO_ATUAL.get()


def _extrair_espera_segundos(texto: str, erro: Exception | None = None) -> float | None:
    if erro is not None:
        retry_after = getattr(erro, "retry_after", None)
        if isinstance(retry_after, (int, float)) and retry_after > 0:
            return float(retry_after)
    match = _RE_RETRY_DELAY.search(texto)
    if match:
        return float(match.group(1))
    return None


def _classificar_erro_modelo(erro: Exception) -> tuple[bool, int | None, float | None, str]:
    texto = str(erro)
    texto_lower = texto.lower()
    codigo_bruto = getattr(erro, "code", None) or getattr(erro, "status_code", None)
    codigo: int | None = int(codigo_bruto) if isinstance(codigo_bruto, int) else None
    if codigo is None:
        match_cod = _RE_CODIGO_HTTP.search(texto)
        if match_cod:
            codigo = int(match_cod.group(1))

    if codigo == 429 or "resource_exhausted" in texto_lower or "quota" in texto_lower:
        if any(marcador in texto_lower for marcador in _MARCADORES_COTA_DIARIA):
            return False, 429, None, "cota_diaria_esgotada"
        espera = _extrair_espera_segundos(texto, erro)
        return True, 429, espera if espera is not None else 1.0, "rate_limit_minuto"

    if codigo in (400, 401, 403, 404, 422):
        return False, codigo, None, f"http_{codigo}"

    if codigo in (500, 502, 503, 504) or isinstance(
        erro, (TimeoutError, ConnectionError, OSError)
    ):
        return True, codigo, 0.5, f"transitorio_{codigo or type(erro).__name__}"

    if any(t in texto_lower for t in ("timeout", "temporarily unavailable", "connection")):
        return True, codigo, 0.5, f"transitorio_{type(erro).__name__}"

    return False, codigo, None, type(erro).__name__


def _eh_resposta_vazia_ou_malformada(llm_response: LlmResponse) -> bool:
    if getattr(llm_response, "partial", False):
        return False
    code = getattr(llm_response.error_code, "name", llm_response.error_code)
    if code == "MALFORMED_RESPONSE":
        return True
    if llm_response.error_code:
        return False
    if llm_response.content and llm_response.content.parts:
        for part in llm_response.content.parts:
            if getattr(part, "thought", False):
                continue
            if (
                (part.text and part.text.strip())
                or part.function_call
                or part.function_response
                or part.inline_data
                or part.executable_code
                or part.code_execution_result
            ):
                return False
    return True


def _obter_modelo_canonico(callback_context: CallbackContext) -> Any:
    inv_ctx = getattr(callback_context, "_invocation_context", None)
    agent = getattr(inv_ctx, "agent", None)
    modelo = getattr(agent, "canonical_model", None)
    if modelo is not None:
        return modelo
    return getattr(callback_context, "model", None)


class ModelRetryPlugin(BasePlugin):
    """Plugin ADK com teto de 2 retentativas, espera em 429 RPM e parada em cota diária."""

    def __init__(
        self,
        *,
        db_path: Path | str | None = None,
        max_retries: int = 2,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        name: str = "model_retry_plugin",
    ) -> None:
        super().__init__(name=name)
        cfg = carregar_config()
        self.db_path = Path(db_path) if db_path is not None else cfg.esteira_db_path
        self.max_retries = max_retries
        self.sleep_fn = sleep_fn
        self._pending_requests: dict[str, LlmRequest] = {}

    def _registrar_trilha(self, etapa: str, detalhe: dict[str, Any]) -> None:
        pedido_id = obter_pedido_atual()
        if pedido_id is not None:
            registrar_trilha(self.db_path, pedido_id, etapa, detalhe)

    async def before_model_callback(
        self, *, callback_context: CallbackContext, llm_request: LlmRequest
    ) -> LlmResponse | None:
        self._pending_requests[callback_context.invocation_id] = llm_request
        return None

    async def after_model_callback(
        self, *, callback_context: CallbackContext, llm_response: LlmResponse
    ) -> LlmResponse | None:
        llm_request = self._pending_requests.pop(callback_context.invocation_id, None)
        if llm_request is None:
            return None

        if llm_response.error_code and getattr(
            llm_response.error_code, "name", llm_response.error_code
        ) != "MALFORMED_RESPONSE":
            erro_sim = RuntimeError(
                f"{llm_response.error_code}: {llm_response.error_message or ''}"
            )
            retentavel, codigo, espera, motivo = _classificar_erro_modelo(erro_sim)
            if not retentavel:
                self._registrar_trilha(
                    "modelo_erro",
                    {
                        "codigo": codigo or str(llm_response.error_code),
                        "mensagem": llm_response.error_message or motivo,
                        "retentavel": False,
                    },
                )
                return None
            return await self._tentar_recuperar(
                callback_context,
                llm_request,
                motivo_inicial=motivo,
                espera_inicial=espera or 0.0,
                com_nudge=False,
            )

        if not _eh_resposta_vazia_ou_malformada(llm_response):
            return None

        code = getattr(llm_response.error_code, "name", llm_response.error_code)
        resposta = await self._tentar_recuperar(
            callback_context,
            llm_request,
            motivo_inicial=str(code or "resposta_vazia_pos_tool"),
            espera_inicial=0.0,
            com_nudge=True,
        )
        if resposta is None:
            raise ModeloIndisponivelError(
                "Modelo devolveu resposta vazia ou malformada após esgotar retentativas."
            )
        return resposta

    async def on_model_error_callback(
        self, *, callback_context: CallbackContext, llm_request: LlmRequest, error: Exception
    ) -> LlmResponse | None:
        self._pending_requests.pop(callback_context.invocation_id, None)
        retentavel, codigo, espera, motivo = _classificar_erro_modelo(error)
        if not retentavel:
            self._registrar_trilha(
                "modelo_erro",
                {
                    "codigo": codigo,
                    "mensagem": str(error),
                    "retentavel": False,
                },
            )
            return None

        return await self._tentar_recuperar(
            callback_context,
            llm_request,
            motivo_inicial=motivo,
            espera_inicial=espera or 0.0,
            com_nudge=False,
        )

    async def _tentar_recuperar(
        self,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
        *,
        motivo_inicial: str,
        espera_inicial: float,
        com_nudge: bool,
    ) -> LlmResponse | None:
        modelo = _obter_modelo_canonico(callback_context)
        if modelo is None:
            self._registrar_trilha(
                "modelo_erro",
                {
                    "codigo": None,
                    "mensagem": "Modelo canônico indisponível para retentativa.",
                    "retentavel": False,
                },
            )
            return None

        motivo = motivo_inicial
        espera = espera_inicial
        usar_nudge = com_nudge

        for tentativa in range(1, self.max_retries + 1):
            logger.warning("Retry de modelo %d/%d (%s)", tentativa, self.max_retries, motivo)
            self._registrar_trilha(
                "modelo_retry",
                {"tentativa": tentativa, "motivo": motivo, "espera_s": espera},
            )
            if espera > 0:
                await self.sleep_fn(espera)

            requisicao = llm_request.model_copy(deep=True)
            if usar_nudge:
                requisicao.contents = list(requisicao.contents or []) + [_NUDGE_RESPOSTA_VAZIA]

            try:
                resposta_final: LlmResponse | None = None
                async for resp in modelo.generate_content_async(requisicao, stream=False):
                    resposta_final = resp
            except Exception as exc:  # noqa: BLE001 - fronteira de retry para qualquer falha do SDK/transporte
                retentavel, codigo, nova_espera, novo_motivo = _classificar_erro_modelo(exc)
                if not retentavel or tentativa == self.max_retries:
                    self._registrar_trilha(
                        "modelo_erro",
                        {
                            "codigo": codigo,
                            "mensagem": str(exc),
                            "retentavel": retentavel,
                            "tentativas": tentativa,
                        },
                    )
                    return None
                motivo = novo_motivo
                espera = nova_espera or 0.0
                usar_nudge = False
                continue

            if resposta_final is not None and not _eh_resposta_vazia_ou_malformada(resposta_final):
                if resposta_final.error_code:
                    erro_sim = RuntimeError(
                        f"{resposta_final.error_code}: {resposta_final.error_message or ''}"
                    )
                    retentavel, codigo, nova_espera, novo_motivo = _classificar_erro_modelo(
                        erro_sim
                    )
                    if not retentavel or tentativa == self.max_retries:
                        self._registrar_trilha(
                            "modelo_erro",
                            {
                                "codigo": codigo or str(resposta_final.error_code),
                                "mensagem": resposta_final.error_message or novo_motivo,
                                "retentavel": retentavel,
                                "tentativas": tentativa,
                            },
                        )
                        return None
                    motivo = novo_motivo
                    espera = nova_espera or 0.0
                    usar_nudge = False
                    continue
                return resposta_final

            motivo = "resposta_vazia_pos_tool"
            espera = 0.0
            usar_nudge = True

        self._registrar_trilha(
            "modelo_erro",
            {
                "codigo": None,
                "mensagem": "Esgotadas as retentativas de resposta vazia/malformada.",
                "retentavel": True,
                "tentativas": self.max_retries,
            },
        )
        return None

    async def after_agent_callback(
        self, *, agent: BaseAgent, callback_context: CallbackContext
    ) -> types.Content | None:
        self._pending_requests.pop(callback_context.invocation_id, None)
        return None


class AuditPlugin(BasePlugin):
    """Plugin ADK mínimo (`F02`) registrando chamadas MCP do agente (`mcp_tool_agente`)."""

    def __init__(
        self, *, db_path: Path | str | None = None, name: str = "audit_plugin"
    ) -> None:
        super().__init__(name=name)
        cfg = carregar_config()
        self.db_path = Path(db_path) if db_path is not None else cfg.esteira_db_path

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        pedido_id = obter_pedido_atual()
        if pedido_id is not None:
            registrar_trilha(
                self.db_path,
                pedido_id,
                "mcp_tool_agente",
                {
                    "ferramenta": getattr(tool, "name", str(tool)),
                    "argumentos": tool_args,
                    "sucesso": True,
                },
            )
        return None

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        error: Exception,
    ) -> dict[str, Any] | None:
        pedido_id = obter_pedido_atual()
        if pedido_id is not None:
            registrar_trilha(
                self.db_path,
                pedido_id,
                "mcp_tool_agente",
                {
                    "ferramenta": getattr(tool, "name", str(tool)),
                    "argumentos": tool_args,
                    "sucesso": False,
                    "erro": str(error),
                },
            )
        return None
