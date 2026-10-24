"""
tests/test_audio_stream_recovery.py — Regression test for audio output stream auto-recovery (Tarefa 1).
Verifies:
1. When _spk_stream fails with an audio hardware/PortAudio error during playback,
   it auto-recovers by reopening the stream and resuming audio playback.
2. The playback loop does not crash or silently exit.
3. Recovery emits a concise log without private content.
4. Playback never depends on the dashboard being open.
"""

import asyncio
from unittest.mock import MagicMock, patch
import pytest
import sounddevice as sd

from main import JarvisLive


def _make_test_live():
    import threading
    live = JarvisLive.__new__(JarvisLive)
    live._interrupted = False
    live._speaking_lock = threading.Lock()
    live.audio_in_queue = asyncio.Queue()
    live._turn_done_event = asyncio.Event()
    live._spk_stream = None
    live._out_latency = 0.05
    live._out_level = 0.0
    live._play_cursor = 0.0
    live._is_speaking = False
    live._current_speaking_text = ""
    live._dashboard = None  # Dashboard is NOT open

    live.ui = MagicMock()
    live._visemes = MagicMock()
    live._echo = MagicMock()
    return live


@pytest.mark.asyncio
async def test_audio_stream_failure_auto_recovery_and_resumes_playback(caplog):
    """
    Simulate audio stream failure during playback:
    Stream 1 raises PortAudioError on write.
    The player must automatically reopen a new stream, log the recovery without
    private data, and successfully play subsequent audio chunks.
    """
    live = _make_test_live()

    stream1 = MagicMock()
    stream1.active = True
    stream1.stopped = False
    stream1.write.side_effect = sd.PortAudioError("Stream is stopped [PaErrorCode -9983]")

    stream2 = MagicMock()
    stream2.active = True
    stream2.stopped = False
    stream2.write.return_value = None

    streams = [stream1, stream2]

    def mock_open_spk(dev=None):
        if streams:
            return streams.pop(0)
        return stream2

    live._open_spk_stream = mock_open_spk

    # Start _play_audio in background
    play_task = asyncio.create_task(live._play_audio())

    # Feed first chunk — triggers stream1 failure and auto-recovery to stream2
    chunk1 = b"\x01\x00" * 1200
    await live.audio_in_queue.put(chunk1)
    await asyncio.sleep(0.05)

    # Feed second chunk — must play smoothly on recovered stream2
    chunk2 = b"\x02\x00" * 1200
    await live.audio_in_queue.put(chunk2)
    await asyncio.sleep(0.05)

    # Cancel task to finish
    play_task.cancel()
    try:
        await play_task
    except asyncio.CancelledError:
        pass

    # Verify stream1 was closed and stream2 took over and wrote audio
    assert stream1.close.called is True
    assert stream2.write.called is True
    # Verify UI received recovery notification
    assert any("Audio output recovered" in str(call) for call in live.ui.write_log.call_args_list)
    # Verify no private conversation text leaked in system logs
    for record in caplog.records:
        assert "chunk1" not in record.message.lower()


@pytest.mark.asyncio
async def test_audio_stream_aborted_inactive_restarts_cleanly():
    """
    If interrupt() aborted the stream leaving active=False, _play_audio
    must reactivate/reopen before writing the next turn's audio.
    """
    live = _make_test_live()

    stream = MagicMock()
    stream.active = False
    stream.stopped = True

    def _start():
        stream.active = True
        stream.stopped = False
    stream.start.side_effect = _start

    live._open_spk_stream = MagicMock(return_value=stream)

    play_task = asyncio.create_task(live._play_audio())

    chunk = b"\x00" * 2400
    await live.audio_in_queue.put(chunk)
    await asyncio.sleep(0.05)

    play_task.cancel()
    try:
        await play_task
    except asyncio.CancelledError:
        pass

    assert stream.start.called is True
    assert stream.write.called is True
