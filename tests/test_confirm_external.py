import pytest
from pathlib import Path
from unittest.mock import patch, MagicMock

import core.confirm as confirm
from actions.send_message import send_message
from actions.file_controller import file_controller, list_files


@pytest.fixture(autouse=True)
def reset_confirm_state():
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


def test_send_message_blocked_without_confirmation():
    """send_message must NOT execute without explicit confirmation."""
    # Headless / no UI bound -> refuses execution
    res = send_message({
        "receiver": "Carlos",
        "message_text": "Reunião confirmada às 15h.",
        "platform": "whatsapp",
    })
    assert "cannot confirm" in res.lower() or "interface is not available" in res.lower()

    # With UI bound -> parks behind HUD gate, does not execute immediately
    shown = []
    confirm.bind(show=lambda t, d: shown.append((t, d)), hide=lambda: None)

    res = send_message({
        "receiver": "Carlos",
        "message_text": "Reunião confirmada às 15h.",
        "platform": "whatsapp",
    })
    assert "[CONFIRMATION_PENDING]" in res
    assert len(shown) == 1
    assert "Carlos" in shown[0][1]
    assert "Reunião confirmada às 15h." in shown[0][1]


def test_send_message_blocked_with_mismatched_confirmation():
    """Mismatched recipient or text must NOT bypass confirmation."""
    res = send_message({
        "receiver": "Carlos",
        "message_text": "Reunião confirmada às 15h.",
        "platform": "whatsapp",
        "confirmed_receiver": "Carlos",
        "confirmed_text": "Texto diferente",  # Mismatch!
    })
    assert "cannot confirm" in res.lower()


def test_send_message_allowed_with_exact_confirmation():
    """Exact recipient and text confirmation allows immediate execution."""
    with patch("actions.send_message._resolve_platform", return_value=lambda r, m: f"Message sent to {r} via WhatsApp."):
        res = send_message({
            "receiver": "Carlos",
            "message_text": "Reunião confirmada às 15h.",
            "platform": "whatsapp",
            "confirmed_receiver": "Carlos",
            "confirmed_text": "Reunião confirmada às 15h.",
        })
        assert "Message sent to Carlos" in res


def test_delete_data_blocked_without_confirmation(tmp_path, monkeypatch):
    """delete_data action must be blocked without matching confirmation."""
    test_file = tmp_path / "important_data.txt"
    test_file.write_text("critical", encoding="utf-8")

    monkeypatch.setattr("actions.file_controller._is_safe_path", lambda p: True)

    # Without confirmation -> refused when no UI
    res = file_controller({
        "action": "delete",
        "path": str(tmp_path),
        "name": "important_data.txt",
    })
    assert "cannot confirm" in res.lower()
    assert test_file.exists()


def test_delete_data_allowed_with_confirmation(tmp_path, monkeypatch):
    """delete_data action executes when target is explicitly confirmed."""
    test_file = tmp_path / "trash_me.txt"
    test_file.write_text("delete this", encoding="utf-8")

    monkeypatch.setattr("actions.file_controller._is_safe_path", lambda p: True)
    monkeypatch.setattr("actions.file_controller._safe_trash", lambda p: "Moved to Trash: trash_me.txt")

    res = file_controller({
        "action": "delete",
        "path": str(tmp_path),
        "name": "trash_me.txt",
        "confirmed_target": "trash_me.txt",
    })
    assert "Moved to Trash" in res


def test_publish_blocked_and_allowed():
    """Publish action requires matching platform and exact content."""
    executed = []
    def do_publish():
        executed.append(True)
        return "Published"

    # Blocked without confirmation
    res = confirm.gate_external_action(
        action_type="publish",
        details={"platform": "Twitter", "content": "Hello World!"},
        run_fn=do_publish,
        explicit_confirmation=None,
    )
    assert "cannot confirm" in res.lower()
    assert not executed

    # Blocked with mismatched content
    res = confirm.gate_external_action(
        action_type="publish",
        details={"platform": "Twitter", "content": "Hello World!"},
        run_fn=do_publish,
        explicit_confirmation={"platform": "Twitter", "content": "Different!"},
    )
    assert "cannot confirm" in res.lower()
    assert not executed

    # Allowed with exact match
    res = confirm.gate_external_action(
        action_type="publish",
        details={"platform": "Twitter", "content": "Hello World!"},
        run_fn=do_publish,
        explicit_confirmation={"platform": "Twitter", "content": "Hello World!"},
    )
    assert res == "Published"
    assert executed == [True]


def test_financial_blocked_and_allowed():
    """Financial action requires matching amount and recipient."""
    executed = []
    def do_transfer():
        executed.append(True)
        return "Transferred"

    # Blocked without confirmation
    res = confirm.gate_external_action(
        action_type="financial",
        details={"amount": "R$ 150,00", "recipient": "Empresa X"},
        run_fn=do_transfer,
        explicit_confirmation=None,
    )
    assert "cannot confirm" in res.lower()
    assert not executed

    # Blocked with mismatched amount
    res = confirm.gate_external_action(
        action_type="financial",
        details={"amount": "R$ 150,00", "recipient": "Empresa X"},
        run_fn=do_transfer,
        explicit_confirmation={"amount": "R$ 200,00", "recipient": "Empresa X"},
    )
    assert "cannot confirm" in res.lower()
    assert not executed

    # Allowed with exact match
    res = confirm.gate_external_action(
        action_type="financial",
        details={"amount": "R$ 150,00", "recipient": "Empresa X"},
        run_fn=do_transfer,
        explicit_confirmation={"amount": "R$ 150,00", "recipient": "Empresa X"},
    )
    assert res == "Transferred"
    assert executed == [True]


def test_local_actions_run_without_confirmation(tmp_path, monkeypatch):
    """Simple local actions (list, read, move) execute without human confirmation prompt."""
    monkeypatch.setattr("actions.file_controller._is_safe_path", lambda p: True)

    file_a = tmp_path / "a.txt"
    file_a.write_text("content", encoding="utf-8")

    # Listing directory should not trigger confirmation gate
    res = file_controller({
        "action": "list",
        "path": str(tmp_path),
    })
    assert "cannot confirm" not in res.lower()
    assert "[CONFIRMATION_PENDING]" not in res

    # Moving file should execute and record undo, not block on gate
    res = file_controller({
        "action": "move",
        "path": str(tmp_path),
        "name": "a.txt",
        "destination": str(tmp_path / "b.txt"),
    })
    assert "cannot confirm" not in res.lower()
    assert "[CONFIRMATION_PENDING]" not in res
    assert (tmp_path / "b.txt").exists()


def test_no_automatic_resend_on_failure():
    """Automatic resend on unconfirmed delivery/failure is strictly forbidden."""
    assert confirm.is_auto_resend_allowed("send_message") is False
    assert confirm.is_auto_resend_allowed("financial") is False
    assert confirm.is_auto_resend_allowed("publish") is False
    assert confirm.is_auto_resend_allowed("delete_data") is False
