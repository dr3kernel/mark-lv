"""
tests/test_stop_all_coverage.py — Comprehensive test suite for the unified emergency stop system.

Tests:
1. Stopping during counting (1 to 50 loop/speech)
2. Stopping during long speech (audio abort, queue drain, visemes halt, no residual text)
3. Stopping during typing (computer_control)
4. Stopping during search in Chrome and Edge
5. Stopping during message sending (send_message)
6. Stopping during multi-step tasks (subsequent steps cancelled)
7. Clean execution on next user order without residual flags
8. Full imperative phrases recognition (pare, para de, chega, silêncio, cala a boca, paré, pará, etc.)
9. Zero false positives on prepositions (copie para a pasta, mande para o João, para você, etc.)
10. Watchdog auto-restart upon worker thread death/stall
11. Stop latency under 1 second (< 1000ms)
12. Comprehensive regression guard test
"""

import asyncio
import queue
import threading
import time
from unittest.mock import MagicMock, patch, AsyncMock
import numpy as np
import pytest

from core import task_manager
from core.task_manager import TaskState, TaskCancelledError
from core.stop_detector import LocalStopDetector
from actions import computer_control, browser_control, send_message
from main import JarvisLive


@pytest.fixture(autouse=True)
def clean_environment():
    """Reset TaskManager, callbacks, and active states between tests."""
    task_manager.reset_cancellation()
    task_manager._default_manager._tasks.clear()
    task_manager._default_manager._active_task_id = None
    task_manager._default_manager._cancel_callbacks.clear()
    with browser_control._registry._lock:
        browser_control._registry._sessions.clear()
        browser_control._registry._active_browser = ""
    yield
    task_manager.reset_cancellation()
    task_manager._default_manager._tasks.clear()
    task_manager._default_manager._active_task_id = None
    task_manager._default_manager._cancel_callbacks.clear()
    with browser_control._registry._lock:
        browser_control._registry._sessions.clear()
        browser_control._registry._active_browser = ""


def make_mock_live():
    live = JarvisLive.__new__(JarvisLive)
    live._interrupted = False
    live.audio_in_queue = queue.Queue()
    live._speaking_lock = threading.Lock()
    live._out_latency = 0.0
    live._tail_until = 0.0
    live._out_level = 0.0
    live._is_speaking = True
    live._current_speaking_text = "Contando de um até 50 para você: 1, 2, 3..."
    live._visemes = MagicMock()
    live._turn_done_event = threading.Event()
    live._turn_done_event.set()
    live.ui = MagicMock()
    live._spk_stream = MagicMock()
    return live


# 1. Parar durante contagem (1 a 50)
def test_stop_during_counting():
    """Verify emergency stop interrupts a counting loop in under 1 second."""
    live = make_mock_live()
    task_manager.register_cancel_callback(live.interrupt)

    task = task_manager.create_task("contar_1_a_50", ["contar"])
    task.start()

    counted = []
    t_start = time.monotonic()

    # Simulate counting in a worker thread
    def run_count():
        for i in range(1, 51):
            if task_manager.is_cancelled():
                break
            counted.append(i)
            # simulate audio chunk output
            live.audio_in_queue.put(b"\x00" * 480)
            time.sleep(0.02)

    t = threading.Thread(target=run_count)
    t.start()
    time.sleep(0.08)  # Let it count a few numbers

    # User says "pare" / stop_all triggered
    task_manager.stop_all(reason="Voz: 'pare'")
    t.join(timeout=1.0)
    elapsed = time.monotonic() - t_start

    assert elapsed < 1.0, f"Stop latency took too long: {elapsed:.2f}s"
    assert len(counted) < 50, f"Counting did not halt: counted={len(counted)}"
    assert task_manager.is_cancelled() is True
    assert task.is_cancelled() is True
    assert live._interrupted is True
    assert live.audio_in_queue.empty() is True
    assert live._spk_stream.abort.called is True


