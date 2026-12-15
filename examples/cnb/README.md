# 在 CNB 云开发环境里用固定域名跑 MCP 网关

目标：打开 CNB 云原生开发环境，网关自动启动在你的固定域名上，
agent 永远连同一个地址、同一把令牌，不用每次复制随机地址和随机密码。

## 一次性设置（只做一次）

### 1. Cloudflare：建命名隧道

在 Cloudflare Zero Trust 后台创建一个命名隧道（Tunnel），复制隧道令牌。
然后给隧道添加 Public Hostname（把 `example.com` 换成你的域名）：

| 子域名 | 转发目标 |
| --- | --- |
| `cloud-mcp.example.com` | `http://mcp-gateway:8765` |
| `cloud-admin.example.com` | `http://mcp-admin-web:8788` |

转发目标写的是 compose 服务名，不要写 `127.0.0.1`。
管理后台不想公开的话，第二行可以不加。

### 2. CNB：把密钥放进密钥仓库

在 CNB 创建一个**密钥仓库**（不是普通仓库），把
[`mcp-gateway.env.yml.example`](./mcp-gateway.env.yml.example) 复制进去，
改名为 `mcp-gateway.env.yml`，填好隧道令牌、两个固定域名、
固定 `MCP_TOKEN` 和固定后台口令（长随机串，如 `openssl rand -hex 32`）。

### 3. 目标仓库：加 .cnb.yml

把 [`cnb.yml.example`](./cnb.yml.example) 复制到你要让 agent 操作的仓库根目录，
改名为 `.cnb.yml`（已有 `.cnb.yml` 就把 `vscode` 流水线合并进去），
把 `imports` 里的地址换成你密钥仓库文件的地址。

## 日常使用

1. 在目标仓库点「云原生开发」打开环境。
2. 等几分钟（首次要构建镜像；WebIDE 打开后就能先用，不用干等）。
3. agent 连 `https://cloud-mcp.example.com/mcp`，
   请求头带 `Authorization: Bearer <你固定的 MCP_TOKEN>`。
   这份配置填一次，以后环境怎么重建都不用改。
4. 管理后台打开 `https://cloud-admin.example.com`，用固定口令登录。

部署日志在流水线的「启动 MCP 网关」阶段里；部署成功后会打印完整连接信息。
在环境终端里随时可重跑部署脚本或查看连接信息：

```bash
bash ~/.local/share/mcp-gateway-v11/scripts/deploy-remote.sh
bash ~/.local/share/mcp-gateway-v11/scripts/show-config.sh --mode docker
```

## 要知道的限制

- CNB 环境最长保持 18 小时，闲置会回收（模板里已把离线保活延长到 4 小时）。
  环境关掉后 agent 就连不上了，重新打开环境即可，地址和令牌不变。
- 审计日志、任务日志、上传文件存在环境内的 Docker 卷里，环境回收后不保留；
  只有代码（`/workspace`）和密钥仓库里的固定配置能跨环境恢复。
- 固定域名是公开可达的，`MCP_TOKEN` 等于远程 shell 钥匙，只给信任的 agent，
  泄露后改密钥仓库里的值并重开环境即可轮换。
