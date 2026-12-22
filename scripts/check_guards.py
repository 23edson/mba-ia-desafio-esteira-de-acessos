"""Verificador mecânico das fronteiras invioláveis e regras SDD (ADR-005)."""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
import tomllib
from pathlib import Path

PROTECTED_DIRS = ("dados", "nimbus", "testes")
SCAN_PY_DIRS = ("esteira", "tests", "scripts")
ADK_PIN_RE = re.compile(r"^google-adk==2\.(\d+)\.(\d+)$")
API_KEY_RE = re.compile(r"AIza[0-9A-Za-z_-]{35}")
GOOGLE_API_KEY_ASSIGN_RE = re.compile(r"""GOOGLE_API_KEY\s*=\s*["']?([^\s"'`#\\]+)""")
KNOWN_PLACEHOLDERS = {"sua_chave", "your_api_key", "placeholder", "example", "..."}
MANDATORY_EVAL_HEADERS = (
    "**Date:**",
    "**Commit:**",
    "**Tool:**",
    "**Model:**",
    "**Isolation:**",
    "**Overall:**",
)
COMMIT_HEADER_RE = re.compile(r"^\*\*Commit:\*\*\s*`([0-9a-fA-F]{7,40})`", re.MULTILINE)
ITEM_HEADER_RE = re.compile(
    r"^###\s+([A-Z0-9_-]+)\s+—\s+(PASS|FAIL|BLOCKED|MANUAL|SKIPPED)\s*$", re.MULTILINE
)
CONTRACT_ITEM_RE = re.compile(r"^####\s+`([A-Z0-9_-]+)`", re.MULTILINE)
DETAILS_CODE_RE = re.compile(r"<details>.*?```[^\n]*\n(.*?)```.*?</details>", re.DOTALL)
FORBIDDEN_DIR_FILE = "diretorio" + ".json"


def _run_git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def check_base(root: Path, base_ref: str = "9acdff9") -> list[str]:
    """Garante integridade total de `dados/`, `nimbus/` e `testes/`."""
    erros: list[str] = []
    diff = _run_git(root, "diff", "--name-only", base_ref, "--", *PROTECTED_DIRS)
    if diff.returncode != 0:
        erros.append(
            f"[base] falha ao executar git diff contra '{base_ref}': {diff.stderr.strip()}"
        )
    elif diff.stdout.strip():
        erros.append(
            f"[base] arquivos modificados nas pastas protegidas contra {base_ref}: "
            f"{diff.stdout.strip()}"
        )

    staged = _run_git(root, "diff", "--cached", "--name-only", "--", *PROTECTED_DIRS)
    if staged.returncode == 0 and staged.stdout.strip():
        erros.append(
            f"[base] arquivos em stage nas pastas protegidas: {staged.stdout.strip()}"
        )

    status = _run_git(root, "status", "--porcelain", "--", *PROTECTED_DIRS)
    if status.returncode != 0:
        erros.append(f"[base] falha ao executar git status: {status.stderr.strip()}")
    elif status.stdout.strip():
        erros.append(
            f"[base] alterações ou arquivos não rastreados em pastas protegidas:\n"
            f"{status.stdout.strip()}"
        )
    return erros


def _docstring_node_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ) and node.body:
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                ids.add(id(first.value))
    return ids


def _is_nimbus_name(name: str | None) -> bool:
    return bool(name and (name == "nimbus" or name.startswith("nimbus.")))


def _check_dynamic_import(call: ast.Call) -> str | None:
    func = call.func
    target_fn = None
    if isinstance(func, ast.Name) and func.id in {"__import__", "import_module"}:
        target_fn = func.id
    elif isinstance(func, ast.Attribute) and func.attr == "import_module":
        target_fn = "import_module"
    if target_fn is None:
        return None

    arg_node: ast.AST | None = call.args[0] if call.args else None
    if arg_node is None:
        for kw in call.keywords:
            if kw.arg == "name":
                arg_node = kw.value
                break
    if (
        isinstance(arg_node, ast.Constant)
        and isinstance(arg_node.value, str)
        and _is_nimbus_name(arg_node.value)
    ):
        return f"import dinâmico proibido via {target_fn}({arg_node.value!r})"
    return None


