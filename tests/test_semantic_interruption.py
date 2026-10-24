"""
tests/test_semantic_interruption.py — Comprehensive test suite for Stage 2D.5.8A.
Auditoria e Correção Definitiva da Interrupção Semântica por Voz.

Validates:
1. Negative test cases: Conversational phrases with negation or stop words MUST NEVER interrupt.
2. Positive test cases: Explicit imperative commands MUST interrupt immediately.
3. Fine-grained intent classification (SPEECH_INTERRUPT, TASK_CANCEL, EMERGENCY_STOP,
   TASK_PAUSE, TASK_RESUME, SYSTEM_SHUTDOWN, SYSTEM_RESTART, CONVERSATIONAL).
4. Speech interruption silences audio without shutting down the assistant.
5. Task cancellation cancels only the active task and preserves unrelated background tasks.
6. Emergency stop cancels all tasks and audio.
7. System shutdown and restart strictly require explicit confirmation gates.
8. Acoustic barge-in preserves semantic precedence when LocalStopDetector is active.
"""

from __future__ import annotations

import queue
import threading
from typing import Any
from unittest.mock import MagicMock, patch
import pytest

from core import task_manager
from core.semantic_intent import (
    VoiceIntentType,
    VoiceIntentResult,
    classify_voice_intent,
)
from core.task_manager import TaskState
from core.offline_intent_router import OfflineIntentRouter, IntentStatus
from main import JarvisLive


@pytest.fixture(autouse=True)
def clean_environment():
    """Reset TaskManager, callbacks, and active states between tests."""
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
    live = JarvisLive.__new__(JarvisLive)
    live._interrupted = False
    live.audio_in_queue = queue.Queue()
    live._speaking_lock = threading.Lock()
    live._out_latency = 0.0
    live._tail_until = 0.0
    live._out_level = 0.0
    live._is_speaking = True
    live._current_speaking_text = "JARVIS explicando a teoria da relatividade..."
    live._visemes = MagicMock()
    live._turn_done_event = threading.Event()
    live._turn_done_event.set()
    live.ui = MagicMock()
    live._spk_stream = MagicMock()
    return live


# ── 1. NEGATIVE TEST CASES: MUST NEVER INTERRUPT ──────────────────────────────

@pytest.mark.parametrize("phrase", [
    "Não quero que você pare de falar ainda",
    "Não cancele essa operação",
    "Estou pensando em parar de estudar",
    "Não gosto quando os sistemas param",
    "Quero entender por que você interrompe quando falo sobre cancelamento",
    "A palavra pare faz parte deste exemplo",
    "Não interrompa a resposta; ainda estou ouvindo",
    "Não pare agora",
    "Não para de funcionar",
    "Sem parar",
    "Nunca pare",
    "Jamais cancele sem avisar",
    "Não precisa parar",
    "Nem pense em parar",
    "Não é para parar",
    "Você pode parar de tocar música quando eu pedir?",
    "Ele decidiu parar ontem à noite",
    "Vamos conversar sobre parar ou continuar",
    "Antes de cancelar verifique sua conta",
    "copie para a pasta documentos",
    "mande para o João",
    "isso é para você",
    "comprar passagem para o Pará",
    "olhe para a tela",
])
def test_conversational_phrases_never_trigger_cancellation(phrase: str):
    """Conversational phrases, negations, prepositions, or non-imperative stop words
    must return is_cancellation == False and intent CONVERSATIONAL."""
    res = classify_voice_intent(phrase)
    assert res.is_cancellation is False, f"False positive on conversational phrase: '{phrase}' (intent: {res.intent_type})"
    assert res.intent_type == VoiceIntentType.CONVERSATIONAL, f"Unexpected intent for: '{phrase}' ({res.intent_type})"
    assert task_manager.is_cancel_voice_command(phrase) is False, f"task_manager.is_cancel_voice_command returned True on: '{phrase}'"


# ── 2. POSITIVE TEST CASES: MUST INTERRUPT ───────────────────────────────────

