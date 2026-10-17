import threading
import time
import pytest

import core.confirm as confirm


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


def test_confirm_without_ui_bound():
    def dummy_run():
        return "Executed"

    res = confirm.request("test_key", "Shutdown", "Detail", dummy_run)
    assert "cannot confirm" in res
    assert confirm.pending_title() == ""


def test_confirm_accept():
    show_calls = []
    hide_calls = []
    log_calls = []

    confirm.bind(
        show=lambda title, detail: show_calls.append((title, detail)),
        hide=lambda: hide_calls.append(True),
        log=lambda msg: log_calls.append(msg),
    )

    action_executed = threading.Event()

    def dummy_run():
        action_executed.set()
        return "Success"

    res = confirm.request("shutdown", "Shutdown System", "Turn off computer", dummy_run)
    assert "[CONFIRMATION_PENDING]" in res
    assert show_calls == [("Shutdown System", "Turn off computer")]
    assert confirm.pending_title() == "Shutdown System"

    # User clicks CONFIRM
    confirm.resolve(accepted=True)
    assert hide_calls == [True]
    assert confirm.pending_title() == ""

    # Wait for the worker thread to execute
    assert action_executed.wait(timeout=1.0)
    # Give logger callback time to append
    time.sleep(0.05)
    assert any("Confirmed — Shutdown System. Success" in m for m in log_calls)


def test_confirm_cancel():
    show_calls = []
    hide_calls = []
    log_calls = []

    confirm.bind(
        show=lambda title, detail: show_calls.append((title, detail)),
        hide=lambda: hide_calls.append(True),
        log=lambda msg: log_calls.append(msg),
    )

    action_executed = threading.Event()

    def dummy_run():
        action_executed.set()
        return "Success"

    res = confirm.request("reboot", "Restart System", "Rebooting", dummy_run)
    assert "[CONFIRMATION_PENDING]" in res
    assert confirm.pending_title() == "Restart System"

    # User clicks CANCEL
    confirm.resolve(accepted=False)
    assert hide_calls == [True]
    assert confirm.pending_title() == ""

    # Must NOT have executed
    assert not action_executed.is_set()
    assert any("Cancelled — Restart System" in m for m in log_calls)


def test_confirm_expired(monkeypatch):
    show_calls = []
    log_calls = []

    confirm.bind(
        show=lambda title, detail: show_calls.append((title, detail)),
        hide=lambda: None,
        log=lambda msg: log_calls.append(msg),
    )

    action_executed = threading.Event()

    def dummy_run():
        action_executed.set()
        return "Success"

    # Set initial time
    fake_time = 1000.0
    monkeypatch.setattr(time, "monotonic", lambda: fake_time)

    confirm.request("action", "Dangerous Action", "Detail", dummy_run)
    assert confirm.pending_title() == "Dangerous Action"

    # Advance time beyond TIMEOUT_SECONDS (90s)
    fake_time += 95.0
    assert confirm.pending_title() == ""  # pending_title treats expired as empty

    # Resolving now must expire
    confirm.resolve(accepted=True)
    assert not action_executed.is_set()
    assert any("Confirmation expired — Dangerous Action" in m for m in log_calls)
