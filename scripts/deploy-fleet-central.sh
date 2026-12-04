#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PROJECT="cnb-mcp-central"
fail() { printf '部署终止：%s\n' "$*" >&2; exit 1; }
for cmd in docker python3 curl; do
  command -v "$cmd" >/dev/null 2>&1 || fail "缺少命令：$cmd"
done
docker compose version >/dev/null 2>&1 || fail "需要 Docker Compose v2"

mkdir -p secrets
chmod 700 secrets
umask 077

if [ ! -s secrets/cloudflare-tunnel-token ]; then
  CF_TOKEN="${CF_TUNNEL_TOKEN:-}"
  if [ -z "$CF_TOKEN" ]; then
    read -r -s -p "粘贴 Cloudflare 为 central-admin 创建的 Named Tunnel Token: " CF_TOKEN
    printf '\n'
  fi
  [ -n "$CF_TOKEN" ] || fail "Cloudflare Tunnel Token 不能为空"
  printf '%s' "$CF_TOKEN" > secrets/cloudflare-tunnel-token
  chmod 600 secrets/cloudflare-tunnel-token
  unset CF_TOKEN
else
  printf '检测到现有中央 Tunnel Token 文件，将保留，不自动轮换。\n'
fi

if [ ! -s secrets/fleet-node-tokens.json ]; then
  python3 - <<'PY'
import json
import os
import secrets
from pathlib import Path

path = Path("secrets/fleet-node-tokens.json")
payload = {
    "agent-a": secrets.token_hex(32),
    "agent-b": secrets.token_hex(32),
}
path.write_text(json.dumps(payload, separators=(",", ":")) + "\n", encoding="utf-8")
os.chmod(path, 0o600)
PY
else
  python3 - <<'PY'
import json
from pathlib import Path
payload = json.loads(Path("secrets/fleet-node-tokens.json").read_text(encoding="utf-8"))
for node_id in ("agent-a", "agent-b"):
    value = payload.get(node_id)
    if not isinstance(value, str) or len(value) != 64:
        raise SystemExit(f"中央节点密钥文件无效：缺少 {node_id} 的 64 位密钥")
PY
  printf '检测到现有节点密钥文件，将保留，不自动轮换。\n'
fi
chmod 600 secrets/cloudflare-tunnel-token secrets/fleet-node-tokens.json

[ -f .env ] || cp .env.example .env
chmod 600 .env
python3 - <<'PY'
from pathlib import Path

path = Path(".env")
values = {"ADMIN_COOKIE_SECURE": "1", "CF_TUNNEL_TOKEN": "", "MCP_TUNNEL_DISABLED": "1"}
lines = path.read_text(encoding="utf-8").splitlines()
updated, seen = [], set()
for line in lines:
    key = line.split("=", 1)[0].strip()
    if key in values:
        if key not in seen:
            updated.append(f"{key}={values[key]}")
            seen.add(key)
    else:
        updated.append(line)
for key, value in values.items():
    if key not in seen:
        updated.append(f"{key}={value}")
tmp = path.with_name(".env.next")
tmp.write_text("\n".join(updated) + "\n", encoding="utf-8")
import os
os.chmod(tmp, 0o600)
os.replace(tmp, path)
PY

COMPOSE=(docker compose -p "$PROJECT" -f docker-compose.yml -f docker-compose.central.yml)
"${COMPOSE[@]}" config --quiet
"${COMPOSE[@]}" up -d --build

ready=0
for _ in $(seq 1 60); do
  if curl -fsS --max-time 3 http://127.0.0.1:8788/healthz >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
[ "$ready" = 1 ] || fail "中央后台本地健康检查失败；查看 docker compose -p $PROJECT logs"

printf '\n中央管理后台部署完成。\n'
printf '域名：https://admin.2004123.xyz\n'
printf 'Cloudflare Tunnel route：admin.2004123.xyz -> http://mcp-admin-web:8788\n'
printf '\n将以下密钥分别复制到 A、B 两台节点的部署脚本提示中；不要发送给任何人。\n'
python3 - <<'PY'
import json
from pathlib import Path
data = json.loads(Path("secrets/fleet-node-tokens.json").read_text(encoding="utf-8"))
for node_id in ("agent-a", "agent-b"):
    print(f"{node_id}={data[node_id]}")
PY
printf '\n管理员密码可在中央服务器本机查看：docker exec cnb-mcp-admin-web cat /data/audit/.admin_password\n'
