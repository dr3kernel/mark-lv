"""
tests/test_audio_stress.py — Stress and security regression tests for phone audio WebSocket
and firewall network configuration (Etapa 6.2):
1. _phone_audio_queue maxsize=25 with head-drop (drops oldest chunk when full).
2. Frame size limit reduced to 8 KB (8192 bytes), dropping oversized and empty (0-byte) frames.
3. 500-frame burst stress test measuring memory and latency.
4. Client disconnect mid-stream and reconnect handling.
5. server.py:176 netsh direct invocation (shell=False, no .bat) with port validation (1-65535)
   and opt-in dashboard_lan_enabled guard.
"""

import subprocess
import time
import tracemalloc
import pytest
from starlette.testclient import TestClient

from dashboard.server import DashboardServer, _ensure_network_access


@pytest.fixture
def dashboard_server():
    """Create a DashboardServer instance with a registered auth token for tests."""
    srv = DashboardServer()
    srv._pending_keys["STRESSPIN"] = 9999999999.0
    srv._add_token("stress_test_token_99", "STRESSPIN")
    return srv


@pytest.fixture
def test_client(dashboard_server):
    return TestClient(dashboard_server.app, raise_server_exceptions=False)


# ── 1. Queue maxsize and Head Drop ───────────────────────────────────────────

def test_phone_audio_queue_maxsize_is_25(dashboard_server):
    """_phone_audio_queue must have maxsize=25 to cap buffer memory under ~200 KB."""
    assert dashboard_server._phone_audio_queue.maxsize == 25, (
        f"Expected maxsize=25, got {dashboard_server._phone_audio_queue.maxsize}"
    )


def test_phone_audio_queue_head_drop(test_client, dashboard_server):
    """
    When the queue is full (25 items), incoming audio chunks must trigger head-drop:
    the oldest chunk is evicted so the freshest audio is always accepted without blocking.
    """
    token = "stress_test_token_99"
    ticket = dashboard_server._create_ticket(token, scope="phone-audio")
    with test_client.websocket_connect(f"/ws/phone-audio?ticket={ticket}") as ws:
        # Send 35 numbered frames (each frame contains a distinct marker)
        for i in range(35):
            marker = f"CHUNK_{i:03d}_".encode("ascii")
            payload = marker + (b"\x01" * (100 - len(marker)))
            ws.send_bytes(payload)

    # Allow async tasks to settle
    q = dashboard_server._phone_audio_queue
    assert q.qsize() == 25, f"Queue size should be capped at 25, got {q.qsize()}"

    # Extract all items from queue and inspect sequence
    items = []
    while not q.empty():
        items.append(q.get_nowait())

    assert len(items) == 25
    # The first 10 items (0..9) should have been dropped by head-drop.
    # The remaining items must be 10..34
    first_kept = items[0]["data"][:9].decode("ascii")
    last_kept = items[-1]["data"][:9].decode("ascii")
    assert first_kept == "CHUNK_010", f"Oldest kept item should be CHUNK_010, got {first_kept}"
    assert last_kept == "CHUNK_034", f"Newest kept item should be CHUNK_034, got {last_kept}"


# ── 2. Frame Size Limits (8 KB ceiling and empty frame rejection) ─────────────

def test_phone_audio_frame_size_limit_8kb(test_client, dashboard_server):
    """
    Frames up to 8192 bytes (8 KB) must be accepted.
    Frames exceeding 8192 bytes must be dropped.
    """
    token = "stress_test_token_99"
    q = dashboard_server._phone_audio_queue
    ticket = dashboard_server._create_ticket(token, scope="phone-audio")

    with test_client.websocket_connect(f"/ws/phone-audio?ticket={ticket}") as ws:
        # 1. Frame of exactly 8192 bytes (allowed)
        ws.send_bytes(b"\x02" * 8192)

        # 2. Frame of 8193 bytes (oversized -> must be dropped)
        ws.send_bytes(b"\x03" * 8193)

        # 3. Giant frame of 32768 bytes (oversized -> must be dropped)
        ws.send_bytes(b"\x04" * 32768)

    assert q.qsize() == 1, f"Only 8192-byte frame should be queued, queue size: {q.qsize()}"
    queued = q.get_nowait()
    assert len(queued["data"]) == 8192
    assert queued["data"][0] == 2


def test_phone_audio_empty_frame_ignored(test_client, dashboard_server):
    """Empty audio frames (0 bytes) must be dropped without polluting the queue."""
    token = "stress_test_token_99"
    q = dashboard_server._phone_audio_queue
    ticket = dashboard_server._create_ticket(token, scope="phone-audio")

    with test_client.websocket_connect(f"/ws/phone-audio?ticket={ticket}") as ws:
        # Send 0-byte frame
        ws.send_bytes(b"")

    assert q.qsize() == 0, f"Empty frame must not enter queue, got {q.qsize()}"


# ── 3. Burst 500 Frames Stress Test (Latency & Memory) ────────────────────────

