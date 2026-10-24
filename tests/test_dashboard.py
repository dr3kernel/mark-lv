from concurrent.futures import ThreadPoolExecutor
import pytest
from starlette.websockets import WebSocketDisconnect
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


def test_websocket_trusted_origin_and_valid_ticket():
    """Verify WebSocket connections (/ws and /ws/phone-audio) succeed with trusted Origin and valid single-use ticket."""
    srv = DashboardServer()
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    # 1. /ws with localhost origin and valid ws ticket
    t1 = srv._create_ticket(token, scope="ws")
    with client.websocket_connect(f"/ws?ticket={t1}", headers={"Origin": "http://localhost:8000"}) as ws:
        _ = ws.receive_json()  # connection greeting/history
        ws.send_json({"type": "ping"})
        pong = ws.receive_json()
        assert pong == {"type": "pong"}

    # 2. /ws with 127.0.0.1 origin and alias port (8001) with fresh ws ticket
    t2 = srv._create_ticket(token, scope="ws")
    with client.websocket_connect(f"/ws?ticket={t2}", headers={"Origin": "https://127.0.0.1:8001"}) as ws:
        _ = ws.receive_json()
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}

    # 3. /ws/phone-audio with trusted origin and fresh phone-audio ticket
    t3 = srv._create_ticket(token, scope="phone-audio")
    with client.websocket_connect(f"/ws/phone-audio?ticket={t3}", headers={"Origin": "http://localhost:8000"}) as ws:
        ws.send_bytes(b"\x00\x01" * 50)


def test_websocket_untrusted_origin_rejected():
    """Verify WebSocket connections with untrusted or spoofed Origin headers are rejected with code 4003,
    and verify that Origin validation occurs before ticket consumption (ticket is preserved)."""
    srv = DashboardServer()
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    untrusted_origins = [
        "http://evil.com:8000",
        "https://attacker.org",
        "http://localhost:3000",        # wrong port (e.g. attacker dev server)
        "http://localhost:8080",
        "null",                         # sandboxed iframe
        "http://evil.com:8000@localhost:8000",
    ]

    for endpoint in ["/ws", "/ws/phone-audio"]:
        scope = "ws" if endpoint == "/ws" else "phone-audio"
        for origin in untrusted_origins:
            ticket = srv._create_ticket(token, scope=scope)
            with pytest.raises(WebSocketDisconnect) as exc_info:
                with client.websocket_connect(f"{endpoint}?ticket={ticket}", headers={"Origin": origin}):
                    pass
            assert exc_info.value.code == 4003, f"Expected 4003 for {origin} on {endpoint}, got {exc_info.value.code}"
            # Critical check: Ticket must NOT have been consumed when Origin was rejected!
            assert ticket in srv._tickets, f"Ticket should NOT be consumed on Origin rejection for {endpoint}"


def test_websocket_ticket_validation_rejection_and_expiration(monkeypatch):
    """Verify WebSocket connections reject missing, invalid, expired, reused, cross-scope tickets and master tokens with code 4001."""
    srv = DashboardServer()
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    trusted_headers = {"Origin": "http://localhost:8000"}

    for endpoint in ["/ws", "/ws/phone-audio"]:
        scope = "ws" if endpoint == "/ws" else "phone-audio"
        other_scope = "phone-audio" if scope == "ws" else "ws"

        # 1. Missing ticket parameter entirely
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect(endpoint, headers=trusted_headers):
                pass
        assert exc_info.value.code == 4001

        # 2. Master token in query string (?token=...) directly -> MUST BE REJECTED with 4001!
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect(f"{endpoint}?token={token}", headers=trusted_headers):
                pass
        assert exc_info.value.code == 4001

        # 3. Invalid ticket
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect(f"{endpoint}?ticket=invalid_tok_12345", headers=trusted_headers):
                pass
        assert exc_info.value.code == 4001

        # 4. Expired ticket (> 30s monotonic)
        ticket_exp = srv._create_ticket(token, scope=scope)
        now_m = time.monotonic()
        monkeypatch.setattr(time, "monotonic", lambda: now_m + 31.0)
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect(f"{endpoint}?ticket={ticket_exp}", headers=trusted_headers):
                pass
        assert exc_info.value.code == 4001
        # Restore monotonic time
        monkeypatch.setattr(time, "monotonic", lambda: now_m)

        # 5. Incompatible scope
        ticket_mismatch = srv._create_ticket(token, scope=other_scope)
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect(f"{endpoint}?ticket={ticket_mismatch}", headers=trusted_headers):
                pass
        assert exc_info.value.code == 4001

        # 6. Single-use reuse rejection
        ticket_reuse = srv._create_ticket(token, scope=scope)
        # First connection consumes ticket successfully
        with client.websocket_connect(f"{endpoint}?ticket={ticket_reuse}", headers=trusted_headers):
            pass
        # Second connection with same ticket must be rejected with 4001
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect(f"{endpoint}?ticket={ticket_reuse}", headers=trusted_headers):
                pass
        assert exc_info.value.code == 4001


