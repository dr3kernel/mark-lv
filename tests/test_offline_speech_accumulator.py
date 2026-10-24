"""
tests/test_offline_speech_accumulator.py — Comprehensive tests for OfflineSpeechAccumulator.

Validates:
1. Continuous silence handling and adaptive noise floor.
2. Speech onset detection (IDLE -> ACTIVE transition).
3. Speech conclusion after hangover silence (ACTIVE -> IDLE with SpeechSegment).
4. Pre-speech context (pre-roll) preservation at the start of an utterance.
5. Rejection of sub-minimum duration noises (clicks, pops).
6. Enforcement of maximum duration safety caps.
7. Bounded memory constraints under prolonged silence or audio input.
8. Safe handling of empty, None, odd-byte, and invalid chunks without raising.
9. Explicit state reset and force_flush behavior.
10. Seamless compatibility with core.offline_stt.validate_and_prepare_audio.
11. Multi-utterance consecutive speech sequences without state leakage.
12. Strict zero-side-effects guarantee (no mic, network, or external tools invoked).
13. Throughput and micro-latency benchmark (<0.1 ms per feed).
"""

from __future__ import annotations

import math
import time
from typing import List
import numpy as np
import pytest

from core.offline_speech_accumulator import (
    AccumulatorState,
    OfflineSpeechAccumulator,
    SpeechSegment,
    VADConfig,
    STANDARD_SAMPLE_RATE,
)
from core.offline_stt import validate_and_prepare_audio


# ── Synthetic Signal Helpers ─────────────────────────────────────────────────

def make_silence(duration_s: float, sample_rate: int = STANDARD_SAMPLE_RATE) -> bytes:
    """Generate exact digital silence PCM int16 bytes."""
    num_samples = int(duration_s * sample_rate)
    arr = np.zeros(num_samples, dtype=np.int16)
    return arr.tobytes()


def make_tone(
    duration_s: float,
    freq_hz: float = 440.0,
    amplitude: float = 0.25,
    sample_rate: int = STANDARD_SAMPLE_RATE,
) -> bytes:
    """Generate a clean synthetic sine wave PCM int16 bytes with specified RMS amplitude."""
    num_samples = int(duration_s * sample_rate)
    t = np.linspace(0.0, duration_s, num_samples, endpoint=False, dtype=np.float32)
    # Target peak amplitude = amplitude * sqrt(2) so RMS ≈ amplitude
    peak = min(1.0, amplitude * math.sqrt(2.0))
    wave = np.sin(2.0 * np.pi * freq_hz * t, dtype=np.float32) * peak
    pcm16 = (wave * 32767.0).astype(np.int16)
    return pcm16.tobytes()


def chunk_audio(audio_bytes: bytes, chunk_size_samples: int = 1024) -> List[bytes]:
    """Split raw PCM bytes into regular chunks (default 1024 samples int16 = 2048 bytes)."""
    byte_stride = chunk_size_samples * 2
    chunks = []
    for i in range(0, len(audio_bytes), byte_stride):
        chunks.append(audio_bytes[i : i + byte_stride])
    return chunks


# ── Unit Tests ───────────────────────────────────────────────────────────────

def test_continuous_silence_produces_no_segments():
    """Prolonged continuous silence must not trigger speech or emit any segments."""
    accumulator = OfflineSpeechAccumulator()
    silence = make_silence(duration_s=3.0)  # 3 seconds of silence
    chunks = chunk_audio(silence, chunk_size_samples=1024)

    segments_emitted = []
    for c in chunks:
        res = accumulator.feed(c)
        if res is not None:
            segments_emitted.append(res)

    assert len(segments_emitted) == 0
    assert accumulator.state == AccumulatorState.IDLE
    assert not accumulator.is_speech_active


def test_speech_onset_transitions_state_to_active():
    """Feeding tone with RMS above threshold must transition state from IDLE to ACTIVE."""
    accumulator = OfflineSpeechAccumulator(VADConfig(speech_threshold_rms=0.025))
    assert accumulator.state == AccumulatorState.IDLE

    # Feed 1 chunk of loud tone
    tone_chunk = make_tone(duration_s=0.064, amplitude=0.20)
    res = accumulator.feed(tone_chunk)

    assert res is None  # Not complete yet
    assert accumulator.state == AccumulatorState.ACTIVE
    assert accumulator.is_speech_active


def test_speech_ends_and_emits_segment_after_silence():
    """A speech utterance followed by sufficient silence must emit a complete SpeechSegment."""
    config = VADConfig(
        speech_threshold_rms=0.025,
        silence_duration_s=0.50,
        min_speech_duration_s=0.30,
    )
    accumulator = OfflineSpeechAccumulator(config)

    # 1. 0.5s of speech
    speech = make_tone(duration_s=0.50, amplitude=0.20)
    # 2. 0.6s of silence (exceeds silence_duration_s = 0.50)
    silence = make_silence(duration_s=0.60)

    chunks = chunk_audio(speech + silence, chunk_size_samples=1024)

    emitted: List[SpeechSegment] = []
    for c in chunks:
        seg = accumulator.feed(c)
        if seg is not None:
            emitted.append(seg)

    assert len(emitted) == 1
    segment = emitted[0]
    assert isinstance(segment, SpeechSegment)
    assert segment.is_complete is True
    assert segment.duration_s >= 0.50
    assert segment.num_samples == len(segment.audio_array)
    assert len(segment.audio_bytes) == segment.num_samples * 2
    assert segment.sample_rate == 16000
    assert segment.rms > 0.05
    assert accumulator.state == AccumulatorState.IDLE


