"""
tests/test_dashboard_pwa.py — Validação do PWA e Resiliência do Dashboard.

Testa as novas rotas do PWA (/manifest.json, /sw.js, ícones 192 e 512),
a ausência de cache em rotas autenticadas, a invalidação de tokens por revogação,
e o heartbeat ping/pong via WebSocket.
"""
from __future__ import annotations

import json
from pathlib import Path
import pytest
from starlette.testclient import TestClient

from dashboard.server import DashboardServer


@pytest.fixture
def dashboard_client():
    srv = DashboardServer()
    client = TestClient(srv.app)
    return srv, client


def test_manifest_json_route(dashboard_client):
    """Verifica se /manifest.json retorna JSON válido com metadata de PWA instalável."""
    _, client = dashboard_client
    resp = client.get("/manifest.json")
    assert resp.status_code == 200
    assert "application/manifest+json" in resp.headers["content-type"]
    assert "public, max-age=3600" in resp.headers.get("cache-control", "")

    data = resp.json()
    assert data["short_name"] == "JARVIS"
    assert data["start_url"] == "/"
    assert data["display"] == "standalone"
    assert data["background_color"] == "#07090f"
    assert data["theme_color"] == "#07090f"

    icons = data.get("icons", [])
    assert len(icons) >= 2
    sizes = [ic.get("sizes") for ic in icons]
    assert "192x192" in sizes
    assert "512x512" in sizes
    for ic in icons:
        assert "maskable" in ic.get("purpose", "")


def test_service_worker_route(dashboard_client):
    """Verifica se /sw.js é servido com escopo raiz e header Service-Worker-Allowed."""
    _, client = dashboard_client
    resp = client.get("/sw.js")
    assert resp.status_code == 200
    assert "application/javascript" in resp.headers["content-type"]
    assert resp.headers.get("service-worker-allowed") == "/"
    assert "no-cache" in resp.headers.get("cache-control", "")

    sw_content = resp.text
    # Garante regras estritas de não cachear rotas dinâmicas ou autenticadas
    assert "SHELL_ASSETS" in sw_content
    assert "/api/" in sw_content
    assert "/ws" in sw_content
    assert "Authorization" in sw_content
    assert "ticket" in sw_content


def test_static_icons_served(dashboard_client):
    """Verifica se os ícones gerados (192x192 e 512x512) são servidos com sucesso."""
    _, client = dashboard_client
    resp192 = client.get("/static/icon-192.png")
    assert resp192.status_code == 200
    assert resp192.headers["content-type"] == "image/png"
    assert len(resp192.content) > 100

    resp512 = client.get("/static/icon-512.png")
    assert resp512.status_code == 200
    assert resp512.headers["content-type"] == "image/png"
    assert len(resp512.content) > 100


def test_authenticated_endpoints_no_store_and_revocation(dashboard_client):
    """Garante que endpoints protegidos não sofrem cache e que revoke-devices invalida sessões."""
    srv, client = dashboard_client

    # 1. Login para obter token
    pin = srv.new_key()
    login_resp = client.post("/login", json={"pin": pin})
    assert login_resp.status_code == 200
    token = login_resp.json()["token"]

    auth_header = {"Authorization": f"Bearer {token}"}

    # 2. Endpoint /api/files deve responder com headers anti-cache
    files_resp = client.get("/api/files", headers=auth_header)
    assert files_resp.status_code == 200
    cache_ctrl = files_resp.headers.get("cache-control", "")
    assert "no-store" in cache_ctrl

    # 3. Revogar dispositivos (/api/revoke-devices)
    revoke_resp = client.post("/api/revoke-devices", headers=auth_header)
    assert revoke_resp.status_code == 200
    assert revoke_resp.json()["ok"] is True
    assert "no-store" in revoke_resp.headers.get("cache-control", "")

    # 4. Token anterior agora DEVE ser recusado com 401
    expired_resp = client.get("/api/files", headers=auth_header)
    assert expired_resp.status_code == 401


def test_websocket_ping_pong_heartbeat(dashboard_client):
    """Garante que o WebSocket responde ao frame heartbeat de ping com pong."""
    srv, client = dashboard_client
    pin = srv.new_key()
    login_resp = client.post("/login", json={"pin": pin})
    token = login_resp.json()["token"]
    ticket = srv._create_ticket(token, scope="ws")

    with client.websocket_connect(f"/ws?ticket={ticket}") as ws:
        # Envia heartbeat ping
        ws.send_text(json.dumps({"type": "ping"}))

        # Lê mensagens até encontrar o pong (já que o server reenvia histórico inicial)
        found_pong = False
        for _ in range(10):
            reply = ws.receive_json()
            if reply.get("type") == "pong":
                found_pong = True
                break
        assert found_pong is True