def test_websocket_non_browser_client_without_origin():
    """Verify legitimate non-browser clients (omitting Origin header) can connect if ticket is valid."""
    srv = DashboardServer()
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    # Valid ticket without Origin header -> connects successfully
    ticket = srv._create_ticket(token, scope="ws")
    with client.websocket_connect(f"/ws?ticket={ticket}") as ws:
        _ = ws.receive_json()
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}

    # Invalid ticket without Origin header -> rejected with code 4001
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect("/ws?ticket=bad_ticket"):
            pass
    assert exc_info.value.code == 4001

    # Master token without Origin header -> rejected with code 4001
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect(f"/ws?token={token}"):
            pass
    assert exc_info.value.code == 4001


def test_download_authorized_file(tmp_path):
    """Verify authorized users can download files located within the uploads folder using a download ticket."""
    srv = DashboardServer()
    srv._uploads_dir = tmp_path
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    file_content = b"%PDF-1.4 test document binary content"
    (tmp_path / "valid_document.pdf").write_bytes(file_content)

    # 1. Obtain ticket specifically bound to valid_document.pdf
    ticket_resp = client.post(
        "/api/ticket",
        headers={"Authorization": f"Bearer {token}"},
        json={"scope": "download", "target": "valid_document.pdf"},
    )
    assert ticket_resp.status_code == 200
    ticket = ticket_resp.json()["ticket"]

    # 2. Download with valid ticket succeeds
    resp = client.get(f"/uploads/valid_document.pdf?ticket={ticket}")
    assert resp.status_code == 200
    assert resp.content == file_content
    assert 'filename="valid_document.pdf"' in resp.headers.get("content-disposition", "")

    # 3. Single-use: Reusing the same ticket must fail (401)
    resp_reuse = client.get(f"/uploads/valid_document.pdf?ticket={ticket}")
    assert resp_reuse.status_code == 401

    # 4. Master token presented in URL must be rejected (401)
    resp_master_tok = client.get(f"/uploads/valid_document.pdf?token={token}")
    assert resp_master_tok.status_code == 401

    # 5. Ticket bound to another file cannot authorize this file (401)
    ticket_other = client.post(
        "/api/ticket",
        headers={"Authorization": f"Bearer {token}"},
        json={"scope": "download", "target": "other.pdf"},
    ).json()["ticket"]
    resp_mismatched_target = client.get(f"/uploads/valid_document.pdf?ticket={ticket_other}")
    assert resp_mismatched_target.status_code == 401