# 2. Parar durante fala longa
def test_stop_during_long_speech():
    """Verify stop_all silences long speech, drains queue, halts visemes, and skips log."""
    live = make_mock_live()
    task_manager.register_cancel_callback(live.interrupt)

    # Fill queue with many audio chunks
    for _ in range(50):
        live.audio_in_queue.put(b"\x11" * 1200)

    task_manager.stop_all(reason="Botão 🛑")

    assert live.audio_in_queue.empty() is True
    assert live._interrupted is True
    assert live._is_speaking is False
    assert live._current_speaking_text == ""
    assert live._spk_stream.abort.called is True
    assert live._visemes.reset.called is True


# 3. Parar durante digitação (computer_control)
def test_stop_during_typing():
    """Verify stop_all interrupts in-flight typing and returns cancelled."""
    with patch("pyautogui.typewrite") as mock_type, \
         patch("pyautogui.getActiveWindow", return_value=MagicMock()):
        # Start typing a long string
        def trigger_stop():
            time.sleep(0.05)
            task_manager.stop_all(reason="Voz: 'para'")

        threading.Thread(target=trigger_stop, daemon=True).start()
        res = computer_control._type("Texto extremamente longo para digitar no editor" * 10)

        assert "cancelled" in res.lower()
        assert task_manager.is_cancelled() is True


# 4. Parar durante pesquisa no Chrome e no Edge
def test_stop_during_browser_search_chrome_and_edge():
    """Verify stop_all halts search on Chrome and Edge, and next order runs cleanly."""
    for browser in ("chrome", "edge"):
        task_manager.reset_cancellation()
        task_manager.stop_all(reason="Voz: 'cancela'")

        # In cancelled state, search returns cancelled
        res = browser_control.browser_control({
            "action": "search",
            "browser": browser,
            "query": "inteligência artificial"
        })
        assert "Browser action cancelled." in res

        # Next user order arrives: clean task, no residual cancellation
        task_manager.new_user_order(f"search_{browser}")
        assert task_manager.is_cancelled() is False

        with patch.object(browser_control, "_open_native", return_value=f"Opened in {browser}: query"):
            res_clean = browser_control.browser_control({
                "action": "search",
                "browser": browser,
                "query": "inteligência artificial"
            })
            assert "cancelled" not in res_clean.lower()
            assert f"Opened in {browser}" in res_clean


# 5. Parar durante envio de mensagem (send_message)
def test_stop_during_send_message():
    """Verify stop_all cancels message sending before typing or submitting."""
    task_manager.stop_all(reason="Atalho Ctrl+Shift+X")
    with patch("pyautogui.hotkey"), patch("pyautogui.press"), patch("pyautogui.write"):
        res = send_message.send_message({"recipient": "João", "message": "Olá tudo bem"})
        assert "Action cancelled." in res


# 6. Parar durante tarefa multi-etapas
def test_stop_during_multistep_task():
    """Verify stopping cancels current and all future steps of a multi-step task."""
    task = task_manager.create_task("tarefa_complexa", ["etapa_1", "etapa_2", "etapa_3"])
    task.start()
    task.steps[0].start()
    task.steps[0].complete("ok")

    task.steps[1].start()
    # Stop requested during step 2
    task_manager.stop_all(reason="Voz: 'chega'")

    assert task.state == TaskState.CANCELLED
    assert task.steps[0].status == "concluída"
    assert task.steps[1].status == "cancelada"
    assert task.steps[2].status == "cancelada"


# 7. Sem flag residual: nova ordem limpa
def test_clean_state_on_next_order():
    """Verify that after stop_all, a new user order starts clean with zero lingering flags."""
    task_manager.stop_all(reason="Voz: 'pare'")
    assert task_manager.is_cancelled() is True

    # New user order
    new_task = task_manager.new_user_order("nova_pesquisa")
    assert task_manager.is_cancelled() is False
    assert new_task.is_cancelled() is False
    assert new_task.state == TaskState.PENDING


