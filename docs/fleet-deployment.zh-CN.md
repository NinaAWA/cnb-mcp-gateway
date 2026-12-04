# V1.2 多节点部署与固定域名

## 能力边界

V1.2 增加：
- Cloudflare Named Tunnel 的 Compose 运行配置（token-file，不把 Tunnel Token 放在命令行参数）。
- 每个节点独立 HMAC 心跳密钥，心跳采用时间戳签名与 90 秒防重放窗口。
- 中央 Admin Web 节点列表、在线/离线状态、最近心跳历史和 CPU/内存概览。
- 心跳代理只主动出站，不开放远程命令接口。
- 中央节点注册密钥只在中央 .env 中保存，UI 不返回密钥。

V1.2 尚不实现跨节点审计明细复制、远程 shell、远程重启、自动升级或多租户权限。各节点仍保留本地审计数据库。

## Cloudflare 配置

每台节点创建一个独立的 remotely-managed Named Tunnel。不要把同一个 Tunnel Token 复制给不同服务器。

在 Cloudflare Zero Trust → Networks → Tunnels → 对应 Tunnel → Published application routes 中配置：

| Hostname | Service |
|---|---|
| mcp-a.example.com | http://mcp-gateway:8765 |
| admin-a.example.com | http://mcp-admin-web:8788 |

每个节点使用自己的 hostname。一个 Tunnel 可配置多个 hostname route。对 admin-* 创建 Cloudflare Access Self-hosted Application，限制为你的身份，并启用 MFA。MCP hostname 保留应用层 Bearer/OAuth 鉴权。

## 节点服务器配置

先克隆本仓库并进入项目目录。创建 .env，设置该节点的 MCP_TOKEN、ADMIN_PASSWORD、ADMIN_SESSION_SECRET，以及正常运行所需的 Git / 工作目录配置。

在 shell 中设置 FLEET_NODE_ID、FLEET_NODE_NAME、FLEET_NODE_TOKEN、FLEET_CONTROL_URL=https://admin.example.com 和 CF_TUNNEL_TOKEN。节点密钥应为中央生成的 64 位随机十六进制值。

执行：

\`\`\`bash
bash scripts/deploy-fleet-node.sh
\`\`\`

该脚本不会覆盖现有 .env。Cloudflare Token 会写入 secrets/cloudflare-tunnel-token（目录 700、文件 600），该文件应加入 .gitignore。

## 中央管理服务器

中央服务器运行本项目的 Admin Web。将所有节点 ID 与各自密钥映射写入中央 .env：

\`\`\`bash
FLEET_NODE_TOKENS={"agent-a":"<agent-a-64-hex>","agent-b":"<agent-b-64-hex>"}
FLEET_DB_PATH=/data/audit/fleet.db
FLEET_OFFLINE_AFTER_SECONDS=90
\`\`\`

重新创建中央 Admin Web：

\`\`\`bash
docker compose up -d --force-recreate mcp-admin-web
\`\`\`

浏览器登录中央后台，进入「多 Agent 节点」。默认心跳周期 30 秒，超过 90 秒未收到有效心跳标记为离线。中央库独立存放于 fleet.db，与本机审计库分离。

生成 64 位随机密钥：openssl rand -hex 32。相同节点密钥必须在中央映射和节点 FLEET_NODE_TOKEN 中一致，不同节点必须使用不同密钥。

## 验收

\`\`\`bash
docker compose -f docker-compose.yml -f docker-compose.fleet.yml config --quiet
python -m pytest tests/test_fleet.py -q
docker compose ps
docker compose logs --tail=80 fleet-agent cloudflared-named
\`\`\`

验证：未登录访问 /api/fleet/nodes 返回 401；错误签名返回 401；有效心跳返回 200；重放旧心跳返回 409；浏览器「多 Agent 节点」显示节点状态与心跳历史。

## 安全说明

- Tunnel Token、节点 HMAC 密钥与 MCP Bearer Token 是三种不同凭据，不可复用。
- 心跳签名只证明节点持有共享密钥；它不是远程执行授权。
- fleet-agent 没有监听端口，不接受中央命令。
- Admin Web 仍需独立管理员认证；Cloudflare Access 是额外访问边界，不替代应用认证。
- 当前系统指标来自网关容器可见的视图，不应标注为宿主机全机指标。
