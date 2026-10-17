import pytest
from actions import desktop
from core import confirm


@pytest.fixture(autouse=True)
def reset_confirm_module():
    """Ensure confirm module state is cleaned up before and after each test."""
    confirm._show_cb = None
    confirm._hide_cb = None
    confirm._log_cb = None
    with confirm._lock:
        confirm._pending = None
    yield
    confirm._show_cb = None
    confirm._hide_cb = None
    confirm._log_cb = None
    with confirm._lock:
        confirm._pending = None


def test_exec_disabled_by_default_refuses():
    """Execution of arbitrary code via _execute_generated_code must be disabled by default."""
    assert hasattr(desktop, "ENABLE_DESKTOP_EXEC")
    assert desktop.ENABLE_DESKTOP_EXEC is False

    result = desktop._execute_generated_code("print('hello')")
    assert "disabled" in result.lower()


def test_task_action_directs_to_computer_control():
    """Natural language tasks or freeform actions must refuse and direct to computer_control."""
    result = desktop.desktop_control({"action": "task", "task": "click the start menu"})
    assert "computer_control" in result

    result_freeform = desktop.desktop_control({"action": "move mouse to center"})
    assert "computer_control" in result_freeform


def test_dangerous_patterns_blocked_when_exec_enabled(monkeypatch):
    """Even if ENABLE_DESKTOP_EXEC is True, AST and sandbox must block dangerous builtins and dunders."""
    monkeypatch.setattr(desktop, "ENABLE_DESKTOP_EXEC", True)

    # Mock confirm to accept everything so we test the AST and sandbox defenses
    confirm.bind(show=lambda t, d: None, hide=lambda: None)
    monkeypatch.setattr(confirm, "request", lambda key, title, detail, run: run())

    dangerous_payloads = [
        "x = getattr(str, '__class__')",
        "import os",
        "from os import system",
        "__import__('os').system('echo pwned')",
        "f = open('secret.txt', 'w')",
        "c = ctypes.windll.kernel32",
        "x = ().__class__.__bases__[0].__subclasses__()",
        "import sys",
    ]

    for payload in dangerous_payloads:
        res = desktop._execute_generated_code(payload)
        assert ("blocked" in res.lower() or "disallowed" in res.lower() or "refused" in res.lower() or "error" in res.lower()), (
            f"Payload was not refused: {payload} -> {res}"
        )
        assert "pwned" not in res


def test_sandbox_excludes_ctypes_and_getattr():
    """_build_sandbox must not contain ctypes in globals or getattr in safe_builtins."""
    sandbox = desktop._build_sandbox()
    assert "ctypes" not in sandbox
    builtins = sandbox.get("__builtins__", {})
    if isinstance(builtins, dict):
        assert "getattr" not in builtins
        assert "ctypes" not in builtins
        assert builtins.get("__import__") is None


def test_code_length_limit(monkeypatch):
    """Payloads exceeding MAX_CODE_LENGTH must be refused before execution."""
    monkeypatch.setattr(desktop, "ENABLE_DESKTOP_EXEC", True)
    assert hasattr(desktop, "MAX_CODE_LENGTH")

    oversized_code = "# harmless comment\n" * 500  # > 4096 bytes
    assert len(oversized_code) > desktop.MAX_CODE_LENGTH

    result = desktop._execute_generated_code(oversized_code)
    assert "too large" in result.lower() or "exceeds" in result.lower() or "refused" in result.lower()


def test_confirm_gate_when_exec_enabled(monkeypatch):
    """When exec is enabled, it must pass through confirm.request displaying full code."""
    monkeypatch.setattr(desktop, "ENABLE_DESKTOP_EXEC", True)

    # 1. Without UI bound, must refuse safely
    confirm._show_cb = None
    res_no_ui = desktop._execute_generated_code("print(123)")
    assert "cannot confirm" in res_no_ui.lower() or "not available" in res_no_ui.lower()

    # 2. With UI bound, verify full code is in detail
    shown = []
    confirm.bind(show=lambda title, detail: shown.append((title, detail)), hide=lambda: None)

    test_code = "print('executing safe print')"
    res_pending = desktop._execute_generated_code(test_code)
    assert "[CONFIRMATION_PENDING]" in res_pending
    assert len(shown) == 1
    assert test_code in shown[0][1]


def test_execution_timeout(monkeypatch):
    """Long-running or infinite loops in executed code must timeout."""
    monkeypatch.setattr(desktop, "ENABLE_DESKTOP_EXEC", True)
    confirm.bind(show=lambda t, d: None, hide=lambda: None)
    monkeypatch.setattr(confirm, "request", lambda key, title, detail, run: run())

    loop_code = "while True:\n    pass"
    res = desktop._execute_generated_code(loop_code, timeout=0.3)
    assert "timeout" in res.lower() or "timed out" in res.lower()


def test_native_desktop_actions_work():
    """Native actions (stats, list) work without invoking exec."""
    stats_res = desktop.desktop_control({"action": "stats"})
    assert "Desktop stats" in stats_res

    list_res = desktop.desktop_control({"action": "list"})
    assert "Desktop" in list_res
