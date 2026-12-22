#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/../../.." && pwd)"
cd "$ROOT_DIR"

uv run python -c "
import json, os, subprocess, sys, urllib.request
from esteira.config import carregar_config

cfg = carregar_config()
base_api = f'http://{cfg.api_host}:{cfg.api_port}'
base_sis = cfg.nimbus_sistemas_url

# Passo 1: Reset
req_reset = urllib.request.Request(f'{base_sis}/admin/reset', method='POST')
with urllib.request.urlopen(req_reset, timeout=5) as r:
    assert r.status == 200

if not cfg.google_api_key or 'sua_chave' in cfg.google_api_key or '<' in cfg.google_api_key:
    print('SKIP E2E ao vivo de F03: GOOGLE_API_KEY real não configurada no .env')
    sys.exit(0)

def post_json(url, payload):
    data = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'}, method='POST')
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.status, json.loads(r.read().decode('utf-8'))

# Passo 2: Carla Mendes
st, body = post_json(f'{base_api}/pedidos', {'texto': 'Admissão da Carla Mendes, engenheira de software plena no time de Risco, início em 10/03.'})
assert st == 201 and body['situacao'] == 'concluido', (st, body)
subprocess.run(['uv', 'run', 'nimbus-verificar', '--pessoa', 'carla.mendes@nimbus.dev', '--time', 'risco', '--cargo', 'engenheiro-de-software', '--nivel', 'pleno'], check=True)
print('OK: Passo 2 Carla Mendes E2E concluido')
"
