#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PROJECT="mcp-gateway-v11"
fail() { printf '部署终止：%s\n' "$*" >&2; exit 1; }
for cmd in docker python3 curl; do
  command -v "$cmd" >/dev/null 2>&1 || fail "缺少命令：$cmd"
done
docker compose version >/dev/null 2>&1 || fail "需要 Docker Compose v2"

NODE_ID="${FLEET_NODE_ID:-}"
if [ -z "$NODE_ID" ]; then
  read -r -p "节点 ID（agent-a 或 agent-b）: " NODE_ID
fi
case "$NODE_ID" in
  agent-a) PUBLIC_BASE="https://mcp-a.2004123.xyz" ;;
  agent-b) PUBLIC_BASE="https://mcp-b.2004123.xyz" ;;
  *) fail "当前双节点配置只接受 agent-a 或 agent-b" ;;
esac

NODE_NAME="${FLEET_NODE_NAME:-}"
if [ -z "$NODE_NAME" ]; then
  read -r -p "节点显示名称 [${NODE_ID}]: " NODE_NAME
  NODE_NAME="${NODE_NAME:-$NODE_ID}"
fi

CONTROL_URL="${FLEET_CONTROL_URL:-https://admin.2004123.xyz}"
[[ "$CONTROL_URL" == https://* ]] || fail "中央后台地址必须使用 HTTPS"

NODE_TOKEN="${FLEET_NODE_TOKEN:-}"
if [ -z "$NODE_TOKEN" ]; then
  read -r -s -p "粘贴中央服务器为 ${NODE_ID} 生成的节点密钥: " NODE_TOKEN
  printf '\n'
fi
[[ "$NODE_TOKEN" =~ ^[0-9a-fA-F]{64}$ ]] || fail "节点密钥必须是 64 位十六进制字符串"

CF_TOKEN="${CF_TUNNEL_TOKEN:-}"
if [ -z "$CF_TOKEN" ]; then
  read -r -s -p "粘贴 Cloudflare 为本节点创建的 Named Tunnel Token: " CF_TOKEN
  printf '\n'
fi
[ -n "$CF_TOKEN" ] || fail "Cloudflare Tunnel Token 不能为空"

ACCESS_ID="${FLEET_ACCESS_CLIENT_ID:-}"
if [ -z "$ACCESS_ID" ]; then
  read -r -p "Cloudflare Access Service Token Client ID: " ACCESS_ID
fi
[ -n "$ACCESS_ID" ] || fail "必须配置 Cloudflare Access Service Token Client ID"

ACCESS_SECRET="${FLEET_ACCESS_CLIENT_SECRET:-}"
if [ -z "$ACCESS_SECRET" ]; then
  read -r -s -p "Cloudflare Access Service Token Client Secret: " ACCESS_SECRET
  printf '\n'
fi
[ -n "$ACCESS_SECRET" ] || fail "必须配置 Cloudflare Access Service Token Secret"

HOST_WORKSPACE="${MCP_HOST_WORKSPACE:-/workspace}"
mkdir -p "$HOST_WORKSPACE" secrets
chmod 700 secrets
umask 077
printf '%s' "$CF_TOKEN" > secrets/cloudflare-tunnel-token
printf '%s' "$NODE_TOKEN" > secrets/fleet-node-token
printf '%s' "$ACCESS_SECRET" > secrets/fleet-access-client-secret
chmod 600 secrets/cloudflare-tunnel-token secrets/fleet-node-token secrets/fleet-access-client-secret
unset CF_TOKEN NODE_TOKEN ACCESS_SECRET FLEET_NODE_TOKEN FLEET_ACCESS_CLIENT_SECRET CF_TUNNEL_TOKEN

DOCKER_SOCKET="${MCP_DOCKER_SOCKET:-}"
if [ -z "$DOCKER_SOCKET" ]; then
  read -r -p "允许 MCP 容器控制宿主机 Docker（等价宿主机 root）？[y/N] " answer
  case "$answer" in
    y|Y|yes|YES) DOCKER_SOCKET=1 ;;
    *) DOCKER_SOCKET=0 ;;
  esac