def test_download_path_traversal_attempts_rejected(tmp_path):
    """Verify path traversal attacks and escaping patterns return 404 and cannot access files."""
    srv = DashboardServer()
    srv._uploads_dir = tmp_path
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    # External canary file outside uploads dir
    external_dir = tmp_path.parent / "external_canary_dir"
    external_dir.mkdir(exist_ok=True)
    canary = external_dir / "secret.txt"
    canary.write_text("SENSITIVE_DATA", encoding="utf-8")

    traversal_patterns = [
        "../secret.txt",
        "..\\secret.txt",
        "..%2Fsecret.txt",
        "..%5Csecret.txt",
        "%2e%2e",
        "sub%2F..%2Fsecret.txt",
        "C:secret.txt",
        "secret.txt:stream",
    ]

    for pattern in traversal_patterns:
        # Traversal returns 404
        resp = client.get(f"/uploads/{pattern}")
        assert resp.status_code == 404, f"Expected 404 for pattern '{pattern}', got {resp.status_code}"
        assert "SENSITIVE_DATA" not in resp.text

    # Unauthorized access check with wrong ticket
    resp_unauth = client.get("/uploads/valid_document.pdf?ticket=wrong_ticket")
    assert resp_unauth.status_code == 401

    assert canary.read_text(encoding="utf-8") == "SENSITIVE_DATA"


def test_download_nonexistent_and_non_regular_file(tmp_path):
    """Verify non-existent files and directories return 404 even with ticket."""
    srv = DashboardServer()
    srv._uploads_dir = tmp_path
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    # 1. Non-existent file with validly issued ticket
    t_nonexistent = client.post(
        "/api/ticket",
        headers={"Authorization": f"Bearer {token}"},
        json={"scope": "download", "target": "non_existent_file.png"},
    ).json()["ticket"]
    resp_missing = client.get(f"/uploads/non_existent_file.png?ticket={t_nonexistent}")
    assert resp_missing.status_code == 404

    # 2. Directory inside uploads
    subfolder = tmp_path / "subfolder"
    subfolder.mkdir()
    t_dir = client.post(
        "/api/ticket",
        headers={"Authorization": f"Bearer {token}"},
        json={"scope": "download", "target": "subfolder"},
    ).json()["ticket"]
    resp_dir = client.get(f"/uploads/subfolder?ticket={t_dir}")
    assert resp_dir.status_code == 404


def test_websocket_malformed_and_edge_case_origins_rejected():
    """Verify WebSocket connections reject edge cases: malformed ports, queries, fragments, and userinfo with code 4003."""
    srv = DashboardServer()
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    edge_case_origins = [
        "http://localhost:8000:8000",     # malformed port with multiple colons (ValueError in urlsplit)
        "http://localhost:8000?foo=bar",   # query parameter
        "http://localhost:8000#section",   # URL fragment
        "http://@localhost:8000",          # empty userinfo
        "http://:@localhost:8000",         # empty user and password userinfo
        "http://user:pass@localhost:8000", # standard userinfo
        "http://localhost:99999",          # out-of-range port
        "http://[invalid",                 # malformed IPv6
    ]

    for endpoint in ["/ws", "/ws/phone-audio"]:
        scope = "ws" if endpoint == "/ws" else "phone-audio"
        for origin in edge_case_origins:
            ticket = srv._create_ticket(token, scope=scope)
            with pytest.raises(WebSocketDisconnect) as exc_info:
                with client.websocket_connect(f"{endpoint}?ticket={ticket}", headers={"Origin": origin}):
                    pass
            assert exc_info.value.code == 4003, f"Expected 4003 for {origin} on {endpoint}, got {exc_info.value.code}"


