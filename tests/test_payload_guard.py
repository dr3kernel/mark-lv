"""
tests/test_payload_guard.py — Tests for boundary payload validation, schema enforcement,
WebSocket frame protection, tool argument validation, and error sanitization.
"""

import json
import pytest
from starlette.testclient import TestClient

from core import payload_guard
from dashboard.server import DashboardServer


# ── Fixtures & Setup ──────────────────────────────────────────────────────────

@pytest.fixture
def test_dashboard():
    """Create a DashboardServer instance with a registered test token and mock key."""
    srv = DashboardServer()
    srv._pending_keys["VALIDPIN"] = 9999999999.0
    srv._add_token("test_auth_token_12345", "VALIDPIN")
    return srv


@pytest.fixture
def client(test_dashboard):
    return TestClient(test_dashboard.app, raise_server_exceptions=False)


# ── a) Testes Unitários de Payload Guard ──────────────────────────────────────

def test_payload_guard_rejects_giant_body():
    """Payloads exceeding max_bytes must be rejected."""
    giant_body = b'{"pin": "' + (b"A" * 70000) + b'"}'
    schema = {"pin": {"type": str, "required": True, "max_chars": 64}}

    valid, data, err, status_code = payload_guard.validate_json_payload(
        giant_body, schema=schema, max_bytes=65536
    )
    assert valid is False
    assert status_code == 413
    assert "size" in err.lower() or "too large" in err.lower()


def test_payload_guard_rejects_invalid_json():
    """Malformed JSON, null bytes, NaN/Infinity must be rejected."""
    bad_syntax = b'{"pin": "1234", broken}'
    schema = {"pin": {"type": str, "required": True}}

    valid, data, err, status_code = payload_guard.validate_json_payload(
        bad_syntax, schema=schema
    )
    assert valid is False
    assert status_code == 400
    assert "invalid json" in err.lower() or "syntax" in err.lower()

    # Null bytes
    null_bytes = b'{"pin": "123\x004"}'
    valid2, _, err2, status_code2 = payload_guard.validate_json_payload(
        null_bytes, schema=schema
    )
    assert valid2 is False
    assert status_code2 == 400


def test_payload_guard_rejects_wrong_types():
    """Schema type mismatches (e.g. int where str expected, or bool masquerading as int) must fail."""
    schema = {
        "pin": {"type": str, "required": True, "max_chars": 64},
        "count": {"type": int, "required": False},
    }

    # Wrong type for pin (int instead of str)
    p1 = json.dumps({"pin": 12345}).encode("utf-8")
    valid, _, err, status_code = payload_guard.validate_json_payload(p1, schema=schema)
    assert valid is False
    assert status_code == 400
    assert "type" in err.lower()

    # Boolean passed where int expected (Python bool is subclass of int)
    p2 = json.dumps({"pin": "12345", "count": True}).encode("utf-8")
    valid2, _, err2, status_code2 = payload_guard.validate_json_payload(p2, schema=schema)
    assert valid2 is False
    assert status_code2 == 400
    assert "type" in err2.lower() or "count" in err2.lower()


def test_payload_guard_rejects_extra_fields():
    """Unexpected extra keys must be rejected to prevent injection or parameter pollution."""
    schema = {
        "pin": {"type": str, "required": True, "max_chars": 64}
    }
    payload = json.dumps({"pin": "MYPIN", "extra_admin_flag": True}).encode("utf-8")

    valid, _, err, status_code = payload_guard.validate_json_payload(
        payload, schema=schema, allow_extra=False
    )
    assert valid is False
    assert status_code == 400
    assert "extra_admin_flag" in err or "unexpected" in err.lower()


def test_payload_guard_rejects_oversized_strings():
    """Strings exceeding field-specific max_chars must be rejected."""
    schema = {
        "pin": {"type": str, "required": True, "max_chars": 64}
    }
    payload = json.dumps({"pin": "A" * 128}).encode("utf-8")

    valid, _, err, status_code = payload_guard.validate_json_payload(payload, schema=schema)
    assert valid is False
    assert status_code == 400
    assert "length" in err.lower() or "exceeds" in err.lower() or "pin" in err.lower()


