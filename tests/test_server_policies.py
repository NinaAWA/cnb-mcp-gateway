"""网关策略回归测试：在不导入 fastmcp 等运行依赖的前提下提取纯策略函数。

用 AST 提取 docker/server.py 中的分类、白名单、OAuth 与令牌函数，避免为了
跑单元测试而启动整套服务；CI 与本地都可独立执行。
"""
from __future__ import annotations

import ast
import base64
import hashlib
import hmac
import re
import sys
import time
import unittest
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SOURCE = (ROOT / "docker" / "server.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
WANTED = {
    "_normalize", "_classify", "CATASTROPHIC_PATTERNS", "DESTRUCTIVE_PATTERNS",
    "_prefix_allowed", "_redirect_allowed", "_token_valid", "_prune_oauth_state",
    "_oauth_token_signature", "_issue_access_token", "_signed_token_valid",
    "_path_token_target", "_is_path_token_discovery", "_derived_path_token",
    "_oauth_disabled_for_host", "_is_oauth_endpoint", "_redact_denied_path",
    "TOKEN_TTL",
}


def _load_policies():
    chunks = []
    for node in TREE.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            name = node.name
        elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
        else:
            continue
        if name in WANTED:
            chunks.append(ast.get_source_segment(SOURCE, node))
    namespace = {
        "re": re, "time": time, "hmac": hmac, "urllib": urllib,
        "hashlib": hashlib, "base64": base64,
        "TOKEN": "unit-test-token", "DENY_PREFIXES": [], "REQUIRE_CONFIRM": [],
        "ALLOWED_PREFIXES": [], "ISSUED_TOKENS": {}, "AUTH_CODES": {},
        "OAUTH_ENABLED": True, "OAUTH_DISABLED_HOSTS": set(),
        "PATH_TOKEN_EPOCH": "1", "ALLOW_MASTER_PATH_TOKEN": True,
    }
    exec(compile("\n".join(chunks), "server-policies", "exec"), namespace)  # noqa: S102
    return namespace


NS = _load_policies()


class TestCommandClassification(unittest.TestCase):
    def test_git_deletion_is_hard_denied(self):
        commands = [
            "git branch -D main", "git branch -d feature/x", "git branch -m main old",
            "git push origin --delete main", "git push origin :main",
            "git push origin main:", "git update-ref -d refs/heads/main",
            "git worktree remove --force /workspace/wt", "git remote prune origin",
            "git fetch --prune", "git symbolic-ref --delete HEAD", "rm -rf .git",
        ]
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(NS["_classify"](command), "catastrophic")

    def test_normal_work_is_not_blocked(self):
        for command in ["git status", "git commit -am 'exp'", "git switch main",
                        "git push origin main", "git branch -a", "python train.py"]:
            with self.subTest(command=command):
                self.assertEqual(NS["_classify"](command), "normal")
        self.assertEqual(NS["_classify"]("git push --force origin main"), "destructive")
        self.assertEqual(NS["_classify"]("git reset --hard"), "destructive")

    def test_allowlist(self):
        NS["ALLOWED_PREFIXES"] = ["git", "python"]
        try:
            self.assertTrue(NS["_prefix_allowed"]("git status"))
            self.assertFalse(NS["_prefix_allowed"]("curl https://example.com"))
        finally:
            NS["ALLOWED_PREFIXES"] = []

    def test_empty_allowlist_is_default_admin_mode(self):
        """v1.1：MCP_ALLOWED_PREFIXES 降级为可选的收紧开关，留空即放行全部命令。"""
        NS["ALLOWED_PREFIXES"] = []
        for command in ["apt-get update", "docker ps", "bash -c 'echo ok'",
                        "python3 train.py", "git status"]:
            with self.subTest(command=command):
                self.assertTrue(NS["_prefix_allowed"](command))


class TestOAuthPolicies(unittest.TestCase):
    def test_redirect_uri(self):
        allowed = NS["_redirect_allowed"]
        self.assertTrue(allowed("https://client.example/cb", []))
        self.assertTrue(allowed("http://127.0.0.1:8080/cb", []))
        self.assertFalse(allowed("http://evil.example/cb", []))
        self.assertFalse(allowed("myapp://callback", []))
        self.assertTrue(allowed("myapp://callback", ["myapp://callback"]))
        self.assertFalse(allowed("https://client.example/cb", ["https://other.example/cb"]))
        self.assertFalse(allowed("https://user:pass@client.example/cb", []))
        self.assertFalse(allowed("", ["https://client.example/cb"]))

    def test_token_validation_and_expiry(self):
        valid = NS["_token_valid"]
        NS["ISSUED_TOKENS"].clear()
        self.assertTrue(valid("unit-test-token"))
        self.assertFalse(valid("wrong-token"))
        self.assertFalse(valid(""))
        NS["ISSUED_TOKENS"]["expired"] = time.time() - 1
        self.assertFalse(valid("expired"))
        self.assertNotIn("expired", NS["ISSUED_TOKENS"])
        NS["ISSUED_TOKENS"]["fresh"] = time.time() + 60
        self.assertTrue(valid("fresh"))
        NS["ISSUED_TOKENS"].clear()

    def test_stateless_signed_token_survives_restart(self):
        # 签发后清空全部内存状态（模拟容器重启 / 环境重建），令牌仍应有效。
        tok, expires_in = NS["_issue_access_token"]()
        self.assertGreater(expires_in, 0)
        NS["ISSUED_TOKENS"].clear()
        NS["AUTH_CODES"].clear()
        self.assertTrue(NS["_token_valid"](tok))
        # 同一天重复授权拿到同一个令牌（固定授权码）。
        tok2, _ = NS["_issue_access_token"]()
        self.assertEqual(tok, tok2)
        # 篡改签名 / 过期时间、伪造格式都不通过。
        head, exp, sig = tok.split(".")
        self.assertFalse(NS["_token_valid"](f"{head}.{exp}.{'A' * len(sig)}"))
        self.assertFalse(NS["_token_valid"](f"{head}.{int(exp) + 86400}.{sig}"))
        past = int(time.time()) - 86400
        expired = f"v1.{past}.{NS['_oauth_token_signature'](past)}"
        self.assertFalse(NS["_token_valid"](expired))
        self.assertFalse(NS["_token_valid"]("v1.notanint.abc"))
        self.assertFalse(NS["_token_valid"]("v2.123.abc"))

    def test_path_token_entry(self):
        target = NS["_path_token_target"]
        self.assertEqual(target("/unit-test-token/mcp"), "/mcp")
        self.assertIsNone(target("/wrong-token/mcp"))
        self.assertIsNone(target("/mcp"))
        self.assertIsNone(target("/unit-test-token/other"))
        self.assertIsNone(target("/unit-test-token/mcp/extra"))
        self.assertIsNone(target("//mcp"))
        self.assertIsNone(target(""))

    def test_path_token_discovery_not_oauth(self):
        is_disc = NS["_is_path_token_discovery"]
        self.assertTrue(is_disc("/.well-known/oauth-protected-resource/abc/mcp"))
        self.assertTrue(is_disc("/.well-known/oauth-authorization-server/abc/mcp"))
        self.assertFalse(is_disc("/.well-known/oauth-protected-resource"))
        self.assertFalse(is_disc("/.well-known/oauth-protected-resource/mcp"))
        self.assertFalse(is_disc("/.well-known/oauth-protected-resource/abc/other"))
        self.assertFalse(is_disc("/abc/mcp"))

    def test_derived_path_token_and_trailing_slash(self):
        pt = NS["_derived_path_token"]()
        self.assertEqual(len(pt), 32)
        self.assertNotEqual(pt, NS["TOKEN"])
        self.assertEqual(NS["_path_token_target"](f"/{pt}/mcp"), "/mcp")
        self.assertEqual(NS["_path_token_target"](f"/{pt}/mcp/"), "/mcp")
        self.assertTrue(NS["_is_path_token_discovery"](
            f"/.well-known/oauth-protected-resource/{pt}/mcp/"))
        self.assertTrue(NS["_is_path_token_discovery"](
            f"/.well-known/openid-configuration/{pt}/mcp"))
        tok, _ = NS["_issue_access_token"]()
        head, exp, sig = tok.split(".")
        self.assertFalse(NS["_token_valid"](f"{head}.+{exp}.{sig}"))
        self.assertFalse(NS["_token_valid"](f"{head}.0{exp}.{sig}"))

    def test_oauth_disabled_host_and_path_redaction(self):
        NS["OAUTH_DISABLED_HOSTS"] = {"mcp-direct.example.com"}
        try:
            self.assertTrue(NS["_oauth_disabled_for_host"]("mcp-direct.example.com"))
            self.assertTrue(NS["_oauth_disabled_for_host"]("mcp-direct.example.com:443"))
            self.assertFalse(NS["_oauth_disabled_for_host"]("cloud-mcp.example.com"))
            self.assertTrue(NS["_is_oauth_endpoint"]("/.well-known/oauth-protected-resource"))
            self.assertTrue(NS["_is_oauth_endpoint"]("/.well-known/openid-configuration"))
            self.assertTrue(NS["_is_oauth_endpoint"]("/authorize"))
            self.assertFalse(NS["_is_oauth_endpoint"]("/mcp"))
        finally:
            NS["OAUTH_DISABLED_HOSTS"] = set()
        redacted = NS["_redact_denied_path"](
            f"/.well-known/oauth-protected-resource/{NS['TOKEN']}/mcp/")
        self.assertNotIn(NS["TOKEN"], redacted)

    def test_oauth_state_pruning(self):
        NS["AUTH_CODES"]["expired"] = {"expires": time.time() - 1}
        NS["AUTH_CODES"]["fresh"] = {"expires": time.time() + 60}
        NS["ISSUED_TOKENS"]["old"] = time.time() - 1
        NS["_prune_oauth_state"]()
        self.assertNotIn("expired", NS["AUTH_CODES"])
        self.assertIn("fresh", NS["AUTH_CODES"])
        self.assertNotIn("old", NS["ISSUED_TOKENS"])
        NS["AUTH_CODES"].clear()


if __name__ == "__main__":
    unittest.main(verbosity=2)
