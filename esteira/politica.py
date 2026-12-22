"""Motor determinístico de e-mail corporativo e política de acessos da Nimbus."""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

CAMINHO_POLITICA_PADRAO = Path(__file__).resolve().parent.parent / "dados" / "politica.json"


class AcessosNaoSensiveis(BaseModel):
    """Acessos provisionáveis imediatamente sem aprovação humana."""

    model_config = ConfigDict(frozen=True)

    email: bool = False
    times_github: list[str] = Field(default_factory=list)
    canais: list[str] = Field(default_factory=list)
    papeis_nuvem: list[str] = Field(default_factory=list)


class AcessosSensiveis(BaseModel):
    """Acessos sensíveis que exigem aprovação do gestor do time."""

    model_config = ConfigDict(frozen=True)

    times_github: list[str] = Field(default_factory=list)
    papeis_nuvem: list[str] = Field(default_factory=list)
    descricoes: list[str] = Field(default_factory=list)


class PlanoAcessos(BaseModel):
    """Plano determinístico completo separado em não sensíveis e sensíveis."""

    model_config = ConfigDict(frozen=True)

    nao_sensiveis: AcessosNaoSensiveis
    sensiveis: AcessosSensiveis


class UniversoRevogacao(BaseModel):
    """União de todos os recursos da política para varredura completa no desligamento."""

    model_config = ConfigDict(frozen=True)

    times_github: list[str] = Field(default_factory=list)
    canais: list[str] = Field(default_factory=list)
    papeis_nuvem: list[str] = Field(default_factory=list)


def _normalizar_token(token: str) -> str:
    sem_acentos = "".join(
        ch for ch in unicodedata.normalize("NFKD", token) if not unicodedata.combining(ch)
    )
    return re.sub(r"[^a-z0-9-]", "", sem_acentos.lower())


def gerar_email(nome_completo: str) -> str:
    """Gera `<primeiro>.<ultimo>@nimbus.dev` em minúsculas ASCII sem acentos (`R02`)."""
    tokens = [
        normalizado
        for bruto in nome_completo.strip().split()
        if (normalizado := _normalizar_token(bruto))
    ]
    if len(tokens) < 2:
        raise ValueError("nome_completo deve conter pelo menos primeiro nome e sobrenome")
    return f"{tokens[0]}.{tokens[-1]}@nimbus.dev"


def carregar_politica(politica_path: str | Path | None = None) -> dict[str, Any]:
    """Carrega o JSON estático de política de acessos (`dados/politica.json`)."""
    caminho = Path(politica_path) if politica_path is not None else CAMINHO_POLITICA_PADRAO
    with caminho.open(encoding="utf-8") as arquivo:
        return json.load(arquivo)


def _sem_repetir(itens: list[str]) -> list[str]:
    return list(dict.fromkeys(itens))


def calcular_plano_acessos(
    time: str,
    nivel: str,
    *,
    politica: dict[str, Any] | None = None,
    politica_path: str | Path | None = None,
) -> PlanoAcessos:
    """Calcula deterministicamente acessos não sensíveis e sensíveis (`G1`, `R03`)."""
    dados = politica if politica is not None else carregar_politica(politica_path)
    por_time = dados.get("por_time", {})
    por_nivel = dados.get("por_nivel", {})
    if time not in por_time:
        raise ValueError(f"time desconhecido na política: {time!r}")
    if nivel not in por_nivel:
        raise ValueError(f"nivel desconhecido na política: {nivel!r}")

    camadas = (dados.get("todos", {}), por_time[time], por_nivel[nivel])
    email = any(bool(camada.get("email", False)) for camada in camadas)
    todos_times = _sem_repetir([t for camada in camadas for t in camada.get("times_github", [])])
    todos_canais = _sem_repetir([c for camada in camadas for c in camada.get("canais", [])])
    todos_papeis = _sem_repetir([p for camada in camadas for p in camada.get("papeis_nuvem", [])])

    bloco_sensiveis = dados.get("sensiveis", {})
    sensiveis_github_set = set(bloco_sensiveis.get("times_github", []))
    sensiveis_nuvem_set = set(bloco_sensiveis.get("papeis_nuvem", []))

    ns_github = [t for t in todos_times if t not in sensiveis_github_set]
    s_github = [t for t in todos_times if t in sensiveis_github_set]
    ns_nuvem = [p for p in todos_papeis if p not in sensiveis_nuvem_set]
    s_nuvem = [p for p in todos_papeis if p in sensiveis_nuvem_set]

    descricoes = [f"github: {t}" for t in s_github] + [f"nuvem: {p}" for p in s_nuvem]
    return PlanoAcessos(
        nao_sensiveis=AcessosNaoSensiveis(
            email=email,
            times_github=ns_github,
            canais=todos_canais,
            papeis_nuvem=ns_nuvem,
        ),
        sensiveis=AcessosSensiveis(
            times_github=s_github,
            papeis_nuvem=s_nuvem,
            descricoes=descricoes,
        ),
    )


def listar_universo_revogacao(
    *,
    politica: dict[str, Any] | None = None,
    politica_path: str | Path | None = None,
) -> UniversoRevogacao:
    """Retorna a união de todos os blocos da política para varredura de desligamento (`G5`)."""
    dados = politica if politica is not None else carregar_politica(politica_path)
    camadas: list[dict[str, Any]] = [
        dados.get("todos", {}),
        *dados.get("por_time", {}).values(),
        *dados.get("por_nivel", {}).values(),
        dados.get("sensiveis", {}),
    ]
    return UniversoRevogacao(
        times_github=_sem_repetir(
            [t for camada in camadas for t in camada.get("times_github", [])]
        ),
        canais=_sem_repetir([c for camada in camadas for c in camada.get("canais", [])]),
        papeis_nuvem=_sem_repetir(
            [p for camada in camadas for p in camada.get("papeis_nuvem", [])]
        ),
    )
