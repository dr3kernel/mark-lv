import time
import base64
import secrets
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives import padding as sym_pad
from starlette.testclient import TestClient

from memory.config_manager import (
    get_dashboard_lan_enabled,
    save_dashboard_lan_enabled,
)
from dashboard.server import (
    DashboardServer,
    _bind_host,
    _ensure_network_access,
    _derive_key,
    _SESSION_TOKEN_TTL,
    _DEVICE_TOKEN_TTL,
)


def _encrypt_cbc(aes_key: bytes, plaintext: str) -> str:
    iv = secrets.token_bytes(16)
    padder = sym_pad.PKCS7(128).padder()
    padded = padder.update(plaintext.encode("utf-8")) + padder.finalize()
    enc = Cipher(algorithms.AES(aes_key), modes.CBC(iv)).encryptor()
    ct = enc.update(padded) + enc.finalize()
    return base64.b64encode(iv + ct).decode("utf-8")


def test_bind_host_default_and_with_flag():
    """Verify _bind_host is 127.0.0.1 by default, and 0.0.0.0 only when flag is True."""
    assert not get_dashboard_lan_enabled()
    assert _bind_host() == "127.0.0.1"

    srv = DashboardServer()
    assert "127.0.0.1" in srv.get_url()
    assert "127.0.0.1" in srv.get_manual_url()

    save_dashboard_lan_enabled(True)
    assert get_dashboard_lan_enabled()
    assert _bind_host() == "0.0.0.0"

    srv_lan = DashboardServer()
    assert srv_lan._ip in srv_lan.get_url()
    assert srv_lan._ip in srv_lan.get_manual_url()


def test_login_rate_limiting_and_unblock(monkeypatch):
    """Verify 5 failed attempts generate 429 for 300s, then unblock."""
    srv = DashboardServer()
    client = TestClient(srv.app)

    # 5 failed login attempts -> all 401
    for _ in range(5):
        resp = client.post("/login", json={"pin": "WRONG1"})
        assert resp.status_code == 401

    # 6th attempt -> 429 Too Many Requests
    resp6 = client.post("/login", json={"pin": "WRONG1"})
    assert resp6.status_code == 429
    assert "Too many failed attempts" in resp6.json()["error"]

    # Advance time by 301 seconds -> should be unblocked
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 301)

    resp_after = client.post("/login", json={"pin": "WRONG1"})
    # Back to 401 (not 429)
    assert resp_after.status_code == 401


def test_auto_login_rate_limiting(monkeypatch):
    """Verify auto-login endpoint also enforces the 5-failure limit."""
    srv = DashboardServer()
    client = TestClient(srv.app)

    for _ in range(5):
        resp = client.get("/auto-login?key=BADKEY")
        assert resp.status_code == 401

    resp6 = client.get("/auto-login?key=BADKEY")
    assert resp6.status_code == 429


def test_session_token_expiration(monkeypatch):
    """Verify session token expires after 12 hours."""
    srv = DashboardServer()
    client = TestClient(srv.app)

    key = srv.new_key()
    resp = client.post("/login", json={"pin": key})
    assert resp.status_code == 200
    token = resp.json()["token"]

    # Token works initially
    resp_cmd = client.post(
        "/api/wake",
        headers={"Authorization": f"Bearer {token}"}
    )
    assert resp_cmd.status_code == 200

    # Advance time by 12h + 1s -> expired
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + _SESSION_TOKEN_TTL + 1)

    resp_expired = client.post(
        "/api/wake",
        headers={"Authorization": f"Bearer {token}"}
    )
    assert resp_expired.status_code == 401


def test_device_token_expiration(monkeypatch):
    """Verify persistent device token expires after 30 days."""
    srv = DashboardServer()
    client = TestClient(srv.app)

    key = srv.new_key()
    resp = client.get(f"/auto-login?key={key}")
    assert resp.status_code == 200

    # Extract device token from HTML
    import re
    match = re.search(r"localStorage\.setItem\('jarvis_device_token','([^']+)'\)", resp.text)
    assert match is not None
    dev_tok = match.group(1)

    # Re-login with device token works
    dev_login = client.post("/api/device-login", json={"device_token": dev_tok})
    assert dev_login.status_code == 200
    assert dev_login.json()["ok"] is True

    # Advance time by 30 days + 1s -> expired
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + _DEVICE_TOKEN_TTL + 1)

    dev_login_exp = client.post("/api/device-login", json={"device_token": dev_tok})
    assert dev_login_exp.status_code == 401


def test_ensure_network_access_no_calls_when_lan_disabled(monkeypatch):
    """When dashboard_lan_enabled is False, neither netsh nor ShellExecuteW is called."""
    import subprocess
    import ctypes

    called_subprocess = []
    called_shell = []

    def fake_run(*args, **kwargs):
        called_subprocess.append(args)
        raise AssertionError("subprocess.run should NOT be called when LAN is disabled")

    monkeypatch.setattr(subprocess, "run", fake_run)

    if hasattr(ctypes, "windll"):
        def fake_shell(*args, **kwargs):
            called_shell.append(args)
            raise AssertionError("ShellExecuteW should NOT be called when LAN is disabled")
        monkeypatch.setattr(ctypes.windll.shell32, "ShellExecuteW", fake_shell, raising=False)

    # Ensure flag is False
    assert not get_dashboard_lan_enabled()
    _ensure_network_access(8000)

    assert len(called_subprocess) == 0
    assert len(called_shell) == 0


def test_command_endpoint_plaintext_and_enc():
    """Verify /api/command accepts both plaintext and encrypted payloads."""
    srv = DashboardServer()
    client = TestClient(srv.app)

    key = srv.new_key()
    login_resp = client.post("/login", json={"pin": key})
    token = login_resp.json()["token"]

    # 1. Plaintext command
    resp_text = client.post(
        "/api/command",
        headers={"Authorization": f"Bearer {token}"},
        json={"text": "hello jarvis"}
    )
    assert resp_text.status_code == 200
    assert resp_text.json()["ok"] is True

    # 2. Encrypted command
    aes_key = _derive_key(key)
    enc_payload = _encrypt_cbc(aes_key, "secret command")
    resp_enc = client.post(
        "/api/command",
        headers={"Authorization": f"Bearer {token}"},
        json={"enc": enc_payload}
    )
    assert resp_enc.status_code == 200
    assert resp_enc.json()["ok"] is True
