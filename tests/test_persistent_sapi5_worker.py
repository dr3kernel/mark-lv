"""
tests/test_persistent_sapi5_worker.py — Formal Tests for Persistent SAPI5 Speech Worker (Etapa 2D.5.6D).

Validates low-latency (<0.5ms dispatch) offline native voice synthesis, thread safety,
COM lifecycle, barge-in / abort responsiveness, and graceful degradation.
"""

from __future__ import annotations

import queue
import sys
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from core.connectivity_monitor import speak_offline_native
from core.persistent_sapi5_worker import (
    PersistentSAPI5Worker,
    _SpeakTask,
    get_sapi5_worker,
    start_sapi5_worker,
    stop_sapi5_worker,
)


@pytest.fixture(autouse=True)
def cleanup_global_worker():
    """Ensure global worker is stopped after each test."""
    yield
    stop_sapi5_worker()


class TestPersistentSAPI5WorkerLifecycle:
    """Validates worker lifecycle, COM initialization, and teardown."""

    def test_worker_initialization_and_readiness(self):
        """Worker starts dedicated daemon thread and indicates readiness."""
        worker = PersistentSAPI5Worker(auto_start=True)
        try:
            if sys.platform == "win32":
                assert worker.is_ready is True
                assert worker.active_voice_name is not None
                metrics = worker.get_metrics()
                assert metrics["is_ready"] is True
                assert metrics["queue_depth"] == 0
            else:
                assert worker.is_ready is False
        finally:
            worker.stop()
            assert worker.is_ready is False

    def test_worker_stop_is_idempotent(self):
        """Calling stop multiple times on worker is completely safe."""
        worker = PersistentSAPI5Worker(auto_start=False)
        worker.stop()  # Stop unstarted worker
        assert worker.is_ready is False

        worker.start()
        worker.stop()
        worker.stop()  # Double stop
        assert worker.is_ready is False


class TestPersistentSAPI5WorkerDispatchAndLatency:
    """Validates dispatch timing, non-blocking nature, and blocking wait."""

    def test_non_blocking_dispatch_latency_under_5ms(self):
        """Non-blocking speak() must enqueue in <5ms without stalling the caller."""
        worker = PersistentSAPI5Worker(auto_start=True)
        try:
            if not worker.is_ready:
                pytest.skip("SAPI5 not available on host")

            t0 = time.perf_counter()
            dispatched = worker.speak("Teste de latência de despacho", blocking=False)
            t_elapsed_ms = (time.perf_counter() - t0) * 1000.0

            assert dispatched is True
            # Dispatch must be nearly instantaneous (well below 5ms, typically ~0.1ms)
            assert t_elapsed_ms < 5.0

            metrics = worker.get_metrics()
            assert metrics["total_speeches"] >= 1
            assert metrics["avg_dispatch_ms"] < 5.0
        finally:
            worker.stop()

    def test_empty_or_whitespace_text_rejected_immediately(self):
        """Empty or whitespace-only strings must return False without enqueueing."""
        worker = PersistentSAPI5Worker(auto_start=True)
        try:
            assert worker.speak("", blocking=False) is False
            assert worker.speak("   \n\t  ", blocking=False) is False
            assert worker.get_metrics()["total_speeches"] == 0
        finally:
            worker.stop()

    def test_blocking_dispatch_waits_for_completion(self):
        """Blocking speak() must wait until speech output completes."""
        worker = PersistentSAPI5Worker(auto_start=True)
        try:
            if not worker.is_ready:
                pytest.skip("SAPI5 not available on host")

            t0 = time.perf_counter()
            # Very short acoustic syllable
            dispatched = worker.speak("Ok", blocking=True, timeout=5.0)
            t_elapsed = time.perf_counter() - t0

            assert dispatched is True
            assert t_elapsed > 0.05  # Actual speech took non-zero time
            assert worker.is_speaking is False
        finally:
            worker.stop()


class TestPersistentSAPI5WorkerBargeInAndAbort:
    """Validates emergency stop and instantaneous mid-speech abort."""

    def test_abort_purges_queued_tasks_immediately(self):
        """Calling abort() must clear all pending queued speech tasks and signal waiting events."""
        worker = PersistentSAPI5Worker(auto_start=False)

        # Mock queue with pending tasks
        ev1 = threading.Event()
        ev2 = threading.Event()
        worker._queue.put(_SpeakTask("Frase 1", ev1, False, time.perf_counter()))
        worker._queue.put(_SpeakTask("Frase 2", ev2, False, time.perf_counter()))
        assert worker._queue.qsize() == 2

        worker.abort()

        # Both events must be unblocked immediately so callers don't hang
        assert ev1.is_set() is True
        assert ev2.is_set() is True
        assert worker._abort_event.is_set() is True
        metrics = worker.get_metrics()
        assert metrics["total_aborts"] == 1

    def test_mid_speech_barge_in_abort(self):
        """Mid-speech abort silences active playback and unblocks worker."""
        worker = PersistentSAPI5Worker(auto_start=True)
        try:
            if not worker.is_ready:
                pytest.skip("SAPI5 not available on host")

            # Queue a longer utterance
            long_text = "Esta é uma frase deliberadamente longa para homologação de interrupção imediata por barge-in."
            worker.speak(long_text, blocking=False)

            # Give a brief moment for acoustic start
            time.sleep(0.15)

            t0 = time.perf_counter()
            worker.abort()
            t_abort_ms = (time.perf_counter() - t0) * 1000.0

            # Abort call returns immediately (<10ms) and drops speaking flag
            assert t_abort_ms < 10.0
            assert worker.is_speaking is False
        finally:
            worker.stop()


class TestPersistentSAPI5WorkerIntegration:
    """Validates integration with speak_offline_native and global singleton."""

    def test_global_singleton_start_and_stop(self):
        """start_sapi5_worker and stop_sapi5_worker manage singleton cleanly."""
        w1 = start_sapi5_worker(auto_create=True)
        if sys.platform == "win32":
            assert w1 is not None
            assert get_sapi5_worker() is w1

            w2 = start_sapi5_worker(auto_create=True)
            assert w2 is w1  # Idempotent singleton

            stop_sapi5_worker()
            assert get_sapi5_worker() is None
        else:
            assert w1 is None

    def test_speak_offline_native_uses_worker_when_active(self):
        """speak_offline_native dispatches through persistent worker without creating threads."""
        worker = start_sapi5_worker(auto_create=True)
        try:
            if not worker or not worker.is_ready:
                pytest.skip("SAPI5 not available on host")

            initial_count = worker.get_metrics()["total_speeches"]

            # With active worker, speak_offline_native should not spawn ad-hoc threads
            with patch("threading.Thread") as mock_thread:
                speak_offline_native("Alerta offline via worker persistente", blocking=False)
                # Ad-hoc thread must NOT have been created
                assert mock_thread.call_count == 0

            # Worker speech count must have incremented
            assert worker.get_metrics()["total_speeches"] == initial_count + 1
        finally:
            stop_sapi5_worker()

    def test_speak_offline_native_falls_back_when_worker_inactive(self):
        """When persistent worker is None, speak_offline_native falls back to ad-hoc thread."""
        stop_sapi5_worker()
        assert get_sapi5_worker() is None

        with patch("threading.Thread") as mock_thread:
            speak_offline_native("Mensagem de contingência", blocking=False)
            assert mock_thread.call_count == 1
            mock_thread.return_value.start.assert_called_once()
