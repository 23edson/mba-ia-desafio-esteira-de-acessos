#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

uv run ruff check esteira tests scripts
uv run pytest testes
uv run pytest tests
uv run python scripts/check_guards.py --root . --check all