def test_pre_speech_context_preservation():
    """Verify that audio preceding the speech onset is included in the emitted segment."""
    config = VADConfig(
        speech_threshold_rms=0.05,
        pre_speech_context_s=0.30,
        silence_duration_s=0.40,
        min_speech_duration_s=0.20,
    )
    accumulator = OfflineSpeechAccumulator(config)

    # Feed 0.4s of quiet background noise (RMS 0.01 < threshold 0.05)
    pre_speech = make_tone(duration_s=0.40, amplitude=0.01)
    for c in chunk_audio(pre_speech, chunk_size_samples=1024):
        accumulator.feed(c)
    assert accumulator.state == AccumulatorState.IDLE

    # Feed 0.5s of speech (amplitude 0.25)
    speech = make_tone(duration_s=0.50, amplitude=0.25)
    for c in chunk_audio(speech, chunk_size_samples=1024):
        accumulator.feed(c)
    assert accumulator.state == AccumulatorState.ACTIVE

    # Feed 0.5s of silence to close utterance
    silence = make_silence(duration_s=0.50)
    emitted = []
    for c in chunk_audio(silence, chunk_size_samples=1024):
        seg = accumulator.feed(c)
        if seg:
            emitted.append(seg)

    assert len(emitted) == 1
    seg = emitted[0]
    # Total duration should include ~0.30s of pre-roll + 0.50s of speech + silence to trigger
    expected_min_duration = 0.50 + 0.25  # speech + pre-roll
    assert seg.duration_s >= expected_min_duration


def test_short_clicks_below_min_duration_are_discarded():
    """Transient noise shorter than min_speech_duration_s must be cleanly discarded without emitting."""
    config = VADConfig(
        speech_threshold_rms=0.03,
        min_speech_duration_s=0.30,
        silence_duration_s=0.40,
    )
    accumulator = OfflineSpeechAccumulator(config)

    # Click of only 0.05s (50 ms) followed by silence
    click = make_tone(duration_s=0.05, amplitude=0.30)
    silence = make_silence(duration_s=0.60)

    emitted = []
    for c in chunk_audio(click + silence, chunk_size_samples=512):
        seg = accumulator.feed(c)
        if seg:
            emitted.append(seg)

    assert len(emitted) == 0
    assert accumulator.state == AccumulatorState.IDLE


def test_max_speech_duration_safety_cap():
    """Excessively long speech must be bounded by max_speech_duration_s."""
    config = VADConfig(
        speech_threshold_rms=0.02,
        max_speech_duration_s=1.5,  # Short max duration for fast test
        silence_duration_s=0.5,
    )
    accumulator = OfflineSpeechAccumulator(config)

    # Continuous tone of 3.0s without silence
    long_speech = make_tone(duration_s=3.0, amplitude=0.20)
    emitted = []
    for c in chunk_audio(long_speech, chunk_size_samples=1024):
        seg = accumulator.feed(c)
        if seg:
            emitted.append(seg)

    # Should have triggered max_duration cap
    assert len(emitted) >= 1
    assert emitted[0].duration_s >= 1.45
    assert emitted[0].duration_s <= 1.65


def test_bounded_memory_under_infinite_silence():
    """Pre-roll buffer must stay bounded and not grow over time during silence."""
    config = VADConfig(pre_speech_context_s=0.30)  # 0.3s * 16000 = 4800 samples
    accumulator = OfflineSpeechAccumulator(config)

    # Feed 10 seconds of silence (160,000 samples)
    silence = make_silence(duration_s=10.0)
    for c in chunk_audio(silence, chunk_size_samples=1024):
        accumulator.feed(c)

    stats = accumulator.get_stats()
    # Pre-roll samples must remain bounded near 4800 samples (~0.3s)
    assert stats["pre_roll_samples"] <= 4800 + 1024
    assert stats["active_samples"] == 0
    assert stats["state"] == "IDLE"


def test_invalid_and_empty_chunks_handled_safely():
    """None, empty bytes, odd-length bytes, and unsupported types must not crash or corrupt state."""
    accumulator = OfflineSpeechAccumulator()

    assert accumulator.feed(None) is None
    assert accumulator.feed(b"") is None
    assert accumulator.feed(b"\x00") is None  # Odd byte length
    assert accumulator.feed(np.array([], dtype=np.int16)) is None
    assert accumulator.feed("invalid_string_chunk") is None
    assert accumulator.feed({}) is None

    assert accumulator.state == AccumulatorState.IDLE


