# CNB MCP Gateway V1.2：固定域名与双 Agent 部署

## 1. 本部署拓扑

本方案按用户选择的“独立中央后台 + 两台 Agent”部署，实际需要 **3 台云服务器**：

| 服务器 | 节点 ID | 固定域名 | Cloudflare Tunnel 上游 |
|---|---|---|---|
| 中央管理服务器 | central | `admin.2004123.xyz` | `http://mcp-admin-web:8788` |
| Agent A | `agent-a` | `mcp-a.2004123.xyz` | `http://mcp-gateway:8765` |
| Agent B | `agent-b` | `mcp-b.2004123.xyz` | `http://mcp-gateway:8765` |

每台服务器使用自己的 remotely-managed Named Tunnel 和 Token。域名由 Cloudflare Tunnel 的 Published application route 绑定，不使用 Quick Tunnel。重启 Docker 或服务器不会重新生成 hostname。三台服务器都必须启用 NTP/系统时间同步；心跳签名采用 90 秒时间窗口，明显时钟偏差会导致 401。

中央后台只收集节点心跳、服务健康和经过筛选的系统指标；**V1.2 不复制两台 Agent 的完整审计数据库，也不提供中央远程 shell、重启或升级命令**。每台节点的 MCP API 仍由自己的 Bearer Token / OAuth 保护。

如果你实际只有两台服务器，当前选择的“独立中央后台”与服务器数量不一致：需把中央后台与 Agent A 合并部署，或增加第三台中央服务器。不要在未调整拓扑前直接执行三机方案。

## 2. Cloudflare 前置配置

确认 `2004123.xyz` 已添加到同一个 Cloudflare 账户，且域名 DNS 已由 Cloudflare 管理。

在 Cloudflare Zero Trust → Networks → Tunnels 中创建三个 remotely-managed Tunnel：

- `cnb-central-admin`
- `cnb-agent-a`
- `cnb-agent-b`

分别复制三个 Tunnel Token。不要跨服务器复用同一个 Tunnel Token。

### Published application routes

在对应 Tunnel 中分别添加：

| Tunnel | Hostname | Service |
|---|---|---|
| cnb-central-admin | `admin.2004123.xyz` | `http://mcp-admin-web:8788` |
| cnb-agent-a | `mcp-a.2004123.xyz` | `http://mcp-gateway:8765` |
| cnb-agent-b | `mcp-b.2004123.xyz` | `http://mcp-gateway:8765` |

Cloudflare 会为这些 hostname 建立相应 DNS 路由。不要在节点服务器上另行启动 Quick Tunnel。

### Cloudflare Access：管理员与机器心跳分开授权

创建两个 Self-hosted Access Application：

**A. 管理员应用**

- Domain：`admin.2004123.xyz`
- Action：Allow
- Include：只允许你的登录邮箱或专用 IdP 用户组
- Require：MFA
- 不要设置 Everyone Allow 或 Bypass

若使用支持 MFA claim 的 IdP，可在 Access policy 中 Require Authentication Method = MFA。若使用不提供 MFA claim 的登录方式，改用 Cloudflare Access Independent MFA。

**B. 心跳 API 应用**

- Domain：`admin.2004123.xyz`
- Path：`/api/fleet/heartbeat`
- Action：Service Auth
- Include：Agent A 与 Agent B 各自的 Service Token
- 不要使用 Bypass

更具体的 path application 会优先于根域名策略，因此浏览器管理页面走邮箱 + MFA，Agent 心跳走 Service Token。为 A、B 分别创建独立 Service Token；节点脚本会分别要求输入 Client ID 和 Client Secret。

Service Token 的 HTTP 请求头由 Agent 自动添加：

- `CF-Access-Client-Id`
- `CF-Access-Client-Secret`

服务端还会校验独立的节点 HMAC 密钥和时间戳；Cloudflare Access 认证不能替代应用层签名。

## 3. 先部署中央管理服务器

在中央服务器终端执行。若服务器已有仓库目录，会切换到本 PR 分支；否则克隆新目录：

```bash
DEST=/workspace/mcp-gateway-central
BRANCH=feat/fixed-tunnel-fleet-v1.2
if [ -d "$DEST/.git" ]; then
  git -C "$DEST" fetch origin "$BRANCH" &&
  git -C "$DEST" checkout -B "$BRANCH" "origin/$BRANCH"
else
  git clone --branch "$BRANCH" --single-branch \
    https://github.com/NinaAWA/cnb-mcp-gateway.git "$DEST"
fi
cd "$DEST"
bash scripts/deploy-fleet-central.sh
```

脚本会：

1. 交互式读取中央 Named Tunnel Token，并以 `0600` 权限写入 `secrets/cloudflare-tunnel-token`。
2. 首次生成 `agent-a`、`agent-b` 两个不同的 256-bit HMAC 密钥，写入 `secrets/fleet-node-tokens.json`。
3. 通过 Docker Secret 将节点密钥映射挂载到 Admin Web，不把密钥放进 `.env` 或容器环境变量。
4. 启动中央 Admin Web 和独立 Named Tunnel。
5. 在终端显示两条节点密钥。请分别保存并只粘贴到对应节点的部署提示中。

