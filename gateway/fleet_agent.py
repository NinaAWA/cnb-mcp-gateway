"""Outbound-only heartbeat agent for a CNB MCP Gateway node.

The agent sends signed health/metric snapshots. It never accepts commands or
opens a listening port. Credentials are read from mounted secret files.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

GATEWAY_URL = os.environ.get("FLEET_GATEWAY_URL", "http://mcp-gateway:8765").rstrip("/")
ADMIN_URL = os.environ.get("FLEET_ADMIN_URL", "http://mcp-admin-web:8788").rstrip("/")
AUDIT_TOKEN_FILE = "/data/audit/.mcp_token"


def _read_secret(env_name: str, file_env_name: str) -> str:
    value = os.environ.get(env_name, "").strip()
    if value:
        return value
    secret_file = os.environ.get(file_env_name, "").strip()
    if not secret_file:
        return ""
    try:
        return Path(secret_file).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _mcp_token() -> str:
    token = os.environ.get("MCP_TOKEN", "").strip()
    if token:
        return token
    try:
        return Path(AUDIT_TOKEN_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _get_json(url: str, token: str = "", timeout: float = 5.0) -> dict[str, Any]:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read(256_001).decode("utf-8"))
    return data if isinstance(data, dict) else {}


def _endpoint(control_url: str) -> str:
    parsed = urlsplit(control_url)
    if parsed.scheme != "https" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("FLEET_CONTROL_URL must use HTTPS")
    if not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("invalid FLEET_CONTROL_URL")
    path = parsed.path.rstrip("/")
    if path.endswith("/api/fleet/heartbeat"):
        return control_url.rstrip("/")
    return control_url.rstrip("/") + "/api/fleet/heartbeat"


def _compact_metrics(metrics: dict[str, Any]) -> dict[str, Any]:
    memory = metrics.get("memory") if isinstance(metrics.get("memory"), dict) else {}
    disks = metrics.get("disks") if isinstance(metrics.get("disks"), list) else []
    gpu = metrics.get("gpu") if isinstance(metrics.get("gpu"), dict) else {}
    return {
        "cpu_percent": metrics.get("cpu_percent"),
        "cpu_cores": metrics.get("cpu_cores"),
        "memory": {
            "percent": memory.get("percent"),
            "total_mb": memory.get("total_mb"),
            "used_mb": memory.get("used_mb"),
        },
        "disks": [
            {
                "mount": str(disk.get("mount", ""))[:80],
                "percent": disk.get("percent"),
                "total_gb": disk.get("total_gb"),
                "used_gb": disk.get("used_gb"),
            }
            for disk in disks[:4] if isinstance(disk, dict)
        ],
        "process_count": metrics.get("process_count"),
        "process_uptime_seconds": metrics.get("process_uptime_seconds"),
        "gpu": {"available": bool(gpu.get("available"))},
    }


def build_heartbeat(node_id: str, node_name: str, node_token: str) -> tuple[bytes, dict[str, str]]:
    sent_at = int(time.time())
    mcp_token = _mcp_token()
    gateway_health: dict[str, Any] = {}
    admin_health: dict[str, Any] = {}
    gateway_metrics: dict[str, Any] = {}

    try:
        gateway_health = _get_json(GATEWAY_URL + "/health")
    except Exception as exc:  # noqa: BLE001
        gateway_health = {"status": "down", "error": type(exc).__name__}
    try:
        admin_health = _get_json(ADMIN_URL + "/healthz")
    except Exception as exc:  # noqa: BLE001
        admin_health = {"status": "down", "error": type(exc).__name__}
    if mcp_token:
        try:
            internal = _get_json(
                GATEWAY_URL + "/internal/metrics", token=mcp_token, timeout=8.0
            )
            candidate = internal.get("metrics")
            if isinstance(candidate, dict):
                gateway_metrics = _compact_metrics(candidate)
            gateway_health.update({
                "uptime_seconds": internal.get("uptime_seconds"),
                "tools_registered": internal.get("tools_registered"),
                "status": internal.get("status", gateway_health.get("status", "unknown")),
            })
        except Exception as exc:  # noqa: BLE001
            gateway_health["metrics_error"] = type(exc).__name__

    payload = {
        "node_id": node_id,
        "node_name": node_name or node_id,
        "hostname": socket.gethostname(),
        "version": os.environ.get("MCP_IMAGE", "source-checkout"),
        "sent_at": sent_at,
        "services": {
            "gateway": {
                "status": gateway_health.get("status", "unknown"),
                "uptime_seconds": gateway_health.get("uptime_seconds"),
                "tools_registered": gateway_health.get("tools_registered"),
            },
            "admin": {
                "status": "ok" if admin_health.get("status") == "ok" else "down",
            },
        },
        "metrics": gateway_metrics,
    }
    body = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
    signature = hmac.new(
        node_token.encode(), str(sent_at).encode() + b"\n" + body, hashlib.sha256
    ).hexdigest()
    headers = {
        "Content-Type": "application/json",
        "X-Fleet-Node": node_id,
        "X-Fleet-Timestamp": str(sent_at),
        "X-Fleet-Signature": signature,
    }
    access_id = os.environ.get("FLEET_ACCESS_CLIENT_ID", "").strip()
    access_secret = _read_secret(
        "FLEET_ACCESS_CLIENT_SECRET", "FLEET_ACCESS_CLIENT_SECRET_FILE"
    )
    if access_id and access_secret:
        headers["CF-Access-Client-Id"] = access_id
        headers["CF-Access-Client-Secret"] = access_secret
    return body, headers


def send_heartbeat() -> None:
    node_id = os.environ.get("FLEET_NODE_ID", "").strip()
    node_name = os.environ.get("FLEET_NODE_NAME", "").strip()
    node_token = _read_secret("FLEET_NODE_TOKEN", "FLEET_NODE_TOKEN_FILE")
    control_url = os.environ.get("FLEET_CONTROL_URL", "").strip()
    if not node_id or len(node_token) < 32 or not control_url:
        raise ValueError(
            "FLEET_NODE_ID, FLEET_NODE_TOKEN_FILE and FLEET_CONTROL_URL are required"
        )
    endpoint = _endpoint(control_url)
    body, headers = build_heartbeat(node_id, node_name, node_token)
    request = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=10.0) as response:
        if response.status not in (200, 201):
            raise RuntimeError(f"central endpoint returned HTTP {response.status}")
        response.read(4096)


def main() -> None:
    interval = max(10, min(int(os.environ.get("FLEET_INTERVAL_SECONDS", "30")), 300))
    node_id = os.environ.get("FLEET_NODE_ID", "").strip() or "unconfigured"
    print(f"[fleet-agent] started node={node_id} interval={interval}s", flush=True)
    while True:
        try:
            send_heartbeat()
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError) as exc:
            print(f"[fleet-agent] heartbeat failed: {type(exc).__name__}", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[fleet-agent] heartbeat failed: {type(exc).__name__}", flush=True)
        time.sleep(interval)


if __name__ == "__main__":
    main()
