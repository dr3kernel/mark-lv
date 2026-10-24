"""
tests/test_vad_latency_homologation.py — Formal Homologation Tests for VAD Latency & Silence Threshold.
Validates the empirical decision to maintain silence_duration_s = 0.50s (Etapa 2D.5.6C).
"""

from __future__ import annotations

import math
import numpy as np
import pytest

from core.offline_speech_accumulator import (
    AccumulatorState,
    OfflineSpeechAccumulator,
    SpeechSegment,
    VADConfig,
    STANDARD_SAMPLE_RATE,
)
from core.offline_stt import OfflineSTT, TranscriptionResult
from core.offline_intent_router import OfflineIntentRouter, IntentStatus


def make_tone_pcm(duration_s: float, freq_hz: float = 400.0, amplitude: float = 0.20) -> bytes:
    num_samples = int(duration_s * STANDARD_SAMPLE_RATE)
    t = np.linspace(0.0, duration_s, num_samples, endpoint=False, dtype=np.float32)
    wave = np.sin(2.0 * np.pi * freq_hz * t, dtype=np.float32) * (amplitude * math.sqrt(2.0))
    pcm16 = (np.clip(wave, -1.0, 1.0) * 32767.0).astype(np.int16)
    return pcm16.tobytes()


def make_silence_pcm(duration_s: float) -> bytes:
    return np.zeros(int(duration_s * STANDARD_SAMPLE_RATE), dtype=np.int16).tobytes()


def chunk_pcm(pcm_bytes: bytes, chunk_samples: int = 1024) -> list[bytes]:
    stride = chunk_samples * 2
    return [pcm_bytes[i : i + stride] for i in range(0, len(pcm_bytes), stride)]


# ─────────────────────────────────────────────────────────────────────────────
# 1. Natural Pause & Fragmentation Protection Tests
# ─────────────────────────────────────────────────────────────────────────────


def test_vad_0_50s_absorbs_natural_pauses_without_fragmentation():
    """
    Validates that silence_duration_s = 0.50s keeps natural mid-sentence pauses (200-400ms)
    intact as a single continuous utterance, preventing premature fragmentation.
    """
    config = VADConfig(silence_duration_s=0.50)
    acc = OfflineSpeechAccumulator(config=config)

    # Utterance 1 ("Jarvis", 0.5s) + Natural Pause (0.35s) + Utterance 2 ("que horas são", 0.8s) + Silence (0.8s)
    speech1 = make_tone_pcm(0.5, freq_hz=300, amplitude=0.20)
    pause = make_silence_pcm(0.35)
    speech2 = make_tone_pcm(0.8, freq_hz=400, amplitude=0.20)
    final_silence = make_silence_pcm(0.8)

    audio = speech1 + pause + speech2 + final_silence
    chunks = chunk_pcm(audio, chunk_samples=1024)

    emitted = []
    for c in chunks:
        seg = acc.feed(c)
        if seg is not None:
            emitted.append(seg)

    # MUST be exactly 1 segment (not fragmented)
    assert len(emitted) == 1
    assert emitted[0].is_complete
    # Duration must include both speech parts and the mid-pause
    assert emitted[0].duration_s >= 1.40


def test_vad_0_35s_produces_undesirable_premature_fragmentation():
    """
    Demonstrates empirically why silence_duration_s = 0.35s is unsafe:
    A 420ms natural breath/pause causes premature termination into 2 fragmented segments,
    whereas 0.50s cleanly absorbs it as 1 intact utterance.
    """
    speech1 = make_tone_pcm(0.5, freq_hz=300, amplitude=0.20)
    pause = make_silence_pcm(0.42)  # 420ms natural conversational pause
    speech2 = make_tone_pcm(0.8, freq_hz=400, amplitude=0.20)
    final_silence = make_silence_pcm(0.8)

    audio = speech1 + pause + speech2 + final_silence
    chunks = chunk_pcm(audio, chunk_samples=1024)

    # 1. Test 0.50s baseline: must remain 1 intact segment
    acc_50 = OfflineSpeechAccumulator(VADConfig(silence_duration_s=0.50))
    emitted_50 = [s for c in chunks if (s := acc_50.feed(c))]
    assert len(emitted_50) == 1, "0.50s must absorb 420ms pause as a single sentence"

    # 2. Test 0.35s experimental: breaks into 2 fragmented segments
    acc_35 = OfflineSpeechAccumulator(VADConfig(silence_duration_s=0.35))
    emitted_35 = [s for c in chunks if (s := acc_35.feed(c))]
    assert len(emitted_35) == 2, "0.35s causes undesirable premature fragmentation on 420ms pause"


