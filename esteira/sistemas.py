"""Clientes HTTP assíncronos idempotentes e auditáveis para os sistemas Nimbus."""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Callable
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any, Literal, Self
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field

from esteira.config import Config, carregar_config
from esteira.db import registrar_trilha

NomeSistema = Literal["email", "github", "chat", "nuvem"]
STATUS_RETENTAVEIS = frozenset({429, 503, 504})


class ResultadoSistema(BaseModel):
    """Resultado estruturado não abortante de uma operação em um sistema."""

    ok: bool
    sistema: NomeSistema
    confirmados: list[str] = Field(default_factory=list)
    erros: list[str] = Field(default_factory=list)


class _FalhaTerminalHTTP(Exception):
    """Erro HTTP ou de prazo interno convertido em ResultadoSistema(ok=False)."""


class _ReadTimeoutAmbiguoError(_FalhaTerminalHTTP):
    """ReadTimeout durante escrita potencialmente aplicada no servidor (ex.: POST Nuvem)."""


def _sem_repetir(itens: list[str]) -> list[str]:
    return list(dict.fromkeys(itens))


def _inferir_efeito(
    sistema: NomeSistema,
    operacao: str,
    status: int,
    corpo_resp: Any,
) -> str:
    if operacao.startswith("listar"):
        return "nenhum"
    if status == 409:
        return "ja_existia"
    if status == 404 and operacao.startswith("remover"):
        return "nao_encontrado"
    if operacao.startswith("remover") and status == 204:
        return "removido"
    if sistema == "github" and operacao == "adicionar_membro" and status == 200:
        if isinstance(corpo_resp, dict) and corpo_resp.get("ja_era_membro"):
            return "ja_existia"
        return "criado"
    if sistema == "chat" and operacao == "adicionar_membro":
        if status == 200:
            return "ja_existia"
        if status == 201:
            return "criado"
    if status in (200, 201):
        return "criado"
    return "nenhum"


