#!/usr/bin/env bash
# CNB MCP Gateway 一键部署（Docker / Compose，Linux）。
#
# 两种公网入口模式，按环境变量自动选择：
#
# 1) 随机域名模式（默认，什么都不用填）：
#      bash scripts/deploy-remote.sh
#    部署完打印 https://<随机>.trycloudflare.com/mcp 与随机生成的令牌；
#    隧道容器重建后域名会变，agent 侧配置需要跟着改。
#
# 2) 固定域名模式（推荐，有自己的域名时）：
#      CF_TUNNEL_TOKEN=... \
#      MCP_PUBLIC_BASE_URL=https://cloud-mcp.example.com \
#      ADMIN_PUBLIC_BASE_URL=https://cloud-admin.example.com \
#      MCP_TOKEN=... ADMIN_PASSWORD=... \
#      bash scripts/deploy-remote.sh
#    域名与令牌全部固定，环境重建后 agent 侧配置不用改。
#    CF_TUNNEL_TOKEN 也可改用 CF_TUNNEL_TOKEN_FILE 指向存令牌的文件，
#    避免令牌出现在 shell 历史里。ADMIN_PUBLIC_BASE_URL 可省略
#    （管理后台只在本机 / 平台预览里打开）。
#    首次使用前需在 Cloudflare 后台建好命名隧道并添加 Public Hostname，
#    转发目标写 compose 服务名：http://mcp-gateway:8765 与
#    http://mcp-admin-web:8788，详见 docker-compose.named-tunnel.yml。
#
# 在 CNB 云原生开发环境里（CNB=true），部署目录默认放到 $HOME 下而不是
# /workspace，避免污染目标仓库、也避开代码备份对子仓库的限制；
# 密钥可由 .cnb.yml 的 imports 从 CNB 密钥仓库注入，模板见 examples/cnb/。
set -euo pipefail

REPO='https://github.com/NinaAWA/cnb-mcp-gateway.git'
if [ -n "${MCP_DEPLOY_DIR:-}" ]; then
  ROOT="$MCP_DEPLOY_DIR"
elif [ "${CNB:-}" = "true" ]; then
  ROOT="$HOME/.local/share/mcp-gateway-v11"
else
  ROOT='/workspace/mcp-gateway-v11'
fi
PROJECT='mcp-gateway-v11'
export COMPOSE_PROJECT_NAME="$PROJECT"
fail() { printf '\n部署终止：%s\n' "$*" >&2; exit 1; }

for cmd in git docker curl python3; do
  command -v "$cmd" >/dev/null 2>&1 || fail "缺少命令：$cmd"
