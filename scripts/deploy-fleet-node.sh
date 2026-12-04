#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "\${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
fail() { printf '部署终止：%s\n' "$*" >&2; exit 1; }
for cmd in docker python3; do command -v "$cmd" >/dev/null 2>&1 || fail "缺少命令：$cmd"; done
docker compose version >/dev/null 2>&1 || fail "需要 Docker Compose v2"

: "\${FLEET_NODE_ID:?请设置 FLEET_NODE_ID}"
: "\${FLEET_NODE_TOKEN:?请设置 FLEET_NODE_TOKEN（至少 32 字符）}"
: "\${FLEET_CONTROL_URL:?请设置 FLEET_CONTROL_URL=https://中央后台域名}"
: "\${CF_TUNNEL_TOKEN:?请设置 CF_TUNNEL_TOKEN（Cloudflare Named Tunnel Token）}"
[[ "$FLEET_NODE_ID" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || fail "FLEET_NODE_ID 格式错误"
[ "\${#FLEET_NODE_TOKEN}" -ge 32 ] || fail "FLEET_NODE_TOKEN 至少 32 字符"
[[ "$FLEET_CONTROL_URL" == https://* ]] || fail "FLEET_CONTROL_URL 必须使用 HTTPS"

mkdir -p secrets
chmod 700 secrets
umask 077
printf '%s' "$CF_TUNNEL_TOKEN" > secrets/cloudflare-tunnel-token
chmod 600 secrets/cloudflare-tunnel-token
unset CF_TUNNEL_TOKEN

[ -f .env ] || cp .env.example .env
chmod 600 .env
# Persist node settings for future compose operations; never store the Cloudflare token here.
python3 - <<'PY'
import os
from pathlib import Path
path = Path(".env")
keys = (
    "FLEET_NODE_ID", "FLEET_NODE_NAME", "FLEET_NODE_TOKEN",
    "FLEET_CONTROL_URL", "FLEET_INTERVAL_SECONDS",
    "FLEET_ACCESS_CLIENT_ID", "FLEET_ACCESS_CLIENT_SECRET",
)
values = {key: os.environ.get(key, "") for key in keys}
if any("\n" in value or "\r" in value for value in values.values()):
    raise SystemExit("Fleet environment values must be single-line strings")
lines = path.read_text(encoding="utf-8").splitlines()
updated = []
seen = set()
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
tmp = path.with_suffix(".env.next")
tmp.write_text("\n".join(updated) + "\n", encoding="utf-8")
os.chmod(tmp, 0o600)
os.replace(tmp, path)
PY
export MCP_TUNNEL_DISABLED=1
docker compose -f docker-compose.yml -f docker-compose.fleet.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.fleet.yml up -d --build
printf '\n部署完成。Named Tunnel 与节点心跳代理已提交给 Docker Compose。\n'
printf '节点：%s\n中央控制面：%s\n' "$FLEET_NODE_ID" "$FLEET_CONTROL_URL"
printf '请在 Cloudflare Tunnel 中配置 mcp / admin 两条 hostname route。\n'
