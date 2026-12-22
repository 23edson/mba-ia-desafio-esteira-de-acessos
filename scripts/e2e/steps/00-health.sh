#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/../../.." && pwd)"
cd "$ROOT_DIR"

uv run python -c "
import json, socket, urllib.parse, urllib.request
from esteira.config import carregar_config

cfg = carregar_config()
api_url = f'http://{cfg.api_host}:{cfg.api_port}/health'
with urllib.request.urlopen(api_url, timeout=3) as resp:
    assert resp.status == 200
    body = json.loads(resp.read().decode('utf-8'))
    assert body == {'status': 'ok'}, body

with urllib.request.urlopen(f'{cfg.nimbus_sistemas_url}/admin/falhas', timeout=3) as resp:
    assert resp.status == 200

u = urllib.parse.urlparse(cfg.nimbus_diretorio_mcp_url)
with socket.create_connection((u.hostname or '127.0.0.1', u.port or 8765), timeout=3):
    pass

print('OK: health check API, nimbus-sistemas e nimbus-diretorio')
"
