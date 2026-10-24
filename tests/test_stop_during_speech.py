"""
tests/test_stop_during_speech.py — Tests verifying speech interruption via local stop detector,
global hotkey (Ctrl+Shift+X), and UI emergency stop button.
"""

import queue
import threading
import time
from unittest.mock import MagicMock, patch
import pytest

from core import task_manager
from core.stop_detector import LocalStopDetector
from core.task_manager import TaskState


@pytest.fixture(autouse=True)
def clean_task_manager():
    task_manager.reset_cancellation()
    task_manager._default_manager._tasks.clear()
    task_manager._default_manager._active_task_id = None
    task_manager._default_manager._cancel_callbacks.clear()
    yield
    task_manager.reset_cancellation()
    task_manager._default_manager._tasks.clear()
    task_manager._default_manager._active_task_id = None
    task_manager._default_manager._cancel_callbacks.clear()


def make_mock_live():
    from main import JarvisLive
    live = JarvisLive.__new__(JarvisLive)
    live._interrupted = False
    live.audio_in_queue = queue.Queue()
    live._speaking_lock = threading.Lock()
    live._out_latency = 0.0
    live._tail_until = 0.0
    live._out_level = 0.0
    live._is_speaking = True
    live._current_speaking_text = "Contando números..."
    live._visemes = MagicMock()
    live._turn_done_event = threading.Event()
    live._turn_done_event.set()
    live.ui = MagicMock()
    live._spk_stream = MagicMock()
    return live


def test_stop_command_variations_and_preposition_safety():
    """Verify imperative stop commands in any form trigger cancellation
    while prepositions do not."""
    stop_phrases = [
        "pare",
        "Pare",
        "Jarvis, pare",
        "jarvis, pare!",
        "pare de contar",
        "Jarvis, pare de contar",
        "pare de executar a ação",
        "por favor pare de falar",
        "para de contar",
        "Jarvis, para de contar",
        "para de executar",
        "para de executar o script agora",
        "pare com isso",
        "para com isso",
        "Jarvis, para com isso!",
        "chega",
        "Chega!",
        "já chega",
        "chega jarvis",
        "chega disso",
        "espera",
        "Espera!",
        "espera aí",
        "Jarvis, espera um pouco",
        "cancela",
        "cancela tudo",
        "cancelar",
        "Jarvis, cancela essa ação",
        "silêncio",
        "silencio",
        "Silêncio!",
        "Jarvis, silêncio por favor",
        "cala a boca",
        "Cala a boca, Jarvis!",
        "cala boca",
        "cala essa boca",
        "para tudo",
        "Para tudo!",
        "Jarvis, para tudo agora",
        "para",
        "Para!",
        "Jarvis, para",
        "basta",
        "Basta!",
        # Middle of sentence
        "olha aqui, pare de contar imediatamente",
        "por favor, no meio da frase para com isso",
        "atenção, silêncio agora",
        "então Jarvis cancela isso",
    ]
    for p in stop_phrases:
        assert task_manager.is_cancel_voice_command(p) is True, f"Failed to match stop phrase: {p}"

    preposition_phrases = [
        "copie para a pasta",
        "Copie para a pasta documentos",
        "mande para o João",
        "Mande uma mensagem para o João",
        "isso é para você",
        "Comprar passagem para São Paulo",
        "Olhe para a câmera",
        "Traga um relatório para mim",
        "Ir para a página de login",
        "não pare agora",
        "não para de funcionar",
    ]
    for p in preposition_phrases:
        assert task_manager.is_cancel_voice_command(p) is False, f"False positive on preposition: {p}"


