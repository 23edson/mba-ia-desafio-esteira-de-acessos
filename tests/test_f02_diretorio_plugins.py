"""Testes unitários de grounding textual, plugins ADK e máquina de intake (`F02`)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from esteira.agente import (
    ExtracaoPedido,
    ModeloIndisponivelError,
    continuar_clarificacao_rh,
    iniciar_intake_pedido,
)
from esteira.config import Config
from esteira.db import (
    consumir_pendencia,
    criar_pedido,
    init_db,
    listar_mensagens_rh,
    listar_trilha,
    obter_pedido,
)
from esteira.diretorio import ClienteDiretorioMCP, extrair_nivel_explicito_texto
from esteira.plugins import (
    AuditPlugin,
    ModelRetryPlugin,
    definir_pedido_atual,
    resetar_pedido_atual,
)


class _DiretorioFake(ClienteDiretorioMCP):
    """Stub determinístico em memória (sem ler `dados/diretorio.json`)."""

    async def consultar_time(
        self, nome_ou_id: str, *, pedido_id: str | None = None
    ) -> dict[str, Any]:
        norm = nome_ou_id.strip().lower()
        if norm in ("dados", "time de dados"):
            return {
                "encontrado": True,
                "id": "dados",
                "nome": "Dados",
                "gestor": {"nome": "Camila Rocha", "email": "camila.rocha@nimbus.dev"},
            }
        if norm == "risco":
            return {
                "encontrado": True,
                "id": "risco",
                "nome": "Risco",
                "gestor": {"nome": "Helena Dias", "email": "helena.dias@nimbus.dev"},
            }
        return {"encontrado": False}

    async def listar_cargos(self, *, pedido_id: str | None = None) -> dict[str, Any]:
        return {
            "cargos": ["engenheiro-de-software", "analista-de-produto"],
            "niveis": ["junior", "pleno", "senior"],
        }

    async def consultar_colaborador(
        self, nome_ou_email: str, *, pedido_id: str | None = None
    ) -> dict[str, Any]:
        if "marcos" in nome_ou_email.lower():
            return {
                "encontrado": True,
                "nome": "Marcos Vieira",
                "email": "marcos.vieira@nimbus.dev",
            }
        return {"encontrado": False}


def _config_teste(tmp_path: Path) -> Config:
    return Config(
        google_api_key="",
        gemini_model="gemini-3.8-flash",
        nimbus_sistemas_url="http://localhost:8100",
        nimbus_diretorio_mcp_url="http://localhost:8765/mcp",
        nimbus_http_read_timeout_s=120.0,
        nimbus_retry_deadline_s=180.0,
        api_host="127.0.0.1",
        api_port=8000,
        esteira_db_path=tmp_path / "esteira.db",
        adk_session_db_path=tmp_path / "adk.db",
    )


def _fake_callback_context(modelo: Any, invocation_id: str = "inv-1") -> Any:
    return SimpleNamespace(
        invocation_id=invocation_id,
        _invocation_context=SimpleNamespace(agent=SimpleNamespace(canonical_model=modelo)),
    )


def test_grounding_nivel_aceita_variacoes_e_ignora_sr_honorifico() -> None:
    assert extrair_nivel_explicito_texto(["Contratação engenheiro sr"]) == "senior"
    assert extrair_nivel_explicito_texto(["cargo sênior no time plataforma"]) == "senior"
    assert extrair_nivel_explicito_texto(["dev jr para pagamentos"]) == "junior"
    assert extrair_nivel_explicito_texto(["analista plena para dados"]) == "pleno"
    assert extrair_nivel_explicito_texto(["Admissão de Marcos, nível Sr."]) == "senior"
    assert (
        extrair_nivel_explicito_texto(["Admissão do Sr. Rodrigo Salles, nível Júnior"])
        == "junior"
    )
    assert (
        extrair_nivel_explicito_texto(
            ["Admissão do Sr. Rodrigo Salles para Dados, cargo analista de produto"]
        )
        is None
    )
    assert (
        extrair_nivel_explicito_texto(["Contratação do Sr Tiago Prado para Dados"]) is None
    )
    assert extrair_nivel_explicito_texto(["Contratação do sr. Rodrigo Salles"]) is None


@pytest.mark.asyncio
async def test_validar_extracao_rejeita_nivel_alucinado_em_sr_honorifico(
    tmp_path: Path,
) -> None:
    cfg = _config_teste(tmp_path)
    diretorio = _DiretorioFake(cfg)
    validacao = await diretorio.validar_extracao(
        tipo="admissao",
        pessoa="Rodrigo Salles",
        time="dados",
        cargo="analista-de-produto",
        nivel="senior",
        mensagens_rh=["Admissão do Sr. Rodrigo Salles para Dados, analista de produto"],
    )
    assert not validacao.valido
    assert "nivel" in validacao.faltantes
    assert validacao.pedido.nivel is None


class _FakeModel:
    def __init__(self, resultados: list[LlmResponse | Exception]) -> None:
        self._resultados = list(resultados)
        self.chamadas = 0

    async def generate_content_async(self, request: LlmRequest, stream: bool = False):
        self.chamadas += 1
        item = self._resultados.pop(0)
        if isinstance(item, Exception):
            raise item
        yield item


def _resp_vazia() -> LlmResponse:
    return LlmResponse(content=types.Content(role="model", parts=[types.Part(text="")]))


def _resp_ok(texto: str = '{"tipo": "admissao"}') -> LlmResponse:
    return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=texto)]))


@pytest.mark.asyncio
async def test_model_retry_plugin_limites_e_cotas(tmp_path: Path) -> None:
    db = tmp_path / "esteira.db"
    init_db(db)
    criar_pedido(db, "ped-retry", "teste")

    esperas: list[float] = []

    async def fake_sleep(seg: float) -> None:
        esperas.append(seg)

    token = definir_pedido_atual("ped-retry")
    try:
        # 1) Resposta vazia pos-tool: max 2 retentativas (3 chamadas no total contando inicial)
        modelo_vazio = _FakeModel([_resp_vazia(), _resp_ok()])
        plugin = ModelRetryPlugin(db_path=db, max_retries=2, sleep_fn=fake_sleep)
        req = LlmRequest(contents=[types.Content(role="user", parts=[types.Part(text="oi")])])
        ctx = _fake_callback_context(modelo_vazio, "inv-empty-ok")

        await plugin.before_model_callback(callback_context=ctx, llm_request=req)
        out = await plugin.after_model_callback(callback_context=ctx, llm_response=_resp_vazia())
        assert out is not None
        assert modelo_vazio.chamadas == 2  # + 1 inicial = 3 total

        # Esgotamento de resposta vazia
        modelo_sempre_vazio = _FakeModel([_resp_vazia(), _resp_vazia(), _resp_vazia()])
        ctx_fail = _fake_callback_context(modelo_sempre_vazio, "inv-empty-fail")
        await plugin.before_model_callback(callback_context=ctx_fail, llm_request=req)
        with pytest.raises(ModeloIndisponivelError):
            await plugin.after_model_callback(
                callback_context=ctx_fail, llm_response=_resp_vazia()
            )
        assert modelo_sempre_vazio.chamadas == 2

        # 2) 429 por minuto aguarda retryDelay e respeita teto de 2 retentativas
        err_rpm = RuntimeError("429 RESOURCE_EXHAUSTED: Please retry in 6.5s (retryDelay: '6.5s')")
        modelo_rpm = _FakeModel([err_rpm, _resp_ok()])
        ctx_rpm = _fake_callback_context(modelo_rpm, "inv-rpm")
        await plugin.before_model_callback(callback_context=ctx_rpm, llm_request=req)
        out_rpm = await plugin.on_model_error_callback(
            callback_context=ctx_rpm, llm_request=req, error=err_rpm
        )
        assert out_rpm is not None
        assert esperas == [6.5, 6.5]
        assert modelo_rpm.chamadas == 2

        # 3) 429 cota diaria e 400 tem ZERO retentativas
        esperas.clear()
        modelo_bloqueado = _FakeModel([_resp_ok()])
        for erro in (
            RuntimeError("429 GenerateRequestsPerDayPerProjectPerModel quota exceeded"),
            RuntimeError("400 INVALID_ARGUMENT: bad schema"),
        ):
            ctx_no_retry = _fake_callback_context(modelo_bloqueado, "inv-no-retry")
            await plugin.before_model_callback(callback_context=ctx_no_retry, llm_request=req)
            res = await plugin.on_model_error_callback(
                callback_context=ctx_no_retry, llm_request=req, error=erro
            )
            assert res is None
        assert modelo_bloqueado.chamadas == 0
        assert esperas == []
    finally:
        resetar_pedido_atual(token)

    trilha = listar_trilha(db, "ped-retry") or []
    etapas = [item.etapa for item in trilha]
    assert "modelo_retry" in etapas
    assert etapas.count("modelo_erro") >= 3


@pytest.mark.asyncio
async def test_audit_plugin_pedido_id_contextvar_sem_duplicar(tmp_path: Path) -> None:
    db = tmp_path / "esteira.db"
    init_db(db)
    criar_pedido(db, "ped-audit", "teste")
    plugin = AuditPlugin(db_path=db)

    tool = SimpleNamespace(name="consultar_time")
    token = definir_pedido_atual("ped-audit")
    try:
        await plugin.after_tool_callback(
            tool=tool,
            tool_args={"nome_ou_id": "Dados"},
            tool_context=SimpleNamespace(),
            result={"encontrado": True},
        )
        await plugin.on_tool_error_callback(
            tool=tool,
            tool_args={"nome_ou_id": "X"},
            tool_context=SimpleNamespace(),
            error=RuntimeError("falha mcp"),
        )
    finally:
        resetar_pedido_atual(token)

    trilha = listar_trilha(db, "ped-audit") or []
    assert [t.etapa for t in trilha] == ["mcp_tool_agente", "mcp_tool_agente"]
    assert trilha[0].detalhe["ferramenta"] == "consultar_time"
    assert trilha[0].detalhe["sucesso"] is True
    assert trilha[1].detalhe["sucesso"] is False


@pytest.mark.asyncio
async def test_intake_alucinacao_nivel_e_falhas_terminais(tmp_path: Path) -> None:
    cfg = _config_teste(tmp_path)
    diretorio = _DiretorioFake(cfg)

    async def extrator_alucina_nivel(
        mensagens_rh: Any, *, pedido_id: str | None = None, config: Config | None = None
    ) -> ExtracaoPedido:
        return ExtracaoPedido(
            tipo="admissao",
            pessoa="Ana Lima",
            time="dados",
            cargo="analista-de-produto",
            nivel="pleno",
        )

    res_incompleto = await iniciar_intake_pedido(
        "Contratação da Ana Lima para Dados, cargo analista de produto",
        pedido_id="ped-alucina",
        config=cfg,
        extrator=extrator_alucina_nivel,
        diretorio=diretorio,
    )
    assert not res_incompleto.completo
    assert res_incompleto.envelope.situacao == "aguardando_resposta"
    assert res_incompleto.envelope.pendencia is not None
    assert res_incompleto.envelope.pendencia.tipo == "dado_faltante"

    # Falha definitiva na abertura grava situacao='falhou'
    async def extrator_falha(
        mensagens_rh: Any, *, pedido_id: str | None = None, config: Config | None = None
    ) -> ExtracaoPedido:
        raise ModeloIndisponivelError("cota diaria esgotada")

    res_falhou = await iniciar_intake_pedido(
        "Admissão de alguém",
        pedido_id="ped-falha-abertura",
        config=cfg,
        extrator=extrator_falha,
        diretorio=diretorio,
    )
    assert not res_falhou.completo
    assert res_falhou.envelope.situacao == "falhou"
    assert res_falhou.envelope.pendencia is None
    assert any(
        item.etapa == "pedido_falhou"
        for item in (listar_trilha(cfg.esteira_db_path, "ped-falha-abertura") or [])
    )

    # Falha definitiva em resposta dado_faltante reabre pendencia e lanca ModeloIndisponivelError
    pend_id = res_incompleto.envelope.pendencia.id
    with pytest.raises(ModeloIndisponivelError):
        await continuar_clarificacao_rh(
            "ped-alucina",
            pend_id,
            "nível pleno",
            config=cfg,
            extrator=extrator_falha,
            diretorio=diretorio,
        )

    env_reaberto = obter_pedido(cfg.esteira_db_path, "ped-alucina")
    assert env_reaberto is not None
    assert env_reaberto.situacao == "aguardando_resposta"
    assert env_reaberto.pendencia is not None
    assert env_reaberto.pendencia.id == pend_id
    assert any(
        item.etapa == "pendencia_reaberta"
        for item in (listar_trilha(cfg.esteira_db_path, "ped-alucina") or [])
    )

    # Verifica listar_mensagens_rh preservando historico apos consumo valido
    consumir_pendencia(cfg.esteira_db_path, "ped-alucina", pend_id, {"texto": "nível pleno"})
    historico = listar_mensagens_rh(cfg.esteira_db_path, "ped-alucina")
    assert len(historico) == 2
    assert "nível pleno" in historico[-1]


@pytest.mark.asyncio
async def test_loop_dado_faltante_invalido_para_valido_em_memoria(tmp_path: Path) -> None:
    cfg = _config_teste(tmp_path)
    diretorio = _DiretorioFake(cfg)

    async def extrator_rodrigo(
        mensagens_rh: list[str], *, pedido_id: str | None = None, config: Config | None = None
    ) -> ExtracaoPedido:
        junto = " ".join(mensagens_rh).lower()
        time_extraido = None
        if "jurídico" in junto or "juridico" in junto:
            time_extraido = "Jurídico"
        if "dados" in junto:
            time_extraido = "dados"
        return ExtracaoPedido(
            tipo="admissao",
            pessoa="Rodrigo Salles",
            time=time_extraido,
            cargo="analista-de-produto",
            nivel="pleno",
        )

    r1 = await iniciar_intake_pedido(
        "Contratação do Rodrigo Salles, cargo analista de produto pleno",
        pedido_id="ped-rodrigo-unit",
        config=cfg,
        extrator=extrator_rodrigo,
        diretorio=diretorio,
    )
    assert not r1.completo
    assert r1.envelope.pendencia is not None

    r2 = await continuar_clarificacao_rh(
        "ped-rodrigo-unit",
        r1.envelope.pendencia.id,
        "É do time Jurídico",
        config=cfg,
        extrator=extrator_rodrigo,
        diretorio=diretorio,
    )
    assert not r2.completo
    assert r2.envelope.pendencia is not None
    assert r2.envelope.pendencia.id != r1.envelope.pendencia.id

    r3 = await continuar_clarificacao_rh(
        "ped-rodrigo-unit",
        r2.envelope.pendencia.id,
        "É do time de Dados",
        config=cfg,
        extrator=extrator_rodrigo,
        diretorio=diretorio,
    )
    assert r3.completo
    assert r3.envelope.pendencia is None
    assert r3.envelope.pedido is not None
    assert r3.envelope.pedido["time"] == "dados"
    assert r3.envelope.pedido["cargo"] == "analista-de-produto"
    assert r3.envelope.pedido["nivel"] == "pleno"
    assert len(listar_mensagens_rh(cfg.esteira_db_path, "ped-rodrigo-unit")) == 3
    await asyncio.sleep(0)
