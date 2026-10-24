"""
tests/test_persistent_microphone.py — Tests for persistent, decoupled microphone capture in JARVIS Mark LV.

Verifies:
1. Single audio producer: only one active sounddevice.InputStream at any given time.
2. Capture persistence across remote session teardown / network drops.
3. Audio resumption: chunks resume forwarding when a new session is established.
4. Zero leakage to dead/closed sessions: no audio forwarded when session is None.
5. Continuous local consumption: LocalStopDetector and ClapDetector receive audio in all states.
6. Clean device reload upon audio device change signal.
7. Bounded queue and head-drop eviction (no memory growth under load).
8. Clean cancellation and stream teardown upon shutdown.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch
import numpy as np
import pytest

from core.headless_ui import HeadlessUI


class MockInputStream:
    """Mock sounddevice.InputStream to simulate audio hardware callbacks."""
    active_instances = 0

    def __init__(self, samplerate, channels, dtype, blocksize, device, callback):
        self.samplerate = samplerate
        self.channels = channels
        self.dtype = dtype
        self.blocksize = blocksize
        self.device = device
        self.callback = callback
        self.is_open = False
        self.closed = False
        MockInputStream.active_instances += 1

    def __enter__(self):
        self.is_open = True
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.is_open = False
        self.closed = True
        MockInputStream.active_instances -= 1

    def push_audio(self, data: np.ndarray):
        """Simulate a hardware audio frame arrival on PortAudio callback thread."""
        if self.is_open and self.callback:
            self.callback(data, len(data), None, None)


@pytest.fixture
def clean_stream_count():
    MockInputStream.active_instances = 0
    yield
    MockInputStream.active_instances = 0


@pytest.mark.asyncio
async def test_single_audio_producer_and_persistence(clean_stream_count):
    """
    Verify that only one microphone stream is created, and it persists
    even when the remote Gemini session starts, fails, and disconnects.
    """
    from main import JarvisLive

    ui = HeadlessUI()
    jarvis = JarvisLive(ui)

    created_streams = []

    def mock_open_input_stream(*args, **kwargs):
        st = MockInputStream(*args, **kwargs)
        created_streams.append(st)
        return st

    with patch("sounddevice.InputStream", side_effect=mock_open_input_stream):
        jarvis._loop = asyncio.get_running_loop()
        jarvis._shutdown_event = asyncio.Event()
        jarvis._mic_reload_event = asyncio.Event()

        # Start persistent microphone capture
        mic_task = asyncio.create_task(jarvis._listen_audio())
        await asyncio.sleep(0.05)

        # 1. Exactly one stream is open
        assert len(created_streams) == 1
        stream = created_streams[0]
        assert stream.is_open is True
        assert MockInputStream.active_instances == 1

        # 2. Simulate Gemini session 1 CONNECTED
        mock_session_1 = MagicMock()
        jarvis.session = mock_session_1
        jarvis.out_queue = asyncio.Queue(maxsize=25)

        dummy_audio = np.zeros(1024, dtype=np.int16)
        stream.push_audio(dummy_audio)
        await asyncio.sleep(0.02)

        # Audio chunk should have entered out_queue for Gemini
        assert not jarvis.out_queue.empty()
        item = jarvis.out_queue.get_nowait()
        assert item["mime_type"] == "audio/pcm"
        assert len(item["data"]) == 2048

        # 3. Simulate Gemini session 1 DROPPING (network failure)
        jarvis.session = None
        jarvis.out_queue = None

        # Microphone stream MUST remain open!
        assert stream.is_open is True
        assert MockInputStream.active_instances == 1

        # 4. Audio pushed while disconnected must NOT raise and must NOT route anywhere
        stream.push_audio(dummy_audio)
        await asyncio.sleep(0.02)
        assert jarvis.session is None
        assert jarvis.out_queue is None

        # 5. Simulate Gemini session 2 RECONNECTED
        mock_session_2 = MagicMock()
        jarvis.session = mock_session_2
        jarvis.out_queue = asyncio.Queue(maxsize=25)

        stream.push_audio(dummy_audio)
        await asyncio.sleep(0.02)

        # New session receives audio immediately
        assert not jarvis.out_queue.empty()
        item2 = jarvis.out_queue.get_nowait()
        assert len(item2["data"]) == 2048

        # 6. Verify single producer throughout entire lifecycle
        assert len(created_streams) == 1
        assert MockInputStream.active_instances == 1

        # 7. Clean teardown on shutdown
        jarvis._shutdown_event.set()
        await asyncio.sleep(0.15)
        mic_task.cancel()
        try:
            await mic_task
        except asyncio.CancelledError:
            pass

        assert stream.closed is True
        assert MockInputStream.active_instances == 0


@pytest.mark.asyncio
async def test_emergency_consumers_receive_audio_during_offline_drop(clean_stream_count):
    """
    Verify that LocalStopDetector and ClapDetector receive every audio frame
    even when Gemini session is None (offline / network down).
    """
    from main import JarvisLive

    ui = HeadlessUI()
    jarvis = JarvisLive(ui)

    mock_stop_detector = MagicMock()
    mock_clap_detector = MagicMock()
    jarvis._stop_detector = mock_stop_detector
    jarvis._clap_detector = mock_clap_detector

    created_streams = []

    def mock_open_input_stream(*args, **kwargs):
        st = MockInputStream(*args, **kwargs)
        created_streams.append(st)
        return st

    with patch("sounddevice.InputStream", side_effect=mock_open_input_stream):
        jarvis._loop = asyncio.get_running_loop()
        jarvis._shutdown_event = asyncio.Event()
        jarvis._mic_reload_event = asyncio.Event()

        # Session is strictly None (disconnected)
        jarvis.session = None
        jarvis.out_queue = None

        mic_task = asyncio.create_task(jarvis._listen_audio())
        await asyncio.sleep(0.05)

        stream = created_streams[0]
        test_frame = np.ones(1024, dtype=np.int16) * 1000

        # Push frame while completely offline
        stream.push_audio(test_frame)
        await asyncio.sleep(0.02)

        # Emergency consumers MUST have been fed
        assert mock_stop_detector.feed.call_count == 1
        assert mock_clap_detector.feed.call_count == 1
        np.testing.assert_array_equal(mock_stop_detector.feed.call_args[0][0], test_frame)
        np.testing.assert_array_equal(mock_clap_detector.feed.call_args[0][0], test_frame)

        # Cleanup
        jarvis._shutdown_event.set()
        await asyncio.sleep(0.15)
        mic_task.cancel()
        try:
            await mic_task
        except asyncio.CancelledError:
            pass


@pytest.mark.asyncio
async def test_device_reload_event_reopens_stream_cleanly(clean_stream_count):
    """
    Verify that signaling _mic_reload_event cleanly closes the current stream
    and opens the newly selected input device without leaking instances.
    """
    from main import JarvisLive

    ui = HeadlessUI()
    jarvis = JarvisLive(ui)

    created_streams = []

    def mock_open_input_stream(*args, **kwargs):
        st = MockInputStream(*args, **kwargs)
        created_streams.append(st)
        return st

    with patch("sounddevice.InputStream", side_effect=mock_open_input_stream):
        jarvis._loop = asyncio.get_running_loop()
        jarvis._shutdown_event = asyncio.Event()
        jarvis._mic_reload_event = asyncio.Event()

        mic_task = asyncio.create_task(jarvis._listen_audio())
        await asyncio.sleep(0.05)

        assert len(created_streams) == 1
        first_stream = created_streams[0]
        assert first_stream.is_open is True

        # Signal device change
        jarvis._on_audio_device_change()
        await asyncio.sleep(0.2)

        # Old stream closed, new stream opened
        assert first_stream.closed is True
        assert len(created_streams) == 2
        second_stream = created_streams[1]
        assert second_stream.is_open is True
        assert MockInputStream.active_instances == 1  # Exactly 1 active at all times

        # Teardown
        jarvis._shutdown_event.set()
        await asyncio.sleep(0.15)
        mic_task.cancel()
        try:
            await mic_task
        except asyncio.CancelledError:
            pass

        assert second_stream.closed is True
        assert MockInputStream.active_instances == 0


def test_push_out_audio_chunk_bounded_head_drop_and_session_guard():
    """Verify that _push_out_audio_chunk enforces queue limits and drops chunks when session is None."""
    from main import JarvisLive

    ui = HeadlessUI()
    jarvis = JarvisLive(ui)

    q = asyncio.Queue(maxsize=3)
    jarvis.out_queue = q

    # 1. When session is None: must NOT enqueue
    jarvis.session = None
    jarvis._push_out_audio_chunk(q, {"data": b"123", "mime_type": "audio/pcm"})
    assert q.empty()

    # 2. When session is active: enqueues up to capacity
    jarvis.session = MagicMock()
    jarvis._push_out_audio_chunk(q, {"data": b"chunk_1", "mime_type": "audio/pcm"})
    jarvis._push_out_audio_chunk(q, {"data": b"chunk_2", "mime_type": "audio/pcm"})
    jarvis._push_out_audio_chunk(q, {"data": b"chunk_3", "mime_type": "audio/pcm"})
    assert q.full()
    assert q.qsize() == 3

    # 3. 4th chunk: head-drop eviction drops chunk_1 and pushes chunk_4
    jarvis._push_out_audio_chunk(q, {"data": b"chunk_4", "mime_type": "audio/pcm"})
    assert q.qsize() == 3
    first = q.get_nowait()
    assert first["data"] == b"chunk_2"  # chunk_1 was evicted
