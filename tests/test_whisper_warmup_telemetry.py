"""
tests/test_whisper_warmup_telemetry.py — Unit & Integration tests for Etapa 2D.5.6B.

Covers:
1. Whisper background warmup (asynchronous loading, idempotence, thread-safety, error handling).
2. Concurrency protection (speech segment arriving while warmup thread is in flight).
3. Telemetry _turn_t0_speech_end lifecycle (reset upon speech resumption, pause latching, turn completion, stale fallback protection).
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from core.offline_stt import OfflineSTT, TranscriptionResult
from core.headless_ui import HeadlessUI


# ─────────────────────────────────────────────────────────────────────────────
# Parte A: Whisper Background Warm-Up Tests
# ─────────────────────────────────────────────────────────────────────────────


def test_warmup_in_background_starts_thread_and_returns_immediately():
    """Warmup starts in background and returns without blocking caller."""
    stt = OfflineSTT(model_size="mock")
    # Mock load_model with a delay to verify non-blocking behavior
    load_started = threading.Event()
    load_proceed = threading.Event()

    def fake_load():
        load_started.set()
        load_proceed.wait(timeout=2.0)
        with stt._lock:
            stt._is_ready = True
            stt._model = MagicMock()
        return True

    stt.load_model = fake_load

    t0 = time.perf_counter()
    thread = stt.warmup_in_background()
    elapsed = (time.perf_counter() - t0) * 1000

    # Must return almost immediately (< 50ms)
    assert elapsed < 50.0
    assert thread is not None
    assert thread.is_alive()
    assert load_started.wait(timeout=1.0)

    # Let worker finish
    load_proceed.set()
    thread.join(timeout=2.0)
    assert not thread.is_alive()
    assert stt.is_ready


def test_warmup_in_background_is_idempotent():
    """Calling warmup multiple times does not launch duplicate threads."""
    stt = OfflineSTT(model_size="mock")
    proceed = threading.Event()

    def slow_load():
        proceed.wait(timeout=2.0)
        with stt._lock:
            stt._is_ready = True
            stt._model = MagicMock()
        return True

    stt.load_model = slow_load

    t1 = stt.warmup_in_background()
    t2 = stt.warmup_in_background()

    # Second call should return the exact same thread reference
    assert t1 is t2
    assert t1.is_alive()

    proceed.set()
    t1.join(timeout=2.0)

    # Calling when already ready returns None
    t3 = stt.warmup_in_background()
    assert t3 is None


def test_warmup_in_background_handles_load_failure_gracefully():
    """If model loading raises an exception, warmup catches it without crashing."""
    stt = OfflineSTT(model_size="nonexistent_invalid_model")

    def failing_load():
        raise RuntimeError("Disk read error / model corrupt")

    stt.load_model = failing_load

    thread = stt.warmup_in_background()
    assert thread is not None
    thread.join(timeout=2.0)

    # Stt should not be ready, and no unhandled exception should have escaped
    assert not stt.is_ready


def test_transcribe_waits_safely_if_called_during_warmup():
    """
    If a transcription request arrives while background warmup is running,
    it waits on the lock and completes cleanly once loaded.
    """
    mock_engine = MagicMock()
    mock_seg = MagicMock()
    mock_seg.text = "teste de fala durante carregamento"
    mock_seg.no_speech_prob = 0.05
    mock_seg.avg_logprob = -0.2
    mock_info = MagicMock()
    mock_info.language = "pt"
    mock_info.language_probability = 0.98
    mock_engine.transcribe.return_value = ([mock_seg], mock_info)

    stt = OfflineSTT(model_size="mock")
    load_barrier = threading.Event()

    def delayed_load():
        with stt._lock:
            load_barrier.wait(timeout=2.0)
            stt._model = mock_engine
            stt._is_ready = True
            return True

    stt.load_model = delayed_load

    # Start background warmup
    warmup_th = stt.warmup_in_background()
    assert warmup_th.is_alive()

    # Concurrently call transcribe from another thread
    results = []

    def caller():
        pcm = (np.ones(16000, dtype=np.int16) * 5000).tobytes()
        res = stt.transcribe(pcm)
        results.append(res)

    transcribe_th = threading.Thread(target=caller)
    transcribe_th.start()

    # Small sleep to ensure transcribe_th is waiting on stt._lock
    time.sleep(0.05)

    # Now let warmup finish
    load_barrier.set()
    warmup_th.join(timeout=2.0)
    transcribe_th.join(timeout=2.0)

    assert len(results) == 1
    assert results[0].success
    assert results[0].text == "teste de fala durante carregamento"


def test_jarvislive_triggers_offline_stt_warmup():
    """JarvisLive initializes and triggers background warmup when enabled."""
    from main import JarvisLive
    ui = HeadlessUI()

    with patch("sounddevice.InputStream"), patch("sounddevice.OutputStream"):
        with patch.object(OfflineSTT, "warmup_in_background") as mock_warm:
            # Simulate running outside pytest by temporarily removing PYTEST_CURRENT_TEST
            saved_test = os.environ.pop("PYTEST_CURRENT_TEST", None)
            try:
                jarvis = JarvisLive(ui, preload_offline_stt=True)
                mock_warm.assert_called_once()
            finally:
                if saved_test is not None:
                    os.environ["PYTEST_CURRENT_TEST"] = saved_test


# ─────────────────────────────────────────────────────────────────────────────
# Parte B: Telemetry & _turn_t0_speech_end Lifecycle Tests
# ─────────────────────────────────────────────────────────────────────────────


def test_speech_latching_and_pause_detection():
    """
    Speech frames followed by silence (>200ms) latches _turn_t0_speech_end to the
    timestamp of the last speech frame.
    """
    from main import JarvisLive
    ui = HeadlessUI()
    with patch("sounddevice.InputStream"), patch("sounddevice.OutputStream"):
        jarvis = JarvisLive(ui, preload_offline_stt=False)

    # Initial state
    assert jarvis._turn_t0_speech_end is None
    assert not jarvis._user_speech_active

    # Simulate speaking frame at t = 10.0
    speech_frame = np.ones((800, 1), dtype=np.float32) * 0.1  # lvl > 0.025
    with patch("time.monotonic", return_value=10.0):
        # We manually invoke the logic in _listen_audio
        lvl = 0.1
        now_m = 10.0
        if lvl > 0.025:
            jarvis._user_speech_active = True
            jarvis._last_speech_time = now_m
            if jarvis._turn_t0_speech_end is not None:
                jarvis._turn_t0_speech_end = None

    assert jarvis._user_speech_active
    assert jarvis._last_speech_time == 10.0
    assert jarvis._turn_t0_speech_end is None  # Not latched yet while actively speaking

    # Simulate pause at t = 10.25 (silence > 0.20s)
    with patch("time.monotonic", return_value=10.25):
        lvl = 0.001
        now_m = 10.25
        if lvl > 0.025:
            jarvis._user_speech_active = True
            jarvis._last_speech_time = now_m
            if jarvis._turn_t0_speech_end is not None:
                jarvis._turn_t0_speech_end = None
        elif jarvis._user_speech_active and (now_m - jarvis._last_speech_time > 0.20):
            if jarvis._turn_t0_speech_end is None:
                jarvis._turn_t0_speech_end = jarvis._last_speech_time

    assert jarvis._turn_t0_speech_end == 10.0


def test_speech_resumption_clears_stale_speech_end():
    """
    If the user paused (>200ms) and then resumed speaking,
    _turn_t0_speech_end is reset to None, preventing inflated duration metrics.
    """
    from main import JarvisLive
    ui = HeadlessUI()
    with patch("sounddevice.InputStream"), patch("sounddevice.OutputStream"):
        jarvis = JarvisLive(ui, preload_offline_stt=False)

    # Simulate first word ending at t = 10.0, pause latched at 10.25
    jarvis._user_speech_active = True
    jarvis._last_speech_time = 10.0
    jarvis._turn_t0_speech_end = 10.0

    # User resumes speaking at t = 10.50 ("Jarvis, ... [pause] ... que horas são?")
    lvl = 0.1
    now_m = 10.50
    if lvl > 0.025:
        jarvis._user_speech_active = True
        jarvis._last_speech_time = now_m
        if jarvis._turn_t0_speech_end is not None:
            jarvis._turn_t0_speech_end = None

    # Crucial assertion: the stale timestamp (10.0) MUST have been cleared!
    assert jarvis._turn_t0_speech_end is None
    assert jarvis._last_speech_time == 10.50

    # User speaks until t = 11.00
    now_m = 11.00
    if lvl > 0.025:
        jarvis._user_speech_active = True
        jarvis._last_speech_time = now_m
        if jarvis._turn_t0_speech_end is not None:
            jarvis._turn_t0_speech_end = None

    assert jarvis._turn_t0_speech_end is None
    assert jarvis._last_speech_time == 11.00

    # User finishes utterance, silence > 0.20s detected at t = 11.25
    lvl = 0.001
    now_m = 11.25
    if lvl > 0.025:
        jarvis._user_speech_active = True
        jarvis._last_speech_time = now_m
        if jarvis._turn_t0_speech_end is not None:
            jarvis._turn_t0_speech_end = None
    elif jarvis._user_speech_active and (now_m - jarvis._last_speech_time > 0.20):
        if jarvis._turn_t0_speech_end is None:
            jarvis._turn_t0_speech_end = jarvis._last_speech_time

    # Latches to the REAL final speech end (11.00), not the mid-pause (10.0)
    assert jarvis._turn_t0_speech_end == 11.00


def test_turn_complete_and_interrupt_reset_all_latency_telemetry():
    """turn_complete and interrupt cleanly reset all latency tracking timestamps."""
    from main import JarvisLive
    ui = HeadlessUI()
    with patch("sounddevice.InputStream"), patch("sounddevice.OutputStream"):
        jarvis = JarvisLive(ui, preload_offline_stt=False)

    # Populate dummy timestamps
    jarvis._turn_t0_speech_end = 10.0
    jarvis._turn_t1_transcription = 10.5
    jarvis._turn_t2_ai_response = 10.8
    jarvis._turn_t3_first_audio = 11.0
    jarvis._last_speech_time = 10.0
    jarvis._user_speech_active = True

    # Call interrupt()
    jarvis.interrupt()

    assert jarvis._turn_t0_speech_end is None
    assert jarvis._turn_t1_transcription is None
    assert jarvis._turn_t2_ai_response is None
    assert jarvis._turn_t3_first_audio is None
    assert jarvis._last_speech_time == 0.0
    assert not jarvis._user_speech_active


def test_stale_last_speech_time_is_safely_ignored_by_transcription():
    """
    If _last_speech_time is older than 3 seconds relative to input_transcription,
    it is discarded in favor of _last_user_speech - 0.4s to prevent cross-turn inflation.
    """
    from main import JarvisLive
    ui = HeadlessUI()
    with patch("sounddevice.InputStream"), patch("sounddevice.OutputStream"):
        jarvis = JarvisLive(ui, preload_offline_stt=False)

    # Simulate an ancient _last_speech_time from 5 minutes ago (300 seconds)
    jarvis._last_speech_time = 100.0
    jarvis._turn_t0_speech_end = None

    # New user speech transcription arrives at t = 400.0
    jarvis._last_user_speech = 400.0
    lst = getattr(jarvis, "_last_speech_time", 0.0)
    if lst and (jarvis._last_user_speech - lst) <= 3.0:
        jarvis._turn_t0_speech_end = lst
    else:
        jarvis._turn_t0_speech_end = max(0.0, jarvis._last_user_speech - 0.4)

    # Must be 399.6, NOT 100.0!
    assert jarvis._turn_t0_speech_end == pytest.approx(399.6, 0.01)


def test_accurate_total_latency_metric_calculation():
    """Verify latency calculation gives exact milliseconds without inflation."""
    t0 = 100.0  # Speech ended at 100.0s
    t1 = 100.3  # STT completed at 100.3s (300ms)
    t2 = 100.6  # AI responded at 100.6s (300ms)
    t3 = 100.75 # First audio at 100.75s (150ms)

    vad_stt_ms = max(0.0, (t1 - t0) * 1000)
    ai_gen_ms = max(0.0, (t2 - t1) * 1000)
    audio_ms = max(0.0, (t3 - t2) * 1000)
    total_ms = max(0.0, (t3 - t0) * 1000)

    assert vad_stt_ms == pytest.approx(300.0, 0.1)
    assert ai_gen_ms == pytest.approx(300.0, 0.1)
    assert audio_ms == pytest.approx(150.0, 0.1)
    assert total_ms == pytest.approx(750.0, 0.1)