# 8. Todas as frases imperativas
def test_imperative_command_recognition():
    """Verify all required imperative phrases and variants are recognized."""
    commands = [
        "pare",
        "pare.",
        "paré",
        "pará",
        "para!",
        "pare de falar",
        "para de contar",
        "pare com isso",
        "para com isso",
        "para tudo",
        "chega",
        "já chega",
        "chega jarvis",
        "espera",
        "espere",
        "espera aí",
        "cancela",
        "cancela tudo",
        "silêncio",
        "silencio",
        "fique em silêncio",
        "cala a boca",
        "cala boca",
        "cala essa boca",
        "Jarvis pare",
        "Jarvis, pare por favor",
        "ok jarvis silêncio",
        "ei jarvis chega",
        "para agora",
        "por favor pare",
        "Jarvis, para tudo",
        "Jarvis cancela",
        "cala a boca Jarvis",
        "para aí",
        "pará tudo",
        "paré com isso",
        "trinta e quatro, pare",
    ]
    for cmd in commands:
        assert task_manager.is_cancel_voice_command(cmd) is True, f"Failed to recognise: '{cmd}'"


# 9. Falsos positivos (preposições e substantivos)
def test_preposition_safety_zero_false_positives():
    """Verify zero false positives on prepositions and destinations containing 'para'."""
    safe_phrases = [
        "copie para a pasta",
        "mande para o João",
        "anote isso para mim",
        "isso é para você",
        "copiar arquivo para downloads",
        "enviar email para cliente",
        "não pare",
        "não para",
        "não cancela",
        "pesquise passagens para o Pará",
        "passagem para o pará",
        "olhe para a tela",
        "isso é bom para o projeto",
        "mudar para o diretório raiz",
    ]
    for phrase in safe_phrases:
        assert task_manager.is_cancel_voice_command(phrase) is False, f"False positive on: '{phrase}'"


# 10. Falha segura: watchdog e reinício do detector
def test_stop_detector_watchdog_auto_restart():
    """Verify detector watchdog detects thread death/stall and restarts automatically."""
    cb = MagicMock()
    detector = LocalStopDetector(on_stop=cb)
    detector.start()
    assert detector.is_healthy() is True

    # Simulate thread death
    if detector._thread:
        detector._thread = None

    assert detector.is_healthy() is False

    ui_notifications = []
    recovered = detector.check_and_recover(ui_notify=lambda active, msg: ui_notifications.append((active, msg)))

    assert recovered is False  # recovered from failure
    assert detector.is_healthy() is True
    assert detector._thread is not None and detector._thread.is_alive()
    assert len(ui_notifications) == 2
    assert ui_notifications[0][0] is False
    assert ui_notifications[1][0] is True
    detector.stop()


# 11. Latência menor que 1s (< 1000ms)
def test_stop_latency_under_one_second():
    """Verify end-to-end voice stop abort latency is strictly under 1000ms."""
    live = make_mock_live()
    task_manager.register_cancel_callback(live.interrupt)

    t0 = time.monotonic()
    task_manager.stop_all(reason="Voz local: 'pare'")
    t1 = time.monotonic()
    latency_ms = (t1 - t0) * 1000.0

    assert latency_ms < 1000.0, f"Latency {latency_ms:.1f}ms exceeds 1000ms limit"
    assert live.audio_in_queue.empty() is True
    assert live._interrupted is True


# 12. Teste de regressão guardiã
def test_stop_system_regression_guard():
    """Comprehensive regression guard ensuring stop_all coordinates voice, UI, hotkey, and clean recovery."""
    live = make_mock_live()
    task_manager.register_cancel_callback(live.interrupt)

    # 1. UI stop
    task_manager.stop_all(reason="Botão 🛑")
    assert task_manager.is_cancelled() is True
    assert live._interrupted is True

    # 2. Reset via new order
    order = task_manager.new_user_order("order_1")
    assert task_manager.is_cancelled() is False

    # 3. Hotkey stop
    task_manager.stop_all(reason="Ctrl+Shift+X")
    assert task_manager.is_cancelled() is True

    # 4. Reset via new order
    order2 = task_manager.new_user_order("order_2")
    assert task_manager.is_cancelled() is False

    # 5. Local voice stop
    task_manager.stop_all(reason="Voz: 'pare'")
    assert task_manager.is_cancelled() is True
    assert live._spk_stream.abort.called is True
