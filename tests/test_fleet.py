"""Fleet registry, signed heartbeat API, and outbound agent tests."""
from __future__ import annotations

import hashlib
import hmac
import json
import time


def _signed_request(secret: str, payload: dict):
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    sent_at = str(payload["sent_at"])
    signature = hmac.new(
        secret.encode(), sent_at.encode() + b"\n" + raw, hashlib.sha256
    ).hexdigest()
    headers = {
        "X-Fleet-Node": payload["node_id"],
        "X-Fleet-Timestamp": sent_at,
        "X-Fleet-Signature": signature,
        "Content-Type": "application/json",
    }
    return raw, headers


def test_fleet_store_upsert_offline_and_history(tmp_path):
    from gateway.fleet import FleetStore

    store = FleetStore(str(tmp_path / "fleet.db"))
    payload = {
        "node_id": "agent-a",
        "node_name": "Agent A",
        "hostname": "worker-a",
        "version": "v1.2",
        "sent_at": int(time.time()),
        "services": {"gateway": {"status": "ok"}},
        "metrics": {"cpu_percent": 12.5, "memory": {"percent": 30}},
    }
    assert store.upsert_heartbeat(payload) is True
    nodes = store.nodes(90)
    assert len(nodes) == 1 and nodes[0]["status"] == "online"
    assert nodes[0]["metrics"]["cpu_percent"] == 12.5
    assert len(store.history("agent-a")) == 1
    assert store.upsert_heartbeat(payload) is False
    stale = {**payload, "sent_at": payload["sent_at"] - 1}
    assert store.upsert_heartbeat(stale) is False


def test_fleet_node_id_validation():
    from gateway.fleet import valid_node_id

    assert valid_node_id("agent-a_01")
    assert not valid_node_id("../agent")
    assert not valid_node_id("agent/a")
    assert not valid_node_id("")


def test_node_tokens_are_loaded_from_secret_file(tmp_path, monkeypatch):
    from gateway.fleet import get_node_secret

    secret_file = tmp_path / "node-tokens.json"
    secret_file.write_text(json.dumps({"agent-a": "a" * 64}), encoding="utf-8")
    monkeypatch.setenv("FLEET_NODE_TOKENS_FILE", str(secret_file))
    monkeypatch.delenv("FLEET_NODE_TOKENS", raising=False)
    assert get_node_secret("agent-a") == "a" * 64
    assert get_node_secret("unknown") is None


def test_signed_heartbeat_api_and_admin_auth(admin_client, login, monkeypatch, tmp_path):
    from gateway.fleet import reset_fleet_store

    client, _, _ = admin_client
    secret = "a" * 64
    secret_file = tmp_path / "node-tokens.json"
    secret_file.write_text(json.dumps({"agent-a": secret}), encoding="utf-8")
    monkeypatch.setenv("FLEET_NODE_TOKENS_FILE", str(secret_file))
    monkeypatch.delenv("FLEET_NODE_TOKENS", raising=False)
    monkeypatch.setenv("FLEET_DB_PATH", str(tmp_path / "fleet.db"))
    reset_fleet_store()

    sent_at = int(time.time())
    payload = {
        "node_id": "agent-a",
        "node_name": "Agent A",
        "hostname": "host-a",
        "version": "v1.2",
        "sent_at": sent_at,
        "services": {"gateway": {"status": "ok"}, "admin": {"status": "ok"}},
        "metrics": {"cpu_percent": 10.0},
    }
    raw, headers = _signed_request(secret, payload)
    assert client.post(
        "/api/fleet/heartbeat", content=raw, headers=headers
    ).status_code == 200
    assert client.post(
        "/api/fleet/heartbeat", content=raw, headers=headers
    ).status_code == 409
    assert client.post(
        "/api/fleet/heartbeat",
        content=raw,
        headers={**headers, "X-Fleet-Signature": "0" * 64},
    ).status_code == 401

    old_payload = {**payload, "sent_at": sent_at - 300}
    old_raw, old_headers = _signed_request(secret, old_payload)
    assert client.post(
        "/api/fleet/heartbeat", content=old_raw, headers=old_headers
    ).status_code == 401

    oversized = b"x" * 64_001
    assert client.post(
        "/api/fleet/heartbeat", content=oversized, headers=headers
    ).status_code == 413

    assert client.get("/api/fleet/nodes").status_code == 401
    assert login(client).status_code == 200
    result = client.get("/api/fleet/nodes").json()
    assert result["count"] == 1
    assert result["nodes"][0]["node_id"] == "agent-a"
    assert client.get("/api/fleet/nodes/agent-a/history").json()["history"]
    reset_fleet_store()


def test_fleet_agent_compacts_metrics_and_adds_access_headers(monkeypatch, tmp_path):
    from gateway import fleet_agent

    access_secret = tmp_path / "access-secret"
    access_secret.write_text("access-secret-value", encoding="utf-8")
    monkeypatch.setattr(fleet_agent, "_mcp_token", lambda: "mcp-test-token")
    monkeypatch.setattr(fleet_agent.socket, "gethostname", lambda: "agent-host")
    monkeypatch.setenv("FLEET_ACCESS_CLIENT_ID", "client-id")
    monkeypatch.setenv("FLEET_ACCESS_CLIENT_SECRET_FILE", str(access_secret))

    def fake_get_json(url, token="", timeout=5.0):
        if url.endswith("/health"):
            return {"status": "ok"}
        if url.endswith("/healthz"):
            return {"status": "ok"}
        if url.endswith("/internal/metrics"):
            assert token == "mcp-test-token"
            return {
                "status": "ok",
                "uptime_seconds": 100,
                "tools_registered": 20,
                "metrics": {
                    "cpu_percent": 15.5,
                    "memory": {"percent": 42.0, "total_mb": 1000, "used_mb": 420},
                    "top_processes": [{"name": "sensitive-process"}],
                    "docker": {"containers": [{"name": "private-container"}]},
                },
            }
        raise AssertionError(url)

    monkeypatch.setattr(fleet_agent, "_get_json", fake_get_json)
    body, headers = fleet_agent.build_heartbeat("agent-a", "Agent A", "b" * 64)
    payload = json.loads(body)
    expected = hmac.new(
        ("b" * 64).encode(),
        headers["X-Fleet-Timestamp"].encode() + b"\n" + body,
        hashlib.sha256,
    ).hexdigest()
    assert headers["X-Fleet-Signature"] == expected
    assert payload["metrics"]["cpu_percent"] == 15.5
    assert "top_processes" not in payload["metrics"]
    assert "docker" not in payload["metrics"]
    assert headers["CF-Access-Client-Id"] == "client-id"
    assert headers["CF-Access-Client-Secret"] == "access-secret-value"