def test_ticket_issuance_authenticated_and_rejection_unauthenticated():
    """1. Verify POST /api/ticket issues 30s single-use tickets when authenticated and rejects unauthenticated requests."""
    srv = DashboardServer()
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    # Authenticated issuance
    resp = client.post(
        "/api/ticket",
        headers={"Authorization": f"Bearer {token}"},
        json={"scope": "ws"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert "ticket" in data and len(data["ticket"]) >= 32
    assert data["expires_in"] == 30
    assert "no-store" in resp.headers.get("cache-control", "").lower()

    # Unauthenticated issuance
    resp_no_auth = client.post("/api/ticket", json={"scope": "ws"})
    assert resp_no_auth.status_code == 401

    resp_bad_auth = client.post(
        "/api/ticket",
        headers={"Authorization": "Bearer invalid_token_123"},
        json={"scope": "ws"},
    )
    assert resp_bad_auth.status_code == 401


def test_ticket_rejection_unknown_scopes():
    """2. Verify POST /api/ticket rejects scopes outside ('ws', 'phone-audio', 'download')."""
    srv = DashboardServer()
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    invalid_scopes = ["admin", "upload", "root", "", "ws_admin", "phone"]
    for sc in invalid_scopes:
        resp = client.post(
            "/api/ticket",
            headers={"Authorization": f"Bearer {token}"},
            json={"scope": sc},
        )
        assert resp.status_code == 400
        err = resp.json().get("error", "")
        assert "Invalid scope" in err or "cannot be empty" in err


def test_ticket_target_validation_for_download_and_other_scopes():
    """3. Verify target is required & validated for download scope, and prohibited for ws/phone-audio."""
    srv = DashboardServer()
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    # 1. Download scope missing target -> 400
    resp_no_target = client.post(
        "/api/ticket",
        headers={"Authorization": f"Bearer {token}"},
        json={"scope": "download"},
    )
    assert resp_no_target.status_code == 400
    assert "required" in resp_no_target.json().get("error", "").lower()

    # 2. Download scope with traversal/invalid target -> 400
    invalid_targets = ["../secret.txt", "..\\secret.txt", "C:file.txt", "file.txt:stream", "sub/file.txt", "."]
    for inv in invalid_targets:
        resp_inv = client.post(
            "/api/ticket",
            headers={"Authorization": f"Bearer {token}"},
            json={"scope": "download", "target": inv},
        )
        assert resp_inv.status_code == 400
        assert "Invalid target" in resp_inv.json().get("error", "")

    # 3. Download scope with valid target -> 200
    resp_valid = client.post(
        "/api/ticket",
        headers={"Authorization": f"Bearer {token}"},
        json={"scope": "download", "target": "report.pdf"},
    )
    assert resp_valid.status_code == 200
    assert resp_valid.json()["ok"] is True

    # 4. ws and phone-audio scopes with non-empty target -> 400
    for non_dl_scope in ["ws", "phone-audio"]:
        resp_incompat = client.post(
            "/api/ticket",
            headers={"Authorization": f"Bearer {token}"},
            json={"scope": non_dl_scope, "target": "report.pdf"},
        )
        assert resp_incompat.status_code == 400
        assert "not permitted" in resp_incompat.json().get("error", "").lower()


def test_ticket_valid_consumption():
    """4. Verify valid tickets are consumed cleanly and return the associated session token."""
    srv = DashboardServer()
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    # 1. ws ticket
    ws_ticket = client.post(
        "/api/ticket",
        headers={"Authorization": f"Bearer {token}"},
        json={"scope": "ws"},
    ).json()["ticket"]
    consumed_ws_tok = srv._consume_ticket(ws_ticket, expected_scope="ws")
    assert consumed_ws_tok == token

    # 2. download ticket
    dl_ticket = client.post(
        "/api/ticket",
        headers={"Authorization": f"Bearer {token}"},
        json={"scope": "download", "target": "document.txt"},
    ).json()["ticket"]
    consumed_dl_tok = srv._consume_ticket(dl_ticket, expected_scope="download", expected_target="document.txt")
    assert consumed_dl_tok == token


def test_ticket_rejection_reuse():
    """5. Verify tickets are single-use and cannot be consumed a second time."""
    srv = DashboardServer()
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    ticket = client.post(
        "/api/ticket",
        headers={"Authorization": f"Bearer {token}"},
        json={"scope": "ws"},
    ).json()["ticket"]

    # First consumption succeeds
    first_tok = srv._consume_ticket(ticket, expected_scope="ws")
    assert first_tok == token

    # Second consumption of the same ticket fails
    second_tok = srv._consume_ticket(ticket, expected_scope="ws")
    assert second_tok is None


def test_ticket_rejection_expired(monkeypatch):
    """6. Verify expired tickets (> 30s monotonic) are rejected deterministically."""
    srv = DashboardServer()
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    ticket = client.post(
        "/api/ticket",
        headers={"Authorization": f"Bearer {token}"},
        json={"scope": "ws"},
    ).json()["ticket"]

    # Advance monotonic clock by 31s
    now_m = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now_m + 31.0)

    consumed = srv._consume_ticket(ticket, expected_scope="ws")
    assert consumed is None


def test_ticket_rejection_mismatched_scope():
    """7. Verify tickets cannot be consumed across different scopes."""
    srv = DashboardServer()
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    # Ticket created for download
    dl_ticket = client.post(
        "/api/ticket",
        headers={"Authorization": f"Bearer {token}"},
        json={"scope": "download", "target": "data.csv"},
    ).json()["ticket"]

    # Attempt to consume in ws scope -> must fail
    assert srv._consume_ticket(dl_ticket, expected_scope="ws") is None

    # Ticket created for ws
    ws_ticket = client.post(
        "/api/ticket",
        headers={"Authorization": f"Bearer {token}"},
        json={"scope": "ws"},
    ).json()["ticket"]

    # Attempt to consume in phone-audio scope -> must fail
    assert srv._consume_ticket(ws_ticket, expected_scope="phone-audio") is None


def test_ticket_rejection_mismatched_target():
    """8. Verify download ticket cannot be consumed for a different file than authorized."""
    srv = DashboardServer()
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    ticket = client.post(
        "/api/ticket",
        headers={"Authorization": f"Bearer {token}"},
        json={"scope": "download", "target": "allowed_file.pdf"},
    ).json()["ticket"]

    # Attempting to consume for a different file fails (and burns the single-use ticket)
    assert srv._consume_ticket(ticket, expected_scope="download", expected_target="other_file.pdf") is None

    # Verify that the burned ticket cannot be consumed anymore
    assert srv._consume_ticket(ticket, expected_scope="download", expected_target="allowed_file.pdf") is None

    # A new ticket for allowed_file.pdf consumed with matching target succeeds
    ticket2 = client.post(
        "/api/ticket",
        headers={"Authorization": f"Bearer {token}"},
        json={"scope": "download", "target": "allowed_file.pdf"},
    ).json()["ticket"]
    assert srv._consume_ticket(ticket2, expected_scope="download", expected_target="allowed_file.pdf") == token


def test_ticket_rejection_when_associated_session_invalid(monkeypatch):
    """9. Verify ticket fails when associated session expires or is revoked."""
    srv = DashboardServer()
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    # 1. Session expires
    t1 = client.post(
        "/api/ticket",
        headers={"Authorization": f"Bearer {token}"},
        json={"scope": "ws"},
    ).json()["ticket"]

    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + _SESSION_TOKEN_TTL + 1)
    assert srv._consume_ticket(t1, expected_scope="ws") is None

    # Restore session time
    monkeypatch.setattr(time, "time", lambda: now)

    # 2. Session revoked via /api/revoke-devices
    key2 = srv.new_key()
    token2 = client.post("/login", json={"pin": key2}).json()["token"]
    t2 = client.post(
        "/api/ticket",
        headers={"Authorization": f"Bearer {token2}"},
        json={"scope": "ws"},
    ).json()["ticket"]

    client.post("/api/revoke-devices", headers={"Authorization": f"Bearer {token2}"})
    assert srv._consume_ticket(t2, expected_scope="ws") is None


