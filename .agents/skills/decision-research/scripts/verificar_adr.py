#!/usr/bin/env python3
"""Valida ADRs em docs/decisions/ para o projeto Nimbus — Esteira de Acessos.

Uso (a partir da raiz do repositorio):
    python3 .agents/skills/decision-research/scripts/verificar_adr.py docs/decisions/ADR-001-exemplo.md
    python3 .agents/skills/decision-research/scripts/verificar_adr.py --all

Saida: linhas ERRO, AVISO e OK. Codigo de saida 1 se houver ao menos um ERRO.
Somente biblioteca padrao do Python 3.
"""
from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from pathlib import Path

NOME_ARQUIVO = re.compile(r"^ADR-(\d{3})-[a-z0-9]+(?:-[a-z0-9]+)*\.md$")
CAMINHO_CODIGO = re.compile(
    r"`((?:esteira|nimbus|dados|testes|src|app|scripts|tests)/[^`\s:]+|pyproject\.toml|\.env\.example)"
    r"(?::(\d+)(?:[-\u2013](\d+))?)?`"
)
MARCADORES_PROPOSTO = ("proposto", "proposta", "nao existe", "a criar", "futur")
SECOES_OBRIGATORIAS = [
    "status",
    "contexto",
    "decisao",
    "alternativas consideradas",
    "consequencias",
    "estrategia de prova",
]
STATUS_VALIDOS = ("aceito", "proposto", "substituido")

erros: list[str] = []
avisos: list[str] = []


def erro(arq: str, regra: str, msg: str) -> None:
    erros.append(f"ERRO   [{regra}] {arq}: {msg}")


def aviso(arq: str, regra: str, msg: str) -> None:
    avisos.append(f"AVISO  [{regra}] {arq}: {msg}")


def normaliza(texto: str) -> str:
    sem_acento = unicodedata.normalize("NFD", texto)
    sem_acento = "".join(c for c in sem_acento if unicodedata.category(c) != "Mn")
    return sem_acento.lower().strip()


def separa_secoes(texto: str) -> dict[str, str]:
    secoes: dict[str, str] = {}
    atual = None
    for linha in texto.splitlines():
        if linha.startswith("## "):
            atual = normaliza(linha[3:])
            secoes[atual] = ""
        elif atual is not None:
            secoes[atual] += linha + "\n"
    return secoes


def verifica_adr(caminho: Path) -> None:
    arq = str(caminho)
    if not NOME_ARQUIVO.match(caminho.name):
        erro(arq, "nome", "nome fora do padrao ADR-NNN-titulo-em-kebab-case.md")

    bruto = caminho.read_text(encoding="utf-8")

    if re.search(r"REGRAS \(apague", bruto):
        erro(arq, "template", "bloco de regras do template nao foi removido")
    texto = re.sub(r"<!--.*?-->", "", bruto, flags=re.S)

    if "/home/" in texto or "file:///" in texto:
        erro(arq, "privacidade", "caminho absoluto local (/home/ ou file:///) no documento")

    for marcador in ("[..]", "AAAA-MM-DD", "ADR-NNN", "[nome]", "RXX", "GX"):
        if marcador in texto:
            erro(arq, "template", f"marcador de template nao preenchido: {marcador}")

    secoes = separa_secoes(texto)
    for nome in SECOES_OBRIGATORIAS:
        if nome not in secoes:
            erro(arq, "secoes", f"secao obrigatoria ausente: {nome}")
    for nome in ("questoes em aberto", "referencias"):
        if nome not in secoes:
            aviso(arq, "secoes", f"secao recomendada ausente: {nome}")

    status_linhas = [l.strip() for l in secoes.get("status", "").splitlines() if l.strip()]
    if not status_linhas or not normaliza(status_linhas[0]).startswith(STATUS_VALIDOS):
        valor = status_linhas[0] if status_linhas else "(vazio)"
        erro(arq, "status", f"Status invalido: {valor!r} (use Proposto, Aceito ou Substituido por ADR-NNN)")

    alt = secoes.get("alternativas consideradas", "")
    blocos_alt = re.split(r"^### ", alt, flags=re.M)[1:]
    if len(blocos_alt) < 2:
        erro(arq, "alternativas", f"minimo de 2 alternativas (### ...) exigido; encontradas {len(blocos_alt)}")
    for bloco in blocos_alt:
        titulo = bloco.splitlines()[0]
        if "motivo do descarte" not in normaliza(bloco):
            aviso(arq, "alternativas", f"alternativa sem 'Motivo do descarte': {titulo[:60]}")

    cons = normaliza(secoes.get("consequencias", ""))
    if "positivas" not in cons:
        erro(arq, "consequencias", "faltam consequencias positivas")
    if "negativas" not in cons:
        erro(arq, "consequencias", "faltam consequencias negativas")
    if "trade-off" not in cons:
        erro(arq, "consequencias", "falta a linha 'Trade-off aceito'")

    if not re.search(r"\b(?:R0[1-8]|G[1-5])\b", texto):
        aviso(arq, "brief", "ADR nao cita nenhuma regra R01-R08 ou garantia G1-G5 (ok se for puramente de infra/harness)")

    for n_linha, linha in enumerate(texto.splitlines(), start=1):
        for m2 in CAMINHO_CODIGO.finditer(linha):
            caminho_cod, ini, fim = m2.group(1), m2.group(2), m2.group(3)
            p = Path(caminho_cod)
            if not p.exists():
                marcado = any(mk in normaliza(linha) for mk in MARCADORES_PROPOSTO)
                if marcado:
                    aviso(arq, "caminho", f"linha {n_linha}: {caminho_cod} nao existe (marcado como proposto)")
                else:
                    erro(arq, "caminho", f"linha {n_linha}: {caminho_cod} nao existe no repositorio")
            elif ini and p.is_file():
                total = len(p.read_text(encoding="utf-8", errors="replace").splitlines())
                alvo = int(fim or ini)
                if alvo > total:
                    faixa = f"{ini}-{fim}" if fim else ini
                    erro(arq, "linha", f"linha {n_linha}: {caminho_cod}:{faixa} excede as {total} linhas do arquivo")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("arquivos", nargs="*", help="ADRs a verificar")
    ap.add_argument("--all", action="store_true", help="verifica todos os docs/decisions/ADR-*.md")
    args = ap.parse_args()

    arquivos = [Path(a) for a in args.arquivos]
    if args.all:
        arquivos = sorted(Path("docs/decisions").glob("ADR-*.md"))
        numeros = [NOME_ARQUIVO.match(a.name).group(1) for a in arquivos if NOME_ARQUIVO.match(a.name)]
        if len(numeros) != len(set(numeros)):
            erros.append("ERRO   [contagem] ha numeros de ADR repetidos em docs/decisions/")

    if not arquivos:
        print("Nada para verificar. Informe um ADR ou use --all.")
        return 1

    for a in arquivos:
        if not a.exists():
            erros.append(f"ERRO   [arquivo] {a} nao existe")
            continue
        verifica_adr(a)

    for linha in erros + avisos:
        print(linha)
    print()
    print(f"Resumo: {len(arquivos)} ADR(s) verificado(s), {len(erros)} erro(s), {len(avisos)} aviso(s).")
    if not erros:
        print("OK: sem erros. Leia os avisos antes de seguir.")
    return 1 if erros else 0


if __name__ == "__main__":
    sys.exit(main())
