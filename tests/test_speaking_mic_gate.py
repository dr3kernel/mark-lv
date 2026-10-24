"""
tests/test_speaking_mic_gate.py — Microphone gate while JARVIS is speaking.

Regression guard for the self-talk loop: when the local stop detector was ready and
JARVIS was speaking, `_listen_audio` fell through and streamed the microphone (which
hears JARVIS's own TTS) to Gemini Live. The frame must still reach the stop detector,
but it must not enter the streaming queue.

All hardware is mocked: sounddevice.InputStream, the stop/clap detectors, the SAPI5
worker and the Spotify ducking threads. Nothing here opens a microphone or speaker.
Detection quality (whether real speech is classified as a stop command) is covered by
test_semantic_interruption.py / test_stop_during_speech.py; real-room echo behavior
can only be validated with real microphone and speakers.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
import pytest_asyncio

from core.headless_ui import HeadlessUI


class MockInputStream:
    """Mock sounddevice.InputStream that lets the test push frames into the callback."""

    def __init__(self, samplerate, channels, dtype, blocksize, device, callback):
        self.callback = callback
        self.is_open = False

    def __enter__(self):
        self.is_open = True
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.is_open = False

    def push_audio(self, data: np.ndarray):
        if self.is_open and self.callback:
            self.callback(data, len(data), None, None)


def _frame(level: int = 3000) -> np.ndarray:
    return np.full(1024, level, dtype=np.int16)


class _Rig:
    def __init__(self, jarvis, stream, stop_detector):
        self.jarvis = jarvis
        self.stream = stream
        self.stop_detector = stop_detector

    async def push(self, level: int = 3000):
        self.stream.push_audio(_frame(level))
        await asyncio.sleep(0.02)  # let call_soon_threadsafe deliver to out_queue

    def streamed(self) -> int:
        return self.jarvis.out_queue.qsize()


@pytest_asyncio.fixture
async def rig():
    from main import JarvisLive

    jarvis = JarvisLive(HeadlessUI())
    jarvis._wake_enabled = False
    jarvis._ptt_enabled = False
    jarvis._phone_active = False
    jarvis._clap_detector = None
    jarvis._sapi5_worker = MagicMock()
    jarvis._tail_until = 0.0

    stop_detector = MagicMock()
    stop_detector.ready = True
    jarvis._stop_detector = stop_detector

    streams = []

    def _open(*args, **kwargs):
        st = MockInputStream(*args, **kwargs)
        streams.append(st)
        return st

    with patch("sounddevice.InputStream", side_effect=_open), \
         patch("main.duck_spotify_volume"), \
         patch("main.restore_spotify_volume"):
        jarvis._loop = asyncio.get_running_loop()
        jarvis._shutdown_event = asyncio.Event()
        jarvis._mic_reload_event = asyncio.Event()
        jarvis.session = MagicMock()
        jarvis.out_queue = asyncio.Queue(maxsize=25)

        mic_task = asyncio.create_task(jarvis._listen_audio())
        await asyncio.sleep(0.05)
        assert len(streams) == 1

        yield _Rig(jarvis, streams[0], stop_detector)

        jarvis._shutdown_event.set()
        mic_task.cancel()
        try:
            await mic_task
        except (asyncio.CancelledError, Exception):
            pass


@pytest.mark.asyncio
async def test_speaking_with_ready_detector_feeds_detector_but_not_gemini(rig):
    """Detector ready + JARVIS speaking: detector gets the frames, Gemini gets nothing."""
    rig.jarvis._is_speaking = True

    for _ in range(3):
        await rig.push()

    assert rig.stop_detector.feed.call_count == 3
    assert rig.streamed() == 0


@pytest.mark.asyncio
async def test_speaking_without_ready_detector_keeps_acoustic_fallback(rig):
    """Detector not ready: the EchoGuard fallback still decides what happens."""
    rig.stop_detector.ready = False
    rig.jarvis._is_speaking = True
    rig.jarvis.interrupt = MagicMock()

    # Pure echo: dropped, no interrupt, nothing streamed.
    rig.jarvis._echo = MagicMock()
    rig.jarvis._echo.is_user_speech.return_value = False
    await rig.push()
    assert rig.jarvis._echo.is_user_speech.called
    rig.jarvis.interrupt.assert_not_called()
    assert rig.streamed() == 0

    # Genuine user voice over the echo: existing fallback interrupts the speech.
    rig.jarvis._echo.is_user_speech.return_value = True
    await rig.push()
    rig.jarvis.interrupt.assert_called_once()


@pytest.mark.asyncio
async def test_input_resumes_after_speech_and_protection_tail(rig):
    """After speech ends and the echo tail expires, legitimate input is streamed again."""
    rig.jarvis._is_speaking = True
    await rig.push()
    assert rig.streamed() == 0

    rig.jarvis.set_speaking(False)
    rig.jarvis._tail_until = 0.0  # protection tail expired
    await rig.push()

    assert rig.streamed() == 1
    item = rig.jarvis.out_queue.get_nowait()
    assert item["mime_type"] == "audio/pcm"


@pytest.mark.asyncio
async def test_muted_ui_blocks_streaming_in_every_state(rig):
    """ui.muted keeps blocking the stream whether or not JARVIS is speaking."""
    rig.jarvis.ui.muted = True

    rig.jarvis._is_speaking = False
    await rig.push()
    rig.jarvis._is_speaking = True
    await rig.push()

    assert rig.streamed() == 0


@pytest.mark.asyncio
async def test_voice_interrupt_during_speech_still_works(rig):
    """The detector keeps receiving frames mid-speech and interrupt() releases the gate.

    Whether real audio is classified as a stop command is covered by other test files;
    here we verify the wiring: frames reach the detector while speaking, interrupt()
    ends the speaking state, and legitimate input streams again afterwards.
    """
    rig.jarvis._is_speaking = True
    await rig.push()
    assert rig.stop_detector.feed.call_count == 1
    assert rig.streamed() == 0

    rig.jarvis.interrupt()
    assert rig.jarvis._is_speaking is False

    rig.jarvis._tail_until = 0.0
    await rig.push()
    assert rig.stop_detector.feed.call_count == 2
    assert rig.streamed() == 1