def test_vad_0_50s_closes_cleanly_on_true_end_of_utterance():
    """Validates that pauses >= 500ms cleanly terminate the segment in the 0.50s configuration."""
    config = VADConfig(silence_duration_s=0.50)
    acc = OfflineSpeechAccumulator(config=config)

    speech = make_tone_pcm(0.6, freq_hz=350, amplitude=0.25)
    silence = make_silence_pcm(0.65) # >= 500ms
    chunks = chunk_pcm(speech + silence, chunk_samples=1024)

    emitted = []
    for c in chunks:
        seg = acc.feed(c)
        if seg is not None:
            emitted.append(seg)

    assert len(emitted) == 1
    assert acc.state == AccumulatorState.IDLE


# ─────────────────────────────────────────────────────────────────────────────
# 2. Audio Segment Integrity & Padding Contract Tests
# ─────────────────────────────────────────────────────────────────────────────


def test_emitted_speech_segment_contract_and_integrity():
    """Emitted SpeechSegment strictly conforms to the audio contract required by OfflineSTT."""
    acc = OfflineSpeechAccumulator(VADConfig(silence_duration_s=0.50))
    speech = make_tone_pcm(0.5, freq_hz=440, amplitude=0.20)
    silence = make_silence_pcm(0.6)

    emitted = []
    for c in chunk_pcm(speech + silence, chunk_samples=1024):
        seg = acc.feed(c)
        if seg is not None:
            emitted.append(seg)

    assert len(emitted) == 1
    seg = emitted[0]

    assert isinstance(seg.audio_bytes, bytes)
    assert isinstance(seg.audio_array, np.ndarray)
    assert len(seg.audio_bytes) == len(seg.audio_array) * 2
    assert seg.sample_rate == 16000
    assert seg.audio_array.dtype == np.float32
    assert np.all(seg.audio_array >= -1.0) and np.all(seg.audio_array <= 1.0)
    assert seg.duration_s == pytest.approx(float(len(seg.audio_array)) / 16000.0, 0.01)


def test_post_padding_trim_preserves_trailing_150ms():
    """Verify that trimming excess silence preserves 150ms of post-roll padding."""
    config = VADConfig(silence_duration_s=0.50)
    acc = OfflineSpeechAccumulator(config=config)

    # 1.0s speech + 1.0s silence
    speech = make_tone_pcm(1.0, freq_hz=300, amplitude=0.25)
    silence = make_silence_pcm(1.0)

    emitted = []
    for c in chunk_pcm(speech + silence, chunk_samples=1024):
        seg = acc.feed(c)
        if seg is not None:
            emitted.append(seg)

    assert len(emitted) == 1
    seg = emitted[0]
    # Speech was 1.0s, pre-roll context was up to 0.30s, post-roll padding is 0.15s
    # Total segment duration should be around 1.15s to 1.45s, not 2.0s
    assert 1.10 <= seg.duration_s <= 1.50


# ─────────────────────────────────────────────────────────────────────────────
# 3. End-to-End Pipeline Integration with 0.50s VAD
# ─────────────────────────────────────────────────────────────────────────────


def test_pipeline_integration_accumulator_to_intent_router():
    """
    Verify complete chain: Accumulator (0.50s) -> Segment -> STT Mock -> Intent Router.
    Validates that unbroken segment delivers expected authorized local intent.
    """
    acc = OfflineSpeechAccumulator(VADConfig(silence_duration_s=0.50))
    router = OfflineIntentRouter()

    speech = make_tone_pcm(0.8, freq_hz=440, amplitude=0.25)
    silence = make_silence_pcm(0.6)

    emitted = []
    for c in chunk_pcm(speech + silence, chunk_samples=1024):
        seg = acc.feed(c)
        if seg:
            emitted.append(seg)

    assert len(emitted) == 1
    seg = emitted[0]

    # Mock STT output
    mock_stt_res = TranscriptionResult(
        text="que horas são?",
        confidence=0.97,
        inference_time_ms=12.0,
        success=True,
    )

    intent_res = router.route(mock_stt_res)
    assert intent_res.status == IntentStatus.AUTHORIZED_LOCAL
    assert intent_res.intent == "get_time"
    assert intent_res.action_name == "get_current_time"


def test_multi_turn_consecutive_utterances_no_leakage():
    """Two back-to-back utterances separated by 1s silence must yield 2 separate clean segments."""
    acc = OfflineSpeechAccumulator(VADConfig(silence_duration_s=0.50))

    cmd1 = make_tone_pcm(0.6, freq_hz=300, amplitude=0.20)
    gap1 = make_silence_pcm(1.0)
    cmd2 = make_tone_pcm(0.7, freq_hz=500, amplitude=0.20)
    gap2 = make_silence_pcm(1.0)

    audio = cmd1 + gap1 + cmd2 + gap2
    emitted = []
    for c in chunk_pcm(audio, chunk_samples=1024):
        seg = acc.feed(c)
        if seg:
            emitted.append(seg)

    assert len(emitted) == 2
    assert emitted[0].is_complete
    assert emitted[1].is_complete
    assert acc.state == AccumulatorState.IDLE
