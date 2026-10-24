"""
tests/test_offline_stt.py — Comprehensive isolated unit tests for core/offline_stt.py.

Verifies:
1. Module import without loading model weights.
2. Initialization and model injection (dependency injection).
3. Audio validation (None, empty, wrong sample rate, odd byte length, invalid dtype).
4. Audio format conversion (int16 -> float32 [-1.0, 1.0], 2D mono flattening).
5. Silence short-circuit (fast zero RMS return).
6. Mocked successful transcription with metadata and segments.
7. Mocked empty / no-speech transcription.
8. Exception safety (model error handling without crashing).
9. Local model discovery and cache checking without network access.
10. Security invariants: zero tool execution, zero disk file writes, local_files_only enforcement.
11. Real local model execution on synthetic audio (without microphone).
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from core import offline_stt
from core.offline_stt import (
    OfflineSTT,
    TranscriptionResult,
    is_model_cached,
    list_local_whisper_models,
    validate_and_prepare_audio,
)


# ── 1. Import and Lazy Loading Tests ─────────────────────────────────────────

def test_module_import_does_not_load_model():
    """Importing core.offline_stt or instantiating OfflineSTT must NOT load weights."""
    stt = OfflineSTT(model_size="base")
    assert stt._model is None
    assert stt.is_ready is False


def test_dependency_injection_of_mock_model():
    """An external model instance can be injected directly for testing."""
    mock_model = MagicMock()
    stt = OfflineSTT(model=mock_model)
    assert stt.is_ready is True
    assert stt._model is mock_model


# ── 2. Audio Validation and Format Conversion Tests ─────────────────────────

def test_validate_audio_none_and_empty():
    """Audio validation must reject None, 0-byte buffer, and 0-sample array."""
    valid, _, _, err = validate_and_prepare_audio(None)
    assert valid is False
    assert "vazio" in err.lower() or "none" in err.lower()

    valid, _, _, err = validate_and_prepare_audio(b"")
    assert valid is False
    assert "vazio" in err.lower()

    valid, _, _, err = validate_and_prepare_audio(np.array([], dtype=np.int16))
    assert valid is False
    assert "vazio" in err.lower()


def test_validate_audio_odd_byte_length():
    """int16 PCM bytes must have an even length."""
    valid, _, _, err = validate_and_prepare_audio(b"\x00\x01\x02")
    assert valid is False
    assert "ímpar" in err.lower() or "inválido" in err.lower()


def test_validate_audio_sample_rate():
    """Audio must be explicitly 16000 Hz."""
    pcm = (np.ones(1600, dtype=np.int16) * 1000).tobytes()
    valid, _, _, err = validate_and_prepare_audio(pcm, sample_rate=44100)
    assert valid is False
    assert "16000" in err


def test_validate_audio_conversion_int16_to_float32():
    """int16 audio (bytes or ndarray) must be converted to float32 normalized in [-1.0, 1.0]."""
    raw_int16 = np.array([-32768, 0, 16384, 32767] * 400, dtype=np.int16)
    # Test as bytes
    valid, float_arr, rms, err = validate_and_prepare_audio(raw_int16.tobytes())
    assert valid is True
    assert err is None
    assert float_arr.dtype == np.float32
    assert float_arr[0] == -1.0
    assert float_arr[1] == 0.0
    assert abs(float_arr[2] - 0.5) < 0.01
    assert rms > 0.0

    # Test as ndarray
    valid2, float_arr2, rms2, err2 = validate_and_prepare_audio(raw_int16)
    assert valid2 is True
    assert float_arr2.dtype == np.float32
    assert float_arr2[0] == -1.0


def test_validate_audio_multi_channel_flattening():
    """2D stereo or multi-channel audio must be converted to mono 1D."""
    stereo = np.zeros((1600, 2), dtype=np.int16)
    valid, float_arr, _, _ = validate_and_prepare_audio(stereo)
    assert valid is True
    assert float_arr.ndim == 1
    assert len(float_arr) == 1600


# ── 3. Silence Detection Short-Circuit ───────────────────────────────────────

def test_transcribe_silence_short_circuit_without_model():
    """Pure silence or zero-RMS audio must return immediately without calling model."""
    stt = OfflineSTT(model=None)  # No model loaded!
    silence_pcm = np.zeros(16000, dtype=np.int16).tobytes()

    res = stt.transcribe(silence_pcm)
    assert res.success is True
    assert res.text == ""
    assert res.no_speech_prob == 1.0
    assert res.duration_s == 1.0
    assert res.inference_time_ms < 5.0  # Must be near-instantaneous


# ── 4. Mocked Transcription and Metadata Parsing ────────────────────────────

class MockSegment:
    def __init__(self, text: str, start: float, end: float, avg_logprob: float, no_speech_prob: float):
        self.id = 1
        self.text = text
        self.start = start
        self.end = end
        self.avg_logprob = avg_logprob
        self.no_speech_prob = no_speech_prob


class MockInfo:
    def __init__(self, language: str = "pt"):
        self.language = language


def test_transcribe_with_mocked_model():
    """Transcription must correctly parse text, segments, confidence and duration."""
    mock_model = MagicMock()
    mock_segments = [
        MockSegment("Olá JARVIS,", 0.0, 1.2, -0.15, 0.02),
        MockSegment("abra o navegador.", 1.2, 2.5, -0.10, 0.01),
    ]
    mock_model.transcribe.return_value = (iter(mock_segments), MockInfo("pt"))

    stt = OfflineSTT(model=mock_model)
    # Generate non-silent audio
    audio = (np.sin(np.linspace(0, 100, 16000 * 2)) * 10000).astype(np.int16)

    res = stt.transcribe(audio)

    assert res.success is True
    assert res.text == "Olá JARVIS, abra o navegador."
    assert res.language == "pt"
    assert res.duration_s == 2.0
    assert len(res.segments) == 2
    assert res.segments[0]["text"] == "Olá JARVIS,"
    assert res.segments[1]["text"] == "abra o navegador."
    assert res.confidence > 0.8
    assert res.no_speech_prob == 0.02
    assert res.error is None
    mock_model.transcribe.assert_called_once()


def test_transcribe_with_empty_segments():
    """When model segments are empty, returns text='' cleanly without error."""
    mock_model = MagicMock()
    mock_model.transcribe.return_value = (iter([]), MockInfo("pt"))

    stt = OfflineSTT(model=mock_model)
    audio = (np.sin(np.linspace(0, 100, 16000)) * 5000).astype(np.int16)

    res = stt.transcribe(audio)
    assert res.success is True
    assert res.text == ""
    assert res.segments == []


# ── 5. Error Handling and Exception Safety ──────────────────────────────────

def test_transcribe_catches_model_exception():
    """If the underlying model raises an exception, transcribe returns success=False safely."""
    mock_model = MagicMock()
    mock_model.transcribe.side_effect = RuntimeError("CTranslate2 internal CUDA/CPU fault")

    stt = OfflineSTT(model=mock_model)
    audio = (np.sin(np.linspace(0, 100, 16000)) * 5000).astype(np.int16)

    res = stt.transcribe(audio)
    assert res.success is False
    assert res.text == ""
    assert "Erro de inferência" in res.error
    assert "RuntimeError" in res.error


def test_transcribe_invalid_audio_returns_error_result():
    """Invalid audio returns a TranscriptionResult with success=False, not an unhandled exception."""
    stt = OfflineSTT(model=MagicMock())
    res = stt.transcribe("this is a string not audio bytes")
    assert res.success is False
    assert "não suportado" in res.error


# ── 6. Local Model Discovery & Offline Enforcement ──────────────────────────

def test_local_model_discovery():
    """list_local_whisper_models discovers models in cache without network requests."""
    models = list_local_whisper_models()
    assert isinstance(models, list)
    # The user environment has tiny, base, small
    assert "tiny" in models
    assert "base" in models
    assert is_model_cached("tiny") is True
    assert is_model_cached("base") is True
    assert is_model_cached("non_existent_fake_model_xyz") is False


def test_offline_stt_enforces_local_files_only():
    """OfflineSTT must default to local_files_only=True."""
    stt = OfflineSTT(model_size="base")
    assert stt.local_files_only is True


# ── 7. Security Invariants ──────────────────────────────────────────────────

def test_security_invariants_no_tool_execution():
    """OfflineSTT must NEVER execute any tools, actions, or file operations."""
    stt = OfflineSTT(model_size="base")
    # Verify no action/tool methods exist on the class
    for forbidden in ["execute_tool", "run_action", "open_app", "send_message", "confirm"]:
        assert not hasattr(stt, forbidden)


def test_security_invariants_no_disk_writes(tmp_path):
    """Transcription must not create any audio or text files on disk."""
    mock_model = MagicMock()
    mock_model.transcribe.return_value = (iter([MockSegment("Teste", 0.0, 1.0, -0.1, 0.0)]), MockInfo())
    stt = OfflineSTT(model=mock_model)

    audio = (np.sin(np.linspace(0, 100, 16000)) * 5000).astype(np.int16)

    # Count files in current working dir before & after
    before_files = set(Path(".").iterdir())
    res = stt.transcribe(audio)
    after_files = set(Path(".").iterdir())

    assert res.success is True
    assert before_files == after_files


# ── 8. Real Model Execution Test (Controlled Synthetic Audio) ───────────────

@pytest.mark.skipif(not is_model_cached("tiny"), reason="tiny model not cached locally")
def test_real_model_synthetic_transcription_controlled():
    """
    Controlled integration test using real cached 'tiny' model and synthetic audio.
    Does NOT open microphone or network sockets.
    Measures and logs real inference time.
    """
    stt = OfflineSTT(model_size="tiny", compute_type="int8", local_files_only=True)
    loaded = stt.load_model()
    assert loaded is True
    assert stt.is_ready is True

    # 1.5 seconds of synthetic audio (sine wave: no intelligible speech)
    t = np.linspace(0, 1.5, int(16000 * 1.5), endpoint=False)
    synthetic_pcm = (np.sin(2 * np.pi * 440 * t) * 15000).astype(np.int16)

    t0 = time.perf_counter()
    res = stt.transcribe(synthetic_pcm, language="pt", beam_size=1)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert res.success is True
    assert isinstance(res.text, str)
    assert res.duration_s == 1.5
    assert res.inference_time_ms > 0.0
    print(f"\n[BENCHMARK] Real 'tiny' STT on 1.5s synthetic audio: {elapsed_ms:.1f}ms (inference: {res.inference_time_ms:.1f}ms)")

    # Clean unload
    stt.unload_model()
    assert stt.is_ready is False