def test_phone_audio_ws_burst_500_frames_stress(test_client, dashboard_server):
    """
    Burst test: 500 frames of 2048 bytes (standard AudioWorklet chunk).
    Measures total execution time, latency per frame, and RAM consumption via tracemalloc.
    Verifies that queue size stays <= 25 and no memory leaks occur.
    """
    token = "stress_test_token_99"
    chunk_bytes = b"\x55" * 2048  # 2 KB PCM frame
    num_frames = 500

    tracemalloc.start()
    t0 = time.perf_counter()
    ticket = dashboard_server._create_ticket(token, scope="phone-audio")

    with test_client.websocket_connect(f"/ws/phone-audio?ticket={ticket}") as ws:
        for _ in range(num_frames):
            ws.send_bytes(chunk_bytes)

    t1 = time.perf_counter()
    current_mem, peak_mem = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    total_time_ms = (t1 - t0) * 1000.0
    avg_latency_ms = total_time_ms / num_frames
    peak_mem_kb = peak_mem / 1024.0

    print(
        f"\n[AudioStress] 500 frames sent in {total_time_ms:.2f} ms "
        f"({avg_latency_ms:.3f} ms/frame), Peak Memory: {peak_mem_kb:.2f} KB"
    )

    # Queue must never exceed maxsize 25
    assert dashboard_server._phone_audio_queue.qsize() == 25
    # Latency per frame should be well under 15ms in test runner
    assert avg_latency_ms < 15.0, f"Average latency too high: {avg_latency_ms:.2f} ms"
    # Peak memory overhead for queue should stay well under 5 MB
    assert peak_mem_kb < 5120.0, f"Peak memory unexpectedly high: {peak_mem_kb:.2f} KB"


# ── 4. Disconnect Mid-Stream and Reconnect ────────────────────────────────────

def test_phone_audio_ws_disconnect_mid_stream(test_client, dashboard_server):
    """Client disconnects abruptly mid-stream; server must exit loop cleanly without crash."""
    token = "stress_test_token_99"
    ticket = dashboard_server._create_ticket(token, scope="phone-audio")
    with test_client.websocket_connect(f"/ws/phone-audio?ticket={ticket}") as ws:
        for i in range(10):
            ws.send_bytes(b"\x09" * 1024)
        # Abrupt exit from context manager triggers WebSocket disconnect

    # Queue should retain the sent chunks (up to 10)
    assert dashboard_server._phone_audio_queue.qsize() == 10


def test_phone_audio_ws_reconnect(test_client, dashboard_server):
    """Client disconnects and reconnects with new session; audio streaming resumes normally."""
    token = "stress_test_token_99"

    # First session with fresh single-use ticket
    ticket1 = dashboard_server._create_ticket(token, scope="phone-audio")
    with test_client.websocket_connect(f"/ws/phone-audio?ticket={ticket1}") as ws1:
        ws1.send_bytes(b"\x11" * 1024)

    assert dashboard_server._phone_audio_queue.qsize() == 1

    # Second session with fresh single-use ticket
    ticket2 = dashboard_server._create_ticket(token, scope="phone-audio")
    with test_client.websocket_connect(f"/ws/phone-audio?ticket={ticket2}") as ws2:
        ws2.send_bytes(b"\x22" * 1024)

    assert dashboard_server._phone_audio_queue.qsize() == 2


# ── 5. server.py:176 Firewall & Netsh Hardening ──────────────────────────────

def test_ensure_network_access_port_validation(monkeypatch):
    """_ensure_network_access must validate port is an int in 1..65535, refusing invalid values."""
    called = False

    def mock_run(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("subprocess.run should NOT be called for invalid port!")

    monkeypatch.setattr(subprocess, "run", mock_run)
    from memory import config_manager
    monkeypatch.setattr(config_manager, "get_dashboard_lan_enabled", lambda: True)

    invalid_ports = [-1, 0, 65536, 99999, "8080", True, False, None, 3.14]
    for p in invalid_ports:
        _ensure_network_access(p)

    assert called is False, "subprocess.run was unexpectedly called for invalid port"


def test_ensure_network_access_lan_disabled_noop(monkeypatch):
    """When dashboard_lan_enabled is False, _ensure_network_access must be a complete no-op."""
    called = False

    def mock_run(*args, **kwargs):
        nonlocal called
        called = True
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(subprocess, "run", mock_run)
    from memory import config_manager
    monkeypatch.setattr(config_manager, "get_dashboard_lan_enabled", lambda: False)

    _ensure_network_access(8080)
    assert called is False, "subprocess.run should NOT be invoked when LAN is disabled"


def test_ensure_network_access_netsh_direct_shell_false(monkeypatch):
    """
    _ensure_network_access on Windows must execute netsh as a list of args with shell=False,
    without creating or executing any .bat file.
    """
    import sys
    monkeypatch.setattr(sys, "platform", "win32")

    from memory import config_manager
    monkeypatch.setattr(config_manager, "get_dashboard_lan_enabled", lambda: True)

    executed_commands = []

    def mock_run(args, **kwargs):
        executed_commands.append((args, kwargs))
        # First call checks if rule exists; return returncode=1 (rule does not exist)
        if "show" in args:
            return subprocess.CompletedProcess(args, 1, "No rules match", "")
        # Second call adds rule; return returncode=0 (success)
        return subprocess.CompletedProcess(args, 0, "Ok.", "")

    monkeypatch.setattr(subprocess, "run", mock_run)

    _ensure_network_access(8080)

    assert len(executed_commands) >= 2
    show_call, show_kw = executed_commands[0]
    add_call, add_kw = executed_commands[1]

    # Verify command is a list starting with 'netsh' and shell is False
    assert isinstance(add_call, list), "Command must be passed as list of arguments"
    assert add_call[0] == "netsh"
    assert "advfirewall" in add_call
    assert "localport=8080" in add_call
    assert add_kw.get("shell") is False, "subprocess.run must use shell=False"

    # Verify no .bat or temporary file was passed to subprocess
    for cmd_token in add_call:
        assert not str(cmd_token).lower().endswith(".bat"), f"Must not run .bat file: {cmd_token}"