def test_ticket_concurrent_consumption():
    """10. Verify race condition safety: exactly one concurrent operation can consume a ticket."""
    srv = DashboardServer()
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    ticket = client.post(
        "/api/ticket",
        headers={"Authorization": f"Bearer {token}"},
        json={"scope": "ws"},
    ).json()["ticket"]

    def try_consume(_):
        return srv._consume_ticket(ticket, expected_scope="ws")

    with ThreadPoolExecutor(max_workers=10) as executor:
        results = list(executor.map(try_consume, range(20)))

    successful = [r for r in results if r == token]
    failed = [r for r in results if r is None]

    assert len(successful) == 1, f"Expected exactly 1 successful consumer, got {len(successful)}"
    assert len(failed) == 19, f"Expected 19 failed consumers, got {len(failed)}"


def test_app_html_has_no_master_tokens_in_urls():
    """Verify dashboard/static/app.html never injects master _authToken into URL query parameters."""
    from pathlib import Path
    app_html = Path("dashboard/static/app.html").read_text(encoding="utf-8")
    assert "?token=" not in app_html
    assert "ticket=" in app_html


def test_service_worker_excludes_ticket_from_cache():
    """Verify dashboard/static/sw.js explicitly checks and excludes URLs with ticket parameter from caching."""
    from pathlib import Path
    sw_js = Path("dashboard/static/sw.js").read_text(encoding="utf-8")
    assert "url.searchParams.has('ticket')" in sw_js


