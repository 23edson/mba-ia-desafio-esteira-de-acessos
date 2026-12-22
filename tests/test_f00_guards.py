"""Testes unitários dos guards mecânicos da ADR-005 (`scripts/check_guards.py`)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from scripts.check_guards import main as guards_main

FORBIDDEN_PKG = "nim" + "bus"
FORBIDDEN_DIR_FILE = "diretorio" + ".json"
FAKE_KEY = "AIza" + ("0" * 35)


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _init_synthetic_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")

    for d in ("dados", FORBIDDEN_PKG, "testes", "esteira", "tests", "scripts"):
        (repo / d).mkdir()

    (repo / "dados" / "politica.json").write_text("{}", encoding="utf-8")
    (repo / FORBIDDEN_PKG / "sistemas.py").write_text("X = 1\n", encoding="utf-8")
    (repo / "testes" / "test_base.py").write_text("def test_ok(): pass\n", encoding="utf-8")
    (repo / "esteira" / "__init__.py").write_text("", encoding="utf-8")
    (repo / ".env.example").write_text("GOOGLE_API_KEY=\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "x"\nversion = "0.1.0"\ndependencies = ["google-adk==2.2.0"]\n',
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    base_sha = _git(repo, "rev-parse", "HEAD")
    return repo, base_sha


def test_guard_base_detecta_modificacao_e_nao_rastreado(tmp_path: Path) -> None:
    repo, base_sha = _init_synthetic_repo(tmp_path)
    assert guards_main(["--root", str(repo), "--check", "base", "--base-ref", base_sha]) == 0

    (repo / FORBIDDEN_PKG / "sistemas.py").write_text("X = 2\n", encoding="utf-8")
    assert guards_main(["--root", str(repo), "--check", "base", "--base-ref", base_sha]) != 0

    _git(repo, "checkout", "--", FORBIDDEN_PKG)
    (repo / "dados" / "extra.json").write_text("{}", encoding="utf-8")
    assert guards_main(["--root", str(repo), "--check", "base", "--base-ref", base_sha]) != 0


def test_guard_ast_barra_import_nimbus_e_diretorio_json(tmp_path: Path) -> None:
    repo, _ = _init_synthetic_repo(tmp_path)

    # Comentários, docstrings e Markdown devem passar
    (repo / "README.md").write_text(
        f"Não use `import {FORBIDDEN_PKG}` nem `{FORBIDDEN_DIR_FILE}`.\n", encoding="utf-8"
    )
    (repo / "esteira" / "ok.py").write_text(
        f'"""Docstring mencionando {FORBIDDEN_PKG} e {FORBIDDEN_DIR_FILE}."""\n'
        f"# comentario {FORBIDDEN_PKG} {FORBIDDEN_DIR_FILE}\n"
        "X = 1\n",
        encoding="utf-8",
    )
    assert guards_main(["--root", str(repo), "--check", "imports"]) == 0

    # Violações em código executável across esteira/, tests/, scripts/
    casos_invalidos = [
        (repo / "esteira" / "bad.py", f"import {FORBIDDEN_PKG}\n"),
        (repo / "tests" / "bad.py", f"from {FORBIDDEN_PKG} import estado\n"),
        (
            repo / "scripts" / "bad.py",
            f'import importlib\nimportlib.import_module("{FORBIDDEN_PKG}.sistemas")\n',
        ),
        (repo / "esteira" / "bad.py", f'__import__("{FORBIDDEN_PKG}")\n'),
        (repo / "esteira" / "bad.py", f'open("dados/{FORBIDDEN_DIR_FILE}")\n'),
    ]
    for path, codigo in casos_invalidos:
        path.write_text(codigo, encoding="utf-8")
        assert guards_main(["--root", str(repo), "--check", "imports"]) != 0
        path.unlink()


def test_guard_adk_pin_exige_igualdade_serie_2_min_2_2(tmp_path: Path) -> None:
    repo, _ = _init_synthetic_repo(tmp_path)
    assert guards_main(["--root", str(repo), "--check", "pin-secrets"]) == 0

    for bad_spec in ("google-adk==2.*", "google-adk>=2.2.0", "google-adk==2.1.0", "google-adk~=2.2"):
        (repo / "pyproject.toml").write_text(
            f'[project]\nname = "x"\nversion = "0.1.0"\ndependencies = ["{bad_spec}"]\n',
            encoding="utf-8",
        )
        assert guards_main(["--root", str(repo), "--check", "pin-secrets"]) != 0


def test_guard_segredos_detecta_env_rastreado_e_chave_em_arquivo(tmp_path: Path) -> None:
    repo, _ = _init_synthetic_repo(tmp_path)

    # Placeholders em docs e literal Python com \n passam
    (repo / "README.md").write_text("Use GOOGLE_API_KEY=sua_chave no .env\n", encoding="utf-8")
    (repo / "tests" / "ok_env_str.py").write_text('CFG = "GOOGLE_API_KEY=\\n"\n', encoding="utf-8")
    _git(repo, "add", "README.md", "tests/ok_env_str.py")
    _git(repo, "commit", "-m", "docs placeholder")
    assert guards_main(["--root", str(repo), "--check", "pin-secrets"]) == 0

    # Chave completa em arquivo rastreado falha
    (repo / "leak.txt").write_text(f"chave={FAKE_KEY}\n", encoding="utf-8")
    _git(repo, "add", "leak.txt")
    _git(repo, "commit", "-m", "leak")
    assert guards_main(["--root", str(repo), "--check", "pin-secrets"]) != 0
    _git(repo, "rm", "-f", "leak.txt")
    _git(repo, "commit", "-m", "remove leak")

    # .env rastreado falha
    (repo / ".env").write_text("GOOGLE_API_KEY=\n", encoding="utf-8")
    _git(repo, "add", "-f", ".env")
    _git(repo, "commit", "-m", "track env")
    assert guards_main(["--root", str(repo), "--check", "pin-secrets"]) != 0


def test_guard_eval_reports_imutabilidade_e_evidencia(tmp_path: Path) -> None:
    repo, _base_sha = _init_synthetic_repo(tmp_path)
    fdir = repo / "docs" / "F00-harness"
    (fdir / "evals").mkdir(parents=True)
    (fdir / "contract.md").write_text("#### `CLI-ENV-01` — pin\n", encoding="utf-8")
    _git(repo, "add", "docs")
    _git(repo, "commit", "-m", "contract")
    code_sha = _git(repo, "rev-parse", "HEAD")

    eval_path = fdir / "evals" / "eval-20261222T200000Z-abc1234.md"
    valid_report = (
        "# Eval Report\n\n"
        "**Date:** `2026-12-22T20:00:00Z`\n"
        f"**Commit:** `{code_sha}`\n"
        "**Tool:** `Antigravity`\n"
        "**Model:** `test`\n"
        "**Isolation:** `clean`\n"
        "**Overall:** `clean`\n\n"
        "### CLI-ENV-01 — PASS\n\n"
        "**Evidence**\n\n"
        "<details>\n<summary>out</summary>\n\n```\nadk: 2.2.0\n```\n\n</details>\n"
    )

    # Uncommitted eval fails
    eval_path.write_text(valid_report, encoding="utf-8")
    assert guards_main(["--root", str(repo), "--check", "evals"]) != 0

    # Committed valid eval passes
    _git(repo, "add", str(eval_path.relative_to(repo)))
    _git(repo, "commit", "-m", "eval report")
    assert guards_main(["--root", str(repo), "--check", "evals"]) == 0

    # Empty evidence fails
    bad_evidence = valid_report.replace("adk: 2.2.0", "   ")
    eval_path.write_text(bad_evidence, encoding="utf-8")
    assert guards_main(["--root", str(repo), "--check", "evals"]) != 0

    # 2nd commit on eval report fails immutability
    eval_path.write_text(valid_report + "\n<!-- edit -->\n", encoding="utf-8")
    _git(repo, "add", str(eval_path.relative_to(repo)))
    _git(repo, "commit", "-m", "edit eval")
    assert guards_main(["--root", str(repo), "--check", "evals"]) != 0

    # Unreachable SHA fails
    eval2 = fdir / "evals" / "eval-20261222T200100Z-deadbee.md"
    eval2.write_text(
        valid_report.replace(code_sha, "deadbeef" * 5),
        encoding="utf-8",
    )
    _git(repo, "add", str(eval2.relative_to(repo)))
    _git(repo, "commit", "-m", "bad sha eval")
    assert guards_main(["--root", str(repo), "--check", "evals"]) != 0