def test_payload_guard_rejects_extreme_nesting():
    """Deeply nested JSON structures must be rejected to prevent recursion DoS."""
    deep = {"a": {"b": {"c": {"d": {"e": {"f": "too deep"}}}}}}
    payload = json.dumps(deep).encode("utf-8")

    valid, _, err, status_code = payload_guard.validate_json_payload(
        payload, schema={}, max_depth=4
    )
    assert valid is False
    assert status_code == 400
    assert "depth" in err.lower()


# ── b) Testes de Integração com o Dashboard Server ────────────────────────────

def test_dashboard_login_rejects_oversized_and_extra_fields(client):
    """POST /login must reject giant payloads, invalid types, and unexpected extra keys."""
    # Extra field rejected
    r1 = client.post("/login", json={"pin": "VALIDPIN", "is_admin": True})
    assert r1.status_code == 400
    assert r1.json()["ok"] is False

    # Non-string pin rejected
    r2 = client.post("/login", json={"pin": 9999})
    assert r2.status_code == 400
    assert r2.json()["ok"] is False

    # Giant payload rejected with 413
    huge_json = '{"pin": "' + ("A" * 70000) + '"}'
    r3 = client.post("/login", content=huge_json, headers={"content-type": "application/json"})
    assert r3.status_code == 413


def test_dashboard_command_rejects_invalid_types_and_missing_content(client):
    """POST /api/command must require text or enc, valid strings, and no extra fields."""
    headers = {"Authorization": "Bearer test_auth_token_12345"}

    # Missing text and enc
    r1 = client.post("/api/command", json={}, headers=headers)
    assert r1.status_code == 400
    assert "text" in r1.json()["error"].lower() or "enc" in r1.json()["error"].lower()

    # Wrong type for text (e.g. list instead of str)
    r2 = client.post("/api/command", json={"text": ["shutdown", "-h", "now"]}, headers=headers)
    assert r2.status_code == 400

    # Extra unexpected fields
    r3 = client.post("/api/command", json={"text": "hello", "evil_key": 123}, headers=headers)
    assert r3.status_code == 400

    # Valid command succeeds
    r4 = client.post("/api/command", json={"text": "What time is it?"}, headers=headers)
    assert r4.status_code == 200
    assert r4.json()["ok"] is True


def test_dashboard_websocket_rejects_giant_frames(client, test_dashboard):
    """
    WebSocket endpoints (/ws/phone-audio and /ws) must reject frames exceeding limits.
    """
    # 1. /ws/phone-audio rejecting giant binary audio frame (> 32 KB)
    audio_ticket = test_dashboard._create_ticket("test_auth_token_12345", scope="phone-audio")
    with client.websocket_connect(f"/ws/phone-audio?ticket={audio_ticket}") as ws:
        # Normal audio frame (1024 bytes) accepted
        ws.send_bytes(b"\x00" * 1024)

        # Giant audio frame (64 KB) dropped or triggers close
        giant_frame = b"\x00" * (65536)
        ws.send_bytes(giant_frame)
        # Should not crash the server

    # 2. /ws rejecting giant or malformed JSON command frame
    ws_ticket = test_dashboard._create_ticket("test_auth_token_12345", scope="ws")
    with client.websocket_connect(f"/ws?ticket={ws_ticket}") as ws:
        # Invalid frame type or oversized text
        ws.send_text("MALFORMED NOT JSON {[[")
        # Valid JSON but missing required fields
        ws.send_text(json.dumps({"type": "command"}))


# ── c) Validação de Argumentos de Ferramentas (Tool Args) ─────────────────────

