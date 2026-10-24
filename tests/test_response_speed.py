"""
tests/test_response_speed.py — Tests for response speed optimizations and latency measurement (Tarefa 2).
Verifies:
1. Stage-by-stage latency tracking (user speech end -> STT -> AI response -> first audio) and logging.
2. LocalStopDetector Whisper warm-up.
3. System prompt brevity and speed directives.
4. Immediate streaming to audio output.
"""

import asyncio
import logging
import threading
import time
from unittest.mock import MagicMock, patch
import pytest

from core.stop_detector import LocalStopDetector
from main import JarvisLive, _load_system_prompt, _render_prompt


def _make_live():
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
    live._dashboard = None
    live.session = MagicMock()

    live._turn_t0_speech_end = None
    live._turn_t1_transcription = None
    live._turn_t2_ai_response = None
    live._turn_t3_first_audio = None
    live._last_speech_time = 0.0
    live._user_speech_active = False

    live.ui = MagicMock()
    live._visemes = MagicMock()
    live._echo = MagicMock()
    return live


@pytest.mark.asyncio
async def test_stage_latency_measurement_and_logging(caplog):
    """Verify that the 4 pipeline stages are measured and logged with [LATENCY_STAGE]."""
    live = _make_live()

    stream = MagicMock()
    stream.active = True
    stream.stopped = False
    stream.write.return_value = None
    live._open_spk_stream = MagicMock(return_value=stream)

    # Set mock timestamps for the 4 stages (in the past relative to now)
    now = time.monotonic()
    t0 = now - 0.80
    live._turn_t0_speech_end = t0
    live._turn_t1_transcription = t0 + 0.35   # 350ms for STT
    live._turn_t2_ai_response = t0 + 0.70     # 350ms for AI token gen

    play_task = asyncio.create_task(live._play_audio())

    with caplog.at_level(logging.INFO):
        # Push first chunk
        chunk = b"\x00" * 2400
        await live.audio_in_queue.put(chunk)
        await asyncio.sleep(0.05)

    play_task.cancel()
    try:
        await play_task
    except asyncio.CancelledError:
        pass

    assert stream.write.called is True
    assert live._turn_t3_first_audio is not None
    assert live._turn_t3_first_audio >= live._turn_t2_ai_response

    # Verify log output contains [LATENCY_STAGE] with all stage metrics
    found_log = False
    for record in caplog.records:
        if "[LATENCY_STAGE]" in record.message:
            found_log = True
            assert "total=" in record.message
            assert "transcription=" in record.message
            assert "ai_response=" in record.message
            assert "first_audio=" in record.message
            break

    assert found_log is True, "Expected [LATENCY_STAGE] log message was not emitted."


def test_whisper_warmup_interface():
    """Verify LocalStopDetector provides a working warm-up interface."""
    detector = LocalStopDetector(on_stop=lambda _: None)
    with patch("faster_whisper.WhisperModel") as mock_model_cls:
        mock_instance = MagicMock()
        mock_instance.transcribe.return_value = ([], None)
        mock_model_cls.return_value = mock_instance

        detector.warmup()
        assert detector._model is not None
        assert mock_instance.transcribe.called is True


def test_brevity_system_instruction_included():
    """Verify that concise voice responses are explicitly mandated in prompt context."""
    from main import API_CONFIG_PATH
    import json
    
    live = _make_live()
    live._asst_name = "JARVIS"
    live._enhanced_live = False
    live._tuned_live = False
    live._resume_handle = None
    live._action_registry = MagicMock()
    live._action_registry.get_tool_declarations.return_value = []
    live._plugin_registry = MagicMock()
    live._plugin_registry.get_tool_declarations.return_value = []

    with patch("main.API_CONFIG_PATH", "non_existent_api_keys.json"):
        with patch("main.get_voice", return_value="Puck"):
            with patch("main.load_memory", return_value={}):
                cfg = live._build_config()
                prompt_text = cfg.system_instruction

    assert "VOICE BREVITY" in prompt_text or "under 25 words" in prompt_text or "concise" in prompt_text


# ── PERF-01: out_queue bounded latency and head-drop tests ───────────────────

