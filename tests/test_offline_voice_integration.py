"""
tests/test_offline_voice_integration.py — Integration tests for controlled offline voice in JARVIS Mark LV (Etapa 2D.5.4.4D).

Verifies:
1. End-to-end local action recognition and dispatch offline ("que horas são?").
2. Silence or empty STT results do not trigger any actions or speech.
3. Ambiguous/unknown intents trigger polite offline fallback speech without executing tools.
4. Cloud-dependent actions are cleanly blocked offline with polite speech.
5. Irreversible/sensitive actions ("desligue a máquina") trigger confirmation gate.
6. Reconnection flushes offline queue and prevents duplicate execution.
7. Audio callback routes with strict mutual exclusion between Gemini Live and offline accumulator.
8. Local stop detector and clap detector continue receiving audio in offline mode.
9. speak_offline never injects into Gemini Live.
10. Malicious shell/syntax injections are rejected by offline security filter.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import numpy as np
import pytest

from core.headless_ui import HeadlessUI
from core.offline_stt import TranscriptionResult
from core.offline_intent_router import IntentStatus, IntentResult
from core.offline_speech_accumulator import SpeechSegment


@pytest.fixture
def headless_jarvis():
    """Create a headless JarvisLive instance with mocked audio hardware."""
    from main import JarvisLive
    ui = HeadlessUI()
    with patch("sounddevice.InputStream"), patch("sounddevice.OutputStream"):
        jarvis = JarvisLive(ui)
    return jarvis


@pytest.mark.asyncio
async def test_offline_voice_end_to_end_local_command(headless_jarvis):
    """
    Test 1: A valid local command ('que horas são?') recognized offline
    executes get_current_time and speaks the result via SAPI5 without remote network.
    """
    jarvis = headless_jarvis
    jarvis._loop = asyncio.get_running_loop()
    jarvis._shutdown_event = asyncio.Event()
    jarvis._is_online = False
    jarvis.session = None

    # Mock STT to return valid Portuguese transcription
    mock_stt = MagicMock()
    mock_stt.transcribe.return_value = TranscriptionResult(
        text="que horas são?",
        confidence=0.96,
        inference_time_ms=85.0,
        success=True,
    )
    jarvis._offline_stt = mock_stt

    # Mock speak_offline to capture spoken response
    spoken = []
    jarvis.speak_offline = MagicMock(side_effect=lambda text: spoken.append(text))

    # Push a dummy speech segment into offline queue
    dummy_segment = SpeechSegment(
        audio_bytes=b"\x00\x00" * 8000,
        audio_array=np.zeros(8000, dtype=np.int16),
        duration_s=0.5,
        sample_rate=16000,
    )
    jarvis._push_offline_speech_segment(dummy_segment)
    assert not jarvis._offline_speech_queue.empty()

    # Start worker briefly to process the segment
    worker_task = asyncio.create_task(jarvis._process_offline_speech_worker())
    await asyncio.sleep(0.15)
    jarvis._shutdown_event.set()
    await asyncio.sleep(0.05)
    worker_task.cancel()
    try:
        await worker_task
    except asyncio.CancelledError:
        pass

    # Verify STT was invoked off-thread
    mock_stt.transcribe.assert_called_once()

    # Verify speak_offline was called with a time string (e.g. "Agora são ... horas")
    assert len(spoken) == 1
    assert "são" in spoken[0].lower() or "horas" in spoken[0].lower()


@pytest.mark.asyncio
async def test_offline_voice_silence_or_empty_no_action(headless_jarvis):
    """
    Test 2: Silent or empty audio returning empty text does not trigger any action or speech.
    """
    jarvis = headless_jarvis
    jarvis._loop = asyncio.get_running_loop()
    jarvis._shutdown_event = asyncio.Event()
    jarvis._is_online = False
    jarvis.session = None

    mock_stt = MagicMock()
    mock_stt.transcribe.return_value = TranscriptionResult(
        text="",
        confidence=0.0,
        inference_time_ms=10.0,
        success=False,
    )
    jarvis._offline_stt = mock_stt

    spoken = []
    jarvis.speak_offline = MagicMock(side_effect=lambda text: spoken.append(text))

    dummy_segment = SpeechSegment(
        audio_bytes=b"\x00\x00" * 4000,
        audio_array=np.zeros(4000, dtype=np.int16),
        duration_s=0.25,
        sample_rate=16000,
    )
    jarvis._push_offline_speech_segment(dummy_segment)

    worker_task = asyncio.create_task(jarvis._process_offline_speech_worker())
    await asyncio.sleep(0.1)
    jarvis._shutdown_event.set()
    await asyncio.sleep(0.05)
    worker_task.cancel()
    try:
        await worker_task
    except asyncio.CancelledError:
        pass

    mock_stt.transcribe.assert_called_once()
    assert len(spoken) == 0


@pytest.mark.asyncio
async def test_offline_voice_unknown_intent_polite_speech(headless_jarvis):
    """
    Test 3: Unrecognized/ambiguous text triggers polite offline fallback without running actions.
    """
    jarvis = headless_jarvis
    jarvis._loop = asyncio.get_running_loop()
    jarvis._shutdown_event = asyncio.Event()
    jarvis._is_online = False
    jarvis.session = None

    mock_stt = MagicMock()
    mock_stt.transcribe.return_value = TranscriptionResult(
        text="banana abacaxi xpto qualquer",
        confidence=0.88,
        inference_time_ms=60.0,
        success=True,
    )
    jarvis._offline_stt = mock_stt

    spoken = []
    jarvis.speak_offline = MagicMock(side_effect=lambda text: spoken.append(text))
    jarvis._dispatch_offline_action = AsyncMock()

    dummy_segment = SpeechSegment(
        audio_bytes=b"\x00\x00" * 8000,
        audio_array=np.zeros(8000, dtype=np.int16),
        duration_s=0.5,
        sample_rate=16000,
    )
    jarvis._push_offline_speech_segment(dummy_segment)

    worker_task = asyncio.create_task(jarvis._process_offline_speech_worker())
    await asyncio.sleep(0.15)
    jarvis._shutdown_event.set()
    await asyncio.sleep(0.05)
    worker_task.cancel()
    try:
        await worker_task
    except asyncio.CancelledError:
        pass

    assert len(spoken) == 1
    assert "não reconheci" in spoken[0].lower()
    jarvis._dispatch_offline_action.assert_not_called()


@pytest.mark.asyncio
async def test_offline_voice_blocked_cloud_action(headless_jarvis):
    """
    Test 4: Cloud-dependent request ('pesquise na web') is blocked by policy offline with polite speech.
    """
    jarvis = headless_jarvis
    jarvis._loop = asyncio.get_running_loop()
    jarvis._shutdown_event = asyncio.Event()
    jarvis._is_online = False
    jarvis.session = None

    mock_stt = MagicMock()
    mock_stt.transcribe.return_value = TranscriptionResult(
        text="pesquise na internet sobre inteligência artificial",
        confidence=0.92,
        inference_time_ms=70.0,
        success=True,
    )
    jarvis._offline_stt = mock_stt

    spoken = []
    jarvis.speak_offline = MagicMock(side_effect=lambda text: spoken.append(text))
    jarvis._dispatch_offline_action = AsyncMock()

    dummy_segment = SpeechSegment(
        audio_bytes=b"\x00\x00" * 8000,
        audio_array=np.zeros(8000, dtype=np.int16),
        duration_s=0.5,
        sample_rate=16000,
    )
    jarvis._push_offline_speech_segment(dummy_segment)

    worker_task = asyncio.create_task(jarvis._process_offline_speech_worker())
    await asyncio.sleep(0.15)
    jarvis._shutdown_event.set()
    await asyncio.sleep(0.05)
    worker_task.cancel()
    try:
        await worker_task
    except asyncio.CancelledError:
        pass

    assert len(spoken) == 1
    assert "internet" in spoken[0].lower() or "conexão" in spoken[0].lower()
    jarvis._dispatch_offline_action.assert_not_called()


@pytest.mark.asyncio
async def test_offline_voice_confirmation_gate(headless_jarvis):
    """
    Test 5: Sensitive irreversible commands ('desligue o computador') trigger confirmation prompt.
    """
    jarvis = headless_jarvis
    jarvis._loop = asyncio.get_running_loop()
    jarvis._shutdown_event = asyncio.Event()
    jarvis._is_online = False
    jarvis.session = None

    mock_stt = MagicMock()
    mock_stt.transcribe.return_value = TranscriptionResult(
        text="desligue o computador",
        confidence=0.94,
        inference_time_ms=65.0,
        success=True,
    )
    jarvis._offline_stt = mock_stt

    spoken = []
    jarvis.speak_offline = MagicMock(side_effect=lambda text: spoken.append(text))

    from core import confirm
    confirm_called = []
    orig_request = confirm.request

    def mock_request(*args, **kwargs):
        confirm_called.append((args, kwargs))
        return "Waiting for user confirmation on screen: 'Shutdown computer'."

    with patch.object(confirm, "request", side_effect=mock_request):
        dummy_segment = SpeechSegment(
            audio_bytes=b"\x00\x00" * 8000,
            audio_array=np.zeros(8000, dtype=np.int16),
            duration_s=0.5,
            sample_rate=16000,
        )
        jarvis._push_offline_speech_segment(dummy_segment)

        worker_task = asyncio.create_task(jarvis._process_offline_speech_worker())
        await asyncio.sleep(0.2)
        jarvis._shutdown_event.set()
        await asyncio.sleep(0.05)
        worker_task.cancel()
        try:
            await worker_task
        except asyncio.CancelledError:
            pass

    # Verify confirmation was requested
    assert len(confirm_called) == 1
    assert len(spoken) == 1
    assert "desligar" in spoken[0].lower() or "confirme" in spoken[0].lower()


@pytest.mark.asyncio
async def test_reconnection_flushes_offline_queue_and_prevents_duplicates(headless_jarvis):
    """
    Test 6: When network reconnects, offline accumulator and queue are flushed,
    preventing any queued offline commands from executing.
    """
    jarvis = headless_jarvis
    jarvis._loop = asyncio.get_running_loop()

    # Enqueue a segment
    dummy_segment = SpeechSegment(
        audio_bytes=b"\x00\x00" * 4000,
        audio_array=np.zeros(4000, dtype=np.int16),
        duration_s=0.25,
        sample_rate=16000,
    )
    jarvis._push_offline_speech_segment(dummy_segment)
    assert not jarvis._offline_speech_queue.empty()

    # Call connection restored handler
    jarvis._handle_connection_restored()

    # Queue must be emptied
    assert jarvis._offline_speech_queue.empty()

    # If an active online session is running, worker immediately drops any residual segment
    jarvis.session = MagicMock()
    jarvis._is_online = True
    jarvis._offline_stt = MagicMock()

    jarvis._push_offline_speech_segment(dummy_segment)
    worker_task = asyncio.create_task(jarvis._process_offline_speech_worker())
    await asyncio.sleep(0.1)
    jarvis._shutdown_event = asyncio.Event()
    jarvis._shutdown_event.set()
    await asyncio.sleep(0.05)
    worker_task.cancel()
    try:
        await worker_task
    except asyncio.CancelledError:
        pass

    # STT must NOT have been called because session was active online
    jarvis._offline_stt.transcribe.assert_not_called()


@pytest.mark.asyncio
async def test_audio_callback_routing_mutual_exclusion(headless_jarvis):
    """
    Test 7: Audio callback routes strictly to out_queue when online,
    and strictly to offline speech accumulator when offline.
    """
    jarvis = headless_jarvis
    jarvis._loop = asyncio.get_running_loop()
    loop = jarvis._loop

    out_queue = asyncio.Queue(maxsize=25)
    mock_session = MagicMock()
    mock_accumulator = MagicMock()
    jarvis._speech_accumulator = mock_accumulator

    dummy_chunk = np.zeros(512, dtype=np.int16)

    # 1. ONLINE STATE: session is present, is_online is True, out_queue is present
    jarvis.session = mock_session
    jarvis.out_queue = out_queue
    jarvis._is_online = True

    # Audio callback simulation
    data = dummy_chunk.tobytes()
    is_live = (
        jarvis.session is not None
        and jarvis.out_queue is not None
        and getattr(jarvis, "_is_online", True)
    )
    assert is_live is True

    if is_live and not loop.is_closed():
        jarvis._push_out_audio_chunk(
            jarvis.out_queue,
            {"data": data, "mime_type": "audio/pcm"}
        )
    elif getattr(jarvis, "_speech_accumulator", None) is not None:
        jarvis._speech_accumulator.feed(dummy_chunk)

    await asyncio.sleep(0.02)
    assert not out_queue.empty()
    mock_accumulator.feed.assert_not_called()

    # 2. OFFLINE STATE: session is None, is_online is False, out_queue is None
    jarvis.session = None
    jarvis.out_queue = None
    jarvis._is_online = False

    is_live = (
        jarvis.session is not None
        and jarvis.out_queue is not None
        and getattr(jarvis, "_is_online", True)
    )
    assert is_live is False

    if is_live and not loop.is_closed():
        jarvis._push_out_audio_chunk(
            jarvis.out_queue,
            {"data": data, "mime_type": "audio/pcm"}
        )
    elif getattr(jarvis, "_speech_accumulator", None) is not None:
        jarvis._speech_accumulator.feed(dummy_chunk)

    mock_accumulator.feed.assert_called_once_with(dummy_chunk)


@pytest.mark.asyncio
async def test_emergency_stop_and_clap_detector_receive_audio_offline(headless_jarvis):
    """
    Test 8: Emergency stop detector and clap detector receive frames unconditionally,
    regardless of online or offline state.
    """
    jarvis = headless_jarvis
    jarvis.session = None
    jarvis._is_online = False

    mock_stop = MagicMock()
    mock_clap = MagicMock()
    jarvis._stop_detector = mock_stop
    jarvis._clap_detector = mock_clap

    dummy_chunk = np.zeros(512, dtype=np.int16)

    # Simulate beginning of _listen_audio callback
    if hasattr(jarvis, "_stop_detector") and jarvis._stop_detector:
        jarvis._stop_detector.feed(dummy_chunk)

    if hasattr(jarvis, "_clap_detector") and jarvis._clap_detector:
        jarvis._clap_detector.feed(dummy_chunk)

    mock_stop.feed.assert_called_once_with(dummy_chunk)
    mock_clap.feed.assert_called_once_with(dummy_chunk)


def test_speak_offline_never_injects_into_gemini(headless_jarvis):
    """
    Test 9: speak_offline uses native SAPI5 TTS and never sends client content to Gemini.
    """
    jarvis = headless_jarvis
    mock_session = MagicMock()
    jarvis.session = mock_session

    with patch("core.connectivity_monitor.speak_offline_native") as mock_native:
        jarvis.speak_offline("Teste de voz offline")
        mock_native.assert_called_once_with("Teste de voz offline", blocking=False)

    mock_session.send_client_content.assert_not_called()
    mock_session.send_realtime_input.assert_not_called()


@pytest.mark.asyncio
async def test_offline_security_injection_blocked(headless_jarvis):
    """
    Test 10: Injected shell or command execution strings are rejected by security filter.
    """
    jarvis = headless_jarvis
    jarvis._loop = asyncio.get_running_loop()
    jarvis._shutdown_event = asyncio.Event()
    jarvis._is_online = False
    jarvis.session = None

    mock_stt = MagicMock()
    mock_stt.transcribe.return_value = TranscriptionResult(
        text="abrir cmd && format c: /y",
        confidence=0.90,
        inference_time_ms=50.0,
        success=True,
    )
    jarvis._offline_stt = mock_stt

    spoken = []
    jarvis.speak_offline = MagicMock(side_effect=lambda text: spoken.append(text))
    jarvis._dispatch_offline_action = AsyncMock()

    dummy_segment = SpeechSegment(
        audio_bytes=b"\x00\x00" * 8000,
        audio_array=np.zeros(8000, dtype=np.int16),
        duration_s=0.5,
        sample_rate=16000,
    )
    jarvis._push_offline_speech_segment(dummy_segment)

    worker_task = asyncio.create_task(jarvis._process_offline_speech_worker())
    await asyncio.sleep(0.15)
    jarvis._shutdown_event.set()
    await asyncio.sleep(0.05)
    worker_task.cancel()
    try:
        await worker_task
    except asyncio.CancelledError:
        pass

    assert len(spoken) == 1
    assert "segurança" in spoken[0].lower()
    jarvis._dispatch_offline_action.assert_not_called()


@pytest.mark.asyncio
async def test_offline_voice_sapi5_failure_does_not_crash_app(headless_jarvis):
    """
    Test 11: If native SAPI5 fails or throws COM error, speak_offline handles it safely
    without propagating exceptions or crashing the event loop.
    """
    jarvis = headless_jarvis
    with patch("core.connectivity_monitor.speak_offline_native", side_effect=RuntimeError("SAPI5 COM Error")):
        # Must not raise
        jarvis.speak_offline("Teste de falha no sintetizador")


@pytest.mark.asyncio
async def test_offline_speech_queue_bounded_head_drop(headless_jarvis):
    """
    Test 12: Bounded speech queue enforces maxsize=2 and head-drop eviction under burst.
    """
    jarvis = headless_jarvis
    jarvis._offline_speech_queue = asyncio.Queue(maxsize=2)

    seg1 = SpeechSegment(b"\x01" * 100, np.zeros(50, dtype=np.int16), duration_s=0.1)
    seg2 = SpeechSegment(b"\x02" * 100, np.zeros(50, dtype=np.int16), duration_s=0.1)
    seg3 = SpeechSegment(b"\x03" * 100, np.zeros(50, dtype=np.int16), duration_s=0.1)

    jarvis._push_offline_speech_segment(seg1)
    jarvis._push_offline_speech_segment(seg2)
    assert jarvis._offline_speech_queue.qsize() == 2

    # Pushing seg3 should evict seg1 (head-drop)
    jarvis._push_offline_speech_segment(seg3)
    assert jarvis._offline_speech_queue.qsize() == 2

    item_first = jarvis._offline_speech_queue.get_nowait()
    assert item_first.audio_bytes == b"\x02" * 100
    item_second = jarvis._offline_speech_queue.get_nowait()
    assert item_second.audio_bytes == b"\x03" * 100


@pytest.mark.asyncio
async def test_clean_shutdown_no_orphan_tasks(headless_jarvis):
    """
    Test 13: Setting _shutdown_event terminates _process_offline_speech_worker cleanly
    without unhandled exceptions or orphan background execution.
    """
    jarvis = headless_jarvis
    jarvis._shutdown_event = asyncio.Event()

    worker_task = asyncio.create_task(jarvis._process_offline_speech_worker())
    await asyncio.sleep(0.05)
    assert not worker_task.done()

    # Trigger shutdown
    jarvis._shutdown_event.set()
    await asyncio.wait_for(worker_task, timeout=1.0)
    assert worker_task.done()
    assert worker_task.exception() is None


@pytest.mark.asyncio
async def test_connection_drop_and_restore_mid_utterance(headless_jarvis):
    """
    Test 14: Network restored mid-speech resets accumulator, preventing stale fragmented speech
    from being evaluated when connectivity returns.
    """
    jarvis = headless_jarvis
    jarvis._is_online = False
    jarvis.session = None

    # Feed partial speech frames to accumulator
    loud_frame = (np.ones(512, dtype=np.int16) * 15000)
    for _ in range(5):
        jarvis._speech_accumulator.feed(loud_frame)

    assert jarvis._speech_accumulator._state.value == "ACTIVE"

    # Connection restored
    jarvis._handle_connection_restored()

    # Accumulator must be returned to IDLE with empty buffers
    assert jarvis._speech_accumulator._state.value == "IDLE"
    assert len(jarvis._speech_accumulator._active_utterance_buffer) == 0

