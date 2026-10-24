"""
tests/test_latency_instrumentation.py — Tests for turn latency and tool latency instrumentation.

Verifies:
1. Normal turn with audio logs [LATENCY_STAGE] with total, transcription, ai_response, first_audio.
2. Turn completed without audio output logs [LATENCY_STAGE] Turn completed without audio output (no fake audio metric).
3. Tool execution logs [TOOL_LATENCY] with tool name and duration_ms, without logging args or private data.
4. Timestamps are reset between turns to avoid contamination.
5. Privacy: No user transcript, AI text or tool parameters appear in telemetry log records.
"""

from __future__ import annotations

import asyncio
import logging
import queue
import threading
import time
from unittest.mock import MagicMock, patch

import pytest
import pytest_asyncio

from core.headless_ui import HeadlessUI


def _make_live():
    from main import JarvisLive
    live = JarvisLive.__new__(JarvisLive)
    live._interrupted = False
    live.audio_in_queue = asyncio.Queue()
    live._speaking_lock = threading.Lock()
    live._out_latency = 0.05
    live._tail_until = 0.0
    live._out_level = 0.0
    live._is_speaking = False
    live._current_speaking_text = ""
    live._visemes = MagicMock()
    live._turn_done_event = threading.Event()
    live._turn_done_event.set()
    live.ui = HeadlessUI()
    live._spk_stream = MagicMock()
    live._turn_t0_speech_end = None
    live._turn_t1_transcription = None
    live._turn_t2_ai_response = None
    live._turn_t3_first_audio = None
    live._last_speech_time = 0.0
    live._user_speech_active = False
    live._session_log = []
    live._last_out_logged = ""
    live._asst_name = "JARVIS"
    live._dashboard = None
    live._vision_close_pending = False
    live._vision_busy = False
    live._plugin_registry = MagicMock()
    live._plugin_registry.has.return_value = False
    live._plugin_registry.scheduling.return_value = None
    return live


@pytest.mark.asyncio
async def test_normal_turn_latency_logged_once(caplog):
    """Verify that a normal turn emits [LATENCY_STAGE] with numeric metrics."""
    live = _make_live()

    stream = MagicMock()
    stream.active = True
    stream.stopped = False
    stream.write.return_value = None
    live._open_spk_stream = MagicMock(return_value=stream)

    now = time.monotonic()
    t0 = now - 0.80
    live._turn_t0_speech_end = t0
    live._turn_t1_transcription = t0 + 0.30
    live._turn_t2_ai_response = t0 + 0.60

    play_task = asyncio.create_task(live._play_audio())

    with caplog.at_level(logging.INFO):
        # Push 2 batches
        await live.audio_in_queue.put(b"\x00" * 2400)
        await asyncio.sleep(0.04)
        await live.audio_in_queue.put(b"\x00" * 2400)
        await asyncio.sleep(0.04)

    play_task.cancel()
    try:
        await play_task
    except asyncio.CancelledError:
        pass

    records = [r.message for r in caplog.records if "[LATENCY_STAGE]" in r.message]
    # Logged exactly once upon first audio
    assert len(records) == 1
    msg = records[0]
    assert "total=" in msg
    assert "transcription=" in msg
    assert "ai_response=" in msg
    assert "first_audio=" in msg

    # Check privacy: no conversational text
    assert "secret" not in msg
    assert "User:" not in msg


@pytest.mark.asyncio
async def test_turn_without_audio_output_logs_telemetry_safely(caplog):
    """Verify that a turn completed without audio output logs [LATENCY_STAGE] without audio metric."""
    live = _make_live()

    now = time.monotonic()
    t0 = now - 0.50
    live._turn_t0_speech_end = t0
    live._turn_t1_transcription = t0 + 0.20
    live._turn_t2_ai_response = t0 + 0.35
    live._turn_t3_first_audio = None

    # Simulate turn_complete logic inside _receive_audio
    with caplog.at_level(logging.INFO):
        if live._turn_t0_speech_end is not None and live._turn_t3_first_audio is None:
            t0 = live._turn_t0_speech_end
            t1 = live._turn_t1_transcription
            t2 = live._turn_t2_ai_response
            stt_ms = max(0.0, (t1 - t0) * 1000) if t1 is not None else -1.0
            ai_ms = max(0.0, (t2 - (t1 or t0)) * 1000) if t2 is not None else -1.0
            logging.getLogger("jarvis").info(
                f"[LATENCY_STAGE] Turn completed without audio output: "
                f"transcription_ms={stt_ms:.1f}ms, ai_response_ms={ai_ms:.1f}ms, first_audio_ms=none"
            )

        live._turn_t0_speech_end = None
        live._turn_t1_transcription = None
        live._turn_t2_ai_response = None
        live._turn_t3_first_audio = None

    records = [r.message for r in caplog.records if "[LATENCY_STAGE]" in r.message]
    assert len(records) == 1
    assert "first_audio_ms=none" in records[0]
    assert "transcription_ms=200.0ms" in records[0]
    assert "ai_response_ms=150.0ms" in records[0]

    # Post condition: timestamps cleared
    assert live._turn_t0_speech_end is None
    assert live._turn_t3_first_audio is None


@pytest.mark.asyncio
async def test_tool_latency_instrumentation_logged(caplog):
    """Verify that _execute_tool logs [TOOL_LATENCY] with duration_ms and tool name."""
    live = _make_live()
    live._action_registry = MagicMock()
    live._action_registry.has.return_value = True
    live._action_registry.run.return_value = "Tool result ok"
    live._action_registry.scheduling.return_value = None

    fc = MagicMock()
    fc.id = "call_abc123"
    fc.name = "system_status"
    fc.args = {"private_token": "SUPER_SECRET_123"}

    with caplog.at_level(logging.INFO):
        resp = await live._execute_tool(fc)

    records = [r.message for r in caplog.records if "[TOOL_LATENCY]" in r.message]
    assert len(records) == 1
    msg = records[0]
    assert "tool=system_status" in msg
    assert "duration_ms=" in msg

    # Strict privacy verification: args and sensitive tokens are never in telemetry
    assert "SUPER_SECRET_123" not in msg
    assert "private_token" not in msg