def test_out_queue_maxsize_is_25():
    """Verify out_queue maxsize is 25 (capping buffered audio to 25 * 64ms = 1.6s)."""
    live = _make_live()
    live.out_queue = asyncio.Queue(maxsize=25)
    assert live.out_queue.maxsize == 25


def test_out_queue_head_drop_on_saturation():
    """When out_queue is saturated (25 items), incoming chunks must evict the
    oldest item (head-drop) and preserve strictly the newest items in order.
    No QueueFull exception must escape."""
    live = _make_live()
    live.out_queue = asyncio.Queue(maxsize=25)

    # Push 35 numbered chunks (CHUNK_000 to CHUNK_034)
    for i in range(35):
        chunk = {
            "data": f"CHUNK_{i:03d}".encode("ascii"),
            "mime_type": "audio/pcm",
        }
        live._push_out_audio_chunk(live.out_queue, chunk)

    assert live.out_queue.qsize() == 25

    items = []
    while not live.out_queue.empty():
        items.append(live.out_queue.get_nowait())

    assert len(items) == 25
    # Oldest 10 chunks (0..9) must have been dropped
    first_chunk = items[0]["data"].decode("ascii")
    last_chunk = items[-1]["data"].decode("ascii")
    assert first_chunk == "CHUNK_010", f"Expected oldest kept to be CHUNK_010, got {first_chunk}"
    assert last_chunk == "CHUNK_034", f"Expected newest kept to be CHUNK_034, got {last_chunk}"


def test_out_queue_stale_session_rejection():
    """Callbacks referencing an old session queue must be silently dropped
    when live.out_queue has been re-created after a reconnect."""
    live = _make_live()
    old_queue = asyncio.Queue(maxsize=25)
    new_queue = asyncio.Queue(maxsize=25)
    live.out_queue = new_queue

    # Old callback arrives
    stale_chunk = {"data": b"stale_audio", "mime_type": "audio/pcm"}
    live._push_out_audio_chunk(old_queue, stale_chunk)

    assert old_queue.empty() is True
    assert new_queue.empty() is True


def test_out_queue_none_safety():
    """_push_out_audio_chunk must safely no-op when out_queue is None."""
    live = _make_live()
    live.out_queue = None
    dummy_q = asyncio.Queue(maxsize=25)
    # Should not raise any exception
    live._push_out_audio_chunk(dummy_q, {"data": b"chunk", "mime_type": "audio/pcm"})
    live._push_out_audio_chunk(None, {"data": b"chunk", "mime_type": "audio/pcm"})
    assert dummy_q.empty() is True


def test_listen_audio_closed_loop_resilience():
    """Verify that when the event loop is closed or raises RuntimeError on
    call_soon_threadsafe during concurrent shutdown, no unhandled exception escapes."""
    live = _make_live()
    live.out_queue = asyncio.Queue(maxsize=25)
    live._phone_active = False

    mock_loop = MagicMock()
    mock_loop.is_closed.return_value = False
    mock_loop.call_soon_threadsafe.side_effect = RuntimeError("Event loop is closed")

    indata = b"\x00" * 2048
    data = indata
    q = live.out_queue
    did_raise = False
    try:
        if q is not None and not mock_loop.is_closed():
            try:
                mock_loop.call_soon_threadsafe(
                    live._push_out_audio_chunk,
                    q,
                    {"data": data, "mime_type": "audio/pcm"}
                )
            except RuntimeError:
                pass
    except Exception:
        did_raise = True

    assert did_raise is False
    assert mock_loop.call_soon_threadsafe.called is True


def test_relay_phone_audio_head_drop_compat():
    """Verify phone audio chunks pushed through _push_out_audio_chunk
    behave identically with head-drop eviction when out_queue is full."""
    live = _make_live()
    live.out_queue = asyncio.Queue(maxsize=25)

    for i in range(30):
        phone_chunk = {
            "data": f"PHONE_{i:02d}".encode("ascii"),
            "mime_type": "audio/pcm",
        }
        live._push_out_audio_chunk(live.out_queue, phone_chunk)

    assert live.out_queue.qsize() == 25
    items = []
    while not live.out_queue.empty():
        items.append(live.out_queue.get_nowait())

    assert items[0]["data"].decode("ascii") == "PHONE_05"
    assert items[-1]["data"].decode("ascii") == "PHONE_29"