def test_stop_detector_echo_prevention():
    """LocalStopDetector must NOT trigger if the recognized stop word is part of the assistant's
    own synthesized speech (echo), but MUST trigger when interrupting unrelated speech."""
    triggered = []

    # Case 1: Assistant is speaking unrelated text (e.g. counting) -> MUST trigger
    speaking_state = {"is_speaking": True, "text": "Contando: um, dois, três, quatro, cinco..."}
    detector = LocalStopDetector(
        on_stop=lambda t: triggered.append(t),
        is_self_speaking_fn=lambda: (speaking_state["is_speaking"], speaking_state["text"]),
    )

    # Directly call speech handler with recognized "pare"
    with patch("core.task_manager.is_cancel_voice_command", return_value=True):
        with patch.object(detector, "_model") as mock_model:
            mock_seg = MagicMock()
            mock_seg.text = "pare"
            mock_model.transcribe.return_value = ([mock_seg], None)
            detector._process_speech = LocalStopDetector._process_speech.__get__(detector)
            detector._process_speech(MagicMock())

    assert len(triggered) == 1
    assert triggered[0] == "pare"

    # Case 2: Assistant itself is reading text containing the word "pare" -> MUST NOT trigger (echo)
    triggered.clear()
    speaking_state["text"] = "Você pode dizer pare para interromper a contagem."
    with patch("core.task_manager.is_cancel_voice_command", return_value=True):
        with patch.object(detector, "_model") as mock_model:
            mock_seg = MagicMock()
            mock_seg.text = "pare"
            mock_model.transcribe.return_value = ([mock_seg], None)
            detector._process_speech(MagicMock())

    assert len(triggered) == 0, "Echo prevention should have suppressed triggering on assistant's own words"


def test_interrupt_drains_audio_queue_and_aborts_speaker_stream():
    """JarvisLive.interrupt() must drain queued audio chunks and abort the hardware playback stream."""
    live = make_mock_live()
    for _ in range(15):
        live.audio_in_queue.put_nowait(b"\x00" * 2400)

    # Call interrupt
    live.interrupt()

    assert live.audio_in_queue.empty() is True
    assert live._spk_stream.abort.called is True
    assert live._spk_stream.start.called is True
    assert live._is_speaking is False
    assert live._current_speaking_text == ""
    assert live._turn_done_event.is_set() is False


def test_local_stop_callback_cancels_task_and_interrupts_speech():
    """When _on_local_stop_detected is called, active tasks are cancelled and speech is interrupted."""
    # Setup active task
    task = task_manager.create_task("automated_typing", steps=["step1", "step2"])
    task.start()
    assert task.state == TaskState.RUNNING

    live = make_mock_live()
    for _ in range(5):
        live.audio_in_queue.put_nowait(b"\x00" * 2400)

    # User says "Jarvis, pare" during speech
    live._on_local_stop_detected("Jarvis, pare")

    # 1. Active task is cancelled
    assert task_manager.is_cancelled() is True
    assert task.state == TaskState.CANCELLED

    # 2. Audio playback is halted and drained
    assert live.audio_in_queue.empty() is True
    assert live._spk_stream.abort.called is True
    assert live._is_speaking is False


def test_emergency_hotkey_ctrl_shift_x_silences_speech_and_cancels_task():
    """Emergency hotkey handler (_on_emergency_stop) silences speech and halts tasks immediately."""
    task = task_manager.create_task("background_process", steps=["stepA"])
    task.start()

    live = make_mock_live()
    live.audio_in_queue.put_nowait(b"\x00" * 4800)

    # Trigger hotkey callback
    live._on_emergency_stop()

    assert task_manager.is_cancelled() is True
    assert task.state == TaskState.CANCELLED
    assert live.audio_in_queue.empty() is True
    assert live._spk_stream.abort.called is True
    assert live._is_speaking is False


def test_ui_emergency_stop_button_silences_speech_via_callback():
    """The 🛑 button in UI triggers task_manager.emergency_stop(), which must silence speech."""
    live = make_mock_live()
    live.audio_in_queue.put_nowait(b"\x00" * 2400)

    # Register interrupt callback as done in JarvisLive.__init__
    task_manager.register_cancel_callback(live.interrupt)

    # UI button calls task_manager.emergency_stop()
    task_manager.emergency_stop()

    assert live.audio_in_queue.empty() is True
    assert live._spk_stream.abort.called is True
    assert live._is_speaking is False