done
docker compose version >/dev/null 2>&1 || fail '需要 Docker Compose v2'
[ -S /var/run/docker.sock ] || fail '未发现 /var/run/docker.sock；当前模式需要访问宿主机 Docker'
case "$ROOT" in /*) ;; *) fail 'MCP_DEPLOY_DIR 必须是绝对路径' ;; esac

# 仅清理当前部署所属的旧容器；同名但属于其他项目的容器一律不删除。
for name in cnb-mcp-gateway cnb-mcp-admin-web cnb-audit-storage \
            cnb-mcp-cloudflared cnb-mcp-postgres \
            cnb-mcp-gateway-tunnel cnb-mcp-admin-tunnel cnb-mcp-named-tunnel; do
  if docker container inspect "$name" >/dev/null 2>&1; then
    owner="$(docker inspect -f '{{ index .Config.Labels "com.docker.compose.project" }}' "$name")"
    [ "$owner" = "$PROJECT" ] || fail "容器 $name 属于项目 ${owner:-未知}；拒绝自动接管或删除"
  fi
done

# --remove-orphans 也会影响该 Compose 项目的历史服务；逐个核对工作目录。
managed_containers="$(docker ps -a --filter "label=com.docker.compose.project=$PROJECT" --format '{{.Names}}')" \
  || fail '无法列出旧 Compose 容器；中止以避免误删除'
while IFS= read -r container_name; do
  [ -n "$container_name" ] || continue
  deployed_from="$(docker inspect -f '{{ index .Config.Labels "com.docker.compose.project.working_dir" }}' "$container_name")" \
    || fail "无法核验容器 $container_name 的项目工作目录"
  [ "$deployed_from" = "$ROOT" ] \
    || fail "容器 $container_name 的部署目录为 ${deployed_from:-未知}，与 $ROOT 不同；拒绝清理"
done <<< "$managed_containers"

if [ -d "$ROOT/.git" ]; then
  [ "$(git -C "$ROOT" branch --show-current)" = main ] || fail '现有部署目录不在 main 分支'
  git -C "$ROOT" fetch origin main
  git -C "$ROOT" merge --ff-only origin/main
elif [ -e "$ROOT" ]; then
  fail "路径 $ROOT 已存在，但不是 Git 仓库"
else
  mkdir -p "$(dirname "$ROOT")"
  git clone --branch main --single-branch "$REPO" "$ROOT"
fi
cd "$ROOT"
[ -f .env ] || (umask 077; cp .env.example .env)

# 从现有 .env 读一个键（只作文本解析，绝不对它求值）。
env_file_value() {
  local value
  value="$(sed -n "s/^$1=//p" .env | head -n 1 || true)"
  value="${value%$'\r'}"
  case "$value" in
    \"*\") value="${value:1:${#value}-2}" ;;
    \'*\') value="${value:1:${#value}-2}" ;;
  esac
  printf '%s' "$value"
}

# 固定域名模式的输入：优先本次环境变量，其次上次写入 .env 的值，
# 这样同一台机器重跑脚本时不用把密钥再贴一遍。
if [ -z "${CF_TUNNEL_TOKEN:-}" ] && [ -n "${CF_TUNNEL_TOKEN_FILE:-}" ]; then
  [ -r "$CF_TUNNEL_TOKEN_FILE" ] || fail "CF_TUNNEL_TOKEN_FILE 不可读：$CF_TUNNEL_TOKEN_FILE"
  CF_TUNNEL_TOKEN="$(tr -d '[:space:]' < "$CF_TUNNEL_TOKEN_FILE")"
fi
CF_TUNNEL_TOKEN="${CF_TUNNEL_TOKEN:-$(env_file_value CF_TUNNEL_TOKEN)}"
MCP_PUBLIC_BASE_URL="${MCP_PUBLIC_BASE_URL:-$(env_file_value MCP_PUBLIC_BASE_URL)}"
ADMIN_PUBLIC_BASE_URL="${ADMIN_PUBLIC_BASE_URL:-$(env_file_value ADMIN_PUBLIC_BASE_URL)}"
# 随机域名模式上次写回的 trycloudflare 地址不是固定域名，不能据此进入固定模式。
case "$MCP_PUBLIC_BASE_URL" in *".trycloudflare.com"*) MCP_PUBLIC_BASE_URL='' ;; esac
case "$ADMIN_PUBLIC_BASE_URL" in *".trycloudflare.com"*) ADMIN_PUBLIC_BASE_URL='' ;; esac

validate_public_url() {
  # 只接受 https://主机[:端口]，不带路径/查询/片段，避免拼出错误入口。
  case "$2" in
    https://*) ;;
    *) fail "$1 必须是形如 https://cloud-mcp.example.com 的固定 HTTPS 地址，收到：$2" ;;
  esac
  case "$2" in
    https://*[!A-Za-z0-9.:-]*|https://|*\?*|*\#*|'')
      fail "$1 必须是形如 https://cloud-mcp.example.com 的固定 HTTPS 地址，收到：$2" ;;
  esac
}

if [ -n "$CF_TUNNEL_TOKEN" ] || [ -n "$MCP_PUBLIC_BASE_URL" ]; then
  MODE='named'
  [ -n "$CF_TUNNEL_TOKEN" ] \
    || fail '已设置 MCP_PUBLIC_BASE_URL 但缺少 CF_TUNNEL_TOKEN（或 CF_TUNNEL_TOKEN_FILE）；固定域名模式两者都要'
  [ -n "$MCP_PUBLIC_BASE_URL" ] \
    || fail '已设置 CF_TUNNEL_TOKEN 但缺少 MCP_PUBLIC_BASE_URL；请填固定域名，如 https://cloud-mcp.example.com'
  validate_public_url MCP_PUBLIC_BASE_URL "$MCP_PUBLIC_BASE_URL"
  [ -z "$ADMIN_PUBLIC_BASE_URL" ] || validate_public_url ADMIN_PUBLIC_BASE_URL "$ADMIN_PUBLIC_BASE_URL"
else
  MODE='quick'
fi
printf '\n[部署] 公网入口模式：%s\n' \
  "$([ "$MODE" = named ] && echo "固定域名 $MCP_PUBLIC_BASE_URL" || echo '随机域名（quick tunnel）')"

# 把本次确定的固定值写回 .env（600 权限）。密钥经环境变量传给 python，
# 不出现在命令行参数里。随机模式不写域名，域名生成后再回写（见下方）。
write_env() {
  python3 - "$@" <<'PY'
import os, pathlib, sys
p = pathlib.Path('.env')
changes = {key: os.environ[key] for key in sys.argv[1:] if key in os.environ}
lines = p.read_text(encoding='utf-8').splitlines()
seen, out = set(), []
for line in lines:
    key = line.split('=', 1)[0].strip()
    if key in changes:
        if key not in seen:
            out.append(f'{key}={changes[key]}')
            seen.add(key)
    else:
        out.append(line)
for key, value in changes.items():
    if key not in seen:
        out.append(f'{key}={value}')
tmp = p.with_name('.env.next')
tmp.write_text('\n'.join(out) + '\n', encoding='utf-8')
os.chmod(tmp, 0o600)
os.replace(tmp, p)
PY
}

if [ "$MODE" = named ]; then
  export CF_TUNNEL_TOKEN MCP_PUBLIC_BASE_URL ADMIN_PUBLIC_BASE_URL
  export MCP_TUNNEL_DISABLED=1
  # 后台走固定 HTTPS 域名时必须开 Secure Cookie，否则登录态不回传。
  [ -z "$ADMIN_PUBLIC_BASE_URL" ] || export ADMIN_COOKIE_SECURE=1
  keys=(CF_TUNNEL_TOKEN MCP_PUBLIC_BASE_URL ADMIN_PUBLIC_BASE_URL MCP_TUNNEL_DISABLED)
  [ -z "${ADMIN_COOKIE_SECURE:-}" ] || keys+=(ADMIN_COOKIE_SECURE)
  for k in MCP_OAUTH_ENABLED MCP_OAUTH_DISABLED_HOSTS MCP_PATH_TOKEN_EPOCH MCP_ALLOW_MASTER_PATH_TOKEN; do
    [ -z "${!k:-}" ] || keys+=("$k")
  done
  # 固定令牌/口令（来自密钥仓库等）一并落盘；未提供则保留 .env 现值，
  # 仍为空时由 entrypoint 首次启动生成并持久化在数据卷。
  [ -z "${MCP_TOKEN:-}" ] || { export MCP_TOKEN; keys+=(MCP_TOKEN); }
  [ -z "${ADMIN_PASSWORD:-}" ] || { export ADMIN_PASSWORD; keys+=(ADMIN_PASSWORD); }
  write_env "${keys[@]}"
fi

# 运行态模式：映射真实宿主工作区和 Docker Socket，隧道按模式二选一。
export MCP_HOST_WORKSPACE="${MCP_HOST_WORKSPACE:-/workspace}"
export MCP_HOST_DOCKER_CLI="$(command -v docker)"
[ -d "$MCP_HOST_WORKSPACE" ] || fail "宿主工作区不存在：$MCP_HOST_WORKSPACE"
if [ "$MODE" = named ]; then
  TUNNEL_FILE='docker-compose.named-tunnel.yml'
else
  TUNNEL_FILE='docker-compose.quick-tunnel.yml'
fi
COMPOSE=(docker compose -p "$PROJECT" -f docker-compose.yml \
  -f docker-compose.runtime.yml -f "$TUNNEL_FILE")
"${COMPOSE[@]}" config --quiet

# Fail before stopping the old deployment if registry/network/build is broken.
# The previous curl -sSL could silently store a GitHub 504 HTML page as the
# cloudflared executable; now we require a real Cloudflare registry image.
printf '\n[部署] 预检：拉取 Cloudflare 官方镜像（失败不会删除旧服务）...\n'
tunnel_image='cloudflare/cloudflared:2026.10.7'
image_ready=0
for attempt in 1 2 3; do
  if docker pull "$tunnel_image"; then image_ready=1; break; fi
  printf '[部署] 官方镜像拉取失败：尝试 %s/3\n' "$attempt" >&2
  [ "$attempt" = 3 ] || sleep 3
done
[ "$image_ready" = 1 ] || fail '无法拉取 cloudflared 官方镜像；旧服务未清理'
docker run --rm --network none --entrypoint /usr/local/bin/cloudflared \
  "$tunnel_image" version >/dev/null \
  || fail 'Cloudflare 镜像无法运行有效 cloudflared 二进制；旧服务未清理'

printf '[部署] 预检：构建并校验新版 MCP 镜像（失败不会删除旧服务）...\n'
"${COMPOSE[@]}" build mcp-gateway \
  || fail '新版 MCP 镜像构建失败；旧服务未清理'

# Full container replacement without -v preserves credentials, task logs,
# uploaded files and audit database. Never touch the research workspace.
printf '\n[部署] 预检通过；停止并移除旧版 %s 服务容器（保留数据卷）...\n' "$PROJECT"
"${COMPOSE[@]}" down --remove-orphans
printf '[部署] 使用已校验镜像重新启动全部服务...\n'
"${COMPOSE[@]}" up -d --no-build --force-recreate

# 先确认本地两个服务都确实启动。
ready=0
for _ in $(seq 1 60); do
  if curl -fsS --max-time 3 http://127.0.0.1:8765/health >/dev/null 2>&1 &&
     curl -fsS --max-time 3 http://127.0.0.1:8788/healthz >/dev/null 2>&1; then
    ready=1; break
  fi
  sleep 2
done
[ "$ready" = 1 ] || fail '本地健康检查失败；查看 docker compose logs'

if [ "$MODE" = named ]; then
  # 固定域名模式：地址启动前已确定，无需解析日志、回写 .env 或二次重建。
  # 验收分两步：公网健康检查 + 带令牌真实调一次 MCP initialize，
  # 确认 agent 视角能连，而不只是隧道通了。
  MCP_PUBLIC="${MCP_PUBLIC_BASE_URL%/}"
  ADMIN_PUBLIC="${ADMIN_PUBLIC_BASE_URL%/}"
  remote_ok=0
  for _ in $(seq 1 45); do
    if curl -fsS --max-time 8 "$MCP_PUBLIC/health" >/dev/null 2>&1 &&
       { [ -z "$ADMIN_PUBLIC" ] || curl -fsS --max-time 8 "$ADMIN_PUBLIC/healthz" >/dev/null 2>&1; }; then
      remote_ok=1; break
    fi
    sleep 2
  done
  [ "$remote_ok" = 1 ] || fail "固定域名 $MCP_PUBLIC 公网健康检查失败；请核对 Cloudflare 隧道的 Public Hostname 是否指向 http://mcp-gateway:8765，服务已在本机启动"

  smoke_token="${MCP_TOKEN:-$(env_file_value MCP_TOKEN)}"
  if [ -z "$smoke_token" ]; then
    smoke_token="$(docker exec cnb-mcp-gateway sed -n 's/^MCP_TOKEN=//p' /app/.env 2>/dev/null | head -n 1 || true)"
  fi
  [ -n "$smoke_token" ] || fail '未能读取 MCP_TOKEN 做公网验收；服务已启动，可手动用 show-config.sh 查看连接信息'
  smoke_ok=0
  for _ in $(seq 1 15); do
    if curl -fsS --max-time 10 -X POST "$MCP_PUBLIC/mcp" \
         -H "Authorization: Bearer $smoke_token" \
         -H 'Content-Type: application/json' \
         -H 'Accept: application/json, text/event-stream' \
         -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"deploy-remote-smoke","version":"1.0"}}}' \
         2>/dev/null | grep -q 'serverInfo'; then
      smoke_ok=1; break
    fi
    sleep 2
  done
  unset smoke_token
  [ "$smoke_ok" = 1 ] || fail "固定域名 $MCP_PUBLIC/mcp 的 MCP initialize 验收失败；隧道或网关未真正就绪，查看 docker compose logs"
else
  get_tunnel() {
    local name="$1" url='' status=''
    for _ in $(seq 1 60); do
      # cloudflared prints its quick-tunnel URL only once. --tail 200 loses the
      # URL after verbose reconnect/precheck logs; inspect the complete log.
      url="$(docker logs "$name" 2>&1 | grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' | tail -n 1 || true)"
      if [ -n "$url" ]; then printf '%s' "$url"; return 0; fi
      status="$(docker inspect -f '{{.State.Status}}' "$name" 2>/dev/null || true)"
      if [ "$status" != running ]; then
        printf '隧道容器 %s 状态=%s；最近日志：\n' "$name" "${status:-unknown}" >&2
        docker logs --tail 30 "$name" >&2 || true
        return 1
      fi
      sleep 2
    done
    printf '隧道容器 %s 仍在运行，但未发现 trycloudflare.com 地址；最近日志：\n' "$name" >&2
    docker logs --tail 30 "$name" >&2 || true
    return 1
  }
  MCP_PUBLIC="$(get_tunnel cnb-mcp-gateway-tunnel)" || fail 'MCP 公网隧道没有生成 HTTPS 地址'
  ADMIN_PUBLIC="$(get_tunnel cnb-mcp-admin-tunnel)" || fail '管理后台公网隧道没有生成 HTTPS 地址'

  # 写回公网域名，避免文件下载链接错误地指向 127.0.0.1；同时为 HTTPS 启用 Secure Cookie。
  export MCP_PUBLIC_BASE_URL="$MCP_PUBLIC" ADMIN_PUBLIC_BASE_URL="$ADMIN_PUBLIC" ADMIN_COOKIE_SECURE=1
  write_env MCP_PUBLIC_BASE_URL ADMIN_PUBLIC_BASE_URL ADMIN_COOKIE_SECURE

  # 只重建应用，保持两条隧道容器运行，避免分配的新域名失效。
  "${COMPOSE[@]}" up -d --no-deps --force-recreate mcp-gateway mcp-admin-web

  # 只有实际公网入口也能访问时才声明部署成功。
  remote_ok=0
  for _ in $(seq 1 30); do
    if curl -fsS --max-time 8 "$MCP_PUBLIC/health" >/dev/null 2>&1 &&
       curl -fsS --max-time 8 "$ADMIN_PUBLIC/healthz" >/dev/null 2>&1; then
      remote_ok=1; break
    fi
    sleep 2
  done
  [ "$remote_ok" = 1 ] || fail '隧道已生成但公网健康检查失败；暂不宣称远程可访问'
fi

printf '\n==================== 部署成功 ====================\n'
bash scripts/show-config.sh --mode docker
