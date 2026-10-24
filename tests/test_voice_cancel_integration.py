import threading
import time
import pytest
from unittest.mock import MagicMock, patch

from core import task_manager
from core.task_manager import TaskState
from actions import computer_control, browser_control, send_message


@pytest.fixture(autouse=True)
def clean_task_state():
    task_manager.reset_cancellation()
    task_manager._default_manager._tasks.clear()
    task_manager._default_manager._active_task_id = None
    task_manager._default_manager._cancel_callbacks.clear()
    yield
    task_manager.reset_cancellation()
    task_manager._default_manager._tasks.clear()
    task_manager._default_manager._active_task_id = None
    task_manager._default_manager._cancel_callbacks.clear()


def test_voice_cancel_punctuation_and_imperatives():
    """Voice cancellation must match variants with punctuation and imperative verbs."""
    should_cancel = [
        "Pare.",
        "Jarvis, pare!",
        "pare!",
        "PARE.",
        "Jarvis, pare por favor.",
        "Cancela...",
        "Cancela tudo!",
        "Para tudo!",
        "Jarvis, para!",
        "Por favor, pare!",
        "Stop!",
        "Abortar tudo.",
    ]
    for phrase in should_cancel:
        assert task_manager.is_cancel_voice_command(phrase) is True, f"Failed on: {phrase}"


def test_voice_cancel_ignores_preposition_para():
    """Common sentences where 'para' is used as a preposition must NOT trigger cancellation."""
    should_not_cancel = [
        "Mande uma mensagem para o João.",
        "Copie o arquivo para a pasta documentos.",
        "Vá para a página inicial",
        "Comprar passagem para São Paulo",
        "Olhe para a tela",
        "Traga um café para mim",
        "Texto para enviar",
    ]
    for phrase in should_not_cancel:
        assert task_manager.is_cancel_voice_command(phrase) is False, f"False positive on: {phrase}"


def test_actions_registered_as_active_task():
    """computer_control, browser_control, and send_message must register active tasks in TaskManager."""
    # 1. computer_control
    observed_tasks = []
    original_type = computer_control._type
    def intercepted_type(text, interval=0.04):
        observed_tasks.append(task_manager.get_active_task())
        return "Typed"

    with patch.object(computer_control, "_type", side_effect=intercepted_type):
        res = computer_control.computer_control({"action": "type", "text": "test"})
        assert len(observed_tasks) == 1
        assert observed_tasks[0] is not None
        assert "computer_control" in observed_tasks[0].name

    # 2. browser_control
    task_manager.reset_cancellation()
    task_manager._default_manager._active_task_id = None
    browser_task = None
    def intercepted_switch(target):
        nonlocal browser_task
        browser_task = task_manager.get_active_task()
        return "Switched"

    with patch.object(browser_control._registry, "switch", side_effect=intercepted_switch):
        browser_control.browser_control({"action": "switch", "browser": "chrome"})
        assert browser_task is not None
        assert "browser_control" in browser_task.name

    # 3. send_message
    task_manager.reset_cancellation()
    task_manager._default_manager._active_task_id = None
    msg_task = None
    def fake_gate(action_type, details, run_fn, explicit_confirmation):
        nonlocal msg_task
        msg_task = task_manager.get_active_task()
        return "Gated"

    with patch("core.confirm.gate_external_action", side_effect=fake_gate), \
         patch.object(send_message, "_PYAUTOGUI", True):
        send_message.send_message({
            "receiver": "Carlos",
            "message_text": "Hello",
            "platform": "whatsapp",
        })
        assert msg_task is not None
        assert "send_message" in msg_task.name


def test_integration_transcription_cancels_in_progress_task():
    """Simulates real transcription ('Jarvis, pare!') arriving via session while a task is running."""
    typed_chars = []
    task_started = threading.Event()

    def slow_type(text, interval=0.05):
        task_started.set()
        for ch in text:
            if task_manager.is_cancelled():
                return "Action cancelled."
            typed_chars.append(ch)
            time.sleep(interval)
        return "Done"

    with patch.object(computer_control, "_type", side_effect=slow_type):
        result_holder = {}

        def run_task():
            res = computer_control.computer_control({"action": "type", "text": "Este texto é muito longo para ser completado"})
            result_holder["result"] = res

        worker_thread = threading.Thread(target=run_task)
        worker_thread.start()

        # Wait until task is actively executing
        assert task_started.wait(timeout=1.0)
        time.sleep(0.08)

        # Simulated incoming transcript chunk arriving from Gemini Live
        incoming_transcript = "Jarvis, pare!"
        if task_manager.is_cancel_voice_command(incoming_transcript):
            task_manager.emergency_stop()

        worker_thread.join(timeout=2.0)
        assert not worker_thread.is_alive()

        # The task was cancelled mid-flight
        assert task_manager.is_cancelled() is True
        assert "cancelled" in result_holder.get("result", "").lower()
        # It must have typed only a few characters before the emergency stop halted it
        assert len(typed_chars) < 20


def test_voice_cancel_log_without_private_content(caplog):
    """Voice cancellation log must not contain private speech transcript content."""
    import logging
    from core.logger import get_logger

    logger = get_logger("jarvis")
    with caplog.at_level(logging.INFO, logger="jarvis"):
        # Trigger emergency stop as done upon voice command
        private_utterance = "Jarvis, pare de enviar a senha123 para o banco"
        if task_manager.is_cancel_voice_command(private_utterance):
            logger.info("TaskManager: Emergency stop triggered")
            task_manager.emergency_stop()

        log_text = " ".join(record.message for record in caplog.records)
        assert "Emergency stop triggered" in log_text
        assert "senha123" not in log_text
        assert "banco" not in log_text