def test_stop_detector_latency_under_one_second_and_no_private_log(caplog):
    """Verify that local voice stop detection has audio-to-abort latency < 1000ms,
    drains the audio queue to prevent backlog, and logs latency without private content."""
    import logging
    import numpy as np
    from unittest.mock import MagicMock
    from core.stop_detector import LocalStopDetector

    triggered = []
    live = make_mock_live()

    def on_stop(text: str):
        triggered.append(text)
        live.interrupt()

    detector = LocalStopDetector(on_stop=on_stop)

    # Mock Whisper inference to simulate realistic CPU processing time (150ms)
    mock_model = MagicMock()
    mock_seg = MagicMock()
    mock_seg.text = "pare"

    def simulated_inference(*args, **kwargs):
        time.sleep(0.15)
        return ([mock_seg], None)

    mock_model.transcribe.side_effect = simulated_inference
    detector._model = mock_model
    detector._ready = True
    detector.start()

    with caplog.at_level(logging.INFO):
        # Feed 20 frames rapidly to simulate incoming audio while assistant was speaking
        pcm_frame = (np.ones(1024, dtype=np.int16) * 2000)
        for _ in range(20):
            detector.feed(pcm_frame)
            time.sleep(0.01)

        # Wait for detector to trigger abort
        t0 = time.time()
        while not triggered and time.time() - t0 < 3.0:
            time.sleep(0.05)

        detector.stop()

    # 1. Verification of trigger and latency
    assert len(triggered) >= 1
    assert triggered[0] == "pare"
    assert detector.last_latency_ms < 1000.0, f"Latency exceeded 1s: {detector.last_latency_ms:.1f}ms"
    assert detector.last_latency_ms > 0.0

    # 2. Queue backlog prevention: queue is fully drained
    assert detector._queue.qsize() == 0

    # 3. Hardware playback is aborted
    assert live._spk_stream.abort.called is True
    assert live._is_speaking is False

    # 4. Latency log is present and free of private/transcribed content
    stop_logs = [rec.message for rec in caplog.records if "[STOP_LATENCY]" in rec.message]
    assert len(stop_logs) >= 1
    log_msg = stop_logs[0]
    assert "Total latency:" in log_msg
    assert "inference:" in log_msg
    assert "abort:" in log_msg
    # Ensure no spoken content or private text leaked into latency log
    assert "pare" not in log_msg
    assert "password" not in log_msg
    assert "key" not in log_msg


def test_compound_imperative_stop_phrases_interrupt_and_cancel_task():
    """Verify phrases like 'Jarvis, pare de contar' and 'pare de executar ação'
    immediately trigger cancellation and interrupt speech in under 1 second."""
    test_cases = [
        "Jarvis, pare de contar",
        "pare de executar a ação",
        "para de contar",
        "Jarvis, para de contar",
        "para com isso",
        "espera aí",
        "silêncio",
        "cala a boca",
        "para tudo",
    ]

    for phrase in test_cases:
        task_manager.reset_cancellation()
        task = task_manager.create_task("active_job", steps=["step1"])
        task.start()
        assert task.state == TaskState.RUNNING

        live = make_mock_live()
        live.audio_in_queue.put_nowait(b"\x00" * 2400)

        # Trigger callback with recognized phrase
        live._on_local_stop_detected(phrase)

        # Assert immediate task cancellation and speech abort
        assert task_manager.is_cancelled() is True, f"Failed to cancel on '{phrase}'"
        assert task.state == TaskState.CANCELLED, f"Task not cancelled on '{phrase}'"
        assert live.audio_in_queue.empty() is True
        assert live._spk_stream.abort.called is True
        assert live._is_speaking is False
