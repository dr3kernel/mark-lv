"""
tests/test_forget_gate.py — Tests for forget_memory confirmation gate.
"""

import time
import pytest
from core import confirm
from memory import memory_manager


@pytest.fixture(autouse=True)
def clean_memory_state(tmp_path, monkeypatch):
    """Isolate memory to tmp_path and reset confirm state."""
    mem_file = tmp_path / "long_term.json"
    monkeypatch.setattr(memory_manager, "MEMORY_PATH", mem_file)
    monkeypatch.setattr(memory_manager, "BASE_DIR", tmp_path)
    monkeypatch.setattr(memory_manager, "_degraded_mode", False)
    monkeypatch.setattr(memory_manager, "_degraded_reason", "")

    # Reset confirm module state
    with confirm._lock:
        confirm._pending = None
    confirm.bind(None, None, None)

    yield tmp_path

    with confirm._lock:
        confirm._pending = None
    confirm.bind(None, None, None)


def test_forget_memory_without_ui_bound_refuses_deletion():
    """When no UI is bound, forget_memory must refuse rather than silently deleting."""
    memory_manager.remember("api_note", "critical secret info", category="notes")
    assert "api_note" in memory_manager.load_memory().get("notes", {})

    msg = memory_manager.forget_memory("api_note", category="notes")
    assert "cannot confirm" in msg.lower() or "not available" in msg.lower()

    # Must NOT have been deleted
    mem = memory_manager.load_memory()
    assert "api_note" in mem.get("notes", {})
    assert mem["notes"]["api_note"]["value"] == "critical secret info"


def test_forget_memory_requests_confirmation_with_detail_and_value():
    """forget_memory must post a confirm.request showing the key and value to delete."""
    shown = []
    def fake_show(title, detail):
        shown.append((title, detail))

    confirm.bind(fake_show, lambda: None, None)

    memory_manager.remember("old_project", "Build Mark VI armor", category="projects")

    msg = memory_manager.forget_memory("old_project", category="projects")
    assert "[CONFIRMATION_PENDING]" in msg
    assert len(shown) == 1
    title, detail = shown[0]
    assert "FORGET" in title.upper()
    assert "old_project" in detail
    assert "Build Mark VI armor" in detail

    # Not deleted yet before user confirms
    mem = memory_manager.load_memory()
    assert "old_project" in mem.get("projects", {})


def test_forget_memory_accept_executes_deletion():
    """When user confirms via confirm.resolve(accepted=True), the entry is erased."""
    shown = []
    log_calls = []
    confirm.bind(
        show=lambda t, d: shown.append((t, d)),
        hide=lambda: None,
        log=lambda m: log_calls.append(m),
    )
    memory_manager.remember("friend", "Pepper Potts", category="relationships")

    memory_manager.forget_memory("friend", category="relationships")
    assert len(shown) == 1

    confirm.resolve(accepted=True)
    # Give the worker thread a moment to complete save
    time.sleep(0.1)

    mem = memory_manager.load_memory()
    assert "friend" not in mem.get("relationships", {})
    assert any("Forgotten: relationships/friend" in m for m in log_calls)


def test_forget_memory_cancel_preserves_entry():
    """When user cancels via confirm.resolve(accepted=False), the entry remains."""
    shown = []
    log_calls = []
    confirm.bind(
        show=lambda t, d: shown.append((t, d)),
        hide=lambda: None,
        log=lambda m: log_calls.append(m),
    )
    memory_manager.remember("diet", "No gluten", category="preferences")

    memory_manager.forget_memory("diet", category="preferences")
    assert len(shown) == 1

    confirm.resolve(accepted=False)
    time.sleep(0.05)

    mem = memory_manager.load_memory()
    assert "diet" in mem.get("preferences", {})
    assert mem["preferences"]["diet"]["value"] == "No gluten"
    assert any("Cancelled" in m for m in log_calls)


def test_forget_nonexistent_key_returns_not_found_without_gate():
    """Nonexistent keys return Not found without opening a confirmation gate."""
    shown = []
    confirm.bind(show=lambda t, d: shown.append((t, d)), hide=lambda: None, log=None)
    msg = memory_manager.forget_memory("ghost_key", category="notes")
    assert "Not found: notes/ghost_key" in msg
    assert len(shown) == 0
    assert confirm.pending_title() == ""
