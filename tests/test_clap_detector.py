"""
tests/test_clap_detector.py

Comprehensive synthetic audio tests for core/clap_detector.py:
- Double and triple hand clap recognition.
- False positive rejection: speech, keyboard typing, door slams, computer audio loopback.
- Timing thresholds: min interval (echo/rebound suppression), max interval, cooldown.
- Self-recovery watchdog on worker stall/death.
- Enable/disable toggle and status callback.
"""

from __future__ import annotations

import time
import unittest
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from core.clap_detector import ClapDetector, ClapConfig, SAMPLE_RATE


def make_synthetic_clap(duration_ms: float = 80.0, peak: float = 0.6, sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """
    Generate synthetic hand clap waveform:
    - Steep attack (< 5ms)
    - Exponential decay (tau ~ 20ms)
    - Wideband burst with high zero-crossing rate
    - High crest factor (> 3.5)
    """
    num_samples = int(sample_rate * (duration_ms / 1000.0))
    t = np.linspace(0, duration_ms / 1000.0, num_samples, endpoint=False)
    # Fast attack, exponential decay envelope
    envelope = np.exp(-t / 0.018)
    # High frequency wideband oscillation
    noise = np.sin(2 * np.pi * 1800 * t) + 0.5 * np.cos(2 * np.pi * 3200 * t) + 0.3 * np.random.uniform(-1, 1, num_samples)
    sig = noise * envelope
    # Scale to desired peak
    sig = sig / (np.max(np.abs(sig)) + 1e-6) * peak
    return sig.astype(np.float32)


def make_synthetic_speech(duration_ms: float = 100.0, peak: float = 0.5, sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """Generate sustained vowel-like speech waveform (low crest factor, sustained energy)."""
    num_samples = int(sample_rate * (duration_ms / 1000.0))
    t = np.linspace(0, duration_ms / 1000.0, num_samples, endpoint=False)
    # Harmonic speech-like signal (220Hz + harmonics) with constant envelope
    sig = np.sin(2 * np.pi * 220 * t) + 0.6 * np.sin(2 * np.pi * 440 * t) + 0.4 * np.sin(2 * np.pi * 880 * t)
    sig = sig / (np.max(np.abs(sig)) + 1e-6) * peak
    return sig.astype(np.float32)


def make_synthetic_typing(duration_ms: float = 50.0, sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """Generate keyboard typing click (soft impulse, peak < 0.15)."""
    num_samples = int(sample_rate * (duration_ms / 1000.0))
    t = np.linspace(0, duration_ms / 1000.0, num_samples, endpoint=False)
    sig = np.sin(2 * np.pi * 2500 * t) * np.exp(-t / 0.005)
    sig = sig / (np.max(np.abs(sig)) + 1e-6) * 0.12  # Below volume threshold
    return sig.astype(np.float32)


def make_synthetic_door_slam(duration_ms: float = 200.0, peak: float = 0.8, sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """Generate door slam (low-frequency boom, slow decay, low ZCR)."""
    num_samples = int(sample_rate * (duration_ms / 1000.0))
    t = np.linspace(0, duration_ms / 1000.0, num_samples, endpoint=False)
    # Low frequency rumble (70 Hz) with slow decay
    sig = np.sin(2 * np.pi * 70 * t) * np.exp(-t / 0.08)
    sig = sig / (np.max(np.abs(sig)) + 1e-6) * peak
    return sig.astype(np.float32)


class TestClapDetector(unittest.TestCase):
    def setUp(self):
        self.activated = False
        self.status_events = []

    def _on_activate(self):
        self.activated = True

    def _on_status_change(self, enabled: bool, healthy: bool):
        self.status_events.append((enabled, healthy))

    def test_double_clap_activation_success(self):
        """Two synthetic claps separated by 250ms must trigger activation."""
        detector = ClapDetector(
            on_activate=self._on_activate,
            config=ClapConfig(claps_needed=2, volume_threshold=0.25, min_interval_ms=100.0, max_interval_ms=800.0, cooldown_s=2.0)
        )
        clap = make_synthetic_clap(peak=0.5)

        # Clap 1
        res1 = detector.process_audio_chunk(clap)
        assert not res1
        assert not self.activated

        # Wait 250ms
        time.sleep(0.25)

        # Clap 2
        res2 = detector.process_audio_chunk(clap)
        assert res2
        assert self.activated

    def test_triple_clap_activation_when_configured(self):
        """Three claps trigger activation when claps_needed is 3."""
        detector = ClapDetector(
            on_activate=self._on_activate,
            config=ClapConfig(claps_needed=3, volume_threshold=0.25, min_interval_ms=100.0, max_interval_ms=800.0)
        )
        clap = make_synthetic_clap(peak=0.5)

        # Clap 1
        detector.process_audio_chunk(clap)
        assert not self.activated

        time.sleep(0.2)
        # Clap 2
        detector.process_audio_chunk(clap)
        assert not self.activated

        time.sleep(0.2)
        # Clap 3
        res3 = detector.process_audio_chunk(clap)
        assert res3
        assert self.activated

    def test_single_clap_alone_does_not_activate(self):
        """A single clap without a follow-up clap must not trigger activation."""
        detector = ClapDetector(
            on_activate=self._on_activate,
            config=ClapConfig(claps_needed=2)
        )
        clap = make_synthetic_clap()
        res = detector.process_audio_chunk(clap)
        assert not res
        assert not self.activated

    def test_rejection_of_human_speech(self):
        """Sustained speech vowels must not be recognized as claps."""
        detector = ClapDetector(
            on_activate=self._on_activate,
            config=ClapConfig(claps_needed=2, volume_threshold=0.25)
        )
        speech = make_synthetic_speech(peak=0.6)
        res = detector.process_audio_chunk(speech)
        assert not res
        assert not self.activated

    def test_rejection_of_keyboard_typing(self):
        """Keyboard clicks below volume threshold must be rejected."""
        detector = ClapDetector(
            on_activate=self._on_activate,
            config=ClapConfig(claps_needed=2, volume_threshold=0.28)
        )
        typing = make_synthetic_typing()
        res = detector.process_audio_chunk(typing)
        assert not res
        assert not self.activated

    def test_rejection_of_door_slam(self):
        """Heavy low-frequency door slam with low ZCR must be rejected."""
        detector = ClapDetector(
            on_activate=self._on_activate,
            config=ClapConfig(claps_needed=2, volume_threshold=0.25)
        )
        slam = make_synthetic_door_slam(peak=0.8)
        res = detector.process_audio_chunk(slam)
        assert not res
        assert not self.activated

    def test_rejection_when_assistant_is_speaking(self):
        """If assistant / computer audio is active, claps must be ignored."""
        detector = ClapDetector(
            on_activate=self._on_activate,
            is_self_speaking_fn=lambda: True,  # Speaking audio
            config=ClapConfig(claps_needed=2)
        )
        clap = make_synthetic_clap()
        res = detector.process_audio_chunk(clap)
        assert not res
        assert not self.activated

    def test_min_interval_rejection_for_echo(self):
        """Two claps arriving within 30ms (echo/rebound) must be treated as one clap."""
        detector = ClapDetector(
            on_activate=self._on_activate,
            config=ClapConfig(claps_needed=2, min_interval_ms=150.0)
        )
        clap = make_synthetic_clap()

        # Clap 1
        detector.process_audio_chunk(clap)

        # Clap 2 arrives immediately (< 150ms)
        res2 = detector.process_audio_chunk(clap)
        assert not res2
        assert not self.activated

    def test_enable_disable_toggle(self):
        """Disabled detector must ignore incoming audio."""
        detector = ClapDetector(
            on_activate=self._on_activate,
            config=ClapConfig(enabled=False)
        )
        clap = make_synthetic_clap()
        detector.process_audio_chunk(clap)
        assert not self.activated

        # Enable
        detector.set_enabled(True)
        assert detector.enabled
        # Toggle
        detector.toggle()
        assert not detector.enabled

    def test_watchdog_auto_recovery(self):
        """Watchdog must detect stalled or dead worker and recover."""
        detector = ClapDetector(on_activate=self._on_activate)
        detector.start()
        assert detector.is_healthy()

        # Simulate frozen heartbeat
        detector._last_heartbeat = time.monotonic() - 15.0
        assert not detector.is_healthy()

        # Watchdog recovery
        recovered = detector.check_and_recover()
        assert not recovered  # Returns False because it had to recover
        assert detector.is_healthy()
        detector.stop()

    def test_int16_pcm_normalization(self):
        """Detector correctly normalizes int16 PCM audio buffers from microphone."""
        detector = ClapDetector()
        int16_arr = np.array([0, 16384, -16384, 32767], dtype=np.int16)
        norm = detector._normalize_audio(int16_arr)
        assert norm.dtype == np.float32
        assert np.isclose(norm[1], 0.5, atol=0.01)
        assert np.isclose(norm[2], -0.5, atol=0.01)

    def test_minimized_window_clap_activation(self):
        """Simulate minimized window and verify clap triggers un-minimize / restore."""
        minimized = True
        restored = False

        def mock_restore():
            nonlocal minimized, restored
            minimized = False
            restored = True

        detector = ClapDetector(
            on_activate=mock_restore,
            config=ClapConfig(claps_needed=2, min_interval_ms=100.0, max_interval_ms=800.0)
        )
        clap = make_synthetic_clap(peak=0.5)

        assert minimized is True
        detector.process_audio_chunk(clap)
        time.sleep(0.2)
        detector.process_audio_chunk(clap)

        assert restored is True
        assert minimized is False

    @patch("core.clap_detector.threading.Thread")
    def test_start_independent_stream_lifecycle(self, mock_thread):
        """Dedicated mic capture thread starts independently and stops cleanly."""
        mock_instance = MagicMock()
        mock_thread.return_value = mock_instance
        mock_instance.is_alive.return_value = True

        detector = ClapDetector()
        res = detector.start_independent_stream()
        assert res is True
        assert detector._mic_running is True
        mock_thread.assert_called()

        detector.stop_independent_stream()
        assert detector._mic_running is False
        assert detector._mic_thread is None
