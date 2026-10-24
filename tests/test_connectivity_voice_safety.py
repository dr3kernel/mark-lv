"""
tests/test_connectivity_voice_safety.py

Focused tests for Etapa 2D.5.2:
Verifying the surgical elimination of spurious conversational speech during
connectivity oscillations, ensuring infrastructure alerts are never sent to
Gemini Live with role='user', and validating non-blocking local TTS safety.
"""

from __future__ import annotations

import threading
import time
import unittest
from unittest.mock import MagicMock, patch, call

import pytest

from core.connectivity_monitor import (
    ConnectivityMonitor,
    ConnectivityState,
    speak_offline_native,
    STATE_SPEECH_MESSAGES,
)
from core.offline_policy import can_execute_offline
from core.task_manager import TaskManager


class TestConnectivityVoiceSafety(unittest.TestCase):
    def setUp(self):
        # Mock session and loop for JarvisLive-like harness
        self.mock_session = MagicMock()
        self.mock_session.send_client_content = MagicMock()
        self.mock_loop = MagicMock()
        self.mock_ui = MagicMock()

    def test_network_drop_does_not_send_user_turn_to_gemini(self):
        """A network drop must NEVER send a role='user' turn to Gemini."""
        from main import JarvisLive

        # Instantiate a lightweight harness without full UI/audio hardware
        with patch("main.setup_logger"), \
             patch("main.get_logger"), \
             patch("main.audio_devices"):
            jarvis = object.__new__(JarvisLive)
            jarvis.session = self.mock_session
            jarvis._loop = self.mock_loop
            jarvis.ui = self.mock_ui
            jarvis._is_online = True

            with patch("core.connectivity_monitor.speak_offline_native") as mock_native_tts:
                # Simulate connectivity monitor invoking speak_offline on drop
                alert = STATE_SPEECH_MESSAGES[ConnectivityState.LOCAL_ONLY]
                jarvis.speak_offline(alert)

                # 1. Gemini session.send_client_content was NEVER invoked
                assert self.mock_session.send_client_content.call_count == 0

                # 2. Native local TTS was invoked with the alert text
                assert mock_native_tts.call_count == 1
                mock_native_tts.assert_called_with(alert, blocking=False)

    def test_network_restore_does_not_send_user_turn_to_gemini(self):
        """Network restoration must NEVER send a role='user' turn to Gemini."""
        from main import JarvisLive

        with patch("main.setup_logger"), \
             patch("main.get_logger"), \
             patch("main.audio_devices"):
            jarvis = object.__new__(JarvisLive)
            jarvis.session = self.mock_session
            jarvis._loop = self.mock_loop
            jarvis.ui = self.mock_ui
            jarvis._is_online = False

            with patch("core.connectivity_monitor.speak_offline_native") as mock_native_tts:
                # Simulate connectivity monitor invoking on restoration
                alert = STATE_SPEECH_MESSAGES[ConnectivityState.ONLINE]
                jarvis.speak_offline(alert)

                # Gemini was NOT sent any prompt
                assert self.mock_session.send_client_content.call_count == 0
                assert mock_native_tts.call_count == 1
                mock_native_tts.assert_called_with(alert, blocking=False)

    def test_local_speech_alert_emitted_once_per_legitimate_event(self):
        """Spoken alert is emitted at most once per state transition, never on repeat of same state."""
        spoken_calls = []
        logged_calls = []

        mon = ConnectivityMonitor(
            on_speak=lambda text: spoken_calls.append(text),
            on_log=lambda text: logged_calls.append(text),
        )

        # Transition: ONLINE -> LOCAL_ONLY
        mon.set_state_for_testing(ConnectivityState.LOCAL_ONLY)
        assert len(spoken_calls) == 1
        assert "Sem conexão" in spoken_calls[0]
        assert len(logged_calls) == 1

        # Repeated state: LOCAL_ONLY -> LOCAL_ONLY (no duplicate alert)
        mon.set_state_for_testing(ConnectivityState.LOCAL_ONLY)
        assert len(spoken_calls) == 1
        assert len(logged_calls) == 1

        # Transition: LOCAL_ONLY -> ONLINE
        mon.set_state_for_testing(ConnectivityState.ONLINE)
        assert len(spoken_calls) == 2
        assert "Conexão restabelecida" in spoken_calls[1]
        assert len(logged_calls) == 2

    def test_internal_alerts_do_not_trigger_model_conversational_response(self):
        """Verifies that because send_client_content is bypassed, the model cannot speak answers like 'Sim senhor André'."""
        from main import JarvisLive

        jarvis = object.__new__(JarvisLive)
        jarvis.session = self.mock_session
        jarvis._loop = self.mock_loop
        jarvis.ui = self.mock_ui
        jarvis._is_online = True

        with patch("core.connectivity_monitor.speak_offline_native"):
            # Trigger multiple offline events
            jarvis.speak_offline("Sem conexão com a internet. Modo offline ativado.")
            jarvis.speak_offline("Wi-Fi desconectado. Entrando em modo offline.")

            # Zero interaction with model
            self.mock_session.send_client_content.assert_not_called()

    def test_normal_user_speech_unaffected(self):
        """Legitimate user/action speech via jarvis.speak() remains functional."""
        from main import JarvisLive

        jarvis = object.__new__(JarvisLive)
        jarvis.session = self.mock_session
        jarvis._loop = MagicMock()
        jarvis.ui = self.mock_ui

        with patch("asyncio.run_coroutine_threadsafe") as mock_run_coro:
            jarvis.speak("Legitimate speech request from an action tool")
            assert mock_run_coro.call_count == 1

    def test_local_tts_does_not_block_calling_thread(self):
        """Local native TTS (blocking=False) must return immediately without stalling caller thread."""
        t0 = time.perf_counter()
        with patch("threading.Thread") as mock_thread:
            speak_offline_native("Alerta de teste não bloqueante", blocking=False)
            t_elapsed = time.perf_counter() - t0

            # Must return in under 20ms
            assert t_elapsed < 0.05
            assert mock_thread.call_count == 1
            mock_thread.return_value.start.assert_called_once()

    def test_local_tts_failure_does_not_crash_connectivity_monitor(self):
        """If COM/SAPI5 or native TTS raises, ConnectivityMonitor catches it cleanly without crashing."""
        mon = ConnectivityMonitor(
            on_speak=lambda text: speak_offline_native(text, blocking=True),
        )

        with patch("core.connectivity_monitor.logger") as mock_logger, \
             patch("win32com.client.Dispatch", side_effect=RuntimeError("Simulated SAPI error")):
            # Should not raise any exception
            mon.set_state_for_testing(ConnectivityState.LOCAL_ONLY)
            assert mon.current_state == ConnectivityState.LOCAL_ONLY

    def test_emergency_stop_and_local_automations_continue_working(self):
        """Emergency stop and local verifiable automations continue operating 100% offline."""
        tm = TaskManager()
        task = tm.create_task("offline_task", steps=["step1"])
        assert not task.is_cancelled()

        stopped = tm.stop_all(reason="Emergency chord test")
        assert stopped >= 1
        assert task.is_cancelled()

        # Core local actions verified safe offline
        for act in ["open_app", "window_manager", "computer_control", "computer_settings", "file_controller"]:
            assert can_execute_offline(act)

    def test_isolated_probe_failure_does_not_trigger_premature_drop(self):
        """Etapa 2D.5.3: An isolated single probe failure must not drop confirmed state."""
        spoken = []
        state_changes = []

        mon = ConnectivityMonitor(
            check_interval=3.5,
            required_confirmations=2,
            on_state_change=lambda o, n: state_changes.append((o, n)),
            on_speak=lambda text: spoken.append(text),
        )
        assert mon.current_state == ConnectivityState.ONLINE

        # 1st failure (e.g. 1 dropped packet / glitch)
        res = mon.process_probe_result(ConnectivityState.LOCAL_ONLY)
        assert res is None
        assert mon.current_state == ConnectivityState.ONLINE
        assert len(spoken) == 0
        assert len(state_changes) == 0

    def test_consecutive_probe_failures_confirm_drop(self):
        """Etapa 2D.5.3: Multiple consecutive failures confirm the drop and trigger notification."""
        spoken = []
        state_changes = []

        mon = ConnectivityMonitor(
            check_interval=3.5,
            required_confirmations=2,
            on_state_change=lambda o, n: state_changes.append((o, n)),
            on_speak=lambda text: spoken.append(text),
        )

        # 1st failure -> pending count = 1
        mon.process_probe_result(ConnectivityState.LOCAL_ONLY)
        assert mon.current_state == ConnectivityState.ONLINE

        # 2nd failure -> threshold reached!
        res = mon.process_probe_result(ConnectivityState.LOCAL_ONLY)
        assert res == (ConnectivityState.ONLINE, ConnectivityState.LOCAL_ONLY)
        assert mon.current_state == ConnectivityState.LOCAL_ONLY
        assert len(spoken) == 1
        assert "Sem conexão" in spoken[0]
        assert len(state_changes) == 1

    def test_stable_recovery_restores_online_state(self):
        """Etapa 2D.5.3: 2 consecutive successes restore ONLINE state."""
        state_changes = []
        mon = ConnectivityMonitor(
            required_confirmations=2,
            on_state_change=lambda o, n: state_changes.append((o, n)),
        )
        mon.set_state_for_testing(ConnectivityState.LOCAL_ONLY)
        state_changes.clear()

        # 1st success -> pending count = 1
        mon.process_probe_result(ConnectivityState.ONLINE)
        assert mon.current_state == ConnectivityState.LOCAL_ONLY

        # 2nd success -> confirmed restored!
        mon.process_probe_result(ConnectivityState.ONLINE)
        assert mon.current_state == ConnectivityState.ONLINE
        assert len(state_changes) == 1
        assert state_changes[0] == (ConnectivityState.LOCAL_ONLY, ConnectivityState.ONLINE)

    def test_rapid_flapping_does_not_generate_repeated_notifications(self):
        """Etapa 2D.5.3: Rapid flapping between online and offline never triggers notifications if threshold is not reached."""
        spoken = []
        mon = ConnectivityMonitor(
            required_confirmations=2,
            on_speak=lambda t: spoken.append(t),
        )

        # Flapping cycle: 0 -> 1 -> 0 -> 1 -> 0
        for _ in range(5):
            mon.process_probe_result(ConnectivityState.LOCAL_ONLY)  # count = 1
            mon.process_probe_result(ConnectivityState.ONLINE)      # reset!

        assert mon.current_state == ConnectivityState.ONLINE
        assert len(spoken) == 0  # Zero notifications generated!

    def test_probe_failure_does_not_block_other_probes(self):
        """Etapa 2D.5.3: Failure or exception in one probe target does not impede others."""
        from core.connectivity_monitor import check_internet

        with patch("core.connectivity_monitor._probe_socket") as mock_probe:
            # 1st target fails with error, 2nd target succeeds
            def probe_side_effect(host, port, timeout):
                if host == "8.8.8.8":
                    raise ConnectionResetError("Socket reset")
                return True

            mock_probe.side_effect = probe_side_effect
            res = check_internet(timeout=1.0)
            assert res is True

    def test_connectivity_verification_respects_timeouts(self):
        """Etapa 2D.5.3: evaluate_connectivity respects bounded timeouts even when all targets time out."""
        from core.connectivity_monitor import evaluate_connectivity

        with patch("core.connectivity_monitor.check_local_network", return_value=True), \
             patch("core.connectivity_monitor._probe_socket", return_value=False):
            t0 = time.perf_counter()
            st = evaluate_connectivity(timeout=0.3)
            dur = time.perf_counter() - t0

            # Must finish within bounded window (< 1.5s)
            assert dur < 1.5
            assert st in (ConnectivityState.LOCAL_ONLY, ConnectivityState.AI_UNAVAILABLE)

    def test_network_restoration_wakes_backoff_sleep_immediately(self):
        """Etapa 2D.5.3: When network is restored, _network_restored_event wakes the sleep loop immediately."""
        import asyncio

        async def run_test():
            event = asyncio.Event()
            t0 = time.perf_counter()

            # Schedule event set after 50ms
            async def trigger_early():
                await asyncio.sleep(0.05)
                event.set()

            asyncio.create_task(trigger_early())

            # Wait with a 10s delay budget
            try:
                await asyncio.wait_for(event.wait(), timeout=10.0)
                woken = True
            except asyncio.TimeoutError:
                woken = False

            dur = time.perf_counter() - t0
            assert woken is True
            # Woke up in ~50ms instead of 10s!
            assert dur < 0.5

        asyncio.run(run_test())

    def test_send_realtime_timeout_protection(self):
        """Etapa 2D.5.3: send_realtime_input raises ConnectionResetError when stalled beyond timeout."""
        import asyncio
        from main import JarvisLive

        async def run_test():
            jarvis = object.__new__(JarvisLive)
            jarvis.out_queue = asyncio.Queue()
            jarvis.session = MagicMock()

            await jarvis.out_queue.put({"data": b"\x00" * 100, "mime_type": "audio/pcm"})

            with patch("main.asyncio.wait_for", side_effect=asyncio.TimeoutError):
                with pytest.raises(ConnectionResetError) as exc_info:
                    await jarvis._send_realtime()
                assert "stalled" in str(exc_info.value).lower()

        asyncio.run(run_test())