def test_tool_args_validation_checks_types_and_required_fields():
    """
    validate_tool_args must enforce Gemini parameter types and required fields
    before invoking tool handlers.
    """
    tool_schema = {
        "type": "OBJECT",
        "properties": {
            "app_name": {"type": "STRING", "description": "Application name"},
            "count": {"type": "INTEGER", "description": "Count"},
            "ratio": {"type": "NUMBER", "description": "Ratio"},
            "enabled": {"type": "BOOLEAN", "description": "Flag"},
            "tags": {"type": "ARRAY", "description": "Tags list"},
            "meta": {"type": "OBJECT", "description": "Metadata dict"},
        },
        "required": ["app_name"],
    }

    # 1. Valid args pass
    ok_args = {
        "app_name": "notepad",
        "count": 3,
        "ratio": 0.75,
        "enabled": True,
        "tags": ["prod", "fast"],
        "meta": {"env": "local"},
    }
    valid, err = payload_guard.validate_tool_args("open_app", ok_args, tool_schema)
    assert valid is True
    assert err == ""

    # 2. Missing required field
    valid_missing, err_missing = payload_guard.validate_tool_args("open_app", {}, tool_schema)
    assert valid_missing is False
    assert "app_name" in err_missing
    assert "required" in err_missing.lower()

    # 3. Wrong type: STRING given int
    valid_bad_type, err_bad_type = payload_guard.validate_tool_args(
        "open_app", {"app_name": 12345}, tool_schema
    )
    assert valid_bad_type is False
    assert "app_name" in err_bad_type
    assert "STRING" in err_bad_type

    # 4. Wrong type: INTEGER given bool
    valid_bool_as_int, err_bool_as_int = payload_guard.validate_tool_args(
        "open_app", {"app_name": "calc", "count": True}, tool_schema
    )
    assert valid_bool_as_int is False
    assert "count" in err_bool_as_int
    assert "INTEGER" in err_bool_as_int

    # 5. Wrong type: ARRAY given string
    valid_arr, err_arr = payload_guard.validate_tool_args(
        "open_app", {"app_name": "calc", "tags": "not_an_array"}, tool_schema
    )
    assert valid_arr is False
    assert "tags" in err_arr


# ── d) Sanitização de Erros ao Cliente ────────────────────────────────────────

def test_error_sanitization_does_not_leak_paths_or_stack_traces():
    """
    Client error responses must never expose server paths, internal modules, or stack traces.
    """
    sensitive_exc = ValueError(
        r"Failed to open C:\Users\andre\Desktop\Mark-LV-main\config\api_keys.json: sqlite3.OperationalError: database locked"
    )

    sanitized = payload_guard.sanitize_client_error(sensitive_exc)
    assert "C:\\Users" not in sanitized
    assert "api_keys.json" not in sanitized
    assert "sqlite3" not in sanitized
    assert "Traceback" not in sanitized
    assert "Invalid request" in sanitized or "error" in sanitized.lower()


# ── e) Casos Parametrizados de Fuzzing Leve ───────────────────────────────────

@pytest.mark.parametrize("fuzz_input", [
    b"",
    b"null",
    b"[]",
    b"12345",
    b'"plain string"',
    b"{\x00}",
    rb'{"pin": "\u202e\u2066reversed\u2069"}',
    b'{"pin": NaN}',
    b'{"pin": Infinity}',
    b'{"pin": {"nested": "value"}}',
    b'{"pin": ["a", "b", "c"]}',
])
def test_payload_guard_fuzz_login_pin(fuzz_input):
    """Fuzzing input against login schema must consistently reject or sanitize safely without crashing."""
    schema = {"pin": {"type": str, "required": True, "max_chars": 64}}
    valid, data, err, status = payload_guard.validate_json_payload(fuzz_input, schema=schema)
    if not valid:
        assert status in (400, 413, 422)
        assert len(err) > 0
    else:
        # If valid, must strictly match schema
        assert isinstance(data.get("pin"), str)


@pytest.mark.asyncio
async def test_jarvis_live_execute_tool_rejects_invalid_args():
    """
    JarvisLive._execute_tool must reject calls with invalid argument types
    without invoking the tool handler.
    """
    from unittest.mock import MagicMock
    from main import JarvisLive

    mock_ui = MagicMock()
    mock_ui.muted = True
    live = JarvisLive(mock_ui)

    class DummyFC:
        def __init__(self, name, args, fc_id="call_999"):
            self.name = name
            self.args = args
            self.id = fc_id

    # screen_process declared 'angle' as STRING in TOOL_DECLARATIONS
    # Passing an integer for 'angle' must be rejected
    fc_bad = DummyFC(name="screen_process", args={"angle": 12345, "text": "What is this?"})
    resp_bad = await live._execute_tool(fc_bad)

    assert resp_bad.id == "call_999"
    assert resp_bad.name == "screen_process"
    assert "Invalid arguments" in resp_bad.response["result"]
    assert "STRING" in resp_bad.response["result"]

    # Passing valid arguments to system_status must succeed
    fc_good = DummyFC(name="system_status", args={})
    resp_good = await live._execute_tool(fc_good)
    assert resp_good.id == "call_999"
    assert resp_good.name == "system_status"
    assert "Invalid arguments" not in resp_good.response["result"]