@pytest.mark.parametrize("phrase, expected_intent", [
    ("JARVIS, pare de falar", VoiceIntentType.SPEECH_INTERRUPT),
    ("Pare", VoiceIntentType.SPEECH_INTERRUPT),
    ("Para agora", VoiceIntentType.SPEECH_INTERRUPT),
    ("Cancele essa fala", VoiceIntentType.SPEECH_INTERRUPT),
    ("Interrompa sua resposta", VoiceIntentType.SPEECH_INTERRUPT),
    ("Chega, silêncio", VoiceIntentType.SPEECH_INTERRUPT),
    ("Cala a boca", VoiceIntentType.SPEECH_INTERRUPT),
    ("Fique em silêncio", VoiceIntentType.SPEECH_INTERRUPT),
    ("Basta", VoiceIntentType.SPEECH_INTERRUPT),
    ("Espera aí", VoiceIntentType.SPEECH_INTERRUPT),
    ("Para tudo", VoiceIntentType.EMERGENCY_STOP),
    ("Cancela tudo", VoiceIntentType.EMERGENCY_STOP),
    ("Aborta tudo", VoiceIntentType.EMERGENCY_STOP),
    ("Parada de emergência", VoiceIntentType.EMERGENCY_STOP),
    ("Cancele essa ação", VoiceIntentType.TASK_CANCEL),
    ("Aborta a operação", VoiceIntentType.TASK_CANCEL),
    ("Pare de executar", VoiceIntentType.TASK_CANCEL),
    ("Cancele essa tarefa", VoiceIntentType.TASK_CANCEL),
    ("Pare com isso", VoiceIntentType.TASK_CANCEL),
])
def test_imperative_stop_phrases_trigger_cancellation(phrase: str, expected_intent: VoiceIntentType):
    """Explicit imperative cancel/stop commands must return is_cancellation == True
    and match the expected fine-grained intent."""
    res = classify_voice_intent(phrase)
    assert res.is_cancellation is True, f"Failed to detect cancellation for: '{phrase}'"
    assert res.intent_type == expected_intent, f"Wrong intent for '{phrase}': got {res.intent_type}, expected {expected_intent}"
    assert task_manager.is_cancel_voice_command(phrase) is True, f"task_manager.is_cancel_voice_command returned False on: '{phrase}'"


# ── 3. PAUSE & RESUME INTENTS ─────────────────────────────────────────────────

@pytest.mark.parametrize("phrase, expected_intent", [
    ("pausar tarefa", VoiceIntentType.TASK_PAUSE),
    ("pause a operação", VoiceIntentType.TASK_PAUSE),
    ("pausa", VoiceIntentType.TASK_PAUSE),
    ("retomar tarefa", VoiceIntentType.TASK_RESUME),
    ("retome a operação", VoiceIntentType.TASK_RESUME),
    ("continuar tarefa", VoiceIntentType.TASK_RESUME),
])
def test_task_pause_and_resume_classification(phrase: str, expected_intent: VoiceIntentType):
    res = classify_voice_intent(phrase)
    assert res.intent_type == expected_intent
    assert res.is_cancellation is False  # Pause and resume are not cancellations


# ── 4. SENSITIVE OPERATIONS: SHUTDOWN & RESTART ──────────────────────────────

@pytest.mark.parametrize("phrase, expected_intent", [
    ("desligar o computador", VoiceIntentType.SYSTEM_SHUTDOWN),
    ("desligue a máquina", VoiceIntentType.SYSTEM_SHUTDOWN),
    ("encerrar o pc", VoiceIntentType.SYSTEM_SHUTDOWN),
    ("reiniciar o computador", VoiceIntentType.SYSTEM_RESTART),
    ("reinicie o pc", VoiceIntentType.SYSTEM_RESTART),
    ("reinicia a máquina", VoiceIntentType.SYSTEM_RESTART),
])
def test_system_shutdown_and_restart_require_confirmation(phrase: str, expected_intent: VoiceIntentType):
    res = classify_voice_intent(phrase)
    assert res.intent_type == expected_intent
    assert res.is_cancellation is False
    assert res.requires_confirmation is True
    assert res.confirmation_prompt is not None