def test_phone_audio_ws_revocation_closes_active_connection_and_rejects_new():
    """1. Verify active phone audio connection is closed with 4001 upon revoke-devices,
    removed from registry, and new connections with revoked session are rejected."""
    srv = DashboardServer()
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    ticket = srv._create_ticket(token, scope="phone-audio")

    with client.websocket_connect(f"/ws/phone-audio?ticket={ticket}") as ws:
        assert len(srv._phone_audio_clients) == 1

        # Execute device revocation
        rev_resp = client.post("/api/revoke-devices", headers={"Authorization": f"Bearer {token}"})
        assert rev_resp.status_code == 200
        assert rev_resp.json()["ok"] is True

        # Active websocket must be terminated with 4001
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_bytes()
        assert exc_info.value.code == 4001

    # Confirmed removed from registry
    assert len(srv._phone_audio_clients) == 0

    # New ticket request using revoked session token must be rejected with 401
    new_ticket_resp = client.post(
        "/api/ticket",
        headers={"Authorization": f"Bearer {token}"},
        json={"scope": "phone-audio"},
    )
    assert new_ticket_resp.status_code == 401


def test_phone_audio_ws_normal_disconnect_unregisters_cleanly():
    """2. Verify normally closed phone audio connection is cleanly removed from registry."""
    srv = DashboardServer()
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    ticket = srv._create_ticket(token, scope="phone-audio")
    assert len(srv._phone_audio_clients) == 0

    with client.websocket_connect(f"/ws/phone-audio?ticket={ticket}") as ws:
        assert len(srv._phone_audio_clients) == 1
        ws.send_bytes(b"\x01\x02" * 16)

    # Context exit triggers client disconnect -> finally block removes from registry
    assert len(srv._phone_audio_clients) == 0


def test_revoke_devices_closes_main_and_audio_websockets_concurrently():
    """3. Verify concurrent revocation execution closes both main /ws and audio WebSockets
    without exceptions and cleans up both registries."""
    srv = DashboardServer()
    client = TestClient(srv.app)
    key = srv.new_key()
    token = client.post("/login", json={"pin": key}).json()["token"]

    t_ws = srv._create_ticket(token, scope="ws")
    t_audio = srv._create_ticket(token, scope="phone-audio")

    with client.websocket_connect(f"/ws?ticket={t_ws}") as ws_main:
        with client.websocket_connect(f"/ws/phone-audio?ticket={t_audio}") as ws_audio:
            assert len(srv._clients) == 1
            assert len(srv._phone_audio_clients) == 1

            def call_revoke(_):
                return client.post("/api/revoke-devices", headers={"Authorization": f"Bearer {token}"})

            # Execute concurrent revocation calls
            with ThreadPoolExecutor(max_workers=5) as executor:
                responses = list(executor.map(call_revoke, range(8)))

            status_codes = [r.status_code for r in responses]
            assert 200 in status_codes
            assert all(code in (200, 401) for code in status_codes)

            # Main WebSocket closed with 4001 (drain any prior broadcast messages first)
            ws_main_code = None
            try:
                while True:
                    ws_main.receive_text()
            except WebSocketDisconnect as exc_ws:
                ws_main_code = exc_ws.code
            assert ws_main_code == 4001

            # Audio WebSocket closed with 4001
            with pytest.raises(WebSocketDisconnect) as exc_audio:
                ws_audio.receive_bytes()
            assert exc_audio.value.code == 4001

    assert len(srv._clients) == 0
    assert len(srv._phone_audio_clients) == 0