class ClienteSistemas:
    """Cliente HTTP único com timeout amplo, retry por operação e auditoria em `trilha`."""

    def __init__(
        self,
        config: Config | None = None,
        *,
        db_path: str | Path | None = None,
        base_url: str | None = None,
        read_timeout_s: float | None = None,
        deadline_s: float | None = None,
        backoff_base_s: float = 0.25,
        backoff_max_s: float = 2.5,
        client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        cfg = config or carregar_config()
        self.base_url = (base_url or cfg.nimbus_sistemas_url).rstrip("/")
        self.read_timeout_s = (
            float(read_timeout_s) if read_timeout_s is not None else cfg.nimbus_http_read_timeout_s
        )
        self.deadline_s = (
            float(deadline_s) if deadline_s is not None else cfg.nimbus_retry_deadline_s
        )
        self.backoff_base_s = backoff_base_s
        self.backoff_max_s = backoff_max_s
        self.db_path: Path | None = Path(db_path) if db_path is not None else cfg.esteira_db_path

        self._owns_client = client is None
        if client is not None:
            self._client = client
        else:
            timeout = httpx.Timeout(
                connect=10.0,
                read=self.read_timeout_s,
                write=10.0,
                pool=10.0,
            )
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=timeout,
                transport=transport,
            )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Fecha o `httpx.AsyncClient` interno quando pertence a esta instância."""
        if self._owns_client:
            await self._client.aclose()

    def _gravar_trilha(
        self,
        pedido_id: str,
        *,
        sistema: NomeSistema,
        operacao: str,
        alvo: str,
        tentativa: int,
        status: int | None,
        efeito: str,
        erro: str | None,
        idempotency_key: str | None = None,
    ) -> None:
        if self.db_path is None:
            return
        detalhe: dict[str, Any] = {
            "sistema": sistema,
            "operacao": operacao,
            "alvo": alvo,
            "tentativa": tentativa,
            "status": status,
            "efeito": efeito,
            "erro": erro,
        }
        if idempotency_key is not None:
            detalhe["idempotency_key"] = idempotency_key
        registrar_trilha(self.db_path, pedido_id, "chamada_sistema", detalhe)

    def _calcular_backoff(self, tentativa: int) -> float:
        exponencial = min(self.backoff_max_s, self.backoff_base_s * (2 ** (tentativa - 1)))
        return min(self.backoff_max_s, exponencial * random.uniform(1.0, 1.25))

    async def _aguardar_ou_estourar(self, prazo_fim: float, tentativa: int, contexto: str) -> None:
        restante = prazo_fim - time.monotonic()
        if restante <= 0:
            raise _FalhaTerminalHTTP(f"deadline esgotado em {contexto}")
        atraso = self._calcular_backoff(tentativa)
        if restante <= atraso:
            await asyncio.sleep(restante)
            raise _FalhaTerminalHTTP(f"deadline esgotado em {contexto}")
        await asyncio.sleep(atraso)

    async def _disparar_uma_tentativa(
        self,
        pedido_id: str,
        *,
        sistema: NomeSistema,
        operacao: str,
        alvo: str,
        metodo: str,
        url: str,
        tentativa: int,
        sucesso_statuses: tuple[int, ...],
        bloquear_retry_read_timeout: bool = False,
        json_body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[bool, Any, str]:
        """Executa exatamente 1 requisição HTTP e grava 1 evento `chamada_sistema`."""
        try:
            resp = await self._client.request(
                metodo,
                url,
                json=json_body,
                params=params,
                headers=headers,
            )
        except httpx.ReadTimeout as exc:
            tipo_erro = "read_timeout_ambiguo" if bloquear_retry_read_timeout else "read_timeout"
            msg = f"{tipo_erro}: {metodo} {url} excedeu {self.read_timeout_s}s ({exc})"
            self._gravar_trilha(
                pedido_id,
                sistema=sistema,
                operacao=operacao,
                alvo=alvo,
                tentativa=tentativa,
                status=None,
                efeito="nenhum",
                erro=msg,
                idempotency_key=idempotency_key,
            )
            if bloquear_retry_read_timeout:
                raise _ReadTimeoutAmbiguoError(msg) from exc
            return False, None, msg
        except httpx.TransportError as exc:
            msg = f"erro_transporte: {type(exc).__name__}: {exc}"
            self._gravar_trilha(
                pedido_id,
                sistema=sistema,
                operacao=operacao,
                alvo=alvo,
                tentativa=tentativa,
                status=None,
                efeito="nenhum",
                erro=msg,
                idempotency_key=idempotency_key,
            )
            return False, None, msg

        corpo_resp: Any = None
        if resp.content:
            try:
                corpo_resp = resp.json()
            except ValueError:
                corpo_resp = resp.text

        if resp.status_code in sucesso_statuses:
            efeito = _inferir_efeito(sistema, operacao, resp.status_code, corpo_resp)
            self._gravar_trilha(
                pedido_id,
                sistema=sistema,
                operacao=operacao,
                alvo=alvo,
                tentativa=tentativa,
                status=resp.status_code,
                efeito=efeito,
                erro=None,
                idempotency_key=idempotency_key,
            )
            return True, corpo_resp, ""

        msg_erro = f"http_{resp.status_code}: {corpo_resp}"
        self._gravar_trilha(
            pedido_id,
            sistema=sistema,
            operacao=operacao,
            alvo=alvo,
            tentativa=tentativa,
            status=resp.status_code,
            efeito="nenhum",
            erro=msg_erro,
            idempotency_key=idempotency_key,
        )
        if resp.status_code in STATUS_RETENTAVEIS:
            return False, corpo_resp, msg_erro
        raise _FalhaTerminalHTTP(msg_erro)

    async def _executar_com_retry(
        self,
        pedido_id: str,
        *,
        sistema: NomeSistema,
        operacao: str,
        alvo: str,
        metodo: str,
        url: str,
        sucesso_statuses: tuple[int, ...],
        prazo_fim: float | None = None,
        json_body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        idempotency_key: str | None = None,
    ) -> Any:
        limite = prazo_fim if prazo_fim is not None else (time.monotonic() + self.deadline_s)
        tentativa = 0
        ultimo_erro = "falha desconhecida"
        while True:
            tentativa += 1
            ok, corpo, erro = await self._disparar_uma_tentativa(
                pedido_id,
                sistema=sistema,
                operacao=operacao,
                alvo=alvo,
                metodo=metodo,
                url=url,
                tentativa=tentativa,
                sucesso_statuses=sucesso_statuses,
                json_body=json_body,
                params=params,
                headers=headers,
                idempotency_key=idempotency_key,
            )
            if ok:
                return corpo
            ultimo_erro = erro
            try:
                await self._aguardar_ou_estourar(limite, tentativa, f"{sistema}:{operacao}:{alvo}")
            except _FalhaTerminalHTTP as exc:
                raise _FalhaTerminalHTTP(f"{exc} ({ultimo_erro})") from exc

    async def provisionar_email(self, pedido_id: str, email: str) -> ResultadoSistema:
        """Cria conta de e-mail tratando `201` e `409` como sucesso idempotente."""
        try:
            await self._executar_com_retry(
                pedido_id,
                sistema="email",
                operacao="criar_conta",
                alvo=email,
                metodo="POST",
                url="/email/contas",
                sucesso_statuses=(201, 409),
                json_body={"email": email},
            )
        except _FalhaTerminalHTTP as exc:
            return ResultadoSistema(ok=False, sistema="email", erros=[str(exc)])
        return ResultadoSistema(ok=True, sistema="email", confirmados=[f"email: {email}"])

    async def revogar_email(self, pedido_id: str, email: str) -> ResultadoSistema:
        """Remove conta de e-mail tratando `204` e `404` como sucesso idempotente."""
        alvo_url = quote(email, safe="@.")
        try:
            await self._executar_com_retry(
                pedido_id,
                sistema="email",
                operacao="remover_conta",
                alvo=email,
                metodo="DELETE",
                url=f"/email/contas/{alvo_url}",
                sucesso_statuses=(204, 404),
            )
        except _FalhaTerminalHTTP as exc:
            return ResultadoSistema(ok=False, sistema="email", erros=[str(exc)])
        return ResultadoSistema(ok=True, sistema="email", confirmados=[f"email: {email}"])

    async def provisionar_github(
        self, pedido_id: str, email: str, times: list[str]
    ) -> ResultadoSistema:
        """Adiciona colaborador em cada time GitHub via `PUT` naturalmente idempotente."""
        confirmados: list[str] = []
        erros: list[str] = []
        email_url = quote(email, safe="@.")
        for nome_time in _sem_repetir(times):
            time_url = quote(nome_time, safe="")
            try:
                await self._executar_com_retry(
                    pedido_id,
                    sistema="github",
                    operacao="adicionar_membro",
                    alvo=f"{nome_time}:{email}",
                    metodo="PUT",
                    url=f"/github/times/{time_url}/membros/{email_url}",
                    sucesso_statuses=(200,),
                )
                confirmados.append(f"github: {nome_time}")
            except _FalhaTerminalHTTP as exc:
                erros.append(str(exc))
        return ResultadoSistema(
            ok=not erros,
            sistema="github",
            confirmados=confirmados,
            erros=erros,
        )

    async def _revogar_por_listagem(
        self,
        pedido_id: str,
        *,
        sistema: NomeSistema,
        itens: list[str],
        email: str,
        sufixo_rota: str,
        contem_email: Any,
    ) -> ResultadoSistema:
        confirmados: list[str] = []
        erros: list[str] = []
        email_url = quote(email, safe="@.")
        for item in _sem_repetir(itens):
            prazo_fim = time.monotonic() + self.deadline_s
            item_url = quote(item, safe="")
            base_rota = f"/{sistema}/{sufixo_rota}/{item_url}/membros"
            try:
                corpo = await self._executar_com_retry(
                    pedido_id,
                    sistema=sistema,
                    operacao="listar_membros",
                    alvo=item,
                    metodo="GET",
                    url=base_rota,
                    sucesso_statuses=(200,),
                    prazo_fim=prazo_fim,
                )
                if contem_email(corpo):
                    await self._executar_com_retry(
                        pedido_id,
                        sistema=sistema,
                        operacao="remover_membro",
                        alvo=f"{item}:{email}",
                        metodo="DELETE",
                        url=f"{base_rota}/{email_url}",
                        sucesso_statuses=(204,),
                        prazo_fim=prazo_fim,
                    )
                    confirmados.append(f"{sistema}: {item}")
            except _FalhaTerminalHTTP as exc:
                erros.append(str(exc))
        return ResultadoSistema(
            ok=not erros,
            sistema=sistema,
            confirmados=confirmados,
            erros=erros,
        )

    async def revogar_github(
        self, pedido_id: str, email: str, times: list[str]
    ) -> ResultadoSistema:
        """Consulta membros de cada time GitHub e remove somente onde o e-mail consta."""
        return await self._revogar_por_listagem(
            pedido_id,
            sistema="github",
            itens=times,
            email=email,
            sufixo_rota="times",
            contem_email=lambda corpo: isinstance(corpo, dict)
            and email in corpo.get("membros", []),
        )

    async def provisionar_chat(
        self, pedido_id: str, email: str, canais: list[str]
    ) -> ResultadoSistema:
        """Adiciona colaborador em cada canal com `Idempotency-Key` determinística."""
        confirmados: list[str] = []
        erros: list[str] = []
        for canal in _sem_repetir(canais):
            canal_url = quote(canal, safe="")
            chave = f"{pedido_id}:chat:{canal}:{email}"
            try:
                await self._executar_com_retry(
                    pedido_id,
                    sistema="chat",
                    operacao="adicionar_membro",
                    alvo=f"{canal}:{email}",
                    metodo="POST",
                    url=f"/chat/canais/{canal_url}/membros",
                    sucesso_statuses=(201, 200),
                    json_body={"email": email},
                    headers={"Idempotency-Key": chave},
                    idempotency_key=chave,
                )
                confirmados.append(f"chat: {canal}")
            except _FalhaTerminalHTTP as exc:
                erros.append(str(exc))
        return ResultadoSistema(
            ok=not erros,
            sistema="chat",
            confirmados=confirmados,
            erros=erros,
        )

    async def revogar_chat(
        self, pedido_id: str, email: str, canais: list[str]
    ) -> ResultadoSistema:
        """Lista membros de cada canal e remove onde o e-mail possui registros."""
        return await self._revogar_por_listagem(
            pedido_id,
            sistema="chat",
            itens=canais,
            email=email,
            sufixo_rota="canais",
            contem_email=lambda corpo: isinstance(corpo, dict)
            and any(
                isinstance(r, dict) and r.get("email") == email
                for r in corpo.get("registros", [])
            ),
        )

    async def _provisionar_um_papel_nuvem(
        self, pedido_id: str, email: str, papel: str
    ) -> None:
        prazo_fim = time.monotonic() + self.deadline_s
        alvo_papel = f"{email}:{papel}"
        tentativa_post = 0
        while True:
            # Sempre lê estado atual antes de tentar POST; falha de GET repete somente o GET.
            corpo_get = await self._executar_com_retry(
                pedido_id,
                sistema="nuvem",
                operacao="listar_atribuicoes",
                alvo=email,
                metodo="GET",
                url="/nuvem/papeis",
                sucesso_statuses=(200,),
                prazo_fim=prazo_fim,
                params={"email": email},
            )
            atribuicoes = corpo_get.get("atribuicoes", []) if isinstance(corpo_get, dict) else []
            if any(
                isinstance(item, dict) and item.get("papel") == papel
                for item in atribuicoes
            ):
                return

            tentativa_post += 1
            ok, _, erro = await self._disparar_uma_tentativa(
                pedido_id,
                sistema="nuvem",
                operacao="atribuir_papel",
                alvo=alvo_papel,
                metodo="POST",
                url="/nuvem/papeis",
                tentativa=tentativa_post,
                sucesso_statuses=(201,),
                bloquear_retry_read_timeout=True,
                json_body={"email": email, "papel": papel},
            )
            if ok:
                return
            try:
                await self._aguardar_ou_estourar(prazo_fim, tentativa_post, f"nuvem:{alvo_papel}")
            except _FalhaTerminalHTTP as exc:
                raise _FalhaTerminalHTTP(f"{exc} ({erro})") from exc

    async def provisionar_nuvem(
        self, pedido_id: str, email: str, papeis: list[str]
    ) -> ResultadoSistema:
        """Atribui papéis na nuvem com `GET` obrigatório prévio e bloqueio pós-`ReadTimeout`."""
        confirmados: list[str] = []
        erros: list[str] = []
        for papel in _sem_repetir(papeis):
            try:
                await self._provisionar_um_papel_nuvem(pedido_id, email, papel)
                confirmados.append(f"nuvem: {papel}")
            except _FalhaTerminalHTTP as exc:
                erros.append(str(exc))
        return ResultadoSistema(
            ok=not erros,
            sistema="nuvem",
            confirmados=confirmados,
            erros=erros,
        )

    async def revogar_nuvem(self, pedido_id: str, email: str) -> ResultadoSistema:
        """Lista atribuições de `email` na nuvem e remove cada `id` com `DELETE 204|404`."""
        confirmados: list[str] = []
        erros: list[str] = []
        try:
            corpo = await self._executar_com_retry(
                pedido_id,
                sistema="nuvem",
                operacao="listar_atribuicoes",
                alvo=email,
                metodo="GET",
                url="/nuvem/papeis",
                sucesso_statuses=(200,),
                params={"email": email},
            )
        except _FalhaTerminalHTTP as exc:
            return ResultadoSistema(ok=False, sistema="nuvem", erros=[str(exc)])

        atribuicoes = corpo.get("atribuicoes", []) if isinstance(corpo, dict) else []
        for item in atribuicoes:
            if not isinstance(item, dict) or item.get("email") != email:
                continue
            id_atribuicao = str(item["id"])
            papel = str(item.get("papel", id_atribuicao))
            id_url = quote(id_atribuicao, safe="")
            try:
                await self._executar_com_retry(
                    pedido_id,
                    sistema="nuvem",
                    operacao="remover_atribuicao",
                    alvo=id_atribuicao,
                    metodo="DELETE",
                    url=f"/nuvem/papeis/{id_url}",
                    sucesso_statuses=(204, 404),
                )
                confirmados.append(f"nuvem: {papel}")
            except _FalhaTerminalHTTP as exc:
                erros.append(str(exc))

        return ResultadoSistema(
            ok=not erros,
            sistema="nuvem",
            confirmados=confirmados,
            erros=erros,
        )


ClienteSistemasFactory = Callable[[Config], ClienteSistemas]
_CLIENTE_FACTORY_VAR: ContextVar[ClienteSistemasFactory | None] = ContextVar(
    "esteira_cliente_sistemas_factory", default=None
)


def definir_cliente_sistemas_factory(
    factory: ClienteSistemasFactory | None,
) -> Token[ClienteSistemasFactory | None]:
    """Permite injetar fábrica de `ClienteSistemas` (ex.: `MockTransport`) no contexto async."""
    return _CLIENTE_FACTORY_VAR.set(factory)


def resetar_cliente_sistemas_factory(token: Token[ClienteSistemasFactory | None]) -> None:
    """Restaura a fábrica de `ClienteSistemas` anterior do `ContextVar`."""
    _CLIENTE_FACTORY_VAR.reset(token)


def config_de_state(state: dict[str, Any], *, fallback: Config | None = None) -> Config:
    """Reconstrói `Config` a partir do dicionário serializado em `ctx.state`."""
    base = fallback or carregar_config()
    raw = state.get("config")
    if not isinstance(raw, dict):
        return base
    return Config(
        google_api_key=base.google_api_key,
        gemini_model=base.gemini_model,
        nimbus_sistemas_url=str(raw.get("nimbus_sistemas_url", base.nimbus_sistemas_url)),
        nimbus_diretorio_mcp_url=base.nimbus_diretorio_mcp_url,
        nimbus_http_read_timeout_s=float(
            raw.get("nimbus_http_read_timeout_s", base.nimbus_http_read_timeout_s)
        ),
        nimbus_retry_deadline_s=float(
            raw.get("nimbus_retry_deadline_s", base.nimbus_retry_deadline_s)
        ),
        api_host=base.api_host,
        api_port=base.api_port,
        esteira_db_path=Path(raw.get("esteira_db_path", base.esteira_db_path)),
        adk_session_db_path=Path(raw.get("adk_session_db_path", base.adk_session_db_path)),
    )


async def executar_provisionamento_sistema(
    state: dict[str, Any],
    sistema: NomeSistema,
    *,
    sensivel: bool = False,
) -> dict[str, Any]:
    """Executa um ramo de provisionamento sem propagar exceções ao grafo `Workflow`."""
    pedido_id = str(state["pedido_id"])
    email = str(state["email"])
    plano = state.get("plano", {})
    bloco = plano.get("sensiveis" if sensivel else "nao_sensiveis", {})
    cfg = config_de_state(state)
    factory = _CLIENTE_FACTORY_VAR.get()

    try:
        async with (factory(cfg) if factory is not None else ClienteSistemas(cfg)) as cli:
            if sistema == "email":
                res = (
                    await cli.provisionar_email(pedido_id, email)
                    if bloco.get("email")
                    else ResultadoSistema(ok=True, sistema="email")
                )
            elif sistema == "github":
                times = list(bloco.get("times_github", []))
                res = (
                    await cli.provisionar_github(pedido_id, email, times)
                    if times
                    else ResultadoSistema(ok=True, sistema="github")
                )
            elif sistema == "chat":
                canais = list(bloco.get("canais", []))
                res = (
                    await cli.provisionar_chat(pedido_id, email, canais)
                    if canais
                    else ResultadoSistema(ok=True, sistema="chat")
                )
            else:
                papeis = list(bloco.get("papeis_nuvem", []))
                res = (
                    await cli.provisionar_nuvem(pedido_id, email, papeis)
                    if papeis
                    else ResultadoSistema(ok=True, sistema="nuvem")
                )
        return {
            "ok": res.ok,
            "sistema": res.sistema,
            "criados": res.confirmados,
            "erros": res.erros,
        }
    except Exception as exc:  # noqa: BLE001 - ramo paralelo jamais aborta irmãos em voo
        return {
            "ok": False,
            "sistema": sistema,
            "criados": [],
            "erros": [str(exc)],
        }
