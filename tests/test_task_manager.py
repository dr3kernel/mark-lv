"""
tests/test_task_manager.py — Tests for central task manager and cancellation system (Parte A).
"""

import threading
import time
import pytest
from unittest.mock import MagicMock, patch

from core import task_manager
from core.task_manager import Task, TaskState, TaskStep, TaskCancelledError
from actions import computer_control, browser_control, send_message


@pytest.fixture(autouse=True)
def reset_task_manager_state():
    """Reset task manager state before and after each test."""
    task_manager.reset_cancellation()
    task_manager._default_manager._tasks.clear()
    task_manager._default_manager._active_task_id = None
    task_manager._default_manager._cancel_callbacks.clear()
    yield
    task_manager.reset_cancellation()
    task_manager._default_manager._tasks.clear()
    task_manager._default_manager._active_task_id = None
    task_manager._default_manager._cancel_callbacks.clear()


def test_task_lifecycle_states():
    """Verify task and step state transitions: pendente -> executando -> concluída."""
    task = task_manager.create_task("test_workflow", steps=["step_1", "step_2"])
    assert task.state == TaskState.PENDING
    assert task.state.value == "pendente"
    assert len(task.steps) == 2
    assert task.steps[0].status == "pendente"

    task.start()
    assert task.state == TaskState.RUNNING
    assert task.state.value == "executando"

    # Step 1 execution
    task.steps[0].start()
    assert task.steps[0].status == "executando"
    task.steps[0].complete(result="ok")
    assert task.steps[0].status == "concluída"

    # Step 2 execution
    task.steps[1].start()
    task.steps[1].complete(result="done")
    assert task.steps[1].status == "concluída"

    task.complete(outcome="Workflow finalizado com êxito")
    assert task.state == TaskState.COMPLETED
    assert task.state.value == "concluída"
    assert task.outcome_detail == "Workflow finalizado com êxito"


def test_stop_mid_typing():
    """Verify that in-progress typing is interrupted mid-way when cancel is triggered."""
    typed_keys = []

    def fake_typewrite(ch, **kwargs):
        typed_keys.append(ch)

    with patch.object(computer_control, "pyautogui") as mock_pyautogui, \
         patch.object(computer_control, "_require_pyautogui"), \
         patch.object(computer_control, "_has_window_focus", return_value=True), \
         patch("core.text_quality.revise_text", side_effect=lambda x, **kw: x):
        mock_pyautogui.typewrite = fake_typewrite

        result_holder = {}

        def worker():
            # Type 20 characters with 30ms interval each (total ~600ms)
            result = computer_control._type("abcdefghijklmnopqrst", interval=0.03)
            result_holder["result"] = result

        t = threading.Thread(target=worker)
        t.start()

        # Wait a moment for typing to start, then trigger emergency stop
        time.sleep(0.08)
        task_manager.emergency_stop()
        t.join(timeout=2.0)

        assert not t.is_alive()
        assert task_manager.is_cancelled() is True
        result = result_holder.get("result", "")
        assert "cancelled" in result.lower()
        # Should not have typed all 20 characters
        assert len(typed_keys) < 20


def test_stop_between_steps():
    """Verify that multi-step tasks stop and do not run subsequent steps after cancel."""
    task = task_manager.create_task("multi_step_flow", steps=["download", "process", "upload"])
    task.start()

    # Step 1 succeeds
    task.steps[0].start()
    task.steps[0].complete()
    assert task.steps[0].status == "concluída"

    # User triggers cancellation between step 1 and step 2
    task.cancel(reason="Usuário pediu para parar")
    assert task.is_cancelled() is True
    assert task.state == TaskState.CANCELLED
    assert task.state.value == "cancelada"

    # Step 2 & 3 must be cancelled and not run
    assert task.steps[1].status == "cancelada"
    assert task.steps[2].status == "cancelada"

    # If step 2 tries to run, checking cancellation stops it
    with pytest.raises(TaskCancelledError):
        task.check_cancelled()


def test_no_action_executed_after_cancellation():
    """After cancellation is active, computer_control, browser_control, and send_message refuse actions."""
    task_manager.emergency_stop()
    assert task_manager.is_cancelled() is True

    # 1. computer_control actions
    with patch.object(computer_control, "pyautogui") as mock_pyautogui, \
         patch.object(computer_control, "_require_pyautogui"):
        res_click = computer_control.computer_control({"action": "click", "x": 100, "y": 200})
        assert "cancelled" in res_click.lower()
        mock_pyautogui.click.assert_not_called()

        res_type = computer_control.computer_control({"action": "type", "text": "secret"})
        assert "cancelled" in res_type.lower()
        mock_pyautogui.typewrite.assert_not_called()

        res_hotkey = computer_control.computer_control({"action": "hotkey", "keys": "ctrl+c"})
        assert "cancelled" in res_hotkey.lower()
        mock_pyautogui.hotkey.assert_not_called()

    # 2. browser_control actions
    res_browser = browser_control.browser_control({"action": "go_to", "url": "https://google.com"})
    assert "cancelled" in res_browser.lower()

    # 3. send_message actions
    with patch.object(send_message, "pyautogui") as mock_msg_pyautogui, \
         patch.object(send_message, "_require_pyautogui"):
        res_msg = send_message.send_message({
            "receiver": "Alice",
            "message_text": "Hello world",
            "platform": "whatsapp"
        })
        assert "cancelled" in res_msg.lower()
        mock_msg_pyautogui.press.assert_not_called()
        mock_msg_pyautogui.hotkey.assert_not_called()


def test_voice_command_cancel_detection():
    """Test voice phrases for cancellation are correctly recognized."""
    positive_phrases = [
        "Jarvis, pare",
        "jarvis, pare agora",
        "para tudo",
        "pare tudo",
        "cancela",
        "cancela tudo",
        "parar",
        "abortar",
        "stop",
    ]
    for phrase in positive_phrases:
        assert task_manager.is_cancel_voice_command(phrase) is True, f"Failed for '{phrase}'"

    negative_phrases = [
        "como está o clima hoje?",
        "abrir o navegador e buscar python",
        "digite uma mensagem para o João",
        "qual a previsão do tempo",
    ]
    for phrase in negative_phrases:
        assert task_manager.is_cancel_voice_command(phrase) is False, f"False positive for '{phrase}'"


def test_emergency_callbacks():
    """Emergency stop notifies registered callbacks (such as audio interrupt)."""
    callback_called = threading.Event()

    def dummy_callback():
        callback_called.set()

    task_manager.register_cancel_callback(dummy_callback)
    task_manager.emergency_stop()

    assert callback_called.is_set()


def test_hotkey_emergency_trigger():
    """EmergencyStopHotkey triggers the callback directly without AI involvement."""
    from core.hotkey import EmergencyStopHotkey

    triggered = threading.Event()
    hotkey = EmergencyStopHotkey(on_trigger=lambda: triggered.set())
    hotkey.trigger()
    assert triggered.is_set()
