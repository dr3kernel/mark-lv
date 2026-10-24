import asyncio
import logging
import threading
import pytest
from unittest.mock import MagicMock, AsyncMock, patch

from core.session_utils import classify_live_error, extract_close_code
from main import JarvisLive, _ReconnectSignal, _is_reconnect_signal, _KNOWN_LIVE_DROP_EXCEPTIONS


# ── 1. Mock de LiveServerMessage com go_away (curto e longo) ──────────────────

class FakeLiveServerGoAway:
    def __init__(self, time_left: str):
        self.time_left = time_left


class FakeLiveServerMessage:
    def __init__(
        self,
        go_away=None,
        data=None,
        server_content=None,
        session_resumption_update=None,
        tool_call=None,
        tool_call_cancellation=None,
    ):
        self.go_away = go_away
        self.data = data
        self.server_content = server_content
        self.session_resumption_update = session_resumption_update
        self.tool_call = tool_call
        self.tool_call_cancellation = tool_call_cancellation


@pytest.mark.asyncio
async def test_goaway_short_and_long_triggers_reconnect_preserving_handle():
    """Verify that go_away with short and long time_left schedules a voluntary reconnect
    and preserves _resume_handle."""
    live = JarvisLive.__new__(JarvisLive)
    live._resume_handle = "resume-token-abc"
    live._goaway_received = False
    live._speaking_active = False
    live._user_speech_active = False
    live._tool_in_flight = False

    reconnect_called = []
    def fake_request_reconnect(keep_context: bool = True, reason: str = ""):
        reconnect_called.append((keep_context, reason))

    live.request_reconnect = fake_request_reconnect

    # Short time_left ("1s") -> margin 2.0s means immediate trigger
    msg_short = FakeLiveServerMessage(go_away=FakeLiveServerGoAway("1s"))

    async def fake_receive_short():
        yield msg_short
        raise asyncio.CancelledError()

    live.session = MagicMock()
    live.session.receive = fake_receive_short
    live._interrupted = False
    live._turn_done_event = None
    live.audio_in_queue = MagicMock()

    try:
        await live._receive_audio()
    except asyncio.CancelledError:
        pass

    assert live._goaway_received is True
    assert live._resume_handle == "resume-token-abc"

    # Allow spawned tasks to run
    await asyncio.sleep(0.01)
    assert len(reconnect_called) >= 1
    keep, reason = reconnect_called[0]
    assert keep is True
    assert "GoAway" in reason

    # Test Long time_left ("15s")
    live2 = JarvisLive.__new__(JarvisLive)
    live2._resume_handle = "long-session-handle-456"
    live2._goaway_received = False
    live2._speaking_active = False
    live2._user_speech_active = False
    live2._tool_in_flight = False
    reconnect_called_long = []
    live2.request_reconnect = lambda keep_context=True, reason="": reconnect_called_long.append((keep_context, reason))

    msg_long = FakeLiveServerMessage(go_away=FakeLiveServerGoAway("15s"))
    async def fake_receive_long():
        yield msg_long
        raise asyncio.CancelledError()

    live2.session = MagicMock()
    live2.session.receive = fake_receive_long
    live2._interrupted = False
    live2._turn_done_event = None
    live2.audio_in_queue = MagicMock()

    try:
        await live2._receive_audio()
    except asyncio.CancelledError:
        pass

    assert live2._goaway_received is True
    assert live2._resume_handle == "long-session-handle-456"

    # Allow task to start and trigger reconnect
    await asyncio.sleep(0.01)
    assert len(reconnect_called_long) >= 1
    assert reconnect_called_long[0][0] is True


# ── 2. Asserção de category=voluntary_reconnect e backoff=0 ──────────────────

def test_voluntary_reconnect_category_and_zero_backoff(caplog):
    """Verify category=voluntary_reconnect results in backoff 0 and clean logging."""
    live = JarvisLive.__new__(JarvisLive)
    live._speaking_lock = threading.Lock()
    live._is_speaking = False
    live._tool_in_flight = False
    live._enhanced_live = True
    live._tuned_live = True

    # 1. Backoff calculation
    assert live._calculate_backoff(dur=120.0, category="voluntary_reconnect") == 0
    assert live._calculate_backoff(dur=5.0, category="voluntary_reconnect") == 0

    # 2. classify_live_error on goaway strings
    assert classify_live_error("client received GoAway signal from server") == "voluntary_reconnect"
    assert classify_live_error("server go_away time_left=10s") == "voluntary_reconnect"
    assert classify_live_error("goaway received") == "voluntary_reconnect"

    # 3. Structured log
    with caplog.at_level(logging.INFO):
        live._log_session_closed(
            live_model="gemini-2.0-flash-exp",
            api_version="v1alpha",
            resumed=True,
            duration_sec=89.5,
            category="voluntary_reconnect",
            close_code=None,
            backoff=0,
            error_msg="server GoAway",
        )
    log_text = caplog.text
    assert "category=voluntary_reconnect" in log_text
    assert "backoff=0s" in log_text


# ── 3. Reconexão mesmo se _resume_handle for None (sem crash) ────────────────