中央管理员应用地址：`https://admin.2004123.xyz`。

管理员应用仍保留项目自身登录认证；密码可在中央服务器本机查看：

```bash
docker exec cnb-mcp-admin-web cat /data/audit/.admin_password
```

不要把密码或节点密钥发到聊天、工单或 Git 仓库。

## 4. 部署 Agent A

先在 Cloudflare 创建 `cnb-agent-a` 的 Tunnel route 和专属 Access Service Token。

在 Agent A 服务器执行：

```bash
DEST=/workspace/mcp-gateway-v11
BRANCH=feat/fixed-tunnel-fleet-v1.2
if [ -d "$DEST/.git" ]; then
  git -C "$DEST" fetch origin "$BRANCH" &&
  git -C "$DEST" checkout -B "$BRANCH" "origin/$BRANCH"
else
  git clone --branch "$BRANCH" --single-branch \
    https://github.com/NinaAWA/cnb-mcp-gateway.git "$DEST"
fi
cd "$DEST"
FLEET_NODE_ID=agent-a bash scripts/deploy-fleet-node.sh
```

按提示输入：

- 中央服务器输出的 `agent-a` HMAC 密钥
- Agent A 的 Cloudflare Named Tunnel Token
- Agent A 专属 Access Service Token Client ID
- Agent A 专属 Access Service Token Client Secret

脚本会把秘密写入本机 `secrets/` 文件，权限为 `0600`，不会写入 `.env`。脚本不会删除审计卷或文件卷。

## 5. 部署 Agent B

在 Agent B 服务器执行同样流程，但将最后一行改为：

```bash
FLEET_NODE_ID=agent-b bash scripts/deploy-fleet-node.sh
```

输入中央服务器输出的 `agent-b` HMAC 密钥、Agent B 自己的 Tunnel Token 和 Agent B 自己的 Access Service Token。

## 6. 宿主机 Docker 权限

节点脚本会询问是否允许 MCP 容器控制宿主机 Docker。

- 选择 N（默认）：不挂载 `/var/run/docker.sock`，安全边界更小。
- 选择 Y：叠加 `docker-compose.host-docker.yml`。Docker socket 的写权限实质上等价于宿主机 root，容器可能挂载宿主机目录或启动特权容器。

这不是普通的监控权限。只有你明确需要通过 MCP 操作宿主机 Docker 时才选 Y。

## 7. 验收

中央服务器：

```bash
docker compose -p cnb-mcp-central \
  -f docker-compose.yml -f docker-compose.central.yml ps
docker compose -p cnb-mcp-central \
  -f docker-compose.yml -f docker-compose.central.yml logs --tail=100 cloudflared-central mcp-admin-web
```

Agent A / B：

```bash
docker compose -p mcp-gateway-v11 \
  -f docker-compose.yml -f docker-compose.fleet.yml ps
docker compose -p mcp-gateway-v11 \
  -f docker-compose.yml -f docker-compose.fleet.yml logs --tail=100 fleet-agent cloudflared-named
```

预期结果：

- `https://admin.2004123.xyz` 先经过 Cloudflare Access，再显示项目自身登录页。
- 登录后打开“多 Agent 节点”，应显示 `agent-a`、`agent-b`。
- 正常心跳周期为 30 秒；超过 90 秒未收到有效心跳时标记为离线。
- MCP 客户端分别连接 `https://mcp-a.2004123.xyz/mcp` 与 `https://mcp-b.2004123.xyz/mcp`，并继续使用各自节点的 Bearer Token。
- 无效 HMAC 返回 401；时间戳过期返回 401；重复/旧心跳返回 409；未登录读取节点列表返回 401。

## 8. 重要限制与运维

- 中央数据库 `fleet.db` 与每台 Agent 的本地审计数据库分开保存。
- 心跳只上报 CPU、内存、磁盘摘要、进程数、运行时长和 GPU 是否可见；不会上传命令参数、进程列表或完整 Docker 容器列表。
- 节点 HMAC 密钥与 Access Service Token 是不同凭据，不可互换。
- 轮换节点 HMAC 密钥时，先更新中央 `secrets/fleet-node-tokens.json` 中对应节点值，再更新该节点 `secrets/fleet-node-token`，并重建中央 Admin Web 与对应 Agent。
- 轮换 Tunnel Token 时，更新相应服务器的 `secrets/cloudflare-tunnel-token` 并重建对应 cloudflared 服务。
- `secrets/`、`.env`、审计卷和文件卷不得提交到 Git。
- V1.2 不会从中央后台向 Agent 发送远程命令；这降低了控制面被攻破后横向控制两台机器的风险。
