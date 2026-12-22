#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

uv sync --quiet
mkdir -p var/run var/logs

read -r API_HOST API_PORT SISTEMAS_URL MCP_URL < <(
  uv run python -c "
from esteira.config import carregar_config
c = carregar_config()
print(c.api_host, c.api_port, c.nimbus_sistemas_url, c.nimbus_diretorio_mcp_url)
"
)

http_ok() {
  local url="$1"
  uv run python -c "
import sys, urllib.request
try:
    with urllib.request.urlopen('$url', timeout=1.5) as r:
        sys.exit(0 if 200 <= r.status < 300 else 1)
except Exception:
    sys.exit(1)
"
}

tcp_ok_from_url() {
  local url="$1"
  uv run python -c "
import socket, sys, urllib.parse
u = urllib.parse.urlparse('$url')
host = u.hostname or '127.0.0.1'
port = u.port or (443 if u.scheme == 'https' else 80)
try:
    with socket.create_connection((host, port), timeout=1.5):
        sys.exit(0)
except Exception:
    sys.exit(1)
"
}

wait_until() {
  local desc="$1"
  local log_file="$2"
  shift 2
  for _ in $(seq 1 60); do
    if "$@"; then
      return 0
    fi
    sleep 0.3
  done
  echo "ERROR: timeout aguardando $desc" >&2
  [ -f "$log_file" ] && tail -n 30 "$log_file" >&2 || true
  return 1
}

if ! http_ok "${SISTEMAS_URL}/admin/falhas"; then
  nohup uv run nimbus-sistemas > var/logs/nimbus-sistemas.log 2>&1 &
  echo $! > var/run/nimbus-sistemas.pid
  wait_until "nimbus-sistemas" var/logs/nimbus-sistemas.log http_ok "${SISTEMAS_URL}/admin/falhas"
fi

if ! tcp_ok_from_url "${MCP_URL}"; then
  nohup uv run nimbus-diretorio > var/logs/nimbus-diretorio.log 2>&1 &
  echo $! > var/run/nimbus-diretorio.pid
  wait_until "nimbus-diretorio" var/logs/nimbus-diretorio.log tcp_ok_from_url "${MCP_URL}"
fi

API_HEALTH_URL="http://${API_HOST}:${API_PORT}/health"
if ! http_ok "${API_HEALTH_URL}"; then
  nohup uv run esteira-api > var/logs/esteira-api.log 2>&1 &
  echo $! > var/run/esteira-api.pid
  wait_until "esteira-api" var/logs/esteira-api.log http_ok "${API_HEALTH_URL}"
fi

echo "OK: servicos no ar (${SISTEMAS_URL}, ${MCP_URL}, http://${API_HOST}:${API_PORT})"