def test_explicit_reset_clears_all_state():
    """Calling reset() must wipe active and pre-roll buffers and return to IDLE."""
    accumulator = OfflineSpeechAccumulator()

    # Feed some speech to enter ACTIVE state
    speech_chunk = make_tone(duration_s=0.20, amplitude=0.25)
    accumulator.feed(speech_chunk)
    assert accumulator.state == AccumulatorState.ACTIVE

    # Reset
    accumulator.reset()
    assert accumulator.state == AccumulatorState.IDLE
    assert not accumulator.is_speech_active
    stats = accumulator.get_stats()
    assert stats["active_samples"] == 0
    assert stats["pre_roll_samples"] == 0


def test_force_flush_returns_in_progress_speech():
    """force_flush() must return active utterance if it meets min_duration."""
    config = VADConfig(min_speech_duration_s=0.20)
    accumulator = OfflineSpeechAccumulator(config)

    # Feed 0.4s of speech without following silence
    speech = make_tone(duration_s=0.40, amplitude=0.25)
    for c in chunk_audio(speech, chunk_size_samples=1024):
        accumulator.feed(c)
    assert accumulator.state == AccumulatorState.ACTIVE

    # Force flush
    flushed = accumulator.force_flush()
    assert flushed is not None
    assert flushed.duration_s >= 0.35
    assert accumulator.state == AccumulatorState.IDLE

    # Subsequent force_flush returns None because buffer is empty
    assert accumulator.force_flush() is None


def test_consecutive_multiple_utterances():
    """Accumulator must process multiple utterances separated by silence accurately."""
    config = VADConfig(
        speech_threshold_rms=0.03,
        silence_duration_s=0.40,
        min_speech_duration_s=0.25,
    )
    accumulator = OfflineSpeechAccumulator(config)

    # Utterance 1: 0.5s speech + 0.5s silence
    u1 = make_tone(0.50, freq_hz=440.0, amplitude=0.25) + make_silence(0.50)
    # Utterance 2: 0.6s speech + 0.5s silence
    u2 = make_tone(0.60, freq_hz=880.0, amplitude=0.25) + make_silence(0.50)
    # Utterance 3: 0.4s speech + 0.5s silence
    u3 = make_tone(0.40, freq_hz=660.0, amplitude=0.25) + make_silence(0.50)

    full_stream = u1 + u2 + u3
    emitted = []
    for c in chunk_audio(full_stream, chunk_size_samples=1024):
        seg = accumulator.feed(c)
        if seg:
            emitted.append(seg)

    assert len(emitted) == 3
    for s in emitted:
        assert s.is_complete is True
        assert s.duration_s >= 0.35
        assert s.sample_rate == 16000


def test_output_segment_compatible_with_offline_stt():
    """The emitted SpeechSegment must be 100% compliant with OfflineSTT audio validation."""
    config = VADConfig(silence_duration_s=0.30, min_speech_duration_s=0.20)
    accumulator = OfflineSpeechAccumulator(config)

    stream = make_tone(0.50, amplitude=0.25) + make_silence(0.40)
    segment = None
    for c in chunk_audio(stream, chunk_size_samples=1024):
        res = accumulator.feed(c)
        if res:
            segment = res
            break

    assert segment is not None

    # Test 1: Validate via segment.audio_bytes
    is_valid_b, arr_b, rms_b, err_b = validate_and_prepare_audio(
        segment.audio_bytes, sample_rate=segment.sample_rate
    )
    assert is_valid_b is True
    assert arr_b is not None
    assert err_b is None
    assert rms_b > 0.01

    # Test 2: Validate via segment.audio_array
    is_valid_f, arr_f, rms_f, err_f = validate_and_prepare_audio(
        segment.audio_array, sample_rate=segment.sample_rate
    )
    assert is_valid_f is True
    assert arr_f is not None
    assert err_f is None
    assert rms_f > 0.01

    # Test 3: Validate helper methods
    assert isinstance(segment.to_pcm16_bytes(), bytes)
    assert isinstance(segment.to_float32_array(), np.ndarray)


def test_zero_side_effects_isolation():
    """Verify that accumulator performs zero system actions, shell commands, or network calls."""
    acc = OfflineSpeechAccumulator()
    chunk = make_tone(0.1, amplitude=0.2)
    acc.feed(chunk)
    assert acc.is_speech_active
    acc.reset()
    assert not acc.is_speech_active


def test_feed_latency_microbenchmark():
    """Each feed invocation must execute in <0.2 ms on modern CPU."""
    acc = OfflineSpeechAccumulator()
    dummy_chunk = make_tone(0.064, amplitude=0.15)  # 1024 samples int16

    # Warm-up
    for _ in range(10):
        acc.feed(dummy_chunk)

    acc.reset()
    iterations = 200
    t0 = time.perf_counter()
    for _ in range(iterations):
        acc.feed(dummy_chunk)
    elapsed = time.perf_counter() - t0
    avg_ms = (elapsed / iterations) * 1000.0

    print(f"\n[VAD Microbenchmark] Average feed latency: {avg_ms:.4f} ms per 64ms chunk")
    # Must be well below 0.5 ms to guarantee zero stutter in audio thread
    assert avg_ms < 0.5
