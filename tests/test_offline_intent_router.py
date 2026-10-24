"""
tests/test_offline_intent_router.py — Comprehensive tests for core/offline_intent_router.py.

Includes:
1. Deterministic test matrix with over 50 real-world pt-BR utterances.
2. Input normalization and polite conversational prefix stripping.
3. Whitelisted app recognition vs unknown app rejection.
4. Security injection and shell metacharacter rejection.
5. Sensitive action confirmation requirements (shutdown/restart).
6. Offline policy integration (verifying blocked network actions vs allowed local actions).
7. Low-confidence rejection.
8. Compatibility with TranscriptionResult objects from core/offline_stt.py.
9. Zero side-effects guarantee (no files created, no commands executed).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Tuple
import pytest

from core.offline_intent_router import (
    IntentResult,
    IntentStatus,
    OfflineIntentRouter,
    get_offline_intent_router,
    normalize_text,
    route_offline_intent,
)
from core.offline_stt import TranscriptionResult


# ── TEST MATRIX: 55+ REAL pt-BR UTTERANCES WITH PREDICTABLE CONTRACT ───────────

TEST_EXAMPLES_MATRIX: list[Tuple[str, str, str | None, IntentStatus, bool]] = [
    # ── 1. Stop / Emergency Cancel (Local, High Priority) ──
    ("pare", "stop_operation", "stop_all", IntentStatus.AUTHORIZED_LOCAL, False),
    ("parar", "stop_operation", "stop_all", IntentStatus.AUTHORIZED_LOCAL, False),
    ("JARVIS, pare agora!", "stop_operation", "stop_all", IntentStatus.AUTHORIZED_LOCAL, False),
    ("por favor, cancela tudo", "stop_operation", "stop_all", IntentStatus.AUTHORIZED_LOCAL, False),
    ("aborta a operação", "stop_operation", "stop_all", IntentStatus.AUTHORIZED_LOCAL, False),
    ("silêncio", "stop_operation", "stop_all", IntentStatus.AUTHORIZED_LOCAL, False),
    ("chega", "stop_operation", "stop_all", IntentStatus.AUTHORIZED_LOCAL, False),
    ("basta", "stop_operation", "stop_all", IntentStatus.AUTHORIZED_LOCAL, False),
    ("stop", "stop_operation", "stop_all", IntentStatus.AUTHORIZED_LOCAL, False),
    ("cala a boca", "stop_operation", "stop_all", IntentStatus.AUTHORIZED_LOCAL, False),

    # ── 2. Time & Date (Local, Verifiable) ──
    ("que horas são?", "get_time", "get_current_time", IntentStatus.AUTHORIZED_LOCAL, False),
    ("horas", "get_time", "get_current_time", IntentStatus.AUTHORIZED_LOCAL, False),
    ("que horas sao", "get_time", "get_current_time", IntentStatus.AUTHORIZED_LOCAL, False),
    ("qual o horário?", "get_time", "get_current_time", IntentStatus.AUTHORIZED_LOCAL, False),
    ("que dia é hoje?", "get_time", "get_current_time", IntentStatus.AUTHORIZED_LOCAL, False),
    ("data de hoje", "get_time", "get_current_time", IntentStatus.AUTHORIZED_LOCAL, False),
    ("Jarvis, me diga que horas são por favor", "get_time", "get_current_time", IntentStatus.AUTHORIZED_LOCAL, False),

    # ── 3. System Status (Local, Verifiable) ──
    ("status do sistema", "system_status", "system_status", IntentStatus.AUTHORIZED_LOCAL, False),
    ("como está o computador?", "system_status", "system_status", IntentStatus.AUTHORIZED_LOCAL, False),
    ("como está o pc?", "system_status", "system_status", IntentStatus.AUTHORIZED_LOCAL, False),
    ("uso de cpu", "system_status", "system_status", IntentStatus.AUTHORIZED_LOCAL, False),
    ("uso de memória", "system_status", "system_status", IntentStatus.AUTHORIZED_LOCAL, False),
    ("desempenho da máquina", "system_status", "system_status", IntentStatus.AUTHORIZED_LOCAL, False),
    ("temperatura da cpu", "system_status", "system_status", IntentStatus.AUTHORIZED_LOCAL, False),

    # ── 4. Window Control (Local, Verifiable) ──
    ("minimizar janelas", "window_control", "window_manager", IntentStatus.AUTHORIZED_LOCAL, False),
    ("minimize todas as janelas", "window_control", "window_manager", IntentStatus.AUTHORIZED_LOCAL, False),
    ("minimize tudo", "window_control", "window_manager", IntentStatus.AUTHORIZED_LOCAL, False),
    ("restaurar janelas", "window_control", "window_manager", IntentStatus.AUTHORIZED_LOCAL, False),
    ("recuperar janelas fora da tela", "window_control", "window_manager", IntentStatus.AUTHORIZED_LOCAL, False),
    ("listar janelas", "window_control", "window_manager", IntentStatus.AUTHORIZED_LOCAL, False),

    # ── 5. Open Whitelisted Applications (Local, Verifiable) ──
    ("abra a calculadora", "open_app", "open_app", IntentStatus.AUTHORIZED_LOCAL, False),
    ("abrir bloco de notas", "open_app", "open_app", IntentStatus.AUTHORIZED_LOCAL, False),
    ("inicie o chrome", "open_app", "open_app", IntentStatus.AUTHORIZED_LOCAL, False),
    ("abra o spotify", "open_app", "open_app", IntentStatus.AUTHORIZED_LOCAL, False),
    ("iniciar vscode", "open_app", "open_app", IntentStatus.AUTHORIZED_LOCAL, False),
    ("abra o terminal", "open_app", "open_app", IntentStatus.AUTHORIZED_LOCAL, False),
    ("abra o explorador de arquivos", "open_app", "open_app", IntentStatus.AUTHORIZED_LOCAL, False),
    ("abra o gerenciador de tarefas", "open_app", "open_app", IntentStatus.AUTHORIZED_LOCAL, False),
    ("abra as configurações", "open_app", "open_app", IntentStatus.AUTHORIZED_LOCAL, False),
    ("execute o paint", "open_app", "open_app", IntentStatus.AUTHORIZED_LOCAL, False),
    ("lance o discord", "open_app", "open_app", IntentStatus.AUTHORIZED_LOCAL, False),

    # ── 6. Undo (Local, Verifiable) ──
    ("desfazer", "undo", "undo", IntentStatus.AUTHORIZED_LOCAL, False),
    ("desfaça a última ação", "undo", "undo", IntentStatus.AUTHORIZED_LOCAL, False),
    ("reverter", "undo", "undo", IntentStatus.AUTHORIZED_LOCAL, False),

    # ── 7. Sensitive Actions (Requires Explicit Confirmation Gate) ──
    ("desligar o computador", "shutdown_system", "computer_settings", IntentStatus.REQUIRES_CONFIRMATION, True),
    ("desligue a máquina", "shutdown_system", "computer_settings", IntentStatus.REQUIRES_CONFIRMATION, True),
    ("reiniciar o computador", "restart_system", "computer_settings", IntentStatus.REQUIRES_CONFIRMATION, True),
    ("reinicie o pc", "restart_system", "computer_settings", IntentStatus.REQUIRES_CONFIRMATION, True),

    # ── 8. Network-Dependent Actions (Blocked by Offline Policy) ──
    ("pesquise no google sobre inteligência artificial", "web_search", "web_search", IntentStatus.BLOCKED_OFFLINE_POLICY, False),
    ("procure na web o que é quântica", "web_search", "web_search", IntentStatus.BLOCKED_OFFLINE_POLICY, False),
    ("envie uma mensagem no whatsapp", "send_message", "send_message", IntentStatus.BLOCKED_OFFLINE_POLICY, False),
    ("mande mensagem para o João", "send_message", "send_message", IntentStatus.BLOCKED_OFFLINE_POLICY, False),
    ("qual a previsão do tempo para amanhã?", "weather_report", "weather_report", IntentStatus.BLOCKED_OFFLINE_POLICY, False),
    ("vai chover hoje?", "weather_report", "weather_report", IntentStatus.BLOCKED_OFFLINE_POLICY, False),

    # ── 9. Unknown Apps / Arbitrary Binaries (Unknown or Rejection) ──
    ("abra o trojan_virus", "open_app", "open_app", IntentStatus.UNKNOWN_INTENT, False),
    ("inicie o programa_aleatorio_xyz", "open_app", "open_app", IntentStatus.UNKNOWN_INTENT, False),

    # ── 10. Empty / Garbage Inputs ──
    ("", "empty", None, IntentStatus.EMPTY_INPUT, False),
    ("   ", "empty", None, IntentStatus.EMPTY_INPUT, False),
    ("banana abacaxi melancia", "unknown", None, IntentStatus.UNKNOWN_INTENT, False),
]


@pytest.mark.parametrize(
    "utterance, expected_intent, expected_action, expected_status, expected_requires_confirm",
    TEST_EXAMPLES_MATRIX,
)
def test_intent_routing_matrix_50_plus_examples(
    utterance: str,
    expected_intent: str,
    expected_action: str | None,
    expected_status: IntentStatus,
    expected_requires_confirm: bool,
):
    """Verify that every phrase in the 50+ matrix produces the exact expected structured result."""
    router = OfflineIntentRouter()
    res: IntentResult = router.route(utterance)

    assert res.intent == expected_intent
    assert res.action_name == expected_action
    assert res.status == expected_status
    assert res.requires_confirmation is expected_requires_confirm
    if expected_requires_confirm:
        assert res.confirmation_prompt is not None


# ── Specific Security & Malicious Injection Tests ────────────────────────────

@pytest.mark.parametrize("injection", [
    "abra o bloco de notas & format c:",
    "abra calc.exe | powershell",
    "calc; rm -rf /",
    "notepad.exe",
    "abra ../../../windows/system32/cmd.exe",
    "abra o script.bat",
    "inicie script.ps1",
    "execute $(whoami)",
    "abra `calc`",
    "abra o C:\\Windows\\cmd.exe",
])
def test_reject_security_risks_and_command_injections(injection: str):
    """Any attempt to inject shell metacharacters, file extensions, or paths must be rejected immediately."""
    router = OfflineIntentRouter()
    res = router.route(injection)

    assert res.status == IntentStatus.REJECTED_SECURITY_RISK
    assert res.action_name is None
    assert "rejeitada" in res.reason.lower() or "proibida" in res.reason.lower() or "segurança" in res.reason.lower()


# ── Confidence Threshold Tests ───────────────────────────────────────────────

def test_reject_low_confidence_transcription():
    """Transcriptions below min_confidence must be classified as REJECTED_LOW_CONFIDENCE."""
    router = OfflineIntentRouter(min_confidence=0.50)

    # Valid phrase, but very low confidence (0.20)
    res = router.route("abra a calculadora", confidence=0.20)
    assert res.status == IntentStatus.REJECTED_LOW_CONFIDENCE
    assert res.action_name is None
    assert "insuficiente" in res.reason.lower()

    # Same phrase with sufficient confidence (0.75)
    res_ok = router.route("abra a calculadora", confidence=0.75)
    assert res_ok.status == IntentStatus.AUTHORIZED_LOCAL
    assert res_ok.action_name == "open_app"


def test_compatibility_with_transcription_result_object():
    """Router accepts TranscriptionResult from core/offline_stt.py and respects its confidence."""
    stt_result = TranscriptionResult(
        text="que horas são?",
        language="pt",
        duration_s=1.2,
        confidence=0.85,
        no_speech_prob=0.01,
        success=True,
    )
    res = route_offline_intent(stt_result)
    assert res.status == IntentStatus.AUTHORIZED_LOCAL
    assert res.intent == "get_time"
    assert res.action_name == "get_current_time"
    assert res.confidence == 0.85


# ── Normalization and Conversational Prefix Stripping Tests ─────────────────

def test_normalize_strips_polite_prefixes():
    """Conversational fillers must be removed without altering core command words."""
    assert normalize_text("JARVIS, por favor abra o chrome") == "abra o chrome"
    assert normalize_text("Por gentileza, minimize a janela!") == "minimize a janela"
    assert normalize_text("Ei Jarvis, que horas são?") == "que horas são"
    assert normalize_text("Você pode me dizer que dia é hoje?") == "que dia é hoje"


# ── Whitelisted App Verification vs Arbitrary Names ──────────────────────────

def test_open_app_whitelisted_parameters():
    """Recognized apps are canonicalized to standard tool parameters."""
    router = OfflineIntentRouter()

    res = router.route("abra o bloco de notas")
    assert res.status == IntentStatus.AUTHORIZED_LOCAL
    assert res.action_name == "open_app"
    assert res.parameters == {"app_name": "notepad"}

    res_calc = router.route("abra a calculadora")
    assert res_calc.status == IntentStatus.AUTHORIZED_LOCAL
    assert res_calc.action_name == "open_app"
    assert res_calc.parameters == {"app_name": "calculadora"}


def test_unknown_app_is_not_authorized():
    """An app not in the whitelist is marked UNKNOWN_INTENT and NOT authorized."""
    router = OfflineIntentRouter()
    res = router.route("abra o my_malware_tool")
    assert res.status == IntentStatus.UNKNOWN_INTENT
    assert "não reconhecido" in res.reason.lower()


# ── Offline Policy Real Verification ─────────────────────────────────────────

def test_offline_policy_real_check():
    """Verify router actively consults real core/offline_policy.py."""
    from core import offline_policy

    # Confirm policy permits open_app offline
    assert offline_policy.can_execute_offline("open_app") is True
    res_local = route_offline_intent("abra a calculadora")
    assert res_local.status == IntentStatus.AUTHORIZED_LOCAL

    # Confirm policy forbids web_search offline
    assert offline_policy.can_execute_offline("web_search") is False
    res_net = route_offline_intent("pesquise no google sobre Python")
    assert res_net.status == IntentStatus.BLOCKED_OFFLINE_POLICY
    assert "requer" in res_net.reason.lower()


# ── Legitimate Repetition Test ──────────────────────────────────────────────

def test_legitimate_repeated_queries_produce_consistent_intents():
    """Subsequent repeated calls must produce structured intents consistently without dropping."""
    router = OfflineIntentRouter()
    r1 = router.route("que horas são?")
    r2 = router.route("que horas são?")
    assert r1.status == IntentStatus.AUTHORIZED_LOCAL
    assert r2.status == IntentStatus.AUTHORIZED_LOCAL
    assert r1.action_name == r2.action_name == "get_current_time"


# ── Zero Side-Effects Security Guarantee ─────────────────────────────────────

def test_zero_side_effects_guarantee():
    """Routing intents must NEVER execute tools, run shell commands, or write to disk."""
    before_files = set(Path(".").iterdir())

    router = OfflineIntentRouter()
    for phrase in [
        "abra a calculadora",
        "minimizar janelas",
        "que horas são?",
        "desligar o computador",
        "pesquise no google",
        "pare",
    ]:
        router.route(phrase)

    after_files = set(Path(".").iterdir())
    assert before_files == after_files