@pytest.mark.asyncio
async def test_goaway_reconnect_when_resume_handle_is_none():
    """Verify voluntary reconnect works cleanly without crashing when _resume_handle is None."""
    live = JarvisLive.__new__(JarvisLive)
    live._resume_handle = None
    live._goaway_received = False
    live._speaking_active = False
    live._user_speech_active = False
    live._tool_in_flight = False

    reconnect_called = []
    live.request_reconnect = lambda keep_context=True, reason="": reconnect_called.append((keep_context, reason))

    msg = FakeLiveServerMessage(go_away=FakeLiveServerGoAway("5s"))
    async def fake_receive():
        yield msg
        raise asyncio.CancelledError()

    live.session = MagicMock()
    live.session.receive = fake_receive
    live._interrupted = False
    live._turn_done_event = None
    live.audio_in_queue = MagicMock()

    try:
        await live._receive_audio()
    except asyncio.CancelledError:
        pass

    assert live._goaway_received is True
    assert live._resume_handle == None

    await asyncio.sleep(0.01)
    assert len(reconnect_called) >= 1
    assert reconnect_called[0][0] is True  # keep_context flag is True even if handle is None


# ── 4. Teste do except* cobrindo código 1008 e WinError 1236 ──────────────────

def test_known_live_drop_exceptions_membership():
    """Verify that ConnectionAbortedError (WinError 1236) and websockets ConnectionClosed
    are recognized in _KNOWN_LIVE_DROP_EXCEPTIONS."""
    import websockets.exceptions as ws_exc
    from websockets.frames import Close

    # 1. 1008 policy abort close error
    ws_1008 = ws_exc.ConnectionClosedError(Close(1008, "policy violation"), None)
    assert isinstance(ws_1008, _KNOWN_LIVE_DROP_EXCEPTIONS)
    assert extract_close_code(ws_1008) == 1008

    # 2. WinError 1236 ConnectionAbortedError
    win_1236 = ConnectionAbortedError(10053, "An established connection was aborted by the software in your host machine", None, 1236)
    assert isinstance(win_1236, _KNOWN_LIVE_DROP_EXCEPTIONS)
    assert classify_live_error(str(win_1236), e=win_1236) == "network"


@pytest.mark.asyncio
async def test_taskgroup_except_star_behavior(caplog):
    """Simulate TaskGroup ExceptionGroup with known network error (1008 and WinError 1236)
    and verify they are caught by _KNOWN_LIVE_DROP_EXCEPTIONS without huge tracebacks."""
    from websockets.frames import Close
    import websockets.exceptions as ws_exc

    live = JarvisLive.__new__(JarvisLive)
    live._speaking_lock = threading.Lock()
    live._is_speaking = False
    live._tool_in_flight = False
    live._enhanced_live = True
    live._tuned_live = True

    # Check 1008 ExceptionGroup
    ws_1008 = ws_exc.ConnectionClosedError(Close(1008, "policy violation"), None)
    eg_1008 = ExceptionGroup("TaskGroup failure", [ws_1008])

    caught = []
    try:
        raise eg_1008
    except* _KNOWN_LIVE_DROP_EXCEPTIONS as eg:
        caught.append(eg.exceptions[0])

    assert len(caught) == 1
    assert caught[0] is ws_1008
    assert extract_close_code(caught[0]) == 1008

    # Check WinError 1236 ExceptionGroup
    win_err = ConnectionAbortedError(10053, "WinError 1236 network aborted")
    eg_win = ExceptionGroup("TaskGroup failure", [win_err])

    caught_win = []
    try:
        raise eg_win
    except* _KNOWN_LIVE_DROP_EXCEPTIONS as eg:
        caught_win.append(eg.exceptions[0])

    assert len(caught_win) == 1
    assert caught_win[0] is win_err


# ── 5. Teste de prevenção de reconexão duplicada (GoAway storm) ───────────────

@pytest.mark.asyncio
async def test_goaway_does_not_trigger_duplicate_reconnect():
    """Verify that multiple consecutive GoAway messages in the same session
    only schedule a single reconnection attempt, avoiding duplicate reconnect storms."""
    live = JarvisLive.__new__(JarvisLive)
    live._resume_handle = "resume-test-123"
    live._goaway_received = False
    live._goaway_task = None
    live._speaking_active = False
    live._user_speech_active = False
    live._tool_in_flight = False

    reconnect_called = []
    live.request_reconnect = lambda keep_context=True, reason="": reconnect_called.append((keep_context, reason))

    msg1 = FakeLiveServerMessage(go_away=FakeLiveServerGoAway("1s"))
    msg2 = FakeLiveServerMessage(go_away=FakeLiveServerGoAway("1s"))
    msg3 = FakeLiveServerMessage(go_away=FakeLiveServerGoAway("1s"))

    async def fake_receive_stream():
        yield msg1
        yield msg2
        yield msg3
        raise asyncio.CancelledError()

    live.session = MagicMock()
    live.session.receive = fake_receive_stream
    live._interrupted = False
    live._turn_done_event = None
    live.audio_in_queue = MagicMock()

    try:
        await live._receive_audio()
    except asyncio.CancelledError:
        pass

    assert live._goaway_received is True

    # Allow async task to execute
    await asyncio.sleep(0.02)

    # Must be called exactly ONCE, even with 3 GoAway messages
    assert len(reconnect_called) == 1
    assert reconnect_called[0][0] is True
    assert "GoAway" in reconnect_called[0][1]