def check_imports(root: Path) -> list[str]:
    """Valida via AST ausência de `import nimbus` e leitura direta de `diretorio.json`."""
    erros: list[str] = []
    for folder in SCAN_PY_DIRS:
        base_dir = root / folder
        if not base_dir.exists():
            continue
        for py_path in sorted(base_dir.rglob("*.py")):
            if "__pycache__" in py_path.parts:
                continue
            rel = py_path.relative_to(root)
            try:
                source = py_path.read_text(encoding="utf-8")
                tree = ast.parse(source, filename=str(rel))
            except SyntaxError as exc:
                erros.append(f"[imports] erro de sintaxe em {rel}: {exc}")
                continue

            doc_ids = _docstring_node_ids(tree)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if _is_nimbus_name(alias.name):
                            erros.append(
                                f"[imports] {rel}:{node.lineno}: import proibido '{alias.name}'"
                            )
                elif isinstance(node, ast.ImportFrom):
                    if _is_nimbus_name(node.module):
                        erros.append(
                            f"[imports] {rel}:{node.lineno}: from-import proibido '{node.module}'"
                        )
                elif isinstance(node, ast.Call):
                    msg = _check_dynamic_import(node)
                    if msg:
                        erros.append(f"[imports] {rel}:{node.lineno}: {msg}")
                elif (
                    isinstance(node, ast.Constant)
                    and isinstance(node.value, str)
                    and id(node) not in doc_ids
                    and rel != Path("scripts/check_guards.py")
                    and FORBIDDEN_DIR_FILE in node.value
                ):
                    erros.append(
                        f"[imports] {rel}:{node.lineno}: referência proibida a {FORBIDDEN_DIR_FILE}"
                    )
    return erros


def _is_placeholder(val: str) -> bool:
    limpo = val.strip()
    if not limpo:
        return True
    if limpo.startswith("<") and limpo.endswith(">"):
        return True
    return limpo.lower() in KNOWN_PLACEHOLDERS


def check_pin_secrets(root: Path) -> list[str]:
    """Verifica pin exato `google-adk==2.X.Y` (X >= 2), `.env` fora do Git e zero segredos."""
    erros: list[str] = []
    pyproject_path = root / "pyproject.toml"
    if not pyproject_path.exists():
        erros.append("[pin-secrets] pyproject.toml ausente")
    else:
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        deps = data.get("project", {}).get("dependencies", [])
        adk_specs = [
            d.strip()
            for d in deps
            if isinstance(d, str) and re.match(r"^google-adk(?:\b|[=<>~!\[])", d.strip(), re.IGNORECASE)
        ]
        if len(adk_specs) != 1:
            erros.append(
                f"[pin-secrets] esperado exatamente 1 item google-adk em dependencies; "
                f"encontrado: {adk_specs}"
            )
        else:
            match = ADK_PIN_RE.match(adk_specs[0])
            if not match or int(match.group(1)) < 2:
                erros.append(
                    f"[pin-secrets] pin inválido para google-adk: '{adk_specs[0]}' "
                    "(exigido ==2.X.Y com X >= 2)"
                )

    ls_files = _run_git(root, "ls-files")
    if ls_files.returncode != 0:
        erros.append(f"[pin-secrets] falha ao executar git ls-files: {ls_files.stderr.strip()}")
        return erros

    for rel_str in ls_files.stdout.splitlines():
        rel_str = rel_str.strip()
        if not rel_str:
            continue
        rel_path = Path(rel_str)
        name = rel_path.name
        if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
            erros.append(f"[pin-secrets] arquivo de ambiente proibido rastreado no Git: {rel_str}")
            continue

        file_path = root / rel_path
        if not file_path.is_file():
            continue
        try:
            content = file_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue

        if API_KEY_RE.search(content):
            erros.append(f"[pin-secrets] possível chave de API detectada em {rel_str}")

        for m in GOOGLE_API_KEY_ASSIGN_RE.finditer(content):
            val = m.group(1)
            if not _is_placeholder(val):
                erros.append(
                    f"[pin-secrets] atribuição não-placeholder de GOOGLE_API_KEY em {rel_str}"
                )
    return erros


