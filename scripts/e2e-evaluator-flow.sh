#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

shopt -s nullglob
steps=(scripts/e2e/steps/[0-9][0-9]-*.sh)
shopt -u nullglob

if [ "${#steps[@]}" -eq 0 ]; then
  echo "ERROR: nenhum passo E2E encontrado em scripts/e2e/steps/" >&2
  exit 1
fi

for step in "${steps[@]}"; do
  echo "==> Executando $step"
  bash "$step"
done

echo "OK: todos os passos E2E concluidos"