fi
case "$DOCKER_SOCKET" in
  1)
    HOST_DOCKER_CLI="$(command -v docker)"
    DOCKER_OVERRIDE=1
    ;;
  *)
    DOCKER_SOCKET=0
    HOST_DOCKER_CLI=""
    DOCKER_OVERRIDE=0
    ;;
esac

[ -f .env ] || cp .env.example .env
chmod 600 .env
export FLEET_NODE_ID="$NODE_ID"
export FLEET_NODE_NAME="$NODE_NAME"
export FLEET_CONTROL_URL="$CONTROL_URL"
export FLEET_ACCESS_CLIENT_ID="$ACCESS_ID"
export FLEET_INTERVAL_SECONDS="${FLEET_INTERVAL_SECONDS:-30}"
export MCP_HOST_WORKSPACE="$HOST_WORKSPACE"
export MCP_PUBLIC_BASE_URL="$PUBLIC_BASE"
export MCP_DOCKER_SOCKET="$DOCKER_SOCKET"
export MCP_HOST_DOCKER_CLI="$HOST_DOCKER_CLI"
export CF_TUNNEL_TOKEN=""
export MCP_TUNNEL_DISABLED=1

python3 - <<'PY'
import os
from pathlib import Path

path = Path(".env")
keys = (
    "FLEET_NODE_ID", "FLEET_NODE_NAME", "FLEET_CONTROL_URL",
    "FLEET_ACCESS_CLIENT_ID", "FLEET_INTERVAL_SECONDS", "MCP_HOST_WORKSPACE",
    "MCP_PUBLIC_BASE_URL", "MCP_DOCKER_SOCKET", "MCP_HOST_DOCKER_CLI", "CF_TUNNEL_TOKEN", "MCP_TUNNEL_DISABLED",
)
values = {key: os.environ.get(key, "") for key in keys}
if any("\n" in value or "\r" in value for value in values.values()):
    raise SystemExit("Fleet configuration values must be single-line strings")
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
os.chmod(tmp, 0o600)
os.replace(tmp, path)
PY

# Retire only the old Quick Tunnel containers owned by this Compose project.
for old_tunnel in cnb-mcp-gateway-tunnel cnb-mcp-admin-tunnel cnb-mcp-cloudflared; do
  if docker container inspect "$old_tunnel" >/dev/null 2>&1; then
    owner="$(docker inspect -f '{{ index .Config.Labels "com.docker.compose.project" }}' "$old_tunnel")"
    [ "$owner" = "$PROJECT" ] || fail "旧隧道容器 $old_tunnel 属于项目 ${owner:-unknown}，拒绝删除"
    docker rm -f "$old_tunnel" >/dev/null
  fi
done

COMPOSE=(docker compose -p "$PROJECT" -f docker-compose.yml -f docker-compose.fleet.yml)
if [ "$DOCKER_OVERRIDE" = 1 ]; then
  COMPOSE+=(-f docker-compose.host-docker.yml)
fi
"${COMPOSE[@]}" config --quiet
"${COMPOSE[@]}" up -d --build

ready=0
for _ in $(seq 1 60); do
  if curl -fsS --max-time 3 http://127.0.0.1:8765/health >/dev/null 2>&1 &&
     curl -fsS --max-time 3 http://127.0.0.1:8788/healthz >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
[ "$ready" = 1 ] || fail "本地健康检查失败；查看 docker compose -p $PROJECT logs"

printf '\n节点部署完成：%s (%s)\n' "$NODE_NAME" "$NODE_ID"
printf 'MCP 固定入口：%s/mcp\n' "$PUBLIC_BASE"
printf '中央心跳目标：%s/api/fleet/heartbeat\n' "$CONTROL_URL"
printf '检查命令：docker compose -p $PROJECT -f docker-compose.yml -f docker-compose.fleet.yml ps\n'
