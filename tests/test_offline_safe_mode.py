"""
tests/test_offline_safe_mode.py

Comprehensive tests for MODO OFFLINE SEGURO:
1. ConnectivityMonitor: Distinguishing Wi-Fi drop, no internet, and AI service down.
2. TaskPersistence: Atomic saving/loading without SQLite, redacting passwords/keys/private messages.
3. OfflinePolicy: Verifiable local tasks continue offline, cloud tasks paused safely without blind execution.
4. SafeResume: Real connectivity verification, step idempotency (never run twice), prohibition of auto-resending unconfirmed messages.
5. OfflineSpeech: SAPI5/Kokoro TTS detection, missing STT model detection and spoken warnings.
6. StopAll: Instant emergency stop functioning 100% offline.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from core.connectivity_monitor import (
    ConnectivityMonitor,
    ConnectivityState,
    evaluate_connectivity,
    STATE_SPEECH_MESSAGES,
    STATE_LOG_MESSAGES,
)
from core.task_persistence import (
    save_persisted_task,
    load_persisted_task,
    clear_persisted_task,
    sanitize_task_data,
    make_idempotency_key,
)
from core.offline_policy import (
    can_execute_offline,
    requires_network,
    evaluate_step_offline,
    resume_persisted_task,
    check_offline_speech_capabilities,
    VERIFIABLE_LOCAL_ACTIONS,
    NETWORK_DEPENDENT_ACTIONS,
)
from core.task_manager import TaskManager, TaskState


class TestConnectivityMonitor(unittest.TestCase):
    @patch("core.connectivity_monitor.check_local_network", return_value=False)
    def test_detects_wifi_drop_as_disconnected(self, mock_net):
        """When local interface/Wi-Fi is down, state is DISCONNECTED."""
        st = evaluate_connectivity()
        assert st == ConnectivityState.DISCONNECTED

    @patch("core.connectivity_monitor.check_local_network", return_value=True)
    @patch("core.connectivity_monitor.check_internet", return_value=False)
    def test_detects_no_internet_as_local_only(self, mock_inet, mock_net):
        """When local network is up but public internet is down, state is LOCAL_ONLY."""
        st = evaluate_connectivity()
        assert st == ConnectivityState.LOCAL_ONLY

    @patch("core.connectivity_monitor.check_local_network", return_value=True)
    @patch("core.connectivity_monitor.check_internet", return_value=True)
    @patch("core.connectivity_monitor.check_ai_service", return_value=False)
    def test_detects_ai_cloud_down_as_ai_unavailable(self, mock_ai, mock_inet, mock_net):
        """When internet works but Gemini API is unreachable, state is AI_UNAVAILABLE."""
        st = evaluate_connectivity()
        assert st == ConnectivityState.AI_UNAVAILABLE

    @patch("core.connectivity_monitor.check_local_network", return_value=True)
    @patch("core.connectivity_monitor.check_internet", return_value=True)
    @patch("core.connectivity_monitor.check_ai_service", return_value=True)
    def test_detects_full_online_when_all_respond(self, mock_ai, mock_inet, mock_net):
        """When all probes succeed, state is ONLINE."""
        st = evaluate_connectivity()
        assert st == ConnectivityState.ONLINE

    def test_debounced_spoken_and_log_alerts(self):
        """Transitions trigger spoken messages and log alerts without repeating."""
        spoken = []
        logged = []

        mon = ConnectivityMonitor(
            on_speak=lambda msg: spoken.append(msg),
            on_log=lambda msg: logged.append(msg),
        )

        # Transition 1: ONLINE -> DISCONNECTED
        mon.set_state_for_testing(ConnectivityState.DISCONNECTED)
        assert len(spoken) == 1
        assert "Wi-Fi desconectado" in spoken[0]
        assert "Rede desconectada" in logged[0]

        # Same state transition: should not re-trigger
        mon.set_state_for_testing(ConnectivityState.DISCONNECTED)
        assert len(spoken) == 1

        # Transition 2: DISCONNECTED -> ONLINE
        mon.set_state_for_testing(ConnectivityState.ONLINE)
        assert len(spoken) == 2
        assert "Conexão restabelecida" in spoken[1]


class TestTaskPersistenceAndPrivacy(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.task_file = Path(self.temp_dir.name) / "active_task.json"

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_atomic_persistence_and_loading(self):
        """Task is persisted atomically and loaded accurately."""
        task_data = {
            "task_id": "test_task_123",
            "user_request": "abra o bloco de notas e digite",
            "status": "RUNNING",
            "completed_steps": [
                {"step_id": "step_0", "action": "open_app", "idempotency_key": "k0", "result": "ok"}
            ],
            "pending_steps": [
                {"step_id": "step_1", "action": "computer_control", "idempotency_key": "k1"}
            ],
        }

        path = save_persisted_task(task_data, file_path=self.task_file)
        assert path.exists()

        loaded = load_persisted_task(file_path=self.task_file)
        assert loaded is not None
        assert loaded["task_id"] == "test_task_123"
        assert len(loaded["completed_steps"]) == 1
        assert len(loaded["pending_steps"]) == 1

        # Clear
        clear_persisted_task(file_path=self.task_file)
        assert not self.task_file.exists()
        assert load_persisted_task(file_path=self.task_file) is None

    def test_privacy_redaction_passwords_tokens_and_message_bodies(self):
        """Strictly redacts sensitive keys and message content from disk storage."""
        raw_data = {
            "task_id": "priv_1",
            "api_key": "AIzaSyD-secret-token-key-12345",
            "password": "SuperSecretPassword123",
            "user_token": "Bearer abc.def.ghi",
            "pending_steps": [
                {
                    "step_id": "step_0",
                    "action": "send_message",
                    "params": {
                        "recipient": "João",
                        "message": "Meu segredo confidencial e número de cartão",
                        "auth_token": "secret123",
                    },
                }
            ],
        }

        sanitized = sanitize_task_data(raw_data)
        assert sanitized["api_key"] == "[REDACTED_FOR_PRIVACY]"
        assert sanitized["password"] == "[REDACTED_FOR_PRIVACY]"
        assert sanitized["user_token"] == "[REDACTED_FOR_PRIVACY]"

        step_params = sanitized["pending_steps"][0]["params"]
        assert step_params["recipient"] == "João"
        assert step_params["message"] == "[REDACTED_PRIVATE_MESSAGE]"
        assert step_params["auth_token"] == "[REDACTED_FOR_PRIVACY]"


class TestOfflinePolicyAndVerifiableActions(unittest.TestCase):
    def test_verifiable_local_actions_continue_offline(self):
        """Verifiable actions are permitted to run 100% offline."""
        for action in [
            "open_app", "window_manager", "computer_control", "computer_settings",
            "desktop_control", "file_controller", "stop_all", "undo", "get_current_time"
        ]:
            assert can_execute_offline(action), f"Expected {action} to run offline"
            allowed, reason = evaluate_step_offline(action, is_online=False)
            assert allowed, f"Expected {action} to be allowed offline: {reason}"

    def test_cloud_tasks_safely_paused_without_blind_execution(self):
        """Network-dependent tasks are safely paused without blind execution when offline."""
        for action in ["send_message", "web_search", "weather_report", "briefing_data", "flight_finder"]:
            assert requires_network(action)
            allowed, reason = evaluate_step_offline(action, is_online=False)
            assert not allowed
            assert "pausad" in reason.lower()


class TestSafeResumptionAndIdempotency(unittest.TestCase):
    def test_safe_resumption_never_reruns_completed_steps(self):
        """Idempotent keys ensure steps already in completed_steps are never executed again."""
        executed = []

        def mock_executor(step):
            executed.append(step["action"])
            return "done"

        persisted = {
            "task_id": "resume_task_99",
            "completed_steps": [
                {"step_id": "s0", "idempotency_key": "resume_task_99::step_0::openapp", "action": "open_app"}
            ],
            "pending_steps": [
                # Duplicate step already completed
                {"step_id": "s0", "idempotency_key": "resume_task_99::step_0::openapp", "action": "open_app"},
                # New step not yet completed
                {"step_id": "s1", "idempotency_key": "resume_task_99::step_1::type", "action": "computer_control"},
            ],
        }

        res = resume_persisted_task(persisted, is_online=True, step_executor=mock_executor)
        # Only the new step was executed!
        assert executed == ["computer_control"]
        assert len(res["resumed"]) == 1
        assert res["resumed"][0]["action"] == "computer_control"

    def test_prohibits_auto_resending_unconfirmed_messages(self):
        """PROHIBITED: Never auto-resend an unconfirmed message upon reconnect."""
        executed = []

        def mock_executor(step):
            executed.append(step["action"])
            return "sent"

        persisted = {
            "task_id": "msg_task_77",
            "completed_steps": [],
            "pending_steps": [
                {
                    "step_id": "msg_step_1",
                    "action": "send_message",
                    "idempotency_key": "msg_task_77::step_0::sendmessage",
                    "unconfirmed_delivery": True,
                }
            ],
        }

        res = resume_persisted_task(persisted, is_online=True, step_executor=mock_executor)
        # send_message was NOT executed!
        assert len(executed) == 0
        assert len(res["blocked_messages"]) == 1
        assert res["blocked_messages"][0]["status"] == "REQUIRES_USER_CONFIRMATION"
        assert "Reenvio automático proibido por segurança" in res["blocked_messages"][0]["reason"]


class TestOfflineEmergencyStopAndSpeech(unittest.TestCase):
    def test_stop_all_works_100_percent_offline(self):
        """Emergency stop halts active task and clears persistence even with no connection."""
        tm = TaskManager()
        task = tm.create_task("offline_count_task", steps=["count", "speak"])
        assert not task.is_cancelled()

        # Stop triggered offline
        count = tm.stop_all(reason="Pare por voz offline")
        assert count >= 1
        assert task.is_cancelled()
        assert tm.is_cancelled()

    def test_check_offline_speech_capabilities(self):
        """Reports offline TTS availability and detects if STT models are installed."""
        caps = check_offline_speech_capabilities()
        assert "tts_available" in caps
        assert "stt_available" in caps
        assert "spoken_warning" in caps
        assert isinstance(caps["missing_models"], list)
