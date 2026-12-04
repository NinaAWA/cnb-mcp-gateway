"""Fleet heartbeat registry and signed API tests."""
from __future__ import annotations

import hashlib
import hmac
import json
import time


def test_fleet_store_upsert_offline_and_history(tmp_path):
    from gateway.fleet import FleetStore

    store = FleetStore(str(tmp_path / "fleet.db"))
    payload = {
        "node_id": "agent-a", "node_name": "Agent A", "hostname": "worker-a",
        "version": "v1.2", "sent_at": int(time.time()),
        "services": {"gateway": {"status": "ok"}},
        "metrics": {"cpu_percent": 12.5, "memory": {"percent": 30}},
    }
    assert store.upsert_heartbeat(payload, "10.0.0.2") is True
    nodes = store.nodes(90)
    assert len(nodes) == 1 and nodes[0]["status"] == "online"
    assert nodes[0]["metrics"]["cpu_percent"] == 12.5
    assert len(store.history("agent-a")) == 1
    assert store.upsert_heartbeat(payload, "10.0.0.2") is False


def test_fleet_node_id_validation():
    from gateway.fleet import valid_node_id

    assert valid_node_id("agent-a_01")
    assert not valid_node_id("../agent")
    assert not valid_node_id("agent/a")
    assert not valid_node_id("")


def test_signed_heartbeat_api_and_admin_auth(admin_client, login, monkeypatch, tmp_path):
    from gateway.fleet import reset_fleet_store

    client, _, _ = admin_client
    secret = "a" * 64
    monkeypatch.setenv("FLEET_NODE_TOKENS", json.dumps({"agent-a": secret}))
    monkeypatch.setenv("FLEET_DB_PATH", str(tmp_path / "fleet.db"))
    reset_fleet_store()
    sent_at = int(time.time())
    payload = {
        "node_id": "agent-a", "node_name": "Agent A", "hostname": "host-a",
        "version": "v1.2", "sent_at": sent_at,
        "services": {"gateway": {"status": "ok"}, "admin": {"status": "ok"}},
        "metrics": {"cpu_percent": 10.0},
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    signature = hmac.new(secret.encode(), str(sent_at).encode() + b"\n" + raw,
                         hashlib.sha256).hexdigest()
    headers = {"X-Fleet-Node": "agent-a", "X-Fleet-Timestamp": str(sent_at),
               "X-Fleet-Signature": signature, "Content-Type": "application/json"}
    assert client.post("/api/fleet/heartbeat", content=raw, headers=headers).status_code == 200
    assert client.post("/api/fleet/heartbeat", content=raw,
                       headers={**headers, "X-Fleet-Signature": "0" * 64}).status_code == 401
    assert client.get("/api/fleet/nodes").status_code == 401
    login(client)
    result = client.get("/api/fleet/nodes").json()
    assert result["count"] == 1
    assert result["nodes"][0]["node_id"] == "agent-a"
    assert client.get("/api/fleet/nodes/agent-a/history").json()["history"]
    reset_fleet_store()