# ── 5. OPERATIONAL BEHAVIOR: SPEECH INTERRUPT NEVER EXITS ASSISTANT ──────────

def test_speech_interrupt_silences_without_shutting_down():
    """Speech interruption drains audio, silences stream, and leaves assistant running."""
    live = make_mock_live()
    for _ in range(10):
        live.audio_in_queue.put_nowait(b"\x00" * 2400)

    # User says "JARVIS, pare de falar"
    live._on_local_stop_detected("JARVIS, pare de falar")

    assert live.audio_in_queue.empty() is True
    assert live._spk_stream.abort.called is True
    assert live._is_speaking is False
    # Assistant remains alive, no global shutdown flag set
    assert getattr(live, "_shutdown_event", None) is None or not live._shutdown_event.is_set()


# ── 6. TASK CANCEL DOES NOT CANCEL UNRELATED BACKGROUND TASKS ────────────────

def test_task_cancel_preserves_unrelated_tasks():
    """Cancelling an active task does NOT cancel unrelated background tasks."""
    task_manager.reset_cancellation()

    # Create unrelated background task B
    task_b = task_manager.create_task("background_download")
    task_b.start()

    # Create active foreground task A
    task_a = task_manager.create_task("active_typing")
    task_a.start()
    task_manager.set_active_task(task_a)

    live = make_mock_live()

    # User commands cancellation of active task
    live._on_local_stop_detected("Cancele essa ação")

    # Task A is cancelled
    assert task_a.is_cancelled() is True
    assert task_a.state == TaskState.CANCELLED

    # Unrelated background Task B is STILL RUNNING!
    assert task_b.is_cancelled() is False
    assert task_b.state == TaskState.RUNNING


# ── 7. EMERGENCY STOP CANCELS ALL TASKS ────────────────────────────────────────

def test_emergency_stop_cancels_all_tasks_and_speech():
    """Emergency stop (Para tudo) cancels ALL tasks and halts speech."""
    task_manager.reset_cancellation()

    task_a = task_manager.create_task("task_a")
    task_a.start()
    task_b = task_manager.create_task("task_b")
    task_b.start()

    live = make_mock_live()
    live.audio_in_queue.put_nowait(b"\x00" * 2400)

    # User says "Para tudo!"
    live._on_local_stop_detected("Para tudo!")

    assert task_a.is_cancelled() is True
    assert task_b.is_cancelled() is True
    assert task_manager.is_cancelled() is True
    assert live.audio_in_queue.empty() is True


# ── 8. OFFLINE INTENT ROUTER INTEGRATION ──────────────────────────────────────

def test_offline_intent_router_respects_semantic_negation():
    """OfflineIntentRouter must not match stop_operation on negated or conversational phrases."""
    router = OfflineIntentRouter()

    negated_phrases = [
        "Não quero que você pare de falar ainda",
        "Não cancele essa operação",
        "Estou pensando em parar de estudar",
        "Não gosto quando os sistemas param",
        "A palavra pare faz parte deste exemplo",
    ]
    for p in negated_phrases:
        res = router.route(p)
        assert res.intent != "stop_operation", f"Offline router falsely matched stop_operation on: '{p}'"


def test_offline_intent_router_recognizes_explicit_stops():
    """OfflineIntentRouter routes explicit stops to stop_operation."""
    router = OfflineIntentRouter()

    explicit_stops = [
        "pare",
        "parar",
        "JARVIS, pare agora!",
        "cancela tudo",
        "aborta a operação",
        "silêncio",
        "chega",
        "cala a boca",
    ]
    for p in explicit_stops:
        res = router.route(p)
        assert res.intent == "stop_operation", f"Offline router failed on explicit stop: '{p}'"
        assert res.action_name == "stop_all"
        assert res.status == IntentStatus.AUTHORIZED_LOCAL
