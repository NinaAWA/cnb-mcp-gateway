"""v1.1 交付物静态校验：傻瓜式一键部署、持久化与凭据不入库。"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_one_command_deploy_exists_in_both_readmes():
    for name in ("README.md", "README.zh-CN.md"):
        text = _text(name)
        assert "install-native.sh" in text
        assert "scripts/deploy-docker.sh" in text
        assert "scripts/selfcheck_v11.py" in text
        assert "git clone" in text


def test_env_example_has_all_required_keys_and_no_secrets():
    lines = [line.strip() for line in _text(".env.example").splitlines()]
    required = ("MCP_TOKEN", "ADMIN_PASSWORD", "MCP_PUBLIC_BASE_URL",
                "MCP_ALLOWED_PREFIXES", "MCP_FILE_ROOT", "MCP_TASK_LOG_DIR",
                "MCP_DOCKER_SOCKET", "MCP_FILE_CHUNK_BYTES", "MCP_IMAGE")
    for key in required:
        assert any(line.startswith(key + "=") for line in lines), key
    text = _text(".env.example")
    assert "ghp_" not in text
    assert "REPLACE_WITH_A_LONG_RANDOM_TOKEN" not in text
    assert "MCP_TOKEN=" in lines, "一键部署应允许留空自动生成令牌"
    assert "ADMIN_PASSWORD=" in lines, "一键部署应允许留空自动生成口令"
    assert "MCP_TUNNEL_DISABLED=0" in lines, "默认必须开启公网入口，否则远程客户端只能拿到 127.0.0.1"


def test_selfcheck_waits_for_real_readiness_before_scoring():
    text = _text("scripts/selfcheck_v11.py")
    assert "def wait_ready" in text
    assert "wait_ready()" in text
    assert "未运行任何用例" in text, "未就绪时必须如实报错而不是逐项误判"


def test_compose_persists_files_tasks_and_audit():
    text = _text("docker-compose.yml")
    for marker in ("audit-data:/data/audit", "files-data:/data/files",
                   "MCP_TASK_LOG_DIR=/data/audit/task-logs",
                   "MCP_FILE_ROOT=/data/files", "127.0.0.1",
                   "MCP_PUBLIC_BASE_URL"):
        assert marker in text, marker
    assert "ADMIN_PASSWORD=${ADMIN_PASSWORD:-admin}" not in text
    volumes = text.rsplit("volumes:", 1)[-1]
    assert "audit-data:" in volumes and "files-data:" in volumes


def test_host_docker_override_is_explicitly_opt_in():
    text = _text("docker-compose.host-docker.yml")
    assert "/var/run/docker.sock:/var/run/docker.sock" in text
    assert "MCP_DOCKER_SOCKET=1" in text
    assert "root" in text, "必须写明授权范围等价于宿主机 root"


def test_native_installer_covers_upgrade_rollback_and_git_lfs():
    text = _text("scripts/install-native.sh")
    for marker in ("--upgrade", "--rollback", "git-lfs", "git lfs install",
                   "chmod 600", "MCP_TASK_LOG_DIR", "MCP_FILE_ROOT",
                   "MCP_PUBLIC_BASE_URL", "systemctl"):
        assert marker in text, marker


def test_dockerfile_installs_git_lfs_without_research_deps():
    text = _text("docker/Dockerfile")
    assert "git-lfs" in text
    assert "/usr/bin/git-lfs install --system" in text
    assert "ENV ADMIN_PASSWORD=admin" not in text
    req = _text("docker/requirements.txt").lower()
    for banned in ("torch", "tensorflow", "numpy", "scipy", "transformers"):
        assert banned not in req, f"镜像不应硬编码科研依赖: {banned}"


def test_selfcheck_fixtures_are_ignored():
    ignored = _text(".gitignore")
    assert ".mcp-v11-selfcheck/" in ignored
    assert ".env" in ignored


def test_no_plaintext_pat_in_tracked_sources():
    for path in ("README.md", "README.zh-CN.md", ".env.example",
                 "docker-compose.yml", "docker/entrypoint.sh",
                 "scripts/install-native.sh"):
        assert "ghp_" not in _text(path), f"{path} 不应含明文 PAT"


def test_one_command_deploy_uses_github_main_and_show_config():
    for name in ("README.md", "README.zh-CN.md"):
        text = _text(name)
        assert "https://github.com/NinaAWA/cnb-mcp-gateway.git" in text
        assert "scripts/deploy-docker.sh" in text
        assert "scripts/show-config.sh" in text
        assert "scripts/deploy-docker.sh" in text, "部署文档必须使用统一且安全的安装脚本"
        assert "9266f9f" in text, "必须说明 CNB main 仍是旧提交"
        assert "sudo ./scripts/install-native.sh" not in text
        assert 'docker rm -f "$name"' not in text, "安装文档不能无条件删除同名容器"
        assert "docker compose down -v" not in text, "安装示例不应包含可能删除数据卷的命令"
    example = _text(".env.example")
    assert "https://github.com/NinaAWA/cnb-mcp-gateway.git" in example
    assert "scripts/show-config.sh" in example
    assert "ADMIN_PUBLIC_BASE_URL=" in example
    assert "sudo ./scripts/install-native.sh" not in example


def test_native_installer_prints_config_without_sudo():
    text = _text("scripts/install-native.sh")
    assert "show-config.sh" in text
    assert "--show-config" in text
    assert "sudo ./scripts/install-native.sh" not in text
    assert "请用 sudo 运行" not in text

def test_safe_deploy_refuses_foreign_container_and_never_deletes():
    text = _text("scripts/deploy-docker.sh")
    assert 'com.docker.compose.project' in text
    assert 'Refusing to stop/remove it' in text
    assert 'docker compose config --quiet' in text
    assert 'docker compose up -d --build' in text
    assert 'http://127.0.0.1:8765/health' in text
    assert 'http://127.0.0.1:8788/healthz' in text
    assert 'scripts/show-config.sh --mode docker' in text
    for forbidden in ("docker rm -f", "docker compose down -v", "docker container rm", "docker compose down --remove-orphans"):
        assert forbidden not in text, f"Installer must not delete existing assets: {forbidden}"


def test_cloudflared_uses_official_image_and_rejects_html_payloads():
    dockerfile = _text("docker/Dockerfile")
    runtime = _text("docker-compose.runtime.yml")
    quick = _text("docker-compose.quick-tunnel.yml")
    named = _text("docker-compose.named-tunnel.yml")
    assert "FROM cloudflare/cloudflared:2026.10.7 AS cloudflared-bin" in dockerfile
    assert "COPY --from=cloudflared-bin /usr/local/bin/cloudflared" in dockerfile
    assert "7f454c46" in dockerfile, "必须校验 ELF 文件头"
    assert "/usr/local/bin/cloudflared --version" in dockerfile
    assert "curl -sSL -o /usr/local/bin/cloudflared" not in dockerfile
    # 隧道已从 runtime 拆出：随机/固定二选一叠加，不能同时存在两个公网入口。
    assert "cloudflared" not in runtime.split("services:")[-1]
    assert quick.count("image: cloudflare/cloudflared:2026.10.7") == 2
    assert 'command: ["tunnel", "--url", "http://mcp-gateway:8765"]' in quick
    assert 'command: ["tunnel", "--url", "http://mcp-admin-web:8788"]' in quick
    assert named.count("image: cloudflare/cloudflared:2026.10.7") == 1
    assert 'command: ["tunnel", "run"]' in named
    # 命名隧道令牌经环境变量传入，不出现在 command 里。
    assert "TUNNEL_TOKEN=${CF_TUNNEL_TOKEN:?" in named
    assert '"--token"' not in named


def test_remote_deploy_named_tunnel_mode_is_fixed_and_verified():
    script = _text("scripts/deploy-remote.sh")
    # 固定域名模式由 CF_TUNNEL_TOKEN + MCP_PUBLIC_BASE_URL 触发，缺一报错。
    assert "MODE='named'" in script
    assert "docker-compose.named-tunnel.yml" in script
    assert "docker-compose.quick-tunnel.yml" in script
    assert "缺少 CF_TUNNEL_TOKEN" in script
    assert "缺少 MCP_PUBLIC_BASE_URL" in script
    # 上次随机模式写回的 trycloudflare 地址不能误触发固定模式。
    assert 'case "$MCP_PUBLIC_BASE_URL" in *".trycloudflare.com"*)' in script
    # 固定模式启动前写好 .env，且验收包含带令牌的真实 MCP initialize。
    assert "write_env" in script
    assert '"method":"initialize"' in script
    assert "serverInfo" in script
    # CNB 环境部署目录默认不在 /workspace，避免污染目标仓库。
    assert '[ "${CNB:-}" = "true" ]' in script
    assert "$HOME/.local/share/mcp-gateway-v11" in script
    # 密钥不进命令行参数：.env 写入经环境变量传值。
    assert "os.environ[key]" in script


def test_cnb_workspace_template_autostarts_with_fixed_secrets():
    cnb = _text("examples/cnb/cnb.yml.example")
    assert "keepAliveTimeout: 4h" in cnb, "CNB 默认 10 分钟回收，必须延长离线保活"
    assert "imports:" in cnb, "固定密钥应从 CNB 密钥仓库注入"
    assert "deploy-remote.sh" in cnb
    assert "- docker" in cnb and "name: vscode" in cnb
    secret = _text("examples/cnb/mcp-gateway.env.yml.example")
    for key in ("CF_TUNNEL_TOKEN", "MCP_PUBLIC_BASE_URL", "ADMIN_PUBLIC_BASE_URL",
                "MCP_TOKEN", "ADMIN_PASSWORD"):
        assert key in secret, key
    assert "ghp_" not in secret
    assert "replace-with" in secret, "模板只能放占位符，不能放真实密钥"
    readme = _text("examples/cnb/README.md")
    assert "http://mcp-gateway:8765" in readme
    assert "http://mcp-admin-web:8788" in readme
    assert "18 小时" in readme, "必须说明 CNB 环境最长保持时间"


def test_remote_deploy_preflight_happens_before_removing_old_containers():
    script = _text("scripts/deploy-remote.sh")
    pull = script.index('docker pull "$tunnel_image"')
    check = script.index("docker run --rm --network none")
    build = script.index('"${COMPOSE[@]}" build mcp-gateway')
    stop = script.index('"${COMPOSE[@]}" down --remove-orphans')
    restart = script.index('"${COMPOSE[@]}" up -d --no-build --force-recreate')
    assert pull < check < build < stop < restart
    assert "down -v" not in script, "重建不能删除历史审计与文件数据卷"
    assert "docker rm -f" not in script, "不得跨项目直接删除同名容器"