def check_evals(root: Path) -> list[str]:
    """Verifica imutabilidade, SHA alcançável, cabeçalhos e evidência em relatórios `eval-*.md`."""
    erros: list[str] = []
    docs_dir = root / "docs"
    if not docs_dir.exists():
        return erros

    reports = sorted(docs_dir.glob("*/evals/eval-*.md"))
    for report_path in reports:
        rel = report_path.relative_to(root).as_posix()

        status = _run_git(root, "status", "--porcelain", "--", rel)
        if status.returncode != 0:
            erros.append(f"[evals] falha em git status para {rel}: {status.stderr.strip()}")
            continue
        if status.stdout.strip():
            erros.append(f"[evals] relatório possui alterações não commitadas: {rel}")

        log = _run_git(root, "log", "--format=%H", "--", rel)
        if log.returncode != 0:
            erros.append(f"[evals] falha em git log para {rel}: {log.stderr.strip()}")
            continue
        commits = [line.strip() for line in log.stdout.splitlines() if line.strip()]
        if len(commits) != 1:
            erros.append(
                f"[evals] relatório deve ter exatamente 1 commit (imutabilidade); "
                f"{rel} tem {len(commits)}"
            )

        content = report_path.read_text(encoding="utf-8")
        for hdr in MANDATORY_EVAL_HEADERS:
            if hdr not in content:
                erros.append(f"[evals] cabeçalho obrigatório '{hdr}' ausente em {rel}")

        commit_match = COMMIT_HEADER_RE.search(content)
        if not commit_match:
            erros.append(f"[evals] campo **Commit:** inválido ou ausente em {rel}")
        else:
            sha = commit_match.group(1)
            cat_file = _run_git(root, "cat-file", "-e", f"{sha}^{{commit}}")
            if cat_file.returncode != 0:
                erros.append(
                    f"[evals] SHA '{sha}' citado em {rel} não é alcançável neste repositório"
                )

        matches = list(ITEM_HEADER_RE.finditer(content))
        found_items = {m.group(1) for m in matches}

        contract_path = report_path.parent.parent / "contract.md"
        if contract_path.exists():
            expected_items = set(CONTRACT_ITEM_RE.findall(contract_path.read_text(encoding="utf-8")))
            missing = sorted(expected_items - found_items)
            if missing:
                erros.append(f"[evals] itens do contract.md ausentes em {rel}: {missing}")

        for idx, m in enumerate(matches):
            item_id = m.group(1)
            start = m.end()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(content)
            block = content[start:end]
            if "**Evidence**" not in block:
                erros.append(f"[evals] item {item_id} em {rel} sem bloco **Evidence**")
                continue
            code_match = DETAILS_CODE_RE.search(block)
            if not code_match or not code_match.group(1).strip():
                erros.append(
                    f"[evals] item {item_id} em {rel} com <details>/código de evidência vazio"
                )
    return erros


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Guards mecânicos da Esteira (ADR-005)")
    parser.add_argument("--root", default=".", help="Diretório raiz do repositório Git")
    parser.add_argument(
        "--check",
        choices=("all", "base", "imports", "pin-secrets", "evals"),
        default="all",
        help="Subconjunto de verificações a executar",
    )
    parser.add_argument(
        "--base-ref",
        default="9acdff9",
        help="Commit base imutável para comparação de dados/, nimbus/ e testes/",
    )
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()

    erros: list[str] = []
    if args.check in ("all", "base"):
        erros.extend(check_base(root, base_ref=args.base_ref))
    if args.check in ("all", "imports"):
        erros.extend(check_imports(root))
    if args.check in ("all", "pin-secrets"):
        erros.extend(check_pin_secrets(root))
    if args.check in ("all", "evals"):
        erros.extend(check_evals(root))

    if erros:
        for erro in erros:
            print(f"FAIL: {erro}", file=sys.stderr)
        return 1

    print(f"OK: guards '{args.check}' aprovados em {root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
