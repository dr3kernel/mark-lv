"""
tests/test_startup_optimization_g1_g2.py — Formal Tests for Startup Optimization (Etapa 2D.5.7B).

Validates G1 (LocalStopDetector local_files_only=True & missing model handling) and
G2 (staggered warm-up coordination between LocalStopDetector and OfflineSTT without thread blocking).
"""

from __future__ import annotations

import os
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from core.headless_ui import HeadlessUI
from core.offline_stt import OfflineSTT, TranscriptionResult
from core.stop_detector import LocalStopDetector


class TestG1LocalStopDetectorLocalFilesOnly:
    """Validates G1: local_files_only=True and robust error handling on missing models."""

    def test_init_model_passes_local_files_only_true(self):
        """WhisperModel in LocalStopDetector strictly receives local_files_only=True."""
        detector = LocalStopDetector(on_stop=lambda _: None, model_name="tiny")

        with patch("faster_whisper.WhisperModel") as mock_whisper:
            mock_inst = MagicMock()
            mock_inst.transcribe.return_value = ([MagicMock()], MagicMock())
            mock_whisper.return_value = mock_inst

            success = detector._init_model()

            assert success is True
            assert detector.ready is True
            assert detector.warmup_event.is_set() is True
            # Assert local_files_only=True was explicitly provided
            mock_whisper.assert_called_once()
            call_kwargs = mock_whisper.call_args.kwargs
            assert call_kwargs.get("local_files_only") is True
            assert call_kwargs.get("compute_type") == "int8"
            assert call_kwargs.get("device") == "cpu"

    def test_missing_model_handled_gracefully_without_hanging(self):
        """If model is missing or corrupt, LocalStopDetector catches error and sets warmup_event."""
        detector = LocalStopDetector(on_stop=lambda _: None, model_name="missing_test_model")

        with patch("faster_whisper.WhisperModel", side_effect=FileNotFoundError("Local model weights missing")):
            success = detector._init_model()

            assert success is False
            assert detector.ready is False
            # Event MUST still be set so dependent staggered warmups never hang indefinitely
            assert detector.warmup_event.is_set() is True
            assert detector.wait_warmup(timeout=0.5) is True

    def test_idempotent_init_model_sets_warmup_event(self):
        """Calling _init_model on already initialized detector returns True and ensures event is set."""
        detector = LocalStopDetector(on_stop=lambda _: None, model_name="tiny")
        detector._model = MagicMock()
        detector._ready = True

        res = detector._init_model()
        assert res is True
        assert detector.warmup_event.is_set() is True


class TestG2StaggeredWarmupCoordination:
    """Validates G2: sequential, non-competing warmups and resilient coordination."""

    def test_offline_stt_waits_for_stop_detector_warmup_event(self):
        """OfflineSTT warmup pauses in its background thread until prerequisite event is set."""
        detector = LocalStopDetector(on_stop=lambda _: None, model_name="tiny")
        stt = OfflineSTT(model_size="mock_base")

        load_started = threading.Event()
        load_completed = threading.Event()

        def mock_load():
            load_started.set()
            time.sleep(0.05)
            load_completed.set()
            stt._is_ready = True
            stt._model = MagicMock()
            return True

        with patch.object(stt, "load_model", side_effect=mock_load):
            # Start staggered warmup in background
            t0 = time.perf_counter()
            thread = stt.warmup_in_background(wait_event=detector.warmup_event, wait_timeout=5.0)
            t_dispatch = (time.perf_counter() - t0) * 1000.0

            # 1. Non-blocking dispatch to caller
            assert t_dispatch < 50.0
            assert thread is not None
            assert thread.is_alive()

            # 2. OfflineSTT should NOT start loading while detector has not signaled
            time.sleep(0.1)
            assert load_started.is_set() is False

            # 3. Simulate detector completing warmup
            detector.warmup_event.set()

            # 4. Now OfflineSTT must proceed and finish
            assert load_started.wait(timeout=1.0) is True
            assert load_completed.wait(timeout=1.0) is True
            thread.join(timeout=1.0)
            assert stt.is_ready is True

    def test_offline_stt_proceeds_even_if_stop_detector_fails(self):
        """If LocalStopDetector fails with an exception, OfflineSTT still unblocks and warms up."""
        detector = LocalStopDetector(on_stop=lambda _: None, model_name="nonexistent_model")
        stt = OfflineSTT(model_size="mock_base")

        with patch("faster_whisper.WhisperModel", side_effect=RuntimeError("Hardware failure")):
            detector._init_model()
            assert detector.ready is False
            assert detector.warmup_event.is_set() is True

        with patch.object(stt, "load_model", return_value=True) as mock_load:
            thread = stt.warmup_in_background(wait_event=detector.warmup_event, wait_timeout=2.0)
            assert thread is not None
            thread.join(timeout=2.0)
            # Must have proceeded despite detector failure
            mock_load.assert_called_once()

    def test_staggered_warmup_timeout_prevents_indefinite_hang(self):
        """If prerequisite event is never signaled, OfflineSTT proceeds after wait_timeout."""
        stt = OfflineSTT(model_size="mock_base")
        stuck_event = threading.Event()  # Never set!

        with patch.object(stt, "load_model", return_value=True) as mock_load:
            t0 = time.perf_counter()
            thread = stt.warmup_in_background(wait_event=stuck_event, wait_timeout=0.15)
            assert thread is not None
            thread.join(timeout=1.0)
            t_elapsed = time.perf_counter() - t0

            # Must have timed out and executed load_model
            assert t_elapsed >= 0.14
            assert t_elapsed < 0.60
            mock_load.assert_called_once()

    def test_jarvislive_wires_staggered_warmup(self):
        """JarvisLive wires stop_detector.warmup_event to offline_stt.warmup_in_background."""
        from main import JarvisLive
        ui = HeadlessUI()

        with patch("sounddevice.InputStream"), patch("sounddevice.OutputStream"):
            with patch.object(OfflineSTT, "warmup_in_background") as mock_warm:
                saved_test = os.environ.pop("PYTEST_CURRENT_TEST", None)
                try:
                    jarvis = JarvisLive(ui, preload_offline_stt=True)
                    mock_warm.assert_called_once()
                    call_kwargs = mock_warm.call_args.kwargs
                    assert "wait_event" in call_kwargs
                    assert call_kwargs["wait_event"] is jarvis._stop_detector.warmup_event
                    assert call_kwargs.get("wait_timeout") == 15.0
                finally:
                    if saved_test is not None:
                        os.environ["PYTEST_CURRENT_TEST"] = saved_test
